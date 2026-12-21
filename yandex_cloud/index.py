"""
Автономная Yandex Cloud Function для админ-панели Telegram Mini App.
Использует только стандартную библиотеку Python (без pip install).

Работает в двух режимах:
1) Всё в одной функции (проще всего): загрузить ZIP с index.py + index.html.
   - GET без ?action=  -> отдаёт index.html прямо с https://functions.yandexcloud.net/<id>
   - GET/POST ?action= -> Admin API (overview / balance / delete_chats)
2) Раздельно (Object Storage + Cloud Function):
   - index.html лежит в Yandex Object Storage и вызывает функцию с ?api=... (CORS включён).

Переменные окружения в Yandex Cloud Function:
- TELEGRAM_TOKEN
- DEEPSEEK_API_KEY
- UPSTASH_REDIS_REST_URL  (или KV_REST_API_URL)
- UPSTASH_REDIS_REST_TOKEN (или KV_REST_API_TOKEN)
- ADMIN_ID (необязательно, по умолчанию 1165862896)
"""

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

MSK_TZ = timezone(timedelta(hours=3))
INIT_DATA_MAX_AGE_SECONDS = 60 * 60 * 24  # 24 часа
UPSTASH_FREE_LIMIT_BYTES = 250 * 1024 * 1024  # 250 МБ
CHAT_META_TTL_SECONDS = 60 * 60 * 24 * 90
USAGE_FIELDS = ("requests", "prompt", "hit", "miss", "completion", "total")

HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")


def _clean_env(val, default=""):
    return (val if val is not None else default).strip().strip('"').strip("'")


def _get_env_config():
    return {
        "tg_token": _clean_env(os.getenv("TELEGRAM_TOKEN")),
        "deepseek_key": _clean_env(os.getenv("DEEPSEEK_API_KEY")),
        "redis_url": _clean_env(os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL")).rstrip("/"),
        "redis_token": _clean_env(os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")),
        "admin_id": int(_clean_env(os.getenv("ADMIN_ID"), "1165862896")),
        "allowed_origin": _clean_env(os.getenv("ALLOWED_ORIGIN"), "*"),
    }


def _cors_headers(origin="*"):
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, X-Telegram-Init-Data",
    }


def _json_response(status_code, payload, origin="*"):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    headers.update(_cors_headers(origin))
    return {
        "statusCode": status_code,
        "headers": headers,
        "isBase64Encoded": False,
        "body": json.dumps(payload, ensure_ascii=False),
    }


def _html_response(status_code, html_text):
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-cache",
        },
        "isBase64Encoded": False,
        "body": html_text,
    }


# === Upstash Redis REST client (stdlib) ===

class UpstashRestClient:
    def __init__(self, url, token, timeout=6):
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _post_json(self, path, body):
        if not self.url or not self.token:
            raise RuntimeError("UPSTASH_REDIS_REST_URL / TOKEN не настроены в Yandex Cloud Function")
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url=f"{self.url}{path}",
            data=data,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def cmd(self, *args):
        res = self._post_json("", [str(a) for a in args])
        if isinstance(res, dict) and res.get("error"):
            raise RuntimeError(f"Redis error: {res['error']}")
        return res.get("result") if isinstance(res, dict) else res

    def pipeline(self, commands):
        if not commands:
            return []
        payload = [[str(a) for a in c] for c in commands]
        res = self._post_json("/pipeline", payload)
        out = []
        for item in res or []:
            if isinstance(item, dict):
                if item.get("error"):
                    out.append(None)
                else:
                    out.append(item.get("result"))
            else:
                out.append(item)
        return out

    def scan_keys(self, pattern):
        found = []
        cursor = "0"
        while True:
            res = self.cmd("SCAN", cursor, "MATCH", pattern, "COUNT", 100)
            if not isinstance(res, list) or len(res) < 2:
                break
            cursor = str(res[0])
            keys = res[1] or []
            found.extend(keys)
            if cursor == "0":
                break
        return found

    def delete_batched(self, keys, batch_size=100):
        unique_keys = list(dict.fromkeys(k for k in keys if k))
        deleted = 0
        for i in range(0, len(unique_keys), batch_size):
            chunk = unique_keys[i:i + batch_size]
            self.cmd("DEL", *chunk)
            deleted += len(chunk)
        return deleted


