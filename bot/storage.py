import json

from bot.config import (
    ADMIN_ID,
    HISTORY_ITEM_MAX_CHARS,
    HISTORY_KEEP,
    HISTORY_MAX,
    bot,
    redis,
)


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
        poll_keys = scan_redis_keys("poll_votes:*") + scan_redis_keys("poll_meta:*")
        all_keys = hist_keys + poll_keys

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
            lines.append(f"• {k} — {length} сообщ.")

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
