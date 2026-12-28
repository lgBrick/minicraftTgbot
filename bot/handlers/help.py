"""Обработчик команды /help со справкой по командам и возможностям бота."""

import html

from bot.clients import bot
from bot.config import (
    ADMIN_CMD,
    ADMIN_ID,
    BOT_USERNAME,
    GAMES_CMD,
    HELP_CMD,
    OPROS_CMD,
    SECRET_CLEAR_CMD,
    SECRET_STATS_CMD,
)


def build_help_text(is_private=False, is_admin=False):
    """Формирует HTML-справку по использованию бота (админ-команды видны только создателю в личке)."""
    mention = html.escape(BOT_USERNAME)
    lines = [
        "🤖 <b>Что умеет бот</b>",
        "",
        "<b>Общение с ИИ:</b>",
        f"• Тегни <code>{mention}</code> и задай вопрос — отвечу по-человечески.",
        "• Можно тегать в <b>реплае</b> на текст, фото, статью или опрос.",
        "• Понимаю до 30 фото за раз, ищу свежие факты в интернете и читаю ссылки.",
        "• Умею делать опросы и викторины по обычной просьбе.",
        "",
        "<b>Команды (работают без траты ИИ):</b>",
        f"• <code>{OPROS_CMD}</code> — быстрый опрос. Пример:",
        f"  <code>{OPROS_CMD} Куда идём? | Бар | Баня | Дота</code>",
        "  Флаги: <code>+анон</code> (скрыть имена), <code>+мульти</code> (несколько вариантов).",
        f"• <code>{GAMES_CMD}</code> — мини-игры Arcade (Hextris, Сапёр, 2048).",
        f"• <code>{HELP_CMD}</code> — эта справка.",
    ]

    if is_private and is_admin:
        lines.extend([
            "",
            "<b>Команды создателя (только в личке):</b>",
            f"• <code>{ADMIN_CMD}</code> — открыть админ-панель (Mini App).",
            f"• <code>{SECRET_STATS_CMD}</code> — краткая статистика Redis.",
            f"• <code>{SECRET_CLEAR_CMD}</code> — полная очистка истории и опросов.",
        ])

    return "\n".join(lines)


def handle_help_command(message):
    """Отправляет справку по боту (0 токенов DeepSeek)."""
    is_private = message.chat.type == "private"
    is_admin = bool(message.from_user and message.from_user.id == ADMIN_ID)
    text = build_help_text(is_private=is_private, is_admin=is_admin)
    bot.reply_to(message, text, parse_mode="HTML")
