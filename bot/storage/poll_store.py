"""Хранение метаданных опросов и голосов участников в Redis."""

import json

from bot.clients import redis
from bot.config import CHAT_POLLS_TTL_SECONDS, POLL_TTL_SECONDS
from bot.keys import chat_polls_key, poll_meta_key, poll_votes_key


def save_poll_meta(poll_id, chat_id, spec):
    """Сохраняет метаданные созданного ботом опроса в Redis (TTL 30 дней)."""
    if not poll_id:
        return
    try:
        meta = {
            "chat_id": chat_id,
            "question": spec["question"],
            "options": spec["options"],
            "is_anonymous": spec["is_anonymous"],
            "allows_multiple_answers": spec["allows_multiple_answers"],
            "type": spec["type"],
        }
        pipe = redis.pipeline()
        pipe.set(poll_meta_key(poll_id), json.dumps(meta, ensure_ascii=False), ex=POLL_TTL_SECONDS)
        if chat_id is not None:
            cp_key = chat_polls_key(chat_id)
            pipe.sadd(cp_key, str(poll_id))
            pipe.expire(cp_key, CHAT_POLLS_TTL_SECONDS)
        pipe.exec()
    except Exception as e:
        print(f"Ошибка сохранения poll_meta:{poll_id}: {e}")


def load_poll_votes(poll_id):
    """Загружает сохранённые голоса пользователей для опроса из Redis Hash."""
    if not poll_id:
        return {}
    try:
        raw_map = redis.hgetall(poll_votes_key(poll_id))
        if not raw_map:
            return {}
        if isinstance(raw_map, list):
            items = zip(raw_map[0::2], raw_map[1::2])
        elif isinstance(raw_map, dict):
            items = raw_map.items()
        else:
            return {}

        by_option = {}
        for _, raw_val in items:
            try:
                entry = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
            except Exception:
                continue
            if not isinstance(entry, dict):
                continue
            voter_name = (entry.get("name") or "").strip() or "Чувак"
            for opt_id in entry.get("option_ids") or []:
                if isinstance(opt_id, int):
                    by_option.setdefault(opt_id, []).append(voter_name)
        return by_option
    except Exception as e:
        print(f"Ошибка чтения poll_votes:{poll_id}: {e}")
        return {}


def save_poll_vote(poll_id, voter_key, voter_label, option_ids):
    """Атомарно обновляет или удаляет голос участника опроса в Redis."""
    if not poll_id or not voter_key:
        return
    key = poll_votes_key(poll_id)
    meta_key = poll_meta_key(poll_id)
    try:
        if not option_ids:
            redis.hdel(key, voter_key)
        else:
            payload = json.dumps(
                {"name": voter_label, "option_ids": option_ids},
                ensure_ascii=False,
            )
            pipe = redis.pipeline()
            pipe.hset(key, voter_key, payload)
            pipe.expire(key, POLL_TTL_SECONDS)
            pipe.expire(meta_key, POLL_TTL_SECONDS)
            pipe.exec()
    except Exception as e:
        print(f"Ошибка записи poll_votes:{poll_id}: {e}")
