import asyncio
import json
import logging
import re
import time
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot.avito as av
import bot.monitor as mon
from bot.avito import Unavailable
from bot.config import settings
from bot.db import Store
from bot.parser import Card

FIX = Path(__file__).parent / "fixtures"
ITEM = "https://www.avito.ru/krasnodar/telefony/iphone_15_128_gb_1"
SEARCH = "https://www.avito.ru/krasnodar/telefony/mobilnye_telefony/apple"
CLOSED = "Page.goto: Target page, context or browser has been closed"


class Tab:
    def __init__(self, ctx, url="about:blank"):
        self.ctx, self.url, self.closed, self.gotos, self.error = ctx, url, False, [], None
        self.mouse = SimpleNamespace(move=self._noop, wheel=self._noop)
        self.ready_timeout = None
        self.routes = []

    async def _noop(self, *a, **k):
        pass

    async def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    async def goto(self, url, **kw):
        self.gotos.append((url, kw))
        self.ctx.started = True
        while self.ctx.holding and not self.ctx.dead:
            await asyncio.sleep(0.01)
        if self.ctx.dead:
            raise Exception(CLOSED)
        if self.error:
            raise self.error
        self.url = url

    async def wait_for_selector(self, selector, timeout=None):
        self.ready_timeout = timeout

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        return "<html><h1>iPhone 15, 128 ГБ</h1></html>"

    async def title(self):
        return self.ctx.title

    async def evaluate(self, js, arg=None):
        return {"status": 200, "data": {"catalog": {"items": []}}}

    async def close(self):
        self.closed = True
        if self in self.ctx.pages:
            self.ctx.pages.remove(self)


class Ctx:
    def __init__(self):
        self.created, self.title = [], "iPhone 15"
        self.holding = self.dead = self.started = False
        self.pages = [Tab(self, SEARCH)]

    async def new_page(self):
        if self.dead:
            raise Exception(CLOSED)
        tab = Tab(self)
        self.pages.append(tab)
        self.created.append(tab)
        return tab

    async def close(self):
        self.dead = True


def browser(monkeypatch):
    monkeypatch.setattr(av, "PAGE_PAUSE", (0, 0))
    monkeypatch.setattr(av, "RENDER_WAIT", (0, 0))
    a = av.Avito()
    a._ctx = Ctx()
    a.restarts = []

    async def restart():
        a.restarts.append(1)

    a._restart_locked = restart
    return a


async def started(ctx):
    while not ctx.started:
        await asyncio.sleep(0.01)


def test_item_check_does_not_take_the_search_lock(monkeypatch):
    a = browser(monkeypatch)

    async def run():
        a._ctx.holding = True
        check = asyncio.create_task(a.fetch(ITEM, aux=True))
        await asyncio.wait_for(started(a._ctx), 1)
        data = await asyncio.wait_for(a.catalog("/web/1/js/items?locationId=1"), 1)
        during = (a._check_lock.locked(), a._lock.locked(), check.done())
        a._ctx.holding = False
        return data, during, await asyncio.wait_for(check, 1)

    data, during, html = asyncio.run(run())
    assert data == {"catalog": {"items": []}} and during == (True, False, False) and "iPhone 15" in html
    tab = a._check_page
    url, kw = tab.gotos[0]
    assert url == ITEM and kw["referer"] == SEARCH and kw["timeout"] == av.CHECK_PAGE_TIMEOUT
    assert tab.ready_timeout == av.CHECK_READY_TIMEOUT and a._ctx.pages[0].gotos == [] and a.restarts == []
    assert tab.routes == [("**/*", av.Avito._skip_heavy)] and a._ctx.pages[0].routes == []


def test_hung_item_check_times_out_without_restarting_the_browser(monkeypatch):
    a = browser(monkeypatch)
    monkeypatch.setattr(av, "CHECK_LOCK_TIMEOUT", 0.05)

    async def run():
        a._ctx.holding = True
        with pytest.raises(Unavailable) as error:
            await asyncio.wait_for(a.fetch(ITEM, aux=True), 2)
        return error.value.args

    assert asyncio.run(run()) == ("timeout",)
    tab = a._ctx.created[0]
    assert a.restarts == [] and tab.closed and a._check_page is None and tab not in a._kept
    assert not a._check_lock.locked() and not a._lock.locked()


@pytest.mark.parametrize("error", [CLOSED, "Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at " + ITEM,
                                   "Page crashed", "Timeout 12000ms exceeded."])
