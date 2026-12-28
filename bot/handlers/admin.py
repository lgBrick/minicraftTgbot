"""Административные команды в личке бота (/admin, /db_stats, /clear_all)."""

import json
import os

from telebot import types

from bot.clients import bot, redis
from bot.config import ADMIN_ID
from bot.keys import (
    PATTERN_CHAT_HIST,
    PATTERN_CHAT_META,
    PATTERN_CHAT_POLLS,
    PATTERN_POLL_META,
    PATTERN_POLL_VOTES,
    PREFIX_CHAT_HIST,
    chat_meta_key,
)
from bot.storage.redis_helpers import delete_keys_batched, scan_redis_keys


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


def handle_clear_db(message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    try:
        hist_keys = scan_redis_keys(PATTERN_CHAT_HIST)
        meta_keys = scan_redis_keys(PATTERN_CHAT_META)
        chat_poll_keys = scan_redis_keys(PATTERN_CHAT_POLLS)
        poll_keys = scan_redis_keys(PATTERN_POLL_VOTES) + scan_redis_keys(PATTERN_POLL_META)
        all_keys = list(dict.fromkeys(hist_keys + meta_keys + chat_poll_keys + poll_keys))

        if not all_keys:
            bot.reply_to(message, "База и так пустая 🤷‍♂️")
            return

        delete_keys_batched(all_keys)
        bot.reply_to(
            message,
            f"🧹 Готово! Вся база очищена (чатов: {len(hist_keys)}, ключей опросов: {len(poll_keys)}).",
        )
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка при очистке Redis: {str(e)[:100]}")


def handle_db_stats(message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    try:
        lines = []
        for k in scan_redis_keys(PATTERN_CHAT_HIST):
            length = redis.llen(k)
            chat_id = k.split(PREFIX_CHAT_HIST, 1)[-1]
            meta_raw = redis.get(chat_meta_key(chat_id))
            title = ""
            if meta_raw:
                try:
                    title = json.loads(meta_raw).get("title") or ""
                except Exception:
                    pass
            label = f"{title} ({k})" if title else k
            lines.append(f"• {label} — {length} сообщ.")

        poll_vote_keys = scan_redis_keys(PATTERN_POLL_VOTES)
        poll_meta_keys = scan_redis_keys(PATTERN_POLL_META)
        if poll_vote_keys or poll_meta_keys:
            lines.append(f"• Опросы: мета={len(poll_meta_keys)}, с голосами={len(poll_vote_keys)}")
            for pk in poll_vote_keys[:10]:
                voters_count = redis.hlen(pk)
                lines.append(f"  ↳ {pk} — {voters_count} голосов")

        text = "\n".join(lines) if lines else "База пустая 🤷‍♂️"
        bot.reply_to(message, text)
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка чтения Redis: {str(e)[:100]}")
