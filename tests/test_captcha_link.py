from bot.captcha import captcha_caption, markup, web_link


def test_captcha_message_has_a_button_for_the_public_link_only():
    links = ["http://127.0.0.1:8080/c/x", "https://bot.example.ru/c/x"]
    assert web_link(links) == "https://bot.example.ru/c/x" and web_link(links[:1]) is None and web_link(None) is None
    kb = markup(web_link(links), True)
    rows = [[(b.text, b.url, b.callback_data) for b in row] for row in kb.inline_keyboard]
    assert rows == [[("🧩 Решить капчу", "https://bot.example.ru/c/x", None)], [("🔄 Другая картинка", None, "cap:new")]]
    assert markup(None, False) is None
    assert "Решить капчу" in captcha_caption("interactive", links) and "127.0.0.1" not in captcha_caption("interactive", links)
    assert "127.0.0.1" in captcha_caption("interactive", links[:1])
    assert "reply" in captcha_caption("text", None)
