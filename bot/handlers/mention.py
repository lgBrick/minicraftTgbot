"""Обработчик @упоминания бота в чате."""

import json
import random
import re
from datetime import datetime

from bot.clients import bot
from bot.config import BOT_USERNAME_LOWER, MAX_PHOTOS, MSK_TZ, PROMPT_MAX_CHARS
from bot.handlers.games import build_games_markup
from bot.handlers.polls import send_poll_and_save
from bot.handlers.telegram_ui import edit_safe
from bot.prompts import THINKING_PHRASES
from bot.services.asr import (
    extract_audio_info,
    format_duration,
    transcribe_telegram_audio,
)
from bot.services.games import extract_send_games_from_reply
from bot.services.llm import format_llm_error, generate_chat_reply
from bot.services.media import build_multimodal_payload
from bot.services.parser import (
    extract_message_segments,
    get_user_label,
    is_real_reply,
    segments_to_plain_text,
)
from bot.services.polls import extract_create_poll_from_reply
from bot.storage.chat_store import (
    load_chat_history,
    record_token_usage,
    save_chat_meta,
    save_to_history,
)
from bot.storage.poll_store import load_poll_votes


def _normalize_for_compare(text):
    """Убирает разметку бота, чтобы сравнить текст из истории Redis с plain-текстом из Telegram."""
    if not text:
        return ""
    cleaned = re.sub(r"\[/?QUOTE\]|\*\*|`", "", text)
    return " ".join(cleaned.split())


def _cap_segments_text(segments, max_chars):
    """Ограничивает суммарный текст в сегментах (не трогая фото-сегменты)."""
    if max_chars <= 0:
        return [seg for seg in segments if seg.get("type") != "text"]
    remaining = max_chars
    capped = []
    for seg in segments:
        if seg.get("type") != "text":
            capped.append(seg)
            continue
        if remaining <= 0:
            continue
        text = seg.get("text") or ""
        if len(text) <= remaining:
            capped.append(seg)
            remaining -= len(text)
        else:
            capped.append({**seg, "text": text[:remaining].rstrip() + "… [обрезано]"})
            remaining = 0
    return capped


