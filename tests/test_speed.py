import asyncio
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot.avito as av
import bot.monitor as mon
import bot.watchdog as wd
from bot.config import settings
from bot.parser import Card
from test_json_pacing import ITEM, _monitor, _search_html
from test_lanes import Browser, Stop, cities, lanes, second  # noqa: F401

FIX = Path(__file__).parent / "fixtures"
HEAD = "<!DOCTYPE html><html lang='ru'><head><title>Авито — Объявления на сайте Авито</title></head></html>"
FULL = '<html><head><title>iPhone</title></head><body><div data-marker="item" data-item-id="1"></div></body></html>'
PLAIN = "Авито — Объявления на сайте Авито"


def note(state, lane, *keys):
    for key in keys:
        state.m.note_list(key, lane)


def picks(state, lane, times=1):
    return [state.m.search_cities(True, lane)[0][0] for _ in range(times)]


def two(state):
    lane = second(state)
    cities(state, "moskva")
    assert state.m.lane_cities(state.m.main) == ["krasnodar"] and state.m.lane_cities(lane) == ["moskva"]
    return state.m, lane


@pytest.fixture(autouse=True)
def fast_return_on(monkeypatch):
    monkeypatch.setattr(settings, "fast_return", True)


def test_city_left_without_a_list_is_picked_up_by_the_other_lane(lanes, caplog):
    m, lane = two(lanes)
    note(lanes, m.main, "krasnodar")
    note(lanes, lane, "moskva")
    lanes.clock += settings.cover_sec
    assert settings.cover_sec == 12 and picks(lanes, lane) == ["moskva"] and m.count("cover") == 0
    note(lanes, lane, "moskva")
    lanes.clock += 1
    with caplog.at_level(logging.DEBUG, logger="bot.monitor"):
        assert picks(lanes, lane, 2) == ["krasnodar", "moskva"]
    assert m.count("cover") == 1 and lane.cover == {"krasnodar"}
    assert [r.getMessage() for r in caplog.records if "подхватила" in r.getMessage()] == [
        "Линия 2: подхватила Краснодар — список не обновлялся 13 с"]
    assert all(r.levelno == logging.DEBUG for r in caplog.records if "подхватила" in r.getMessage())
    assert m.lane_cities(lane) == ["moskva"] and m.lane_cities(m.main) == ["krasnodar"]


def test_pick_up_ends_as_soon_as_the_owner_lists_its_city_again(lanes):
    m = lanes.m
    lane = second(lanes)
    cities(lanes, "moskva")
    note(lanes, m.main, "krasnodar")
    lanes.clock += 13
    note(lanes, lane, "moskva")
    assert picks(lanes, lane) == ["krasnodar"] and lane.cover == {"krasnodar"} and m.count("cover") == 1
    note(lanes, lane, "krasnodar")
    assert lane.cover == {"krasnodar"} and m.listed["krasnodar"] == (lanes.clock, 2)
    lanes.clock += 13
    note(lanes, lane, "moskva")
    assert picks(lanes, lane) == ["krasnodar"] and m.count("cover") == 1
    note(lanes, m.main, "krasnodar")
    assert lane.cover == set() and m.listed["krasnodar"] == (lanes.clock, 1)
    lanes.clock += 5
    assert picks(lanes, lane, 3) == ["moskva"] * 3 and m.count("cover") == 1
    lanes.clock += 9
    note(lanes, lane, "moskva")
    assert picks(lanes, lane) == ["krasnodar"] and m.count("cover") == 2


def test_helper_waits_while_the_owner_has_just_started_on_the_city(lanes):
    m, lane = two(lanes)
    note(lanes, m.main, "krasnodar")
    lanes.clock += 13
    note(lanes, lane, "moskva")
    assert picks(lanes, m.main) == ["krasnodar"]
    assert picks(lanes, lane, 2) == ["moskva", "moskva"]
    lanes.clock += mon.COVER_GRACE_SEC + 0.5
    assert picks(lanes, lane) == ["krasnodar"]


