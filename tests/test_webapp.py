import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from bot import db as db_schema
from bot import clean, userbot, webapp
from bot.config import settings
from bot.market import Market
from bot.matching import CITIES, Filters
from bot.users import Users

TOKEN = "123:secret"
FILTERS = {"cities": ["krasnodar"], "models": ["13 Pro"], "storages": [128], "price_min": 10000, "price_max": 50000, "profit_rub": None,
           "profit_pct": 10, "exclude_words": "Витрина, ремонт", "esim_only_ok": False, "skip_suspicious": True, "send_photos": False,
           "price_drops": True, "drop_depth": 500, "drops_only": True}
OLD_APP = {"battery_min": 20, "battery_unknown_ok": None, "faceid_required": "no", "icloud_required": 1}


def init_data(uid: int, token: str = TOKEN, age: int = 0) -> str:
    fields = {"auth_date": str(int(time.time()) - age), "query_id": "q",
              "user": json.dumps({"id": uid, "first_name": "Имя", "username": "nick"}, ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class FakeBot:
    token = TOKEN

    def __init__(self):
        self.photos, self.documents = [], []

    async def send_photo(self, chat_id, photo, **kwargs):
        self.photos.append((chat_id, kwargs.get("caption")))

    async def send_document(self, chat_id, document, **kwargs):
        self.documents.append((chat_id, document.filename))


@pytest_asyncio.fixture
async def api(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.executescript(db_schema.SCHEMA)
    users = Users(db)
    monkeypatch.setattr(settings, "admin_ids", {99})
    monkeypatch.setattr(settings, "webapp_url", "https://app.example.com/")
    userbot.setup(users, lambda: {1, 2, 99})
    for uid in (1, 2):
        users.touch(uid, "", "")
    app = webapp.WebApp(FakeBot(), Market(db, CITIES, "Краснодар"))
    client = TestClient(TestServer(app.app))
    await client.start_server()
    yield client, app, db
    await client.close()
    userbot.users = None
    userbot.admins = lambda: set()


def head(uid=1):
    return {"Authorization": f"tma {init_data(uid)}"}


@pytest.mark.asyncio
async def test_bad_signature_expired_and_missing_login_are_refused(api):
    client, _, _ = api
    assert (await client.get("/api/me")).status == 401
    assert (await client.get("/api/me", headers={"Authorization": f"tma {init_data(1, 'wrong:token')}"})).status == 401
    assert (await client.get("/api/me", headers={"Authorization": f"tma {init_data(1, age=90000)}"})).status == 401
    forged = init_data(1).replace("id%22%3A+1", "id%22%3A+99")
    assert (await client.get("/api/me", headers={"Authorization": f"tma {forged}"})).status == 401
    good = await client.get("/api/me", headers=head())
    assert good.status == 200 and (await good.json())["id"] == 1


@pytest.mark.asyncio
async def test_settings_and_market(api):
    client, _, db = api
    me = await (await client.get("/api/me", headers=head())).json()
    assert me["quiet"] == {"from": 0, "to": 8} and userbot.users.quiet_ids(3) == {1, 2}
    assert (await client.post("/api/quiet", headers=head(), json={"from": 23, "to": 7})).status == 200
    assert userbot.users.quiet_ids(23) == {1} and userbot.users.quiet_ids(12) == set()
    assert (await client.post("/api/quiet", headers=head(), json={"from": 25, "to": 8})).status == 400
    assert (await client.post("/api/quiet", headers=head(), json={"from": None, "to": None})).status == 200
    assert (await (await client.get("/api/me", headers=head())).json())["quiet"] is None and userbot.users.quiet_ids(3) == {2}
    assert (await client.post("/api/ttl", headers=head(), json={"minutes": 7})).status == 400
    assert (await client.get("/api/market?model=13+Pro&storage=99", headers=head())).status == 400
    assert (await client.get("/api/market?model=13+Pro&storage=128&city=moscow", headers=head())).status == 400
    now = datetime.now()
    rows = [("a", "u", "13 Pro", 128, 30000, "Краснодар", 1, "", now.isoformat()), ("b", "u", "13 Pro", 128, 40000, "Москва", 1, "", now.isoformat()),
            ("c", "u", "13 Pro", 128, 1, "Краснодар", 0, "", now.isoformat()),
            ("e", "u", "13 Pro", 128, 38000, "Краснодар", 1, "", (now - timedelta(days=2)).isoformat()),
            ("d", "u", "13 Pro", 128, 90000, "Краснодар", 1, "", (now - timedelta(days=30)).isoformat())]
    db.executemany("INSERT INTO listings(id, url, model, storage_gb, price, region, clean, seller, seen_at) VALUES(?,?,?,?,?,?,?,?,?)", rows)
    stamp = now.isoformat()
    db.executemany("INSERT INTO avito_eval VALUES(?,?,?,?,?,?)", [("13 Pro", 128, "Отличное", 42000, 46000, stamp),
                                                                  ("13 Pro", 128, "Хорошее", 36000, 40000, stamp),
                                                                  ("13 Pro", 256, "Хорошее", 41000, 45000, stamp),
                                                                  ("13 Pro", 512, "Хорошее", 0, 0, stamp)])
    old = (now - timedelta(days=3)).isoformat()
    db.executemany("INSERT INTO avito_eval_city VALUES(?,?,?,?,?,?,?)", [("Москва", "13 Pro", 128, "Хорошее", 34000, 38000, stamp),
                                                                         ("Москва", "13 Pro", 128, "Отличное", 30000, 33000, old),
                                                                         ("Москва", "13 Pro", 1024, "Хорошее", 50000, 55000, stamp)])
    assert (await client.get("/api/market?model=13+Pro&storage=%D9%A1%D9%A2%D9%A8", headers=head())).status == 400
    db.execute("INSERT INTO avito_eval VALUES(?,?,?,?,?,?)", ("13 Pro", 128, "Удовлетворительное", 30000, 34000, stamp))
    report = await (await client.get("/api/market?model=13+Pro&storage=128&city=krasnodar", headers=head())).json()
    assert not {"median", "count", "below", "gap"} & set(report)
    assert [(r["condition"], r["min"], r["max"], r["city"]) for r in report["avito"]] == [
        ("Отличное", 42000, 46000, "Краснодар"), ("Хорошее", 36000, 40000, "Краснодар"), ("Удовлетворительное", 30000, 34000, "Краснодар")]
    assert report["storages"] == [128, 256]
    assert [r["avg"] for r in report["avito"]] == [44000, 38000, 32000] and report["stale"] is False
    assert report["history"] == [{"day": stamp[:10], "values": {"Отличное": 44000, "Хорошее": 38000, "Удовлетворительное": 32000}}]
    assert report["trend"] == {} and report["updated"] == stamp[:10]
    home = {"condition": "Хорошее", "min": 36000, "max": 40000, "avg": 38000, "updated": stamp[:10], "city": "Краснодар"}
    assert report["others"] == [{"city": "moskva", "title": "Москва",
                                 "ref": {"condition": "Хорошее", "min": 34000, "max": 38000, "avg": 36000, "updated": stamp[:10],
                                          "city": "Москва"}}]
    there = await (await client.get("/api/market?model=13+Pro&storage=128&city=moskva", headers=head())).json()
    assert [(r["condition"], r["city"]) for r in there["avito"]] == [("Отличное", "Краснодар"), ("Хорошее", "Москва"),
                                                                    ("Удовлетворительное", "Краснодар")]
    assert there["storages"] == [128, 256, 1024]
    assert there["history"] == [{"day": old[:10], "values": {"Отличное": 31500}}, {"day": stamp[:10], "values": {"Хорошее": 36000}}]
    terabyte = await (await client.get("/api/market?model=13+Pro&storage=1024&city=moskva", headers=head())).json()
    assert terabyte["storage"] == 1024 and [(r["min"], r["city"]) for r in terabyte["avito"]] == [(50000, "Москва")]
    nearest = await (await client.get("/api/market?model=13+Pro&storage=512", headers=head())).json()
    assert nearest["storage"] == 256 and nearest["city"] == "krasnodar" and nearest["history"] and nearest["avito"][0]["min"] == 41000


def market_db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(db_schema.SCHEMA)
    return db


def test_other_city_without_its_own_price_shows_whose_price_it_is():
    db = market_db()
    stamp = datetime.now().isoformat()
    db.executemany("INSERT INTO avito_eval VALUES(?,?,?,?,?,?)", [("13 Pro", 128, "Хорошее", 36000, 40000, stamp),
                                                                  ("13 Pro", 128, "Отличное", 42000, 46000, stamp)])
    market = Market(db, CITIES, "Краснодар")
    home = market.report("13 Pro", 128, "krasnodar", datetime.now())
    assert home["others"][0]["title"] == "Москва" and home["others"][0]["ref"]["city"] == "Краснодар"
    assert home["others"][0]["ref"]["avg"] == 38000
    there = market.report("13 Pro", 128, "moskva", datetime.now())
    assert there["others"][0]["title"] == "Краснодар" and there["others"][0]["ref"]["city"] == "Краснодар"
    assert [(r["condition"], r["city"]) for r in there["avito"]] == [("Отличное", "Краснодар"), ("Хорошее", "Краснодар")]


def test_market_trend_spans_real_days_and_an_unpriced_model_is_empty():
    db = market_db()
    now = datetime.now()

    def day(n):
        return (now - timedelta(days=n)).date().isoformat()

    db.executemany("INSERT INTO avito_eval_history VALUES(?,?,?,?,?,?,?)", [
        (day(9), "", "13 Pro", 128, "Хорошее", 46000, 50000), (day(4), "", "13 Pro", 128, "Хорошее", 45000, 49000),
        (day(4), "", "13 Pro", 128, "Отличное", 50000, 54000), (day(40), "", "13 Pro", 128, "Отличное", 60000, 64000),
        (day(4), "Москва", "13 Pro", 128, "Хорошее", 10000, 12000), (day(9), "", "13 Pro", 256, "Хорошее", 1000, 2000)])
    db.execute("INSERT INTO avito_eval VALUES(?,?,?,?,?,?)", ("13 Pro", 128, "Хорошее", 45500, 49000, now.isoformat()))
    market = Market(db, CITIES, "Краснодар")
    report = market.report("13 Pro", 128, "krasnodar", now)
    assert report["history"] == [{"day": day(9), "values": {"Хорошее": 48000}},
                                 {"day": day(4), "values": {"Хорошее": 47000, "Отличное": 52000}},
                                 {"day": day(0), "values": {"Хорошее": 47250}}]
    assert report["trend"] == {"Хорошее": {"last": 47250, "change": -750, "days": 9}}
    there = market.report("13 Pro", 128, "moskva", now)
    assert there["trend"] == {} and there["history"] == [{"day": day(4), "values": {"Хорошее": 11000}}]
    empty = market.report("12", 128, "krasnodar", now)
    assert empty["storages"] == [] and empty["avito"] == [] and empty["history"] == [] and empty["trend"] == {}
    assert empty["stale"] is False and empty["updated"] is None and empty["others"][0]["ref"] is None


@pytest.mark.asyncio
async def test_unknown_error_is_hidden_from_the_client(api, monkeypatch):
    client, _, _ = api
    await client.get("/api/me", headers=head())
    monkeypatch.setattr(webapp, "searches_view", lambda uid: 1 / 0)
    response = await client.get("/api/searches", headers=head())
    assert response.status == 500 and "division" not in await response.text()


def test_filters_round_trip_and_new_settings():
    f = webapp.filters_value(FILTERS)
    assert Filters.from_json(f.to_json()) == f and webapp.filters_value(webapp.filters_json(f)) == f
    assert f.exclude_words == ("витрина", "ремонт") and not f.esim_only_ok and f.skip_suspicious and not f.send_photos
    assert f.price_drops and f.drop_depth == 500 and f.drops_only and f.compare_market and f.mark_suspicious and f.show_seller
    shown = webapp.filters_json(f)
    assert shown["exclude_words"] == ["витрина", "ремонт"] and not {"allowed", "limits", "sellers", "conditions"} & set(shown)
    plain = webapp.filters_value({"cities": ["krasnodar"], "price_min": None, "price_max": None})
    assert plain == Filters(cities=frozenset({"krasnodar"}))
    assert webapp.filters_value({**FILTERS, **OLD_APP}) == f
    assert webapp.filters_value({**FILTERS, "exclude_words": ["Витрина", "витрина", "Копия"]}).exclude_words == ("витрина", "копия")
    assert webapp.filters_value({**FILTERS, "exclude_words": ""}).exclude_words == ()
    assert webapp.filters_value({**FILTERS, "exclude_words": None}).exclude_words == ()
    assert not webapp.filters_value({**FILTERS, "price_drops": False}).drops_only
    for depth in (50, 150, 250, 500):
        assert webapp.filters_value({**FILTERS, "drop_depth": depth}).drop_depth == depth
    for key in webapp.FLAGS:
        for bad in ("yes", 1, None, 0):
            with pytest.raises(webapp.Invalid, match="^Неверное значение$"):
                webapp.filters_value({**FILTERS, key: bad})
    for bad in (100, "250", 250.0, True, None):
        with pytest.raises(webapp.Invalid, match="^Неверное значение$"):
            webapp.filters_value({**FILTERS, "drop_depth": bad})
    for bad, words in (("а", "Слово-исключение: от 2 до 30 символов"), ("ок, " + "x" * 31, "Слово-исключение: от 2 до 30 символов"),
                       ("ок, " * 101, "Слова-исключения: не больше 400 символов"), ([f"слово{i}" for i in range(21)], "Слов-исключений не больше 20"),
                       (", ".join(f"слово{i}" for i in range(21)), "Слов-исключений не больше 20"), (5, "Неверное значение"),
                       ({"a": 1}, "Неверное значение"), (["ок", 5], "Слово-исключение: от 2 до 30 символов")):
        with pytest.raises(webapp.Invalid) as error:
            webapp.filters_value({**FILTERS, "exclude_words": bad})
        assert str(error.value) == words, bad


@pytest.mark.asyncio
async def test_page_links_files_by_version_and_is_never_cached(api):
    client, _, _ = api
    response = await client.get("/?v=1")
    text = await response.text()
    assert response.headers["Cache-Control"] == "no-store" and f'app.js?v={webapp.version()}' in text
    assert (await client.get(f"/app.js?v={webapp.version()}")).status == 200


@pytest.mark.asyncio
async def test_page_has_a_strict_content_policy(api):
    client, _, _ = api
    policy = (await client.get("/?v=1")).headers["Content-Security-Policy"]
    assert "script-src 'self';" in policy and "telegram.org/js" not in policy and "object-src 'none'" in policy
    assert "frame-ancestors 'self' https://web.telegram.org" in policy and "unsafe-eval" not in policy


@pytest.mark.asyncio
async def test_broken_login_hash_and_huge_ids_are_clean_refusals(api):
    client, _, _ = api
    for bad in ("hash=%C3%A9&auth_date=1", "hash=%FF", "user=%7B&hash=00"):
        assert (await client.get("/api/me", headers={"Authorization": f"tma {bad}"})).status == 401, bad
    await client.get("/api/me", headers=head())
    for path in ("/api/stock/99999999999999999999", "/api/searches/1234567890123", "/api/blocked/999999"):
        assert (await client.delete(path, headers=head())).status == 404, path


@pytest.mark.asyncio
async def test_too_many_requests_are_slowed_down(api):
    client, app, _ = api
    await client.get("/api/me", headers=head())
    app.writes = webapp.Throttle(3, 60)
    statuses = [(await client.post("/api/pause", headers=head(), json={"paused": False})).status for _ in range(4)]
    assert statuses == [200, 200, 200, 429]


@pytest.mark.asyncio
async def test_api_answers_are_never_cached(api):
    client, _, _ = api
    assert (await client.get("/api/me", headers=head())).headers["Cache-Control"] == "no-store"


def _priced_market(tmp_path):
    from bot.db import Store
    store = Store(tmp_path / "m.sqlite")
    store.save_eval("15", 128, "Хорошее", 50000, 55000)
    store.save_city_eval("Москва", "15", 128, "Хорошее", 48000, 52000)
    old = (datetime.now() - timedelta(days=1)).isoformat()
    store.db.execute("UPDATE avito_eval SET updated_at=?", (old,))
    store.db.execute("UPDATE avito_eval_city SET updated_at=?", (old,))
    store.db.commit()
    return store, Market(store.db, CITIES, "Краснодар"), old[:10]


def test_market_report_shows_fresh_prices_right_after_refresh(tmp_path):
    store, market, old = _priced_market(tmp_path)
    before = market.report("15", 128, "krasnodar", datetime.now())
    assert before["avito"][0]["min"] == 50000 and before["updated"] == old
    store.save_eval("15", 128, "Хорошее", 40000, 45000)
    after = market.report("15", 128, "krasnodar", datetime.now())
    assert after["avito"][0]["min"] == 40000 and after["updated"] == datetime.now().date().isoformat()


def test_market_report_shows_fresh_city_prices_right_after_refresh(tmp_path):
    store, market, old = _priced_market(tmp_path)
    before = market.report("15", 128, "moskva", datetime.now())
    assert before["avito"][0]["min"] == 48000 and before["updated"] == old
    store.save_city_eval("Москва", "15", 128, "Хорошее", 39000, 43000)
    after = market.report("15", 128, "moskva", datetime.now())
    assert after["avito"][0]["min"] == 39000 and after["updated"] == datetime.now().date().isoformat()


def test_market_report_cache_holds_without_price_changes(tmp_path):
    _, market, _ = _priced_market(tmp_path)
    first = market.report("15", 128, "krasnodar", datetime.now())
    assert market.report("15", 128, "krasnodar", datetime.now()) is first


@pytest.mark.asyncio
async def test_search_errors_name_the_field(api):
    client, _, _ = api
    for broken, words in (({"price_min": 25000.5}, "Проверьте цену от: целое число до 10 000 000 ₽"),
                          ({"price_max": 10 ** 8}, "Проверьте цену до: целое число до 10 000 000 ₽"),
                          ({"profit_pct": 15.5}, "Выгода: целый процент от 1 до 90"),
                          ({"profit_pct": None, "profit_rub": -1}, "Проверьте выгоду в ₽: целое число до 10 000 000 ₽"),
                          ({"price_min": 60000, "price_max": 20000}, "Цена «от» больше цены «до»"),
                          ({"exclude_words": "ремонт, я"}, "Слово-исключение: от 2 до 30 символов"),
                          ({"drop_depth": 300}, "Неверное значение"), ({"show_seller": "да"}, "Неверное значение")):
        answer = await client.post("/api/searches", headers=head(), json={"filters": {**FILTERS, **broken}})
        assert answer.status == 400 and (await answer.json())["error"] == words, broken
    made = await client.post("/api/searches", headers=head(), json={"filters": {**FILTERS, "profit_pct": 90}})
    assert made.status == 200
    sid = (await made.json())["id"]
    assert (await client.put(f"/api/searches/{sid}", headers=head(), json={"filters": {**FILTERS, **OLD_APP}})).status == 200
    with pytest.raises(webapp.Invalid, match="^Проверьте сумму$"):
        webapp.money_value(-1)


def listing(db, key, model="13 Pro", storage=128, price=30000, region="Краснодар", clean=1, days=1):
    db.execute("INSERT INTO listings(id, url, model, storage_gb, price, region, clean, seller, seen_at) VALUES(?,?,?,?,?,?,?,?,?)",
               (key, f"https://www.avito.ru/x_{key}", model, storage, price, region, clean, "",
                (datetime.now() - timedelta(days=days)).isoformat()))


@pytest.mark.asyncio
async def test_search_preview_counts_last_week_listings_for_the_filters(api):
    client, app, db = api
    listing(db, "fresh")
    listing(db, "six-days", days=6.9)
    listing(db, "top-price", price=50000)
    listing(db, "low-price", price=10000)
    listing(db, "shop", clean=0)
    listing(db, "old", days=8)
    listing(db, "msk", region="Москва")
    listing(db, "pricey", price=50001)
    listing(db, "cheap", price=9999)
    listing(db, "model", model="13")
    listing(db, "memory", storage=256)
    db.commit()

    async def week(filters, uid=1):
        answer = await client.post("/api/searches/preview", headers=head(uid), json={"filters": filters})
        return answer.status, await answer.json()

    assert await week(FILTERS) == (200, {"week": 4})
    assert await week({**FILTERS, "cities": ["krasnodar", "moskva"]}) == (200, {"week": 5})
    assert await week({**FILTERS, "price_min": None, "price_max": None}) == (200, {"week": 6})
    assert await week({**FILTERS, "models": [], "storages": []}) == (200, {"week": 6})
    assert await week({"cities": ["krasnodar", "moskva"]}) == (200, {"week": 9})
    assert await week({**FILTERS, "profit_pct": 50, "battery_min": 100, "faceid_required": False}) == (200, {"week": 4})
    assert await week({**FILTERS, "exclude_words": ["витрина"], "esim_only_ok": False, "skip_suspicious": True, "send_photos": False,
                       "send_description": False, "show_seller": False, "compare_market": False, "mark_suspicious": False,
                       "price_drops": True, "drop_depth": 50, "drops_only": True}) == (200, {"week": 4})
    assert (await week({**FILTERS, "drop_depth": 7}))[0] == 400 and (await week({**FILTERS, "exclude_words": "я"}))[0] == 400
    assert app.market.week_matches(Filters(cities=frozenset({"moscow"})), datetime.now()) == 0
    assert (await week(FILTERS, uid=3))[0] == 403
    for broken in ({**FILTERS, "cities": []}, {**FILTERS, "price_min": 9, "price_max": 1}, {**FILTERS, "models": ["Nokia"]}, None, "x"):
        assert (await week(broken))[0] == 400, broken
    assert userbot.users.searches(1) == []


@pytest.mark.asyncio
async def test_search_preview_does_not_use_up_the_change_limit(api):
    client, app, _ = api
    app.writes = webapp.Throttle(1, 60)
    for _ in range(3):
        assert (await client.post("/api/searches/preview", headers=head(), json={"filters": FILTERS})).status == 200
    assert (await client.post("/api/pause", headers=head(), json={"paused": False})).status == 200
    assert (await client.post("/api/pause", headers=head(), json={"paused": False})).status == 429
    app.calls = webapp.Throttle(2, 60)
    statuses = [(await client.post("/api/searches/preview", headers=head(2), json={"filters": FILTERS})).status for _ in range(3)]
    assert statuses == [200, 200, 429]


PAGES = ("/info",)


def test_telegram_script_comes_from_our_server_not_telegram_org():
    text = (webapp.ROOT / "index.html").read_text(encoding="utf-8")
    assert 'src="telegram-web-app.js"' in text and "telegram.org/js" not in text
    assert webapp.PUBLIC_FILES["/telegram-web-app.js"] == "telegram-web-app.js"
    assert "Telegram.WebApp" in (webapp.ROOT / "telegram-web-app.js").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_versioned_app_files_are_cached_on_the_phone(api):
    client, _, _ = api
    page = await (await client.get("/?v=app")).text()
    mark = webapp.index_cache["mark"]
    for name in ("app.js", "app.css", "telegram-web-app.js", "admin-ops.js"):
        assert f'"{name}?v={mark}"' in page, name
        cached = await client.get(f"/{name}?v={mark}")
        assert cached.status == 200 and "immutable" in cached.headers["Cache-Control"], name
        plain = await client.get(f"/{name}")
        assert plain.headers["Cache-Control"] == "no-cache", name
    assert (await client.get("/?v=app")).headers["Cache-Control"] == "no-store"


@pytest.mark.asyncio
async def test_me_and_options_have_only_what_the_app_needs(api):
    client, _, _ = api
    me = await (await client.get("/api/me", headers=head())).json()
    assert me == {"id": 1, "name": "Имя", "access": True, "closed_text": "", "paused": False, "ttl": 0, "quiet": {"from": 0, "to": 8},
                  "today": 0, "total": 0, "admin": True, "owner": False, "local": False}
    assert (await (await client.get("/api/me", headers=head(99))).json())["owner"] is True
    options = await (await client.get("/api/options", headers=head())).json()
    assert set(options) == {"cities", "models", "storages", "ttl"}


@pytest.mark.asyncio
async def test_strangers_see_only_their_id_and_leave_no_profile(api):
    client, _, _ = api
    me = await (await client.get("/api/me", headers=head(3))).json()
    assert me["access"] is False and me["admin"] is False and "3" in me["closed_text"] and "<" not in me["closed_text"]
    for path in ("/api/searches", "/api/finds", "/api/options", "/api/blocked", "/api/admin/overview"):
        assert (await client.get(path, headers=head(3))).status == 403, path
    assert (await client.post("/api/pause", headers=head(3), json={"paused": True})).status == 403
    assert userbot.users.get(3) is None


@pytest.mark.asyncio
async def test_searches_are_validated_private_and_not_limited_to_one(api, monkeypatch):
    client, _, _ = api
    for broken in ({**FILTERS, "cities": []}, {**FILTERS, "models": ["Nokia"]}, {**FILTERS, "price_min": 9, "price_max": 1},
                   {**FILTERS, "price_min": -5}, {**FILTERS, "profit_pct": 95}, {**FILTERS, "send_photos": "no"},
                   {**FILTERS, "drop_depth": 100}, {**FILTERS, "exclude_words": "а"}):
        assert (await client.post("/api/searches", headers=head(), json={"filters": broken})).status == 400, broken
    assert userbot.users.searches(1) == []
    both = {**FILTERS, "cities": ["krasnodar", "moskva"]}
    sid = (await (await client.post("/api/searches", headers=head(), json={"name": "Мой", "filters": both})).json())["id"]
    assert (await client.post("/api/searches", headers=head(), json={"filters": FILTERS})).status == 200
    saved = await (await client.get("/api/searches", headers=head())).json()
    assert [s["name"] for s in saved["items"]] == ["Мой", "Поиск 2"] and "limit" not in saved
    shown = saved["items"][0]["filters"]
    assert sorted(shown["cities"]) == ["krasnodar", "moskva"] and shown["exclude_words"] == ["витрина", "ремонт"]
    assert (await client.put(f"/api/searches/{sid}", headers=head(2), json={"name": "x", "filters": FILTERS})).status == 404
    assert (await client.delete(f"/api/searches/{sid}", headers=head(2))).status == 404
    assert (await client.put(f"/api/searches/{sid}", headers=head(), json={"name": "Новый", "filters": FILTERS})).status == 200
    assert (await client.post(f"/api/searches/{sid}/active", headers=head(), json={"active": False})).status == 200
    assert [(s["name"], s["active"]) for s in userbot.users.searches(1)] == [("Новый", False), ("Поиск 2", True)]
    assert (await client.delete(f"/api/searches/{sid}", headers=head())).status == 200
    monkeypatch.setattr(webapp, "MAX_SEARCHES", 1)
    over = await client.post("/api/searches", headers=head(), json={"filters": FILTERS})
    assert over.status == 400 and "не больше 1" in (await over.json())["error"]


@pytest.mark.asyncio
async def test_finds_list_delivered_offers_newest_first(api):
    client, _, db = api
    users = userbot.users
    for n, (name, price) in enumerate((("iPhone 13, 128 ГБ", 30000), ("iPhone 14 Pro", 50000), ("iPhone 12", 20000)), 1):
        users.remember_offer(f"c{n}", "u:1", "Продавец", f"https://www.avito.ru/x_{n}", name)
        users.note_feed_price(f"c{n}", price)
        users.add_delivery(f"c{n}", 1, 100 + n)
        db.execute("UPDATE deliveries SET sent_at=? WHERE card_id=?", (f"2026-01-0{n}T10:00:00", f"c{n}"))
    users.note_drop_sent("c2", 1, 50000, 55000)

    def local(day):
        return datetime(2026, 1, day, 10).astimezone().isoformat()

    users.mark_deleted("c1", 1)
    users.mark_retracted("c3", 1)
    items = (await (await client.get("/api/finds", headers=head())).json())["items"]
    assert items == [{"id": "c2", "title": "iPhone 14 Pro", "price": 50000, "url": "https://www.avito.ru/x_2", "at": local(2),
                      "old_price": 55000},
                     {"id": "c1", "title": "iPhone 13, 128 ГБ", "price": 30000, "url": "https://www.avito.ru/x_1",
                      "at": local(1), "old_price": None}]
    assert (await (await client.get("/api/finds", headers=head(2))).json())["items"] == []
    assert len(users.finds(1, 1)) == 1


LOCAL = {"X-Local": "1"}


@pytest.mark.asyncio
async def test_browser_on_the_same_computer_opens_the_app_as_the_owner(api, monkeypatch):
    client, _, _ = api
    assert (await client.get("/api/me", headers=LOCAL)).status == 401
    monkeypatch.setattr(settings, "webapp_url", "")
    me = await (await client.get("/api/me", headers=LOCAL)).json()
    assert me["id"] == 99 and me["access"] and me["owner"] and me["local"] is True
    assert (await client.post("/api/searches", headers=LOCAL, json={"filters": FILTERS})).status == 200
    assert len(userbot.users.searches(99)) == 1
    monkeypatch.setattr(settings, "admin_ids", set())
    monkeypatch.setattr(userbot, "admins", lambda: set())
    me = await (await client.get("/api/me", headers=LOCAL)).json()
    assert me["access"] is False and "ADMIN_IDS" in me["closed_text"]
    assert (await client.get("/api/searches", headers=LOCAL)).status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"Host": "evil.example"}, {"Host": "127.0.0.1.evil.example:8090"}, {"X-Forwarded-For": "8.8.8.8"},
                                   {"X-Real-IP": "8.8.8.8"}, {"Forwarded": "for=8.8.8.8"}, {"X-Local": "0"}])
