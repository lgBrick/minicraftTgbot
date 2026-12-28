"""Обёртка над вызовами DeepSeek API и форматирование ошибок."""

from bot.clients import client
from bot.config import MAX_OUTPUT_TOKENS, MODEL_NAME
from bot.prompts import DEEPSEEK_EXTRA_BODY, SYSTEM_PROMPT


def generate_chat_reply(history, current_user_content):
    """
    Отправляет запрос в DeepSeek с сохранением статичного SYSTEM_PROMPT (автокэш).
    Возвращает (raw_reply_text, usage).
    """
    messages = (
        [{"role": "system", "content": SYSTEM_PROMPT}]
        + list(history)
        + [{"role": "user", "content": current_user_content}]
    )
    response = client.chat.completions.create(
        model=MODEL_NAME,
        messages=messages,
        max_tokens=MAX_OUTPUT_TOKENS,
        extra_body=DEEPSEEK_EXTRA_BODY,
    )
    usage = getattr(response, "usage", None)
    msg = response.choices[0].message
    raw_reply = (msg.content or "").strip() or "Бля, чё-то я завис и ничего не придумал. Напиши еще раз. 🤷‍♂️"
    return raw_reply, usage


def format_llm_error(exc):
    """Превращает исключение DeepSeek SDK в понятное сообщение для чата."""
    err = str(exc).lower()
    if "429" in err or "rate_limit" in err:
        return "⚠️ Бля, упёрся в лимит запросов DeepSeek. Подожди немного и попробуй снова."
    if "402" in err or "balance" in err or "insufficient" in err:
        return "💸 Бабки на балансе DeepSeek кончились. Админ, иди закинь пару баксов на API."
    if "401" in err or "403" in err or "authentication" in err:
        return "🚫 DeepSeek не пускает по ключу. Админ, проверь DEEPSEEK_API_KEY."
    return f"❌ Какая-то неведомая хуйня сломалась в мозгах: {str(exc)[:120]}..."
