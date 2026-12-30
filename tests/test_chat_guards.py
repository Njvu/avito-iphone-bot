import asyncio
import html
import inspect
import re
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from aiogram.types import CallbackQuery, Chat, SuccessfulPayment, User
from aiogram.types import Message as TgMessage

import bot.__main__ as ui
import bot.monitor as mon
from bot import adminapi, adminpanel, audit, consent, control, userbase, userbot
from bot.billing import PLANS
from bot.config import settings
from bot.db import Store
from bot.flood import FloodGuard
from bot.matching import Filters
from bot.models import line_models
from bot.text import number
from bot.users import Users
from test_admin_jobs import FakeBot, FakeMessage, FakeMonitor
from test_admin_search import ADMIN as SEARCH_ADMIN
from test_admin_search import api, call, search, visit  # noqa: F401
from test_userbot import Callback, Message, run, start_tester, store  # noqa: F401


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Press(CallbackQuery):
    async def answer(self, *args, **kwargs):
        PRESSED.append(self.id)


PRESSED: list[str] = []


def person(uid):
    return User(id=uid, is_bot=False, first_name="Тест")


def tg_message(uid, n, paid=False):
    payment = SuccessfulPayment(currency="RUB", total_amount=100, invoice_payload="sub:day::",
                                telegram_payment_charge_id="c", provider_payment_charge_id="p") if paid else None
    return TgMessage(message_id=n, date=datetime.now(), chat=Chat(id=uid, type="private"), from_user=person(uid), text="/start",
                     successful_payment=payment)


def test_number_accepts_only_short_ascii_whole_numbers_in_bounds():
    assert number("42") == 42 and number(" 7 ") == 7 and number("0") == 0 and number("9" * 15) == 10 ** 15 - 1
    for bad in ("²", "٣", "1.5", "-3", "", None, 5, "9" * 16, "1e3", "+1", "1 2"):
        assert number(bad) is None, bad
    assert number("5", 1, 4) is None and number("0", 1) is None
    assert number("-1001234567890", -10 ** 15) == -1001234567890 and number("-", -5) is None


def test_flood_guard_lets_a_burst_through_then_one_update_per_interval():
    clock = Clock()
    guard = FloodGuard(clock=clock)
    assert [guard.allow(1) for _ in range(7)] == [True] * 5 + [False] * 2
    assert guard.allow(2)
    clock.now += 0.7
    assert guard.allow(1) and not guard.allow(1)
    clock.now += 60
    assert [guard.allow(1) for _ in range(6)] == [True] * 5 + [False]


def test_flood_guard_skips_admins_and_payments_and_answers_dropped_buttons(monkeypatch):
    monkeypatch.setattr(control, "is_admin", lambda uid: uid == 99)
    guard, handled = FloodGuard(clock=Clock()), []
    PRESSED.clear()

    async def handler(event, data):
        handled.append(event.message_id if isinstance(event, TgMessage) else event.id)
        return "ok"

    async def run_all():
        for n in range(8):
            await guard(handler, tg_message(1, n), {})
        for n in range(100, 108):
            await guard(handler, tg_message(99, n), {})
        await guard(handler, tg_message(1, 200, paid=True), {})
        await guard(handler, Press(id="p1", from_user=person(1), chat_instance="c", data="um:home"), {})
        await guard(handler, Press(id="p2", from_user=person(2), chat_instance="c", data="um:home"), {})

    asyncio.run(run_all())
    assert handled == [0, 1, 2, 3, 4, *range(100, 108), 200, "p2"] and PRESSED == ["p1"]


def test_flood_guard_watches_messages_and_buttons():
    source = inspect.getsource(ui.serve)
    assert "dp.message.outer_middleware(flood)" in source and "dp.callback_query.outer_middleware(flood)" in source


def maintenance_bench(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    monkeypatch.setattr(ui, "store", store, raising=False)
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=store), raising=False)
    monkeypatch.setattr(settings, "admin_ids", {10})
    monkeypatch.setattr(settings, "group_chat_id", -1)
    store.add_admin(30, "Админ")
    return store


