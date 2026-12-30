import hashlib
import hmac
import json
import sqlite3
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from bot import db as db_schema
from bot import control, userbot, webapp
from bot.config import settings
from bot.market import Market
from bot.matching import CITIES, Filters
from bot.stock import Stock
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
    userbot.setup(users, lambda: {99})
    monkeypatch.setattr(control, "is_admin", lambda uid: uid in userbot.admins())
    for uid in (1, 2):
        users.touch(uid, "", "")
        users.set_role(uid, "tester")
    app = webapp.WebApp(FakeBot(), Market(db, CITIES, "Краснодар"), Stock(db))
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
async def test_guests_see_only_the_closed_screen(api):
    client, _, _ = api
    me = await (await client.get("/api/me", headers=head(3))).json()
    assert me["access"] is False and me["receives"] is False and me["role_title"] == "Без доступа"
    assert "Бот в разработке" in me["closed_text"] and "<" not in me["closed_text"] and "ID: 3" in me["closed_text"]
    assert me["closed_text"].startswith("Бот в разработке") and me["blocked"] is False
    assert (await client.post("/api/access-request", headers=head(3), json={})).status in (403, 404, 405)
    assert (await client.get("/api/options", headers=head(3))).status == 200
    for path in ("/api/searches", "/api/stock", "/api/blocked", "/api/market?model=13+Pro", "/api/deals", "/api/admin/overview"):
        assert (await client.get(path, headers=head(3))).status == 403, path
    assert (await client.post("/api/searches", headers=head(3), json={"filters": FILTERS})).status == 403
    assert userbot.users.searches(3) == []


@pytest.mark.asyncio
async def test_access_opened_in_chat_opens_the_app(api):
    client, _, _ = api
    assert (await client.get("/api/searches", headers=head(3))).status == 403
    userbot.users.set_role(3, "tester")
    assert (await client.get("/api/searches", headers=head(3))).status == 200
    userbot.users.set_role(3, "guest")
    assert (await client.get("/api/searches", headers=head(3))).status == 403


@pytest.mark.asyncio
async def test_me_has_only_what_the_app_needs(api):
    client, _, _ = api
    me = await (await client.get("/api/me", headers=head())).json()
    assert set(me) == {"id", "name", "access", "closed_text", "receives", "paused", "ttl", "quiet", "today", "total", "limits",
                       "admin", "role_title", "sub", "trial", "sales_open", "sub_soon", "payments_on", "test_payments", "kassa",
                       "offer_url", "consent", "sale_until", "plans", "plan_title", "plan_scope", "city", "referral", "support", "blocked", "support_unread"}
    assert me["limits"] == {"searches": 1, "cities": 1, "note": "Один поиск по вашему городу"}
    assert me["plan_scope"] == "один поиск по выбранному городу" and me["access"] and me["receives"] and me["closed_text"] == ""


@pytest.mark.asyncio
async def test_invited_access_end_date_is_inside_sub(api):
    client, _, _ = api
    userbot.users.grant(1, 5, datetime.now())
    me = await (await client.get("/api/me", headers=head())).json()
    assert me["sub"]["status"] == "tester" and me["sub"]["ends_at"] and (me["sub"]["days_left"], me["sub"]["hours_left"]) == (5, 120)
    forever = (await (await client.get("/api/me", headers=head(2))).json())["sub"]
    assert forever["status"] == "tester" and forever["ends_at"] is None


@pytest.mark.asyncio
async def test_subscription_is_soon_for_people_and_testers_while_sales_are_closed(api):
    client, _, _ = api
    userbot.users.touch(99, "", "")
    userbot.billing.set_price("week", 500)
    userbot.billing.set_trial_hours(24)
    tester = await (await client.get("/api/me", headers=head())).json()
    admin = await (await client.get("/api/me", headers=head(99))).json()
    assert tester["sub_soon"] and not tester["sales_open"] and not tester["trial"]["available"]
    assert not admin["sub_soon"] and admin["sales_open"]
    for path, body in (("/api/trial", {}), ("/api/promo", {"code": "START"}), ("/api/invoice", {"plan": "week"})):
        answer = await client.post(path, headers=head(), json=body)
        assert answer.status == 400, path
        if path != "/api/invoice":
            assert (await answer.json())["error"] == "Оплата скоро появится", path
    assert userbot.billing.get(1) is None
    userbot.billing.set_sales_open(True)
    opened = await (await client.get("/api/me", headers=head())).json()
    assert not opened["sub_soon"] and opened["sales_open"] and opened["trial"]["available"]
    assert (await client.post("/api/trial", headers=head(), json={})).status == 200 and userbot.billing.get(1)


