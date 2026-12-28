"""Чистый парсер входящих Telegram-сообщений (текст, фото, rich_message, цитаты, превью, опросы)."""

import re

from bot.config import ATTACHMENT_DESC_MAX_CHARS, BOT_USERNAME
from bot.services.polls import extract_poll_dict, format_poll_segment
from bot.utils import format_user_label, safe_text


def _get_raw_dict(message, raw_msg=None):
    """Возвращает сырой словарь сообщения (приоритет у оригинального JSON из вебхука)."""
    if isinstance(raw_msg, dict):
        return raw_msg
    if message and hasattr(message, "to_dict"):
        try:
            return message.to_dict()
        except Exception:
            pass
    return {}


def _pick_medium_file_id(photo_sizes):
    """Выбирает file_id среднего/оптимального разрешения (~800px) из массива PhotoSize."""
    if not isinstance(photo_sizes, list) or not photo_sizes:
        return None
    target = photo_sizes[-2] if len(photo_sizes) >= 2 else photo_sizes[-1]
    if isinstance(target, dict):
        return target.get("file_id")
    return getattr(target, "file_id", None)


def _extract_rich_block_segments(blocks):
    """
    Рекурсивно разбирает блоки Telegram RichMessage в упорядоченный список сегментов:
    {"type": "text", "text": "..."} и {"type": "photo", "file_id": "...", "caption": "..."}.
    """
    segments = []
    if not isinstance(blocks, list):
        return segments

    def add_text(value):
        cleaned = safe_text(value)
        if cleaned:
            segments.append({"type": "text", "text": cleaned})

    for block in blocks:
        if not isinstance(block, dict):
            add_text(block)
            continue

        b_type = safe_text(block.get("type")).lower()
        text = safe_text(block.get("text"))
        caption = safe_text(block.get("caption"))

        if b_type == "photo":
            fid = _pick_medium_file_id(block.get("photo"))
            if fid:
                segments.append({"type": "photo", "file_id": fid, "caption": caption})
            elif caption:
                add_text(caption)
        elif b_type == "heading":
            if text:
                add_text(f"**{text}**")
        elif b_type == "code":
            if text:
                add_text(f"```\n{text}\n```")
        elif b_type == "list":
            items = block.get("items")
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        add_text(item)
                        continue
                    label = safe_text(item.get("label")) or "•"
                    item_segs = _extract_rich_block_segments(item.get("blocks", []))
                    if not item_segs:
                        item_text = safe_text(item.get("text"))
                        if item_text:
                            add_text(f"{label} {item_text}")
                    else:
                        labeled = False
                        for seg in item_segs:
                            if seg["type"] == "text" and not labeled:
                                segments.append({"type": "text", "text": f"{label} {seg['text']}"})
                                labeled = True
                            else:
                                segments.append(seg)
        elif b_type == "table":
            rows_lines = []
            rows = block.get("rows")
            if isinstance(rows, list):
                for row in rows:
                    cells = row.get("cells", []) if isinstance(row, dict) else row
                    if not isinstance(cells, list):
                        continue
                    row_texts = []
                    for cell in cells:
                        if isinstance(cell, dict):
                            cell_segs = _extract_rich_block_segments(cell.get("blocks", []))
                            if cell_segs:
                                c_text = " ".join(
                                    s["text"] if s["type"] == "text" else (s.get("caption") or "[Фото]")
                                    for s in cell_segs
                                )
                            else:
                                c_text = safe_text(cell)
                        else:
                            c_text = safe_text(cell)
                        row_texts.append(c_text.replace("\n", " ").strip())
                    if any(row_texts):
                        rows_lines.append(" | ".join(row_texts))
            if rows_lines:
                add_text("\n".join(rows_lines))
        elif b_type == "details":
            summary = safe_text(block.get("summary"))
            if summary:
                add_text(summary)
            segments.extend(_extract_rich_block_segments(block.get("blocks", [])))
        else:
            if text or caption:
                add_text(text or caption)
            if "blocks" in block:
                segments.extend(_extract_rich_block_segments(block.get("blocks")))

    return segments


