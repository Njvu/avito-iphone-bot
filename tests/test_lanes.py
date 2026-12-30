import asyncio
import json
import logging
import re
import time
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot.__main__ as ui
import bot.drops as drops
import bot.feed as feed
import bot.monitor as mon
from bot.avito import Avito, launch_context
from bot.config import ROOT, settings
from bot.db import Store
from bot.drops import PriceDrops
from bot.feed import UserFeed
from bot.parser import Card
from bot.users import Users
from test_city_scan import ADMINS, searcher
from test_own_proxies import Links

P1, P2 = "http://u1:secret1@lte.example:9001", "http://u2:secret2@lte.example:9002"
L1, L2 = "https://lte.example/changeip?key=key1", "https://lte.example/changeip?key=key2"
FIX = Path(__file__).parent / "fixtures"
OWNER = 99
REAL_SLEEP = asyncio.sleep


async def spin(times: int = 10):
    for _ in range(times):
        await REAL_SLEEP(0)


class Stop(Exception):
    pass


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append(text)
        return SimpleNamespace(message_id=1)


class Browser:
    def __init__(self, proxy):
        self.proxy, self.fail_starts, self.blocked = proxy, 0, None
        self.starts = self.restarts = self.sessions = self.closed = 0
        self.switches, self.fetched, self.lists = [], [], []
        self.data, self.html = None, ""

    async def start(self):
        self.starts += 1
        if self.fail_starts:
            self.fail_starts -= 1
            raise RuntimeError("chromium не запустился")

    async def restart(self):
        self.restarts += 1

    async def new_session(self):
        self.sessions += 1

    async def close(self):
        self.closed += 1

    async def set_proxy(self, proxy):
        self.proxy = proxy
        self.switches.append(proxy)

    async def page_blocked(self):
        return True

    async def captcha_kind(self):
        return "text"

    async def recycle(self, url):
        return True

    async def catalog(self, path):
        self.lists.append(path)
        return self.data

    async def fetch(self, url, aux=False):
        self.fetched.append(url)
        if self.blocked:
            raise self.blocked
        return self.html


@pytest.fixture
def lanes(monkeypatch, tmp_path):
    state = SimpleNamespace(clock=1000.0, slept=[], links=Links())

    async def sleep(sec):
        state.slept.append(sec)
        state.clock += sec
        await REAL_SLEEP(0)

    monkeypatch.setattr(mon, "time", SimpleNamespace(monotonic=lambda: state.clock, time=time.time))
    monkeypatch.setattr(drops, "time", SimpleNamespace(monotonic=lambda: state.clock, time=time.time))
    monkeypatch.setattr(mon.asyncio, "sleep", sleep)
    monkeypatch.setattr(mon.httpx, "AsyncClient", state.links)
    monkeypatch.setattr(mon, "is_night", lambda: False)
    monkeypatch.setattr(feed, "RECIPIENTS_TTL_SEC", -1)
    for name, value in (("proxy_url", P1), ("proxy_rotate_url", L1), ("proxy_url_2", P2), ("proxy_rotate_url_2", L2),
                        ("proxy_rotate_wait", 15), ("proxy_rotate_every", 0), ("proxy_list", []), ("free_proxies", False),
                        ("captcha_relay", False), ("parallel_scan", True), ("fast_interval_sec", 45), ("fast_json", True),
                        ("fast_json_sec", 2.0), ("fast_jitter_sec", 0), ("night_fast_sec", 0), ("avito_eval", False),
                        ("instant_below_min", False)):
        monkeypatch.setattr(settings, name, value)
    store = Store(tmp_path / "t.sqlite")
    state.users, state.bot, state.one = Users(store.db), Bot(), Browser(P1)
    state.m = mon.Monitor(state.bot, store, state.one)
    state.m.feed = UserFeed(state.m, state.users, None, lambda: ADMINS)
    monkeypatch.setattr(state.m, "lane_browser", Browser)
    return state