def test_maintenance_buttons_are_for_owners_and_ignore_forged_data(tmp_path, monkeypatch):
    store = maintenance_bench(tmp_path, monkeypatch)
    store.set_state("paused", "1")
    sent, alerts = [], []

    class Bot:
        async def send_message(self, chat, text, **kw):
            sent.append(chat)

    def press(uid, data):
        async def answer(text=None, **kw):
            alerts.append(text)
        return SimpleNamespace(data=data, bot=Bot(), from_user=SimpleNamespace(id=uid), message=None, answer=answer)

    for data in ("mt:abc", "mt:", "mt:²", "mt:45", "mt:-5", "mt:" + "9" * 40, "mt:--1"):
        asyncio.run(ui.cb_maintenance(press(10, data)))
    asyncio.run(ui.cb_maintenance(press(30, "mt:30")))
    assert not sent and store.get_state(control.MAINTENANCE_KEY) != "1" and "владельцы" in alerts[-1]
    asyncio.run(ui.cb_maintenance(press(10, "mt:30")))
    assert sent == [-1, 30] and store.get_state(control.MAINTENANCE_KEY) == "1"
    asyncio.run(ui.cb_maintenance(press(10, "mt:60")))
    asyncio.run(ui.cb_maintenance(press(10, "mt:0")))
    assert sent == [-1, 30]


def test_pause_by_an_admin_does_not_offer_the_owner_announcement(tmp_path, monkeypatch):
    store = maintenance_bench(tmp_path, monkeypatch)

    class Msg:
        def __init__(self, uid):
            self.from_user, self.text, self.answers = SimpleNamespace(id=uid), "⏸ Пауза", []
            self.chat = SimpleNamespace(type="private", id=uid)

        async def answer(self, text, **kw):
            self.answers.append(kw.get("reply_markup"))

    admin, owner = Msg(30), Msg(10)
    asyncio.run(ui.cmd_pause(admin))
    asyncio.run(ui.cmd_pause(owner))
    assert store.get_state("paused") == "1" and admin.answers == [None]
    assert len(owner.answers) == 2 and owner.answers[1].inline_keyboard[0][0].callback_data == "mt:15"


def test_new_pause_after_the_browser_link_expired_announces_again(tmp_path, monkeypatch):
    store = maintenance_bench(tmp_path, monkeypatch)
    sent = []

    class Bot:
        async def send_message(self, chat, text, **kw):
            sent.append((chat, text))

    class Msg:
        def __init__(self, text):
            self.from_user, self.text, self.bot, self.answers = SimpleNamespace(id=10), text, Bot(), []
            self.chat = SimpleNamespace(type="private", id=10)

        async def answer(self, text, **kw):
            self.answers.append(text)

    async def noop(*a, **kw):
        return None

    def announce(minutes):
        return ui.cb_maintenance(SimpleNamespace(data=f"mt:{minutes}", bot=Bot(), from_user=SimpleNamespace(id=10),
                                                 message=None, answer=noop))

    asyncio.run(ui.cmd_pause(Msg("⏸ Пауза")))
    asyncio.run(announce(30))
    assert store.get_state(control.MAINTENANCE_KEY) == "1" and [chat for chat, _ in sent] == [-1, 30]
    store.set_state(mon.BROWSER_PAUSE_KEY, str(time.time() - 1))
    asyncio.run(mon.Monitor(Bot(), store, None).end_browser_pause())
    assert store.get_state("paused") == "0"
    sent.clear()
    asyncio.run(ui.cmd_pause(Msg("⏸ Пауза")))
    asyncio.run(announce(30))
    assert [chat for chat, _ in sent] == [-1, 30] and all("технических работ" in text for _, text in sent)
    assert store.get_state(control.MAINTENANCE_KEY) == "1"
    sent.clear()
    asyncio.run(ui.cmd_pause(Msg("⏸ Пауза")))
    asyncio.run(announce(60))
    assert not sent and store.get_state(control.MAINTENANCE_KEY) == "1"


