import asyncio
from types import SimpleNamespace

import bot.__main__ as ui
from bot.db import Store


class FakeMessage:
    def __init__(self, chat_type, chat_id, origin=None):
        self.chat = SimpleNamespace(type=chat_type, id=chat_id)
        self.forward_origin = origin
        self.answers = []

    async def answer(self, text, **kw):
        self.answers.append(text)


def test_group_commands_are_gone():
    for name in ("cmd_add_here", "cmd_remove_here", "cmd_channels", "cmd_remove_chat", "add_forwarded_channel"):
        assert not hasattr(ui, name), name
    assert "/add_here" not in ui.HELP and "/channels" not in ui.HELP and "в группу" not in ui.HELP


def test_maintenance_is_announced_on_pause_and_resume(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    ui.store = store
    monkeypatch.setattr(ui.control, "ctx", SimpleNamespace(store=store), raising=False)
    monkeypatch.setattr(ui.settings, "group_chat_id", -1)
    monkeypatch.setattr(ui.settings, "admin_ids", {10, 20})
    store.add_channel(-2, -1)
    store.add_admin(30, "Новый")
    sent = []

    class Bot:
        async def send_message(self, chat, text, **kw):
            if chat == 20:
                raise RuntimeError("chat not found")
            sent.append((chat, text))

    class Msg(FakeMessage):
        def __init__(self, text):
            super().__init__("private", 10)
            self.text, self.bot, self.from_user = text, Bot(), SimpleNamespace(id=10)

    async def noop(*a, **kw):
        return None

    pause = Msg("⏸ Пауза")
    asyncio.run(ui.cmd_pause(pause))
    assert store.get_state("paused") == "1" and "технических работах" in pause.answers[-1] and not sent
    asyncio.run(ui.cb_maintenance(SimpleNamespace(data="mt:-1", bot=Bot(), from_user=SimpleNamespace(id=10),
                                                  message=None, answer=noop)))
    assert not sent and store.get_state(ui.control.MAINTENANCE_KEY) != "1"
    asyncio.run(ui.cb_maintenance(SimpleNamespace(data="mt:30", bot=Bot(), from_user=SimpleNamespace(id=10),
                                                  message=None, answer=noop)))
    assert [chat for chat, _ in sent] == [-1, -2, 30] and all("Ориентировочно заработает к" in t for _, t in sent)
    assert store.get_state(ui.control.MAINTENANCE_KEY) == "1"
    sent.clear()
    resume = Msg("▶️ Запуск")
    asyncio.run(ui.cmd_pause(resume))
    assert store.get_state("paused") == "0" and [chat for chat, _ in sent] == [-1, -2, 30]
    assert all(t == ui.control.RESUMED_TEXT for _, t in sent) and "групп 2, админам 1" in resume.answers[-1]
    assert store.get_state(ui.control.MAINTENANCE_KEY) == ""
    sent.clear()
    asyncio.run(ui.cmd_pause(Msg("▶️ Запуск")))
    assert not sent


class FakeBot:
    def __init__(self):
        self.left, self.sent = [], []

    async def leave_chat(self, chat_id):
        self.left.append(chat_id)

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))


def chat_member_event(chat_type, chat_id, from_id, status="member", old="left"):
    return SimpleNamespace(chat=SimpleNamespace(type=chat_type, id=chat_id, title="Чат"),
                           new_chat_member=SimpleNamespace(status=status), old_chat_member=SimpleNamespace(status=old),
                           from_user=SimpleNamespace(id=from_id), bot=FakeBot())


def test_bot_leaves_group_added_by_non_admin(tmp_path, monkeypatch):
    ui.store = Store(tmp_path / "t.sqlite")
    monkeypatch.setattr(ui.settings, "group_chat_id", -1)
    monkeypatch.setattr(ui.control, "is_admin", lambda uid: uid == 7)
    stranger = chat_member_event("supergroup", -5, 99)
    asyncio.run(ui.on_added(stranger))
    assert stranger.bot.left == [-5] and ui.channels() == [-1]
    channel = chat_member_event("channel", -6, 99, "administrator")
    asyncio.run(ui.on_added(channel))
    assert channel.bot.left == [-6]
    admin = chat_member_event("supergroup", -7, 7)
    asyncio.run(ui.on_added(admin))
    assert not admin.bot.left and not admin.bot.sent and ui.channels() == [-1]
    removed = chat_member_event("supergroup", -8, 99, "left")
    asyncio.run(ui.on_added(removed))
    assert not removed.bot.left