async def test_local_mode_refuses_foreign_pages_and_proxies(api, monkeypatch, extra):
    client, _, _ = api
    monkeypatch.setattr(settings, "webapp_url", "")
    assert (await client.get("/api/searches", headers={**LOCAL, **extra})).status == 401
    assert (await client.get("/api/searches")).status == 401


def test_local_mode_needs_a_loopback_address(monkeypatch):
    monkeypatch.setattr(settings, "webapp_url", "")
    for remote, allowed in (("127.0.0.1", True), ("::1", True), ("192.168.1.5", False), (None, False)):
        request = SimpleNamespace(headers=LOCAL, remote=remote, host="127.0.0.1:8090")
        assert webapp.local_request(request) is allowed, remote


@pytest.mark.asyncio
async def test_admin_changes_need_a_login_younger_than_six_hours(api):
    client, _, _ = api
    old = {"Authorization": f"tma {init_data(99, age=7 * 3600)}"}
    assert (await client.get("/api/admin/autodelete", headers=old)).status == 200
    assert (await client.post("/api/admin/autodelete", headers=old, json={"hours": 1})).status == 401
    assert (await client.post("/api/pause", headers=old, json={"paused": True})).status == 200
    assert (await client.post("/api/admin/autodelete", headers=head(99), json={"hours": 1})).status == 200


