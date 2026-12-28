"""Единый реестр ключей и паттернов Redis (только stdlib — переиспользуется в Yandex Cloud)."""

# Префиксы
PREFIX_CHAT_HIST = "chat_hist:"
PREFIX_CHAT_META = "chat_meta:"
PREFIX_CHAT_POLLS = "chat_polls:"
PREFIX_POLL_META = "poll_meta:"
PREFIX_POLL_VOTES = "poll_votes:"
PREFIX_USAGE_CHAT = "usage:chat:"
PREFIX_USAGE_DAILY = "usage:daily:"
PREFIX_DEDUP = "dedup:"

# Специальные ключи
USAGE_TOTAL_KEY = "usage:total"

# Паттерны для SCAN
PATTERN_CHAT_HIST = f"{PREFIX_CHAT_HIST}*"
PATTERN_CHAT_META = f"{PREFIX_CHAT_META}*"
PATTERN_CHAT_POLLS = f"{PREFIX_CHAT_POLLS}*"
PATTERN_POLL_META = f"{PREFIX_POLL_META}*"
PATTERN_POLL_VOTES = f"{PREFIX_POLL_VOTES}*"
PATTERN_USAGE_CHAT = f"{PREFIX_USAGE_CHAT}*"
PATTERN_USAGE_DAILY = f"{PREFIX_USAGE_DAILY}*"


def chat_hist_key(chat_id):
    return f"{PREFIX_CHAT_HIST}{chat_id}"


def chat_meta_key(chat_id):
    return f"{PREFIX_CHAT_META}{chat_id}"


def chat_polls_key(chat_id):
    return f"{PREFIX_CHAT_POLLS}{chat_id}"


def poll_meta_key(poll_id):
    return f"{PREFIX_POLL_META}{poll_id}"


def poll_votes_key(poll_id):
    return f"{PREFIX_POLL_VOTES}{poll_id}"


def usage_chat_key(chat_id):
    return f"{PREFIX_USAGE_CHAT}{chat_id}"


def usage_daily_key(day_str):
    return f"{PREFIX_USAGE_DAILY}{day_str}"


def dedup_key(chat_id, message_id):
    return f"{PREFIX_DEDUP}{chat_id}:{message_id}"
