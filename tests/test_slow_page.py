import asyncio
import time
from types import SimpleNamespace

import pytest

import bot.avito as av
import bot.monitor as mon
from bot.config import SEARCH_PATH, settings
from bot.db import Store
from bot.watchdog import Watchdog

LIST_URL = f"https://www.avito.ru/krasnodar/{SEARCH_PATH}?s=104"
ITEM = {"id": 8562940404, "type": "item", "urlPath": "/moskva/telefony/iphone_15_pro_8562940404", "title": "iPhone 15 Pro",
        "priceDetailed": {"value": 70000}, "sortTimeStamp": 1794702966000}
TIMEOUT = "Page.goto: Timeout 30000ms exceeded.\nCall log:\n  - navigating"


class Page:
    url = "https://www.avito.ru/krasnodar"

    def __init__(self, error: str):
        self.error, self.stops = error, 0
        self.mouse = SimpleNamespace(move=self._noop, wheel=self._noop)

    async def _noop(self, *a, **k):
        pass

    async def goto(self, url, **k):
        raise Exception(self.error)

    async def evaluate(self, script, *a):
        self.stops += 1


def browser(error: str = TIMEOUT):
    a = av.Avito()
    a.proxy = "http://u:p@127.0.0.1:1"
    a.page = Page(error)
    a._ctx = SimpleNamespace(pages=[a.page])
    a._next_request = 0.0
    return a


def alive(monkeypatch, value: bool):
    calls = []

    async def probe(proxy, timeout):
        calls.append((proxy, timeout))
        return value

    monkeypatch.setattr(av, "proxy_alive", probe)
    return calls


def test_list_page_timeout_with_a_live_proxy_is_a_slow_page_not_a_proxy_down(monkeypatch):
    calls = alive(monkeypatch, True)
    a = browser()
    with pytest.raises(av.SlowPage):
        asyncio.run(a.fetch(LIST_URL))
    assert calls == [(a.proxy, settings.slow_page_probe_sec)] and a.page.stops == 1


def test_list_page_timeout_with_a_dead_proxy_is_a_proxy_down_as_before(monkeypatch):
    alive(monkeypatch, False)
    with pytest.raises(av.ProxyDown):
        asyncio.run(browser().fetch(LIST_URL))


def test_err_timed_out_is_probed_too_but_a_tunnel_failure_is_not(monkeypatch):
    calls = alive(monkeypatch, True)
    with pytest.raises(av.SlowPage):
        asyncio.run(browser("Page.goto: net::ERR_TIMED_OUT at https://x").fetch(LIST_URL))
    with pytest.raises(av.ProxyDown):
        asyncio.run(browser("Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at https://x").fetch(LIST_URL))
    assert len(calls) == 1


def test_item_page_timeout_is_never_probed(monkeypatch):
    calls = alive(monkeypatch, True)
    with pytest.raises(av.ProxyDown):
        asyncio.run(browser().fetch("https://www.avito.ru/krasnodar/x_1"))
    assert calls == []


def test_probe_switch_off_gives_the_old_proxy_down(monkeypatch):
    monkeypatch.setattr(settings, "slow_page_probe", False)
    calls = alive(monkeypatch, True)
    with pytest.raises(av.ProxyDown):
        asyncio.run(browser().fetch(LIST_URL))
    assert calls == []


def test_probe_answers_true_for_any_reply_and_false_after_failures(monkeypatch):
    attempts = []

    class Client:
        def __init__(self, **kw):
            self.fail = kw["proxy"] == "http://dead"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            attempts.append(url)
            if self.fail:
                raise OSError("down")
            return SimpleNamespace(status_code=204)

    monkeypatch.setattr(av.httpx, "AsyncClient", Client)
    assert asyncio.run(av.proxy_alive("http://live", 1)) is True
    attempts.clear()
    assert asyncio.run(av.proxy_alive("http://dead", 1)) is False and len(attempts) == av.PROBE_TRIES


def test_probe_hung_connection_is_cut_by_the_timeout(monkeypatch):
    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            await asyncio.sleep(30)

    monkeypatch.setattr(av.httpx, "AsyncClient", Client)
    started = time.monotonic()
    assert asyncio.run(av.proxy_alive("http://hang", 0.05)) is False
    assert time.monotonic() - started < 5


class Stub:
    proxy = None

    def __init__(self, login=True, refuse=True, slow=False):
        self.login, self.refuse, self.slow = login, refuse, slow
        self.paused, self.calls = False, []

    def json_paused(self):
        return self.paused

    async def catalog(self, path):
        self.calls.append("json")
        if self.refuse:
            self.paused = True
            return None
        return {"catalog": {"items": [ITEM]}}

    async def fetch(self, url, aux=False):
        self.calls.append("html")
        if self.slow:
            raise av.SlowPage("страница не успела, прокси отвечает: Page.goto: Timeout 30000ms exceeded.")
        return ""


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(settings, "json_refusals_for_page", 3)
    monkeypatch.setattr(mon, "is_night", lambda: False)

    def make(stub):
        m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), stub)
        m.city_ids["krasnodar"] = 1

        async def location():
            return 1

        m.location_id = location
        return m

    return make