def test_city_that_fails_for_the_helper_too_is_retried_once_per_threshold(lanes):
    m, lane = two(lanes)
    note(lanes, m.main, "krasnodar")
    lanes.clock += 13
    note(lanes, lane, "moskva")
    assert picks(lanes, lane, 3) == ["krasnodar", "moskva", "moskva"]
    lanes.clock += settings.cover_sec
    assert picks(lanes, lane) == ["moskva"]
    lanes.clock += 1
    assert picks(lanes, lane, 2) == ["krasnodar", "moskva"]
    assert m.count("cover") == 1


def test_lane_that_takes_all_cities_starts_with_the_one_longest_without_a_list(lanes):
    m, lane = two(lanes)
    note(lanes, m.main, "krasnodar")
    lanes.clock += 4
    note(lanes, lane, "moskva")
    m.main.away = True
    lanes.clock += 2
    assert m.lane_cities(lane) == ["krasnodar", "moskva"]
    assert picks(lanes, lane, 3) == ["krasnodar", "moskva", "krasnodar"]
    assert m.count("cover") == 0 and lane.cover == set()


def test_cover_sec_zero_brings_back_the_plain_turns(lanes, monkeypatch):
    m, lane = two(lanes)
    monkeypatch.setattr(settings, "cover_sec", 0)
    lanes.clock += 100
    assert picks(lanes, lane, 3) == ["moskva"] * 3
    assert picks(lanes, m.main, 3) == ["krasnodar"] * 3
    m.main.away = True
    assert picks(lanes, lane, 4) == ["moskva", "krasnodar", "moskva", "krasnodar"]
    assert not getattr(lane, "tried", None) and not getattr(m, "listed", None)


def test_broken_choice_falls_back_to_plain_turns_and_is_logged(lanes, monkeypatch, caplog):
    m, lane = two(lanes)

    def broken(lane, own):
        raise KeyError("нет города")

    monkeypatch.setattr(m, "next_city", broken)
    with caplog.at_level(logging.ERROR, logger="bot.monitor"):
        assert picks(lanes, m.main, 3) == ["krasnodar"] * 3
    errors = [r for r in caplog.records if "Выбор города по давности списка не сработал" in r.getMessage()]
    assert len(errors) == 3 and all(r.exc_info for r in errors)


def test_city_that_left_the_scan_is_forgotten(lanes):
    m, lane = lanes.m, second(lanes)
    cities(lanes, "moskva")
    note(lanes, m.main, "stavropol")
    picks(lanes, lane)
    assert "stavropol" not in m.listed and set(m.listed) == {"krasnodar", "moskva"}


def test_stuck_first_lane_gets_its_cities_from_lane_two_at_the_same_number_of_requests(lanes, monkeypatch):
    m, lane = two(lanes)
    polled, first = [], []

    def found(region):
        return [Card(id=region, title="Наушники", price=500, url=f"https://www.avito.ru/{region}/audio/naushniki_1")]

    async def listing(lane, region, rname):
        polled.append((lanes.clock - 1000, region))
        return found(region)

    async def page(region, rname, page, light, quiet=False):
        first.append(region)
        return found(region)

    monkeypatch.setattr(m, "lane_cards", listing)
    monkeypatch.setattr(m, "page_cards", page)

    async def run():
        await m.cycle(pages=[1], light=True)
        await m.cycle(pages=[1], light=True)
        for _ in range(10):
            await m.cycle(pages=[1], light=True, lane=lane)
            lanes.clock += 3

    asyncio.run(run())
    assert first == ["krasnodar", "krasnodar"]
    assert polled == [(0, "moskva"), (3, "moskva"), (6, "moskva"), (9, "moskva"), (12, "moskva"), (15, "krasnodar"),
                      (18, "moskva"), (21, "moskva"), (24, "moskva"), (27, "moskva")]
    assert m.count("check") == 12 and m.listed["krasnodar"] == (1015, 2) and m.gaps["krasnodar"] == 15


