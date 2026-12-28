"""Чистая логика опросов: извлечение, форматирование, валидация, парсинг /opros и [CREATE_POLL]."""

import html
import json
import re

from bot.config import POLL_VOTERS_MAX_NAMES
from bot.utils import safe_text


def extract_poll_dict(message, raw_dict=None):
    """Безопасно извлекает словарь Poll из raw_dict или объекта message.poll."""
    if isinstance(raw_dict, dict) and isinstance(raw_dict.get("poll"), dict):
        return raw_dict["poll"]

    poll_obj = getattr(message, "poll", None) if message else None
    if not poll_obj:
        return None
    if hasattr(poll_obj, "to_dict"):
        try:
            d = poll_obj.to_dict()
            if isinstance(d, dict):
                return d
        except Exception:
            pass

    options = []
    for opt in getattr(poll_obj, "options", None) or []:
        options.append({
            "text": safe_text(getattr(opt, "text", None)),
            "voter_count": int(getattr(opt, "voter_count", 0) or 0),
        })
    return {
        "id": getattr(poll_obj, "id", None),
        "question": safe_text(getattr(poll_obj, "question", None)),
        "options": options,
        "total_voter_count": int(getattr(poll_obj, "total_voter_count", 0) or 0),
        "is_closed": bool(getattr(poll_obj, "is_closed", False)),
        "is_anonymous": bool(getattr(poll_obj, "is_anonymous", True)),
        "type": getattr(poll_obj, "type", "regular") or "regular",
        "allows_multiple_answers": bool(getattr(poll_obj, "allows_multiple_answers", False)),
        "correct_option_id": getattr(poll_obj, "correct_option_id", None),
        "explanation": safe_text(getattr(poll_obj, "explanation", None)),
    }


def format_poll_segment(poll_dict, votes_by_option=None):
    """
    Форматирует Telegram-опрос (включая счётчики, проценты и ники) в текст для модели.
    votes_by_option: словарь {option_index: [voter_label, ...]} (передаётся снаружи, без прямого Redis).
    """
    if not isinstance(poll_dict, dict):
        return ""

    question = safe_text(poll_dict.get("question")) or "Без вопроса"
    options = poll_dict.get("options") or []
    total_voters = int(poll_dict.get("total_voter_count") or 0)
    is_closed = bool(poll_dict.get("is_closed"))
    is_anonymous = bool(poll_dict.get("is_anonymous", True))
    poll_type = (poll_dict.get("type") or "regular").lower()
    allows_multiple = bool(poll_dict.get("allows_multiple_answers"))
    correct_option_id = poll_dict.get("correct_option_id")
    explanation = safe_text(poll_dict.get("explanation"))

    type_label = "Викторина" if poll_type == "quiz" else "Обычный"
    anon_label = "Анонимный" if is_anonymous else "Открытый"
    status_label = "Закрыт" if is_closed else "Активен"
    multi_label = "да" if allows_multiple else "нет"

    votes_map = votes_by_option if (not is_anonymous and isinstance(votes_by_option, dict)) else {}
    has_any_tracked_voters = any(votes_map.values())

    lines = [
        f"[Опрос | {type_label} | {anon_label} | {status_label} | Мульти: {multi_label}]",
        f"Вопрос: {question}",
        f"Проголосовало: {total_voters}",
    ]

    for idx, opt in enumerate(options):
        if isinstance(opt, dict):
            opt_text = safe_text(opt.get("text")) or f"Вариант {idx + 1}"
            opt_count = int(opt.get("voter_count") or 0)
        else:
            opt_text = safe_text(getattr(opt, "text", None)) or f"Вариант {idx + 1}"
            opt_count = int(getattr(opt, "voter_count", 0) or 0)

        pct = round((opt_count / total_voters) * 100) if total_voters > 0 else 0
        line = f"{idx + 1}. {opt_text} — {opt_count} ({pct}%)"
        if poll_type == "quiz" and correct_option_id is not None and idx == correct_option_id:
            line += " [✓]"

        voters = votes_map.get(idx) or []
        if voters:
            shown = voters[:POLL_VOTERS_MAX_NAMES]
            extra_cnt = len(voters) - len(shown)
            voters_str = ", ".join(shown)
            if extra_cnt > 0:
                voters_str += f" и ещё {extra_cnt}"
            line += f" | Голосовали: {voters_str}"
        lines.append(line)

    if explanation:
        lines.append(f"Пояснение: {explanation}")

    if is_anonymous:
        lines.append("[Опрос анонимный, имена скрыты]")
    elif total_voters > 0 and not has_any_tracked_voters:
        lines.append("[Имена проголосовавших недоступны]")

    return "\n".join(lines)