@pytest.mark.asyncio
async def test_blocked_user_is_refused(api):
    client, _, _ = api
    userbot.users.set_role(1, "blocked")
    me = await (await client.get("/api/me", headers=head())).json()
    assert me["access"] is False and me["role_title"] == "Заблокирован" and "Доступ к боту закрыт" in me["closed_text"]
    assert me["blocked"] is True and me["closed_text"].startswith("Доступ к боту закрыт")
    assert (await client.get("/api/stock", headers=head())).status == 403


@pytest.mark.asyncio
async def test_search_is_saved_validated_limited_and_private(api):
    client, _, _ = api
    for broken in ({**FILTERS, "cities": []}, {**FILTERS, "models": ["Nokia"]}, {**FILTERS, "price_min": 9, "price_max": 1},
                   {**FILTERS, "price_min": -5}, {**FILTERS, "profit_pct": 95}, {**FILTERS, "send_photos": "no"},
                   {**FILTERS, "drop_depth": 100}, {**FILTERS, "exclude_words": "а"}):
        assert (await client.post("/api/searches", headers=head(), json={"filters": broken})).status == 400, broken
    assert userbot.users.searches(1) == [] and userbot.users.city(1) is None
    made = await client.post("/api/searches", headers=head(), json={"name": "Мой", "filters": FILTERS})
    assert made.status == 200
    sid = (await made.json())["id"]
    saved = (await (await client.get("/api/searches", headers=head())).json())
    shown = saved["items"][0]["filters"]
    assert saved["limit"] == 1 and shown["exclude_words"] == ["витрина", "ремонт"] and shown["drop_depth"] == 500
    assert shown["esim_only_ok"] is False and shown["drops_only"] is True and shown["compare_market"] is True
    assert not {"limits", "allowed", "battery_min", "faceid_required", "icloud_required"} & set(shown)
    assert userbot.users.get(1)["onboarded"] == 1
    assert (await client.delete(f"/api/searches/{sid}", headers=head(2))).status == 404
    assert (await client.put(f"/api/searches/{sid}", headers=head(2), json={"name": "x", "filters": FILTERS})).status == 404
    assert userbot.users.city(2) is None
    over = await client.post("/api/searches", headers=head(), json={"filters": FILTERS})
    assert over.status == 400 and (await over.json())["error"] == "Доступен один поиск — измените текущий"
    assert len(userbot.users.searches(1)) == 1
    assert (await client.post("/api/searches", headers=head(2), json={"filters": FILTERS})).status == 200
    assert (await (await client.get("/api/searches", headers=head(99))).json())["limit"] == 1
    assert (await client.post("/api/searches", headers=head(99), json={"filters": FILTERS})).status == 200
    over = await client.post("/api/searches", headers=head(99), json={"filters": FILTERS})
    assert over.status == 400 and (await over.json())["error"] == "Доступен один поиск — измените текущий"
    assert len(userbot.users.searches(99)) == 1


