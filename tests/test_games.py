import unittest

from bot.services.games import (
    extract_send_games_from_reply,
    get_games_button_spec,
    is_quick_games_request,
)


class TestGames(unittest.TestCase):
    def test_is_quick_games_request_matches(self):
        for msg in (
            "@minicraftTg_bot игры",
            "@minicraftTg_bot, дай игры!",
            "@minicraftTg_bot поиграть?",
            "@minicraftTg_bot скинь мини-игры",
            "@minicraftTg_bot 2048",
            "@minicraftTg_bot сапёр",
            "@minicraftTg_bot hextris",
            "@minicraftTg_bot arcade",
        ):
            self.assertTrue(is_quick_games_request(msg), msg)

    def test_is_quick_games_request_avoids_false_positives(self):
        for msg in (
            "@minicraftTg_bot какие игры посоветуешь на ПК?",
            "@minicraftTg_bot новости игры 2026",
            "@minicraftTg_bot как пройти 2048 за 5 минут",
            "@minicraftTg_bot привет",
        ):
            self.assertFalse(is_quick_games_request(msg), msg)

    def test_extract_send_games_from_reply(self):
        text, wants = extract_send_games_from_reply("Лови аркаду!\n[SEND_GAMES]")
        self.assertTrue(wants)
        self.assertEqual(text, "Лови аркаду!")

        text2, wants2 = extract_send_games_from_reply("Обычный ответ")
        self.assertFalse(wants2)
        self.assertEqual(text2, "Обычный ответ")

        text3, wants3 = extract_send_games_from_reply("[send_games]")
        self.assertTrue(wants3)
        self.assertEqual(text3, "")

    def test_get_games_button_spec(self):
        priv = get_games_button_spec(
            chat_type="private",
            webapp_url="https://lgbrick.github.io/bot_test/",
            direct_link="https://t.me/minicraftTg_bot/games",
            bot_handle="minicrafttg_bot",
        )
        self.assertEqual(priv["mode"], "web_app")
        self.assertEqual(priv["url"], "https://lgbrick.github.io/bot_test/")

        grp_direct = get_games_button_spec(
            chat_type="supergroup",
            webapp_url="https://lgbrick.github.io/bot_test/",
            direct_link="https://t.me/minicraftTg_bot/games",
            bot_handle="minicrafttg_bot",
        )
        self.assertEqual(grp_direct["mode"], "url")
        self.assertEqual(grp_direct["url"], "https://t.me/minicraftTg_bot/games")

        grp_fallback = get_games_button_spec(
            chat_type="group",
            webapp_url="https://lgbrick.github.io/bot_test/",
            direct_link="",
            bot_handle="minicrafttg_bot",
        )
        self.assertEqual(grp_fallback["mode"], "url")
        self.assertEqual(grp_fallback["url"], "https://t.me/minicrafttg_bot?start=games")


if __name__ == "__main__":
    unittest.main()