def normalize_poll_spec(raw_spec):
    """Проверяет и приводит параметры опроса к требованиям Telegram Bot API."""
    if not isinstance(raw_spec, dict):
        return None, "Некорректный формат параметров опроса."

    question = safe_text(raw_spec.get("question"))
    if not question:
        return None, "У опроса должен быть вопрос."
    question = question[:300]

    raw_options = raw_spec.get("options")
    if not isinstance(raw_options, list):
        return None, "Варианты ответа должны быть списком."

    options = []
    for item in raw_options:
        opt_text = safe_text(item)
        if opt_text:
            options.append(opt_text[:100])
        if len(options) >= 10:
            break

    if len(options) < 2:
        return None, "Нужно минимум 2 непустых варианта ответа."

    is_anonymous = bool(raw_spec.get("is_anonymous", False))
    allows_multiple = bool(raw_spec.get("allows_multiple_answers", False))
    poll_type = "quiz" if str(raw_spec.get("type", "regular")).lower() == "quiz" else "regular"
    correct_option_id = None
    explanation = ""

    if poll_type == "quiz":
        allows_multiple = False
        raw_correct = raw_spec.get("correct_option_id")
        try:
            cid = int(raw_correct)
        except (TypeError, ValueError):
            cid = -1
        if 0 <= cid < len(options):
            correct_option_id = cid
            raw_expl = safe_text(raw_spec.get("explanation"))
            if raw_expl:
                explanation = raw_expl[:200]
        else:
            poll_type = "regular"

    return {
        "question": question,
        "options": options,
        "is_anonymous": is_anonymous,
        "allows_multiple_answers": allows_multiple,
        "type": poll_type,
        "correct_option_id": correct_option_id,
        "explanation": explanation,
    }, None


def extract_create_poll_from_reply(text):
    """Извлекает тег [CREATE_POLL]{...}[/CREATE_POLL] из ответа модели."""
    match = re.search(r"\[CREATE_POLL\](.*?)\[/CREATE_POLL\]", text, flags=re.DOTALL | re.IGNORECASE)
    if not match:
        return text, None, False

    visible_text = (text[:match.start()] + text[match.end():]).strip()
    raw_json = match.group(1).strip()
    raw_json = re.sub(r"^```(?:json)?\s*", "", raw_json, flags=re.IGNORECASE)
    raw_json = re.sub(r"\s*```$", "", raw_json).strip()

    try:
        parsed = json.loads(raw_json)
    except Exception as e:
        print(f"Ошибка JSON в CREATE_POLL: {e} | raw={raw_json[:200]}")
        return visible_text, None, True

    spec, err = normalize_poll_spec(parsed)
    if err:
        print(f"Ошибка валидации CREATE_POLL: {err}")
        return visible_text, None, True

    return visible_text, spec, False


def parse_opros_command(text):
    """
    Разбирает команду /opros (без обращения к DeepSeek).
    Поддерживает форматы:
    - /opros Вопрос | Вариант 1 | Вариант 2
    - /opros Вопрос\\nВариант 1\\nВариант 2
    Флаги: +анон (--anon), +мульти (--multi).
    """
    help_text = (
        "📊 <b>Как создать опрос через /opros</b> (без траты ИИ):\n\n"
        "<b>Через черту:</b>\n"
        "<code>/opros Куда идём в пятницу? | Бар | Баня | Дота</code>\n\n"
        "<b>Или с новой строки:</b>\n"
        "<code>/opros Куда идём в пятницу?\nБар\nБаня\nДота</code>\n\n"
        "<b>Флаги (по желанию):</b>\n"
        "• <code>+анон</code> — анонимный опрос (по умолчанию видно кто голосовал)\n"
        "• <code>+мульти</code> — можно выбрать несколько вариантов"
    )

    body = re.sub(
        r"^/opros(?:@[a-z0-9_]+)?(?:\s+|$)",
        "",
        (text or "").strip(),
        count=1,
        flags=re.IGNORECASE,
    ).strip()

    if not body:
        return None, help_text

    is_anonymous = False
    allows_multiple = False

    flag_patterns = [
        (r"(?:^|\s)(\+анон|--anon|\+anon|-anon)(?=\s|$)", "anon"),
        (r"(?:^|\s)(\+мульти|--multi|\+multi|-multi)(?=\s|$)", "multi"),
    ]
    for pat, kind in flag_patterns:
        if re.search(pat, body, flags=re.IGNORECASE):
            if kind == "anon":
                is_anonymous = True
            else:
                allows_multiple = True
            body = re.sub(pat, " ", body, flags=re.IGNORECASE).strip()

    if "|" in body:
        parts = [p.strip() for p in body.split("|") if p.strip()]
    else:
        parts = [p.strip() for p in body.splitlines() if p.strip()]

    if len(parts) < 3:
        return None, "❌ Нужен вопрос и минимум 2 варианта ответа.\n\n" + help_text

    if len(parts) - 1 > 10:
        return None, "❌ Telegram разрешает максимум 10 вариантов ответа в одном опросе."

    spec, err = normalize_poll_spec({
        "question": parts[0],
        "options": parts[1:],
        "is_anonymous": is_anonymous,
        "allows_multiple_answers": allows_multiple,
        "type": "regular",
    })
    if err:
        return None, f"❌ {html.escape(err)}"
    return spec, None
