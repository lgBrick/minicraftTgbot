"""Хранение истории переписки, метаданных чатов и статистики токенов."""

import json
from datetime import datetime

from bot.clients import redis
from bot.config import (
    CHAT_META_TTL_SECONDS,
    HISTORY_ITEM_MAX_CHARS,
    HISTORY_KEEP,
    HISTORY_MAX,
    HISTORY_TTL_SECONDS,
    MSK_TZ,
    USAGE_TTL_SECONDS,
)
from bot.keys import (
    USAGE_TOTAL_KEY,
    chat_hist_key,
    chat_meta_key,
    usage_chat_key,
    usage_daily_key,
)
from bot.utils import format_chat_title


def save_chat_meta(chat):
    """Сохраняет/обновляет имя, тип и время активности чата в Redis."""
    chat_id = getattr(chat, "id", None)
    if chat_id is None:
        return
    try:
        meta = {
            "chat_id": int(chat_id),
            "title": format_chat_title(chat),
            "username": (getattr(chat, "username", None) or "").strip(),
            "type": (getattr(chat, "type", None) or "unknown").strip(),
            "last_active": datetime.now(MSK_TZ).isoformat(timespec="seconds"),
        }
        redis.set(
            chat_meta_key(chat_id),
            json.dumps(meta, ensure_ascii=False),
            ex=CHAT_META_TTL_SECONDS,
        )
    except Exception as e:
        print(f"Ошибка сохранения chat_meta:{chat_id}: {e}")


def record_token_usage(chat_id, usage):
    """Сохраняет расход токенов DeepSeek в Redis (общий, по дням МСК и по чату)."""
    if not usage:
        return
    try:
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", 0) or (prompt_tokens + completion_tokens))
        cache_hit = getattr(usage, "prompt_cache_hit_tokens", None)
        cache_miss = getattr(usage, "prompt_cache_miss_tokens", None)
        hit_tokens = int(cache_hit) if cache_hit is not None else 0
        miss_tokens = int(cache_miss) if cache_miss is not None else max(0, prompt_tokens - hit_tokens)

        day_str = datetime.now(MSK_TZ).strftime("%Y-%m-%d")
        daily_key = usage_daily_key(day_str)
        chat_key = usage_chat_key(chat_id)

        pipe = redis.pipeline()
        for key in (USAGE_TOTAL_KEY, daily_key, chat_key):
            pipe.hincrby(key, "requests", 1)
            pipe.hincrby(key, "prompt", prompt_tokens)
            pipe.hincrby(key, "hit", hit_tokens)
            pipe.hincrby(key, "miss", miss_tokens)
            pipe.hincrby(key, "completion", completion_tokens)
            pipe.hincrby(key, "total", total_tokens)
        pipe.expire(daily_key, USAGE_TTL_SECONDS)
        pipe.expire(chat_key, USAGE_TTL_SECONDS)
        pipe.exec()
    except Exception as e:
        print(f"Ошибка сохранения usage в Redis: {e}")


def load_chat_history(chat_id):
    try:
        raw_items = redis.lrange(chat_hist_key(chat_id), 0, -1)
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
        key = chat_hist_key(chat_id)
        user_entry = json.dumps(
            {"role": "user", "content": truncate_for_history(user_text)},
            ensure_ascii=False,
        )
        bot_entry = json.dumps(
            {"role": "assistant", "content": truncate_for_history(assistant_text)},
            ensure_ascii=False,
        )

        pipe = redis.pipeline()
        pipe.rpush(key, user_entry, bot_entry)
        pipe.llen(key)
        pipe.expire(key, HISTORY_TTL_SECONDS)
        _, current_len, _ = pipe.exec()

        # Пакетная очистка: режем только при превышении порога, чтобы не сбрасывать кэш на каждом шаге
        if current_len > HISTORY_MAX:
            redis.ltrim(key, -HISTORY_KEEP, -1)
    except Exception as e:
        print(f"Ошибка записи в Redis: {e}")
