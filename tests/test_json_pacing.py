import asyncio
import json
import time
from types import SimpleNamespace

import pytest

import bot.avito as av
import bot.monitor as mon
from bot.config import settings
from bot.db import Store
from bot.parser import is_blocked, is_security_check, parse_search

ITEM = {"id": 8562940404, "type": "item", "urlPath": "/moskva/telefony/iphone_15_pro_8562940404", "title": "iPhone 15 Pro",
        "priceDetailed": {"value": 70000}, "sortTimeStamp": 1794702966000}


class JsonPage:
    url = "https://www.avito.ru/krasnodar/telefony"

    def __init__(self, *statuses):
        self.statuses, self.calls = list(statuses), 0

    async def evaluate(self, script, arg=None):
        self.calls += 1
        status = self.statuses.pop(0) if self.statuses else 200
        if status != 200:
            return {"status": status}
        return {"status": 200, "data": {"catalog": {"items": [ITEM]}}}


def _avito(page):
    a = av.Avito()
    a._ctx = SimpleNamespace(pages=[page])
    return a


@pytest.fixture
def slept(monkeypatch):
    waits = []

    async def fake_sleep(sec):
        waits.append(sec)

    monkeypatch.setattr(av.asyncio, "sleep", fake_sleep)
    return waits


def test_json_requests_keep_a_gap_of_about_three_seconds(slept):
    a = _avito(JsonPage())
    assert asyncio.run(a.catalog("/web/1/js/items?a=1"))
    assert max(slept) == 0.0 and av.JSON_GAP[0] - 0.1 <= a.json_wait() <= av.JSON_GAP[1]
    assert asyncio.run(a.catalog("/web/1/js/items?a=2"))
    assert max(slept) >= av.JSON_GAP[0] - 0.1 and not a.json_paused()


def test_json_step_is_a_setting_but_never_below_two_seconds(slept, monkeypatch):
    monkeypatch.setattr(settings, "json_gap_sec", 2.0)
    a = _avito(JsonPage())
    assert asyncio.run(a.catalog("/web/1/js/items?a=1"))
    assert 1.7 <= a.json_wait() <= 2.0
    monkeypatch.setattr(settings, "json_gap_sec", 0.5)
    assert av.json_gap() == (1.8, 2.0)
    monkeypatch.setattr(settings, "json_gap_sec", 3.0)
    assert av.json_gap() == pytest.approx(av.JSON_GAP)


def test_refused_json_pauses_the_session_for_fifteen_seconds(slept):
    page = JsonPage(403)
    a = _avito(page)
    assert asyncio.run(a.catalog("/web/1/js/items?a=1")) is None
    assert a.json_paused() and av.JSON_COOLDOWN - 1 <= a.json_wait() <= av.JSON_COOLDOWN
    slept.clear()
    assert asyncio.run(a.catalog("/web/1/js/items?a=2"))
    assert slept and slept[0] >= av.JSON_COOLDOWN - 1 and page.calls == 2


def test_too_many_requests_pauses_json_too(slept):
    a = _avito(JsonPage(429))
    assert asyncio.run(a.catalog("/web/1/js/items?a=1")) is None and a.json_paused()


def test_server_error_does_not_pause_json(slept):
    a = _avito(JsonPage(502))
    with pytest.raises(av.Unavailable):
        asyncio.run(a.catalog("/web/1/js/items?a=1"))
    assert not a.json_paused()


class CheckPage:
    url = "https://www.avito.ru/krasnodar"

    def __init__(self, passes_after: int | None, then: str = "iPhone"):
        self.mouse = SimpleNamespace(move=self._noop, wheel=self._noop)
        self.passes_after, self.then, self.titles = passes_after, then, 0

    async def _noop(self, *a, **k):
        pass

    async def goto(self, url, **k):
        pass

    async def wait_for_selector(self, *a, **k):
        pass

    async def wait_for_timeout(self, ms):
        pass

    def checking(self) -> bool:
        return self.passes_after is None or self.titles <= self.passes_after

    async def title(self):
        self.titles += 1
        return "Доступ ограничен: проверка безопасности" if self.checking() else self.then

    async def content(self):
        if self.checking():
            return "<html><body><div class='firewall__container'>Подождите</div></body></html>"
        return "<html><body><div data-marker='item'></div></body></html>"


