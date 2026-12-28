import unittest

from bot.services.polls import (
    extract_create_poll_from_reply,
    format_poll_segment,
    normalize_poll_spec,
    parse_opros_command,
)


class TestPolls(unittest.TestCase):
    def test_parse_opros_pipe_and_flags(self):
        spec, err = parse_opros_command("/opros Куда идём? | Бар | Баня +анон +мульти")
        self.assertIsNone(err)
        self.assertEqual(spec["question"], "Куда идём?")
        self.assertEqual(spec["options"], ["Бар", "Баня"])
        self.assertTrue(spec["is_anonymous"])
        self.assertTrue(spec["allows_multiple_answers"])

    def test_parse_opros_multiline(self):
        spec, err = parse_opros_command("/opros@minicraftTg_bot Выбор\nВариант 1\nВариант 2")
        self.assertIsNone(err)
        self.assertEqual(spec["options"], ["Вариант 1", "Вариант 2"])
        self.assertFalse(spec["is_anonymous"])

    def test_parse_opros_validation_errors(self):
        spec, err = parse_opros_command("/opros Только вопрос | Один")
        self.assertIsNone(spec)
        self.assertIn("минимум 2", err)

        spec, err = parse_opros_command("/opros")
        self.assertIsNone(spec)
        self.assertIn("/opros", err)

    def test_normalize_quiz_forces_single_answer(self):
        spec, err = normalize_poll_spec({
            "question": "2+2?",
            "options": ["3", "4"],
            "type": "quiz",
            "allows_multiple_answers": True,
            "correct_option_id": 1,
            "explanation": "Очевидно",
        })
        self.assertIsNone(err)
        self.assertEqual(spec["type"], "quiz")
        self.assertFalse(spec["allows_multiple_answers"])
        self.assertEqual(spec["correct_option_id"], 1)
        self.assertEqual(spec["explanation"], "Очевидно")

    def test_extract_create_poll_from_reply(self):
        raw = (
            "Ща запилим опрос!\n"
            '[CREATE_POLL]```json\n{"question":"Чай или кофе?","options":["Чай","Кофе"]}\n```[/CREATE_POLL]'
        )
        visible, spec, had_err = extract_create_poll_from_reply(raw)
        self.assertFalse(had_err)
        self.assertEqual(visible, "Ща запилим опрос!")
        self.assertEqual(spec["options"], ["Чай", "Кофе"])

        visible2, spec2, had_err2 = extract_create_poll_from_reply("Текст [CREATE_POLL]{bad}[/CREATE_POLL]")
        self.assertTrue(had_err2)
        self.assertIsNone(spec2)
        self.assertEqual(visible2, "Текст")

    def test_format_poll_segment_with_votes(self):
        poll = {
            "id": "p1",
            "question": "Что едим?",
            "options": [
                {"text": "Пицца", "voter_count": 2},
                {"text": "Суши", "voter_count": 0},
            ],
            "total_voter_count": 2,
            "is_anonymous": False,
            "type": "regular",
        }
        text = format_poll_segment(poll, votes_by_option={0: ["Ваня", "Петя"]})
        self.assertIn("1. Пицца — 2 (100%) | Голосовали: Ваня, Петя", text)
        self.assertIn("2. Суши — 0 (0%)", text)


if __name__ == "__main__":
    unittest.main()
