"""Обработчик команды /games и отправки кнопки запуска портала мини-игр Arcade."""

from telebot import types

from bot.clients import bot
from bot.config import BOT_USERNAME_LOWER, GAMES_BUTTON_TEXT, GAMES_DIRECT_LINK, GAMES_WEBAPP_URL
from bot.services.games import get_games_button_spec

DEFAULT_GAMES_TEXT = (
    "🎮 <b>Arcade — мини-игры</b>\n"
    "Внутри: <b>Hextris</b>, <b>Minesweeper (Сапёр)</b> и <b>2048</b>.\n"
    "Жми кнопку ниже, чтобы открыть:"
)


def build_games_markup(chat_type):
    """Собирает inline-клавиатуру с кнопкой открытия портала мини-игр."""
    spec = get_games_button_spec(
        chat_type=chat_type,
        webapp_url=GAMES_WEBAPP_URL,
        direct_link=GAMES_DIRECT_LINK,
        bot_handle=BOT_USERNAME_LOWER.lstrip("@"),
        button_text=GAMES_BUTTON_TEXT,
    )
    markup = types.InlineKeyboardMarkup()
    if spec["mode"] == "web_app":
        markup.add(
            types.InlineKeyboardButton(
                text=spec["text"],
                web_app=types.WebAppInfo(url=spec["url"]),
            )
        )
    else:
        markup.add(types.InlineKeyboardButton(text=spec["text"], url=spec["url"]))
    return markup


def handle_games_command(message, reply_text=None):
    """Отправляет кнопку запуска портала мини-игр (0 токенов DeepSeek)."""
    text = reply_text or DEFAULT_GAMES_TEXT
    markup = build_games_markup(message.chat.type)
    try:
        bot.reply_to(message, text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        bot.reply_to(message, "🎮 Мини-игры Arcade — жми кнопку ниже:", reply_markup=markup)