@pytest.mark.asyncio
async def test_stock_flow_and_other_people_cannot_touch_it(api):
    client, _, db = api
    item = {"title": "iPhone 13 Pro", "model": "13 Pro", "storage_gb": 128, "buy_price": 30000, "status": "stock", "imei": "35 076643-0875825"}
    item_id = (await (await client.post("/api/stock", headers=head(), json=item)).json())["id"]
    assert (await client.post(f"/api/stock/{item_id}/repairs", headers=head(), json={"amount": 400, "comment": "Плёнка"})).status == 200
    assert (await client.post(f"/api/stock/{item_id}/repairs", headers=head(), json={"amount": 600, "comment": "Замена АКБ"})).status == 200
    for bad in ({"amount": 0}, {"amount": -5}, {"amount": "100"}, {"amount": 100, "comment": 5}):
        assert (await client.post(f"/api/stock/{item_id}/repairs", headers=head(), json=bad)).status == 400, bad
    assert (await client.post(f"/api/stock/{item_id}/repairs", headers=head(2), json={"amount": 100})).status == 404
    listed = (await (await client.get("/api/stock", headers=head())).json())["items"][0]
    assert listed["imei"] == "350766430875825" and listed["extra_cost"] == 1000
    assert [(r["amount"], r["comment"]) for r in listed["repairs"]] == [(400, "Плёнка"), (600, "Замена АКБ")]
    first = listed["repairs"][0]["id"]
    assert (await client.delete(f"/api/stock/{item_id}/repairs/{first}", headers=head(2))).status == 404
    assert (await client.delete(f"/api/stock/{item_id}/repairs/{first}", headers=head())).status == 200
    assert (await client.post(f"/api/stock/{item_id}/repairs", headers=head(), json={"amount": 400, "comment": "Плёнка"})).status == 200
    db.execute("INSERT INTO listings(id, url, model, storage_gb, price, region, clean, seller, seen_at) "
               "VALUES('1','u','13 Pro',128,90000,'Краснодар',1,'',?)", (datetime.now().isoformat(),))
    db.executemany("INSERT INTO avito_eval VALUES(?,?,?,?,?,?)", [("13 Pro", 128, "Хорошее", 36000, 44000, datetime.now().isoformat()),
                                                                  ("13 Pro", 128, "Отличное", 46000, 50000, datetime.now().isoformat())])
    data = await (await client.get("/api/stock", headers=head())).json()
    assert data["summary"]["money"] == 31000 and data["summary"]["market_value"] == 40000 and data["summary"]["market_count"] == 1
    graded = await (await client.post("/api/stock", headers=head(), json={**item, "grade": "excellent"})).json()
    data = await (await client.get("/api/stock", headers=head())).json()
    assert data["summary"]["market_value"] == 88000 and data["summary"]["market_count"] == 2 and data["summary"]["count"] == 2
    assert (await client.delete(f"/api/stock/{graded['id']}", headers=head())).status == 200
    assert (await (await client.get("/api/stock", headers=head(2))).json())["items"] == []
    assert (await client.post(f"/api/stock/{item_id}/sell", headers=head(2), json={"price": 1})).status == 404
    assert (await client.delete(f"/api/stock/{item_id}", headers=head(2))).status == 404
    assert (await client.post(f"/api/stock/{item_id}/sell", headers=head(), json={"price": 41000})).status == 200
    deals = await (await client.get("/api/deals?period=month", headers=head())).json()
    assert deals["profit"] == 10000 and deals["count"] == 1 and deals["roi"] == 32
    for bad in ({**item, "buy_price": -1}, {**item, "status": "sold"}, {**item, "title": " "}, {**item, "model": "x"},
                {**item, "imei": "12345"}, {**item, "imei": "35076643087582a"}, {**item, "imei": 350766430875825},
                {**item, "sim": "nano"}, {**item, "sim": ["esim"]}, {**item, "grade": "new"}, {**item, "grade": {"x": 1}}):
        assert (await client.post("/api/stock", headers=head(), json=bad)).status == 400
    with_sim = await (await client.post("/api/stock", headers=head(), json={**item, "sim": "esim", "grade": "fair"})).json()
    assert (await client.put(f"/api/stock/{with_sim['id']}", headers=head(), json={**item, "sim": "dual", "grade": "good"})).status == 200
    stored = {i["id"]: (i["sim"], i["grade"]) for i in (await (await client.get("/api/stock", headers=head())).json())["items"]}
    assert stored == {item_id: ("", ""), with_sim["id"]: ("dual", "good")}
    sims = (await (await client.get("/api/options", headers=head())).json())["sims"]
    assert [s["key"] for s in sims] == ["sim", "sim_esim", "esim", "dual"] and sims[1]["title"] == "SIM + eSIM"
    grades = (await (await client.get("/api/options", headers=head())).json())["grades"]
    assert [g["title"] for g in grades] == ["Удовлетворительное", "Хорошее", "Отличное"]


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


@pytest.mark.asyncio
async def test_app_offers_two_cities_and_takes_the_new_ones(api):
    client, _, _ = api
    options = await (await client.get("/api/options", headers=head())).json()
    assert options["cities"] == [{"key": "krasnodar", "title": "Краснодар"}, {"key": "moskva", "title": "Москва"}]
    assert (await client.post("/api/city", headers=head(), json={"city": "moskva"})).status == 200
    assert userbot.users.city(1) == "moskva"
    assert (await client.post("/api/city", headers=head(), json={"city": "moskva_i_mo"})).status == 400
    assert (await client.post("/api/city", headers=head(), json={"city": "sankt-peterburg"})).status == 400
    assert (await client.post("/api/city", headers=head(), json={"city": "stavropol"})).status == 400
    me = await (await client.get("/api/me", headers=head())).json()
    assert me["city"] == "moskva"
    made = await client.post("/api/searches", headers=head(), json={"filters": {**FILTERS, "cities": ["krasnodar", "moskva"]}})
    assert made.status == 200 and userbot.users.searches(1)[0]["filters"].cities == {"moskva"}
    market = await (await client.get("/api/market?model=13+Pro&storage=128&city=moskva", headers=head())).json()
    assert market["city_title"] == "Москва" and [o["city"] for o in market["others"]] == ["krasnodar"]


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
async def test_tester_and_admin_see_who_they_are(api):
    client, _, _ = api
    me = await (await client.get("/api/me", headers=head())).json()
    assert me["role_title"] == "С доступом" and me["limits"]["searches"] == 1 and me["admin"] is False
    admin = await (await client.get("/api/me", headers=head(99))).json()
    assert admin["role_title"] == "Админ" and admin["admin"] is True and admin["access"] is True
    assert admin["limits"] == me["limits"] == {"searches": 1, "cities": 1, "note": "Один поиск по вашему городу"}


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
async def test_stock_has_a_limit_per_person(api, monkeypatch):
    client, _, _ = api
    await client.get("/api/me", headers=head())
    monkeypatch.setattr(webapp, "MAX_STOCK", 2)
    item = {"title": "Телефон", "buy_price": 1000}
    statuses = [(await client.post("/api/stock", headers=head(), json=item)).status for _ in range(3)]
    assert statuses == [200, 200, 400]