def second(state, started=True) -> mon.Lane:
    lane = mon.Lane(2, Browser(P2))
    lane.started = started
    state.m.lanes.append(lane)
    state.two = lane.avito
    return lane


def cities(state, *keys):
    for n, key in enumerate(keys, 1):
        searcher(state.users, n, key)
    state.m.scanned_at = float("-inf")


def blocked():
    return mon.Blocked("Доступ ограничен")


def test_one_proxy_or_parallel_off_keeps_one_lane_as_before(lanes, monkeypatch):
    m, links = lanes.m, lanes.links
    cities(lanes, "moskva")

    async def start():
        m.start_lanes()
        await spin()

    monkeypatch.setattr(settings, "proxy_url_2", "")
    asyncio.run(start())
    assert not m.parallel() and len(m.lanes) == 1 and m.lane_cities(m.main) == ["krasnodar", "moskva"]
    asyncio.run(m.on_blocked(blocked()))
    assert links.calls == [L1] and lanes.one.proxy == P1 and not m.main.away and lanes.one.restarts == 1
    monkeypatch.setattr(settings, "proxy_url_2", P2)
    monkeypatch.setattr(settings, "parallel_scan", False)
    asyncio.run(start())
    assert not m.parallel() and len(m.lanes) == 1
    asyncio.run(m.on_blocked(blocked()))
    assert lanes.one.switches == [P2] and not m.main.away


def test_two_lanes_share_one_city_then_split_two_cities_and_follow_changes(lanes, caplog):
    m = lanes.m
    lane = second(lanes)
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["krasnodar"]
        searcher(lanes.users, 5, "moskva")
        m.scanned_at = float("-inf")
        assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
        assert m.lane_cities(m.main) == ["krasnodar"]
    assert [m.search_cities(True)[0][0] for _ in range(3)] == ["krasnodar"] * 3
    assert [m.search_cities(True, lane)[0][0] for _ in range(3)] == ["moskva"] * 3
    everything = ["krasnodar", "moskva"]
    assert [key for key, _ in m.search_cities(False)] == everything
    assert {m.search_cities(True, deep=True)[0][0] for _ in range(2)} == set(everything)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Линия")]
    assert lines == ["Линия 1: Краснодар", "Линия 2: Краснодар", "Линия 2: Москва"]


def test_with_one_city_both_lanes_poll_it_half_an_interval_apart(lanes):
    m = lanes.m
    lane = second(lanes)
    assert m.lane_cities(m.main) == m.lane_cities(lane) == ["krasnodar"]
    polls = []
    for step in range(25):
        now = 1000 + step * 0.5
        if step % 4 == 0:
            m.main.polled = now
        if now >= m.lane_due(lane):
            lane.polled, lane.delay = now, 2.0
            polls.append(now)
    assert polls == [1000.0, 1003.0, 1005.0, 1007.0, 1009.0, 1011.0]
    lane.polled, m.main.polled, lanes.clock = 1003.0, 1004.0, 1004.0
    asyncio.run(m.lane_pause(lane))
    assert lanes.clock == 1005.0 and lanes.slept == [0.5, 0.5]
    cities(lanes, "moskva")
    assert m.lane_cities(lane) == ["moskva"] and m.lane_due(lane) == 1005.0