def test_security_check_page_is_waited_out_instead_of_counted_as_a_block(slept):
    page = CheckPage(passes_after=3)
    a = _avito(page)
    html = asyncio.run(a.fetch("https://www.avito.ru/krasnodar/telefony/x_1"))
    assert "data-marker='item'" in html and len(slept) >= 3


def test_security_check_that_never_passes_is_a_block(slept):
    a = _avito(CheckPage(passes_after=None))
    with pytest.raises(av.Blocked):
        asyncio.run(a.fetch("https://www.avito.ru/krasnodar/telefony/x_1"))
    assert slept.count(0.5) == av.POW_PASS_SEC * 2


def test_security_check_turning_into_an_ip_block_is_still_a_block(slept):
    a = _avito(CheckPage(passes_after=1, then="Доступ ограничен: проблема с IP"))
    with pytest.raises(av.Blocked):
        asyncio.run(a.fetch("https://www.avito.ru/krasnodar/telefony/x_1"))


def test_security_check_is_told_apart_from_an_ip_block():
    assert is_security_check("Доступ ограничен: проверка безопасности")
    assert not is_security_check("Доступ ограничен: проблема с IP") and not is_security_check("")
    assert is_blocked("Доступ ограничен: проверка безопасности")


def _search_html(state: str | None) -> str:
    script = f'<script type="mime/invalid" data-mfe-state="true">{state}</script>' if state is not None else ""
    return (f"<html><body>{script}<div data-marker='item' data-item-id='8562940404'>"
            "<a data-marker='item-title' href='/moskva/telefony/iphone_15_pro_8562940404'>iPhone 15 Pro, 256 ГБ</a>"
            "<meta itemprop='price' content='70000'><p data-marker='item-date'>1 минуту назад</p></div>"
            "<div data-marker='item' data-item-id='111'><a data-marker='item-title' href='/moskva/telefony/iphone_13_111'>"
            "iPhone 13</a></div></body></html>")


def test_full_page_takes_the_exact_publication_time_from_the_embedded_list():
    state = json.dumps({"loaderData": {"data": {"catalog": {"items": [ITEM, {"id": 111}, "junk", {"sortTimeStamp": 5}]}}}})
    cards = parse_search(_search_html(state))
    assert [c.id for c in cards] == ["8562940404", "111"]
    assert cards[0].published == ITEM["sortTimeStamp"] / 1000 and cards[1].published is None


@pytest.mark.parametrize("state", [None, "", "{bad json", "[]", '{"loaderData": null}',
                                   '{"loaderData": {"data": {"catalog": {"items": {"id": 1}}}}}'])
def test_full_page_without_a_usable_embedded_list_still_parses(state):
    cards = parse_search(_search_html(state))
    assert len(cards) == 2 and all(c.published is None for c in cards)


class Pausing:
    proxy = None

    def __init__(self, refuse: bool):
        self.refuse, self.paused, self.calls = refuse, False, []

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
        return ""


def _monitor(tmp_path, monkeypatch, avito):
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(mon, "is_night", lambda: False)
    m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), avito)

    async def location():
        return 1

    m.location_id = location
    return m


def test_refused_json_loads_the_full_page_at_once(tmp_path, monkeypatch):
    avito = Pausing(refuse=True)
    m = _monitor(tmp_path, monkeypatch, avito)
    asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True))
    assert avito.calls == ["json", "html", "html"] and m.list_failures == 0


def test_paused_json_skips_straight_to_the_page_and_drops_the_second_page(tmp_path, monkeypatch):
    avito = Pausing(refuse=False)
    avito.paused = True
    m = _monitor(tmp_path, monkeypatch, avito)
    asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True))
    assert avito.calls == ["html", "html"]
    avito.calls.clear()
    assert asyncio.run(m.page_cards("krasnodar", "Краснодар", 2, True)) == [] and avito.calls == []
    avito.paused = False
    assert len(asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True))) == 1 and avito.calls == ["json"]


def test_status_shows_the_real_json_rhythm(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "fast_json_sec", 1.2)
    monkeypatch.setattr(settings, "fast_turbo_sec", 30)
    m = _monitor(tmp_path, monkeypatch, Pausing(refuse=False))
    assert "1-я стр. раз в ~3 с (JSON)" in m.rhythm()