def test_five_minute_line_shows_pick_ups_and_the_longest_wait_for_a_list(lanes, caplog):
    m = lanes.m
    lane = second(lanes)
    cities(lanes, "moskva")
    assert m.scan_cities() == ["krasnodar", "moskva"]
    dog = wd.Watchdog(m, m.store)
    with caplog.at_level(logging.INFO, logger="bot.watchdog"):
        dog.report_lag()
        note(lanes, m.main, "krasnodar")
        note(lanes, lane, "moskva")
        lanes.clock += 40
        note(lanes, m.main, "krasnodar")
        m.note("cover")
        lanes.clock += 5
        dog.report_lag()
        lanes.clock += 2
        dog.report_lag()
    lines = [r.getMessage() for r in caplog.records if r.name == "bot.watchdog"]
    assert lines == [
        "За 5 мин: проверок 0, блоков 0, постов 0, ведущей нет, города поровну, запросов списка: линия 1 — 0, линия 2 — 0; "
        "отказов JSON / блоков: линия 1 — 0/0, линия 2 — 0/0; медленных страниц без смены IP / настоящих обрывов: линия 1 — 0/0, линия 2 — 0/0; задержка цикла событий 0.000 с",
        "За 5 мин: проверок 0, блоков 0, постов 0, подхватов 1, без списка до: Краснодар 40 с, Москва 45 с; ведущей нет, города поровну, запросов списка: линия 1 — 0, линия 2 — 0; "
        "отказов JSON / блоков: линия 1 — 0/0, линия 2 — 0/0; медленных страниц без смены IP / настоящих обрывов: линия 1 — 0/0, линия 2 — 0/0; задержка цикла событий 0.000 с",
        "За 5 мин: проверок 0, блоков 0, постов 0, подхватов 1, без списка до: Краснодар 7 с, Москва 47 с; ведущей нет, города поровну, запросов списка: линия 1 — 0, линия 2 — 0; "
        "отказов JSON / блоков: линия 1 — 0/0, линия 2 — 0/0; медленных страниц без смены IP / настоящих обрывов: линия 1 — 0/0, линия 2 — 0/0; задержка цикла событий 0.000 с"]


def test_broken_gap_summary_does_not_stop_the_watchdog_line(lanes, caplog):
    m = lanes.m

    def broken():
        raise RuntimeError("сводка сломана")

    m.gaps_note = broken
    with caplog.at_level(logging.INFO, logger="bot.watchdog"):
        wd.Watchdog(m, m.store).report_lag()
    records = [r for r in caplog.records if r.name == "bot.watchdog"]
    assert [r.getMessage() for r in records] == ["Сторож: сводка по спискам городов не посчитана",
                                                 "За 5 мин: проверок 0, блоков 0, постов 0, медленных страниц без смены IP / настоящих обрывов: линия 1 — 0/0; задержка цикла событий 0.000 с"]
    assert records[0].exc_info and records[0].levelno == logging.ERROR


def test_pause_forgets_list_times_so_it_is_not_reported_as_a_gap(lanes, monkeypatch):
    m, lane = two(lanes)
    note(lanes, m.main, "krasnodar", "moskva")
    note(lanes, lane, "stavropol")
    lane.cover.add("krasnodar")

    async def ip_info(proxy=None):
        return "RU"

    async def exit_ip(proxy=None):
        return "1.1.1.1"

    async def sleep(sec):
        if sec == 30:
            raise Stop
        lanes.clock += sec

    monkeypatch.setattr(mon, "direct_ip_info", ip_info)
    monkeypatch.setattr(mon, "exit_ip", exit_ip)
    monkeypatch.setattr(mon.asyncio, "sleep", sleep)
    m.drops = SimpleNamespace(done=lambda: False)
    m.store.set_state("paused", "1")
    with pytest.raises(Stop):
        asyncio.run(m.run())
    assert m.listed == {} and lane.cover == set() and m.gaps_note() == ""
    m.store.set_state("paused", "0")
    lanes.clock += 900
    assert picks(lanes, lane) == ["moskva"] and m.listed["krasnodar"] == (lanes.clock, 0)
    note(lanes, m.main, "krasnodar")
    assert m.gaps == {"krasnodar": 0}