def test_a_card_seen_by_both_lanes_is_offered_and_checked_once(lanes, monkeypatch, caplog):
    m = lanes.m
    lane = second(lanes)
    searcher(lanes.users, 1, "krasnodar")
    m.store.save_eval("13", 128, "Хорошее", 40000, 45000)
    card = Card(id="77", title="iPhone 13, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/telefony/iphone_13_77",
                snippet="Отличное состояние, Face ID работает, iCloud чистый", condition="Хорошее",
                date="1 минуту назад", published=time.time() - 60)
    offered = []

    async def same(*args, **kwargs):
        return [card]

    async def idle():
        pass

    monkeypatch.setattr(m.feed, "dispatch", lambda c, *args: offered.append(c.id))
    monkeypatch.setattr(m, "page_cards", same)
    monkeypatch.setattr(m, "lane_cards", same)
    monkeypatch.setattr(m, "run_checks", idle)

    async def run():
        await m.cycle(pages=[1], light=True)
        await m.cycle(pages=[1], light=True, lane=lane)
        await m.cycle(pages=[1], light=True, lane=lane)
        await m.cycle(pages=[1], light=True)

    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        asyncio.run(run())
    assert offered == ["77"] and [entry[0].id for entry in m.checks] == ["77"] and m.queued == {"77"}
    assert sum(r.getMessage().startswith("Новое в выдаче") for r in caplog.records) == 1
    assert m.main.checked and lane.checked and m.count("check") == 4


def test_block_in_lane_two_moves_its_cities_to_lane_one_at_once_and_back_after_the_new_ip(lanes, monkeypatch):
    m, links = lanes.m, lanes.links
    lane = second(lanes)
    cities(lanes, "moskva")
    polled = []

    async def cycle(pages=None, light=False, lane=None):
        polled.append(m.lane_cities(lane))
        if len(polled) == 1:
            raise blocked()
        raise Stop

    monkeypatch.setattr(m, "cycle", cycle)

    async def run():
        links.gate = asyncio.Event()
        task = asyncio.create_task(m.run_lane(lane))
        await spin()
        assert lane.away and m.lane_cities(m.main) == ["krasnodar", "moskva"] and m.lane_cities(lane) == []
        assert links.calls == [L2] and not m.renewing[P2].done() and lanes.two.restarts == 0
        links.gate.set()
        await spin()
        ready = m.ready_at[P2]
        assert ready > lanes.clock and lane.away
        with pytest.raises(Stop):
            await asyncio.wait_for(task, 5)
        return ready

    ready = asyncio.run(run())
    assert polled == [["moskva"], ["moskva"]] and lanes.clock >= ready and not lane.away and lane.fresh
    assert lanes.two.restarts == 1 and lanes.two.sessions == 1 and links.calls == [L2]
    assert lane.probing and m.lane_cities(lane) == ["moskva"] and m.lane_cities(m.main) == ["krasnodar", "moskva"]
    assert not m.main.away and lanes.one.restarts == 0
    assert m.status["blocks"] == 1 and lane.last_block > float("-inf") and m.main.last_block == float("-inf")
    assert lanes.bot.sent == []


def proxy_down():
    return mon.ProxyDown("прокси не отвечает: Page.goto: Timeout 30000ms exceeded.")


def test_proxy_hiccup_takes_lane_two_out_for_seconds_not_three_minutes(lanes, monkeypatch):
    m, links = lanes.m, lanes.links
    monkeypatch.setattr(settings, "proxy_rotate_wait", 5)
    lane = second(lanes)
    cities(lanes, "moskva")
    polled = []

    async def cycle(pages=None, light=False, lane=None):
        polled.append((lanes.clock, m.lane_cities(lane)))
        if len(polled) == 1:
            raise proxy_down()
        raise Stop

    monkeypatch.setattr(m, "cycle", cycle)
    with pytest.raises(Stop):
        asyncio.run(m.run_lane(lane))
    assert mon.LANE_DOWN_SEC < mon.OWN_DOWN_SEC
    assert polled == [(1000.0, ["moskva"]), (1000.0 + mon.LANE_DOWN_SEC, ["moskva"])]
    assert links.calls == [L2] and lanes.two.restarts == 1 and lanes.two.sessions == 0 and not lane.away
    assert lane.downs == 1 and lane.probing and m.lane_cities(m.main) == ["krasnodar", "moskva"]
    assert lane.last_block == float("-inf")


