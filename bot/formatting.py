import html
import re

from bot.config import bot


def safe_text(val):
    """Безопасно извлекает строку из str, dict (TextWithEntities/RichText) или list без AttributeError"""
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, dict):
        for key in ("text", "caption", "summary", "title", "description"):
            if key in val and val[key]:
                extracted = safe_text(val[key])
                if extracted:
                    return extracted
        return ""
    if isinstance(val, list):
        parts = [safe_text(item) for item in val]
        return " ".join(p for p in parts if p).strip()
    return str(val).strip()


def format_for_telegram_html(text):
    """Переводит разметку в надёжный HTML для Telegram (включая сворачиваемые цитаты)"""
    escaped = html.escape(text)
    escaped = re.sub(r'(?m)^#{1,6}\s+(.+)$', r'<b>\1</b>', escaped)
    escaped = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', escaped)
    escaped = re.sub(r'`([^`]+)`', r'<code>\1</code>', escaped)
    escaped = re.sub(
        r'\[QUOTE\](.*?)\[/QUOTE\]',
        lambda m: f'<blockquote expandable>{m.group(1).strip()}</blockquote>',
        escaped,
        flags=re.DOTALL
    )
    return escaped


def split_text_chunks(text, max_len=3900):
    """Разбивает длинный текст на части по переносам строк, чтобы не превысить лимит Telegram (4096)"""
    if len(text) <= max_len:
        return [text]
    chunks = []
    while len(text) > max_len:
        split_at = text.rfind("\n", 0, max_len)
        if split_at == -1:
            split_at = max_len
        chunks.append(text[:split_at].strip())
        text = text[split_at:].strip()
    if text:
        chunks.append(text)
    return chunks


def edit_safe(chat_id, message_id, text):
    """Редактирует сообщение в HTML; при превышении лимита разбивает на несколько сообщений"""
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
