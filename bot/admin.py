import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from telebot import types

from bot.config import (
    ADMIN_ID,
    DEEPSEEK_API_KEY,
    TG_TOKEN,
    UPSTASH_FREE_LIMIT_BYTES,
    bot,
    redis,
)
from bot.storage import MSK_TZ, save_chat_meta, scan_redis_keys

INIT_DATA_MAX_AGE_SECONDS = 60 * 60 * 24  # 24 часа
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
        raw_val = data.get(field, 0)
        try:
            parsed[field] = int(raw_val or 0)
        except (TypeError, ValueError):
            parsed[field] = 0
    prompt = parsed["prompt"]
    parsed["cache_hit_rate"] = round((parsed["hit"] / prompt) * 100, 1) if prompt > 0 else 0.0
    return parsed


def _empty_usage():
    return {field: 0 for field in USAGE_FIELDS} | {"cache_hit_rate": 0.0}


def validate_telegram_init_data(init_data, max_age_seconds=INIT_DATA_MAX_AGE_SECONDS):
    """Проверяет подпись Telegram WebApp initData (HMAC-SHA256) и доступ по ADMIN_ID."""
    if not TG_TOKEN:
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
    secret_key = hmac.new(b"WebAppData", TG_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        return False, None, "Неверная подпись Telegram initData"

    raw_auth_date = params.get("auth_date")
    try:
        auth_date = int(raw_auth_date)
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
    if user_id is None or int(user_id) != ADMIN_ID:
        return False, None, "Доступ разрешён только создателю бота"

    return True, user, None


def resolve_webapp_url(request_base_url=None):
    """Определяет HTTPS-адрес Mini App (из ENV или текущего домена Vercel)."""
    explicit = (os.getenv("WEBAPP_URL") or "").strip()
    if explicit:
        return explicit.rstrip("/")

    for env_name in ("VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
        host = (os.getenv(env_name) or "").strip()
        if host:
            host = host.replace("https://", "").replace("http://", "").rstrip("/")
            return f"https://{host}/miniapp"

    if request_base_url:
        base = request_base_url.strip().rstrip("/")
        if base.startswith("http://"):
            base = "https://" + base[len("http://"):]
        return f"{base}/miniapp"

    return ""


def handle_admin_command(message, request_base_url=None):
    """Отправляет кнопку запуска Mini App строго только создателю бота."""
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    webapp_url = resolve_webapp_url(request_base_url)
    if not webapp_url or not webapp_url.startswith("https://"):
        bot.reply_to(
            message,
            "⚠️ Не удалось определить HTTPS-адрес Mini App. Укажи переменную WEBAPP_URL в Vercel.",
        )
        return

    # Пробуем закрепить постоянную кнопку меню в личке создателя
    try:
        bot.set_chat_menu_button(
            chat_id=ADMIN_ID,
            menu_button=types.MenuButtonWebApp(
                type="web_app",
                text="Админка",
                web_app=types.WebAppInfo(url=webapp_url),
            ),
        )
    except Exception as e:
        print(f"Не удалось обновить MenuButtonWebApp: {e}")

    markup = types.InlineKeyboardMarkup()
    markup.add(
        types.InlineKeyboardButton(
            text="⚙️ Открыть админ-панель",
            web_app=types.WebAppInfo(url=webapp_url),
        )
    )
    bot.reply_to(
        message,
        "🛠 Панель управления ботом готова. Доступ есть только у тебя.",
        reply_markup=markup,
    )


def fetch_deepseek_balance():
    """Запрашивает текущий баланс аккаунта из официального DeepSeek API."""
    fetched_at = datetime.now(MSK_TZ).isoformat(timespec="seconds")
    if not DEEPSEEK_API_KEY:
        return {
            "ok": False,
            "error": "DEEPSEEK_API_KEY не задан",
            "fetched_at": fetched_at,
        }

    req = urllib.request.Request(
        url="https://api.deepseek.com/user/balance",
        headers={
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        balances = payload.get("balance_infos") or []
        return {
            "ok": True,
            "is_available": bool(payload.get("is_available")),
            "balances": balances,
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


def _try_hydrate_chat_meta(chat_id_str):
    """Лениво подтягивает имя старого чата через Telegram API и кэширует в Redis."""
    try:
        chat = bot.get_chat(int(chat_id_str))
        if chat:
            save_chat_meta(chat)
            return {
                "chat_id": int(chat_id_str),
                "title": (
                    (getattr(chat, "title", None) or "").strip()
                    or " ".join(
                        p
                        for p in (
                            (getattr(chat, "first_name", None) or "").strip(),
                            (getattr(chat, "last_name", None) or "").strip(),
                        )
                        if p
                    )
                    or (f"@{chat.username}" if getattr(chat, "username", None) else f"Чат {chat_id_str}")
                ),
                "username": (getattr(chat, "username", None) or "").strip(),
                "type": (getattr(chat, "type", None) or "unknown").strip(),
                "last_active": None,
            }
    except Exception:
        pass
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


def build_admin_overview():
    """Собирает полную сводку: баланс DeepSeek, расход токенов, размер БД и список чатов."""
    balance = fetch_deepseek_balance()

    hist_keys = scan_redis_keys("chat_hist:*")
    meta_keys = scan_redis_keys("chat_meta:*")
    chat_poll_keys = scan_redis_keys("chat_polls:*")
    poll_meta_keys = scan_redis_keys("poll_meta:*")
    poll_vote_keys = scan_redis_keys("poll_votes:*")
    usage_chat_keys = scan_redis_keys("usage:chat:*")
    usage_daily_keys = scan_redis_keys("usage:daily:*")

    chats_map = {}

    # 1. Читаем историю, мету и usage чатов через один pipeline
    if hist_keys or meta_keys or usage_chat_keys or chat_poll_keys:
        pipe = redis.pipeline()
        for k in hist_keys:
            pipe.lrange(k, 0, -1)
        for k in meta_keys:
            pipe.get(k)
        for k in usage_chat_keys:
            pipe.hgetall(k)
        for k in chat_poll_keys:
            pipe.smembers(k)
        results = pipe.exec() or []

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
            members = raw_members if isinstance(raw_members, (list, set, tuple)) else []
            bucket["polls_bytes"] += _utf8_bytes(k) + _utf8_bytes(members)
            if members:
                bucket["has_polls"] = True

    # 2. Читаем опросы и распределяем по chat_id
    poll_to_chat = {}
    poll_bytes_map = {}
    poll_votes_count_map = {}

    if poll_meta_keys or poll_vote_keys:
        pipe = redis.pipeline()
        for k in poll_meta_keys:
            pipe.get(k)
        for k in poll_vote_keys:
            pipe.hgetall(k)
        poll_results = pipe.exec() or []

        idx = 0
        for k in poll_meta_keys:
            raw_meta = poll_results[idx] if idx < len(poll_results) else None
            idx += 1
            pid = k.split("poll_meta:", 1)[-1]
            b_size = _utf8_bytes(k) + _utf8_bytes(raw_meta)
            poll_bytes_map[pid] = poll_bytes_map.get(pid, 0) + b_size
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

    all_poll_ids = set(poll_bytes_map.keys())
    orphan_polls_count = 0
    orphan_votes_count = 0
    orphan_polls_bytes = 0

    for pid in all_poll_ids:
        cid = poll_to_chat.get(pid)
        p_bytes = poll_bytes_map.get(pid, 0)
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

    # 3. Лениво дотягиваем имена для старых чатов (до 5 шт. за запрос)
    hydrated_count = 0
    for bucket in chats_map.values():
        if hydrated_count >= 5:
            break
        if bucket["title"] == f"Чат {bucket['chat_id_str']}" and bucket["has_history"]:
            hydrated = _try_hydrate_chat_meta(bucket["chat_id_str"])
            hydrated_count += 1
            if hydrated:
                bucket["title"] = hydrated["title"]
                bucket["username"] = hydrated["username"]
                bucket["type"] = hydrated["type"]
                bucket["has_meta"] = True

    # 4. Читаем общую и дневную статистику токенов
    today_msk = datetime.now(MSK_TZ).date()
    last_14_days = [(today_msk - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(13, -1, -1)]
    last_14_keys = [f"usage:daily:{d}" for d in last_14_days]

    pipe = redis.pipeline()
    pipe.hgetall("usage:total")
    for dk in last_14_keys:
        pipe.hgetall(dk)
    usage_results = pipe.exec() or []

    total_usage_dict = _hgetall_to_dict(usage_results[0] if usage_results else {})
    total_usage = _parse_usage_hash(total_usage_dict)
    service_usage_bytes = _utf8_bytes("usage:total") + _utf8_bytes(total_usage_dict)

    daily_series = []
    for i, day_str in enumerate(last_14_days):
        raw_day = usage_results[i + 1] if (i + 1) < len(usage_results) else {}
        day_dict = _hgetall_to_dict(raw_day)
        if day_dict:
            service_usage_bytes += _utf8_bytes(last_14_keys[i]) + _utf8_bytes(day_dict)
        parsed_day = _parse_usage_hash(day_dict)
        parsed_day["date"] = day_str
        daily_series.append(parsed_day)

    # Учитываем более старые дневные ключи (за пределами 14 дней) только по наличию
    older_daily_keys = [k for k in usage_daily_keys if k not in set(last_14_keys)]
    if older_daily_keys:
        service_usage_bytes += _utf8_bytes(older_daily_keys)

    # 5. Собираем итоговые размеры и доли
    chats_list = []
    total_messages = 0
    total_polls = orphan_polls_count
    total_votes = orphan_votes_count
    total_db_bytes = orphan_polls_bytes + service_usage_bytes

    for bucket in chats_map.values():
        chat_total_bytes = (
            bucket["history_bytes"]
            + bucket["meta_bytes"]
            + bucket["polls_bytes"]
            + bucket["usage_bytes"]
        )
        bucket["total_bytes"] = chat_total_bytes
        total_db_bytes += chat_total_bytes
        total_messages += bucket["messages_count"]
        total_polls += bucket["polls_count"]
        total_votes += bucket["votes_count"]
        chats_list.append(bucket)

    for bucket in chats_list:
        bucket["percent_of_limit"] = round((bucket["total_bytes"] / UPSTASH_FREE_LIMIT_BYTES) * 100, 4)
        bucket["percent_of_db"] = (
            round((bucket["total_bytes"] / total_db_bytes) * 100, 1) if total_db_bytes > 0 else 0.0
        )

    # Сортируем по размеру (самые тяжёлые чаты сверху), затем по активности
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


def _delete_keys_batched(keys, batch_size=100):
    unique_keys = list(dict.fromkeys(k for k in keys if k))
    deleted_count = 0
    for i in range(0, len(unique_keys), batch_size):
        chunk = unique_keys[i:i + batch_size]
        redis.delete(*chunk)
        deleted_count += len(chunk)
    return deleted_count


def delete_chats_data(mode, chat_ids=None, clear_usage=False):
    """Удаляет данные выбранных чатов или всей БД целиком."""
    if mode == "all":
        hist_keys = scan_redis_keys("chat_hist:*")
        meta_keys = scan_redis_keys("chat_meta:*")
        chat_poll_keys = scan_redis_keys("chat_polls:*")
        poll_meta_keys = scan_redis_keys("poll_meta:*")
        poll_vote_keys = scan_redis_keys("poll_votes:*")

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
            usage_chat_keys = scan_redis_keys("usage:chat:*")
            for k in usage_chat_keys:
                target_chat_ids.add(k.split("usage:chat:", 1)[-1])
            usage_daily_keys = scan_redis_keys("usage:daily:*")
            usage_keys = ["usage:total"] + usage_daily_keys + usage_chat_keys

        deleted_keys = _delete_keys_batched(data_keys + usage_keys)
        return {
            "ok": True,
            "mode": "all",
            "deleted_chats": len(target_chat_ids),
            "deleted_polls": len(set(poll_meta_keys) | set(poll_vote_keys)),
            "deleted_usage_keys": len(usage_keys),
            "deleted_keys": deleted_keys,
        }

    # Выборочное удаление конкретных чатов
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

    pipe = redis.pipeline()
    for cid in target_ids:
        keys_to_delete.append(f"chat_hist:{cid}")
        keys_to_delete.append(f"chat_meta:{cid}")
        keys_to_delete.append(f"chat_polls:{cid}")
        if clear_usage:
            ukey = f"usage:chat:{cid}"
            keys_to_delete.append(ukey)
            usage_keys.append(ukey)
        pipe.smembers(f"chat_polls:{cid}")
    poll_set_results = pipe.exec() or []

    for res in poll_set_results:
        if isinstance(res, (list, set, tuple)):
            for pid in res:
                if pid:
                    poll_ids_to_delete.add(str(pid))

    # Также находим старые опросы без индекса chat_polls:*
    poll_meta_keys = scan_redis_keys("poll_meta:*")
    if poll_meta_keys:
        p_pipe = redis.pipeline()
        for pk in poll_meta_keys:
            p_pipe.get(pk)
        meta_vals = p_pipe.exec() or []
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

    deleted_keys = _delete_keys_batched(keys_to_delete)
    return {
        "ok": True,
        "mode": "selected",
        "deleted_chats": len(target_ids),
        "deleted_polls": len(poll_ids_to_delete),
        "deleted_usage_keys": len(usage_keys),
        "deleted_keys": deleted_keys,
    }
