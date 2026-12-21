import os

import telebot
from openai import OpenAI
from upstash_redis import Redis

# === КОНФИГУРАЦИЯ ===
TG_TOKEN = os.getenv("TELEGRAM_TOKEN")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")
SECRET_CLEAR_CMD = "/clear_all"
SECRET_STATS_CMD = "/db_stats"
ADMIN_CMD = "/admin"
OPROS_CMD = "/opros"
ADMIN_ID = 1165862896
UPSTASH_FREE_LIMIT_BYTES = 250 * 1024 * 1024  # Лимит бесплатного Upstash Redis (250 МБ)
CHAT_META_TTL_SECONDS = 60 * 60 * 24 * 90     # Срок хранения метаданных чатов (90 дней)
USAGE_TTL_SECONDS = 60 * 60 * 24 * 90         # Срок хранения дневной и чат-статистики токенов (90 дней)
CHAT_POLLS_TTL_SECONDS = 60 * 60 * 24 * 35    # Срок хранения индекса опросов чата (35 дней)

BOT_USERNAME = "@minicraftTg_bot"
BOT_USERNAME_LOWER = BOT_USERNAME.lower()
MODEL_NAME = "deepseek-flash"

# Пакетная очистка истории для сохранения автокэша DeepSeek (Prefix Caching)
HISTORY_MAX = 36               # Порог, при котором режем историю (18 пар)
HISTORY_KEEP = 18              # Сколько оставляем после среза (9 пар)
HISTORY_ITEM_MAX_CHARS = 1500  # Обрезка «простыней» перед записью в Redis
PROMPT_MAX_CHARS = 16000       # Потолок текста за один запрос (достаточно для длинных гайдов)
ATTACHMENT_DESC_MAX_CHARS = 400
POLL_VOTERS_MAX_NAMES = 20     # Лимит имён на вариант опроса в контексте модели
POLL_TTL_SECONDS = 60 * 60 * 24 * 30  # Срок хранения метаданных и голосов опросов (30 дней)
MAX_OUTPUT_TOKENS = 1500
MAX_PHOTOS = 30                # Лимит фото за один запрос (для длинных гайдов со скриншотами)
PHOTO_DOWNLOAD_WORKERS = 8     # Потоки для параллельной загрузки фото из Telegram

bot = telebot.TeleBot(TG_TOKEN, threaded=False)

client = OpenAI(
    api_key=DEEPSEEK_API_KEY,
    base_url="https://api.deepseek.com",
    timeout=45.0,  # Запас 15 сек до maxDuration: 60 в vercel.json
    max_retries=0  # Без авторетраев, чтобы при таймауте не списать токены дважды
)

redis = Redis(
    url=os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL"),
    token=os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")
)

# 100% статичный системный промпт — не менять динамически, чтобы работал автокэш DeepSeek
SYSTEM_PROMPT = """Ты — свой пацан в групповом чате Telegram. Отвечай прямо, по делу, без воды и шаблонной вежливости («я ИИ», «как языковая модель», «к сожалению»). Живой сленг, лёгкие подколы в тему, мат — только когда уместно. Без токсичности и унижений, но и без слащавости.

Контекст и история:
- Перед сообщениями указаны [Дата Время День | Автор] (время по МСК, UTC+3). Различай участников и не приплетай старые темы без повода.
- Если пользователь ответил реплаем — опирайся в первую очередь на цитируемое сообщение; если ответа там нет, отвечай сам.

Поиск и ссылки:
- Используй deepseek_web_search ТОЛЬКО для актуальных/меняющихся фактов (свежие новости, расписания, релизы, курсы, погода, цены). Не ищи в интернете ответы на обычную болтовню, шутки, разбор присланных гайдов/фото или общие знания.
- Если в сообщении есть ссылка — прочитай её через deepseek_read_url.

Время:
- Время последнего сообщения — текущее время по МСК. Переводи пояса точно: UTC +3ч, CET +2ч, CEST +1ч, EST +8ч, EDT +7ч, PST +11ч, PDT +10ч. Указывай оригинал в скобках, например «19:20 МСК (11:20 EST)», проверяй переход через полночь.

Форматирование для Telegram:
- Запрещены Markdown-таблицы (|) и заголовки (###). Списки делай через • или —, важное выделяй **жирным**.
- Если ответ длиннее 10–12 строк (гайд, длинный список) — оборачивай длинную часть в [QUOTE]...[/QUOTE].

Опросы:
- Анализ: опирайся только на переданные данные (вопрос, проценты, имена проголосовавших). Не выдумывай имена, если их нет.
- Создание: при просьбе сделать опрос/викторину напиши короткий комментарий (1–2 предложения) и в конце ровно один блок:
  [CREATE_POLL]{"question": "До 300 символов", "options": ["Вариант 1", "Вариант 2"], "is_anonymous": false, "allows_multiple_answers": false, "type": "regular"}[/CREATE_POLL]
  Не пиши «[Создан опрос: ...]» текстом — без тега [CREATE_POLL] опрос не отправится.
- Правила параметров: 2–10 вариантов (до 100 символов каждый), по умолчанию "is_anonymous": false, "allows_multiple_answers": false, "type": "regular" (меняй только по просьбе). Для "type": "quiz" всегда "allows_multiple_answers": false, обязателен "correct_option_id" (индекс с 0), опционально "explanation" (до 200 символов)."""

# Быстрый встроенный поиск и чтение ссылок без тяжёлых размышлений
DEEPSEEK_EXTRA_BODY = {
    "thinking": {"type": "disabled"},
    "tools": [
        {"type": "deepseek_web_search"},
        {"type": "deepseek_read_url"}
    ]
}

THINKING_PHRASES = [
    "Ща, секунду...",
    "Ок, дай подумать...",
    "Сейчас разберёмся...",
    "Типичный ответ НПС",
    "Ну и говно вопрос...",
    "Интересный факт, я всегда покупаю парты, потому что...",
    "Погоди, ща выдам...",
    "Секунду, мозги включаю..."
]