@pytest.mark.asyncio
async def test_api_answers_are_never_cached(api):
    client, _, _ = api
    assert (await client.get("/api/me", headers=head())).headers["Cache-Control"] == "no-store"


@pytest.mark.asyncio
async def test_editing_a_sold_item_in_the_app_keeps_the_sale(api):
    client, _, _ = api
    item = {"title": "iPhone 13 Pro", "model": "13 Pro", "storage_gb": 128, "buy_price": 30000}
    item_id = (await (await client.post("/api/stock", headers=head(), json=item)).json())["id"]
    assert (await client.post(f"/api/stock/{item_id}/sell", headers=head(), json={"price": 41000})).status == 200
    edit = {**item, "title": "Синий 13 Pro", "note": "без коробки"}
    assert (await client.put(f"/api/stock/{item_id}", headers=head(), json=edit)).status == 200
    edited = (await (await client.get("/api/stock", headers=head())).json())["items"][0]
    assert edited["status"] == "sold" and edited["sold_price"] == 41000 and edited["title"] == "Синий 13 Pro"
    assert edited["note"] == "без коробки" and (await (await client.get("/api/deals?period=all", headers=head())).json())["count"] == 1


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


@pytest.mark.asyncio
async def test_sale_price_is_fixed_in_place_and_keeps_the_sale_date(api):
    client, _, db = api
    item = {"title": "iPhone 13 Pro", "model": "13 Pro", "storage_gb": 128, "buy_price": 30000}
    item_id = (await (await client.post("/api/stock", headers=head(), json=item)).json())["id"]
    assert (await client.post(f"/api/stock/{item_id}/sell", headers=head(), json={"price": 41000})).status == 200
    db.execute("UPDATE stock_items SET sold_at='2026-10-05T12:00:00' WHERE id=?", (item_id,))
    assert (await (await client.get("/api/deals?period=all", headers=head())).json())["profit"] == 11000
    for bad in (-1, "40000", 1.5, True):
        assert (await client.put(f"/api/stock/{item_id}", headers=head(), json={**item, "sold_price": bad})).status == 400, bad
    assert (await client.put(f"/api/stock/{item_id}", headers=head(), json={**item, "sold_price": 39000})).status == 200
    deals = await (await client.get("/api/deals?period=all", headers=head())).json()
    assert deals["profit"] == 9000 and deals["turnover"] == 39000 and deals["step"] == "month"
    assert deals["items"][0]["sold_at"] == "2026-10-05T12:00:00" and deals["chart"] == [{"day": "2026-10", "profit": 9000}]
    assert (await client.put(f"/api/stock/{item_id}", headers=head(), json={**item, "note": "без чека"})).status == 200
    assert (await (await client.get("/api/deals?period=all", headers=head())).json())["profit"] == 9000
    held = (await (await client.post("/api/stock", headers=head(), json=item)).json())["id"]
    assert (await client.put(f"/api/stock/{held}", headers=head(), json={**item, "sold_price": 50000})).status == 200
    stored = {i["id"]: (i["status"], i["sold_price"]) for i in (await (await client.get("/api/stock", headers=head())).json())["items"]}
    assert stored == {item_id: ("sold", 39000), held: ("stock", None)}
    assert (await client.put(f"/api/stock/{item_id}", headers=head(2), json={**item, "sold_price": 1})).status == 404


@pytest.mark.asyncio
async def test_purchase_price_is_required_but_zero_is_allowed(api):
    client, _, _ = api
    for body in ({"title": "Телефон"}, {"title": "Телефон", "buy_price": ""}, {"title": "Телефон", "buy_price": None}):
        answer = await client.post("/api/stock", headers=head(), json=body)
        assert answer.status == 400 and (await answer.json())["error"] == "Укажите цену покупки", body
    gift = await client.post("/api/stock", headers=head(), json={"title": "Подарок", "buy_price": 0})
    assert gift.status == 200
    gift_id = (await gift.json())["id"]
    answer = await client.put(f"/api/stock/{gift_id}", headers=head(), json={"title": "Подарок"})
    assert answer.status == 400 and (await answer.json())["error"] == "Укажите цену покупки"
    assert [i["buy_price"] for i in (await (await client.get("/api/stock", headers=head())).json())["items"]] == [0]


