# minicraftTg_bot

Telegram-бот на `pyTelegramBotAPI` + `Flask` (Vercel Serverless) + DeepSeek API + Upstash Redis, с админ-панелью в Telegram Mini App (Vercel или Yandex Cloud Functions).

## Структура проекта

```text
├── api/
│   └── index.py              # Единственная точка входа для Vercel (Flask: вебхук + Admin API)
├── bot/
│   ├── config.py             # Переменные окружения, лимиты, TTL, MSK_TZ (без сетевых клиентов)
│   ├── prompts.py            # Статичный SYSTEM_PROMPT, параметры DeepSeek, фразы ожидания
│   ├── clients.py            # Инициализация SDK-клиентов: bot, openai client, redis
│   ├── keys.py               # Единый реестр ключей и паттернов Redis (только stdlib)
│   ├── utils.py              # Чистые утилиты: safe_text, имена, Markdown->HTML, split_text_chunks
│   ├── storage/              # Слой работы с Upstash Redis
│   │   ├── redis_helpers.py  # scan_redis_keys, delete_keys_batched, UpstashSdkAdapter
│   │   ├── chat_store.py     # История чатов, chat_meta, статистика токенов usage:*
│   │   └── poll_store.py     # poll_meta, chat_polls, poll_votes
│   ├── services/             # Бизнес-логика (без Flask и bot.reply_to)
│   │   ├── parser.py         # Парсинг сообщений, rich_message, цитат, превью, опросов
│   │   ├── polls.py          # Валидация опросов, /opros, [CREATE_POLL], форматирование
│   │   ├── games.py          # Быстрые триггеры, [SEND_GAMES], выбор кнопки Arcade
│   │   ├── media.py          # Параллельная загрузка фото + сборка multimodal payload
│   │   ├── llm.py            # Вызов DeepSeek API и обработка ошибок
│   │   └── admin_core.py     # Общая stdlib-логика админки (Vercel + Yandex Cloud)
│   └── handlers/             # Тонкие обработчики Telegram
│       ├── telegram_ui.py    # edit_safe (отправка/редактирование HTML с fallback)
│       ├── mention.py        # Ответ на @упоминание
│       ├── polls.py          # /opros, poll_answer, send_poll_and_save
│       ├── games.py          # /games, /start games, кнопка портала мини-игр Arcade
│       ├── help.py           # /help (справка по командам)
│       └── admin.py          # /admin, /db_stats, /clear_all
├── public/miniapp/           # Фронтенд админ-панели (HTML / CSS / JS раздельно)
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── yandex_cloud/
│   └── index.py              # Тонкий stdlib handler(event, context) поверх admin_core.py
├── scripts/
│   └── build_yc.py           # Сборка dist/yandex_cloud_miniapp.zip для Yandex Cloud
└── tests/                    # Юнит-тесты чистой логики (stdlib unittest)
```

## Сборка архива для Yandex Cloud Function

Вместо ручного копирования файлов:

```bash
python3 scripts/build_yc.py
```

Скрипт соберёт `dist/yandex_cloud_miniapp.zip` (со встроенными CSS/JS в `index.html` и общим `bot/services/admin_core.py`).
Точка входа в Yandex Cloud: `index.handler`.

## Проверка перед пушем

```bash
python3 -m unittest discover -s tests -v
```
