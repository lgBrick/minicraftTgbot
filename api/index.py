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

from bot.clients import redis  # noqa: E402
from bot.config import (  # noqa: E402
    ADMIN_CMD,
    ADMIN_ID,
    BOT_USERNAME_LOWER,
    DEDUP_TTL_SECONDS,
    DEEPSEEK_API_KEY,
    GAMES_CMD,
    HELP_CMD,
    OPROS_CMD,
    SECRET_CLEAR_CMD,
    SECRET_STATS_CMD,
    TG_TOKEN,
    WEBHOOK_SECRET,
)
from bot.handlers.admin import (  # noqa: E402
    handle_admin_command,
    handle_clear_db,
    handle_db_stats,
)
from bot.handlers.games import handle_games_command  # noqa: E402
from bot.handlers.help import handle_help_command  # noqa: E402
from bot.handlers.mention import handle_mention  # noqa: E402
from bot.handlers.polls import handle_opros_command, handle_poll_answer  # noqa: E402
from bot.keys import dedup_key  # noqa: E402
from bot.services.admin_core import (  # noqa: E402
    build_admin_overview,
    delete_chats_data,
    fetch_deepseek_balance,
    validate_telegram_init_data,
)
from bot.services.games import is_quick_games_request  # noqa: E402
from bot.services.parser import extract_trigger_text  # noqa: E402
from bot.storage.redis_helpers import UpstashSdkAdapter  # noqa: E402

# === ВЕБХУК FLASK И ADMIN API ДЛЯ VERCEL ===

MINIAPP_DIR = os.path.join(ROOT_DIR, "public", "miniapp")
BOT_HANDLE = BOT_USERNAME_LOWER.lstrip("@")
OPROS_CMD_PATTERN = re.compile(
    rf"^{re.escape(OPROS_CMD)}(?:@([a-z0-9_]+))?(?:\s|$)",
    flags=re.IGNORECASE,
)
ADMIN_CMD_PATTERN = re.compile(
    rf"^{re.escape(ADMIN_CMD)}(?:@{re.escape(BOT_HANDLE)})?$",
    flags=re.IGNORECASE,
)
GAMES_CMD_PATTERN = re.compile(
    rf"^{re.escape(GAMES_CMD)}(?:@([a-z0-9_]+))?(?:\s|$)",
    flags=re.IGNORECASE,
)
HELP_CMD_PATTERN = re.compile(
    rf"^{re.escape(HELP_CMD)}(?:@([a-z0-9_]+))?(?:\s|$)",
    flags=re.IGNORECASE,
)
START_GAMES_PATTERN = re.compile(
    rf"^/start(?:@{re.escape(BOT_HANDLE)})?\s+games$",
    flags=re.IGNORECASE,
)

app = Flask(__name__)
_redis_adapter = UpstashSdkAdapter(redis)


def _is_first_delivery(chat_id, message_id):
    """Возвращает True только для первой доставки сообщения (защита от повторов Telegram)."""
    return bool(redis.set(dedup_key(chat_id, message_id), "1", nx=True, ex=DEDUP_TTL_SECONDS))


def _require_admin():
    """Проверяет Telegram initData из заголовка и убеждается, что запрос от ADMIN_ID."""
    init_data = request.headers.get("X-Telegram-Init-Data") or ""
    ok, user, err = validate_telegram_init_data(init_data, TG_TOKEN, ADMIN_ID)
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


@app.route("/miniapp/<path:filename>", methods=["GET"])
def serve_miniapp_asset(filename):
    return send_from_directory(MINIAPP_DIR, filename)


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
        data = build_admin_overview(
            _redis_adapter,
            deepseek_key=DEEPSEEK_API_KEY,
            tg_token=TG_TOKEN,
            enable_hydration=True,
            max_hydrate=5,
            balance_timeout=8,
        )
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
    return jsonify(fetch_deepseek_balance(DEEPSEEK_API_KEY, timeout=8)), 200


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
        result = delete_chats_data(_redis_adapter, mode=mode, chat_ids=chat_ids, clear_usage=clear_usage)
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
        raw_update = json.loads(request.get_data().decode("utf-8"))

        # Событие голосования в открытом опросе — сохраняем ники в Redis без обращения к DeepSeek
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
            if ADMIN_CMD_PATTERN.match(cmd):
                handle_admin_command(message, request_base_url=request.host_url)
                return "OK", 200
            if START_GAMES_PATTERN.match(cmd):
                if _is_first_delivery(message.chat.id, message.message_id):
                    handle_games_command(message)
                return "OK", 200

        help_match = HELP_CMD_PATTERN.match(cmd)
        if help_match:
            target_bot = (help_match.group(1) or "").lower()
            if (not target_bot or target_bot == BOT_HANDLE) and _is_first_delivery(message.chat.id, message.message_id):
                handle_help_command(message)
            return "OK", 200

        games_match = GAMES_CMD_PATTERN.match(cmd)
        if games_match:
            target_bot = (games_match.group(1) or "").lower()
            if (not target_bot or target_bot == BOT_HANDLE) and _is_first_delivery(message.chat.id, message.message_id):
                handle_games_command(message)
            return "OK", 200

        opros_match = OPROS_CMD_PATTERN.match(cmd)
        if opros_match:
            target_bot = (opros_match.group(1) or "").lower()
            if (not target_bot or target_bot == BOT_HANDLE) and _is_first_delivery(message.chat.id, message.message_id):
                handle_opros_command(message, cmd)
            return "OK", 200

        if BOT_USERNAME_LOWER not in full_text.lower():
            return "OK", 200

        if not _is_first_delivery(message.chat.id, message.message_id):
            return "OK", 200

        if is_quick_games_request(full_text):
            handle_games_command(message)
            return "OK", 200

        handle_mention(message, raw_msg)

    except Exception as e:
        print(f"Ошибка вебхука: {e}")
        traceback.print_exc()

    return "OK", 200
