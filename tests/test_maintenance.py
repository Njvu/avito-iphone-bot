import asyncio
import logging
from types import SimpleNamespace

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage

import bot.__main__ as ui
from bot import control
from bot.config import settings
from bot.db import Store
from bot.users import Users

OWNER, ADMIN, GROUP = 10, 30, -1
PEOPLE = (OWNER, ADMIN, 40, 50, 60)
METHOD = SendMessage(chat_id=1, text="x")


class Bot:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail or {}

    async def send_message(self, chat, text, **kw):
        error = self.fail.get(chat)
        if isinstance(error, list):
            error = error.pop(0) if error else None
        if error:
            raise error
        self.sent.append((chat, text))


class Shown:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text, **kw):
        self.edits.append((text, kw.get("reply_markup")))


class Msg:
    def __init__(self, text, bot):
        self.text, self.bot, self.from_user, self.answers = text, bot, SimpleNamespace(id=OWNER), []
        self.chat = SimpleNamespace(type="private", id=OWNER)

    async def answer(self, text, **kw):
        self.answers.append(text)


def bench(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    users = Users(store.db)
    for uid in PEOPLE:
        users.touch(uid, "", "")
    monkeypatch.setattr(ui, "store", store, raising=False)
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=store, people=users.ids), raising=False)
    monkeypatch.setattr(settings, "admin_ids", {OWNER})
    monkeypatch.setattr(settings, "group_chat_id", GROUP)
    monkeypatch.setattr(control, "MAILING_RATE", 1000)
    store.add_admin(ADMIN, "Админ")
    store.set_state("paused", "1")
    return store


def press(bot, data, uid=OWNER, message=None):
    alerts = []

    async def answer(text=None, **kw):
        alerts.append(text)

    return SimpleNamespace(data=data, bot=bot, from_user=SimpleNamespace(id=uid), message=message, answer=answer), alerts


async def settle():
    await asyncio.gather(*control.mailings, return_exceptions=True)


def buttons(markup):
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def test_toggle_re_renders_the_keyboard_with_the_audience(tmp_path, monkeypatch):
    store = bench(tmp_path, monkeypatch)
    bot, shown = Bot(), Shown()
    assert buttons(control.maintenance_kb()) == ["mt:15", "mt:30", "mt:60", "mt:120", "mt:0", "mt:-1", control.WHO_ALL]
    asyncio.run(ui.cb_maintenance(press(bot, control.WHO_ALL, message=shown)[0]))
    text, markup = shown.edits[-1]
    assert text == control.maintenance_question(True) and "всем пользователям" in text
    assert buttons(markup) == ["mt:15:all", "mt:30:all", "mt:60:all", "mt:120:all", "mt:0:all", "mt:-1", control.WHO_ADMINS]
    assert markup.inline_keyboard[-1][0].text == "☑ Всем пользователям"
    asyncio.run(ui.cb_maintenance(press(bot, control.WHO_ADMINS, message=shown)[0]))
    text, markup = shown.edits[-1]
    assert text == control.maintenance_question() and buttons(markup) == buttons(control.maintenance_kb())
    assert markup.inline_keyboard[-1][0].text == "☐ Всем пользователям"
    stranger, alerts = press(bot, control.WHO_ALL, uid=ADMIN, message=shown)
    asyncio.run(ui.cb_maintenance(stranger))
    assert len(shown.edits) == 2 and "владельцы" in alerts[-1]
    assert not bot.sent and store.get_state(control.MAINTENANCE_KEY) in (None, "")


