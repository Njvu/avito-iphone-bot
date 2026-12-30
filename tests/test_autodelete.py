import asyncio
import inspect
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import DeleteMessages

import bot.__main__ as ui
from bot import admin_groups, admin_ops, adminapi, audit, autodelete, control, userbot
from bot.config import settings
from bot.db import Store
from bot.monitor import Monitor
from bot.tickets import Tickets
from bot.users import Users
from test_support import ADMIN as DESK, GUEST, HELPER, OWNER as DESK_OWNER, call, desk  # noqa: F401
from test_webapp import api, head  # noqa: F401

OWNER, ADMIN, USER, GROUP = 10, 30, 50, -1001234567890
NOW = datetime(2026, 11, 15, 12, 0)
METHOD = DeleteMessages(chat_id=ADMIN, message_ids=[1])
CHOICES = [{"hours": 0, "title": "Выкл"}, {"hours": 1, "title": "1 ч"}, {"hours": 6, "title": "6 ч"}, {"hours": 24, "title": "24 ч"}]


class Bot:
    def __init__(self):
        self.sent, self.deleted, self.fail, self.last = [], [], [], 100

    async def send_message(self, chat, text, **kw):
        self.last += 1
        self.sent.append((chat, self.last))
        return SimpleNamespace(message_id=self.last)

    async def delete_messages(self, chat, ids):
        if self.fail:
            raise self.fail.pop(0)
        self.deleted.append((chat, list(ids)))
        return True

    def to(self, chat):
        return [mid for c, mid in self.sent if c == chat]


class Msg:
    def __init__(self, uid=ADMIN):
        self.from_user, self.answers, self.sender_chat, self.text = SimpleNamespace(id=uid), [], None, "/autodelete"
        self.chat = SimpleNamespace(type="private", id=uid)

    async def answer(self, text, **kw):
        self.answers.append((text, kw.get("reply_markup")))


class Shown:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text, **kw):
        self.edits.append((text, kw.get("reply_markup")))


def press(data, message=None, uid=ADMIN):
    alerts = []

    async def answer(text=None, **kw):
        alerts.append(text)

    return SimpleNamespace(data=data, from_user=SimpleNamespace(id=uid), message=message, answer=answer), alerts


def records(uid):
    return [r[0] for r in autodelete.db.execute("SELECT message_id FROM autodelete_messages WHERE user_id=? ORDER BY message_id", (uid,))]


def sweep(bot, moment, gone=None):
    return asyncio.run(autodelete.sweep(bot, moment, gone))


@pytest.fixture
def base(monkeypatch):
    db = sqlite3.connect(":memory:")
    monkeypatch.setattr(autodelete, "db", None)
    monkeypatch.setattr(autodelete, "admins", autodelete.admins)
    autodelete.setup(db, lambda: {OWNER, ADMIN})
    yield db
    db.close()


@pytest.fixture
def bench(tmp_path, monkeypatch):
    store = Store(tmp_path / "bot.db")
    users = Users(store.db)
    for uid in (OWNER, ADMIN, USER):
        users.touch(uid, "Имя", "")
    monkeypatch.setattr(settings, "admin_ids", {OWNER})
    monkeypatch.setattr(settings, "partner_ids", set())
    monkeypatch.setattr(autodelete, "db", None)
    monkeypatch.setattr(autodelete, "admins", autodelete.admins)
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=store, people=users.ids), raising=False)
    monkeypatch.setattr(admin_groups, "runs", {})
    store.add_admin(ADMIN, "Админ")
    userbot.setup(users, lambda: store.admin_ids(settings.admin_ids))
    yield store
    userbot.users = None
    userbot.admins = lambda: set()
    store.db.close()


def test_off_by_default_nothing_is_recorded_or_deleted(base):
    bot = Bot()
    sent = asyncio.run(autodelete.send(bot, ADMIN, "⚠️ Авито отдаёт пустую выдачу"))
    assert bot.to(ADMIN) == [sent.message_id] and autodelete.hours_of(ADMIN) == 0
    assert autodelete.note(ADMIN, SimpleNamespace(message_id=5), NOW) == 0 and records(ADMIN) == []
    assert base.execute("SELECT COUNT(*) FROM autodelete").fetchone()[0] == 0
    assert sweep(bot, datetime.now() + timedelta(hours=30)) == 0 and bot.deleted == []