# === Helpers ===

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


def validate_telegram_init_data(init_data, tg_token, admin_id):
    if not tg_token:
        return False, None, "TELEGRAM_TOKEN не настроен в функции"
    if not init_data:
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
    if now_ts - auth_date > INIT_DATA_MAX_AGE_SECONDS:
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
    if user_id is None or int(user_id) != admin_id:
        return False, None, "Доступ разрешён только создателю бота"

    return True, user, None


def fetch_deepseek_balance(deepseek_key):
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
        with urllib.request.urlopen(req, timeout=4) as resp:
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


def _try_hydrate_chat_meta(redis, tg_token, chat_id_str):
    if not tg_token:
        return None
    try:
        url = f"https://api.telegram.org/bot{tg_token}/getChat?chat_id={urllib.parse.quote(chat_id_str)}"
        with urllib.request.urlopen(url, timeout=5) as resp:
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
            "chat_id": int(chat_id_str) if chat_id_str.lstrip("-").isdigit() else chat_id_str,
            "title": title,
            "username": (chat.get("username") or "").strip(),
            "type": (chat.get("type") or "unknown").strip(),
            "last_active": None,
        }
        redis.cmd("SET", f"chat_meta:{chat_id_str}", json.dumps(meta, ensure_ascii=False), "EX", CHAT_META_TTL_SECONDS)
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


def build_admin_overview(redis, cfg):
    balance = fetch_deepseek_balance(cfg["deepseek_key"])

    hist_keys = redis.scan_keys("chat_hist:*")
    meta_keys = redis.scan_keys("chat_meta:*")
    chat_poll_keys = redis.scan_keys("chat_polls:*")
    poll_meta_keys = redis.scan_keys("poll_meta:*")
    poll_vote_keys = redis.scan_keys("poll_votes:*")
    usage_chat_keys = redis.scan_keys("usage:chat:*")
    usage_daily_keys = redis.scan_keys("usage:daily:*")

    chats_map = {}

    cmds = []
    for k in hist_keys:
        cmds.append(["LRANGE", k, 0, -1])
    for k in meta_keys:
        cmds.append(["GET", k])
    for k in usage_chat_keys:
        cmds.append(["HGETALL", k])
    for k in chat_poll_keys:
        cmds.append(["SMEMBERS", k])
    results = redis.pipeline(cmds)

    idx = 0
    for k in hist_keys:
        raw_items = results[idx] if idx < len(results) else []
        idx += 1
        cid = k.split("chat_hist:", 1)[-1]
        bucket = _ensure_chat_bucket(chats_map, cid)
        items = raw_items if isinstance(raw_items, list) else []
        bucket["messages_count"] = len(items)
        bucket["history_bytes"] = _utf8_bytes(k) + _utf8_bytes(items)
        bucket["has_history"] = True

    for k in meta_keys:
        raw_meta = results[idx] if idx < len(results) else None
        idx += 1
        cid = k.split("chat_meta:", 1)[-1]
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
        cid = k.split("usage:chat:", 1)[-1]
        bucket = _ensure_chat_bucket(chats_map, cid)
        usage_dict = _hgetall_to_dict(raw_usage)
        bucket["usage"] = _parse_usage_hash(usage_dict)
        bucket["usage_bytes"] = _utf8_bytes(k) + _utf8_bytes(usage_dict)
        bucket["has_usage"] = True

    for k in chat_poll_keys:
        raw_members = results[idx] if idx < len(results) else []
        idx += 1
        cid = k.split("chat_polls:", 1)[-1]
        bucket = _ensure_chat_bucket(chats_map, cid)
        members = raw_members if isinstance(raw_members, list) else []
        bucket["polls_bytes"] += _utf8_bytes(k) + _utf8_bytes(members)
        if members:
            bucket["has_polls"] = True

    poll_to_chat = {}
    poll_bytes_map = {}
    poll_votes_count_map = {}

    poll_cmds = []
    for k in poll_meta_keys:
        poll_cmds.append(["GET", k])
    for k in poll_vote_keys:
        poll_cmds.append(["HGETALL", k])
    poll_results = redis.pipeline(poll_cmds)

    idx = 0
    for k in poll_meta_keys:
        raw_meta = poll_results[idx] if idx < len(poll_results) else None
        idx += 1
        pid = k.split("poll_meta:", 1)[-1]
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
        pid = k.split("poll_votes:", 1)[-1]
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

    # Ленивая гидратация через api.telegram.org выключена в YC по умолчанию,
    # т.к. с российских IP api.telegram.org может таймаутить. Имена сохраняет сам бот в chat_meta:*.
    if os.getenv("ENABLE_TG_HYDRATION") == "1":
        hydrated = 0
        for bucket in chats_map.values():
            if hydrated >= 2:
                break
            if bucket["title"] == f"Чат {bucket['chat_id_str']}" and bucket["has_history"]:
                meta = _try_hydrate_chat_meta(redis, cfg["tg_token"], bucket["chat_id_str"])
                hydrated += 1
                if meta:
                    bucket["title"] = meta["title"]
                    bucket["username"] = meta["username"]
                    bucket["type"] = meta["type"]
                    bucket["has_meta"] = True

    today_msk = datetime.now(MSK_TZ).date()
    last_14_days = [(today_msk - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(13, -1, -1)]
    last_14_keys = [f"usage:daily:{d}" for d in last_14_days]

    u_cmds = [["HGETALL", "usage:total"]] + [["HGETALL", dk] for dk in last_14_keys]
    u_results = redis.pipeline(u_cmds)

    total_usage_dict = _hgetall_to_dict(u_results[0] if u_results else {})
    total_usage = _parse_usage_hash(total_usage_dict)
    service_usage_bytes = _utf8_bytes("usage:total") + _utf8_bytes(total_usage_dict)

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
        bucket["percent_of_limit"] = round((bucket["total_bytes"] / UPSTASH_FREE_LIMIT_BYTES) * 100, 4)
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
            "limit_bytes": UPSTASH_FREE_LIMIT_BYTES,
            "used_percent": round((total_db_bytes / UPSTASH_FREE_LIMIT_BYTES) * 100, 4),
            "service_usage_bytes": service_usage_bytes,
            "orphan_polls_bytes": orphan_polls_bytes,
        },
        "chats": chats_list,
    }