class Tab:
    proxy = None

    def __init__(self):
        self.site, self.calls = False, []

    def on_site(self):
        return self.site

    def json_paused(self):
        return False

    async def catalog(self, path):
        self.calls.append("json")
        return {"catalog": {"items": [ITEM]}} if self.site else None

    async def fetch(self, url, aux=False):
        self.calls.append("html")
        self.site = True
        return _search_html(None)


def test_first_lane_opens_the_page_at_once_when_its_search_tab_is_not_on_avito(tmp_path, monkeypatch, caplog):
    avito = Tab()
    m = _monitor(tmp_path, monkeypatch, avito)
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        first = asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True))
        again = asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True))
    assert len(first) == 2 and len(again) == 1 and avito.calls == ["html", "json"] and m.list_failures == 0
    assert not any("не отдал список" in r.getMessage() for r in caplog.records) and m.count("html") == 1


def test_fast_return_off_keeps_three_json_tries_before_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "fast_return", False)
    avito = Tab()
    m = _monitor(tmp_path, monkeypatch, avito)

    async def run():
        return [len(await m.page_cards("krasnodar", "Краснодар", 1, True)) for _ in range(3)]

    assert asyncio.run(run()) == [0, 0, 2] and avito.calls == ["json", "json", "json", "html"]


class LaneTab(Browser):
    site = False

    def on_site(self):
        return self.site

    async def fetch(self, url, aux=False):
        self.site = True
        return await super().fetch(url, aux)


def test_lane_two_opens_the_page_when_its_browser_restarted_behind_its_back(lanes, monkeypatch):
    m = lanes.m
    lane = second(lanes)
    lane.avito = lanes.two = LaneTab(lanes.two.proxy)
    m.city_ids["stavropol"] = 123
    lanes.two.html = (FIX / "search_stavropol.html").read_text(encoding="utf-8")
    lanes.two.data = json.loads((FIX / "catalog_krasnodar.json").read_text(encoding="utf-8"))

    async def run():
        return [len(await m.lane_cards(lane, "stavropol", "Ставрополь")) for _ in range(2)]

    page, listing = asyncio.run(run())
    assert not lane.fresh and page > 0 and listing == 3
    assert len(lanes.two.fetched) == 1 and len(lanes.two.lists) == 1 and lane.list_failures == 0
    lanes.two.site = False
    monkeypatch.setattr(settings, "fast_return", False)
    asyncio.run(m.lane_cards(lane, "stavropol", "Ставрополь"))
    assert len(lanes.two.fetched) == 1 and len(lanes.two.lists) == 2


class Page:
    def __init__(self, url):
        self.url = url


def test_search_tab_counts_as_on_avito_only_when_the_polled_page_is_there():
    blank, site = Page("about:blank"), Page("https://www.avito.ru/krasnodar/telefony")
    a = av.Avito()
    assert not a.on_site()
    a._ctx = SimpleNamespace(pages=[blank])
    assert not a.on_site()
    a._ctx = SimpleNamespace(pages=[site, blank])
    assert a.on_site()
    a._main = blank
    assert not a.on_site()
    a._main, a._kept = None, {site}
    assert not a.on_site()
    a._kept = {blank}
    a._ctx = SimpleNamespace(pages=[blank, site])
    assert a.on_site()
    a._main = Page("about:blank")
    assert a.on_site()
    a._ctx = None
    assert not a.on_site()


