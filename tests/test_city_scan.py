import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta

import pytest

import bot.evaluation as ev
import bot.feed as feed
import bot.monitor as mon
from bot import limits
from bot.billing import Billing
from bot.config import settings
from bot.db import Store
from bot.drops import PriceDrops
from bot.feed import UserFeed
from bot.limits import ADMIN, ONE_SEARCH, Limits, city_set, limits_for
from bot.matching import CITIES, Filters
from bot.models import detect_phone
from bot.users import Users
from test_drops import LOCATION, Catalog, Sleeps

OWNER = 99
ALL = frozenset(CITIES)
DROPS = {"price_drops": True, "drop_depth": 50}


@pytest.fixture(autouse=True)
def _fresh_recipients(monkeypatch):
    monkeypatch.setattr(feed, "RECIPIENTS_TTL_SEC", -1)


def scanning(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    Billing(store.db)
    users = Users(store.db)
    m = mon.Monitor(None, store, Catalog())
    m.feed = UserFeed(m, users, None, lambda: {OWNER})
    return m, users


def fresh(m):
    m.scanned_at = float("-inf")
    return m.scan_cities()


def searcher(users, uid, city, role="tester", cities=None, **extra):
    users.touch(uid, "", "")
    if role:
        users.set_role(uid, role)
    users.set_city(uid, city)
    users.add_search(uid, "Поиск", Filters(cities=cities or frozenset({city}), **extra))


def expire(users, uid):
    users.db.execute("UPDATE users SET access_until=? WHERE id=?",
                     ((datetime.now() - timedelta(days=1)).isoformat(timespec="seconds"), uid))


def test_scan_takes_the_home_city_and_only_cities_of_people_who_get_finds(tmp_path):
    m, users = scanning(tmp_path)
    assert fresh(m) == ["krasnodar"] and m.search_cities(light=False) == [("krasnodar", "Краснодар")]
    searcher(users, 1, "krasnodar", role=None)
    Billing(users.db).grant(1, 5, OWNER, datetime.now())
    searcher(users, 2, "moskva")
    users.set_paused(2, True)
    searcher(users, 3, "moskva")
    expire(users, 3)
    searcher(users, 4, "moskva", role=None)
    searcher(users, 5, "moskva")
    users.set_search_active(5, users.searches(5)[0]["id"], False)
    searcher(users, 6, "moskva")
    users.block(6)
    searcher(users, 7, "moskva", role=None)
    Billing(users.db).grant(7, 5, OWNER, datetime.now() - timedelta(days=10))
    searcher(users, 8, "stavropol")
    searcher(users, 9, "sankt-peterburg")
    assert fresh(m) == ["krasnodar"]
    searcher(users, OWNER, "moskva", role=None)
    assert fresh(m) == ["krasnodar", "moskva"]
    assert m.search_cities(light=False) == [("krasnodar", "Краснодар"), ("moskva", "Москва")]
    assert [m.search_cities(light=True)[0][0] for _ in range(3)] == ["krasnodar", "moskva", "krasnodar"]
    users.set_paused(2, False)
    users.set_paused(OWNER, True)
    assert fresh(m) == ["krasnodar", "moskva"]
    users.set_paused(2, True)
    assert fresh(m) == ["krasnodar"]
    users.set_city(1, "moskva")
    assert fresh(m) == ["krasnodar", "moskva"]


def test_one_search_in_the_own_city_decides_what_is_scanned(tmp_path, monkeypatch):
    m, users = scanning(tmp_path)
    searcher(users, 1, "krasnodar", role=None, cities=ALL)
    Billing(users.db).grant(1, 5, OWNER, datetime.now())
    users.add_search(1, "Второй", Filters(cities=frozenset({"moskva"})))
    searcher(users, OWNER, "krasnodar", role=None, cities=ALL)
    assert limits_for(1, {OWNER}) == limits_for(OWNER, {OWNER}) == ONE_SEARCH == Limits(1, 1)
    assert city_set(ONE_SEARCH, "krasnodar", ALL) == {"krasnodar"}
    assert fresh(m) == ["krasnodar"]
    monkeypatch.setitem(limits.ROLE_LIMITS, ADMIN, Limits(10, None))
    assert fresh(m) == ["krasnodar", "moskva"]


def test_scan_set_is_cached_for_a_minute_and_each_change_is_logged_once(tmp_path, caplog):
    m, users = scanning(tmp_path)
    calls = []
    real = m.feed.recipients

    def counted():
        calls.append(1)
        return real()

    m.feed.recipients = counted
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        assert m.scan_cities() == ["krasnodar"]
        searcher(users, 2, "moskva")
        assert m.scan_cities() == m.scan_cities() == ["krasnodar"] and len(calls) == 1
        m.scanned_at -= mon.SCAN_CITIES_SEC
        assert m.scan_cities() == ["krasnodar", "moskva"] and len(calls) == 2
        assert fresh(m) == ["krasnodar", "moskva"]
        users.set_paused(2, True)
        assert fresh(m) == fresh(m) == ["krasnodar"]
    lines = [r.getMessage() for r in caplog.records if "Поиск по городу" in r.getMessage()]
    assert lines == ["Поиск по городу Москва: начинаю — есть активные поиски",
                     "Поиск по городу Москва: останавливаю — активных поисков нет"]
    assert mon.SCAN_CITIES_SEC == 60


def test_scan_keeps_the_last_cities_when_people_cannot_be_read(tmp_path, caplog):
    m, users = scanning(tmp_path)
    searcher(users, 2, "moskva")
    assert fresh(m) == ["krasnodar", "moskva"]

    def broken():
        raise sqlite3.OperationalError("database is locked")

    m.feed.recipients = broken
    with caplog.at_level(logging.ERROR, logger="bot.monitor"):
        assert fresh(m) == ["krasnodar", "moskva"]
    assert any("Не удалось узнать города поисков" in r.getMessage() for r in caplog.records)


def test_without_people_only_the_home_city_is_scanned(tmp_path):
    m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), None)
    assert m.feed is None and fresh(m) == ["krasnodar"] and m.evaluation.priced_cities() == m.evaluation.extra_cities


