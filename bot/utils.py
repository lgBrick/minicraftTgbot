"""Чистые строковые и форматирующие утилиты (только stdlib)."""

import html
import re


def safe_text(val):
    """Безопасно извлекает строку из str, dict (TextWithEntities/RichText) или list без AttributeError."""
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


def format_user_label(user):
    """Форматирует имя пользователя из объекта telebot User или словаря Telegram JSON."""
    if user is None:
        return "Неизвестный"
    if isinstance(user, dict):
        first = (user.get("first_name") or "").strip()
        last = (user.get("last_name") or "").strip()
        username = (user.get("username") or "").strip()
    else:
        first = (getattr(user, "first_name", None) or "").strip()
        last = (getattr(user, "last_name", None) or "").strip()
        username = (getattr(user, "username", None) or "").strip()

    if username:
        return f"{first} (@{username})" if first else f"@{username}"
    full_name = f"{first} {last}".strip()
    return full_name or "Чувак"


def format_chat_title(chat):
    """Форматирует человекочитаемое имя чата из объекта telebot Chat или словаря Telegram JSON."""
    if chat is None:
        return "Без названия"
    if isinstance(chat, dict):
        title = (chat.get("title") or "").strip()
        first = (chat.get("first_name") or "").strip()
        last = (chat.get("last_name") or "").strip()
        username = (chat.get("username") or "").strip()
        chat_id = chat.get("id", "")
    else:
        title = (getattr(chat, "title", None) or "").strip()
        first = (getattr(chat, "first_name", None) or "").strip()
        last = (getattr(chat, "last_name", None) or "").strip()
        username = (getattr(chat, "username", None) or "").strip()
        chat_id = getattr(chat, "id", "")

    if title:
        return title
    full_name = f"{first} {last}".strip()
    if full_name and username:
        return f"{full_name} (@{username})"
    if full_name:
        return full_name
    if username:
        return f"@{username}"
    return f"Чат {chat_id}".strip()


def format_for_telegram_html(text):
    """Переводит разметку модели в надёжный HTML для Telegram (включая сворачиваемые цитаты)."""
    escaped = html.escape(text)
    escaped = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"<b>\1</b>", escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(
        r"\[QUOTE\](.*?)\[/QUOTE\]",
        lambda m: f"<blockquote expandable>{m.group(1).strip()}</blockquote>",
        escaped,
        flags=re.DOTALL,
    )
    return escaped


def split_text_chunks(text, max_len=3900):
    """Разбивает длинный текст на части по переносам строк (лимит Telegram — 4096 символов)."""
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
