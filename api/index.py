import json
import os
import re
import sys
import traceback

import telebot
from flask import Flask, request

# Гарантируем доступность корневого пакета bot/ независимо от текущей рабочей директории
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from bot.config import (  # noqa: E402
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

# === ВЕБХУК FLASK ДЛЯ VERCEL ===

app = Flask(__name__)


@app.route("/", methods=["POST"])
@app.route("/api/index.py", methods=["POST"])
def webhook():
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