def delete_chats_data(redis, mode, chat_ids=None, clear_usage=False):
    if mode == "all":
        hist_keys = redis.scan_keys("chat_hist:*")
        meta_keys = redis.scan_keys("chat_meta:*")
        chat_poll_keys = redis.scan_keys("chat_polls:*")
        poll_meta_keys = redis.scan_keys("poll_meta:*")
        poll_vote_keys = redis.scan_keys("poll_votes:*")

        target_chat_ids = set()
        for k in hist_keys:
            target_chat_ids.add(k.split("chat_hist:", 1)[-1])
        for k in meta_keys:
            target_chat_ids.add(k.split("chat_meta:", 1)[-1])
        for k in chat_poll_keys:
            target_chat_ids.add(k.split("chat_polls:", 1)[-1])

        data_keys = hist_keys + meta_keys + chat_poll_keys + poll_meta_keys + poll_vote_keys
        usage_keys = []
        if clear_usage:
            usage_chat_keys = redis.scan_keys("usage:chat:*")
            for k in usage_chat_keys:
                target_chat_ids.add(k.split("usage:chat:", 1)[-1])
            usage_daily_keys = redis.scan_keys("usage:daily:*")
            usage_keys = ["usage:total"] + usage_daily_keys + usage_chat_keys

        deleted_keys = redis.delete_batched(data_keys + usage_keys)
        return {
            "ok": True,
            "mode": "all",
            "deleted_chats": len(target_chat_ids),
            "deleted_polls": len(set(poll_meta_keys) | set(poll_vote_keys)),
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
        keys_to_delete.append(f"chat_hist:{cid}")
        keys_to_delete.append(f"chat_meta:{cid}")
        keys_to_delete.append(f"chat_polls:{cid}")
        if clear_usage:
            ukey = f"usage:chat:{cid}"
            keys_to_delete.append(ukey)
            usage_keys.append(ukey)
        smembers_cmds.append(["SMEMBERS", f"chat_polls:{cid}"])

    for res in redis.pipeline(smembers_cmds):
        if isinstance(res, list):
            for pid in res:
                if pid:
                    poll_ids_to_delete.add(str(pid))

    poll_meta_keys = redis.scan_keys("poll_meta:*")
    if poll_meta_keys:
        meta_vals = redis.pipeline([["GET", pk] for pk in poll_meta_keys])
        for pk, raw_meta in zip(poll_meta_keys, meta_vals):
            if not raw_meta:
                continue
            try:
                parsed = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
                if isinstance(parsed, dict) and str(parsed.get("chat_id")) in target_set:
                    poll_ids_to_delete.add(pk.split("poll_meta:", 1)[-1])
            except Exception:
                pass

    for pid in poll_ids_to_delete:
        keys_to_delete.append(f"poll_meta:{pid}")
        keys_to_delete.append(f"poll_votes:{pid}")

    deleted_keys = redis.delete_batched(keys_to_delete)
    return {
        "ok": True,
        "mode": "selected",
        "deleted_chats": len(target_ids),
        "deleted_polls": len(poll_ids_to_delete),
        "deleted_usage_keys": len(usage_keys),
        "deleted_keys": deleted_keys,
    }


def _parse_event_body(event):
    raw_body = event.get("body") or ""
    if not raw_body:
        return {}
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8", errors="ignore")
    try:
        return json.loads(raw_body)
    except Exception:
        return {}


def handler(event, context):
    try:
        return _handler_inner(event, context)
    except Exception as e:
        print(f"YC Function fatal error: {e}")
        return _json_response(500, {"ok": False, "error": f"Критическая ошибка функции: {str(e)[:180]}"}, "*")


def _handler_inner(event, context):
    cfg = _get_env_config()
    origin = cfg["allowed_origin"]
    method = (event.get("httpMethod") or "GET").upper()
    query = event.get("queryStringParameters") or {}
    action = (query.get("action") or "").strip().lower()

    if method == "OPTIONS":
        return {
            "statusCode": 204,
            "headers": _cors_headers(origin),
            "isBase64Encoded": False,
            "body": "",
        }

    # Если ?action= не передан — отдаём HTML-интерфейс Mini App прямо из функции
    if not action:
        if method != "GET":
            return _json_response(405, {"ok": False, "error": "Method not allowed"}, origin)
        if not os.path.exists(HTML_PATH):
            return _json_response(
                404,
                {"ok": False, "error": "index.html не найден рядом с index.py"},
                origin,
            )
        with open(HTML_PATH, "r", encoding="utf-8") as f:
            return _html_response(200, f.read())

    # Все API-действия строго защищены подписью Telegram initData и ADMIN_ID
    headers_lower = {str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()}
    init_data = headers_lower.get("x-telegram-init-data", "")
    ok, user, err = validate_telegram_init_data(init_data, cfg["tg_token"], cfg["admin_id"])
    if not ok:
        status = 403 if err == "Доступ разрешён только создателю бота" else 401
        return _json_response(status, {"ok": False, "error": err}, origin)

    if action == "balance":
        return _json_response(200, fetch_deepseek_balance(cfg["deepseek_key"]), origin)

    redis = UpstashRestClient(cfg["redis_url"], cfg["redis_token"])

    try:
        if action == "overview":
            data = build_admin_overview(redis, cfg)
            data["ok"] = True
            data["admin"] = {
                "id": user.get("id"),
                "first_name": user.get("first_name", ""),
                "username": user.get("username", ""),
            }
            return _json_response(200, data, origin)

        if action == "delete_chats":
            if method != "POST":
                return _json_response(405, {"ok": False, "error": "Для delete_chats нужен POST"}, origin)
            body = _parse_event_body(event)
            mode = (body.get("mode") or "selected").strip().lower()
            if mode not in ("selected", "all"):
                return _json_response(400, {"ok": False, "error": "Неверный режим удаления"}, origin)
            chat_ids = body.get("chat_ids")
            if mode == "selected" and not isinstance(chat_ids, list):
                return _json_response(400, {"ok": False, "error": "Ожидается список chat_ids"}, origin)
            clear_usage = bool(body.get("clear_usage", False))
            result = delete_chats_data(redis, mode=mode, chat_ids=chat_ids, clear_usage=clear_usage)
            return _json_response(200 if result.get("ok") else 400, result, origin)

        return _json_response(400, {"ok": False, "error": f"Неизвестное действие: {action}"}, origin)

    except Exception as e:
        print(f"YC Function error (action={action}): {e}")
        return _json_response(500, {"ok": False, "error": f"Ошибка сервера: {str(e)[:180]}"}, origin)