@pytest.mark.asyncio
async def test_imei_check_digit_and_duplicate_warning(api):
    client, _, db = api
    item = {"title": "iPhone 13", "model": "13", "storage_gb": 128, "buy_price": 30000}
    for typo in ("350766430875826", "35 076643-0875826", "111111111111111"):
        answer = await client.post("/api/stock", headers=head(), json={**item, "imei": typo})
        assert answer.status == 400 and (await answer.json())["error"] == "IMEI не сходится: проверьте цифры", typo
    first = await client.post("/api/stock", headers=head(), json={**item, "title": "Первый", "imei": "35 076643-0875825"})
    assert first.status == 200
    first = await first.json()
    assert "warning" not in first
    second = await client.post("/api/stock", headers=head(), json={**item, "title": "Второй", "imei": "350766430875825"})
    assert second.status == 200
    second = await second.json()
    assert second["warning"] == "Такой IMEI уже на складе: «Первый»"
    other = await (await client.post("/api/stock", headers=head(2), json={**item, "imei": "350766430875825"})).json()
    assert "warning" not in other
    edit = await client.put(f"/api/stock/{first['id']}", headers=head(), json={**item, "title": "Первый", "imei": "350766430875825"})
    assert edit.status == 200 and await edit.json() == {"ok": True, "warning": "Такой IMEI уже на складе: «Второй»"}
    assert (await client.post(f"/api/stock/{first['id']}/sell", headers=head(), json={"price": 40000})).status == 200
    assert (await client.delete(f"/api/stock/{second['id']}", headers=head())).status == 200
    third = await (await client.post("/api/stock", headers=head(), json={**item, "imei": "350766430875825"})).json()
    assert "warning" not in third
    edit = await client.put(f"/api/stock/{first['id']}", headers=head(), json={**item, "title": "Первый", "imei": "350766430875825"})
    assert edit.status == 200 and await edit.json() == {"ok": True}
    db.execute("INSERT INTO stock_items(user_id, title, buy_price, bought_at, imei) VALUES(1, 'Старый', 5000, '2026-11-01T10:00:00', '111111111111111')")
    legacy = db.execute("SELECT MAX(id) FROM stock_items").fetchone()[0]
    assert (await client.put(f"/api/stock/{legacy}", headers=head(), json={**item, "title": "Старый", "imei": "111 111 111 111 111"})).status == 200
    answer = await client.put(f"/api/stock/{legacy}", headers=head(), json={**item, "title": "Старый", "imei": "111111111111112"})
    assert answer.status == 400 and (await answer.json())["error"] == "IMEI не сходится: проверьте цифры"
    assert (await client.put(f"/api/stock/{legacy}", headers=head(), json={**item, "title": "Старый", "imei": ""})).status == 200
    assert (await client.put(f"/api/stock/{legacy}", headers=head(), json={**item, "title": "Старый", "imei": "111111111111111"})).status == 400


@pytest.mark.asyncio
async def test_me_offers_one_plan_with_prices_and_the_city(api):
    client, _, _ = api
    me = await (await client.get("/api/me", headers=head())).json()
    assert me["plans"] == [{"code": "day", "title": "1 день", "days": 1, "price": 49, "old_price": None}, {"code": "week", "title": "1 неделя", "days": 7, "price": 159, "old_price": None},
                           {"code": "month", "title": "1 месяц", "days": 30, "price": 299, "old_price": None}]
    assert me["sale_until"] is None
    assert me["plan_title"] == "Поиск объявлений" and me["city"] is None
    assert not any(key in me["sub"] for key in ("tier", "tier_title", "tier_fixed"))
    userbot.users.set_city(1, "moskva")
    assert (await (await client.get("/api/me", headers=head())).json())["city"] == "moskva"


@pytest.mark.asyncio
async def test_city_is_saved_and_unknown_city_is_refused(api):
    client, _, _ = api
    saved = await client.post("/api/city", headers=head(), json={"city": "moskva"})
    assert saved.status == 200 and userbot.users.city(1) == "moskva"
    assert (await (await client.get("/api/me", headers=head())).json())["city"] == "moskva"
    for bad in ({"city": "moscow"}, {"city": ""}, {"city": None}, {"city": ["krasnodar"]}, {}):
        answer = await client.post("/api/city", headers=head(), json=bad)
        assert answer.status == 400, bad
    assert userbot.users.city(1) == "moskva" and userbot.users.city(2) is None