class Loading:
    url = "https://www.avito.ru/moskva"

    def __init__(self, ready_after: int | None, title: str = PLAIN):
        self.mouse = SimpleNamespace(move=self._noop, wheel=self._noop)
        self.ready_after, self.name, self.gotos, self.waits = ready_after, title, [], []

    async def _noop(self, *a, **k):
        pass

    async def goto(self, url, **k):
        self.gotos.append(url)

    async def wait_for_selector(self, selector, timeout=None, **k):
        self.waits.append(timeout)

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        return FULL if self.ready_after is not None and len(self.waits) > self.ready_after else HEAD

    async def title(self):
        return self.name


def loading(page):
    a = av.Avito()
    a._ctx = SimpleNamespace(pages=[page])
    return a


@pytest.fixture
def still(monkeypatch):
    async def sleep(sec):
        pass

    monkeypatch.setattr(av.asyncio, "sleep", sleep)


def test_search_page_caught_half_loaded_is_waited_for_not_loaded_again(still, caplog):
    page = Loading(ready_after=1)
    url = av.search_url("moskva", private=False)
    with caplog.at_level(logging.INFO, logger="bot.avito"):
        html = asyncio.run(loading(page).fetch(url))
    assert html == FULL and page.gotos == [url]
    assert page.waits == [15000, av.SETTLE_TIMEOUT] and av.SETTLE_TIMEOUT == 10000
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Страница списка")]
    assert len(lines) == 1 and re.fullmatch(
        r"Страница списка пришла без объявлений — ждал её \d\.\d с, не загружая заново: объявления появились", lines[0])


def test_search_page_that_never_shows_listings_is_returned_after_one_extra_wait(still, caplog):
    page = Loading(ready_after=None)
    with caplog.at_level(logging.INFO, logger="bot.avito"):
        html = asyncio.run(loading(page).fetch(av.search_url("moskva", 2, private=False)))
    assert html == HEAD and len(page.gotos) == 1 and page.waits == [15000, av.SETTLE_TIMEOUT]
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Страница списка")]
    assert len(lines) == 1 and lines[0].endswith("объявлений так и нет")


class Checked(Loading):
    def __init__(self):
        super().__init__(ready_after=1)
        self.asked = 0

    def checking(self) -> bool:
        return self.asked <= 2

    async def title(self):
        if len(self.waits) < 2:
            return PLAIN
        self.asked += 1
        return "Доступ ограничен: проверка безопасности" if self.checking() else "iPhone"

    async def content(self):
        if len(self.waits) < 2:
            return HEAD
        return "<html><body><div class='firewall__container'>Подождите</div></body></html>" if self.checking() else FULL


def test_security_check_shown_after_the_wait_is_waited_out_too(still):
    page = Checked()
    assert asyncio.run(loading(page).fetch(av.search_url("moskva", private=False))) == FULL
    assert len(page.gotos) == 1 and page.waits == [15000, av.SETTLE_TIMEOUT, av.CHECK_READY_TIMEOUT]


def test_loaded_blocked_and_other_pages_are_not_waited_for_twice(still, monkeypatch):
    done = Loading(ready_after=0)
    assert asyncio.run(loading(done).fetch(av.search_url("moskva", private=False))) == FULL and done.waits == [15000]
    block = Loading(ready_after=None, title="Доступ ограничен: проблема с IP")
    with pytest.raises(av.Blocked):
        asyncio.run(loading(block).fetch(av.search_url("moskva", private=False)))
    assert block.waits == [15000]
    other = Loading(ready_after=None)
    assert asyncio.run(loading(other).fetch(av.EVAL_PAGE)) == HEAD and other.waits == [15000]
    monkeypatch.setattr(settings, "fast_return", False)
    old = Loading(ready_after=1)
    assert asyncio.run(loading(old).fetch(av.search_url("moskva", private=False))) == HEAD and old.waits == [15000]


def test_single_and_double_quoted_listing_marks_both_count():
    assert av.ITEM_MARK.search('<div data-marker="item">') and av.ITEM_MARK.search("<div data-marker='item'>")
    assert not av.ITEM_MARK.search('<div data-marker="item-title">') and not av.ITEM_MARK.search(HEAD)
