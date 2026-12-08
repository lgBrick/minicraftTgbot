import os
import re
import json
import html
import base64
import random
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

import telebot
from openai import OpenAI
from flask import Flask, request
from upstash_redis import Redis

# === КОНФИГУРАЦИЯ ===
TG_TOKEN = os.getenv("TELEGRAM_TOKEN")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")
SECRET_CLEAR_CMD = "/clear_all"
SECRET_STATS_CMD = "/db_stats"
ADMIN_ID = 1165862896

BOT_USERNAME = "@minicraftTg_bot"
BOT_USERNAME_LOWER = BOT_USERNAME.lower()
MODEL_NAME = "deepseek-flash"

# Пакетная очистка истории для сохранения автокэша DeepSeek (Prefix Caching)
HISTORY_MAX = 48               # Порог, при котором режем историю (24 пар)
HISTORY_KEEP = 24              # Сколько оставляем после среза (12 пар)
HISTORY_ITEM_MAX_CHARS = 1500  # Обрезка «простыней» перед записью в Redis
MAX_OUTPUT_TOKENS = 1500
MAX_PHOTOS = 30                # Лимит фото за один запрос (для длинных гайдов со скриншотами)
PHOTO_DOWNLOAD_WORKERS = 8     # Потоки для параллельной загрузки фото из Telegram

bot = telebot.TeleBot(TG_TOKEN, threaded=False)

client = OpenAI(
    api_key=DEEPSEEK_API_KEY,
    base_url="https://api.deepseek.com",
    timeout=45.0  # Запас 15 сек до maxDuration: 60 в vercel.json
)

redis = Redis(
    url=os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL"),
    token=os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")
)

# 100% статичный системный промпт — не менять динамически, чтобы работал автокэш DeepSeek
SYSTEM_PROMPT = """Ты — свой пацан в телеге. Отвечаешь честно, по делу и без лишней сладости.

Правила общения:
- Ты общаешься в групповом чате с разными людьми. Перед каждым сообщением указано время [Время: ...] и автор [Автор: Имя (@username)]. Всегда обращай внимание, кто именно написал сообщение, и не путай участников между собой.
- История переписки дана для контекста — опирайся на неё там, где это уместно, и не приплетай старые темы к новым вопросам без повода.
- Если пользователь ответил реплаем на чужое сообщение — опирайся в первую очередь на него; если там нет ответа, отвечай сам.
- Говори прямо и по существу, без воды.
- Можно легко подъебать или подколоть, если это в тему.
- Мат используй, когда уместно — не форсируй и не сыпь им через слово.
- Живой сленг как в обычном мужском чате.
- Не будь токсичным и не унижай, но и добреньким придурком тоже не прикидывайся.
- Никаких «я ИИ», «как языковая модель», «к сожалению» и прочей хуйни.
- ПОИСК: не отвечай по памяти на вопросы про свежие новости, расписания, релизы, курсы, погоду или актуальные факты. Используй встроенный поиск (deepseek_web_search), перепроверяй свежие даты и не спрашивай разрешения погуглить — просто ищи и выдавай точный ответ. Если в сообщении есть ссылка — прочитай её через deepseek_read_url.
- ВРЕМЯ: время последнего сообщения пользователя — это текущее время «сейчас» по МСК (UTC+3). При переводе времени из других поясов в МСК используй точные сдвиги: UTC (+3ч), CET (+2ч), CEST (+1ч), EST/зимой ET (+8ч), EDT/летом ET (+7ч), PST/зимой PT (+11ч), PDT/летом PT (+10ч). Всегда указывай исходное время и часовой пояс из источника в скобках, например: «19:20 МСК (11:20 EST)», и проверяй переход через полночь.
- ФОРМАТИРОВАНИЕ ДЛЯ TELEGRAM: категорически запрещено использовать Markdown-таблицы (символы |) и заголовки с решётками (###). Оформляй списки аккуратно через • или —, важное выделяй жирным через **текст**. Если ответ получается длинным (больше 10–12 строк, гайд или подробный список) — оборачивай длинную часть в сворачиваемую цитату через теги [QUOTE]...[/QUOTE], чтобы не засорять чат."""

# Быстрый встроенный поиск и чтение ссылок без тяжёлых размышлений
DEEPSEEK_EXTRA_BODY = {
    "thinking": {"type": "disabled"},
    "tools": [
        {"type": "deepseek_web_search"},
        {"type": "deepseek_read_url"}
    ]
}