def test_long_jobs_do_not_inherit_the_admin_chat_scope(tmp_path, monkeypatch):
    seen = []

    async def job():
        seen.append((adminpanel.current_admin.get(), audit.current.get()))

    class Probe:
        id = "1234567890"

        def __init__(self, avito, store, url):
            pass

        async def run(self):
            return f"итог для {adminpanel.current_admin.get()}"

    store = Store(tmp_path / "t.sqlite")
    monkeypatch.setattr(settings, "admin_ids", {99})
    monkeypatch.setattr(control, "ListingProbe", Probe)
    control.setup(store, SimpleNamespace(avito=None), lambda private=True: "", lambda: asyncio.sleep(0))
    fm = FakeMonitor(refreshing=False, count=2)
    monkeypatch.setattr(ui, "store", store, raising=False)
    monkeypatch.setattr(ui, "monitor", fm, raising=False)
    reports, answers = [], []

    class ReportBot:
        async def send_message(self, chat_id, text, **kw):
            reports.append(adminpanel.current_admin.get())

    class Msg:
        from_user = SimpleNamespace(id=99)
        chat = SimpleNamespace(id=99, type="private")

        async def answer(self, text, **kw):
            answers.append(text)

    async def run_all():
        token, holder = adminpanel.current_admin.set(99), audit.current.set({})
        try:
            await control.spawn(job())
            await control.cmd_probe(Msg(), SimpleNamespace(args="https://www.avito.ru/krasnodar/telefony/x_1234567890"))
            await control.ctx.probe
            assert ui.start_price_refresh(ReportBot(), 99) is False
            await asyncio.gather(*ui.BACKGROUND)
        finally:
            adminpanel.current_admin.reset(token)
            audit.current.reset(holder)

    asyncio.run(run_all())
    assert seen == [(None, None)] and answers[-1] == "итог для None" and reports == [None]


