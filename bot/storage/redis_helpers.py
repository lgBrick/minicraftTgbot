"""Общие утилиты для работы с Upstash Redis SDK и адаптер для admin_core."""

from bot.clients import redis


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


def delete_keys_batched(keys, batch_size=100):
    unique_keys = list(dict.fromkeys(k for k in keys if k))
    deleted_count = 0
    for i in range(0, len(unique_keys), batch_size):
        chunk = unique_keys[i:i + batch_size]
        redis.delete(*chunk)
        deleted_count += len(chunk)
    return deleted_count


class UpstashSdkAdapter:
    """Приводит клиент upstash-redis к простому интерфейсу, который ожидает admin_core."""

    def __init__(self, client=None):
        self.client = client if client is not None else redis

    def scan_keys(self, pattern):
        found = []
        cursor = 0
        while True:
            cursor, keys = self.client.scan(cursor=cursor, match=pattern, count=100)
            if keys:
                found.extend(keys)
            if int(cursor) == 0:
                break
        return found

    def pipeline(self, commands):
        if not commands:
            return []
        pipe = self.client.pipeline()
        for cmd in commands:
            op = str(cmd[0]).upper()
            if op == "LRANGE":
                pipe.lrange(cmd[1], int(cmd[2]), int(cmd[3]))
            elif op == "GET":
                pipe.get(cmd[1])
            elif op == "HGETALL":
                pipe.hgetall(cmd[1])
            elif op == "SMEMBERS":
                pipe.smembers(cmd[1])
            else:
                raise ValueError(f"Неподдерживаемая команда pipeline: {op}")
        return pipe.exec() or []

    def delete_keys(self, keys, batch_size=100):
        unique_keys = list(dict.fromkeys(k for k in keys if k))
        deleted = 0
        for i in range(0, len(unique_keys), batch_size):
            chunk = unique_keys[i:i + batch_size]
            self.client.delete(*chunk)
            deleted += len(chunk)
        return deleted

    def set_value(self, key, value, ex=None):
        if ex is not None:
            self.client.set(key, value, ex=int(ex))
        else:
            self.client.set(key, value)