def test_enabled_admin_messages_are_deleted_after_the_chosen_time(base):
    bot = Bot()
    autodelete.set_hours(ADMIN, 1)
    autodelete.set_hours(OWNER, 6)
    assert autodelete.note(ADMIN, SimpleNamespace(message_id=1), NOW) == 1
    assert autodelete.note(ADMIN, [SimpleNamespace(message_id=2), SimpleNamespace(message_id=3)], NOW + timedelta(minutes=30)) == 2
    autodelete.note(OWNER, SimpleNamespace(message_id=4), NOW)
    assert records(ADMIN) == [1, 2, 3] and records(OWNER) == [4]
    assert sweep(bot, NOW + timedelta(minutes=59)) == 0 and bot.deleted == []
    assert sweep(bot, NOW + timedelta(minutes=61)) == 1 and bot.deleted == [(ADMIN, [1])] and records(ADMIN) == [2, 3]
    assert sweep(bot, NOW + timedelta(minutes=91)) == 2 and bot.deleted[-1] == (ADMIN, [2, 3]) and records(ADMIN) == []
    assert sweep(bot, NOW + timedelta(hours=5)) == 0 and records(OWNER) == [4]
    assert sweep(bot, NOW + timedelta(hours=6, minutes=1)) == 1 and bot.deleted[-1] == (OWNER, [4]) and records(OWNER) == []
    sent = asyncio.run(autodelete.send(bot, ADMIN, "✅ Вход в аккаунт Авито восстановлен."))
    assert records(ADMIN) == [sent.message_id]


def test_new_time_applies_to_messages_already_waiting(base):
    bot = Bot()
    autodelete.set_hours(ADMIN, 24)
    autodelete.note(ADMIN, SimpleNamespace(message_id=7), NOW)
    assert sweep(bot, NOW + timedelta(hours=2)) == 0
    autodelete.set_hours(ADMIN, 1)
    assert records(ADMIN) == [7] and sweep(bot, NOW + timedelta(hours=2)) == 1 and bot.deleted == [(ADMIN, [7])]


def test_turning_off_drops_pending_and_stops_deleting(base):
    bot = Bot()
    autodelete.set_hours(ADMIN, 6)
    autodelete.note(ADMIN, [SimpleNamespace(message_id=1), SimpleNamespace(message_id=2)], NOW)
    autodelete.set_hours(ADMIN, 0)
    assert autodelete.hours_of(ADMIN) == 0 and records(ADMIN) == []
    assert autodelete.note(ADMIN, SimpleNamespace(message_id=3), NOW) == 0
    assert sweep(bot, NOW + timedelta(hours=7)) == 0 and bot.deleted == []
    with pytest.raises(ValueError):
        autodelete.set_hours(ADMIN, 48)


def test_ordinary_people_and_groups_are_never_recorded(base):
    with base:
        base.execute("INSERT INTO autodelete VALUES(?,?)", (USER, 1))
    bot = Bot()
    for chat in (USER, GROUP):
        asyncio.run(autodelete.send(bot, chat, "Объявление"))
        assert autodelete.note(chat, SimpleNamespace(message_id=9), NOW) == 0 and records(chat) == []
    assert autodelete.note(ADMIN, None) == 0 and autodelete.note(ADMIN, SimpleNamespace(message_id=True)) == 0


def test_batches_errors_and_the_47_hour_prune(base, monkeypatch):
    monkeypatch.setattr(autodelete, "BATCH", 2)
    bot = Bot()
    autodelete.set_hours(ADMIN, 1)
    autodelete.note(ADMIN, [SimpleNamespace(message_id=i) for i in range(1, 6)], NOW)
    assert sweep(bot, NOW + timedelta(hours=2)) == 5 and bot.deleted == [(ADMIN, [1, 2]), (ADMIN, [3, 4]), (ADMIN, [5])]
    bot.deleted.clear()
    autodelete.note(ADMIN, SimpleNamespace(message_id=10), NOW)
    bot.fail = [TelegramBadRequest(METHOD, "Bad Request: message to delete not found")]
    assert sweep(bot, NOW + timedelta(hours=2)) == 1 and records(ADMIN) == [] and bot.deleted == []
    autodelete.note(ADMIN, SimpleNamespace(message_id=11), NOW)
    bot.fail = [TelegramRetryAfter(METHOD, "Flood control exceeded", 5)]
    assert sweep(bot, NOW + timedelta(hours=2)) == 0 and records(ADMIN) == [11]
    bot.fail = [RuntimeError("network down")]
    assert sweep(bot, NOW + timedelta(hours=2)) == 0 and records(ADMIN) == [11]
    assert sweep(bot, NOW + timedelta(hours=2)) == 1 and bot.deleted == [(ADMIN, [11])]
    autodelete.set_hours(ADMIN, 24)
    autodelete.note(ADMIN, SimpleNamespace(message_id=12), NOW)
    bot.fail = [RuntimeError("network down")]
    assert sweep(bot, NOW + timedelta(hours=25)) == 0 and records(ADMIN) == [12]
    assert sweep(bot, NOW + timedelta(hours=47, minutes=1)) == 0 and records(ADMIN) == [] and bot.deleted == [(ADMIN, [11])]


