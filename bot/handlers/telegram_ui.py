"""Вспомогательные функции отправки и редактирования сообщений в Telegram."""

from bot.clients import bot
from bot.utils import format_for_telegram_html, split_text_chunks


def edit_safe(chat_id, message_id, text, reply_markup=None):
    """Редактирует сообщение в HTML; при превышении лимита разбивает на несколько сообщений."""
    chunks = split_text_chunks(text, max_len=3900)
    is_single = len(chunks) == 1

    first_chunk = chunks[0]
    first_kwargs = {"reply_markup": reply_markup} if (reply_markup and is_single) else {}
    try:
        html_text = format_for_telegram_html(first_chunk)
        if len(html_text) > 4096:
            raise ValueError("HTML text exceeds Telegram 4096 limit")
        bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=html_text,
            parse_mode="HTML",
            **first_kwargs,
        )
    except Exception:
        bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=first_chunk[:4096],
            **first_kwargs,
        )

    for idx, extra_chunk in enumerate(chunks[1:], start=1):
        is_last = idx == len(chunks) - 1
        extra_kwargs = {"reply_markup": reply_markup} if (reply_markup and is_last) else {}
        try:
            html_extra = format_for_telegram_html(extra_chunk)
            if len(html_extra) > 4096:
                raise ValueError("HTML text exceeds Telegram 4096 limit")
            bot.send_message(chat_id=chat_id, text=html_extra, parse_mode="HTML", **extra_kwargs)
        except Exception:
            bot.send_message(chat_id=chat_id, text=extra_chunk[:4096], **extra_kwargs)
