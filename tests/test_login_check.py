import asyncio
import logging
import time
from types import SimpleNamespace

import pytest

import bot.__main__ as ui
import bot.avito as av
import bot.monitor as mon
import test_item_checks as checks
from bot import control
from bot.config import settings
from bot.db import Store
from bot.parser import login_mark
from bot.remote import RemoteControl
from test_adminapi import ADMIN, ops, visit  # noqa: F401
from test_avito import FakePage
from test_webapp import api, head  # noqa: F401

OUT = ('<header><div data-marker="header/favorites"></div>'
       '<a href="/#login?authsrc=h" data-marker="header/login-button">Вход и регистрация</a></header>'
       '<div data-marker="item"></div>')
IN = ('<header><div data-marker="header/favorites"></div><a href="/additem">Разместить объявление</a></header>'
      '<div data-marker="item"></div>')
BARE = '<div data-marker="item"></div><div data-marker="item-photo"></div>'


@pytest.mark.parametrize("html, state", [
    (OUT, False),
    ('<a class="x">Вход&nbsp;и регистрация</a><div data-marker="header/menu"></div>', False),
    ("<span>Вход и\xa0регистрация </span>", False),
    ('<a href="https://www.avito.ru/#login?authsrc=h&next=%2F">Войти</a>', False),
    (IN, True),
    ('<p>Вход в подъезд со двора, регистрация не нужна</p><div data-marker="search-form/suggest"></div>', True),
    ("<a>Разместить&nbsp;объявление</a>", True),
    (BARE, None),
    ("", None),
])
def test_login_mark_reads_the_header(html, state):
    assert login_mark(html)[0] is state


def test_login_mark_explains_itself():
    assert "кнопка входа" in login_mark(OUT)[1] and "нет кнопки входа" in login_mark(IN)[1]
    assert login_mark(BARE)[1] == "на странице нет шапки Авито (метки: item, item-photo)"


class Ctx:
    def __init__(self, names=("u", "sessid", "auth"), html=IN, url=av.BASE + "/krasnodar"):
        self.names, self.reads = list(names), 0
        self.page = SimpleNamespace(url=url, content=self.content)
        self.pages, self.html = [self.page], html

    async def cookies(self, url=None):
        return [{"name": n} for n in self.names]

    async def content(self):
        self.reads += 1
        return self.html


def test_login_state_needs_the_page_not_just_the_cookies(caplog):
    a = av.Avito()
    a._ctx = Ctx(html=OUT)
    assert asyncio.run(a.login_state()) is False and a.login_why.startswith("в шапке кнопка входа")
    a._ctx.html = IN
    assert asyncio.run(a.login_state()) is False and a._ctx.reads == 1
    a.note_login(IN)
    assert asyncio.run(a.login_state()) is True
    with caplog.at_level(logging.INFO, logger="bot.avito"):
        a.note_login(BARE)
        a.note_login(BARE)
    assert asyncio.run(a.login_state()) is True
    assert [r.message for r in caplog.records].count(
        "Вход в Авито по странице не определить (профиль browser): на странице нет шапки Авито (метки: item, item-photo)") == 1
    a._ctx.names = ["u"]
    assert asyncio.run(a.login_state()) is False and a.login_why == "нет куки входа"


def test_empty_page_does_not_use_up_the_one_log_of_an_unknown_header(caplog):
    a = av.Avito()
    line = "Вход в Авито по странице не определить (профиль browser): на странице нет шапки Авито (метки: item, item-photo)"
    with caplog.at_level(logging.INFO, logger="bot.avito"):
        assert a.note_login("<html><head></head><body></body></html>") is None and a.note_login("") is None
        assert not caplog.records
        a.note_login(BARE)
        a.note_login(BARE)
        a.forget_login()
        a.note_login(BARE)
    assert [r.message for r in caplog.records] == [line, line]


def test_page_is_read_again_only_after_forgetting_and_not_too_often():
    a = av.Avito()
    a._ctx = Ctx(html=BARE)
    assert asyncio.run(a.login_state()) is None and asyncio.run(a.login_state()) is None and a._ctx.reads == 1
    a._ctx.html = IN
    a.forget_login()
    assert asyncio.run(a.login_state()) is True and a._ctx.reads == 2
    a.forget_login()
    a._ctx.page.url = "about:blank"
    assert asyncio.run(a.login_state()) is None and a._ctx.reads == 2


def test_search_page_and_item_check_update_the_login(monkeypatch):
    async def no_sleep(sec):
        pass

    monkeypatch.setattr(av.asyncio, "sleep", no_sleep)
    page = FakePage()
    a = av.Avito()
    a._ctx = SimpleNamespace(pages=[page])

    async def out():
        return OUT

    page.content = out
    asyncio.run(a.fetch("https://www.avito.ru/krasnodar/x_1"))
    assert a.login is False

    b = checks.browser(monkeypatch)

    async def logged(self):
        return IN

    monkeypatch.setattr(checks.Tab, "content", logged)
    asyncio.run(b.fetch(checks.ITEM, aux=True))
    assert b.login is True and b.login_why.startswith("в шапке нет кнопки входа")


class LaneAvito:
    def __init__(self, states, cleared=None):
        self.states, self.cleared_at, self.login_why = list(states), cleared, "в шапке кнопка входа"

    async def login_state(self):
        return self.states.pop(0)


