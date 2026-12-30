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
from test_userbot import store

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


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/start", "/menu", "🏠 Панель"])
@pytest.mark.parametrize("url", ["https://example.test/app", ""])
async def test_admin_opens_app_without_chat_panel(store, monkeypatch, text, url):
    monkeypatch.setattr(control, "is_admin", lambda uid: uid == 99)
    monkeypatch.setattr(ui.settings, "webapp_url", url)
    monkeypatch.setattr(ui, "monitor", SimpleNamespace(captcha=SimpleNamespace(is_reply=lambda m: False)), raising=False)
    bot = Bot("1:test", session=Session())
    dp = Dispatcher()
    dp.include_router(ui.router)
    try:
        await dp.feed_update(bot, update(ADMIN, text, 7))
        methods = bot.session.methods
        assert len(methods) == 3 and isinstance(methods[0].reply_markup, ReplyKeyboardRemove)
        assert isinstance(methods[1], DeleteMessage) and methods[1].message_id == 101
        assert methods[2].caption == "Админка — во вкладке «Админ» приложения." and methods[2].photo
        markup = methods[2].reply_markup
        if url:
            buttons = [b for row in markup.inline_keyboard for b in row]
            assert len(buttons) == 1 and buttons[0].web_app.url == userbot.app_url()
            assert all(not b.callback_data for b in buttons)
        else:
            assert markup is None
    finally:
        dp.sub_routers.remove(ui.router)
        ui.router._parent_router = None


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
async def test_wipe_preserves_live_message(store, monkeypatch):
    monkeypatch.setattr(control, "live_target", lambda: (99, 10, None))
    store.touch(99, "Админ", "boss")
    userbot.remember(99, 10, 11)
    removed = []

    async def delete_messages(uid, ids):
        removed.append((uid, ids))

    await adminpanel.wipe(SimpleNamespace(delete_messages=delete_messages), 99)
    assert removed == [(99, [11])]
