import json
import os
import re
import sys
import traceback

import telebot
from flask import Flask, jsonify, request, send_from_directory

# Гарантируем доступность корневого пакета bot/ независимо от текущей рабочей директории
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from bot.admin import (  # noqa: E402
    build_admin_overview,
    delete_chats_data,
    fetch_deepseek_balance,
    handle_admin_command,
    validate_telegram_init_data,
)
from bot.config import (  # noqa: E402
    ADMIN_CMD,
    BOT_USERNAME_LOWER,
    SECRET_CLEAR_CMD,
    SECRET_STATS_CMD,
    WEBHOOK_SECRET,
    redis,
)
from bot.mention import handle_mention  # noqa: E402
from bot.parser import extract_trigger_text  # noqa: E402
from bot.polls import handle_opros_command, handle_poll_answer  # noqa: E402
from bot.storage import handle_clear_db, handle_db_stats  # noqa: E402

# === ВЕБХУК FLASK И ADMIN API ДЛЯ VERCEL ===

MINIAPP_DIR = os.path.join(ROOT_DIR, "public", "miniapp")
app = Flask(__name__)


def _require_admin():
    """Проверяет Telegram initData из заголовка и убеждается, что запрос от ADMIN_ID."""
    init_data = request.headers.get("X-Telegram-Init-Data") or ""
    ok, user, err = validate_telegram_init_data(init_data)
    if not ok:
        status = 403 if err == "Доступ разрешён только создателю бота" else 401
        return None, (jsonify({"ok": False, "error": err}), status)
    return user, None


@app.errorhandler(404)
def handle_404(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": f"API route not found: {request.method} {request.path}"}), 404
    return "Not Found", 404


@app.errorhandler(405)
def handle_405(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": f"Method not allowed: {request.method} {request.path}"}), 405
    return "Method Not Allowed", 405


@app.errorhandler(500)
def handle_500(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": f"Internal server error: {str(e)[:160]}"}), 500
    return "Internal Server Error", 500


@app.route("/miniapp", methods=["GET"])
@app.route("/miniapp/", methods=["GET"])
def serve_miniapp():
    return send_from_directory(MINIAPP_DIR, "index.html")


def _dispatch_admin_action(action):
    if action == "overview":
        return admin_overview()
    if action == "balance":
        return admin_balance()
    if action == "delete_chats":
        if request.method != "POST":
            return jsonify({"ok": False, "error": "Для delete_chats нужен POST"}), 405
        return admin_delete_chats()
    return jsonify({"ok": False, "error": f"Неизвестное действие: {action}"}), 400


@app.route("/api/admin/overview", methods=["GET"])
def admin_overview():
    user, err_resp = _require_admin()
    if err_resp:
        return err_resp
    try:
        data = build_admin_overview()
        data["ok"] = True
        data["admin"] = {
            "id": user.get("id"),
            "first_name": user.get("first_name", ""),
            "username": user.get("username", ""),
        }
        return jsonify(data), 200
    except Exception as e:
        print(f"Ошибка /api/admin/overview: {e}")
        traceback.print_exc()
        return jsonify({"ok": False, "error": f"Ошибка загрузки данных: {str(e)[:160]}"}), 500


@app.route("/api/admin/balance", methods=["GET"])
def admin_balance():
    _, err_resp = _require_admin()
    if err_resp:
        return err_resp
    return jsonify(fetch_deepseek_balance()), 200


@app.route("/api/admin/chats/delete", methods=["POST"])
def admin_delete_chats():
    _, err_resp = _require_admin()
    if err_resp:
        return err_resp

    body = request.get_json(silent=True) or {}
    mode = (body.get("mode") or "selected").strip().lower()
    if mode not in ("selected", "all"):
        return jsonify({"ok": False, "error": "Неверный режим удаления"}), 400

    chat_ids = body.get("chat_ids")
    if mode == "selected" and not isinstance(chat_ids, list):
        return jsonify({"ok": False, "error": "Ожидается список chat_ids"}), 400

    clear_usage = bool(body.get("clear_usage", False))
    try:
        result = delete_chats_data(mode=mode, chat_ids=chat_ids, clear_usage=clear_usage)
        status = 200 if result.get("ok") else 400
        return jsonify(result), status
    except Exception as e:
        print(f"Ошибка /api/admin/chats/delete: {e}")
        traceback.print_exc()
        return jsonify({"ok": False, "error": f"Ошибка удаления: {str(e)[:160]}"}), 500


@app.route("/", methods=["GET", "POST"])
@app.route("/api/index.py", methods=["GET", "POST"])
def webhook():
    # Прямой роутинг Admin API через ?action=... (не зависит от того, как Vercel переписывает PATH_INFO)
    action = (request.args.get("action") or "").strip().lower()
    if action:
        return _dispatch_admin_action(action)

    if request.method != "POST":
        return jsonify({"ok": False, "error": f"Method not allowed: {request.method} {request.path}"}), 405

    if WEBHOOK_SECRET and request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        return "Forbidden", 403

    if not request.is_json:
        return "Forbidden", 403

    try:
        json_string = request.get_data().decode("utf-8")
        raw_update = json.loads(json_string)

        # Событие голосования в открытом опросе бота — сохраняем ники в Redis без обращения к DeepSeek
        raw_poll_answer = raw_update.get("poll_answer")
        if isinstance(raw_poll_answer, dict):
            handle_poll_answer(raw_poll_answer)
            return "OK", 200

        update = telebot.types.Update.de_json(raw_update)
        message = update.message
        raw_msg = raw_update.get("message")

        if not message or not isinstance(raw_msg, dict):
            return "OK", 200

        full_text = extract_trigger_text(message, raw_msg)
        cmd = full_text.strip()

        if message.chat.type == "private":
            if cmd == SECRET_CLEAR_CMD:
                handle_clear_db(message)
                return "OK", 200
            if cmd == SECRET_STATS_CMD:
                handle_db_stats(message)
                return "OK", 200
            if re.match(rf'^{re.escape(ADMIN_CMD)}(?:@{re.escape(BOT_USERNAME_LOWER.lstrip("@"))})?$', cmd, flags=re.IGNORECASE):
                handle_admin_command(message, request_base_url=request.host_url)
                return "OK", 200

        opros_match = re.match(r'^/opros(?:@([a-z0-9_]+))?(?:\s|$)', cmd, flags=re.IGNORECASE)
        if opros_match:
            target_bot = (opros_match.group(1) or "").lower()
            if not target_bot or target_bot == BOT_USERNAME_LOWER.lstrip("@"):
                dedup_key = f"dedup:{message.chat.id}:{message.message_id}"
                if not redis.set(dedup_key, "1", nx=True, ex=60):
                    return "OK", 200
                handle_opros_command(message, cmd)
                return "OK", 200

        if BOT_USERNAME_LOWER not in full_text.lower():
            return "OK", 200

        dedup_key = f"dedup:{message.chat.id}:{message.message_id}"
        if not redis.set(dedup_key, "1", nx=True, ex=60):
            return "OK", 200

        handle_mention(message, raw_msg)

    except Exception as e:
        print(f"Ошибка вебхука: {e}")
        traceback.print_exc()

    return "OK", 200
