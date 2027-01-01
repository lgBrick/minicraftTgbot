"""Клиент для распознавания голосовых (voice) и кружочков (video_note) через tinyasr (Yandex Cloud Function)."""

import base64
import json
import urllib.error
import urllib.request

from bot.clients import bot
from bot.config import (
    TG_TOKEN,
    TINYASR_MAX_DURATION_SECONDS,
    TINYASR_MAX_INLINE_BYTES,
    TINYASR_SECRET,
    TINYASR_TIMEOUT_SECONDS,
    TINYASR_URL,
)


def is_asr_configured():
    return bool(TINYASR_URL and TINYASR_SECRET)


def format_duration(seconds):
    try:
        total = max(0, int(round(seconds or 0)))
    except (ValueError, TypeError):
        return ""
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def extract_audio_info(message, raw_msg=None):
    """Извлекает информацию о голосовом сообщении (voice) или кружочке (video_note)."""
    raw_dict = raw_msg if isinstance(raw_msg, dict) else {}

    voice = getattr(message, "voice", None) if message else None
    raw_voice = raw_dict.get("voice") if isinstance(raw_dict.get("voice"), dict) else None
    if voice or raw_voice:
        file_id = getattr(voice, "file_id", None) or (raw_voice or {}).get("file_id")
        if file_id:
            return {
                "kind": "voice",
                "label": "Голосовое сообщение",
                "file_id": file_id,
                "duration": getattr(voice, "duration", None) or (raw_voice or {}).get("duration") or 0,
                "file_size": getattr(voice, "file_size", None) or (raw_voice or {}).get("file_size") or 0,
                "ext": ".ogg",
            }

    vnote = getattr(message, "video_note", None) if message else None
    raw_vnote = raw_dict.get("video_note") if isinstance(raw_dict.get("video_note"), dict) else None
    if vnote or raw_vnote:
        file_id = getattr(vnote, "file_id", None) or (raw_vnote or {}).get("file_id")
        if file_id:
            return {
                "kind": "video_note",
                "label": "Кружочек",
                "file_id": file_id,
                "duration": getattr(vnote, "duration", None) or (raw_vnote or {}).get("duration") or 0,
                "file_size": getattr(vnote, "file_size", None) or (raw_vnote or {}).get("file_size") or 0,
                "ext": ".mp4",
            }

    return None


def _post_asr(payload):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url=TINYASR_URL,
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-API-Secret": TINYASR_SECRET,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TINYASR_TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        raw_err = ""
        try:
            raw_err = e.read().decode("utf-8", errors="ignore")[:200]
        except Exception:
            pass
        return None, f"HTTP {e.code}: {raw_err}"
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:160]}"


def transcribe_telegram_audio(audio_info, language="ru"):
    """
    Скачивает голосовое/кружочек из Telegram и расшифровывает через tinyasr Cloud Function.
    Возвращает кортеж (text, error_code_or_message).
    """
    if not audio_info or not audio_info.get("file_id"):
        return None, "missing_audio"

    if not is_asr_configured():
        return None, "not_configured"

    duration = audio_info.get("duration") or 0
    if TINYASR_MAX_DURATION_SECONDS > 0 and duration > TINYASR_MAX_DURATION_SECONDS:
        return None, f"too_long:{format_duration(duration)}"

    file_id = audio_info["file_id"]
    ext = audio_info.get("ext") or ".ogg"

    try:
        file_info = bot.get_file(file_id)
    except Exception as e:
        return None, f"get_file_failed:{str(e)[:120]}"

    file_size = getattr(file_info, "file_size", None) or audio_info.get("file_size") or 0
    payload = {"ext": ext, "language": language}

    # Основной путь: Vercel сам качает из Telegram и шлёт base64 (до 2.4 МБ) — не зависит от доступа YC к api.telegram.org
    if file_size and file_size <= TINYASR_MAX_INLINE_BYTES:
        try:
            audio_bytes = bot.download_file(file_info.file_path)
        except Exception as e:
            return None, f"download_failed:{str(e)[:120]}"
        if len(audio_bytes) <= TINYASR_MAX_INLINE_BYTES:
            payload["audio_b64"] = base64.b64encode(audio_bytes).decode("ascii")
        else:
            payload["file_url"] = f"https://api.telegram.org/file/bot{TG_TOKEN}/{file_info.file_path}"
    elif not file_size:
        try:
            audio_bytes = bot.download_file(file_info.file_path)
        except Exception as e:
            return None, f"download_failed:{str(e)[:120]}"
        if len(audio_bytes) <= TINYASR_MAX_INLINE_BYTES:
            payload["audio_b64"] = base64.b64encode(audio_bytes).decode("ascii")
        else:
            payload["file_url"] = f"https://api.telegram.org/file/bot{TG_TOKEN}/{file_info.file_path}"
    else:
        # Фоллбэк для больших кружочков (> 2.4 МБ): Cloud Function пробует скачать напрямую
        payload["file_url"] = f"https://api.telegram.org/file/bot{TG_TOKEN}/{file_info.file_path}"

    res, err = _post_asr(payload)
    if err or not isinstance(res, dict) or not res.get("ok"):
        return None, err or (res or {}).get("error") or "asr_error"

    return (res.get("text") or "").strip(), None