@pytest.mark.asyncio
async def test_invoice_takes_plan_and_promo_and_refuses_an_unknown_term(api, monkeypatch):
    client, _, _ = api
    links = []

    async def link(bot, uid, plan, promo):
        links.append((uid, plan, promo))
        return "https://t.me/invoice/x"

    monkeypatch.setattr(userbot, "invoice_link", link)
    monkeypatch.setattr(settings, "payment_currency", "XTR")
    userbot.billing.set_sales_open(True)
    ok = await client.post("/api/invoice", headers=head(), json={"plan": "week", "promo": None, "offer": True})
    assert ok.status == 200 and (await ok.json()) == {"link": "https://t.me/invoice/x"} and links == [(1, "week", "")]
    for body in ({"plan": "two"}, {"plan": "forever"}, {"plan": None}, {"plan": ["week"]}, {"tier": "pro"}):
        answer = await client.post("/api/invoice", headers=head(), json={**body, "offer": True})
        assert answer.status == 400 and (await answer.json())["error"] == "Проверьте срок", body
    assert links == [(1, "week", "")]


@pytest.mark.asyncio
async def test_invoice_needs_the_offer_and_records_the_acceptance(api, monkeypatch):
    client, _, db = api
    links = []

    async def link(bot, uid, plan, promo):
        links.append(uid)
        return "https://t.me/invoice/x"

    monkeypatch.setattr(userbot, "invoice_link", link)
    monkeypatch.setattr(settings, "payment_currency", "XTR")
    userbot.billing.set_sales_open(True)
    for body in ({"plan": "week"}, {"plan": "week", "offer": False}, {"plan": "week", "offer": "yes"}, {"plan": "week", "offer": 1}):
        answer = await client.post("/api/invoice", headers=head(), json=body)
        assert answer.status == 400 and (await answer.json())["error"] == "Примите условия оферты", body
    assert links == [] and db.execute("SELECT offer_at FROM users WHERE id=1").fetchone()[0] is None
    ok = await client.post("/api/invoice", headers=head(), json={"plan": "week", "offer": True})
    assert ok.status == 200 and links == [1]
    assert datetime.fromisoformat(db.execute("SELECT offer_at FROM users WHERE id=1").fetchone()[0]) <= datetime.now()
    assert db.execute("SELECT offer_at FROM users WHERE id=2").fetchone()[0] is None


@pytest.mark.asyncio
async def test_old_price_is_shown_only_when_higher_and_reaches_the_app_and_info(api):
    client, _, _ = api
    b = userbot.billing
    assert b.old_price("month") is None
    b.set_old_price("month", 449)
    assert b.old_price("month") == 449 and b.price("month") == 299
    b.set_old_price("week", 159)
    b.set_old_price("day", 10)
    b.set_old_price("two", 999)
    assert b.old_price("week") is None and b.old_price("day") is None and b.old_price("two") is None and b.setting("old_price_two") is None
    me = await (await client.get("/api/me", headers=head())).json()
    assert {p["code"]: p["old_price"] for p in me["plans"]} == {"day": None, "week": None, "month": 449}
    assert {p["code"]: p["price"] for p in me["plans"]}["month"] == 299
    info = await (await client.get("/info")).text()
    assert "<s>449 ₽</s>" in info and "299 ₽" in info and "<s>159" not in info
    b.set_old_price("month", None)
    assert b.old_price("month") is None and b.setting("old_price_month") is None
    assert "<s>" not in await (await client.get("/info")).text()


@pytest.mark.asyncio
async def test_sale_ends_at_sale_until_and_the_price_returns(api, monkeypatch):
    client, _, _ = api
    b = userbot.billing
    b.set_price("month", 349)
    b.set_old_price("month", 449)
    b.set_sale_until(datetime(2027, 1, 1))
    assert b.sale_until() == datetime(2027, 1, 1)
    before, after = datetime(2026, 12, 31, 23, 59), datetime(2027, 1, 1)
    assert (b.price("month", before), b.old_price("month", before)) == (349, 449)
    assert (b.price("month", after), b.old_price("month", after)) == (449, None)
    assert b.price("week", after) == b.base_price("week") and b.final_price("month", "", 1, after) == 449
    assert b.sale_label_until(before) == "2027-01-01T00:00:00" and b.sale_label_until(after) is None
    monkeypatch.setattr(userbot, "datetime", type("D", (datetime,), {"now": staticmethod(lambda: before)}))
    userbot.billing.set_sales_open(True)
    monkeypatch.setattr(settings, "payment_currency", "RUB")
    payload = "sub:month:search:"
    assert userbot.checkout_error(1, payload, 34900, "RUB") is None
    monkeypatch.setattr(userbot, "datetime", type("D", (datetime,), {"now": staticmethod(lambda: after)}))
    assert userbot.checkout_error(1, payload, 34900, "RUB") == userbot.PRICE_CHANGED
    assert userbot.checkout_error(1, payload, 44900, "RUB") is None
    b.set_sale_until(None)
    assert b.sale_until() is None and b.old_price("month", after) == 449 and b.price("month", after) == 349


