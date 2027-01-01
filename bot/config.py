import os
from datetime import timedelta, timezone

# === КОНФИГУРАЦИЯ ===
# Только настройки, константы и чтение ENV — без создания сетевых клиентов!

MSK_TZ = timezone(timedelta(hours=3))


def clean_env(value, default=""):
    """Убирает лишние пробелы и случайные кавычки вокруг значений ENV."""
    return (value if value is not None else default).strip().strip('"').strip("'")


def _int_env(name, default):
    raw = clean_env(os.getenv(name))
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# Токены и ключи API
TG_TOKEN = clean_env(os.getenv("TELEGRAM_TOKEN"))
DEEPSEEK_API_KEY = clean_env(os.getenv("DEEPSEEK_API_KEY"))
WEBHOOK_SECRET = clean_env(os.getenv("WEBHOOK_SECRET"))
REDIS_URL = clean_env(os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL")).rstrip("/")
REDIS_TOKEN = clean_env(os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN"))

# Идентификация бота и админа
BOT_USERNAME = clean_env(os.getenv("BOT_USERNAME"), "@minicraftTg_bot")
BOT_USERNAME_LOWER = BOT_USERNAME.lower()
ADMIN_ID = _int_env("ADMIN_ID", 1165862896)

# Команды бота
SECRET_CLEAR_CMD = "/clear_all"
SECRET_STATS_CMD = "/db_stats"
ADMIN_CMD = "/admin"
OPROS_CMD = "/opros"
GAMES_CMD = "/games"
HELP_CMD = "/help"

# Внешний портал мини-игр (bot_test на GitHub Pages)
GAMES_WEBAPP_URL = clean_env(os.getenv("GAMES_WEBAPP_URL"), "https://lgbrick.github.io/bot_test/")
GAMES_DIRECT_LINK = clean_env(os.getenv("GAMES_DIRECT_LINK"))  # Direct Link из @BotFather (/newapp) для групп
GAMES_BUTTON_TEXT = clean_env(os.getenv("GAMES_BUTTON_TEXT"), "🎮 Играть")

# Внешний сервис распознавания речи tinyasr (Yandex Cloud Function)
TINYASR_URL = clean_env(os.getenv("TINYASR_URL"))
TINYASR_SECRET = clean_env(os.getenv("TINYASR_SECRET"))
TINYASR_TIMEOUT_SECONDS = _int_env("TINYASR_TIMEOUT_SECONDS", 40)
TINYASR_MAX_INLINE_BYTES = 2_400_000  # 2.4 МБ -> ~3.2 МБ base64 (ниже лимита 3.5 МБ YC Functions)
TINYASR_MAX_DURATION_SECONDS = _int_env("TINYASR_MAX_DURATION_SECONDS", 600)  # 10 минут (0 = без лимита)

# Модель и параметры генерации DeepSeek
MODEL_NAME = clean_env(os.getenv("DEEPSEEK_MODEL"), "deepseek-flash")
DEEPSEEK_TIMEOUT_SECONDS = 45.0  # Запас 15 сек до maxDuration: 60 в vercel.json
MAX_OUTPUT_TOKENS = 1500

# Лимиты и сроки хранения (TTL) в Upstash Redis
UPSTASH_FREE_LIMIT_BYTES = 250 * 1024 * 1024  # 250 МБ
DEDUP_TTL_SECONDS = 60                        # Дедупликация повторных доставок вебхука
HISTORY_TTL_SECONDS = 60 * 60 * 24 * 14       # История сообщений чатов (14 дней)
POLL_TTL_SECONDS = 60 * 60 * 24 * 30          # Метаданные и голоса опросов (30 дней)
CHAT_POLLS_TTL_SECONDS = 60 * 60 * 24 * 35    # Индекс опросов чата (35 дней)
CHAT_META_TTL_SECONDS = 60 * 60 * 24 * 90     # Метаданные чатов (90 дней)
USAGE_TTL_SECONDS = 60 * 60 * 24 * 90         # Дневная и чат-статистика токенов (90 дней)

# Пакетная очистка истории для сохранения автокэша DeepSeek (Prefix Caching)
HISTORY_MAX = 36               # Порог, при котором режем историю (18 пар)
HISTORY_KEEP = 18              # Сколько оставляем после среза (9 пар)
HISTORY_ITEM_MAX_CHARS = 1500  # Обрезка «простыней» перед записью в Redis
PROMPT_MAX_CHARS = 16000       # Потолок текста за один запрос
ATTACHMENT_DESC_MAX_CHARS = 400
POLL_VOTERS_MAX_NAMES = 20     # Лимит имён на вариант опроса в контексте модели
MAX_PHOTOS = 30                # Лимит фото за один запрос
PHOTO_DOWNLOAD_WORKERS = 8     # Потоки для параллельной загрузки фото из Telegram
