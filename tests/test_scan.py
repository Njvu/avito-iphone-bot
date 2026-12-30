import asyncio
import json
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

import bot.scan as scan
from bot.avito import Blocked
from bot.scan import RussiaScan, city


ITEM = json.loads((Path(__file__).parent / "fixtures" / "catalog_krasnodar.json").read_text(encoding="utf-8"))[
    "catalog"]["items"][0]


class Avito:
    def __init__(self, responses, page_error=None):
        self.responses = iter(responses)
        self.paths = []
        self.fetched = []
        self.page_error = page_error

    async def catalog(self, path):
        self.paths.append(path)
        return next(self.responses)

    async def fetch(self, url):
        self.fetched.append(url)
        if self.page_error:
            raise self.page_error
        return ""


class Monitor:
    def __init__(self, responses, page_error=None):
        self.avito = Avito(responses, page_error)
        self.held_until = 0.0
        self.blocked = []

    async def on_blocked(self, e):
        self.blocked.append(e)


def item(card_id, town, published):
    card = deepcopy(ITEM)
    card.update(id=card_id, urlPath=f"/{town}/telefony/x_{card_id}", sortTimeStamp=int(published * 1000))
    return card


def catalog(*items):
    return {"catalog": {"items": list(items)}}


def test_city():
    assert city("https://www.avito.ru/moskva/telefony/x_123") == "moskva"
    assert city("https://www.avito.ru") == "?"


def test_baseline_new_cities_and_fresh_lags(monkeypatch):
    now = time.time()
    monkeypatch.setattr(scan, "time", SimpleNamespace(time=lambda: now))
    old = item(1, "krasnodar", now - 30)
    fresh = item(2, "moskva", now - 60)
    stale = item(3, "spb", now - 901)
    monitor = Monitor([catalog(old), catalog(old, fresh, stale)])
    test = RussiaScan(monitor, 1)

    async def run():
        assert await test.step(baseline=True)
        assert test.new == 0 and not test.cities and not test.lags
        assert await test.step(baseline=False)

    asyncio.run(run())
    assert test.new == 2
    assert test.cities == Counter({"moskva": 1, "spb": 1})
    assert test.lags == pytest.approx([now - int((now - 60) * 1000) / 1000])
    assert test.overflows == 0 and len(monitor.avito.paths) == 2


def test_overflow_fetches_second_page():
    now = time.time()
    old = item(1, "krasnodar", now - 30)
    first = item(2, "moskva", now - 20)
    second = item(3, "spb", now - 10)
    monitor = Monitor([catalog(old), catalog(first), catalog(first, second, old)])
    test = RussiaScan(monitor, 1)

    async def run():
        assert await test.step(baseline=True)
        assert await test.step(baseline=False)

    asyncio.run(run())
    assert [parse_qs(urlsplit(path).query)["p"] for path in monitor.avito.paths] == [["1"], ["1"], ["2"]]
    assert all("user=1" in path for path in monitor.avito.paths)
    assert test.overflows == 1 and test.second_page_new == 1
    assert test.new == 2 and test.cities == Counter({"moskva": 1, "spb": 1})


def test_run_reloads_page_and_stops_after_failures(monkeypatch):
    monitor = Monitor([None] * scan.MAX_FAILURES)
    test = RussiaScan(monitor, 1)
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(scan.asyncio, "sleep", sleep)
    text = asyncio.run(test.run())
    assert test.requests == test.failures == scan.MAX_FAILURES
    assert test.reloads == len(monitor.avito.fetched) == scan.MAX_FAILURES // scan.LIST_FAILURES_BEFORE_HTML
    assert all("/rossiya/" in url for url in monitor.avito.fetched)
    assert not monitor.blocked
    assert "неудачных запросов подряд" in text
    assert monitor.held_until == 0.0


def test_block_on_reload_rotates_through_monitor_and_stops(monkeypatch):
    monitor = Monitor([None] * 100, page_error=Blocked("403"))
    test = RussiaScan(monitor, 60)

    async def sleep(seconds):
        pass

    monkeypatch.setattr(scan.asyncio, "sleep", sleep)
    text = asyncio.run(test.run())
    assert test.blocks == len(monitor.blocked) == scan.MAX_BLOCKS
    assert f"{scan.MAX_BLOCKS} блоков" in text
    assert monitor.held_until == 0.0


def test_run_holds_monitor_until_finished(monkeypatch):
    now = time.time()
    clock = [time.monotonic()]
    monitor = Monitor([catalog(item(1, "moskva", now - 10))])
    test = RussiaScan(monitor, 1)
    holds = []

    async def sleep(seconds):
        holds.append(monitor.held_until > clock[0])
        clock[0] += 60

    monkeypatch.setattr(scan, "time", SimpleNamespace(time=lambda: now, monotonic=lambda: clock[0]))
    monkeypatch.setattr(scan.asyncio, "sleep", sleep)
    asyncio.run(test.run())
    assert holds == [True]
    assert test.requests == 1
    assert monitor.held_until == 0.0


def test_companies_drop_private_filter():
    monitor = Monitor([catalog(item(1, "moskva", time.time() - 10))])
    test = RussiaScan(monitor, 1, private=False)
    assert asyncio.run(test.step(baseline=True))
    assert "user=1" not in monitor.avito.paths[0]
    assert "частники и компании" in test.summary()