def test_check_tab_is_reused_and_replaced_after_a_failure(monkeypatch, error):
    a = browser(monkeypatch)
    a.proxy = "http://u:p@127.0.0.1:1"

    async def run():
        await a.fetch(ITEM, aux=True)
        first = a._check_page
        await a.fetch(ITEM.replace("_1", "_2"), aux=True)
        reused = a._check_page is first and not first.closed and first in a._kept and len(a._ctx.created) == 1
        await a._tab(True)
        survived = not first.closed and first in a._ctx.pages
        first.error = Exception(error)
        with pytest.raises(Unavailable) as failed:
            await a.fetch(ITEM, aux=True)
        dropped = first.closed and a._check_page is None and first not in a._kept
        html = await a.fetch(ITEM, aux=True)
        return reused, survived, dropped, failed.value.args[0], html, first

    reused, survived, dropped, reason, html, first = asyncio.run(run())
    assert reused and survived and dropped and reason == error.split(" at ")[0] and "iPhone 15" in html
    assert a._check_page is a._ctx.created[-1] and a._check_page is not first and a.restarts == []


def test_item_check_keeps_its_own_pace_and_leaves_the_search_pace_alone(monkeypatch):
    a = browser(monkeypatch)
    monkeypatch.setattr(av, "PAGE_PAUSE", (2.0, 4.0))
    a._next_request = 123.0
    slept = []
    real_sleep = asyncio.sleep

    async def fake_sleep(sec):
        slept.append(sec)
        await real_sleep(0)

    monkeypatch.setattr(av.asyncio, "sleep", fake_sleep)
    asyncio.run(a.fetch(ITEM, aux=True))
    assert a._next_request == 123.0 and a._next_check > time.monotonic() + 1
    asyncio.run(a.fetch(ITEM, aux=True))
    assert slept[0] == 0.0 and slept[1] > 1 and a._next_request == 123.0


def test_item_check_without_a_browser_is_unavailable_at_once(monkeypatch):
    a = browser(monkeypatch)
    a._ctx = None
    with pytest.raises(Unavailable) as error:
        asyncio.run(a.fetch(ITEM, aux=True))
    assert error.value.args == ("браузер перезапускается",) and a.restarts == []


def test_browser_restart_during_an_item_check_gives_unavailable(monkeypatch):
    monkeypatch.setattr(av, "PAGE_PAUSE", (0, 0))
    monkeypatch.setattr(av, "RENDER_WAIT", (0, 0))
    a = av.Avito()
    old, new = Ctx(), Ctx()
    a._ctx = old

    async def stop():
        pass

    async def start():
        a._ctx, a._main, a._check_page, a._kept = new, None, None, set()

    a._pw = SimpleNamespace(stop=stop)
    a.start = start

    async def run():
        old.holding = True
        check = asyncio.create_task(a.fetch(ITEM, aux=True))
        await asyncio.wait_for(started(old), 1)
        await asyncio.wait_for(a.restart(), 1)
        with pytest.raises(Unavailable) as error:
            await asyncio.wait_for(check, 1)
        return error.value.args[0], await asyncio.wait_for(a.fetch(ITEM, aux=True), 1)

    reason, html = asyncio.run(run())
    assert reason == "браузер перезапускается" and "iPhone 15" in html
    assert a._ctx is new and a._check_page is new.created[0] and old.created[0].closed


def test_blocked_item_page_still_raises_blocked(monkeypatch):
    a = browser(monkeypatch)
    a._ctx.title = "Доступ ограничен | Авито"
    with pytest.raises(av.Blocked):
        asyncio.run(a.fetch(ITEM, aux=True))
    assert a._check_page is a._ctx.created[0] and not a._check_page.closed and a.restarts == []


def test_lost_search_tab_is_never_replaced_by_the_check_tab(monkeypatch):
    a = browser(monkeypatch)
    asyncio.run(a.fetch(ITEM, aux=True))
    check = a._check_page
    a._ctx.pages.remove(a._ctx.pages[0])
    main = asyncio.run(a._page())
    assert main is not check and main is a._ctx.created[-1]


def catalog():
    return json.loads((FIX / "catalog_krasnodar.json").read_text(encoding="utf-8"))


def monitor(tmp_path, monkeypatch, avito=None, bot=None):
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(settings, "avito_eval", False)
    monkeypatch.setattr(settings, "model_sweep", 0)
    monkeypatch.setattr(mon, "SERVER_ERROR_RETRY_SEC", 0)
    store = Store(tmp_path / "t.sqlite")
    store.set_state("eval_location:Краснодар", 633540)
    store.set_state("eval_location:Ставрополь", "777")
    return mon.Monitor(bot, store, avito or SimpleNamespace())


