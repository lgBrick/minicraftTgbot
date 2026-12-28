"""
Общее ядро админ-панели Mini App.
Использует ТОЛЬКО стандартную библиотеку Python и bot.keys,
поэтому одинаково работает и на Vercel (через UpstashSdkAdapter),
и в Yandex Cloud Functions (через UpstashRestClient) без дублирования кода.
"""

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from bot.keys import (
    PATTERN_CHAT_HIST,
    PATTERN_CHAT_META,
    PATTERN_CHAT_POLLS,
    PATTERN_POLL_META,
    PATTERN_POLL_VOTES,
    PATTERN_USAGE_CHAT,
    PATTERN_USAGE_DAILY,
    PREFIX_CHAT_HIST,
    PREFIX_CHAT_META,
    PREFIX_CHAT_POLLS,
    PREFIX_POLL_META,
    PREFIX_POLL_VOTES,
    PREFIX_USAGE_CHAT,
    USAGE_TOTAL_KEY,
    chat_hist_key,
    chat_meta_key,
    chat_polls_key,
    poll_meta_key,
    poll_votes_key,
    usage_chat_key,
    usage_daily_key,
)

MSK_TZ = timezone(timedelta(hours=3))
INIT_DATA_MAX_AGE_SECONDS = 60 * 60 * 24  # 24 часа
UPSTASH_FREE_LIMIT_BYTES = 250 * 1024 * 1024  # 250 МБ
CHAT_META_TTL_SECONDS = 60 * 60 * 24 * 90  # 90 дней
USAGE_FIELDS = ("requests", "prompt", "hit", "miss", "completion", "total")


def _hgetall_to_dict(raw_map):
    if not raw_map:
        return {}
    if isinstance(raw_map, dict):
        return raw_map
    if isinstance(raw_map, list):
        return dict(zip(raw_map[0::2], raw_map[1::2]))
    return {}


def _utf8_bytes(value):
    if value is None:
        return 0
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, dict):
        return sum(_utf8_bytes(k) + _utf8_bytes(v) for k, v in value.items())
    if isinstance(value, (list, tuple, set)):
        return sum(_utf8_bytes(item) for item in value)
    return len(str(value).encode("utf-8"))


def _parse_usage_hash(raw_map):
    data = _hgetall_to_dict(raw_map)
    parsed = {}
    for field in USAGE_FIELDS:
        try:
            parsed[field] = int(data.get(field, 0) or 0)
        except (TypeError, ValueError):
            parsed[field] = 0
    prompt = parsed["prompt"]
    parsed["cache_hit_rate"] = round((parsed["hit"] / prompt) * 100, 1) if prompt > 0 else 0.0
    return parsed


def _empty_usage():
    return {field: 0 for field in USAGE_FIELDS} | {"cache_hit_rate": 0.0}


