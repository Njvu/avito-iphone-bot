from datetime import datetime
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.base import BaseSession
from aiogram.filters import Command
from aiogram.methods import DeleteMessage, SendMessage
from aiogram.types import BufferedInputFile, Chat, Message, ReplyKeyboardRemove, Update, User

from bot import __main__ as ui
from bot import adminpanel, control, userbot
from bot.db import Store
from bot.users import Users
from test_userbot import store  # noqa: F401

ADMIN = User(id=99, is_bot=False, first_name="Админ")
PERSON = User(id=1, is_bot=False, first_name="Клиент")


class Session(BaseSession):
    def __init__(self):
        super().__init__()
        self.next_id = 100
        self.methods = []

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.methods.append(method)
        if isinstance(method, DeleteMessage):
            return True
        self.next_id += 1
        return Message(message_id=self.next_id, date=datetime.now(), chat=Chat(id=method.chat_id, type="private"))

    async def stream_content(self, *args, **kwargs):
        yield b""


def update(user, text, message_id):
    entities = [{"type": "bot_command", "offset": 0, "length": len(text)}] if text.startswith("/") else []
    return Update(update_id=message_id, message=Message(
        message_id=message_id, date=datetime.now(), text=text, chat=Chat(id=user.id, type="private"), from_user=user,
        entities=entities))


def test_commands_for_admin_and_owner_are_identical(monkeypatch):
    monkeypatch.setattr(control.settings, "admin_ids", {99})
    for uid in (98, 99):
        assert [(c.command, c.description) for c in control.commands_for(uid)] == [
            ("start", "Открыть приложение"), ("myid", "Мой Telegram ID")]


@pytest.mark.asyncio
async def test_admin_commands_and_replies_are_tracked_but_files_alerts_and_clients_are_not(store, monkeypatch):
    monkeypatch.setattr(control, "is_admin", lambda uid: uid == 99)
    store.touch(99, "Админ", "boss")
    bot = Bot("1:test", session=Session())
    bot.session.middleware(adminpanel.TrackReplies())
    dp = Dispatcher()
    dp.update.outer_middleware(adminpanel.admin_scope)
    router = Router()
    seen = []

    @router.message(Command("x"))
    async def x(m: Message):
        seen.append(adminpanel.current_admin.get())
        await m.answer("ответ")
        await m.answer_document(BufferedInputFile(b"1", "a.txt"))

    dp.include_router(router)
    await dp.feed_update(bot, update(ADMIN, "/x", 7))
    assert userbot.service_messages[99] == [7, 101]
    assert adminpanel.current_admin.get() is None
    await dp.feed_update(bot, update(PERSON, "/x", 8))
    assert 1 not in userbot.service_messages and seen == [99, None]
    await bot(SendMessage(chat_id=99, text="тревога вне команды"))
    assert userbot.service_messages[99] == [7, 101]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/start", "/menu"])
@pytest.mark.parametrize("url", ["https://example.test/app", ""])
async def test_start_shows_the_app_button_or_the_local_address(store, monkeypatch, text, url):
    monkeypatch.setattr(control, "is_admin", lambda uid: uid == 99)
    monkeypatch.setattr(ui.settings, "webapp_url", url)
    monkeypatch.setattr(control, "live_target", lambda: None)
    monkeypatch.setattr(ui, "monitor", SimpleNamespace(captcha=SimpleNamespace(is_reply=lambda m: False)), raising=False)
    bot = Bot("1:test", session=Session())
    dp = Dispatcher()
    dp.include_router(ui.router)
    try:
        await dp.feed_update(bot, update(ADMIN, text, 7))
        shown = bot.session.methods[-1]
        assert shown.photo and shown.caption == userbot.welcome_text() and store.get(99)["name"] == "Админ"
        if url:
            assert [b.web_app.url for row in shown.reply_markup.inline_keyboard for b in row] == [userbot.app_url()]
        else:
            assert shown.reply_markup is None and userbot.APP_LOCAL in shown.caption
    finally:
        dp.sub_routers.remove(ui.router)
        ui.router._parent_router = None


@pytest.mark.asyncio
async def test_strangers_get_their_id_through_the_real_routers(tmp_path, monkeypatch):
    base = Store(tmp_path / "t.sqlite")
    monkeypatch.setattr(control.settings, "admin_ids", {99})
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=base), raising=False)
    monkeypatch.setattr(ui, "monitor", SimpleNamespace(captcha=SimpleNamespace(is_reply=lambda m: False)), raising=False)
    userbot.setup(Users(base.db), lambda: base.admin_ids(control.settings.admin_ids))
    routers = (control.router, ui.router, control.public_router, userbot.router)
    bot, dp = Bot("1:test", session=Session()), Dispatcher()
    for router in routers:
        dp.include_router(router)
    try:
        for n, text in enumerate(("/start", "привет", "/status", "/restart"), 1):
            await dp.feed_update(bot, update(PERSON, text, n))
        shown = [m.text for m in bot.session.methods]
        assert len(shown) == 4 and all("<code>1</code>" in text and "ADMIN_IDS" in text for text in shown)
        await dp.feed_update(bot, update(PERSON, "/myid", 9))
        assert bot.session.methods[-1].text == "Ваш ID: <code>1</code>" and userbot.users.get(1) is None
    finally:
        for router in routers:
            dp.sub_routers.remove(router)
            router._parent_router = None
        userbot.users, userbot.admins = None, lambda: set()