class Lists:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    async def catalog(self, path):
        self.calls.append("json")
        answer = self.answers.pop(0) if self.answers else catalog()
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def fetch(self, url, aux=False):
        self.calls.append("html")
        return ""


def test_cycle_queues_group_checks_and_does_not_wait_for_them(tmp_path, monkeypatch):
    m = monitor(tmp_path, monkeypatch, Lists([]))
    monkeypatch.setattr(mon.Monitor, "fresh_enough", staticmethod(lambda card, page, max_age: True))
    started_ids, finished, active = [], [], []
    gate = {"open": False}

    async def consider(card, region, deferred=None, group=True):
        deferred.append((card, region, None, None, None))
        return "открыто"

    async def deep_check(card, region, phone, market, early=None, attempt=0):
        active.append(card.id)
        assert len(active) == 1
        started_ids.append(card.id)
        while not gate["open"]:
            await asyncio.sleep(0.01)
        finished.append(card.id)
        active.remove(card.id)

    monkeypatch.setattr(m, "consider", consider)
    monkeypatch.setattr(m, "deep_check", deep_check)

    async def run():
        await asyncio.wait_for(m.cycle(pages=[1], light=True), 1)
        await asyncio.sleep(0.05)
        after_cycle = (list(finished), set(m.queued), len(started_ids))
        gate["open"] = True
        await asyncio.wait_for(m.drain(), 2)
        return after_cycle

    finished_early, queued, began = asyncio.run(run())
    ids = [c.id for c in sorted(mon.parse_catalog(catalog()), key=mon.freshness)]
    assert finished_early == [] and queued == set(ids) and began == 1
    assert started_ids == finished == ids and not m.queued and not m.checks


def test_queued_card_is_not_queued_again_by_the_next_poll(tmp_path, monkeypatch):
    m = monitor(tmp_path, monkeypatch)
    card = Card(id="5", title="iPhone 13, 128 ГБ", price=1000, url="https://www.avito.ru/krasnodar/x_5")
    monkeypatch.setattr(m.store, "tracked", lambda: ["13"])
    m.queued.add("5")
    assert asyncio.run(m.consider(card, "Краснодар", [])) == mon.QUEUED
    m.mark("5", mon.QUEUED)
    assert m.store.listing_history("5") == []


def test_stopped_checker_keeps_instant_posts_and_rechecks_for_later(tmp_path, monkeypatch):
    m = monitor(tmp_path, monkeypatch)

    async def deep_check(*args, **kwargs):
        await asyncio.sleep(10)

    m.deep_check = deep_check
    cards = [Card(id=f"c{i}", title="iPhone 14 Pro, 128 ГБ", price=30000, url=f"https://www.avito.ru/krasnodar/x_{i}")
             for i in range(3)]
    m.store.save_unverified("c2", "{}", 2, time.time())

    async def run():
        m.queue_check(cards[0], "Краснодар", None, None, "early")
        m.queue_check(cards[1], "Краснодар", None, None, None)
        m.unverified["c2"] = (cards[2], "Краснодар", None, None, "early", 2, 0.0)
        m.recheck()
        await asyncio.sleep(0.05)
        m.checker.cancel()
        with suppress(asyncio.CancelledError):
            await m.checker

    asyncio.run(run())
    assert {k: v[5] for k, v in m.unverified.items()} == {"c0": 0, "c2": 2}
    assert not m.queued and not m.checks and [row[0] for row in m.store.unverified_posts()] == ["c2"]


class Pages:
    def __init__(self):
        self.fetched = []

    async def fetch(self, url, aux=False):
        self.fetched.append((url, aux))
        return f"<html>{url}</html>"


def test_item_checks_wait_for_a_search_poll_in_between(tmp_path, monkeypatch):
    assert mon.CHECK_POLL_WAIT_SEC == 10
    pages = Pages()
    m = monitor(tmp_path, monkeypatch, pages)

    async def run():
        await m.item_html("a")
        second = asyncio.create_task(m.item_html("b"))
        await asyncio.sleep(0.3)
        waiting = list(pages.fetched)
        cached = await asyncio.wait_for(m.item_html("a"), 0.05)
        m.note_poll()
        return waiting, cached, await asyncio.wait_for(second, 1)

    waiting, cached, html = asyncio.run(run())
    assert waiting == [("a", True)] and cached == "<html>a</html>" and html == "<html>b</html>"
    assert pages.fetched == [("a", True), ("b", True)] and m.checked_poll == m.polls == 1


