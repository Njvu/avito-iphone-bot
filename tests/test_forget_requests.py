import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram import Bot as TelegramBot, Dispatcher

from bot import audit, autodelete, control, forget, forget_requests as fq, userbot
from bot.config import settings
from bot.users import Users
from test_audit import Session, button_update
from test_support import GUEST, HELPER, OTHER, OWNER, USER, call, desk, rows  # noqa: F401
from test_webapp import api  # noqa: F401

PARTNER = 97
ASK = "/api/admin/people/{}/forget-request"
FORGET = "/api/admin/people/{}/forget"


@pytest.fixture
def owners(desk, monkeypatch):
    client, app, tg = desk
    monkeypatch.setattr(settings, "admin_ids", {OWNER, PARTNER})
    monkeypatch.setattr(settings, "partner_ids", {PARTNER})
    userbot.users.touch(OWNER, "Иван", "ivan")
    userbot.users.touch(PARTNER, "Пётр", "petr")
    userbot.users.touch(USER, "Анна", "anna")
    tg.edits = []

    async def edit_message_text(text=None, chat_id=None, message_id=None, **kwargs):
        tg.edits.append((chat_id, message_id, text, kwargs.get("reply_markup")))

    monkeypatch.setattr(app.bot, "edit_message_text", edit_message_text, raising=False)
    return client, app, tg


class Note:
    def __init__(self, chat, message_id):
        self.chat, self.message_id, self.edits = SimpleNamespace(id=chat), message_id, []

    async def edit_text(self, text, reply_markup=None, **kwargs):
        self.edits.append((text, reply_markup))


def press(bot, data, uid, message=None):
    alerts = []

    async def answer(text=None, **kwargs):
        alerts.append(text)

    return SimpleNamespace(data=data, bot=bot, from_user=SimpleNamespace(id=uid), message=message, answer=answer), alerts


def buttons(markup):
    return [(b.text, b.callback_data) for line in markup.inline_keyboard for b in line]


def asked(tg):
    return [(chat, text, markup) for chat, text, markup in tg.messages if text.startswith("🗑")]


def stored(rid):
    return fq.table().execute("SELECT chat_id, message_id FROM forget_request_messages WHERE request_id=? ORDER BY chat_id", (rid,)).fetchall()


def status(rid):
    return fq.table().execute("SELECT status, actor FROM forget_requests WHERE id=?", (rid,)).fetchone()


async def request_for(client, tg, uid=USER):
    response = await call(client, "POST", ASK.format(uid), HELPER, {})
    assert response == (200, {"result": "Запрос отправлен владельцам"})
    return fq.open_of(uid)[0]


@pytest.mark.asyncio
async def test_owners_of_both_levels_delete_and_an_admin_gets_403(owners):
    client, _, _ = owners
    assert (await call(client, "POST", FORGET.format(USER), HELPER, {}))[0] == 403
    assert userbot.users.get(USER) is not None
    status_code, data = await call(client, "POST", FORGET.format(USER), PARTNER, {})
    assert status_code == 200 and "Данные удалены" in data["result"] and forget.is_forgotten(USER)
    assert (await call(client, "POST", FORGET.format(OTHER), OWNER, {}))[0] == 200 and forget.is_forgotten(OTHER)
    assert (await call(client, "POST", FORGET.format(PARTNER), OWNER, {}))[0] == 400