def test_repeated_proxy_downs_of_a_lane_back_off_to_half_a_minute_and_listings_reset_it(lanes, monkeypatch):
    m = lanes.m
    monkeypatch.setattr(settings, "proxy_rotate_wait", 5)
    lane = second(lanes)
    card = Card(id="5", title="Наушники", price=500, url="https://www.avito.ru/krasnodar/audio/naushniki_5")

    async def listing(lane, region, rname):
        return [card]

    monkeypatch.setattr(m, "lane_cards", listing)

    async def leave(error):
        m.lane_blocked(lane, error)
        await spin()
        lane.away = False
        return m.ready_at[P2] - lanes.clock

    async def run():
        rests = [await leave(proxy_down()) for _ in range(6)]
        await m.cycle(pages=[1], light=True, lane=lane)
        after_listing = lane.downs, await leave(proxy_down())
        await leave(proxy_down())
        block = await leave(blocked())
        return rests, after_listing, block, lane.downs, await leave(proxy_down())

    rests, after_listing, block, downs, again = asyncio.run(run())
    assert rests == [15, 30, 30, 30, 30, 30] and mon.LANE_DOWN_MAX_SEC == 30
    assert after_listing == (0, mon.LANE_DOWN_SEC) and block == 5 and downs == 0 and again == mon.LANE_DOWN_SEC


def test_returning_lane_keeps_the_other_lane_on_all_cities_until_its_own_first_listing(lanes, monkeypatch, caplog):
    m = lanes.m
    monkeypatch.setattr(settings, "proxy_rotate_wait", 5)
    lane = second(lanes)
    cities(lanes, "moskva")
    monkeypatch.setattr(ui, "monitor", m, raising=False)
    monkeypatch.setattr(ui, "store", m.store, raising=False)
    monkeypatch.setattr(ui, "channels", lambda: [1], raising=False)
    card = Card(id="5", title="Наушники", price=500, url="https://www.avito.ru/moskva/audio/naushniki_5")
    answers = [[], [card]]

    async def listing(lane, region, rname):
        return answers.pop(0)

    monkeypatch.setattr(m, "lane_cards", listing)

    async def run():
        m.lane_blocked(lane, proxy_down())
        await spin()
        assert m.lane_cities(m.main) == ["krasnodar", "moskva"] and m.lane_cities(lane) == []
        lanes.clock = m.ready_at[P2]
        await m.rejoin(lane)
        probing = m.lane_cities(m.main), m.lane_cities(lane), ui.status_text()
        await m.cycle(pages=[1], light=True, lane=lane)
        empty = lane.probing, m.lane_cities(m.main)
        await m.cycle(pages=[1], light=True, lane=lane)
        return probing, empty

    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        (main, own, text), empty = asyncio.run(run())
    assert main == ["krasnodar", "moskva"] and own == ["moskva"]
    assert "🛣 Линия 2: http://lte.example:9002 · Москва · проверок ещё не было · проверяет связь после смены IP" in text
    assert empty == (True, ["krasnodar", "moskva"])
    assert not lane.probing and m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
    assert "Линия 2: прокси http://lte.example:9002 снова готов — свои города заберу после первого списка" in [
        r.getMessage() for r in caplog.records]


def test_both_lanes_coming_back_split_the_cities_at_once(lanes):
    m = lanes.m
    lane = second(lanes)
    cities(lanes, "moskva")
    m.main.probing = lane.probing = True
    assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
    m.main.away = True
    assert m.lane_cities(lane) == ["krasnodar", "moskva"] and m.lane_cities(m.main) == []