def handle_mention(message, raw_msg=None):
    save_chat_meta(message.chat)
    history = load_chat_history(message.chat.id)
    user_segments = extract_message_segments(
        message,
        raw_msg,
        strip_bot_mention=True,
        votes_loader=load_poll_votes,
    )
    reply_segments = []
    reply_author = ""
    skip_reply_in_history = False
    is_reply_to_self = False
    reply_has_poll = False
    sent_msg = None

    if is_real_reply(message):
        orig = message.reply_to_message
        raw_reply = raw_msg.get("reply_to_message") if isinstance(raw_msg, dict) else None
        reply_segments = extract_message_segments(
            orig,
            raw_reply,
            votes_loader=load_poll_votes,
        )
        reply_author = get_user_label(orig.from_user)

        orig_username = (getattr(orig.from_user, "username", None) or "").lower()
        is_reply_to_self = bool(
            orig.from_user and orig.from_user.is_bot and orig_username == BOT_USERNAME_LOWER.lstrip("@")
        )

        # Распознаём голосовое сообщение или кружочек, на который ответили
        audio_info = extract_audio_info(orig, raw_reply)
        if audio_info:
            status_text = "🎧 Слушаю кружочек…" if audio_info["kind"] == "video_note" else "🎧 Слушаю голосовое…"
            sent_msg = bot.reply_to(message, status_text)
            dur_str = format_duration(audio_info.get("duration"))
            header = f"{audio_info['label']} ({dur_str})" if dur_str else audio_info["label"]

            transcript, asr_err = transcribe_telegram_audio(audio_info)
            if transcript:
                reply_segments.append({
                    "type": "text",
                    "text": f"[{header}]: {transcript}",
                })
            elif asr_err is None:
                reply_segments.append({
                    "type": "text",
                    "text": f"[{header} — речь не распознана или в записи тишина]",
                    "skip_history": True,
                })
            elif asr_err == "not_configured":
                reply_segments.append({
                    "type": "text",
                    "text": (
                        f"[Пользователь ответил на {audio_info['label'].lower()}, "
                        "но сервис распознавания речи tinyasr ещё не настроен в переменных окружения. "
                        "Скажи об этом коротко и предложи прислать текст.]"
                    ),
                    "skip_history": True,
                })
            elif asr_err.startswith("too_long:"):
                reply_segments.append({
                    "type": "text",
                    "text": (
                        f"[Пользователь ответил на слишком длинное {audio_info['label'].lower()} "
                        f"({asr_err.split(':', 1)[1]}), оно превышает лимит распознавания. "
                        "Скажи об этом коротко.]"
                    ),
                    "skip_history": True,
                })
            else:
                print(f"[ASR error chat={message.chat.id}] {asr_err}")
                reply_segments.append({
                    "type": "text",
                    "text": (
                        f"[Пользователь ответил на {audio_info['label'].lower()}, "
                        "но не удалось его расшифровать (ошибка сервиса или слишком большой файл). "
                        "Скажи об этом коротко и попроси переслать текстом.]"
                    ),
                    "skip_history": True,
                })

        # Своё сообщение всегда отдаём модели для анализа, но НЕ дублируем его в Redis
        # Исключение: реплай на опрос — сохраняем актуальный срез голосов в истории этого хода
        reply_has_poll = any(s.get("is_poll") for s in reply_segments)
        if is_reply_to_self and not reply_has_poll:
            skip_reply_in_history = True

        has_quote = bool(getattr(message, "quote", None) and getattr(message.quote, "text", None))
        if not reply_segments and not has_quote:
            reply_segments = [{
                "type": "text",
                "text": (
                    "[Пользователь ответил на сообщение, содержимое которого Telegram Bot API "
                    "не передал боту (например, стикер, видео или неподдерживаемое вложение). "
                    "Скажи пользователю прямо, что не видишь содержимое этого сообщения, "
                    "и попроси переслать текст или картинку.]"
                ),
            }]

    if not user_segments and not reply_segments:
        bot.reply_to(message, "Привет! Задай вопрос, скинь фото или тегни меня в ответе на сообщение 💡")
        return

    if sent_msg is None:
        sent_msg = bot.reply_to(message, random.choice(THINKING_PHRASES))

    # Актуальная дата и время по МСК в сообщении пользователя (кэш SYSTEM_PROMPT не сбрасывается)
    days_ru = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    msk_dt = datetime.now(MSK_TZ)
    msk_now = f"{msk_dt.strftime('%d.%m.%Y %H:%M')} {days_ru[msk_dt.weekday()]}"

    sender_name = get_user_label(message.from_user)
    prompt_segments = []

    if reply_segments:
        orig_plain = segments_to_plain_text(reply_segments).strip()
        last_assistant = (
            history[-1].get("content")
            if (history and history[-1].get("role") == "assistant")
            else ""
        )
        is_exact_prev_assistant = bool(
            is_reply_to_self
            and not reply_has_poll
            and user_segments
            and orig_plain
            and last_assistant
            and _normalize_for_compare(last_assistant) == _normalize_for_compare(orig_plain)
        )
        if is_exact_prev_assistant:
            prompt_segments.append({
                "type": "text",
                "text": "[В ответ на твоё прошлое сообщение выше]",
                "skip_history": True,
            })
        else:
            user_text_len = sum(len(s.get("text") or "") for s in user_segments if s["type"] == "text")
            reply_budget = max(2000, PROMPT_MAX_CHARS - user_text_len - 500)
            bounded_reply = _cap_segments_text(reply_segments, reply_budget)
            prompt_segments.append({
                "type": "text",
                "text": f"[Реплай на {reply_author}]:",
                "skip_history": skip_reply_in_history,
            })
            for seg in bounded_reply:
                seg_skip = bool(skip_reply_in_history or seg.get("skip_history"))
                prompt_segments.append({**seg, "skip_history": seg_skip})

    if user_segments:
        has_user_text = any(s["type"] == "text" for s in user_segments)
        if has_user_text:
            prompt_segments.append({"type": "text", "text": f"[{msk_now} | {sender_name}]:"})
        else:
            prompt_segments.append({"type": "text", "text": f"[{msk_now} | {sender_name}] скинул фото:"})
            prompt_segments.append({
                "type": "text",
                "text": "Посмотри, что на нём, и прокомментируй.",
                "skip_history": True,
            })
        prompt_segments.extend(user_segments)
    else:
        prompt_segments.append({"type": "text", "text": f"[{msk_now} | {sender_name}]"})

    content_for_model, text_for_history = build_multimodal_payload(prompt_segments, max_photos=MAX_PHOTOS)

    try:
        raw_reply_text, usage = generate_chat_reply(history, content_for_model)

        if usage:
            cache_hit = getattr(usage, "prompt_cache_hit_tokens", None)
            cache_miss = getattr(usage, "prompt_cache_miss_tokens", None)
            print(
                f"[Usage chat={message.chat.id}] "
                f"prompt={usage.prompt_tokens} (hit={cache_hit}, miss={cache_miss}), "
                f"completion={usage.completion_tokens}, total={usage.total_tokens}"
            )
            record_token_usage(message.chat.id, usage)

        raw_reply_text, wants_games = extract_send_games_from_reply(raw_reply_text)
        games_markup = build_games_markup(message.chat.type) if wants_games else None

        visible_text, poll_spec, poll_parse_err = extract_create_poll_from_reply(raw_reply_text)
        if poll_spec:
            comment_text = visible_text or "Запилил опрос, погнали голосовать 👇"
            edit_safe(message.chat.id, sent_msg.message_id, comment_text, reply_markup=games_markup)
            compact_spec = {
                "question": poll_spec["question"],
                "options": poll_spec["options"],
                "is_anonymous": poll_spec["is_anonymous"],
                "allows_multiple_answers": poll_spec["allows_multiple_answers"],
                "type": poll_spec["type"],
            }
            if poll_spec["type"] == "quiz" and poll_spec.get("correct_option_id") is not None:
                compact_spec["correct_option_id"] = poll_spec["correct_option_id"]
                if poll_spec.get("explanation"):
                    compact_spec["explanation"] = poll_spec["explanation"]
            history_assistant_text = (
                f"{comment_text}\n[CREATE_POLL]{json.dumps(compact_spec, ensure_ascii=False)}[/CREATE_POLL]"
            )
            try:
                send_poll_and_save(
                    chat_id=message.chat.id,
                    spec=poll_spec,
                    reply_to_message_id=message.message_id,
                    message_thread_id=getattr(message, "message_thread_id", None),
                )
            except Exception as poll_err:
                bot.send_message(
                    chat_id=message.chat.id,
                    text=f"⚠️ Комментарий оставил, но Telegram не дал отправить опрос: {str(poll_err)[:120]}",
                    reply_to_message_id=message.message_id,
                    message_thread_id=getattr(message, "message_thread_id", None),
                )
            save_to_history(message.chat.id, text_for_history, history_assistant_text)
        elif poll_parse_err:
            err_note = "\n\n⚠️ Не смог корректно собрать параметры опроса — попробуй уточнить варианты или используй /opros."
            final_text = (visible_text + err_note).strip()
            save_to_history(message.chat.id, text_for_history, visible_text or "Не удалось создать опрос.")
            edit_safe(message.chat.id, sent_msg.message_id, final_text, reply_markup=games_markup)
        else:
            final_reply = raw_reply_text or ("Лови мини-игры Arcade — жми кнопку ниже 👇" if wants_games else "")
            save_to_history(message.chat.id, text_for_history, final_reply)
            edit_safe(message.chat.id, sent_msg.message_id, final_reply, reply_markup=games_markup)

    except Exception as e:
        edit_safe(message.chat.id, sent_msg.message_id, format_llm_error(e))
