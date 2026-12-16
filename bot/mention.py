import json
import random
from datetime import datetime, timedelta, timezone

from bot.config import (
    BOT_USERNAME_LOWER,
    DEEPSEEK_EXTRA_BODY,
    MAX_OUTPUT_TOKENS,
    MAX_PHOTOS,
    MODEL_NAME,
    SYSTEM_PROMPT,
    THINKING_PHRASES,
    bot,
    client,
)
from bot.formatting import edit_safe
from bot.media import build_multimodal_payload
from bot.parser import extract_message_segments, get_user_label, is_real_reply
from bot.polls import extract_create_poll_from_reply, send_poll_and_save
from bot.storage import load_chat_history, save_to_history


def handle_mention(message, raw_msg=None):
    history = load_chat_history(message.chat.id)
    user_segments = extract_message_segments(message, raw_msg, strip_bot_mention=True)
    reply_segments = []
    reply_author = ""
    skip_reply_in_history = False

    if is_real_reply(message):
        orig = message.reply_to_message
        raw_reply = raw_msg.get("reply_to_message") if isinstance(raw_msg, dict) else None
        reply_segments = extract_message_segments(orig, raw_reply)
        reply_author = get_user_label(orig.from_user)

        orig_username = (getattr(orig.from_user, "username", None) or "").lower()
        is_reply_to_self = bool(
            orig.from_user and orig.from_user.is_bot and orig_username == BOT_USERNAME_LOWER.lstrip("@")
        )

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
                    "не передал боту (например, стикер, голосовое, кружок или неподдерживаемое вложение). "
                    "Скажи пользователю прямо, что не видишь содержимое этого сообщения, "
                    "и попроси переслать текст или картинку.]"
                )
            }]

    if not user_segments and not reply_segments:
        bot.reply_to(message, "Привет! Задай вопрос, скинь фото или тегни меня в ответе на сообщение 💡")
        return

    sent_msg = bot.reply_to(message, random.choice(THINKING_PHRASES))

    # Актуальная дата и время по МСК в самом сообщении пользователя (кэш SYSTEM_PROMPT не сбрасывается)
    days_ru = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
    msk_dt = datetime.now(timezone(timedelta(hours=3)))
    msk_now = f"{days_ru[msk_dt.weekday()]}, {msk_dt.strftime('%d.%m.%Y %H:%M МСК')}"

    sender_name = get_user_label(message.from_user)
    prompt_segments = [{"type": "text", "text": f"[Время: {msk_now}]"}]

    if reply_segments:
        prompt_segments.append({
            "type": "text",
            "text": f"\n[Контекст из сообщения от {reply_author}, на которое ответили]:",
            "skip_history": skip_reply_in_history
        })
        for seg in reply_segments:
            prompt_segments.append({**seg, "skip_history": skip_reply_in_history})

    if user_segments:
        has_user_text = any(s["type"] == "text" for s in user_segments)
        if has_user_text:
            prompt_segments.append({"type": "text", "text": f"\n[Автор: {sender_name}]:"})
        else:
            prompt_segments.append({
                "type": "text",
                "text": f"\n[Автор: {sender_name}] скинул фото. Посмотри, что на нём, и прокомментируй."
            })
        prompt_segments.extend(user_segments)

    content_for_model, text_for_history = build_multimodal_payload(prompt_segments, max_photos=MAX_PHOTOS)
    current_user_msg = {"role": "user", "content": content_for_model}

    # SYSTEM_PROMPT статичный + история с пакетной очисткой -> стабильный Cache Hit
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history + [current_user_msg]

    try:
        response = client.chat.completions.create(
            model=MODEL_NAME,
            messages=messages,
            max_tokens=MAX_OUTPUT_TOKENS,
            extra_body=DEEPSEEK_EXTRA_BODY
        )

        # Логируем расход токенов и попадания в кэш в логах Vercel
        usage = getattr(response, "usage", None)
        if usage:
            cache_hit = getattr(usage, "prompt_cache_hit_tokens", None)
            cache_miss = getattr(usage, "prompt_cache_miss_tokens", None)
            print(
                f"[Usage chat={message.chat.id}] "
                f"prompt={usage.prompt_tokens} (hit={cache_hit}, miss={cache_miss}), "
                f"completion={usage.completion_tokens}, total={usage.total_tokens}"
            )

        msg = response.choices[0].message
        raw_reply_text = (msg.content or "").strip() or "Бля, чё-то я завис и ничего не придумал. Напиши еще раз. 🤷‍♂️"

        visible_text, poll_spec, poll_parse_err = extract_create_poll_from_reply(raw_reply_text)
        if poll_spec:
            comment_text = visible_text or "Запилил опрос, погнали голосовать 👇"
            edit_safe(message.chat.id, sent_msg.message_id, comment_text)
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
                    message_thread_id=getattr(message, "message_thread_id", None)
                )
            except Exception as poll_err:
                bot.send_message(
                    chat_id=message.chat.id,
                    text=f"⚠️ Комментарий оставил, но Telegram не дал отправить опрос: {str(poll_err)[:120]}",
                    reply_to_message_id=message.message_id,
                    message_thread_id=getattr(message, "message_thread_id", None)
                )
            save_to_history(message.chat.id, text_for_history, history_assistant_text)
        elif poll_parse_err:
            err_note = "\n\n⚠️ Не смог корректно собрать параметры опроса — попробуй уточнить варианты или используй /opros."
            final_text = (visible_text + err_note).strip()
            save_to_history(message.chat.id, text_for_history, final_text)
            edit_safe(message.chat.id, sent_msg.message_id, final_text)
        else:
            save_to_history(message.chat.id, text_for_history, raw_reply_text)
            edit_safe(message.chat.id, sent_msg.message_id, raw_reply_text)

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
