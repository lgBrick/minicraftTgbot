import unittest

from bot.services.parser import (
    extract_message_segments,
    extract_trigger_text,
    is_real_reply,
    segments_to_plain_text,
)


class FakeReply:
    def __init__(self, message_id):
        self.message_id = message_id


class FakeMessage:
    def __init__(self, text=None, reply_to_message=None, message_thread_id=None):
        self.text = text
        self.caption = None
        self.photo = None
        self.quote = None
        self.link_preview_options = None
        self.poll = None
        self.reply_to_message = reply_to_message
        self.message_thread_id = message_thread_id


class TestParser(unittest.TestCase):
    def test_strip_bot_mention(self):
        raw = {"text": "@minicraftTg_bot привет, как дела?"}
        segs = extract_message_segments(None, raw, strip_bot_mention=True)
        self.assertEqual(segs, [{"type": "text", "text": "привет, как дела?"}])

    def test_rich_message_keeps_photo_order(self):
        raw = {
            "rich_message": {
                "blocks": [
                    {"type": "heading", "text": "Гайд"},
                    {"type": "photo", "photo": [{"file_id": "small"}, {"file_id": "med"}, {"file_id": "big"}], "caption": "Шаг 1"},
                    {"type": "list", "items": [{"label": "1.", "text": "Запусти скрипт"}]},
                    {"type": "table", "rows": [{"cells": ["A", "B"]}]},
                ]
            }
        }
        segs = extract_message_segments(None, raw)
        self.assertEqual(segs[0], {"type": "text", "text": "**Гайд**"})
        self.assertEqual(segs[1], {"type": "photo", "file_id": "med", "caption": "Шаг 1"})
        self.assertEqual(segs[2], {"type": "text", "text": "1. Запусти скрипт"})
        self.assertEqual(segs[3], {"type": "text", "text": "A | B"})
        self.assertIn("Шаг 1", segments_to_plain_text(segs))

    def test_extract_trigger_text_skips_preview_and_poll(self):
        raw = {
            "text": "Смотри",
            "link_preview_options": {"url": "https://example.com/@minicraftTg_bot"},
            "poll": {"question": "@minicraftTg_bot", "options": []},
        }
        trigger = extract_trigger_text(None, raw)
        self.assertEqual(trigger, "Смотри")
        self.assertNotIn("@minicraftTg_bot", trigger)

    def test_is_real_reply_ignores_forum_topic_root(self):
        topic_msg = FakeMessage(reply_to_message=FakeReply(10), message_thread_id=10)
        real_reply = FakeMessage(reply_to_message=FakeReply(25), message_thread_id=10)
        self.assertFalse(is_real_reply(topic_msg))
        self.assertTrue(is_real_reply(real_reply))

    def test_poll_votes_loader_callback(self):
        raw = {
            "poll": {
                "id": "poll_42",
                "question": "Идём?",
                "options": [{"text": "Да", "voter_count": 1}],
                "total_voter_count": 1,
                "is_anonymous": False,
            }
        }
        segs = extract_message_segments(
            None,
            raw,
            votes_loader=lambda pid: {0: ["Дима"]} if pid == "poll_42" else {},
        )
        self.assertEqual(len(segs), 1)
        self.assertTrue(segs[0]["is_poll"])
        self.assertIn("Дима", segs[0]["text"])


if __name__ == "__main__":
    unittest.main()