@pytest.mark.asyncio
async def test_sale_label_reaches_the_app_and_the_public_pages(api):
    client, _, _ = api
    b = userbot.billing
    b.set_old_price("month", 449)
    b.set_sale_until(datetime.now() + timedelta(days=3))
    me = await (await client.get("/api/me", headers=head())).json()
    assert me["sale_until"] and "Акция до" in await (await client.get("/info")).text()
    b.set_sale_until(datetime(2099, 1, 1))
    assert "Акция до 1 января" in await (await client.get("/info")).text()
    b.set_sale_until(datetime.now() - timedelta(days=1))
    me = await (await client.get("/api/me", headers=head())).json()
    info = await (await client.get("/info")).text()
    assert me["sale_until"] is None and "Акция" not in info and "<s>" not in info and "449 ₽" in info


@pytest.mark.asyncio
async def test_home_without_version_is_the_public_info_page_and_with_it_the_app(api, monkeypatch):
    client, _, _ = api
    monkeypatch.setattr(settings, "seller_name", "Иванов Иван Иванович")
    monkeypatch.setattr(settings, "contact_email", "help@example.test")
    plain = await client.get("/")
    text = await plain.text()
    assert plain.status == 200 and "Иванов Иван Иванович" in text and "49 ₽" in text and 'src="info.js"' in text and 'id="app"' not in text
    assert "telegram-web-app.js" in text and "<script>" not in text
    assert await (await client.get("/info")).text() == text
    app = await (await client.get("/?v=1")).text()
    assert 'id="app"' in app and "app.js?v=" in app
    assert (await client.get("/info.js")).status == 200
    page = await (await client.get("/info")).text()
    assert "до 10 рабочих дней" in page and "тем же способом" in page and "на e-mail help@example.test" in page
    assert "статье 782" in page and "статье 32" in page and "разделе 6" in page and "не возвращаются" not in page


@pytest.mark.asyncio
async def test_admin_sales_lists_the_old_price(api, monkeypatch):
    client, _, _ = api
    monkeypatch.setattr(settings, "admin_ids", {99})
    await client.get("/api/me", headers=head(99))
    userbot.billing.set_old_price("month", 449)
    sales = await (await client.get("/api/admin/sales", headers=head(99))).json()
    assert {p["code"]: p["old_price"] for p in sales["plans"]} == {"day": None, "week": None, "month": 449}


@pytest.mark.asyncio
async def test_searching_needs_a_subscription_or_access_but_deleting_does_not(api):
    client, _, _ = api
    userbot.billing.set_sales_open(True)
    userbot.users.touch(7, "", "")
    assert not userbot.receives(7)
    refused = await client.post("/api/searches", headers=head(7), json={"filters": FILTERS})
    assert refused.status == 400 and (await refused.json())["error"] == "Поиск объявлений доступен по подписке"
    assert userbot.users.searches(7) == []
    sid = userbot.users.add_search(7, "Старый", Filters())
    changed = await client.put(f"/api/searches/{sid}", headers=head(7), json={"name": "Новый", "filters": FILTERS})
    assert changed.status == 400 and (await changed.json())["error"] == "Поиск объявлений доступен по подписке"
    assert userbot.users.searches(7)[0]["name"] == "Старый"
    assert (await client.post(f"/api/searches/{sid}/active", headers=head(7), json={"active": False})).status == 200
    assert (await client.delete(f"/api/searches/{sid}", headers=head(7))).status == 200
    assert userbot.users.searches(7) == []
    userbot.billing.grant(7, 7, 99, datetime.now())
    assert userbot.receives(7)
    made = await client.post("/api/searches", headers=head(7), json={"filters": FILTERS})
    assert made.status == 200
    assert (await client.put(f"/api/searches/{(await made.json())['id']}", headers=head(7), json={"name": "Ок", "filters": FILTERS})).status == 200


