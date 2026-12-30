import asyncio
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bot import userbot
from bot.matching import Filters
from bot.models import ALL_MODELS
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
    userbot.setup(users, lambda: {99})
    yield users
    userbot.users = None
    userbot.admins = lambda: set()
    db.close()


def run(coro):
    return asyncio.run(coro)


def start_tester(store, uid=1):
    from unittest import mock
    store.set_role(uid, "tester")
    m = Message(uid)
    with mock.patch.object(userbot.control, "live_target", lambda: None):
        run(userbot.cmd_start(m))
    return m


def test_tester_commands_and_counts(store, monkeypatch):
    from bot.config import settings
    monkeypatch.setattr(settings, "admin_ids", {99})
    m = Message(99)
    run(userbot.cmd_tester(m, SimpleNamespace(args="7", command="add_tester")))
    assert store.get(7)["role"] == "tester"
    assert m.bot.sent == [(7, "✅ Вам открыт доступ. Нажмите /start")]
    m.bot.fail = True
    run(userbot.cmd_tester(m, SimpleNamespace(args="8", command="add_tester")))
    assert "ещё не нажимал Start" in m.answers[-1][0]
    store.touch(7, "<Имя>", "nick")
    store.set_paused(7, True)
    run(userbot.cmd_testers(m))
    assert "&lt;Имя&gt;" in m.answers[-1][0] and "@nick" in m.answers[-1][0]
    assert "Люди с доступом" in m.answers[-1][0] and "тестер" not in m.answers[-1][0].lower()
    assert userbot.users_line() == "👥 Пользователей: всего 2, с подпиской 0, на пробном 0, с доступом 2, на паузе 1, заблокировано 0"
    run(userbot.cmd_tester(m, SimpleNamespace(args="7", command="remove_tester")))
    assert store.get(7)["role"] == "guest" and "Доступ для <code>7</code> закрыт" in m.answers[-1][0]


def test_post_buttons_block_seller_and_pause(store):
    m = start_tester(store)
    store.save_filters(1, Filters(cities=frozenset({"krasnodar"})))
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
    assert not m.edits or "Главное меню" in m.edits[-1][0]
    guest = Message(77)
    run(userbot.cb_pause(Callback(guest, "up:")))
    assert "Бот в разработке" in guest.photos[-1][1]


def test_blocking_a_seller_removes_his_live_posts(store):
    m = start_tester(store)
    store.save_filters(1, Filters(cities=frozenset({"krasnodar"})))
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
    store.save_filters(1, Filters(cities=frozenset({"krasnodar"})))
    store.remember_offer("42", "https://www.avito.ru/user/ivan", "Иван", "u")
    store.add_delivery("42", 1, 900)

    async def refuse(chat_id, ids):
        raise RuntimeError("сеть")

    m.bot.delete_messages = refuse
    m.message_id = 777
    c = Callback(m, "ub:42")
    run(userbot.cb_block_seller(c))
    assert store.blocked_sellers(1) == [("https://www.avito.ru/user/ivan", "Иван")] and store.live_deliveries("42") == {1: 900}


def test_forged_not_that_button_is_ignored(store):
    for data in ("un:1\n2099-01-01 00:00:00 forged", "un:" + "9" * 50, "un:555"):
        run(userbot.cb_not_that(Callback(Message(1), data)))
    assert userbot.users.feedback() == []
    store.add_delivery("555", 1, 700)
    run(userbot.cb_not_that(Callback(Message(1), "un:555")))
    assert [row[1] for row in userbot.users.feedback()] == [1]


def test_log_lines_cannot_be_forged():
    from logging import INFO, LogRecord
    from bot.__main__ import OneLineFormatter
    record = LogRecord("bot", INFO, __file__, 1, "Не то: %s", ("1\n2099-01-01 00:00:00 x",), None)
    text = OneLineFormatter("%(asctime)s %(message)s").format(record)
    assert all(not line.startswith("2099") for line in text.splitlines()) and len(text.splitlines()) == 2