@pytest.mark.asyncio
async def test_admin_request_reaches_every_owner_once_a_day_and_is_logged(owners):
    client, _, tg = owners
    rid = await request_for(client, tg)
    sent = asked(tg)
    assert [chat for chat, _, _ in sent] == [PARTNER, OWNER]
    assert all(text == "🗑 Админ Имя · ID 98 просит удалить данные Анна · @anna · ID 1" for _, text, _ in sent)
    assert all(buttons(markup) == [("Удалить данные", f"fq:ask:{rid}"), ("Отклонить", f"fq:no:{rid}")] for _, _, markup in sent)
    assert [chat for chat, _ in stored(rid)] == [PARTNER, OWNER]
    entry = rows("admin")[0]
    assert entry["action"] == "Запрос владельцам на удаление данных" and entry["actor"] == HELPER and entry["target"] == str(USER)
    assert entry["details"]["result"] == "Запрос отправлен владельцам"

    assert await call(client, "POST", ASK.format(USER), HELPER, {}) == (400, {"error": "Запрос уже отправлен владельцам"})
    assert len(asked(tg)) == 2 and rows("admin")[0]["id"] == entry["id"]

    with fq.table() as db:
        db.execute("UPDATE forget_requests SET at=? WHERE id=?", ((datetime.now() - timedelta(hours=25)).isoformat(timespec="seconds"), rid))
    assert (await call(client, "POST", ASK.format(USER), HELPER, {}))[0] == 200
    assert fq.open_of(USER)[0] == rid and len(asked(tg)) == 4 and len(stored(rid)) == 4
    assert fq.table().execute("SELECT COUNT(*) FROM forget_requests WHERE user_id=?", (USER,)).fetchone()[0] == 1


@pytest.mark.asyncio
async def test_request_is_refused_for_admins_owners_strangers_and_from_owners(owners):
    client, _, tg = owners
    for target in (OWNER, PARTNER, HELPER):
        code, data = await call(client, "POST", ASK.format(target), HELPER, {})
        assert code == 400 and "админ" in data["error"].lower(), target
    code, data = await call(client, "POST", ASK.format(USER), OWNER, {})
    assert code == 400 and "Удалить все данные" in data["error"]
    assert (await call(client, "POST", ASK.format(USER), PARTNER, {}))[0] == 400
    assert (await call(client, "POST", ASK.format(OTHER), USER, {}))[0] == 403
    assert (await call(client, "POST", ASK.format(123456), HELPER, {}))[0] == 404
    assert not asked(tg) and fq.open_of(USER) is None


@pytest.mark.asyncio
async def test_request_is_dropped_when_no_owner_gets_it(owners):
    client, _, tg = owners
    tg.refuse.update({OWNER, PARTNER})
    assert await call(client, "POST", ASK.format(USER), HELPER, {}) == (400, {"error": "Запрос не дошёл до владельцев, попробуйте позже"})
    assert fq.open_of(USER) is None
    tg.refuse.clear()
    await request_for(client, tg)


@pytest.mark.asyncio
async def test_owner_confirms_then_data_is_deleted_and_everyone_hears(owners):
    client, app, tg = owners
    rid = await request_for(client, tg)
    message = Note(OWNER, stored(rid)[1][1])

    c, alerts = press(app.bot, f"fq:ask:{rid}", HELPER, message)
    await fq.cb_request(c)
    assert alerts == ["Удалять данные могут только владельцы"] and not message.edits and status(rid) == ("open", None)

    c, alerts = press(app.bot, f"fq:ask:{rid}", OWNER, message)
    await fq.cb_request(c)
    text, markup = message.edits[-1]
    assert text == "Точно удалить все данные Анна · @anna · ID 1? Это нельзя отменить."
    assert buttons(markup) == [("Да, удалить", f"fq:yes:{rid}"), ("Отмена", f"fq:back:{rid}")]
    assert userbot.users.get(USER) is not None and status(rid) == ("open", None)

    await fq.cb_request(press(app.bot, f"fq:back:{rid}", OWNER, message)[0])
    text, markup = message.edits[-1]
    assert text.startswith("🗑 Админ") and buttons(markup)[0] == ("Удалить данные", f"fq:ask:{rid}")

    c, alerts = press(app.bot, f"fq:yes:{rid}", OWNER, message)
    await fq.cb_request(c)
    assert alerts == ["Данные удалены"] and userbot.users.get(USER) is None and forget.is_forgotten(USER)
    assert status(rid) == ("done", OWNER)
    done = "✅ Данные ID 1 удалены (Иван)"
    assert sorted((chat, text, markup) for chat, _, text, markup in tg.edits) == [(PARTNER, done, None), (OWNER, done, None)]
    assert tg.to(HELPER)[-1] == "✅ Данные ID 1 удалены по вашему запросу (Иван)"

    c, alerts = press(app.bot, f"fq:no:{rid}", PARTNER, Note(PARTNER, stored(rid)[0][1]))
    await fq.cb_request(c)
    assert alerts == ["Запрос уже закрыт"] and c.message.edits == [(done, None)] and status(rid) == ("done", OWNER)
    assert (await call(client, "POST", ASK.format(OTHER), HELPER, {}))[0] == 200