def test_everyone_gets_the_announcement_once_and_the_resume_too(tmp_path, monkeypatch):
    store = bench(tmp_path, monkeypatch)
    bot, shown = Bot({50: TelegramForbiddenError(METHOD, "bot was blocked by the user")}), Shown()

    async def announce(data):
        await ui.cb_maintenance(press(bot, data, message=shown)[0])
        await settle()

    asyncio.run(announce("mt:30:all"))
    assert sorted(chat for chat, _ in bot.sent) == [GROUP, ADMIN, 40, 60]
    assert all(text.startswith("🛠") and "Ориентировочно" in text for _, text in bot.sent)
    assert store.get_state(control.MAINTENANCE_KEY) == control.MAINTENANCE_ALL
    assert "групп 1, админам 1" in shown.edits[-1][0] and "📢 Рассылка всем пользователям запущена: 3 человека" in shown.edits[-1][0]
    bot.sent.clear()
    asyncio.run(announce("mt:60:all"))
    assert not bot.sent and "уже сообщил" in shown.edits[-1][0]
    resume = Msg("▶️ Запуск", bot)

    async def start():
        await ui.cmd_pause(resume)
        await settle()

    asyncio.run(start())
    assert sorted(chat for chat, _ in bot.sent) == [GROUP, ADMIN, 40, 60] and {text for _, text in bot.sent} == {control.RESUMED_TEXT}
    assert "Рассылка всем пользователям запущена: 3 человека" in resume.answers[-1]
    assert store.get_state("paused") == "0" and store.get_state(control.MAINTENANCE_KEY) == ""


def test_old_buttons_still_announce_to_admins_and_groups_only(tmp_path, monkeypatch):
    store = bench(tmp_path, monkeypatch)
    bot = Bot()

    async def run():
        for data in ("mt:30:", "mt:30:everyone", "mt:30:all:x", "mt:who:", "mt:who:x", "mt:all"):
            await ui.cb_maintenance(press(bot, data)[0])
        assert not bot.sent and store.get_state(control.MAINTENANCE_KEY) in (None, "")
        await ui.cb_maintenance(press(bot, "mt:30")[0])
        await settle()

    asyncio.run(run())
    assert [chat for chat, _ in bot.sent] == [GROUP, ADMIN] and store.get_state(control.MAINTENANCE_KEY) == control.MAINTENANCE_ADMINS
    bot.sent.clear()
    resume = Msg("/resume", bot)
    asyncio.run(ui.cmd_pause(resume))
    assert [chat for chat, _ in bot.sent] == [GROUP, ADMIN] and "Рассылка" not in resume.answers[-1]


def test_mailing_is_throttled_retries_once_after_flood_and_skips_failures(monkeypatch, caplog):
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(control.asyncio, "sleep", sleep)
    bot = Bot({2: [TelegramRetryAfter(METHOD, "flood", 7)],
               3: [TelegramRetryAfter(METHOD, "flood", 5), TelegramRetryAfter(METHOD, "flood", 5)],
               4: TelegramForbiddenError(METHOD, "bot was blocked by the user"), 5: RuntimeError("chat not found")})
    with caplog.at_level(logging.INFO, logger=control.log.name):
        result = asyncio.run(control.mailing(bot, [1, 2, 3, 4, 5, 6], "Текст"))
    step = 1 / control.MAILING_RATE
    assert result == (3, 3) and [chat for chat, _ in bot.sent] == [1, 2, 6]
    assert control.MAILING_RATE == 20 and pauses == [step, 7, step, 5, step, step, step]
    lines = [r.getMessage() for r in caplog.records if "Рассылка всем пользователям" in r.getMessage()]
    assert lines == ["Рассылка всем пользователям: доставлено 3, не доставлено 3 из 6"]


def test_new_mailing_stops_the_previous_one(tmp_path, monkeypatch, caplog):
    bench(tmp_path, monkeypatch)

    class Slow(Bot):
        async def send_message(self, chat, text, **kw):
            if text == "старое" and chat == 50:
                await asyncio.Event().wait()
            await super().send_message(chat, text)

    bot = Slow()

    async def run():
        assert control.mail_everyone(bot, "старое", OWNER) == 3
        await asyncio.sleep(0.05)
        (first,) = control.mailings
        assert control.mail_everyone(bot, "новое", OWNER) == 3
        await settle()
        return first

    with caplog.at_level(logging.INFO, logger=control.log.name):
        first = asyncio.run(run())
    assert first.cancelled() and not control.mailings
    assert bot.sent == [(40, "старое"), (40, "новое"), (50, "новое"), (60, "новое")]
    assert any("прервана" in r.getMessage() for r in caplog.records)


def test_users_ids_lists_everyone_in_the_table(tmp_path):
    users = Users(Store(tmp_path / "t.sqlite").db)
    for uid in (5, 3, 9):
        users.touch(uid, "", "")
    users.set_role(7, "tester")
    assert users.ids() == [3, 5, 7, 9]