def test_lane_comes_back_on_its_old_ip_when_the_ip_change_fails_after_a_proxy_down(lanes, monkeypatch, caplog):
    m, links = lanes.m, lanes.links
    monkeypatch.setattr(mon, "OWN_TRIES", 1)
    links.fail = {L2}
    lane = second(lanes)

    async def run():
        m.lane_blocked(lane, proxy_down())
        await spin()
        down = m.ready_at[P2] - lanes.clock
        lane.away = False
        m.lane_blocked(lane, blocked())
        await spin()
        return down, m.ready_at[P2] - lanes.clock

    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        down, block = asyncio.run(run())
    assert down == mon.LANE_DOWN_SEC and block == mon.OWN_RETRY_SEC and links.calls == [L2, L2]
    lines = [r.getMessage() for r in caplog.records if "без новой IP" in r.getMessage()]
    assert lines == ["Прокси http://lte.example:9002 без новой IP — линия вернётся на прежнюю IP",
                     "Прокси http://lte.example:9002 без новой IP — не беру его 10 мин"]


def test_captcha_on_lane_two_is_a_block_and_never_reaches_admins(lanes, monkeypatch):
    m, links = lanes.m, lanes.links
    monkeypatch.setattr(settings, "captcha_relay", True)
    monkeypatch.setattr(settings, "admin_ids", {OWNER})
    lane = second(lanes)
    lane.fresh = True
    lanes.two.blocked = blocked()
    asked = []

    async def ask(*args, **kwargs):
        asked.append(args)
        return True

    monkeypatch.setattr(m, "solve_by_admin", ask)
    monkeypatch.setattr(m.captcha, "ask", ask)

    async def run():
        links.gate = asyncio.Event()
        task = asyncio.create_task(m.run_lane(lane))
        await spin()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert lanes.two.fetched and lane.away and links.calls == [L2] and m.status["blocks"] == 1
    assert not asked and lanes.bot.sent == [] and not m.status.get("captcha_wait") and not m.main.away


def test_block_in_lane_one_hands_its_cities_to_lane_two_and_takes_them_back(lanes):
    m, links = lanes.m, lanes.links
    lane = second(lanes)
    cities(lanes, "moskva")
    scanner = PriceDrops(m, m.feed)

    async def run():
        await m.on_blocked(blocked())
        assert m.main.away and scanner.busy() and m.lane_cities(lane) == ["krasnodar", "moskva"]
        assert m.lane_cities(m.main) == []
        await spin()
        assert links.calls == [L1] and m.ready_at[P1] == lanes.clock + 15
        await m.main_back()
        lanes.clock += settings.block_slowdown_min * 60
        assert not scanner.busy()
        await m.on_blocked(mon.ProxyDown("прокси не отвечает: net::ERR_TUNNEL_CONNECTION_FAILED"))
        await spin()
        assert m.main.away and m.ready_at[P1] == lanes.clock + mon.LANE_DOWN_SEC
        await m.main_back()

    asyncio.run(run())
    assert lanes.slept[:15] == [mon.LANE_IDLE_SEC] * 15 and lanes.slept[15:] == [mon.LANE_IDLE_SEC] * mon.LANE_DOWN_SEC
    assert not m.main.away and m.main.probing
    assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["krasnodar", "moskva"]
    assert lanes.one.switches == [] and lanes.one.restarts == 2 and lanes.one.sessions == 1
    assert links.calls == [L1, L1] and lanes.bot.sent == [] and not lanes.two.restarts


def test_when_both_lanes_are_blocked_lane_one_runs_the_old_fallback(lanes, monkeypatch):
    m, links = lanes.m, lanes.links
    lane = second(lanes)
    cities(lanes, "moskva")
    monkeypatch.setattr(settings, "captcha_relay", True)
    asked = []

    async def solve():
        asked.append(m.avito.proxy)
        return True

    monkeypatch.setattr(m, "solve_by_admin", solve)

    async def run():
        m.lane_blocked(lane, blocked())
        await spin()
        assert links.calls == [L2] and m.lane_cities(m.main) == ["krasnodar", "moskva"]
        links.fail = {L1}
        await m.on_blocked(blocked())

    asyncio.run(run())
    assert links.calls == [L2, L1, L1] and asked == [P1] and m.spare(P1) is None
    assert not m.main.away and lanes.one.proxy == P1 and lanes.one.switches == []


