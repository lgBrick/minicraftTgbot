"""Обработчики опросов Telegram (/opros, poll_answer, отправка опросов)."""

import re

from bot.clients import bot
from bot.services.polls import parse_opros_command
from bot.storage.chat_store import save_chat_meta
from bot.storage.poll_store import save_poll_meta, save_poll_vote
from bot.utils import format_user_label, safe_text


def handle_poll_answer(raw_poll_answer):
    """Обрабатывает событие poll_answer и сохраняет голос участника в Redis (0 запросов к DeepSeek)."""
    poll_id = raw_poll_answer.get("poll_id")
    if not poll_id:
        return

    user = raw_poll_answer.get("user")
    voter_chat = raw_poll_answer.get("voter_chat")
    if isinstance(user, dict) and user.get("id") is not None:
        voter_key = f"u:{user['id']}"
        voter_label = format_user_label(user)
    elif isinstance(voter_chat, dict) and voter_chat.get("id") is not None:
        voter_key = f"c:{voter_chat['id']}"
        title = safe_text(voter_chat.get("title"))
        username = (voter_chat.get("username") or "").strip()
        voter_label = title or (f"@{username}" if username else "Канал/Чат")
    else:
        return

    option_ids = [
        int(oid) for oid in (raw_poll_answer.get("option_ids") or [])
        if isinstance(oid, int) or (isinstance(oid, str) and oid.isdigit())
    ]
    save_poll_vote(poll_id, voter_key, voter_label, option_ids)


def send_poll_and_save(chat_id, spec, reply_to_message_id=None, message_thread_id=None):
    """Отправляет опрос в Telegram и сохраняет метаданные в Redis."""
    kwargs = {
        "chat_id": chat_id,
        "question": spec["question"],
        "options": spec["options"],
        "is_anonymous": spec["is_anonymous"],
        "type": spec["type"],
        "allows_multiple_answers": spec["allows_multiple_answers"],
    }
    if reply_to_message_id:
        kwargs["reply_to_message_id"] = reply_to_message_id
    if message_thread_id is not None:
        kwargs["message_thread_id"] = message_thread_id
    if spec["type"] == "quiz" and spec.get("correct_option_id") is not None:
        kwargs["correct_option_id"] = spec["correct_option_id"]
        if spec.get("explanation"):
            kwargs["explanation"] = spec["explanation"]

    sent_poll = bot.send_poll(**kwargs)
    poll_obj = getattr(sent_poll, "poll", None)
    poll_id = getattr(poll_obj, "id", None)
    if poll_id:
        save_poll_meta(poll_id, chat_id, spec)
    return sent_poll


def handle_opros_command(message, full_text):
    spec, err_html = parse_opros_command(full_text)
    if err_html:
        try:
            bot.reply_to(message, err_html, parse_mode="HTML")
        except Exception:
            bot.reply_to(message, re.sub(r"<[^>]+>", "", err_html))
        return

    try:
        save_chat_meta(message.chat)
        send_poll_and_save(
            chat_id=message.chat.id,
            spec=spec,
            reply_to_message_id=message.message_id,
            message_thread_id=getattr(message, "message_thread_id", None),
        )
    except Exception as e:
        bot.reply_to(message, f"❌ Не удалось создать опрос в Telegram: {str(e)[:120]}")
