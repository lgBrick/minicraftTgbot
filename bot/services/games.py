"""Чистая логика интеграции портала мини-игр Arcade (без telebot и Redis)."""

import re

from bot.config import (
    BOT_USERNAME,
    BOT_USERNAME_LOWER,
    GAMES_BUTTON_TEXT,
    GAMES_DIRECT_LINK,
    GAMES_WEBAPP_URL,
)

# Опциональные глаголы в начале короткой фразы («дай игры», «скинь мини-игры», «открой 2048»)
QUICK_GAMES_LEAD_VERBS = frozenset({
    "дай",
    "кинь",
    "скинь",
    "пришли",
    "открой",
    "запусти",
    "покажи",
})

# Короткие явные фразы — перехватываются до DeepSeek (0 токенов)
QUICK_GAMES_PHRASES = frozenset({
    "игры",
    "игра",
    "играть",
    "поиграть",
    "сыграть",
    "хочу играть",
    "хочу поиграть",
    "во что поиграть",
    "ссылку на игры",
    "ссылка на игры",
    "мини игры",
    "мини игра",
    "миниигры",
    "миниигра",
    "аркада",
    "аркады",
    "games",
    "game",
    "play",
    "arcade",
    "2048",
    "сапер",
    "сапёр",
    "сапера",
    "сапёра",
    "minesweeper",
    "hextris",
    "хекстрис",
})

SEND_GAMES_TAG_RE = re.compile(r"\[SEND_GAMES\]", flags=re.IGNORECASE)


def is_quick_games_request(text, bot_username=BOT_USERNAME):
    """Возвращает True, если сообщение целиком является короткой просьбой открыть игры."""
    if not text or not isinstance(text, str):
        return False
    cleaned = re.sub(re.escape(bot_username), "", text, flags=re.IGNORECASE)
    cleaned = cleaned.replace("-", " ").lower()
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    words = cleaned.split()
    if not words:
        return False
    if words[0] in QUICK_GAMES_LEAD_VERBS and len(words) > 1:
        words = words[1:]
    return " ".join(words) in QUICK_GAMES_PHRASES


def extract_send_games_from_reply(text):
    """Удаляет тег [SEND_GAMES] из ответа модели и возвращает (visible_text, wants_games)."""
    if not text:
        return "", False
    if not SEND_GAMES_TAG_RE.search(text):
        return text, False
    visible = SEND_GAMES_TAG_RE.sub("", text).strip()
    return visible, True


def get_games_button_spec(
    chat_type,
    webapp_url=GAMES_WEBAPP_URL,
    direct_link=GAMES_DIRECT_LINK,
    bot_handle=None,
    button_text=GAMES_BUTTON_TEXT,
):
    """
    Выбирает правильный тип кнопки Telegram:
    - в личке: нативный web_app (открывает Mini App напрямую с CloudStorage);
    - в группе: Direct Link из @BotFather (если задан GAMES_DIRECT_LINK), иначе диплинк в личку.
    """
    handle = (bot_handle or BOT_USERNAME_LOWER).lstrip("@")

    if chat_type == "private" and webapp_url and webapp_url.startswith("https://"):
        return {"mode": "web_app", "url": webapp_url, "text": button_text}

    if direct_link and direct_link.startswith("https://"):
        return {"mode": "url", "url": direct_link, "text": button_text}

    return {"mode": "url", "url": f"https://t.me/{handle}?start=games", "text": button_text}
