"""
Единственное место инициализации внешних SDK-клиентов (Telegram, DeepSeek, Upstash Redis).
Чистые модули (config, keys, utils, services/parser, services/polls, services/admin_core)
не импортируют этот файл — поэтому их можно тестировать без токенов и сети.
"""

import telebot
from openai import OpenAI
from upstash_redis import Redis

from bot.config import (
    DEEPSEEK_API_KEY,
    DEEPSEEK_TIMEOUT_SECONDS,
    REDIS_TOKEN,
    REDIS_URL,
    TG_TOKEN,
)

bot = telebot.TeleBot(TG_TOKEN, threaded=False)

client = OpenAI(
    api_key=DEEPSEEK_API_KEY,
    base_url="https://api.deepseek.com",
    timeout=DEEPSEEK_TIMEOUT_SECONDS,
    max_retries=0,  # Без авторетраев, чтобы при таймауте не списать токены дважды
)

redis = Redis(
    url=REDIS_URL,
    token=REDIS_TOKEN,
)
