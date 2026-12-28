"""
Тонкая обёртка Yandex Cloud Function для админ-панели Telegram Mini App.
Использует только стандартную библиотеку Python (без pip install).
Вся общая бизнес-логика находится в bot/services/admin_core.py.

Для сборки готового ZIP-архива запусти:
    python3 scripts/build_yc.py
Полученный файл dist/yandex_cloud_miniapp.zip загружай в Yandex Cloud Function
с точкой входа index.handler.

Переменные окружения в Yandex Cloud Function:
- TELEGRAM_TOKEN
- DEEPSEEK_API_KEY
- UPSTASH_REDIS_REST_URL  (или KV_REST_API_URL)
- UPSTASH_REDIS_REST_TOKEN (или KV_REST_API_TOKEN)
- ADMIN_ID (необязательно, по умолчанию 1165862896)
- ENABLE_TG_HYDRATION (необязательно, "1" включает дотяжку имён чатов через Telegram API)
"""

import base64
import json
import os
import sys
import urllib.request

CUR_DIR = os.path.dirname(os.path.abspath(__file__))
PARENT_DIR = os.path.dirname(CUR_DIR)
for candidate in (CUR_DIR, PARENT_DIR):
    if os.path.isdir(os.path.join(candidate, "bot")) and candidate not in sys.path:
        sys.path.insert(0, candidate)

from bot.services.admin_core import (  # noqa: E402
    build_admin_overview,
    delete_chats_data,
    fetch_deepseek_balance,
    validate_telegram_init_data,
)

HTML_PATH = os.path.join(CUR_DIR, "index.html")


def _clean_env(val, default=""):
    return (val if val is not None else default).strip().strip('"').strip("'")


def _get_env_config():
    raw_admin = _clean_env(os.getenv("ADMIN_ID"), "1165862896")
    try:
        admin_id = int(raw_admin)
    except ValueError:
        admin_id = 1165862896

    return {
        "tg_token": _clean_env(os.getenv("TELEGRAM_TOKEN")),
        "deepseek_key": _clean_env(os.getenv("DEEPSEEK_API_KEY")),
        "redis_url": _clean_env(os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL")).rstrip("/"),
        "redis_token": _clean_env(os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")),
        "admin_id": admin_id,
        "allowed_origin": _clean_env(os.getenv("ALLOWED_ORIGIN"), "*"),
        "enable_hydration": _clean_env(os.getenv("ENABLE_TG_HYDRATION")) == "1",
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


class UpstashRestClient:
    """Минимальный HTTP-клиент для Upstash Redis REST API (только stdlib)."""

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
                out.append(None if item.get("error") else item.get("result"))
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
            found.extend(res[1] or [])
            if cursor == "0":
                break
        return found

    def delete_keys(self, keys, batch_size=100):
        unique_keys = list(dict.fromkeys(k for k in keys if k))
        deleted = 0
        for i in range(0, len(unique_keys), batch_size):
            chunk = unique_keys[i:i + batch_size]
            self.cmd("DEL", *chunk)
            deleted += len(chunk)
        return deleted

    def set_value(self, key, value, ex=None):
        if ex is not None:
            self.cmd("SET", key, value, "EX", int(ex))
        else:
            self.cmd("SET", key, value)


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
    origin = _clean_env(os.getenv("ALLOWED_ORIGIN"), "*")
    try:
        return _handler_inner(event, context)
    except Exception as e:
        print(f"YC Function fatal error: {e}")
        return _json_response(500, {"ok": False, "error": f"Критическая ошибка функции: {str(e)[:180]}"}, origin)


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
        return _json_response(200, fetch_deepseek_balance(cfg["deepseek_key"], timeout=4), origin)

    redis = UpstashRestClient(cfg["redis_url"], cfg["redis_token"])

    try:
        if action == "overview":
            data = build_admin_overview(
                redis,
                deepseek_key=cfg["deepseek_key"],
                tg_token=cfg["tg_token"],
                enable_hydration=cfg["enable_hydration"],
                max_hydrate=2,
                balance_timeout=4,
            )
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
