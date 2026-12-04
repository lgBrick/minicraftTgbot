import os
import json
import base64
import random
from datetime import datetime, timezone, timedelta
import telebot
from openai import OpenAI
from flask import Flask, request
from upstash_redis import Redis

# === КОНФИГУРАЦИЯ ===
TG_TOKEN = os.getenv("TELEGRAM_TOKEN")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
SECRET_CLEAR_CMD = "/clear_all"
# ADMIN_ID = 123456789  # Раскомментируй и впиши свой ID для защиты команды очистки

BOT_USERNAME = "@minicraftTg_bot"
MODEL_NAME = "deepseek-flash"
HISTORY_LIMIT = 50  # Храним последние 50 сообщений (вопросы к боту + его ответы)

# Инициализация Telegram бота (strictly threaded=False для Serverless)
bot = telebot.TeleBot(TG_TOKEN, threaded=False)

# Инициализация DeepSeek через OpenAI SDK
client = OpenAI(
    api_key=DEEPSEEK_API_KEY,
    base_url="https://api.deepseek.com",
    timeout=45.0
)

# Инициализация Upstash Redis
redis = Redis(
    url=os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL"),
    token=os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")
)

# Системный промпт
SYSTEM_PROMPT = """Ты — свой пацан в телеге. Отвечаешь честно, по делу и без лишней сладости.

Правила общения:
- Ты общаешься в групповом чате с разными людьми. Перед каждым сообщением указан автор в формате [Автор: Имя (@username)]. Всегда обращай внимание, кто именно написал сообщение, и не путай участников чата между собой.
- Говори прямо и по существу, без воды.
- Можно легко подъебать или подколоть, если это в тему.
- Мат используй, когда уместно — не форсируй и не сыпь им через слово.
- Живой сленг как в обычном мужском чате.
- Не будь токсичным и не унижай, но и добреньким придурком тоже не прикидывайся.
- Никаких «я ИИ», «как языковая модель», «к сожалению» и прочей хуйни.
- Если пользователь ответил на чужое сообщение/гайд — сначала опирайся на него; если там нет ответа, отвечай сам.
- Если вопрос касается свежих новостей, ивентов в играх, расписаний, курсов, погоды или фактов — обязательно используй встроенный поиск в интернете. Если с первого запроса нашлись только старые слухи, добей вторым запросом с учётом текущей даты (в том числе на английском, если речь про западную игру).
- Сразу по делу."""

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


# === ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ===

def get_clean_text(message):
    """Извлекает текст или подпись и убирает тег бота"""
    raw = message.text or message.caption or ""
    return raw.replace(BOT_USERNAME, "").strip()


def get_user_label(user):
    """Возвращает понятное имя пользователя: Имя (@username)"""
    if not user:
        return "Неизвестный"
    name = user.first_name or ""
    if user.last_name:
        name = f"{name} {user.last_name}".strip()
    if user.username:
        return f"{name} (@{user.username})" if name else f"@{user.username}"
    return name or "Чувак"


def is_real_reply(message):
    """Отсекает системные привязки тем (форумов) Telegram"""
    if message.reply_to_message is None:
        return False
    thread_id = getattr(message, "message_thread_id", None)
    if thread_id is not None and message.reply_to_message.message_id == thread_id:
        return False
    return True


def get_medium_photo_base64(message):
    """Ищет фото в сообщении или реплае и кодирует в base64"""
    photos = None
    if message.photo:
        photos = message.photo
    elif is_real_reply(message) and message.reply_to_message.photo:
        photos = message.reply_to_message.photo

    if not photos:
        return None

    target_photo = photos[-2] if len(photos) >= 2 else photos[-1]
    try:
        file_info = bot.get_file(target_photo.file_id)
        downloaded = bot.download_file(file_info.file_path)
        return base64.b64encode(downloaded).decode("utf-8")
    except Exception as e:
        print(f"Ошибка загрузки фото: {e}")
        return None


def load_chat_history(chat_id):
    """Загружает последние 50 сообщений чата из Redis"""
    try:
        raw_items = redis.lrange(f"chat_hist:{chat_id}", 0, HISTORY_LIMIT - 1)
        return [json.loads(item) for item in raw_items] if raw_items else []
    except Exception as e:
        print(f"Ошибка чтения Redis: {e}")
        return []


def save_to_history(chat_id, user_text, assistant_text):
    """Сохраняет пару (вопрос + ответ) в Redis и обрезает список до 50 сообщений"""
    try:
        key = f"chat_hist:{chat_id}"
        user_entry = json.dumps({"role": "user", "content": user_text}, ensure_ascii=False)
        bot_entry = json.dumps({"role": "assistant", "content": assistant_text}, ensure_ascii=False)

        pipe = redis.pipeline()
        pipe.rpush(key, user_entry, bot_entry)
        pipe.ltrim(key, -HISTORY_LIMIT, -1)
        pipe.expire(key, 60 * 60 * 24 * 14)
        pipe.exec()
    except Exception as e:
        print(f"Ошибка записи в Redis: {e}")


def edit_safe(chat_id, message_id, text):
    """Редактирует сообщение с Markdown, при ошибке разметки шлёт обычным текстом"""
    try:
        bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode="Markdown")
    except Exception:
        bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text)