def test_deleted_support_notices_leave_the_support_queue(base):
    tickets = Tickets(base)
    autodelete.set_hours(ADMIN, 1)
    for uid in (ADMIN, USER):
        tickets.add_notice(uid, 1, NOW)
    autodelete.note(ADMIN, SimpleNamespace(message_id=1), NOW)
    assert sweep(Bot(), NOW + timedelta(hours=2), tickets.drop_notices) == 1
    assert tickets.due_notices(NOW + timedelta(days=1)) == [(USER, 1, NOW.isoformat(timespec="seconds"))]


def test_every_admin_notice_sender_records_only_admin_chats(bench, monkeypatch):
    bot = Bot()
    autodelete.set_hours(OWNER, 1)
    autodelete.set_hours(ADMIN, 6)
    monitor = SimpleNamespace(bot=bot, store=bench)

    async def refresh(models=None):
        return 7

    monkeypatch.setattr(ui, "monitor", SimpleNamespace(refresh_prices=refresh, refreshing=False), raising=False)
    monkeypatch.setattr(ui, "store", bench, raising=False)

    async def job():
        return "итог"

    async def run():
        await Monitor.notify_admins(monitor, "⚠️ Авито видит IP не из России")
        await Monitor.notify_owners(monitor, "⚠️ Проверка базы цен")
        await userbot.notify_admins(bot, "⏰ Доступ закончился", " Продлить: /add_tester 1 30")
        await audit.deliver(bot, [("ip", "1.2.3.4")], "🚨 Подозрительная активность")
        assert await control.broadcast(bot, "🛠 Технические работы") == (1, 2)
        wanted = asyncio.get_running_loop().create_future()
        wanted.set_result(True)
        admin_ops.rotation_chats.update({ADMIN})
        await admin_ops.report_rotation(bot, wanted)
        admin_groups.launch(Req(bot, OWNER), "race", job, "Гонка", "30 мин", None)
        await admin_groups.runs["race"].task
        await ui.run_price_refresh(bot, OWNER)
        await control.deliver(bot, USER, "🛠 Технические работы")

    asyncio.run(run())
    assert len(bot.to(OWNER)) == 7 and len(bot.to(ADMIN)) == 4 and bot.to(GROUP) and bot.to(USER)
    assert records(OWNER) == bot.to(OWNER) and records(ADMIN) == bot.to(ADMIN)
    assert records(USER) == [] and records(GROUP) == []
    asyncio.run(userbot.notify_owners(bot, "💰 Оплата"))
    assert len(bot.to(OWNER)) == 8 and records(OWNER) == bot.to(OWNER)[:7]


class Req(dict):
    def __init__(self, bot, uid):
        super().__init__(uid=uid)
        self.app = {adminapi.BOT: bot}


def test_main_starts_the_cleaner_with_the_support_queue():
    assert 'autodelete.loop(bot, userbot.tickets.drop_notices), "Служебные сообщения"' in inspect.getsource(ui.serve)