THINKING_PHRASES = [
    "Ща, секунду...",
    "Ок, дай подумать...",
    "Сейчас разберёмся...",
    "Типичный ответ НПС",
    "Ну и говно вопрос...",
    "Интересный факт, я всегда покупаю парты, потому что...",
    "Погоди, ща выдам...",
    "Секунду, мозги включаю..."
]


# === ПАРСИНГ СООБЩЕНИЙ И ВСТРОЕННЫХ СТАТЕЙ (RICH MESSAGE) ===

def _safe_text(val):
    """Безопасно извлекает строку из str, dict (TextWithEntities/RichText) или list без AttributeError"""
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, dict):
        for key in ("text", "caption", "summary", "title", "description"):
            if key in val and val[key]:
                extracted = _safe_text(val[key])
                if extracted:
                    return extracted
        return ""
    if isinstance(val, list):
        parts = [_safe_text(item) for item in val]
        return " ".join(p for p in parts if p).strip()
    return str(val).strip()


def _get_raw_dict(message, raw_msg=None):
    """Возвращает сырой словарь сообщения (приоритет у оригинального JSON из вебхука)"""
    if isinstance(raw_msg, dict):
        return raw_msg
    if message and hasattr(message, "to_dict"):
        try:
            return message.to_dict()
        except Exception:
            pass
    return {}


