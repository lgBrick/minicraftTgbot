import unittest

from bot.utils import (
    format_chat_title,
    format_for_telegram_html,
    format_user_label,
    safe_text,
    split_text_chunks,
)


class TestUtils(unittest.TestCase):
    def test_safe_text_variants(self):
        self.assertEqual(safe_text(None), "")
        self.assertEqual(safe_text("  привет  "), "привет")
        self.assertEqual(safe_text({"text": "  из dict "}), "из dict")
        self.assertEqual(safe_text(["раз", {"caption": "два"}]), "раз два")
        self.assertEqual(safe_text(42), "42")

    def test_format_user_label_dict_and_obj(self):
        self.assertEqual(
            format_user_label({"first_name": "Иван", "username": "ivan"}),
            "Иван (@ivan)",
        )
        self.assertEqual(
            format_user_label({"first_name": "Пётр", "last_name": "Смирнов"}),
            "Пётр Смирнов",
        )
        self.assertEqual(format_user_label({}), "Чувак")
        self.assertEqual(format_user_label(None), "Неизвестный")

        class FakeUser:
            first_name = "Аня"
            last_name = ""
            username = "anya"

        self.assertEqual(format_user_label(FakeUser()), "Аня (@anya)")

    def test_format_chat_title(self):
        self.assertEqual(format_chat_title({"title": "Флудилка"}), "Флудилка")
        self.assertEqual(
            format_chat_title({"first_name": "Макс", "username": "max"}),
            "Макс (@max)",
        )
        self.assertEqual(format_chat_title({"id": -100123}), "Чат -100123")

    def test_format_for_telegram_html(self):
        out = format_for_telegram_html("## Заголовок\n**жирный** и `код` <tag>\n[QUOTE]текст[/QUOTE]")
        self.assertIn("<b>Заголовок</b>", out)
        self.assertIn("<b>жирный</b>", out)
        self.assertIn("<code>код</code>", out)
        self.assertIn("&lt;tag&gt;", out)
        self.assertIn("<blockquote expandable>текст</blockquote>", out)

    def test_split_text_chunks(self):
        self.assertEqual(split_text_chunks("короткий", max_len=100), ["короткий"])
        text = "строка1\nстрока2\nстрока3"
        chunks = split_text_chunks(text, max_len=16)
        self.assertEqual(chunks, ["строка1\nстрока2", "строка3"])


if __name__ == "__main__":
    unittest.main()
