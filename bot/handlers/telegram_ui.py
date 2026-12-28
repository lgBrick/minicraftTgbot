"""Вспомогательные функции отправки и редактирования сообщений в Telegram."""

from bot.clients import bot
from bot.utils import format_for_telegram_html, split_text_chunks


def edit_safe(chat_id, message_id, text):
    """Редактирует сообщение в HTML; при превышении лимита разбивает на несколько сообщений."""
    chunks = split_text_chunks(text, max_len=3900)

    first_chunk = chunks[0]
    try:
        html_text = format_for_telegram_html(first_chunk)
        if len(html_text) > 4096:
            raise ValueError("HTML text exceeds Telegram 4096 limit")
        bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=html_text, parse_mode="HTML")
    except Exception:
        bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=first_chunk[:4096])

    for extra_chunk in chunks[1:]:
        try:
            html_extra = format_for_telegram_html(extra_chunk)
            if len(html_extra) > 4096:
                raise ValueError("HTML text exceeds Telegram 4096 limit")
            bot.send_message(chat_id=chat_id, text=html_extra, parse_mode="HTML")
        except Exception:
            bot.send_message(chat_id=chat_id, text=extra_chunk[:4096])