def test_lane_one_stops_waiting_for_its_ip_when_lane_two_is_blocked_too(lanes):
    m, links = lanes.m, lanes.links
    lane = second(lanes)
    cities(lanes, "moskva")

    async def run():
        links.gate = asyncio.Event()
        await m.on_blocked(blocked())
        await spin()
        assert m.main.away and links.calls == [L1] and m.lane_cities(lane) == ["krasnodar", "moskva"]
        waiting = asyncio.create_task(m.main_back())
        await spin()
        assert not waiting.done()
        m.lane_blocked(lane, blocked())
        await asyncio.wait_for(waiting, 5)
        await spin()
        assert m.renewing[P1].cancelled() and not m.renewing[P2].done()

    asyncio.run(run())
    assert not m.main.away and lane.away and m.lane_cities(m.main) == ["krasnodar", "moskva"]
    assert lanes.one.restarts == 1 and lanes.one.sessions == 1 and lanes.one.switches == []


def test_a_crash_of_lane_two_does_not_stop_lane_one(lanes, monkeypatch, caplog):
    m = lanes.m
    lane = second(lanes, started=False)
    lanes.two.fail_starts = 3
    cities(lanes, "moskva")
    polled = []

    async def page_cards(region, rname, page, light, quiet=False):
        polled.append(region)
        return []

    async def lane_cards(lane, region, rname):
        polled.append(f"2:{region}")
        lane.polled = lanes.clock
        await REAL_SLEEP(0)
        return []

    monkeypatch.setattr(m, "page_cards", page_cards)
    monkeypatch.setattr(m, "lane_cards", lane_cards)

    async def run():
        task = asyncio.create_task(m.keep_lane(lane))
        await REAL_SLEEP(0)
        assert lane.broken and m.lane_cities(m.main) == ["krasnodar", "moskva"] and m.lane_cities(lane) == []
        await m.cycle(pages=[1], light=True)
        await m.cycle(pages=[1], light=True)
        assert polled == ["krasnodar", "moskva"]
        await spin(100)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        asyncio.run(run())
    assert [s for s in lanes.slept if s >= mon.LANE_RESTART_SEC[0]] == [30, 60, 120]
    assert lanes.two.starts == 4 and lanes.two.closed == 3 and lane.started and not lane.broken and lane.crashes == 0
    assert sum("Линия 2 остановилась" in r.getMessage() for r in caplog.records) == 1
    assert any(r.getMessage() == "Линия 2 снова работает" for r in caplog.records)
    assert "2:moskva" in polled and m.lane_cities(m.main) == ["krasnodar"]


def test_lane_two_starts_lazily_with_its_own_profile_and_closes_on_shutdown(lanes, monkeypatch):
    m = lanes.m
    made = []

    def browser(proxy):
        made.append(proxy)
        return Browser(proxy)

    async def quiet(lane, region, rname):
        lane.polled = lanes.clock
        await REAL_SLEEP(0)
        return []

    monkeypatch.setattr(m, "lane_browser", browser)
    monkeypatch.setattr(m, "lane_cards", quiet)
    m.store.set_state("paused", "1")

    async def run():
        m.start_lanes()
        lane, task = m.lanes[1], m.lanes[1].task
        await spin()
        assert made == [P2] and lane.avito.starts == 0 and not lane.started
        m.store.set_state("paused", "0")
        await spin()
        m.start_lanes()
        assert lane.avito.starts == 1 and lane.started and lane.task is task and len(m.lanes) == 2
        await m.close_lanes()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        return lane

    lane = asyncio.run(run())
    assert lane.avito.closed == 1 and not lane.started
    real = mon.Monitor.lane_browser(P2)
    assert isinstance(real, Avito) and real.proxy == P2 and real.profile == mon.LANE_PROFILE == "browser2"
    assert Avito().profile == "browser" and Avito().proxy == P1
    launched = []

    class Chromium:
        async def launch_persistent_context(self, path, **kwargs):
            launched.append((path, kwargs["proxy"]["server"]))

    pw = SimpleNamespace(chromium=Chromium())
    asyncio.run(launch_context(pw, P2, False, "browser2"))
    asyncio.run(launch_context(pw, P1, False))
    assert launched == [(str(ROOT / "data" / "browser2"), "http://lte.example:9002"),
                        (str(ROOT / "data" / "browser"), "http://lte.example:9001")]