# === ОСНОВНАЯ ЛОГИКА ОБРАБОТКИ ===

@bot.message_handler(
    func=lambda m: m.chat.type == "private" and (m.text or "").strip() == SECRET_CLEAR_CMD
)
def handle_clear_db(message):
    # if message.from_user.id != ADMIN_ID:
    #     return

    try:
        keys = redis.keys("chat_hist:*")
        if not keys:
            bot.reply_to(message, "База и так пустая 🤷‍♂️")
            return

        redis.delete(*keys)
        bot.reply_to(message, f"🧹 Готово! Вся база очищена (удалено чатов: {len(keys)}).")
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка при очистке Redis: {str(e)[:100]}")


@bot.message_handler(
    content_types=["text", "photo"],
    func=lambda m: BOT_USERNAME in (m.text or m.caption or "")
)
def handle_mention(message):
    user_question = get_clean_text(message)
    reply_text = ""
    reply_author = ""

    if is_real_reply(message):
        orig = message.reply_to_message
        reply_text = (orig.text or orig.caption or "").strip()
        reply_author = get_user_label(orig.from_user)

    photo_b64 = get_medium_photo_base64(message)

    if not user_question and not photo_b64 and not reply_text:
        bot.reply_to(message, "Привет! Задай вопрос, скинь фото или тегни меня в ответе на сообщение 💡")
        return

    sent_msg = bot.reply_to(message, random.choice(THINKING_PHRASES))

    sender_name = get_user_label(message.from_user)
    prompt_parts = []
    if reply_text:
        prompt_parts.append(f"[Контекст из сообщения от {reply_author}, на которое ответили]:\n{reply_text}")
    if user_question:
        prompt_parts.append(f"[Автор: {sender_name}]: {user_question}")
    elif photo_b64:
        prompt_parts.append(f"[Автор: {sender_name}] скинул фото. Посмотри, что на нём, и прокомментируй.")

    text_for_model = "\n\n".join(prompt_parts)
    text_for_history = f"[Прикреплено фото] {text_for_model}" if photo_b64 else text_for_model

    # Формат входного сообщения для Responses API
    if photo_b64:
        current_user_msg = {
            "role": "user",
            "content": [
                {"type": "input_text", "text": text_for_model},
                {
                    "type": "input_image",
                    "image_url": f"data:image/jpeg;base64,{photo_b64}"
                }
            ]
        }
    else:
        current_user_msg = {"role": "user", "content": text_for_model}

    # Актуальная дата по МСК
    msk_now = datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m.%Y %H:%M МСК")
    instructions = f"{SYSTEM_PROMPT}\n\nАктуальная дата и время сейчас: {msk_now}."

    history = load_chat_history(message.chat.id)
    input_messages = history + [current_user_msg]

    try:
        # Запрос через Responses API со встроенным серверным поиском DeepSeek
        response = client.responses.create(
            model=MODEL_NAME,
            instructions=instructions,
            input=input_messages,
            tools=[{"type": "web_search"}],
            extra_body={"thinking": {"type": "disabled"}}
        )

        final_text = (response.output_text or "").strip() or "Бля, чё-то я завис и ничего не придумал. Напиши еще раз. 🤷‍♂️"

        save_to_history(message.chat.id, text_for_history, final_text)
        edit_safe(message.chat.id, sent_msg.message_id, final_text)

    except Exception as e:
        err = str(e).lower()
        if "429" in err or "rate_limit" in err:
            err_msg = "⚠️ Бля, упёрся в лимит запросов DeepSeek. Подожди немного и попробуй снова."
        elif "402" in err or "balance" in err or "insufficient" in err:
            err_msg = "💸 Бабки на балансе DeepSeek кончились. Админ, иди закинь пару баксов на API."
        elif "401" in err or "403" in err or "authentication" in err:
            err_msg = "🚫 DeepSeek не пускает по ключу. Админ, проверь DEEPSEEK_API_KEY."
        else:
            err_msg = f"❌ Какая-то неведомая хуйня сломалась в мозгах: {str(e)[:120]}..."

        edit_safe(message.chat.id, sent_msg.message_id, err_msg)


# === ВЕБХУК FLASK ДЛЯ VERCEL ===

app = Flask(__name__)


@app.route("/", methods=["POST"])
@app.route("/api/index.py", methods=["POST"])
def webhook():
    if request.headers.get("content-type") != "application/json":
        return "Forbidden", 403

    try:
        json_string = request.get_data().decode("utf-8")
        update = telebot.types.Update.de_json(json_string)
        message = update.message or update.edited_message

        if not message:
            return "OK", 200

        text = message.text or message.caption or ""
        is_secret_cmd = (message.chat.type == "private" and text.strip() == SECRET_CLEAR_CMD)

        if BOT_USERNAME not in text and not is_secret_cmd:
            return "OK", 200

        dedup_key = f"dedup:{message.chat.id}:{message.message_id}"
        if not redis.set(dedup_key, "1", nx=True, ex=60):
            return "OK", 200

        bot.process_new_updates([update])

    except Exception as e:
        print(f"Ошибка вебхука: {e}")

    return "OK", 200