@pytest.mark.asyncio
async def test_login_from_the_future_is_refused(api):
    client, _, _ = api
    for age, status in ((-3600, 401), (-120, 401), (-20, 200)):
        assert (await client.get("/api/me", headers={"Authorization": f"tma {init_data(1, age=age)}"})).status == status


@pytest.mark.asyncio
async def test_nested_json_and_lone_surrogates_get_a_400(api, caplog):
    client, _, _ = api
    for path, uid in (("/api/searches", 1), ("/api/admin/search/models", 99)):
        for raw in ("[" * 30000 + "]" * 30000, '{"name": "\\ud800", "filters": %s}' % json.dumps(FILTERS)):
            with caplog.at_level(logging.ERROR):
                r = await client.post(path, headers={**head(uid), "Content-Type": "application/json"}, data=raw)
            assert r.status == 400 and (await r.json())["error"] == "Неверный запрос"
    assert not [x for x in caplog.records if x.levelno >= logging.ERROR]


@pytest.mark.asyncio
async def test_odd_json_types_get_a_400_not_a_500(api):
    client, _, _ = api
    for change in ({"cities": [["krasnodar"]]}, {"models": [{"x": 1}]}, {"storages": [[128]]}, {"storages": [128.0]},
                   {"models": [["13 Pro"], "13 Pro"]}):
        r = await client.post("/api/searches/preview", headers=head(), json={"filters": {**FILTERS, **change}})
        assert r.status == 400 and (await r.json())["error"].startswith("Проверьте"), change
    for minutes in ([30], {"a": 1}, True, False, "30", 30.0):
        r = await client.post("/api/ttl", headers=head(), json={"minutes": minutes})
        assert r.status == 400 and (await r.json())["error"] == "Проверьте срок", minutes


