"""Параллельная загрузка фото из Telegram и сборка мультимодального payload для DeepSeek."""

import base64
from concurrent.futures import ThreadPoolExecutor

from bot.clients import bot
from bot.config import MAX_PHOTOS, PHOTO_DOWNLOAD_WORKERS, PROMPT_MAX_CHARS


def _download_single_photo(file_id):
    try:
        file_info = bot.get_file(file_id)
        downloaded = bot.download_file(file_info.file_path)
        return file_id, base64.b64encode(downloaded).decode("utf-8")
    except Exception as e:
        print(f"Ошибка загрузки фото {file_id}: {e}")
        return file_id, None


def download_photos_parallel(file_ids):
    """Параллельно скачивает уникальные фото из Telegram и возвращает словарь {file_id: base64}."""
    unique_ids = list(dict.fromkeys(fid for fid in file_ids if fid))
    if not unique_ids:
        return {}

    workers = min(PHOTO_DOWNLOAD_WORKERS, len(unique_ids))
    results = {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for fid, b64 in executor.map(_download_single_photo, unique_ids):
            if b64:
                results[fid] = b64
    return results


def build_multimodal_payload(segments, max_photos=MAX_PHOTOS, max_text_chars=PROMPT_MAX_CHARS):
    """
    Превращает упорядоченные сегменты в:
    1) content для DeepSeek API (чередование текста с маркерами [Фото #N] и самих изображений);
    2) text_for_history — текстовую версию с маркерами [Фото #N] для сохранения в Redis.
    """
    photo_ids_to_fetch = []
    seen_fetch_ids = set()
    for seg in segments:
        if seg["type"] == "photo":
            fid = seg.get("file_id")
            if fid and fid not in seen_fetch_ids and len(photo_ids_to_fetch) < max_photos:
                photo_ids_to_fetch.append(fid)
                seen_fetch_ids.add(fid)

    downloaded_map = download_photos_parallel(photo_ids_to_fetch)

    content_blocks = []
    text_buffer = []
    history_lines = []
    photo_index = 0
    attached_photos = 0
    seen_photo_index = {}
    remaining_chars = max_text_chars

    def flush_text_buffer():
        if text_buffer:
            chunk = "\n".join(text_buffer).strip()
            if chunk:
                content_blocks.append({"type": "text", "text": chunk})
            text_buffer.clear()

    def append_model_text(value):
        nonlocal remaining_chars
        if not value or remaining_chars <= 0:
            return
        if len(value) <= remaining_chars:
            text_buffer.append(value)
            remaining_chars -= len(value)
        else:
            text_buffer.append(value[:remaining_chars].rstrip() + "… [обрезано]")
            remaining_chars = 0

    for seg in segments:
        if seg["type"] == "text":
            append_model_text(seg["text"])
            if not seg.get("skip_history"):
                history_lines.append(seg["text"])
        elif seg["type"] == "photo":
            fid = seg.get("file_id")
            caption = (seg.get("caption") or "").strip()

            if fid and fid in seen_photo_index:
                orig_idx = seen_photo_index[fid]
                marker = f"[Повтор Фото #{orig_idx}: {caption}]" if caption else f"[Повтор Фото #{orig_idx}]"
                text_buffer.append(marker)
                if not seg.get("skip_history"):
                    history_lines.append(marker)
                continue

            photo_index += 1
            label_base = f"Фото #{photo_index}: {caption}" if caption else f"Фото #{photo_index}"

            if photo_index > max_photos:
                marker = f"[{label_base} — не загружено из-за лимита {max_photos} фото]"
                text_buffer.append(marker)
                if not seg.get("skip_history"):
                    history_lines.append(marker)
                continue

            b64 = downloaded_map.get(fid)
            if not b64:
                marker = f"[{label_base} — не удалось загрузить]"
                text_buffer.append(marker)
                if not seg.get("skip_history"):
                    history_lines.append(marker)
                continue

            if fid:
                seen_photo_index[fid] = photo_index

            marker = f"[{label_base}]"
            text_buffer.append(marker)
            if not seg.get("skip_history"):
                history_lines.append(marker)
            flush_text_buffer()

            content_blocks.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "auto"},
            })
            attached_photos += 1

    flush_text_buffer()
    text_for_history = "\n".join(history_lines).strip()

    if attached_photos == 0:
        plain_for_model = "\n".join(
            b["text"] for b in content_blocks if b.get("type") == "text"
        ).strip()
        return plain_for_model, text_for_history

    return content_blocks, text_for_history