@pytest.mark.asyncio
async def test_owner_rejects_and_the_admin_is_told(owners):
    client, app, tg = owners
    rid = await request_for(client, tg)
    c, alerts = press(app.bot, f"fq:no:{rid}", PARTNER, Note(PARTNER, stored(rid)[0][1]))
    await fq.cb_request(c)
    assert alerts == ["Отклонено"] and status(rid) == ("rejected", PARTNER) and userbot.users.get(USER) is not None
    rejected = "🗑 Админ Имя · ID 98 просит удалить данные Анна · @anna · ID 1\n❌ Отклонено (Пётр)"
    assert sorted(chat for chat, _, _, _ in tg.edits) == [PARTNER, OWNER] and all(e[2] == rejected for e in tg.edits)
    assert tg.to(HELPER)[-1] == "❌ Владелец отклонил запрос на удаление данных Анна · @anna · ID 1 (Пётр)"
    c, alerts = press(app.bot, f"fq:yes:{rid}", OWNER, Note(OWNER, stored(rid)[1][1]))
    await fq.cb_request(c)
    assert alerts == ["Запрос уже закрыт"] and userbot.users.get(USER) is not None
    assert (await call(client, "POST", ASK.format(USER), HELPER, {}))[0] == 200 and fq.open_of(USER)[0] != rid


@pytest.mark.asyncio
async def test_cancel_and_unknown_requests_change_nothing(owners):
    client, app, tg = owners
    rid = await request_for(client, tg)
    message = Note(OWNER, stored(rid)[1][1])
    await fq.cb_request(press(app.bot, f"fq:ask:{rid}", OWNER, message)[0])
    await fq.cb_request(press(app.bot, f"fq:back:{rid}", OWNER, message)[0])
    assert message.edits[-1][0].startswith("🗑 Админ") and status(rid) == ("open", None) and not tg.edits
    for data in (f"fq:yes:{rid + 1}", "fq:yes:x", "fq:no:"):
        c, alerts = press(app.bot, data, OWNER, message)
        await fq.cb_request(c)
        assert alerts == ["Запрос не найден"], data
    assert userbot.users.get(USER) is not None and len(tg.to(HELPER)) == 0


@pytest.mark.asyncio
async def test_admin_target_is_never_deleted_from_a_request(owners):
    client, app, tg = owners
    rid = await request_for(client, tg)
    control.ctx.store.add_admin(USER, "Анна")
    c, alerts = press(app.bot, f"fq:yes:{rid}", OWNER, Note(OWNER, stored(rid)[1][1]))
    await fq.cb_request(c)
    assert alerts == [fq.ADMIN_TARGET] and status(rid) == ("open", None) and userbot.users.get(USER) is not None


@pytest.mark.asyncio
async def test_deleting_in_the_app_closes_the_open_request(owners):
    client, _, tg = owners
    rid = await request_for(client, tg)
    assert (await call(client, "POST", FORGET.format(USER), OWNER, {}))[0] == 200
    assert status(rid) == ("done", OWNER) and len(tg.edits) == 2
    assert all(text == "✅ Данные ID 1 удалены (Имя)" for _, _, text, _ in tg.edits)
    assert tg.to(HELPER)[-1] == "✅ Данные ID 1 удалены по вашему запросу (Имя)"