def validate_telegram_init_data(init_data, tg_token, admin_id, max_age_seconds=INIT_DATA_MAX_AGE_SECONDS):
    """Проверяет подпись Telegram WebApp initData (HMAC-SHA256) и доступ по admin_id."""
    if not tg_token:
        return False, None, "TELEGRAM_TOKEN не настроен на сервере"
    if not init_data or not isinstance(init_data, str):
        return False, None, "Отсутствует Telegram initData"

    try:
        pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True)
    except Exception:
        return False, None, "Некорректный формат initData"

    params = dict(pairs)
    received_hash = params.get("hash")
    if not received_hash:
        return False, None, "В initData отсутствует hash"

    data_check_string = "\n".join(
        f"{k}={v}" for k, v in sorted(pairs, key=lambda item: item[0]) if k != "hash"
    )
    secret_key = hmac.new(b"WebAppData", tg_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        return False, None, "Неверная подпись Telegram initData"

    try:
        auth_date = int(params.get("auth_date"))
    except (TypeError, ValueError):
        return False, None, "Некорректный auth_date в initData"

    now_ts = int(time.time())
    if now_ts - auth_date > max_age_seconds:
        return False, None, "Сессия Mini App устарела, закрой и открой её заново"
    if auth_date - now_ts > 300:
        return False, None, "Некорректное время авторизации"

    raw_user = params.get("user")
    if not raw_user:
        return False, None, "В initData отсутствуют данные пользователя"

    try:
        user = json.loads(raw_user)
    except Exception:
        return False, None, "Ошибка разбора данных пользователя"

    user_id = user.get("id")
    if user_id is None or int(user_id) != int(admin_id):
        return False, None, "Доступ разрешён только создателю бота"

    return True, user, None


def fetch_deepseek_balance(deepseek_key, timeout=6):
    """Запрашивает текущий баланс аккаунта из официального DeepSeek API."""
    fetched_at = datetime.now(MSK_TZ).isoformat(timespec="seconds")
    if not deepseek_key:
        return {"ok": False, "error": "DEEPSEEK_API_KEY не задан", "fetched_at": fetched_at}

    req = urllib.request.Request(
        url="https://api.deepseek.com/user/balance",
        headers={
            "Authorization": f"Bearer {deepseek_key}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return {
            "ok": True,
            "is_available": bool(payload.get("is_available")),
            "balances": payload.get("balance_infos") or [],
            "fetched_at": fetched_at,
        }
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="ignore")[:180]
        except Exception:
            pass
        return {
            "ok": False,
            "error": f"DeepSeek API HTTP {e.code}" + (f": {detail}" if detail else ""),
            "fetched_at": fetched_at,
        }
    except Exception as e:
        return {
            "ok": False,
            "error": f"Ошибка запроса к DeepSeek API: {str(e)[:140]}",
            "fetched_at": fetched_at,
        }


def hydrate_chat_meta_via_tg_api(redis_adapter, tg_token, chat_id_str, timeout=5):
    """Подтягивает имя старого чата через Telegram Bot API (stdlib) и кэширует в Redis."""
    if not tg_token:
        return None
    try:
        url = f"https://api.telegram.org/bot{tg_token}/getChat?chat_id={urllib.parse.quote(str(chat_id_str))}"
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not payload.get("ok"):
            return None
        chat = payload.get("result") or {}
        title = (chat.get("title") or "").strip()
        if not title:
            first = (chat.get("first_name") or "").strip()
            last = (chat.get("last_name") or "").strip()
            username = (chat.get("username") or "").strip()
            full_name = f"{first} {last}".strip()
            if full_name and username:
                title = f"{full_name} (@{username})"
            elif full_name:
                title = full_name
            elif username:
                title = f"@{username}"
            else:
                title = f"Чат {chat_id_str}"
        meta = {
            "chat_id": int(chat_id_str) if str(chat_id_str).lstrip("-").isdigit() else chat_id_str,
            "title": title,
            "username": (chat.get("username") or "").strip(),
            "type": (chat.get("type") or "unknown").strip(),
            "last_active": None,
        }
        redis_adapter.set_value(
            chat_meta_key(chat_id_str),
            json.dumps(meta, ensure_ascii=False),
            ex=CHAT_META_TTL_SECONDS,
        )
        return meta
    except Exception:
        return None


def _ensure_chat_bucket(chats_map, chat_id_str):
    if chat_id_str not in chats_map:
        try:
            cid_int = int(chat_id_str)
        except ValueError:
            cid_int = chat_id_str
        chats_map[chat_id_str] = {
            "chat_id": cid_int,
            "chat_id_str": chat_id_str,
            "title": f"Чат {chat_id_str}",
            "username": "",
            "type": "unknown",
            "last_active": None,
            "messages_count": 0,
            "history_bytes": 0,
            "meta_bytes": 0,
            "polls_count": 0,
            "votes_count": 0,
            "polls_bytes": 0,
            "usage_bytes": 0,
            "has_history": False,
            "has_meta": False,
            "has_polls": False,
            "has_usage": False,
            "usage": _empty_usage(),
        }
    return chats_map[chat_id_str]


def build_admin_overview(
    redis_adapter,
    deepseek_key,
    tg_token="",
    enable_hydration=False,
    max_hydrate=2,
    balance_timeout=6,
    limit_bytes=UPSTASH_FREE_LIMIT_BYTES,
):
    """Собирает полную сводку: баланс DeepSeek, расход токенов, размер БД и список чатов."""
    balance = fetch_deepseek_balance(deepseek_key, timeout=balance_timeout)

    hist_keys = redis_adapter.scan_keys(PATTERN_CHAT_HIST)
    meta_keys = redis_adapter.scan_keys(PATTERN_CHAT_META)
    chat_poll_keys = redis_adapter.scan_keys(PATTERN_CHAT_POLLS)
    poll_meta_keys = redis_adapter.scan_keys(PATTERN_POLL_META)
    poll_vote_keys = redis_adapter.scan_keys(PATTERN_POLL_VOTES)
    usage_chat_keys = redis_adapter.scan_keys(PATTERN_USAGE_CHAT)
    usage_daily_keys = redis_adapter.scan_keys(PATTERN_USAGE_DAILY)

    chats_map = {}

    # 1. История, мета и usage чатов за один pipeline
    cmds = []
    for k in hist_keys:
        cmds.append(["LRANGE", k, 0, -1])
    for k in meta_keys:
        cmds.append(["GET", k])
    for k in usage_chat_keys:
        cmds.append(["HGETALL", k])
    for k in chat_poll_keys:
        cmds.append(["SMEMBERS", k])
    results = redis_adapter.pipeline(cmds) if cmds else []

    idx = 0
    for k in hist_keys:
        raw_items = results[idx] if idx < len(results) else []
        idx += 1
        cid = k.split(PREFIX_CHAT_HIST, 1)[-1]
        bucket = _ensure_chat_bucket(chats_map, cid)
        items = raw_items if isinstance(raw_items, list) else []
        bucket["messages_count"] = len(items)
        bucket["history_bytes"] = _utf8_bytes(k) + _utf8_bytes(items)
        bucket["has_history"] = True

    for k in meta_keys:
        raw_meta = results[idx] if idx < len(results) else None
        idx += 1
        cid = k.split(PREFIX_CHAT_META, 1)[-1]
        bucket = _ensure_chat_bucket(chats_map, cid)
        bucket["has_meta"] = True
        bucket["meta_bytes"] = _utf8_bytes(k) + _utf8_bytes(raw_meta)
        if raw_meta:
            try:
                parsed = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
                if isinstance(parsed, dict):
                    bucket["title"] = parsed.get("title") or bucket["title"]
                    bucket["username"] = parsed.get("username") or ""
                    bucket["type"] = parsed.get("type") or bucket["type"]
                    bucket["last_active"] = parsed.get("last_active")
            except Exception:
                pass

    for k in usage_chat_keys:
        raw_usage = results[idx] if idx < len(results) else {}
        idx += 1
        cid = k.split(PREFIX_USAGE_CHAT, 1)[-1]
        bucket = _ensure_chat_bucket(chats_map, cid)
        usage_dict = _hgetall_to_dict(raw_usage)
        bucket["usage"] = _parse_usage_hash(usage_dict)
        bucket["usage_bytes"] = _utf8_bytes(k) + _utf8_bytes(usage_dict)
        bucket["has_usage"] = True

    for k in chat_poll_keys:
        raw_members = results[idx] if idx < len(results) else []
        idx += 1
        cid = k.split(PREFIX_CHAT_POLLS, 1)[-1]
        bucket = _ensure_chat_bucket(chats_map, cid)
        members = raw_members if isinstance(raw_members, (list, set, tuple)) else []
        bucket["polls_bytes"] += _utf8_bytes(k) + _utf8_bytes(members)
        if members:
            bucket["has_polls"] = True

    # 2. Опросы и голоса
    poll_to_chat = {}
    poll_bytes_map = {}
    poll_votes_count_map = {}

    poll_cmds = [["GET", k] for k in poll_meta_keys] + [["HGETALL", k] for k in poll_vote_keys]
    poll_results = redis_adapter.pipeline(poll_cmds) if poll_cmds else []

    idx = 0
    for k in poll_meta_keys:
        raw_meta = poll_results[idx] if idx < len(poll_results) else None
        idx += 1
        pid = k.split(PREFIX_POLL_META, 1)[-1]
        poll_bytes_map[pid] = poll_bytes_map.get(pid, 0) + _utf8_bytes(k) + _utf8_bytes(raw_meta)
        if raw_meta:
            try:
                parsed = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
                if isinstance(parsed, dict) and parsed.get("chat_id") is not None:
                    poll_to_chat[pid] = str(parsed["chat_id"])
            except Exception:
                pass

    for k in poll_vote_keys:
        raw_votes = poll_results[idx] if idx < len(poll_results) else {}
        idx += 1
        pid = k.split(PREFIX_POLL_VOTES, 1)[-1]
        votes_dict = _hgetall_to_dict(raw_votes)
        poll_votes_count_map[pid] = len(votes_dict)
        poll_bytes_map[pid] = poll_bytes_map.get(pid, 0) + _utf8_bytes(k) + _utf8_bytes(votes_dict)

    orphan_polls_count = 0
    orphan_votes_count = 0
    orphan_polls_bytes = 0
    for pid, p_bytes in poll_bytes_map.items():
        cid = poll_to_chat.get(pid)
        v_count = poll_votes_count_map.get(pid, 0)
        if cid is not None:
            bucket = _ensure_chat_bucket(chats_map, cid)
            bucket["polls_count"] += 1
            bucket["votes_count"] += v_count
            bucket["polls_bytes"] += p_bytes
            bucket["has_polls"] = True
        else:
            orphan_polls_count += 1
            orphan_votes_count += v_count
            orphan_polls_bytes += p_bytes

    # 3. Опциональная ленивая подтяжка имён старых чатов (в YC выключено по умолчанию)
    if enable_hydration and tg_token and max_hydrate > 0:
        hydrated = 0
        for bucket in chats_map.values():
            if hydrated >= max_hydrate:
                break
            if bucket["title"] == f"Чат {bucket['chat_id_str']}" and bucket["has_history"]:
                meta = hydrate_chat_meta_via_tg_api(redis_adapter, tg_token, bucket["chat_id_str"])
                hydrated += 1
                if meta:
                    bucket["title"] = meta["title"]
                    bucket["username"] = meta["username"]
                    bucket["type"] = meta["type"]
                    bucket["has_meta"] = True

    # 4. Общая и дневная статистика токенов за 14 дней
    today_msk = datetime.now(MSK_TZ).date()
    last_14_days = [(today_msk - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(13, -1, -1)]
    last_14_keys = [usage_daily_key(d) for d in last_14_days]

    u_cmds = [["HGETALL", USAGE_TOTAL_KEY]] + [["HGETALL", dk] for dk in last_14_keys]
    u_results = redis_adapter.pipeline(u_cmds)

    total_usage_dict = _hgetall_to_dict(u_results[0] if u_results else {})
    total_usage = _parse_usage_hash(total_usage_dict)
    service_usage_bytes = _utf8_bytes(USAGE_TOTAL_KEY) + _utf8_bytes(total_usage_dict)

    daily_series = []
    for i, day_str in enumerate(last_14_days):
        day_dict = _hgetall_to_dict(u_results[i + 1] if (i + 1) < len(u_results) else {})
        if day_dict:
            service_usage_bytes += _utf8_bytes(last_14_keys[i]) + _utf8_bytes(day_dict)
        parsed_day = _parse_usage_hash(day_dict)
        parsed_day["date"] = day_str
        daily_series.append(parsed_day)

    older_daily_keys = [k for k in usage_daily_keys if k not in set(last_14_keys)]
    if older_daily_keys:
        service_usage_bytes += _utf8_bytes(older_daily_keys)

    # 5. Итоговые размеры и доли
    chats_list = []
    total_messages = 0
    total_polls = orphan_polls_count
    total_votes = orphan_votes_count
    total_db_bytes = orphan_polls_bytes + service_usage_bytes

    for bucket in chats_map.values():
        chat_total = (
            bucket["history_bytes"]
            + bucket["meta_bytes"]
            + bucket["polls_bytes"]
            + bucket["usage_bytes"]
        )
        bucket["total_bytes"] = chat_total
        total_db_bytes += chat_total
        total_messages += bucket["messages_count"]
        total_polls += bucket["polls_count"]
        total_votes += bucket["votes_count"]
        chats_list.append(bucket)

    for bucket in chats_list:
        bucket["percent_of_limit"] = round((bucket["total_bytes"] / limit_bytes) * 100, 4)
        bucket["percent_of_db"] = (
            round((bucket["total_bytes"] / total_db_bytes) * 100, 1) if total_db_bytes > 0 else 0.0
        )

    chats_list.sort(key=lambda c: (c["total_bytes"], c["messages_count"]), reverse=True)

    return {
        "generated_at": datetime.now(MSK_TZ).isoformat(timespec="seconds"),
        "balance": balance,
        "usage": {
            "total": total_usage,
            "daily": daily_series,
        },
        "db": {
            "chat_count": len(chats_list),
            "active_history_chats": sum(1 for c in chats_list if c["has_history"]),
            "total_messages": total_messages,
            "total_polls": total_polls,
            "total_votes": total_votes,
            "orphan_polls_count": orphan_polls_count,
            "total_bytes": total_db_bytes,
            "limit_bytes": limit_bytes,
            "used_percent": round((total_db_bytes / limit_bytes) * 100, 4),
            "service_usage_bytes": service_usage_bytes,
            "orphan_polls_bytes": orphan_polls_bytes,
        },
        "chats": chats_list,
    }


def delete_chats_data(redis_adapter, mode, chat_ids=None, clear_usage=False):
    """Удаляет данные выбранных чатов или всей БД целиком."""
    if mode == "all":
        hist_keys = redis_adapter.scan_keys(PATTERN_CHAT_HIST)
        meta_keys = redis_adapter.scan_keys(PATTERN_CHAT_META)
        chat_poll_keys = redis_adapter.scan_keys(PATTERN_CHAT_POLLS)
        poll_meta_keys = redis_adapter.scan_keys(PATTERN_POLL_META)
        poll_vote_keys = redis_adapter.scan_keys(PATTERN_POLL_VOTES)

        target_chat_ids = set()
        for k in hist_keys:
            target_chat_ids.add(k.split(PREFIX_CHAT_HIST, 1)[-1])
        for k in meta_keys:
            target_chat_ids.add(k.split(PREFIX_CHAT_META, 1)[-1])
        for k in chat_poll_keys:
            target_chat_ids.add(k.split(PREFIX_CHAT_POLLS, 1)[-1])

        unique_poll_ids = {
            k.split(PREFIX_POLL_META, 1)[-1] for k in poll_meta_keys
        } | {
            k.split(PREFIX_POLL_VOTES, 1)[-1] for k in poll_vote_keys
        }

        data_keys = hist_keys + meta_keys + chat_poll_keys + poll_meta_keys + poll_vote_keys
        usage_keys = []
        if clear_usage:
            usage_chat_keys = redis_adapter.scan_keys(PATTERN_USAGE_CHAT)
            for k in usage_chat_keys:
                target_chat_ids.add(k.split(PREFIX_USAGE_CHAT, 1)[-1])
            usage_daily_keys = redis_adapter.scan_keys(PATTERN_USAGE_DAILY)
            usage_keys = [USAGE_TOTAL_KEY] + usage_daily_keys + usage_chat_keys

        deleted_keys = redis_adapter.delete_keys(data_keys + usage_keys)
        return {
            "ok": True,
            "mode": "all",
            "deleted_chats": len(target_chat_ids),
            "deleted_polls": len(unique_poll_ids),
            "deleted_usage_keys": len(usage_keys),
            "deleted_keys": deleted_keys,
        }

    target_ids = []
    seen = set()
    for raw_id in chat_ids or []:
        cid = str(raw_id).strip()
        if cid and cid not in seen:
            target_ids.append(cid)
            seen.add(cid)

    if not target_ids:
        return {"ok": False, "error": "Не выбрано ни одного чата для удаления"}

    target_set = set(target_ids)
    keys_to_delete = []
    poll_ids_to_delete = set()
    usage_keys = []
    smembers_cmds = []

    for cid in target_ids:
        keys_to_delete.append(chat_hist_key(cid))
        keys_to_delete.append(chat_meta_key(cid))
        keys_to_delete.append(chat_polls_key(cid))
        if clear_usage:
            ukey = usage_chat_key(cid)
            keys_to_delete.append(ukey)
            usage_keys.append(ukey)
        smembers_cmds.append(["SMEMBERS", chat_polls_key(cid)])

    for res in redis_adapter.pipeline(smembers_cmds):
        if isinstance(res, (list, set, tuple)):
            for pid in res:
                if pid:
                    poll_ids_to_delete.add(str(pid))

    poll_meta_keys = redis_adapter.scan_keys(PATTERN_POLL_META)
    if poll_meta_keys:
        meta_vals = redis_adapter.pipeline([["GET", pk] for pk in poll_meta_keys])
        for pk, raw_meta in zip(poll_meta_keys, meta_vals):
            if not raw_meta:
                continue
            try:
                parsed = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
                if isinstance(parsed, dict) and str(parsed.get("chat_id")) in target_set:
                    poll_ids_to_delete.add(pk.split(PREFIX_POLL_META, 1)[-1])
            except Exception:
                pass

    for pid in poll_ids_to_delete:
        keys_to_delete.append(poll_meta_key(pid))
        keys_to_delete.append(poll_votes_key(pid))

    deleted_keys = redis_adapter.delete_keys(keys_to_delete)
    return {
        "ok": True,
        "mode": "selected",
        "deleted_chats": len(target_ids),
        "deleted_polls": len(poll_ids_to_delete),
        "deleted_usage_keys": len(usage_keys),
        "deleted_keys": deleted_keys,
    }
