import fnmatch
import hashlib
import hmac
import json
import time
import unittest
import urllib.parse
from unittest.mock import patch

from bot.services.admin_core import (
    build_admin_overview,
    delete_chats_data,
    validate_telegram_init_data,
)


class InMemoryRedisAdapter:
    def __init__(self, initial=None):
        self.store = dict(initial or {})

    def scan_keys(self, pattern):
        return [k for k in self.store if fnmatch.fnmatch(k, pattern)]

    def pipeline(self, commands):
        out = []
        for cmd in commands:
            op = cmd[0].upper()
            key = cmd[1]
            if op == "GET":
                out.append(self.store.get(key))
            elif op == "LRANGE":
                out.append(list(self.store.get(key, [])))
            elif op == "HGETALL":
                out.append(dict(self.store.get(key, {})))
            elif op == "SMEMBERS":
                out.append(list(self.store.get(key, [])))
            else:
                raise ValueError(f"Unsupported op: {op}")
        return out

    def delete_keys(self, keys, batch_size=100):
        unique_keys = list(dict.fromkeys(k for k in keys if k))
        for k in unique_keys:
            self.store.pop(k, None)
        return len(unique_keys)

    def set_value(self, key, value, ex=None):
        self.store[key] = value


def make_init_data(bot_token, user_id, auth_date=None):
    params = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "user": json.dumps({"id": user_id, "first_name": "Admin"}, separators=(",", ":")),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    params["hash"] = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(params)


class TestAdminCore(unittest.TestCase):
    def test_validate_init_data(self):
        token = "123:test_token"
        valid = make_init_data(token, user_id=42)
        ok, user, err = validate_telegram_init_data(valid, token, admin_id=42)
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(user["id"], 42)

        ok, _, err = validate_telegram_init_data(valid, token, admin_id=99)
        self.assertFalse(ok)
        self.assertEqual(err, "Доступ разрешён только создателю бота")

        old = make_init_data(token, user_id=42, auth_date=int(time.time()) - 90000)
        ok, _, err = validate_telegram_init_data(old, token, admin_id=42)
        self.assertFalse(ok)
        self.assertIn("устарела", err)

    def test_overview_and_delete_all_counts_unique_polls(self):
        adapter = InMemoryRedisAdapter({
            "chat_hist:-1001": [json.dumps({"role": "user", "content": "hi"})],
            "chat_meta:-1001": json.dumps({"title": "Тест чат", "type": "supergroup"}),
            "chat_polls:-1001": ["p1"],
            "poll_meta:p1": json.dumps({"chat_id": -1001, "question": "Q1"}),
            "poll_votes:p1": {"u:1": json.dumps({"name": "A", "option_ids": [0]})},
            "usage:total": {"requests": "1", "prompt": "100", "hit": "80", "miss": "20", "completion": "50", "total": "150"},
            "usage:chat:-1001": {"requests": "1", "prompt": "100", "hit": "80", "miss": "20", "completion": "50", "total": "150"},
        })

        with patch("bot.services.admin_core.fetch_deepseek_balance", return_value={"ok": True, "is_available": True, "balances": []}):
            overview = build_admin_overview(adapter, deepseek_key="k")

        self.assertEqual(overview["db"]["chat_count"], 1)
        self.assertEqual(overview["db"]["total_messages"], 1)
        self.assertEqual(overview["db"]["total_polls"], 1)
        self.assertEqual(overview["db"]["total_votes"], 1)
        self.assertEqual(overview["usage"]["total"]["cache_hit_rate"], 80.0)
        self.assertEqual(overview["chats"][0]["title"], "Тест чат")

        res = delete_chats_data(adapter, mode="all", clear_usage=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["deleted_polls"], 1)  # Уникальный опрос, а не 2 ключа (meta + votes)
        self.assertIn("usage:total", adapter.store)


if __name__ == "__main__":
    unittest.main()
