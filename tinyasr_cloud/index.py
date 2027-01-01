"""
Yandex Cloud Function для бесплатного распознавания голосовых (.ogg) и кружочков (.mp4)
на базе dkaraush/tinyasr (модель en-ru-uk + Silero VAD, полностью offline=True).

Переменные окружения:
- ASR_API_SECRET   (обязательно) — секретный ключ для заголовка X-API-Secret
- ASR_DEFAULT_LANG (необязательно, по умолчанию "ru")
- ASR_THREADS      (необязательно, по умолчанию "2")
"""

import base64
import hmac
import json
import os
import tempfile
import urllib.request

CUR_DIR = os.path.dirname(os.path.abspath(__file__))
MODELS_DIR = os.path.join(CUR_DIR, "models")
MODEL_PATH = os.path.join(MODELS_DIR, "en-ru-uk.tzf.gz")
VAD_PATH = os.path.join(MODELS_DIR, "silero_vad.onnx.gz")

ALLOWED_EXTS = {".ogg", ".oga", ".opus", ".mp4", ".m4a", ".aac", ".webm", ".wav", ".mp3", ".flac"}
ALLOWED_LANGUAGES = {"ru", "en", "uk"}
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024  # Лимит Telegram Bot API

_model = None


def _get_model():
    global _model
    if _model is not None:
        return _model

    from tinyasr import Model

    threads_raw = (os.getenv("ASR_THREADS") or "2").strip()
    try:
        threads = max(1, min(4, int(threads_raw)))
    except ValueError:
        threads = 2

    _model = Model(
        MODEL_PATH,
        vad=VAD_PATH,
        offline=True,
        threads=threads,
    )
    return _model


def _response(status_code, payload):
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
        },
        "isBase64Encoded": False,
        "body": json.dumps(payload, ensure_ascii=False),
    }


def _get_header(event, name):
    headers = event.get("headers") or {}
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return str(value)
    return ""


def _parse_json_body(event):
    raw_body = event.get("body") or ""
    if not raw_body:
        return {}
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8", errors="ignore")
    return json.loads(raw_body)


def _normalize_ext(raw_ext):
    ext = (raw_ext or ".ogg").strip().lower()
    if not ext.startswith("."):
        ext = f".{ext}"
    if ext not in ALLOWED_EXTS:
        return ".ogg"
    return ext


def _normalize_lang(raw_lang):
    default_lang = (os.getenv("ASR_DEFAULT_LANG") or "ru").strip().lower()
    if default_lang not in ALLOWED_LANGUAGES:
        default_lang = "ru"
    lang = (raw_lang or default_lang).strip().lower()
    return lang if lang in ALLOWED_LANGUAGES else default_lang


def _download_telegram_file(file_url, timeout=20):
    if not file_url.startswith("https://api.telegram.org/file/bot"):
        raise ValueError("Разрешены только URL файлов api.telegram.org")
    req = urllib.request.Request(file_url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_DOWNLOAD_BYTES + 1)
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise ValueError("Файл превышает 20 МБ")
    return data


def handler(event, context):
    secret = (os.getenv("ASR_API_SECRET") or "").strip()
    if not secret:
        return _response(500, {"ok": False, "error": "ASR_API_SECRET is not configured"})

    provided = _get_header(event, "x-api-secret").strip()
    if not provided or not hmac.compare_digest(provided, secret):
        return _response(401, {"ok": False, "error": "Unauthorized"})

    method = (event.get("httpMethod") or "GET").upper()
    if method == "GET":
        return _response(200, {"ok": True, "service": "tinyasr", "model": "en-ru-uk"})

    if method != "POST":
        return _response(405, {"ok": False, "error": "Method not allowed"})

    try:
        body = _parse_json_body(event)
    except (ValueError, TypeError):
        return _response(400, {"ok": False, "error": "Invalid JSON body"})

    ext = _normalize_ext(body.get("ext"))
    language = _normalize_lang(body.get("language"))
    audio_b64 = body.get("audio_b64")
    file_url = (body.get("file_url") or "").strip()

    tmp_path = None
    try:
        if audio_b64:
            audio_bytes = base64.b64decode(audio_b64)
            if not audio_bytes:
                return _response(400, {"ok": False, "error": "Empty audio payload"})
            if len(audio_bytes) > MAX_DOWNLOAD_BYTES:
                return _response(413, {"ok": False, "error": "Audio exceeds 20 MB"})
        elif file_url:
            audio_bytes = _download_telegram_file(file_url)
            if not audio_bytes:
                return _response(400, {"ok": False, "error": "Downloaded audio is empty"})
        else:
            return _response(400, {"ok": False, "error": "audio_b64 or file_url is required"})

        with tempfile.NamedTemporaryFile(suffix=ext, dir="/tmp", delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name

        # Освобождаем байты из памяти перед инференсом
        del audio_bytes

        model = _get_model()
        result = model.transcribe(tmp_path, language=language)
        text = (getattr(result, "text", "") or "").strip()

        return _response(200, {"ok": True, "text": text, "language": language})
    except ValueError as e:
        return _response(400, {"ok": False, "error": str(e)})
    except Exception as e:
        return _response(500, {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"})
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