def test_only_one_price_refresh_waits_at_a_time(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    fm = FakeMonitor(refreshing=True, count=4)
    monkeypatch.setattr(ui, "store", store, raising=False)
    monkeypatch.setattr(ui, "monitor", fm, raising=False)
    bot = FakeBot()
    first, second, third = FakeMessage(5, bot), FakeMessage(5, bot), FakeMessage(6, bot)

    async def finish_refresh(_):
        fm.refreshing = False

    async def run_all():
        await ui.cmd_prices(first, SimpleNamespace(args="18"))
        await ui.cmd_prices(second, SimpleNamespace(args="10"))
        await ui.cmd_prices(third)
        assert ui.start_price_refresh(bot, 7, (11,)) is None and len(ui.BACKGROUND) == 1
        monkeypatch.setattr(ui.asyncio, "sleep", finish_refresh)
        await asyncio.gather(*ui.BACKGROUND)

    asyncio.run(run_all())
    assert "сразу после" in first.answers[0] and second.answers == third.answers == [ui.PRICES_PENDING]
    assert fm.models == [line_models((18,))] * 2 and len(bot.sent) == 1 and not ui.PRICE_CHATS


@pytest.mark.asyncio
async def test_app_price_refresh_is_refused_while_another_one_waits(api, search, monkeypatch):
    client, _, _ = api
    await visit(client, SEARCH_ADMIN)
    waiting = {(5, (18,))}
    monkeypatch.setattr(ui, "PRICE_CHATS", waiting)
    monkeypatch.setitem(adminapi.hooks, "refresh_prices", ui.start_price_refresh)
    for body in ({}, {"lines": [10]}):
        status, data = await call(client, "POST", "/prices", json=body)
        assert status == 400 and "busy" not in data, body
        assert data["error"] == "Обновление базы цен уже запущено — дождитесь итога в чате с ботом, потом можно запустить следующее."
    assert waiting == {(5, (18,))} and not search.refreshes


def test_remove_tester_touches_only_people_with_access(store, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {99})
    m = Message(99)
    store.touch(5, "Гость", "")
    store.set_role(6, "tester")
    store.block(6)
    for args in ("5", "6", "404"):
        run(userbot.cmd_tester(m, SimpleNamespace(args=args, command="remove_tester")))
        assert m.answers[-1][0] == "Это не человек с доступом.", args
    assert store.get(404) is None and store.get(6)["role"] == "blocked" and store.get(5)["role"] == "guest"
    store.grant(7, 30, datetime.now())
    run(userbot.cmd_tester(m, SimpleNamespace(args="7", command="remove_tester")))
    assert "закрыт" in m.answers[-1][0] and store.get(7)["role"] == "guest" and store.get(7)["access_until"] is None
    for bad in ("9" * 20, "²", "0", "-7", "7 ²"):
        run(userbot.cmd_tester(m, SimpleNamespace(args=bad, command="add_tester")))
        assert "Формат" in m.answers[-1][0], bad
    assert store.get(0) is None


def test_blocked_person_cannot_be_made_admin_in_chat(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {1})
    store = Store(tmp_path / "t.sqlite")
    people = Users(store.db)
    control.setup(store, SimpleNamespace(), lambda private=True: "", lambda: asyncio.sleep(0))
    people.touch(5, "Вася", "")
    people.block(5)
    answers = []

    class Bot:
        async def set_my_commands(self, commands, scope):
            pass

    class Msg:
        from_user = SimpleNamespace(id=1)
        reply_to_message = None
        bot = Bot()

        async def answer(self, text, **kw):
            answers.append(text)

    asyncio.run(control.cmd_admin_edit(Msg(), SimpleNamespace(args="5", command="add_admin")))
    assert "снимите блок" in answers[-1] and not control.is_admin(5)
    people.unblock(5)
    asyncio.run(control.cmd_admin_edit(Msg(), SimpleNamespace(args="5", command="add_admin")))
    assert control.is_admin(5) and "админ" in answers[-1]


def test_long_lists_are_split_into_telegram_sized_messages(store, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {99})
    for uid in range(1000, 1300):
        store.touch(uid, "Очень длинное имя человека " * 2, "nick")
        store.set_role(uid, "tester")
    m = Message(99)
    run(userbot.cmd_testers(m))
    assert len(m.answers) > 1 and all(len(text) <= 4096 for text, _ in m.answers)
    assert sum(text.count("<code>") for text, _ in m.answers) == 300
    m.answers.clear()
    for i in range(300):
        userbot.billing.add_promo(f"CODE{i:03d}LONGNAME", 10, 5)
    run(userbot.cmd_promos(m))
    assert len(m.answers) > 1 and all(len(text) <= 4096 for text, _ in m.answers)
    assert sum(text.count("<code>") for text, _ in m.answers) == 300


def test_blocking_a_seller_with_a_long_name_fits_the_button_answer(store):
    m = start_tester(store)
    store.remember_offer("42", "https://www.avito.ru/user/x", "Магазин " * 40, "u")
    c = Callback(m, "ub:42")
    run(userbot.cb_block_seller(c))
    assert len(c.answers[-1][0]) <= 200 and "…" in c.answers[-1][0] and len(store.blocked_sellers(1)) == 1


def test_log_lines_are_split_without_breaking_html():
    sent = []

    class Msg:
        async def answer(self, text, **kw):
            sent.append(text)

    lines = ["2026-11-08 10:00:00,000 WARNING bot.x: " + "<&>\"" * 700,
             *[f"2026-11-08 10:00:0{i % 10},000 INFO bot.x: строка {i} &amp; <b>" for i in range(300)]]
    asyncio.run(control.send_lines(Msg(), "Лог", lines))
    bodies = [text.split("<pre>", 1)[1].rsplit("</pre>", 1)[0] for text in sent]
    assert len(sent) > 2 and all(len(text) <= 4096 for text in sent)
    assert all("<" not in body and not re.search(r"&[#\w]*$", body) for body in bodies)
    assert html.unescape("".join(bodies)).replace("\n", "") == "".join(control.short(line) for line in lines)


def test_status_links_and_model_names_are_escaped(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    control.setup(store, mon.Monitor(None, store, None), lambda private=True: "", lambda: asyncio.sleep(0))
    store.save_listing("9", 'https://www.avito.ru/x_9"><b>', "13", 128, 30000, "Краснодар", True)
    store.mark_sent("9", "13", 128, 30000, "s", [(-5, 1)])
    assert 'href="https://www.avito.ru/x_9&quot;&gt;&lt;b&gt;"' in control.speed_text()
    monkeypatch.setattr(ui, "store", store, raising=False)
    assert "iPhone &lt;b&gt;" in ui.market_text("<b>") and "<b>💰 iPhone 13</b>" in ui.market_text("13")


def test_group_status_hides_people_proxy_and_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(mon, "is_night", lambda: False)
    store = Store(tmp_path / "t.sqlite")
    m = mon.Monitor(None, store, SimpleNamespace(proxy="http://user:pass@1.2.3.4:8000"))
    m.status["last_error"] = "секретная ошибка"
    monkeypatch.setattr(ui, "store", store, raising=False)
    monkeypatch.setattr(ui, "monitor", m, raising=False)
    monkeypatch.setattr(ui, "channels", lambda: [1], raising=False)
    full, group = ui.status_text(), ui.status_text(False)
    for part in ("Пользователей", "Соединение", "секретная ошибка"):
        assert part in full and part not in group, part
    assert "Мониторинг работает" in group and "Постов" in group
    got = []

    class Msg:
        chat = SimpleNamespace(type="supergroup")

        async def answer(self, text, **kw):
            got.append(text)

    asyncio.run(ui.cmd_status(Msg()))
    Msg.chat = SimpleNamespace(type="private")
    asyncio.run(ui.cmd_status(Msg()))
    assert "Пользователей" not in got[0] and "Пользователей" in got[1]


def test_forged_numbers_in_buttons_do_not_crash(store, monkeypatch):
    m = start_tester(store)
    store.save_filters(1, Filters(cities=frozenset({"krasnodar"})))
    for data in ("uw:models:²", "uw:models:" + "9" * 30, "um:unb:²", "um:unb:" + "9" * 30, "um:ttl:²", "city:²", "city:" + "9" * 30):
        c = Callback(m, data)
        run(userbot.cb_legacy(c))
        assert c.answers
    assert store.ttl(1) == 0
    monkeypatch.setattr(consent, "pending_referrers", {})
    for text in ("/start ref_" + "9" * 30, "/start ref_²"):
        run(userbot.cmd_start(Message(7, text)))
    assert store.get(7) is None and 7 not in consent.pending_referrers
    monkeypatch.setattr(control, "is_admin", lambda uid: uid == 99)
    monkeypatch.setattr(settings, "admin_ids", {99})
    for data in ("ua:²:open", "ua:" + "9" * 30 + ":open", "ua:5", "ua:x:g1", "ua:1:g²"):
        c = Callback(Message(99), data)
        run(userbase.cb_user(c))
        assert c.answers[-1][0] in ("Такого пользователя нет", "Неизвестное действие"), data
    assert userbase.find("9" * 30) == [] and [r["id"] for r in userbase.find("1")] == [1]


def test_forged_numbers_in_admin_commands_do_not_crash(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    monkeypatch.setattr(settings, "admin_ids", {1})
    monkeypatch.setattr(ui, "store", store, raising=False)
    control.setup(store, mon.Monitor(None, store, None), lambda private=True: "", lambda: asyncio.sleep(0))
    log = tmp_path / "bot.log"
    log.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S},000 WARNING bot.x: проблема\n", encoding="utf-8")
    monkeypatch.setattr(control, "LOG", log)
    answers = []

    class Msg:
        from_user = SimpleNamespace(id=1)
        chat = SimpleNamespace(id=1, type="private")

        async def answer(self, text, **kw):
            answers.append(text)

        async def edit_text(self, text, **kw):
            answers.append(text)

    async def run_all():
        await control.cmd_errors(Msg(), SimpleNamespace(args="9" * 15))
        await control.cmd_errors(Msg(), SimpleNamespace(args="²"))
        await control.cmd_log(Msg(), SimpleNamespace(args="²"))
        await ui.cmd_repair(Msg(), SimpleNamespace(args="13 Pro 99999999999 4000"))
        await ui.cb_market(SimpleNamespace(data="mk:<b>", message=Msg(), answer=lambda *a, **kw: asyncio.sleep(0)))

    asyncio.run(run_all())
    assert "за 10080 мин: 1" in answers[0] and "за 60 мин: 1" in answers[2] and "Последние 30 строк" in answers[4]
    assert "до 10 000 000" in answers[5] and len(answers) == 6
    assert store.get_repair("13 Pro") is None
    assert ui.parse_lines("²") is None and ui.parse_lines("9" * 30) is None and ui.parse_lines("18, 10") == (10, 18)
    assert ui.parse_storage("²тб") is None and ui.parse_storage("²") is None and ui.parse_storage("1тб") == 1024
    assert ui.parse_storage("256") == 256 and ui.parse_storage("4тб") is None


def test_terms_list_every_plan():
    assert all(title in userbot.TERMS_TEXT for title, _ in PLANS.values())
    assert "1 неделя или 1 месяц (30 дней)." in userbot.TERMS_TEXT