def lane_poll(m, lane):
    return asyncio.run(m.lane_list(lane, "krasnodar", "Краснодар"))


def test_lane_one_json_refusal_does_not_load_the_page_three_in_a_row_do(setup):
    stub = Stub()
    m = setup(stub)
    lane = mon.Lane(2, stub)
    assert lane_poll(m, lane) == [] and stub.calls == ["json"] and lane.refusals == 1
    assert lane_poll(m, lane) == [] and stub.calls == ["json", "json"] and lane.refusals == 2
    lane_poll(m, lane)
    assert stub.calls == ["json", "json", "json", "html"] and lane.refusals == 0


def test_lane_json_success_breaks_the_refusal_streak(setup):
    stub = Stub()
    m = setup(stub)
    lane = mon.Lane(2, stub)
    lane_poll(m, lane)
    lane_poll(m, lane)
    stub.refuse, stub.paused = False, False
    assert len(lane_poll(m, lane)) == 1 and lane.refusals == 0
    stub.refuse = True
    lane_poll(m, lane)
    assert "html" not in stub.calls


def test_lane_without_login_or_with_switch_at_one_loads_the_page_at_once(setup, monkeypatch):
    stub = Stub(login=False)
    m = setup(stub)
    lane_poll(m, mon.Lane(2, stub))
    assert stub.calls == ["json", "html"]
    monkeypatch.setattr(settings, "json_refusals_for_page", 1)
    stub = Stub()
    m = setup(stub)
    lane_poll(m, mon.Lane(2, stub))
    assert stub.calls == ["json", "html"]


def test_main_path_one_json_refusal_does_not_load_the_page_three_do(setup):
    stub = Stub()
    m = setup(stub)
    for _ in range(2):
        assert asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True)) == []
    assert stub.calls == ["json", "json"]
    asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True))
    assert stub.calls[2:] == ["json", "html", "html"] and m.refusals == 0


def test_main_path_second_page_is_still_skipped_while_json_is_paused(setup):
    stub = Stub(refuse=False)
    stub.paused = True
    m = setup(stub)
    m.refusals = 1
    assert asyncio.run(m.page_cards("krasnodar", "Краснодар", 2, True)) == [] and stub.calls == []


def test_fresh_lane_after_a_slow_page_already_on_avito_goes_on_with_json(setup, monkeypatch):
    monkeypatch.setattr(settings, "fast_return", True)
    stub = Stub(login=True, refuse=False, slow=True)
    stub.on_site = lambda: False
    m = setup(stub)
    lane = mon.Lane(2, stub)
    lane.fresh = True
    assert lane_poll(m, lane) == [] and stub.calls == ["html"] and lane.fresh
    stub.on_site = lambda: True
    assert lane_poll(m, lane) == [] and stub.calls == ["html", "html"] and not lane.fresh
    assert lane_poll(m, lane) and stub.calls == ["html", "html", "json"]


def test_lane_slow_page_keeps_the_lane_and_is_counted_apart_from_real_drops(setup, monkeypatch):
    stub = Stub(login=False, slow=True)
    m = setup(stub)
    lane = mon.Lane(2, stub)
    assert lane_poll(m, lane) == []
    assert not lane.away and m.lane_count(lane, "slow") == 1 and m.lane_count(lane, "drop") == 0
    lane.started = True
    m.lanes.append(lane)
    monkeypatch.setattr(m, "retire", lambda *a: None)
    m.lane_blocked(lane, av.ProxyDown("прокси не отвечает: Page.goto: Timeout 30000ms exceeded."))
    assert lane.away and m.lane_count(lane, "drop") == 1
    assert m.slow_note() == "медленных страниц без смены IP / настоящих обрывов: линия 1 — 0/0, линия 2 — 1/1; "


def test_main_path_slow_page_returns_nothing_and_never_raises(setup):
    stub = Stub(login=False, slow=True)
    m = setup(stub)
    assert asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, False)) == []
    assert m.lane_count(m.main, "slow") == 1


def test_watchdog_line_carries_the_slow_page_counts(setup, caplog):
    stub = Stub()
    m = setup(stub)
    m.note_lane(m.main, "slow")
    m.note_lane(m.main, "drop")
    with caplog.at_level("INFO"):
        Watchdog(m, m.store).report_lag()
    assert "медленных страниц без смены IP / настоящих обрывов: линия 1 — 1/1; " in caplog.text