def test_item_check_stops_waiting_for_a_poll_after_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(mon, "CHECK_POLL_WAIT_SEC", 0.3)
    pages = Pages()
    m = monitor(tmp_path, monkeypatch, pages)

    async def run():
        await m.item_html("a")
        began = time.monotonic()
        await asyncio.wait_for(m.item_html("b"), 2)
        return time.monotonic() - began

    waited = asyncio.run(run())
    assert 0.25 <= waited < 1.5 and [url for url, _ in pages.fetched] == ["a", "b"]


def test_every_list_request_counts_as_a_poll_even_when_it_fails(tmp_path, monkeypatch):
    m = monitor(tmp_path, monkeypatch, Lists([catalog(), None, Unavailable("timeout")]))
    asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, light=True))
    assert m.polls == 1
    asyncio.run(m.model_cards("krasnodar", "Краснодар", "13", quiet=True))
    asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, light=True))
    assert m.polls == 3


def test_any_json_failure_counts_and_only_the_third_in_a_row_loads_the_page(tmp_path, monkeypatch):
    empty = {"catalog": {"items": []}}
    lists = Lists([None, Unavailable("timeout"), empty, catalog(), None, empty, catalog()])
    m = monitor(tmp_path, monkeypatch, lists)
    seen = []
    for _ in range(7):
        cards = asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, light=True))
        seen.append((len(cards), m.list_failures, dict(m.empty_pages)))
    assert seen == [(0, 1, {}), (0, 2, {}), (0, 0, {"krasnodar": 1}), (3, 0, {}), (0, 1, {}), (0, 2, {}), (3, 0, {})]
    assert lists.calls == ["json", "json", "json", "html", "html", "json", "json", "json", "json"]


def test_new_listing_log_names_the_city_and_the_price(tmp_path, monkeypatch, caplog):
    m = monitor(tmp_path, monkeypatch)
    card = Card(id="42", title="iPhone 14 Pro, 128 ГБ", price=45000, url="https://www.avito.ru/krasnodar/x_42",
                date="1 минуту назад", published=time.time() - 68)
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        m.record(card, "Краснодар")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Новое в выдаче")]
    assert len(lines) == 1
    assert re.fullmatch(r"Новое в выдаче \(Краснодар, 45 000 ₽\) через 6[89] с после публикации \(1 минуту назад\): 42",
                        lines[0])


def test_new_listing_log_tells_how_old_the_previous_city_list_was(tmp_path, monkeypatch, caplog):
    m = monitor(tmp_path, monkeypatch)
    clock = [1000.0, 1009.4]
    monkeypatch.setattr(mon.time, "monotonic", lambda: clock.pop(0) if len(clock) > 1 else clock[0])
    m.note_list("krasnodar", m.main)
    m.note_list("krasnodar", m.main)
    card = Card(id="43", title="iPhone 14 Pro, 128 ГБ", price=45000, url="https://www.avito.ru/krasnodar/x_43",
                date="1 минуту назад", published=time.time() - 50)
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        m.record(card, "Краснодар")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Новое в выдаче")]
    assert len(lines) == 1
    assert re.fullmatch(r"Новое в выдаче \(Краснодар, 45 000 ₽\) через 5[01] с после публикации \(1 минуту назад\), "
                        r"список города 9 с назад, линия 1, запрос pmax: 43", lines[0])


def test_list_requests_alternate_the_cache_probe_and_the_find_line_names_it(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from bot.catalog import catalog_path
    plain = parse_qs(urlsplit(catalog_path(1, 1, private=False)).query)
    probe = parse_qs(urlsplit(catalog_path(1, 1, private=False, variant="pmin")).query)
    assert "pmin" not in plain and 1 <= int(probe["pmin"][0]) <= 99 and 900_000 <= int(probe["pmax"][0]) <= 999_999
    m = monitor(tmp_path, monkeypatch)
    assert {m.next_variant(m.main) for _ in range(4)} == {"pmax"}
    monkeypatch.setattr(mon, "CACHE_VARIANTS", ("pmax", "pmin"))
    assert [m.next_variant(m.main) for _ in range(4)] == ["pmin", "pmax", "pmin", "pmax"]
    m.next_variant(m.main)
    m.note_list("krasnodar", m.main)
    m.note_list("krasnodar", m.main)
    assert m.list_note("Краснодар").endswith(", запрос pmin")