def two_lanes(tmp_path, monkeypatch, first, second):
    monkeypatch.setattr(settings, "admin_ids", {7})
    store, bot = Store(tmp_path / "t.sqlite"), SentBot()
    m = mon.Monitor(bot, store, LaneAvito(first))
    lane = mon.Lane(2, LaneAvito(second, cleared=time.monotonic() - 600))
    lane.started = True
    m.lanes.append(lane)
    return m, lane, store, bot


class SentBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append(text)
        return SimpleNamespace(message_id=1)


def test_login_seen_before_the_restart_counts_until_the_page_says_otherwise(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    store.set_state(mon.ACCOUNT_KEY, "1")
    m = mon.Monitor(SentBot(), store, LaneAvito([None, False, False]))
    assert m.main.account_seen is True
    asyncio.run(m.check_account())
    assert m.main.account_seen is True
    asyncio.run(m.check_account())
    assert m.main.account_seen is False
    fresh = mon.Monitor(SentBot(), Store(tmp_path / "u.sqlite"), LaneAvito([None]))
    assert fresh.main.account_seen is None


def test_both_lanes_are_checked_and_alerts_name_the_lane(tmp_path, monkeypatch, caplog):
    m, lane, store, bot = two_lanes(tmp_path, monkeypatch, [False, False, False, False], [True, True, False, False, True, True])
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        asyncio.run(m.check_accounts())
    assert bot.sent == [] and m.status["account"] is False and m.main.account is False and lane.account is True
    messages = [r.message for r in caplog.records]
    assert "Авито: линия 1: вход в аккаунт — нет (в шапке кнопка входа)" in messages
    assert "Авито: линия 2: вход в аккаунт — есть (в шапке кнопка входа); куки сбрасывались 10 мин назад" in messages
    asyncio.run(m.check_accounts())
    assert len(bot.sent) == 1 and "у линии 1" in bot.sent[0] and "/browser в личке" in bot.sent[0]
    assert store.get_state(mon.ACCOUNT_KEY) == "0" and store.get_state("avito_account_2") == "1"
    asyncio.run(m.check_accounts())
    asyncio.run(m.check_accounts())
    assert len(bot.sent) == 2 and "у линии 2" in bot.sent[1] and "/browser2 в личке" in bot.sent[1]
    m.main.avito.states += [False, False]
    asyncio.run(m.check_accounts())
    asyncio.run(m.check_accounts())
    assert bot.sent[2:] == ["✅ Вход в аккаунт Авито у линии 2 восстановлен."]


def test_stopped_second_lane_is_not_checked(tmp_path, monkeypatch):
    m, lane, store, bot = two_lanes(tmp_path, monkeypatch, [True], [])
    lane.started = False
    asyncio.run(m.check_accounts())
    assert m.shown_lanes() == [m.main] and lane.account_checked is False and m.status["account"] is True


def test_status_shows_login_of_each_lane(tmp_path, monkeypatch):
    m, lane, store, bot = two_lanes(tmp_path, monkeypatch, [False], [])
    monkeypatch.setattr(ui, "monitor", m, raising=False)
    assert ui.account_line() == "👤 Аккаунт Авито: линия 1 — ещё не проверен · линия 2 — ещё не проверен"
    asyncio.run(m.check_account())
    lane.account, lane.account_checked = True, True
    assert ui.account_line() == "👤 Аккаунт Авито: линия 1 — без входа · линия 2 — вход есть"
    lane.account = None
    assert ui.account_line().endswith("линия 2 — не определён")


def test_ip_text_lists_every_lane():
    one = [{"n": 1, "ip": "RU Beeline 1.2.3.4", "proxy": "http://p1", "account": None}]
    assert control.ip_text(one) == ("🌐 Авито видит: <code>RU Beeline 1.2.3.4</code>\n🔌 Прокси: http://p1\n"
                                    "👤 Вход в аккаунт Авито: не определён")
    two = one + [{"n": 2, "ip": "RU Beeline <5.6.7.8>", "proxy": "http://p2", "account": True}]
    text = control.ip_text(two)
    assert text.startswith("🛣 <b>Линия 1</b>\n🌐") and "\n\n🛣 <b>Линия 2</b>\n🌐 Авито видит: <code>RU Beeline &lt;5.6.7.8&gt;</code>" in text
    assert text.endswith("👤 Вход в аккаунт Авито: есть")


def test_closing_the_remote_page_makes_the_lane_look_at_its_page_again():
    class Shown:
        forgot = 0

        def forget_login(self):
            self.forgot += 1

    home, lane = Shown(), Shown()
    rc = RemoteControl(home, "127.0.0.1", 18794)
    rc.open(lane)
    rc.close()
    assert lane.forgot == 1 and home.forgot == 0 and rc.avito is home


@pytest.mark.asyncio
async def test_overview_lists_login_of_each_lane(api, ops, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "admin_ids", {ADMIN})
    client, _, _ = api
    context, _ = ops
    await visit(client, ADMIN)
    data = await (await client.get("/api/admin/overview", headers=head(ADMIN))).json()
    assert "accounts" not in data["search"]
    context.monitor.lanes = [SimpleNamespace(n=1, account=False), SimpleNamespace(n=2, account=None)]
    data = await (await client.get("/api/admin/overview", headers=head(ADMIN))).json()
    assert data["search"]["accounts"] == [{"n": 1, "account": False}, {"n": 2, "account": None}]