def neighbours(setup, main_stub, lane_stub):
    m = setup(main_stub)
    lane = mon.Lane(2, lane_stub)
    lane.started = True
    m.lanes.append(lane)
    return m, lane


def test_lane_refusal_with_a_healthy_neighbour_releases_the_city_and_never_loads_the_page(setup):
    m, lane = neighbours(setup, Stub(refuse=False), Stub())
    for n in range(3):
        lane.tried["krasnodar"] = (time.monotonic(), n)
        assert lane_poll(m, lane) == [] and "krasnodar" not in lane.tried
    assert lane.avito.calls == ["json", "json", "json"] and lane.refusals == 0
    assert m.stand_by(lane) and not m.stand_by(m.main)


def test_stand_by_needs_a_neighbour_that_can_list_now(setup):
    m, lane = neighbours(setup, Stub(refuse=False), Stub())
    lane.avito.paused = True
    assert m.stand_by(lane)
    m.main.away = True
    assert not m.stand_by(lane)
    m.main.away = False
    m.main.avito.paused = True
    assert not m.stand_by(lane)
    m.main.avito.paused = lane.avito.paused = False
    assert not m.stand_by(lane)


def test_lane_without_a_neighbour_still_loads_the_page_on_the_third_refusal(setup):
    m, lane = neighbours(setup, Stub(refuse=False), Stub())
    m.main.away = True
    for _ in range(3):
        lane_poll(m, lane)
    assert lane.avito.calls == ["json", "json", "json", "html"]


def test_main_path_refusal_with_a_healthy_lane_never_loads_the_page(setup):
    m, lane = neighbours(setup, Stub(), Stub(refuse=False))
    for n in range(3):
        m.main.tried["krasnodar"] = (time.monotonic(), n)
        assert asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True)) == []
        assert "krasnodar" not in m.main.tried
    assert m.main.avito.calls == ["json", "json", "json"] and m.stand_by(m.main)


def test_lane_page_fallback_releases_the_city_first(setup):
    stub = Stub(refuse=False, slow=True)
    m, lane = neighbours(setup, Stub(refuse=False), stub)
    lane.fresh = True
    lane.tried["krasnodar"] = (time.monotonic(), 1)
    assert lane_poll(m, lane) == [] and stub.calls == ["html"] and "krasnodar" not in lane.tried


def test_watchdog_line_carries_json_answer_times_per_lane(setup, caplog):
    from collections import deque
    stub = Stub()
    stub.json_times = deque([(time.monotonic(), 1.0, 200), (time.monotonic(), 3.0, 200), (time.monotonic(), 6.0, "timeout"),
                             (time.monotonic() - 900, 9.0, 200)])
    m = setup(stub)
    with caplog.at_level("INFO"):
        Watchdog(m, m.store).report_lag()
    assert f"ответ JSON медиана/p90: линия 1 — 2.0/3.0 с, обрывов по {mon.CATALOG_TIMEOUT} с 1; " in caplog.text


class CutStub(Stub):
    def __init__(self, proxy=None):
        super().__init__(refuse=False)
        self.proxy = proxy

    async def catalog(self, path):
        self.calls.append("json")
        raise av.Unavailable("timeout")


def test_three_cut_json_answers_with_a_neighbour_and_a_live_proxy_skip_the_page(setup, monkeypatch):
    m, lane = neighbours(setup, Stub(refuse=False), CutStub(proxy="http://p:1"))

    async def alive(proxy, timeout):
        return True

    monkeypatch.setattr(mon, "proxy_alive", alive)
    for _ in range(3):
        assert lane_poll(m, lane) == []
    assert lane.avito.calls == ["json", "json", "json"] and lane.list_failures == 0


def test_three_cut_json_answers_with_a_dead_proxy_are_a_proxy_down_at_once(setup, monkeypatch):
    m, lane = neighbours(setup, Stub(refuse=False), CutStub(proxy="http://p:1"))

    async def dead(proxy, timeout):
        return False

    monkeypatch.setattr(mon, "proxy_alive", dead)
    lane_poll(m, lane)
    lane_poll(m, lane)
    with pytest.raises(av.ProxyDown):
        lane_poll(m, lane)
    assert "html" not in lane.avito.calls


def test_three_cut_json_answers_without_a_neighbour_still_load_the_page(setup):
    m, lane = neighbours(setup, Stub(refuse=False), CutStub())
    m.main.away = True
    for _ in range(3):
        lane_poll(m, lane)
    assert lane.avito.calls == ["json", "json", "json", "html"]


def test_main_path_three_cut_answers_with_a_healthy_lane_skip_the_page(setup):
    m, lane = neighbours(setup, CutStub(), Stub(refuse=False))
    for _ in range(3):
        assert asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True)) == []
    assert m.main.avito.calls == ["json", "json", "json"] and m.list_failures == 0