def test_lane_two_opens_the_search_page_first_then_reads_the_json_list(lanes):
    m = lanes.m
    lane = second(lanes)
    lane.fresh = True
    m.city_ids["stavropol"] = 123
    lanes.two.html = (FIX / "search_stavropol.html").read_text(encoding="utf-8")
    lanes.two.data = json.loads((FIX / "catalog_krasnodar.json").read_text(encoding="utf-8"))

    async def run():
        return [len(await m.lane_cards(lane, "stavropol", "Ставрополь")) for _ in range(2)]

    page, listing = asyncio.run(run())
    assert page > 0 and listing == 3 and len(lanes.two.fetched) == 1 and len(lanes.two.lists) == 1
    assert "locationId=123" in lanes.two.lists[0] and not lane.fresh and lane.polled == lanes.clock and m.polls == 0
    lanes.two.data, lanes.two.html = {"catalog": {"items": []}}, ""
    asyncio.run(run())
    asyncio.run(m.lane_cards(lane, "stavropol", "Ставрополь"))
    assert lane.empty == {"stavropol": 1} and m.empty_pages == {} and lane.list_failures == 0


def test_status_shows_each_lane_with_a_masked_proxy_its_cities_and_state(lanes, monkeypatch):
    m, links = lanes.m, lanes.links
    lane = second(lanes)
    cities(lanes, "moskva")
    monkeypatch.setattr(ui, "monitor", m, raising=False)
    monkeypatch.setattr(ui, "store", m.store, raising=False)
    monkeypatch.setattr(ui, "channels", lambda: [1], raising=False)
    m.main.checked = datetime.now()
    text = ui.status_text()
    assert "🌐 Соединение: 2 линии параллельно" in text
    assert re.search(r"🛣 Линия 1: http://lte\.example:9001 · Краснодар · проверка \d с назад · работает", text)
    assert "🛣 Линия 2: http://lte.example:9002 · Москва · проверок ещё не было · работает" in text

    async def block():
        links.gate = asyncio.Event()
        m.lane_blocked(lane, blocked())
        await spin()
        return ui.status_text()

    text = asyncio.run(block())
    assert re.search(r"🛣 Линия 1: http://lte\.example:9001 · Краснодар, Москва · проверка \d с назад · работает", text)
    assert "🛣 Линия 2: http://lte.example:9002 · без городов · проверок ещё не было · блок, меняет IP (ещё ~75 с)" in text
    for secret in ("secret1", "secret2", "key1", "key2", "u1:", "u2:", "changeip"):
        assert secret not in text, secret
    group = ui.status_text(False)
    assert "Линия" not in group and "lte.example" not in group and "Соединение" not in group
    lane.away, lane.broken = False, True
    assert "🛣 Линия 2: http://lte.example:9002 · без городов · проверок ещё не было · сбой, перезапуск" in ui.status_text()


def test_second_lane_does_not_hide_a_stuck_first_lane_from_the_watchdog(lanes):
    lane = second(lanes)
    lanes.m.status["last_check"] = None
    lanes.m.note_checked(lane)
    assert lane.checked and lanes.m.status["last_check"] is None
    lanes.m.main.away = True
    lanes.m.note_checked(lane)
    assert lanes.m.status["last_check"] == lane.checked
    lanes.m.main.away = False
    lanes.m.note_checked()
    assert lanes.m.status["last_check"] == lanes.m.main.checked
