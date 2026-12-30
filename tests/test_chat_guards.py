import asyncio
import html
import inspect
import re
from datetime import datetime
from types import SimpleNamespace

import pytest
from aiogram.types import CallbackQuery, Chat, SuccessfulPayment, User
from aiogram.types import Message as TgMessage

import bot.__main__ as ui
import bot.monitor as mon
from bot import adminapi, control, userbot
from bot.config import settings
from bot.db import Store
from bot.flood import FloodGuard
from bot.models import line_models
from bot.text import number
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


def test_flood_guard_watches_messages_and_buttons():
    source = inspect.getsource(ui.serve)
    assert "dp.message.outer_middleware(flood)" in source and "dp.callback_query.outer_middleware(flood)" in source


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
    monkeypatch.setattr(userbot, "users", SimpleNamespace(recipients=lambda admins: [1, 2]))
    full, group = ui.status_text(), ui.status_text(False)
    for part in ("Находки в личку получают: 2", "Соединение", "секретная ошибка"):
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
    assert "в личку" not in got[0] and "в личку" in got[1]