def test_a_city_switched_off_is_not_scanned_even_if_someone_searches_there(tmp_path, monkeypatch):
    m, users = scanning(tmp_path)
    searcher(users, 2, "moskva")
    assert "moskva" in m.searched_cities()
    monkeypatch.setattr(mon, "CITIES", {"krasnodar": "Краснодар"})
    assert fresh(m) == ["krasnodar"]


def test_cycle_polls_only_the_scanned_cities(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "avito_eval", False)
    m, users = scanning(tmp_path)
    m.store.set_state("bootstrapped", "1")
    polled = []

    async def page_cards(region, rname, page, light, quiet=False):
        polled.append(region)
        return []

    monkeypatch.setattr(m, "page_cards", page_cards)
    asyncio.run(m.cycle(pages=[1]))
    searcher(users, 2, "moskva")
    searcher(users, 3, "stavropol")
    m.scanned_at = float("-inf")
    asyncio.run(m.cycle(pages=[1]))
    assert polled == ["krasnodar", "krasnodar", "moskva"]


def test_price_drop_scanner_asks_only_cities_of_people_who_get_finds(tmp_path):
    m, users = scanning(tmp_path)
    searcher(users, 2, "krasnodar", **DROPS)
    searcher(users, 3, "moskva", **DROPS)
    users.set_paused(3, True)
    searcher(users, 4, "moskva", **DROPS)
    expire(users, 4)
    searcher(users, OWNER, "krasnodar", role=None, **DROPS)
    searcher(users, 5, "krasnodar")
    searcher(users, 6, "stavropol", **DROPS)
    asked = []

    async def city_id(region):
        asked.append(region)
        return LOCATION

    m.city_id = city_id
    d = PriceDrops(m, m.feed)
    d.sleep = Sleeps()
    assert asyncio.run(d.round())["requests"] == 1
    assert asked == ["krasnodar"] and set(asked) <= set(fresh(m))


def test_night_price_refresh_covers_every_city_even_without_searches(tmp_path, monkeypatch):
    m, users = scanning(tmp_path)
    for city, location in (("Краснодар", 633540), ("Москва", 637640)):
        m.store.set_state(f"eval_location:{city}", str(location))
    asked = []

    async def call(self, path, body=None, patient=False):
        if path == ev.LAYOUT:
            params = {p["attrId"]: p["valueId"] for p in body["params"]}
            if ev.ATTR_MODEL in params:
                return {"layout": [{"fields": [{"attrId": ev.ATTR_MEMORY, "options": [{"label": "128 ГБ", "valueId": 1}]},
                                               {"attrId": ev.ATTR_COLOR, "options": [{"label": "чёрный", "valueId": 9}]}]}]}
            return {"layout": [{"fields": [{"attrId": ev.ATTR_MODEL, "options": [{"label": "iPhone 13", "valueId": 13}]}]}]}
        asked.append(body["locationID"])
        shift = 1000 if body["locationID"] == 637640 else 0
        return {"isPredicted": True, "min": 20000 + shift, "max": 30000 + shift}

    monkeypatch.setattr(ev.AvitoEvaluation, "_call", call)
    assert m.evaluation.priced_cities() == m.evaluation.extra_cities == ("Москва",)
    assert asyncio.run(m.evaluation.step(["13"], budget=50)) == 6
    assert asked == [633540] * 3 + [637640] * 3 and not m.evaluation.pending(["13"])
    assert m.store.get_city_eval("Москва", "13", 128, "Хорошее") == (21000, 31000)
    assert m.eval_market(detect_phone("iPhone 13 128 ГБ"), "Хорошее", "Москва")["max"] == 31000


def test_night_price_refresh_waits_for_the_restart_of_the_same_hour(tmp_path, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(settings, "avito_eval_hour", 4)
    monkeypatch.setattr(settings, "daily_restart_hour", 4)
    m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), None)
    m.store.set_state(mon.EVAL_DAY_KEY, "2026-11-14")
    assert not m.eval_due(datetime(2026, 11, 15, 3, 59)) and not m.eval_due(datetime(2026, 11, 15, 4, 1))
    m.store.set_state("daily_restart", "2026-11-15")
    assert m.eval_due(datetime(2026, 11, 15, 4, 2))
    m.store.set_state("daily_restart", "2026-11-14")
    assert m.eval_due(datetime(2026, 11, 15, 5, 0))
    monkeypatch.setattr(settings, "daily_restart_hour", 5)
    assert m.eval_due(datetime(2026, 11, 15, 4, 1))
