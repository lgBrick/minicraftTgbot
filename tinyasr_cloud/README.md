# `tinyasr` в Yandex Cloud Functions (0 ₽/мес)

Бесплатное распознавание голосовых (`.ogg` Opus) и кружочков (`.mp4` AAC) через `dkaraush/tinyasr` (`en-ru-uk` + `silero_vad`).

---

## Чеклист «0 ₽/мес без скрытых плат»
- [ ] **НЕ** использовать `Container Registry` / `Serverless Containers` (там хранение образов платное).
- [ ] **Object Storage** — класс **Стандартный**, без версионирования и без CDN (бесплатный лимит `1 ГБ` / мес, наш ZIP занимает `~65 МБ`).
- [ ] **Cloud Function** — среда **Python 3.12**, память **`512 МБ`**, таймаут **`60 секунд`**.
- [ ] **Логи в Monium** — **ВЫКЛЮЧИТЬ** (запись логов платная).
- [ ] **Подготовленные экземпляры** — **`0` / выключены**.
- [ ] **Сеть (VPC)** — **не выбрано**, **Lockbox** и **API Gateway** — **не создавать**.

---

## Пошаговый запуск

### 1. Собери ZIP-архив
```bash
python3 scripts/build_tinyasr_yc.py
```
Получится `dist/tinyasr_yc.zip` (`~65 МБ`, внутри `index.py`, колёса `tinyasr`/`av`/`platformdirs` под Linux x86_64 Python 3.12 и модели `en-ru-uk.tzf.gz` + `silero_vad.onnx.gz`).

### 2. Загрузи ZIP в Object Storage (каталог `minicraft-bot`)
1. В консоли Yandex Cloud открой **Object Storage** → **Создать бакет**:
   - Имя: например, `minicraft-tinyasr`
   - Доступ: **Приватный** (не публичный!)
   - Класс хранилища: **Стандартный**
2. Загрузи внутрь файл `dist/tinyasr_yc.zip`.

### 3. Создай Cloud Function (каталог `minicraft-bot`)
1. Открой **Cloud Functions** → **Создать функцию** → имя `tinyasr-stt`.
2. Среда выполнения: **Python 3.12**.
3. Способ загрузки: **Object Storage** → выбери бакет `minicraft-tinyasr` и объект `tinyasr_yc.zip`.
4. Параметры версии:
   - Точка входа: **`index.handler`**
   - Память: **`512 МБ`**
   - Таймаут: **`60` секунд**
   - Подготовленные экземпляры: **выключены (`0`)**
   - **Логи в Monium:** **выключить**
   - Сеть: **Не выбрано**
5. Переменные окружения:
   - `ASR_API_SECRET` — любая длинная случайная строка (например, сгенерируй через `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`)
   - `ASR_DEFAULT_LANG` — `ru`
   - `ASR_THREADS` — `2`
6. Нажми **Создать версию**.
7. На вкладке **Обзор** включи **Публичная функция** *(запросы всё равно защищены секретным заголовком `X-API-Secret`)* и скопируй **Ссылку для вызова**.

### 4. Подключи в Vercel (`minicraft-tgbot`)
Добавь 2 переменные окружения в настройках проекта на Vercel (и сделай Redeploy):
- `TINYASR_URL` — ссылка на функцию (`https://functions.yandexcloud.net/...`)
- `TINYASR_SECRET` — **та же самая** строка, что в `ASR_API_SECRET`

*(Необязательные настройки в Vercel: `TINYASR_TIMEOUT_SECONDS=40`, `TINYASR_MAX_DURATION_SECONDS=600`.)*

---

## Проверка безопасности и приватности
- Аудиофайлы пишутся только во временный `/tmp` на секунду распознавания и **сразу удаляются** в `finally:`.
- Логи в Monium выключены, БД у функции нет — в Yandex Cloud ничего не сохраняется.
- Без заголовка `X-API-Secret` функция возвращает `401 Unauthorized`.