def test_rights_change_by_non_admin_keeps_bot_in_group(tmp_path, monkeypatch):
    ui.store = Store(tmp_path / "t.sqlite")
    monkeypatch.setattr(ui.settings, "group_chat_id", -1)
    monkeypatch.setattr(ui.control, "is_admin", lambda uid: uid == 7)
    own = chat_member_event("supergroup", -1, 99, "administrator", old="member")
    asyncio.run(ui.on_added(own))
    assert not own.bot.left and not own.bot.sent
    other = chat_member_event("supergroup", -9, 99, "administrator", old="member")
    asyncio.run(ui.on_added(other))
    assert not other.bot.left and not other.bot.sent and ui.channels() == [-1]
    readded = chat_member_event("supergroup", -1, 99, "member", old="left")
    asyncio.run(ui.on_added(readded))
    assert not readded.bot.left


def test_users_and_admins_get_their_command_menus(tmp_path, monkeypatch):
    ui.store = Store(tmp_path / "t.sqlite")
    monkeypatch.setattr(ui.settings, "admin_ids", {7})
    calls, deleted = [], []

    class ProfileBot:
        async def set_my_commands(self, commands, scope):
            calls.append(([c.command for c in commands], scope))

        async def delete_my_commands(self, scope):
            deleted.append(scope.type)

        async def set_my_short_description(self, text):
            pass

        async def set_my_description(self, text):
            pass

    ui.store.add_admin(8, "Помощник")
    asyncio.run(ui.setup_bot_profile(ProfileBot()))
    users = next(cmds for cmds, scope in calls if scope.type == "all_private_chats")
    admin = next(cmds for cmds, scope in calls if scope.type == "chat" and scope.chat_id == 7)
    helper = next(cmds for cmds, scope in calls if scope.type == "chat" and scope.chat_id == 8)
    assert users == ["start", "terms", "paysupport", "myid"]
    assert admin == helper == ["start", "myid"]
    assert deleted == ["all_group_chats"]
    assert {name for cmds, scope in calls for name in cmds}.isdisjoint({"add_here", "remove_here", "status_here", "status_off", "speed"})


def test_captcha_is_answered_by_admins_and_owners(tmp_path, monkeypatch):
    from datetime import datetime
    from aiogram import Bot, Dispatcher
    from aiogram.methods import AnswerCallbackQuery
    from aiogram.types import CallbackQuery, Chat, Message, Update, User
    from test_adminpanel import Session as ChatSession

    class Session(ChatSession):
        async def make_request(self, bot, method, timeout=None):
            if isinstance(method, AnswerCallbackQuery):
                self.methods.append(method)
                return True
            return await super().make_request(bot, method, timeout)

    answers = []
    monkeypatch.setattr(ui.control, "is_admin", lambda uid: uid in (7, 9))
    monkeypatch.setattr(ui, "monitor", SimpleNamespace(captcha=SimpleNamespace(answer=answers.append, is_reply=lambda m: True)),
                        raising=False)

    def person(uid):
        return User(id=uid, is_bot=False, first_name="Капча")

    def typed(n, uid):
        return Update(update_id=n, message=Message(message_id=n, date=datetime.now(), text="ab12", chat=Chat(id=uid, type="private"),
                                                   from_user=person(uid)))

    def pressed(n, uid):
        return Update(update_id=n, callback_query=CallbackQuery(
            id=str(n), from_user=person(uid), chat_instance="c", data="cap:new",
            message=Message(message_id=n, date=datetime.now(), chat=Chat(id=uid, type="private"))))

    bot, dp = Bot("1:test", session=Session()), Dispatcher()
    dp.include_router(ui.router)

    async def run():
        n = 0
        for uid in (8, 7, 9):
            n += 2
            await dp.feed_update(bot, typed(n, uid))
            await dp.feed_update(bot, pressed(n + 1, uid))

    try:
        asyncio.run(run())
    finally:
        dp.sub_routers.remove(ui.router)
        ui.router._parent_router = None
    assert answers == ["ab12", ui.NEW_IMAGE, "ab12", ui.NEW_IMAGE]
    sent = bot.session.methods
    assert len(sent) == 4 and [m.chat_id for m in sent if not isinstance(m, AnswerCallbackQuery)] == [7, 9]
    assert [m.callback_query_id for m in sent if isinstance(m, AnswerCallbackQuery)] == ["5", "7"]