@pytest.mark.asyncio
async def test_hidden_people_section_keeps_the_second_owner_out(owners, monkeypatch):
    client, app, tg = owners
    monkeypatch.setattr(userbot.partners, "hidden", lambda uid: {"people"})
    rid = await request_for(client, tg)
    assert [chat for chat, _, _ in asked(tg)] == [OWNER]
    c, alerts = press(app.bot, f"fq:yes:{rid}", PARTNER, Note(PARTNER, 1))
    await fq.cb_request(c)
    assert alerts == ["Удалять данные могут только владельцы"] and status(rid) == ("open", None)


@pytest.mark.asyncio
async def test_chat_buttons_are_written_to_the_journal(owners):
    client, _, tg = owners
    rid = await request_for(client, tg)
    dp, bot = Dispatcher(), TelegramBot("1:test", session=Session())
    dp.include_router(fq.router)
    try:
        await dp.feed_update(bot, button_update(1, HELPER, f"fq:yes:{rid}"))
        await dp.feed_update(bot, button_update(2, OWNER, f"fq:ask:{rid}"))
        await dp.feed_update(bot, button_update(3, OWNER, f"fq:no:{rid}"))
        other = await request_for(client, tg, OTHER)
        await dp.feed_update(bot, button_update(4, PARTNER, f"fq:yes:{other}"))
    finally:
        fq.router._parent_router = None
    assert status(rid) == ("rejected", OWNER) and status(other) == ("done", PARTNER) and forget.is_forgotten(OTHER)
    done = [(r["action"], r["actor"], r["role"], r["target"]) for r in rows("admin")][::-1]
    assert done == [("Запрос владельцам на удаление данных", HELPER, "admin", str(USER)),
                    ("Запрос на удаление данных отклонён", OWNER, "owner", str(USER)),
                    ("Запрос владельцам на удаление данных", HELPER, "admin", str(OTHER)),
                    ("Данные удалены по требованию", PARTNER, "owner", str(OTHER))]
    refused = rows("security")[0]
    assert (refused["action"], refused["actor"], refused["details"]["button"]) == ("Админ вызвал команду владельца", HELPER, f"fq:yes:{rid}")


class Bot:
    def __init__(self):
        self.sent, self.edits, self.next = [], [], 700

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self.next += 1
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=self.next)

    async def edit_message_text(self, text=None, chat_id=None, message_id=None, **kwargs):
        self.edits.append((chat_id, message_id, text))

    async def delete_messages(self, chat_id, message_ids):
        pass


def start(path):
    db = sqlite3.connect(path)
    userbot.setup(Users(db), lambda: {OWNER})
    return db


@pytest.mark.asyncio
async def test_request_survives_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {OWNER})
    monkeypatch.setattr(settings, "partner_ids", set())
    path = tmp_path / "bot.db"
    db = start(path)
    try:
        for uid, name in ((OWNER, "Иван"), (HELPER, "Модератор"), (USER, "Анна")):
            userbot.users.touch(uid, name, "")
        bot = Bot()
        assert await fq.ask(bot, USER, HELPER) == fq.SENT
        assert bot.sent == [(OWNER, "🗑 Админ Модератор · ID 98 просит удалить данные Анна · ID 1")]
        db.close()
        db = start(path)
        rid, uid, admin, state, _ = fq.find(1)
        assert (uid, admin, state) == (USER, HELPER, "open") and fq.messages(rid) == [(OWNER, 701)]
        assert await fq.ask(bot, USER, HELPER) == fq.ALREADY
        c, alerts = press(bot, f"fq:yes:{rid}", OWNER)
        await fq.cb_request(c)
        assert alerts == ["Данные удалены"] and userbot.users.get(USER) is None
        assert bot.edits == [(OWNER, 701, "✅ Данные ID 1 удалены (Иван)")]
        assert bot.sent[-1] == (HELPER, "✅ Данные ID 1 удалены по вашему запросу (Иван)")
    finally:
        db.close()
        userbot.users = None
        userbot.admins = lambda: set()
        audit.db = autodelete.db = None