def extract_message_segments(message, raw_msg=None, strip_bot_mention=False, votes_loader=None):
    """
    Извлекает упорядоченные текстовые и фото-сегменты из обычного сообщения,
    встроенной статьи (rich_message), цитаты, превью, опроса и вложений.
    votes_loader: опциональная функция (poll_id) -> {option_idx: [names...]} для открытых опросов.
    """
    if not message and not raw_msg:
        return []

    raw_dict = _get_raw_dict(message, raw_msg)
    segments = []

    main_text = safe_text(
        (getattr(message, "text", None) or getattr(message, "caption", None)) if message else None
    )
    if not main_text:
        main_text = safe_text(raw_dict.get("text") or raw_dict.get("caption"))
    if main_text:
        segments.append({"type": "text", "text": main_text})

    # Обычное фото сообщения
    msg_photo_fid = _pick_medium_file_id(getattr(message, "photo", None)) if message else None
    if not msg_photo_fid:
        msg_photo_fid = _pick_medium_file_id(raw_dict.get("photo"))
    if msg_photo_fid:
        segments.append({"type": "photo", "file_id": msg_photo_fid, "caption": ""})

    # Встроенная статья Telegram (rich_message)
    rich = raw_dict.get("rich_message")
    if isinstance(rich, dict):
        try:
            rich_segs = _extract_rich_block_segments(rich.get("blocks", []))
            segments.extend(rich_segs)
            if rich.get("is_partial"):
                segments.append({
                    "type": "text",
                    "text": "[Статья слишком длинная — Telegram передал боту только начало]",
                })
        except Exception as e:
            print(f"Ошибка парсинга rich_message: {e}")

    # Выделенная цитата
    quote = getattr(message, "quote", None) if message else None
    quote_text = safe_text(getattr(quote, "text", None) or (raw_dict.get("quote") or {}).get("text"))
    if quote_text:
        segments.append({"type": "text", "text": f"[Выделенный фрагмент]: {quote_text}"})

    # Превью ссылки
    seen_urls = set()
    link_preview = getattr(message, "link_preview_options", None) if message else None
    preview_url = safe_text(
        getattr(link_preview, "url", None) or (raw_dict.get("link_preview_options") or {}).get("url")
    )
    if preview_url:
        seen_urls.add(preview_url)
        if preview_url not in main_text:
            segments.append({"type": "text", "text": f"[Ссылка]: {preview_url}"})

    # Прочие вложения (без дублирования ссылок и длинных описаний)
    seen_attachments = set()
    for key in ("article", "web_page", "story"):
        block = raw_dict.get(key)
        if isinstance(block, dict):
            title = safe_text(block.get("title"))
            desc = safe_text(block.get("description") or block.get("text"))
            if len(desc) > ATTACHMENT_DESC_MAX_CHARS:
                desc = desc[:ATTACHMENT_DESC_MAX_CHARS].rstrip() + "…"
            url = safe_text(block.get("url"))

            include_url = url if (url and url not in main_text and url not in seen_urls) else ""
            if url:
                seen_urls.add(url)

            content_sig = (title, desc)
            if content_sig in seen_attachments:
                title, desc = "", ""
            elif title or desc:
                seen_attachments.add(content_sig)

            extra = " — ".join(x for x in (title, desc, include_url) if x)
            if extra and extra not in main_text:
                segments.append({"type": "text", "text": f"[Вложение {key}]: {extra}"})

    # Опрос Telegram (poll)
    poll_dict = extract_poll_dict(message, raw_dict)
    if poll_dict:
        poll_id = poll_dict.get("id")
        is_anonymous = bool(poll_dict.get("is_anonymous", True))
        votes = votes_loader(poll_id) if (votes_loader and poll_id and not is_anonymous) else {}
        poll_text = format_poll_segment(poll_dict, votes_by_option=votes)
        if poll_text:
            segments.append({"type": "text", "text": poll_text, "is_poll": True})

    if strip_bot_mention:
        cleaned_segments = []
        for seg in segments:
            if seg["type"] == "text" and not seg.get("is_poll"):
                cleaned = re.sub(re.escape(BOT_USERNAME), "", seg["text"], flags=re.IGNORECASE).strip()
                if cleaned:
                    cleaned_segments.append({"type": "text", "text": cleaned})
            elif seg["type"] == "text":
                cleaned_segments.append(seg)
            else:
                caption = re.sub(re.escape(BOT_USERNAME), "", seg.get("caption") or "", flags=re.IGNORECASE).strip()
                cleaned_segments.append({**seg, "caption": caption})
        return cleaned_segments

    return segments


def segments_to_plain_text(segments):
    """Собирает весь текст (включая подписи к фото) из сегментов для проверок и поиска упоминаний."""
    parts = []
    for seg in segments:
        if seg["type"] == "text" and seg.get("text"):
            parts.append(seg["text"])
        elif seg["type"] == "photo" and seg.get("caption"):
            parts.append(seg["caption"])
    return "\n".join(parts).strip()


def extract_trigger_text(message, raw_msg=None):
    """
    Быстро извлекает только собственный текст сообщения (text/caption, quote, rich_message)
    для проверки команд и @упоминания — без чтения превью, опросов и лишних запросов в Redis.
    """
    if not message and not raw_msg:
        return ""

    raw_dict = _get_raw_dict(message, raw_msg)
    parts = []

    main_text = safe_text(
        (getattr(message, "text", None) or getattr(message, "caption", None)) if message else None
    )
    if not main_text:
        main_text = safe_text(raw_dict.get("text") or raw_dict.get("caption"))
    if main_text:
        parts.append(main_text)

    quote = getattr(message, "quote", None) if message else None
    quote_text = safe_text(getattr(quote, "text", None) or (raw_dict.get("quote") or {}).get("text"))
    if quote_text:
        parts.append(quote_text)

    rich = raw_dict.get("rich_message")
    if isinstance(rich, dict):
        try:
            rich_text = segments_to_plain_text(_extract_rich_block_segments(rich.get("blocks", [])))
            if rich_text:
                parts.append(rich_text)
        except Exception:
            pass

    return "\n".join(parts).strip()


def get_user_label(user):
    return format_user_label(user)


def is_real_reply(message):
    if not message or message.reply_to_message is None:
        return False
    thread_id = getattr(message, "message_thread_id", None)
    if thread_id is not None and message.reply_to_message.message_id == thread_id:
        return False
    return True
