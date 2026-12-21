import json
from datetime import datetime, timedelta, timezone

from bot.config import (
    ADMIN_ID,
    CHAT_META_TTL_SECONDS,
    HISTORY_ITEM_MAX_CHARS,
    HISTORY_KEEP,
    HISTORY_MAX,
    USAGE_TTL_SECONDS,
    bot,
    redis,
)

MSK_TZ = timezone(timedelta(hours=3))


def scan_redis_keys(pattern):
    found = []
    cursor = 0
    while True:
        cursor, keys = redis.scan(cursor=cursor, match=pattern, count=100)
        if keys:
            found.extend(keys)
        if int(cursor) == 0:
            break
    return found


def format_chat_title(chat):
    """Формирует человекочитаемое имя чата (группа или личный диалог)."""
    if chat is None:
        return "Без названия"
    title = (getattr(chat, "title", None) or "").strip()
    if title:
        return title
    first = (getattr(chat, "first_name", None) or "").strip()
    last = (getattr(chat, "last_name", None) or "").strip()
    username = (getattr(chat, "username", None) or "").strip()
    full_name = f"{first} {last}".strip()
    if full_name and username:
        return f"{full_name} (@{username})"
    if full_name:
        return full_name
    if username:
        return f"@{username}"
    return f"Чат {getattr(chat, 'id', '')}".strip()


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
            f"chat_meta:{chat_id}",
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
        daily_key = f"usage:daily:{day_str}"
        chat_key = f"usage:chat:{chat_id}"
        total_key = "usage:total"

        pipe = redis.pipeline()
        for key in (total_key, daily_key, chat_key):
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


def handle_clear_db(message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    try:
        hist_keys = scan_redis_keys("chat_hist:*")
        meta_keys = scan_redis_keys("chat_meta:*")
        chat_poll_keys = scan_redis_keys("chat_polls:*")
        poll_keys = scan_redis_keys("poll_votes:*") + scan_redis_keys("poll_meta:*")
        all_keys = list(dict.fromkeys(hist_keys + meta_keys + chat_poll_keys + poll_keys))

        if not all_keys:
            bot.reply_to(message, "База и так пустая 🤷‍♂️")
            return

        redis.delete(*all_keys)
        bot.reply_to(
            message,
            f"🧹 Готово! Вся база очищена (чатов: {len(hist_keys)}, ключей опросов: {len(poll_keys)})."
        )
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка при очистке Redis: {str(e)[:100]}")


def handle_db_stats(message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    try:
        lines = []
        for k in scan_redis_keys("chat_hist:*"):
            length = redis.llen(k)
            chat_id = k.split("chat_hist:", 1)[-1]
            meta_raw = redis.get(f"chat_meta:{chat_id}")
            title = ""
            if meta_raw:
                try:
                    title = json.loads(meta_raw).get("title") or ""
                except Exception:
                    pass
            label = f"{title} ({k})" if title else k
            lines.append(f"• {label} — {length} сообщ.")

        poll_vote_keys = scan_redis_keys("poll_votes:*")
        poll_meta_keys = scan_redis_keys("poll_meta:*")
        if poll_vote_keys or poll_meta_keys:
            lines.append(f"• Опросы: мета={len(poll_meta_keys)}, с голосами={len(poll_vote_keys)}")
            for pk in poll_vote_keys[:10]:
                voters_count = redis.hlen(pk)
                lines.append(f"  ↳ {pk} — {voters_count} голосов")

        text = "\n".join(lines) if lines else "База пустая 🤷‍♂️"
        bot.reply_to(message, text)
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка чтения Redis: {str(e)[:100]}")