def test_control_and_bidi_characters_are_removed():
    assert clean.visible("a\u202eb\x00c\u200bd\ud800") == "abcd"
    assert clean.visible("a\tb\r\nc") == "a b  c"
    assert clean.visible("a\u202e\nb\x00 c", True) == "a\nb c"
    assert webapp.text_value("  Ио\u202eсе\x00ф  ", 40) == "Иосеф"


def test_index_page_is_cached_and_follows_file_changes(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text('<script src="app.js"></script> one', encoding="utf-8")
    (tmp_path / "app.js").write_text("1", encoding="utf-8")
    monkeypatch.setattr(webapp, "ROOT", tmp_path)
    monkeypatch.setattr(webapp, "index_cache", {"checked": float("-inf"), "mark": "", "text": ""})
    clock, scans, real = [1000.0], [0], webapp.version
    monkeypatch.setattr(webapp.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(webapp, "version", lambda: (scans.__setitem__(0, scans[0] + 1), real())[1])
    first = webapp.index_html()
    assert "app.js?v=" in first and " one" in first
    (tmp_path / "index.html").write_text('<script src="app.js"></script> two', encoding="utf-8")
    os.utime(tmp_path / "index.html", (2_000_000_000, 2_000_000_000))
    clock[0] += 1
    assert webapp.index_html() == first and scans[0] == 1
    clock[0] += 10
    assert " two" in webapp.index_html() and "v=2000000000" in webapp.index_html() and scans[0] == 2