@pytest.mark.asyncio
async def test_sales_prices_are_one_per_term_and_a_tier_is_refused(api, monkeypatch):
    client, _, _ = api
    monkeypatch.setattr(settings, "admin_ids", {99})
    await client.get("/api/me", headers=head(99))
    h = head(99)
    sales = await (await client.get("/api/admin/sales", headers=h)).json()
    assert sales["plan_title"] == "Поиск объявлений" and "tiers" not in sales
    assert [(p["code"], p["price"]) for p in sales["plans"]] == [("day", 49), ("week", 159), ("month", 299)]
    changed = await client.post("/api/admin/sales", headers=h, json={"prices": [{"plan": "week", "rub": 199}, {"plan": "month", "rub": 349}]})
    assert changed.status == 200 and [p["price"] for p in (await changed.json())["plans"]] == [49, 199, 349]
    assert userbot.billing.price("week") == 199
    for bad in ([{"plan": "week", "tier": "pro", "rub": 300}], [{"plan": "two", "rub": 300}], [{"tier": "base", "rub": 300}],
                [{"plan": "day", "rub": 1}] * 4, [{"plan": "day", "rub": 0}], [{"plan": 5, "rub": 10}]):
        answer = await client.post("/api/admin/sales", headers=h, json={"prices": bad})
        assert answer.status == 400, bad
    assert [userbot.billing.price(code) for code in ("day", "week", "month")] == [49, 199, 349]


PAGES = ("/info",)


@pytest.mark.asyncio
async def test_public_pages_open_without_login_and_show_prices_and_seller(api, monkeypatch):
    client, _, _ = api
    monkeypatch.setattr(settings, "seller_name", "Иванов Иван Иванович")
    monkeypatch.setattr(settings, "seller_inn", "123456789012")
    monkeypatch.setattr(settings, "contact_email", "help@example.test")
    monkeypatch.setattr(settings, "seller_phone", "+7 000 000-00-00")
    monkeypatch.setattr(settings, "seller_city", "Тестоград")
    userbot.billing.set_price("week", 199)
    for path in PAGES:
        answer = await client.get(path)
        text = await answer.text()
        assert answer.status == 200 and answer.content_type == "text/html" and "script-src 'self';" in answer.headers["Content-Security-Policy"], path
        assert "Иванов Иван Иванович" in text and "123456789012" in text and "help@example.test" in text, path
        assert "+7 000 000-00-00" in text and "Город: Тестоград" in text, path
        for doc in ("/privacy", "/consent"):
            assert f'href="{doc}"' in text[text.index('<footer class="site-foot">'):], (path, doc)
        assert "/consent-mailing" not in text and "рассылк" not in text, path
        assert path != "/info" or "Самозанятый Иванов Иван Иванович" in text
        foot = text[text.index('<footer class="site-foot">'):]
        assert "Самозанятый Иванов Иван Иванович · ИНН 123456789012 · г. Тестоград" in foot, path
        assert "Телефон: +7 000 000-00-00 · E-mail: help@example.test" in foot, path
        assert "{{" not in text and "[" not in text and "Уровень" not in text and "Базовый" not in text, path
        assert ("<script" not in text or path == "/info" and text.count("<script") == 2) and 'href="info.css"' in text
    info = await (await client.get("/info")).text()
    assert "Поиск объявлений" in info and "49 ₽" in info and "199 ₽" in info and "299 ₽" in info
    assert "Все функции бота." in info and "поиск по выбранному" not in info and "до 10 поисков" not in info
    assert "https://t.me/YourIphoneBot" in info and 'href="/oferta"' in info and 'href="/privacy"' in info
    assert "Робокасс" not in info and "Платёж принимает сервис ЮKassa." in info and "Мой налог" in info and "Самозанятый" in info and "налога на профессиональный доход" in info
    assert "не возвращаются" not in info and "1 день (24 часа)" in info and "1 неделя (7 дней)" in info and "1 месяц (30 дней)" in info
    assert "QR-коду" in info and "СБП" in info and "картой" not in info and "автопродления нет" in info
    assert (await client.get("/oferta")).content_type == "application/pdf"
    assert (await client.get("/info.css")).status == 200


@pytest.mark.asyncio
async def test_public_pages_skip_empty_seller_lines(api, monkeypatch):
    client, _, _ = api
    for name in ("seller_name", "seller_inn", "contact_email", "seller_phone", "seller_city"):
        monkeypatch.setattr(settings, name, "")
    info = await (await client.get("/info")).text()
    assert "Исполнитель:" not in info and "ИНН:" not in info and "Телефон:" not in info and "E-mail:" not in info and "mailto:" not in info
    assert "{{" not in info and "49 ₽" in info and "@YourIphoneBot" in info
    for path in ("/oferta", "/privacy", "/consent"):
        assert (await client.get(path)).status == 200


def test_telegram_script_comes_from_our_server_not_telegram_org():
    for name in ("index.html", "info.html"):
        text = (webapp.ROOT / name).read_text(encoding="utf-8")
        assert '<script src="telegram-web-app.js"></script>' in text and "telegram.org/js" not in text, name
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