def _pick_medium_file_id(photo_sizes):
    """Выбирает file_id среднего/оптимального разрешения (~800px) из массива PhotoSize"""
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
    Сохраняет точное положение каждой картинки относительно текста.
    """
    segments = []
    if not isinstance(blocks, list):
        return segments

    def add_text(value):
        cleaned = _safe_text(value)
        if cleaned:
            segments.append({"type": "text", "text": cleaned})

    for block in blocks:
        if not isinstance(block, dict):
            add_text(block)
            continue

        b_type = _safe_text(block.get("type")).lower()
        text = _safe_text(block.get("text"))
        caption = _safe_text(block.get("caption"))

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
                    label = _safe_text(item.get("label")) or "•"
                    item_segs = _extract_rich_block_segments(item.get("blocks", []))
                    if not item_segs:
                        item_text = _safe_text(item.get("text"))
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
                                c_text = _safe_text(cell)
                        else:
                            c_text = _safe_text(cell)
                        row_texts.append(c_text.replace("\n", " ").strip())
                    if any(row_texts):
                        rows_lines.append(" | ".join(row_texts))
            if rows_lines:
                add_text("\n".join(rows_lines))
        elif b_type == "details":
            summary = _safe_text(block.get("summary"))
            if summary:
                add_text(summary)
            segments.extend(_extract_rich_block_segments(block.get("blocks", [])))
        else:
            if text or caption:
                add_text(text or caption)
            if "blocks" in block:
                segments.extend(_extract_rich_block_segments(block.get("blocks")))

    return segments


def extract_message_segments(message, raw_msg=None, strip_bot_mention=False):
    """
    Извлекает упорядоченные текстовые и фото-сегменты из обычного сообщения,
    встроенной статьи (rich_message), цитаты, превью и вложений.
    """
    if not message and not raw_msg:
        return []

    raw_dict = _get_raw_dict(message, raw_msg)
    segments = []

    main_text = _safe_text(
        (getattr(message, "text", None) or getattr(message, "caption", None)) if message else None
    )
    if not main_text:
        main_text = _safe_text(raw_dict.get("text") or raw_dict.get("caption"))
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
                    "text": "[Статья слишком длинная — Telegram передал боту только начало]"
                })
        except Exception as e:
            print(f"Ошибка парсинга rich_message: {e}")

    # Выделенная цитата
    quote = getattr(message, "quote", None) if message else None
    quote_text = _safe_text(getattr(quote, "text", None) or (raw_dict.get("quote") or {}).get("text"))
    if quote_text:
        segments.append({"type": "text", "text": f"[Выделенный фрагмент]: {quote_text}"})

    # Превью ссылки
    link_preview = getattr(message, "link_preview_options", None) if message else None
    preview_url = _safe_text(
        getattr(link_preview, "url", None) or (raw_dict.get("link_preview_options") or {}).get("url")
    )
    if preview_url and preview_url not in main_text:
        segments.append({"type": "text", "text": f"[Ссылка]: {preview_url}"})

    # Прочие вложения
    for key in ("article", "web_page", "story"):
        block = raw_dict.get(key)
        if isinstance(block, dict):
            title = _safe_text(block.get("title"))
            desc = _safe_text(block.get("description") or block.get("text"))
            url = _safe_text(block.get("url"))
            extra = " — ".join(x for x in (title, desc, url) if x)
            if extra and extra not in main_text:
                segments.append({"type": "text", "text": f"[Данные из вложения {key}]: {extra}"})

    if strip_bot_mention:
        cleaned_segments = []
        for seg in segments:
            if seg["type"] == "text":
                cleaned = re.sub(re.escape(BOT_USERNAME), "", seg["text"], flags=re.IGNORECASE).strip()
                if cleaned:
                    cleaned_segments.append({"type": "text", "text": cleaned})
            else:
                caption = re.sub(re.escape(BOT_USERNAME), "", seg.get("caption") or "", flags=re.IGNORECASE).strip()
                cleaned_segments.append({**seg, "caption": caption})
        return cleaned_segments

    return segments


def segments_to_plain_text(segments):
    """Собирает весь текст (включая подписи к фото) из сегментов для проверок и поиска упоминаний"""
    parts = []
    for seg in segments:
        if seg["type"] == "text" and seg.get("text"):
            parts.append(seg["text"])
        elif seg["type"] == "photo" and seg.get("caption"):
            parts.append(seg["caption"])
    return "\n".join(parts).strip()


def extract_full_text(message, raw_msg=None):
    return segments_to_plain_text(extract_message_segments(message, raw_msg))


def get_user_label(user):
    if not user:
        return "Неизвестный"
    name = user.first_name or ""
    if user.last_name:
        name = f"{name} {user.last_name}".strip()
    if user.username:
        return f"{name} (@{user.username})" if name else f"@{user.username}"
    return name or "Чувак"


def is_real_reply(message):
    if not message or message.reply_to_message is None:
        return False
    thread_id = getattr(message, "message_thread_id", None)
    if thread_id is not None and message.reply_to_message.message_id == thread_id:
        return False
    return True


def _download_single_photo(file_id):
    try:
        file_info = bot.get_file(file_id)
        downloaded = bot.download_file(file_info.file_path)
        return file_id, base64.b64encode(downloaded).decode("utf-8")
    except Exception as e:
        print(f"Ошибка загрузки фото {file_id}: {e}")
        return file_id, None


def download_photos_parallel(file_ids):
    """Параллельно скачивает уникальные фото из Telegram и возвращает словарь {file_id: base64}"""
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


def build_multimodal_payload(segments, max_photos=MAX_PHOTOS):
    """
    Превращает упорядоченные сегменты в:
    1) content для DeepSeek API (чередование текста с маркерами [Фото #N] и самих изображений);
    2) text_for_history — текстовую версию с маркерами [Фото #N] для сохранения в Redis.
    """
    photo_ids_to_fetch = []
    photo_seen = 0
    for seg in segments:
        if seg["type"] == "photo":
            photo_seen += 1
            if photo_seen <= max_photos:
                photo_ids_to_fetch.append(seg["file_id"])

    downloaded_map = download_photos_parallel(photo_ids_to_fetch)

    content_blocks = []
    text_buffer = []
    history_lines = []
    photo_index = 0
    attached_photos = 0

    def flush_text_buffer():
        if text_buffer:
            chunk = "\n".join(text_buffer).strip()
            if chunk:
                content_blocks.append({"type": "text", "text": chunk})
            text_buffer.clear()

    for seg in segments:
        if seg["type"] == "text":
            text_buffer.append(seg["text"])
            if not seg.get("skip_history"):
                history_lines.append(seg["text"])
        elif seg["type"] == "photo":
            photo_index += 1
            caption = (seg.get("caption") or "").strip()
            label_base = f"Фото #{photo_index}: {caption}" if caption else f"Фото #{photo_index}"

            if photo_index > max_photos:
                marker = f"[{label_base} — не загружено из-за лимита {max_photos} фото]"
                text_buffer.append(marker)
                if not seg.get("skip_history"):
                    history_lines.append(marker)
                continue

            b64 = downloaded_map.get(seg["file_id"])
            if not b64:
                marker = f"[{label_base} — не удалось загрузить]"
                text_buffer.append(marker)
                if not seg.get("skip_history"):
                    history_lines.append(marker)
                continue

            marker = f"[{label_base}]"
            text_buffer.append(marker)
            if not seg.get("skip_history"):
                history_lines.append(marker)
            flush_text_buffer()

            content_blocks.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "auto"}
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


# === ИСТОРИЯ В REDIS И ФОРМАТИРОВАНИЕ ===

def load_chat_history(chat_id):
    try:
        raw_items = redis.lrange(f"chat_hist:{chat_id}", 0, -1)
        return [json.loads(item) for item in raw_items] if raw_items else []
    except Exception as e:
        print(f"Ошибка чтения Redis: {e}")
        return []


def truncate_for_history(text, limit=HISTORY_ITEM_MAX_CHARS):
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "… [обрезано]"


def save_to_history(chat_id, user_text, assistant_text):
    try:
        key = f"chat_hist:{chat_id}"
        user_entry = json.dumps(
            {"role": "user", "content": truncate_for_history(user_text)},
            ensure_ascii=False
        )
        bot_entry = json.dumps(
            {"role": "assistant", "content": truncate_for_history(assistant_text)},
            ensure_ascii=False
        )

        pipe = redis.pipeline()
        pipe.rpush(key, user_entry, bot_entry)
        pipe.llen(key)
        pipe.expire(key, 60 * 60 * 24 * 14)
        _, current_len, _ = pipe.exec()

        # Пакетная очистка: режем только при превышении порога, чтобы не сбрасывать кэш на каждом шаге
        if current_len > HISTORY_MAX:
            redis.ltrim(key, -HISTORY_KEEP, -1)
    except Exception as e:
        print(f"Ошибка записи в Redis: {e}")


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


# === ОБРАБОТЧИКИ КОМАНД И УПОМИНАНИЙ ===

def handle_clear_db(message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    try:
        deleted_count = 0
        cursor = 0
        while True:
            cursor, keys = redis.scan(cursor=cursor, match="chat_hist:*", count=100)
            if keys:
                redis.delete(*keys)
                deleted_count += len(keys)
            if int(cursor) == 0:
                break

        if deleted_count == 0:
            bot.reply_to(message, "База и так пустая 🤷‍♂️")
            return

        bot.reply_to(message, f"🧹 Готово! Вся база очищена (удалено чатов: {deleted_count}).")
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка при очистке Redis: {str(e)[:100]}")


def handle_db_stats(message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    try:
        lines = []
        cursor = 0
        while True:
            cursor, keys = redis.scan(cursor=cursor, match="chat_hist:*", count=100)
            for k in keys:
                length = redis.llen(k)
                lines.append(f"• {k} — {length} сообщ.")
            if int(cursor) == 0:
                break

        text = "\n".join(lines) if lines else "База пустая 🤷‍♂️"
        bot.reply_to(message, text)
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка чтения Redis: {str(e)[:100]}")


def handle_mention(message, raw_msg=None):
    history = load_chat_history(message.chat.id)
    user_segments = extract_message_segments(message, raw_msg, strip_bot_mention=True)
    reply_segments = []
    reply_author = ""
    skip_reply_in_history = False

    if is_real_reply(message):
        orig = message.reply_to_message
        raw_reply = raw_msg.get("reply_to_message") if isinstance(raw_msg, dict) else None
        reply_segments = extract_message_segments(orig, raw_reply)
        reply_author = get_user_label(orig.from_user)

        orig_username = (getattr(orig.from_user, "username", None) or "").lower()
        is_reply_to_self = bool(
            orig.from_user and orig.from_user.is_bot and orig_username == BOT_USERNAME_LOWER.lstrip("@")
        )

        # Своё сообщение всегда отдаём модели для анализа, но НЕ дублируем его в Redis
        if is_reply_to_self:
            skip_reply_in_history = True

        has_quote = bool(getattr(message, "quote", None) and getattr(message.quote, "text", None))
        if not reply_segments and not has_quote:
            reply_segments = [{
                "type": "text",
                "text": (
                    "[Пользователь ответил на сообщение, содержимое которого Telegram Bot API "
                    "не передал боту (например, стикер, голосовое, кружок или неподдерживаемое вложение). "
                    "Скажи пользователю прямо, что не видишь содержимое этого сообщения, "
                    "и попроси переслать текст или картинку.]"
                )
            }]

    if not user_segments and not reply_segments:
        bot.reply_to(message, "Привет! Задай вопрос, скинь фото или тегни меня в ответе на сообщение 💡")
        return

    sent_msg = bot.reply_to(message, random.choice(THINKING_PHRASES))

    # Актуальная дата и время по МСК в самом сообщении пользователя (кэш SYSTEM_PROMPT не сбрасывается)
    days_ru = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
    msk_dt = datetime.now(timezone(timedelta(hours=3)))
    msk_now = f"{days_ru[msk_dt.weekday()]}, {msk_dt.strftime('%d.%m.%Y %H:%M МСК')}"

    sender_name = get_user_label(message.from_user)
    prompt_segments = [{"type": "text", "text": f"[Время: {msk_now}]"}]

    if reply_segments:
        prompt_segments.append({
            "type": "text",
            "text": f"\n[Контекст из сообщения от {reply_author}, на которое ответили]:",
            "skip_history": skip_reply_in_history
        })
        for seg in reply_segments:
            prompt_segments.append({**seg, "skip_history": skip_reply_in_history})

    if user_segments:
        has_user_text = any(s["type"] == "text" for s in user_segments)
        if has_user_text:
            prompt_segments.append({"type": "text", "text": f"\n[Автор: {sender_name}]:"})
        else:
            prompt_segments.append({
                "type": "text",
                "text": f"\n[Автор: {sender_name}] скинул фото. Посмотри, что на нём, и прокомментируй."
            })
        prompt_segments.extend(user_segments)

    content_for_model, text_for_history = build_multimodal_payload(prompt_segments, max_photos=MAX_PHOTOS)
    current_user_msg = {"role": "user", "content": content_for_model}

    # SYSTEM_PROMPT статичный + история с пакетной очисткой -> стабильный Cache Hit
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history + [current_user_msg]

    try:
        response = client.chat.completions.create(
            model=MODEL_NAME,
            messages=messages,
            max_tokens=MAX_OUTPUT_TOKENS,
            extra_body=DEEPSEEK_EXTRA_BODY
        )

        # Логируем расход токенов и попадания в кэш в логах Vercel
        usage = getattr(response, "usage", None)
        if usage:
            cache_hit = getattr(usage, "prompt_cache_hit_tokens", None)
            cache_miss = getattr(usage, "prompt_cache_miss_tokens", None)
            print(
                f"[Usage chat={message.chat.id}] "
                f"prompt={usage.prompt_tokens} (hit={cache_hit}, miss={cache_miss}), "
                f"completion={usage.completion_tokens}, total={usage.total_tokens}"
            )

        msg = response.choices[0].message
        final_text = (msg.content or "").strip() or "Бля, чё-то я завис и ничего не придумал. Напиши еще раз. 🤷‍♂️"

        save_to_history(message.chat.id, text_for_history, final_text)
        edit_safe(message.chat.id, sent_msg.message_id, final_text)

    except Exception as e:
        err = str(e).lower()
        if "429" in err or "rate_limit" in err:
            err_msg = "⚠️ Бля, упёрся в лимит запросов DeepSeek. Подожди немного и попробуй снова."
        elif "402" in err or "balance" in err or "insufficient" in err:
            err_msg = "💸 Бабки на балансе DeepSeek кончились. Админ, иди закинь пару баксов на API."
        elif "401" in err or "403" in err or "authentication" in err:
            err_msg = "🚫 DeepSeek не пускает по ключу. Админ, проверь DEEPSEEK_API_KEY."
        else:
            err_msg = f"❌ Какая-то неведомая хуйня сломалась в мозгах: {str(e)[:120]}..."

        edit_safe(message.chat.id, sent_msg.message_id, err_msg)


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
        update = telebot.types.Update.de_json(raw_update)
        message = update.message
        raw_msg = raw_update.get("message")

        if not message or not isinstance(raw_msg, dict):
            return "OK", 200

        full_text = extract_full_text(message, raw_msg)
        cmd = full_text.strip()

        if message.chat.type == "private":
            if cmd == SECRET_CLEAR_CMD:
                handle_clear_db(message)
                return "OK", 200
            if cmd == SECRET_STATS_CMD:
                handle_db_stats(message)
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