@pytest.mark.asyncio
async def test_support_notices_to_admins_are_recorded_but_replies_to_people_are_not(desk):
    client, app, tg = desk
    autodelete.set_hours(HELPER, 1)
    with autodelete.db:
        autodelete.db.execute("INSERT INTO autodelete VALUES(?,?)", (GUEST, 1))
    status, _ = await call(client, "POST", "/api/support", payload={"text": "Не приходят объявления"})
    assert status == 200
    helper_notice = [501 + i for i, (chat, _, _) in enumerate(tg.messages) if chat == HELPER]
    assert len(helper_notice) == 1 and records(HELPER) == helper_notice and records(DESK_OWNER) == []
    assert (await call(client, "POST", f"{DESK}/1/reply", HELPER, {"text": "Проверьте фильтры"}))[0] == 200
    assert (await call(client, "POST", f"{DESK}/1/close", HELPER, {}))[0] == 200
    assert len(tg.to(GUEST)) == 2 and records(GUEST) == []
    assert await autodelete.sweep(app.bot, datetime.now() + timedelta(hours=2), userbot.tickets.drop_notices) == 1
    assert tg.deleted == [(HELPER, helper_notice)] and records(HELPER) == []
    left = {chat for chat, _, _ in userbot.tickets.due_notices(datetime.now() + timedelta(days=1))}
    assert left == {DESK_OWNER, GUEST}


@pytest.mark.asyncio
async def test_api_reads_and_sets_the_callers_own_setting(api, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {99})
    client, _, _ = api
    path = "/api/admin/autodelete"
    assert await (await client.get(path, headers=head(99))).json() == {"hours": 0, "choices": CHOICES}
    response = await client.post(path, headers=head(99), json={"hours": 6})
    assert response.status == 200
    assert await response.json() == {"hours": 6, "choices": CHOICES, "result": "Служебные сообщения удалятся через 6 ч"}
    assert autodelete.hours_of(99) == 6 and autodelete.hours_of(1) == 0
    for bad in (5, 48, -1, "6", True, None, 6.0):
        response = await client.post(path, headers=head(99), json={"hours": bad})
        assert response.status == 400 and (await response.json())["error"] == "Проверьте срок", bad
    assert (await client.post(path, headers=head(99), json=[6])).status == 400
    assert autodelete.hours_of(99) == 6
    assert [r["action"] for r in audit.entries("admin", actor=99)[0]] == ["Автоудаление служебных сообщений"]
    for method in ("get", "post"):
        assert (await getattr(client, method)(path, headers=head(1), json={"hours": 1})).status == 403
        assert (await getattr(client, method)(path, json={"hours": 1})).status == 401
    assert autodelete.hours_of(1) == 0
    off = await (await client.post(path, headers=head(99), json={"hours": 0})).json()
    assert off["hours"] == 0 and off["result"] == "Автоудаление служебных сообщений выключено" and autodelete.hours_of(99) == 0


def test_chat_command_shows_the_same_choice_and_buttons_switch_it(bench):
    msg = Msg()
    asyncio.run(control.cmd_autodelete(msg))
    text, markup = msg.answers[0]
    assert text == ("🧹 Автоудаление служебных сообщений: выключено.\n"
                    "Технические уведомления и сообщения поддержки в вашем чате с ботом.")
    row = markup.inline_keyboard[0]
    assert [(b.text, b.callback_data) for b in row] == [("✅ Выкл", "ad:0"), ("1 ч", "ad:1"), ("6 ч", "ad:6"), ("24 ч", "ad:24")]
    shown = Shown()
    callback, alerts = press("ad:6", shown)
    asyncio.run(control.cb_autodelete(callback))
    assert autodelete.hours_of(ADMIN) == 6 and alerts == ["Служебные сообщения удалятся через 6 ч"]
    text, markup = shown.edits[0]
    assert "через 6 ч" in text and [b.text for b in markup.inline_keyboard[0]] == ["Выкл", "1 ч", "✅ 6 ч", "24 ч"]
    for data in ("ad:7", "ad:x", "ad:-1"):
        callback, alerts = press(data, shown)
        asyncio.run(control.cb_autodelete(callback))
        assert alerts == [None] and autodelete.hours_of(ADMIN) == 6 and len(shown.edits) == 1
    autodelete.note(ADMIN, SimpleNamespace(message_id=3))
    callback, alerts = press("ad:0", shown)
    asyncio.run(control.cb_autodelete(callback))
    assert autodelete.hours_of(ADMIN) == 0 and records(ADMIN) == [] and alerts == ["Автоудаление служебных сообщений выключено"]
    assert asyncio.run(control.from_admin(Msg(USER))) is False and asyncio.run(control.callback_from_admin(press("ad:1", uid=USER)[0])) is False
    assert "/autodelete" in control.debug_help(False)
