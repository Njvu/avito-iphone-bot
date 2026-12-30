import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from bot import userbot
from bot.matching import Filters
from bot.users import Users


class Message:
    def __init__(self, uid=1, text="/start"):
        self.from_user = SimpleNamespace(id=uid, full_name="Имя <тест>", username="user")
        self.chat = SimpleNamespace(type="private", id=uid)
        self.text = text
        self.answers = []
        self.edits = []
        self.photos = []
        self.deleted = 0
        self.photo = None
        self.message_id = 500
        self.bot = Bot()

    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))
        self.message_id += 1
        self.photo = None
        return self

    async def answer_photo(self, photo, caption=None, **kwargs):
        self.photos.append((photo, caption, kwargs))
        self.message_id += 1
        self.photo = [SimpleNamespace(file_id="banner-id")]
        return self

    async def edit_text(self, text, **kwargs):
        self.edits.append((text, kwargs))

    async def edit_caption(self, caption=None, **kwargs):
        self.edits.append((caption, kwargs))

    async def edit_media(self, media, **kwargs):
        self.edits.append((media.caption, kwargs))
        self.media = media.media
        return self

    async def delete(self):
        self.deleted += 1


class Bot:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail
        self.removed = []

    async def delete_messages(self, chat_id, ids):
        self.removed.append((chat_id, list(ids)))

    async def send_message(self, uid, text, **kwargs):
        if self.fail:
            raise RuntimeError("no chat")
        self.sent.append((uid, text))

    async def send_photo(self, uid, photo, caption=None, **kwargs):
        if self.fail:
            raise RuntimeError("no chat")
        self.sent.append((uid, caption))
        return SimpleNamespace(message_id=700 + len(self.sent), photo=[SimpleNamespace(file_id="sent-id")])


class Callback:
    def __init__(self, message, data):
        self.from_user = message.from_user
        self.message = message
        self.data = data
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append((text, kwargs))


@pytest.fixture
def store():
    db = sqlite3.connect(":memory:")
    users = Users(db)
    userbot.setup(users, lambda: {1, 99})
    yield users
    userbot.users = None
    userbot.admins = lambda: set()
    db.close()


def run(coro):
    return asyncio.run(coro)


def start_tester(store, uid=1):
    store.touch(uid, "Имя", "user")
    return Message(uid)


def test_blocking_a_seller_removes_his_live_posts(store):
    m = start_tester(store)
    store.add_search(1, "Поиск", Filters(cities=frozenset({"krasnodar"})))
    ivan, anna = "https://www.avito.ru/user/ivan", "https://www.avito.ru/user/anna"
    for card, seller, title, mid in (("42", ivan, "Иван", 900), ("43", ivan, "Иван", 901), ("44", anna, "Анна", 902)):
        store.remember_offer(card, seller, title, "u")
        store.add_delivery(card, 1, mid)
    store.add_delivery("42", 2, 950)
    before = len(m.bot.removed)
    m.message_id = 900
    c = Callback(m, "ub:42")
    run(userbot.cb_block_seller(c))
    assert m.bot.removed[before:] == [(1, [900, 901])] and "Иван" in c.answers[-1][0] and "убраны" in c.answers[-1][0]
    assert store.live_deliveries("42") == {2: 950} and store.live_deliveries("43") == {} and store.live_deliveries("44") == {1: 902}


def test_seller_posts_stay_for_the_cleaner_when_telegram_refuses(store):
    m = start_tester(store)
    store.add_search(1, "Поиск", Filters(cities=frozenset({"krasnodar"})))
    store.remember_offer("42", "https://www.avito.ru/user/ivan", "Иван", "u")
    store.add_delivery("42", 1, 900)

    async def refuse(chat_id, ids):
        raise RuntimeError("сеть")

    m.bot.delete_messages = refuse
    m.message_id = 777
    c = Callback(m, "ub:42")
    run(userbot.cb_block_seller(c))
    assert store.blocked_sellers(1) == [("https://www.avito.ru/user/ivan", "Иван")] and store.live_deliveries("42") == {1: 900}


def test_log_lines_cannot_be_forged():
    from logging import INFO, LogRecord
    from bot.__main__ import OneLineFormatter
    record = LogRecord("bot", INFO, __file__, 1, "Не то: %s", ("1\n2099-01-01 00:00:00 x",), None)
    text = OneLineFormatter("%(asctime)s %(message)s").format(record)
    assert all(not line.startswith("2099") for line in text.splitlines()) and len(text.splitlines()) == 2


def test_post_buttons_block_a_seller_and_pause(store):
    m = start_tester(store)
    kb = userbot.post_markup("42", "https://www.avito.ru/krasnodar/x_42")
    assert kb.inline_keyboard[0][0].url.endswith("x_42") and kb.inline_keyboard[1][0].callback_data == "ub:42"
    store.remember_offer("42", "https://www.avito.ru/user/ivan", "Иван", "u")
    c = Callback(m, "ub:42")
    run(userbot.cb_block_seller(c))
    assert store.blocked_sellers(1) == [("https://www.avito.ru/user/ivan", "Иван")] and "Иван" in c.answers[-1][0]
    store.remember_offer("43", "", "", "u")
    c = Callback(m, "ub:43")
    run(userbot.cb_block_seller(c))
    assert "Не удалось" in c.answers[-1][0] and len(store.blocked_sellers(1)) == 1
    c = Callback(m, "up:")
    run(userbot.cb_pause(c))
    assert store.get(1)["paused"] == 1 and "на паузе" in c.answers[-1][0]
    run(userbot.cb_pause(Callback(m, "up:")))
    assert store.get(1)["paused"] == 0


def test_not_that_button_hides_the_find_and_ignores_forged_data(store):
    store.remember_offer("555", "s", "Иван", "u", "iPhone 13")
    store.add_delivery("555", 1, 700)
    for data in ("un:1\n2099-01-01 00:00:00 forged", "un:" + "9" * 50, "un:556"):
        run(userbot.cb_not_that(Callback(Message(1), data)))
    assert [f["id"] for f in store.finds(1)] == ["555"]
    run(userbot.cb_not_that(Callback(Message(1), "un:555")))
    assert store.finds(1) == []


def test_people_without_access_get_their_id_and_change_nothing(store):
    stranger = Message(77)
    run(userbot.cmd_closed(stranger))
    shown = stranger.answers[-1][0] if stranger.answers else stranger.photos[-1][1] if stranger.photos else stranger.bot.sent[-1][1]
    assert "77" in shown and "ADMIN_IDS" in shown and store.get(77) is None
    store.remember_offer("42", "https://www.avito.ru/user/ivan", "Иван", "u")
    for handler, data in ((userbot.cb_block_seller, "ub:42"), (userbot.cb_pause, "up:"), (userbot.cb_not_that, "un:42")):
        c = Callback(stranger, data)
        run(handler(c))
        assert c.answers, data
    assert store.get(77) is None and store.blocked_sellers(77) == []


def test_app_button_exists_only_with_a_public_address(store, monkeypatch):
    monkeypatch.setattr(userbot.settings, "webapp_url", "")
    assert userbot.app_markup() is None and userbot.APP_LOCAL in userbot.welcome_text()
    monkeypatch.setattr(userbot.settings, "webapp_url", "https://app.example.com/")
    assert userbot.app_markup().inline_keyboard[0][0].web_app.url.startswith("https://app.example.com/")
