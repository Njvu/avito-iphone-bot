import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from bot import control, userbot, webapp
from bot.config import settings
from bot.matching import Filters
from bot.monitor import BROWSER_PAUSE_KEY
from test_webapp import api, head  # noqa: F401

ADMIN = 99
OTHER_OWNER = 7


@pytest.fixture(autouse=True)
def owner(monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {ADMIN})


@pytest.fixture
def helper(monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {OTHER_OWNER})
ENDPOINTS = (("get", "/api/admin/overview"), ("post", "/api/admin/pause"), ("get", "/api/admin/people"),
             ("get", "/api/admin/people/1"), ("post", "/api/admin/people/1"), ("post", "/api/admin/export"))


class FakeStore:
    def __init__(self):
        self.state = {"paused": "0", BROWSER_PAUSE_KEY: str(datetime.now().timestamp() + 600)}

    def get_state(self, key, default=None):
        return self.state.get(key, default)

    def set_state(self, key, value):
        self.state[key] = str(value)

    def sent_count(self, hours):
        return 3 if hours == 1 else 10


class FakeMonitor:
    def __init__(self):
        self.status = {"last_check": datetime.now() - timedelta(seconds=5), "account": True}

    def count(self, kind):
        return 2 if kind == "block" else 0


@pytest.fixture
def ops(monkeypatch):
    sent = []

    async def broadcast(bot, text, skip=None):
        sent.append(text)
        return 1, 1

    context = SimpleNamespace(store=FakeStore(), monitor=FakeMonitor())
    monkeypatch.setattr(control, "ctx", context, raising=False)
    monkeypatch.setattr(control, "broadcast", broadcast)
    return context, sent


async def visit(client, uid):
    await client.get("/api/me", headers=head(uid))
    userbot.users.touch(uid, "Имя", "nick", False)


@pytest.mark.asyncio
async def test_only_admins_reach_admin_endpoints(api, ops):
    client, _, _ = api
    await visit(client, 1)
    me = await (await client.get("/api/me", headers=head())).json()
    assert me["admin"] is False
    for method, path in ENDPOINTS:
        assert (await getattr(client, method)(path, headers=head(), json={})).status == 403, path
    assert (await client.get("/api/admin/overview")).status == 401
    assert (await (await client.get("/api/me", headers=head(ADMIN))).json())["admin"] is True
    userbot.users.set_role(ADMIN, "blocked")
    assert (await (await client.get("/api/me", headers=head(ADMIN))).json())["admin"] is False


@pytest.mark.asyncio
async def test_every_admin_route_refuses_non_admins_and_anonymous(api, ops):
    client, app, _ = api
    await visit(client, 1)
    routes = {(r.method, re.sub(r"\{[^}]+\}", "1", r.resource.canonical)) for r in app.app.router.routes()
              if r.method != "HEAD" and r.resource.canonical.startswith("/api/admin")}
    assert len(routes) >= len(ENDPOINTS)
    app.ips = webapp.IpGate(3 * len(routes), 60)
    for method, path in sorted(routes):
        assert path.startswith("/api/admin/")
        assert (await client.request(method, path, headers=head(), json={})).status == 403, (method, path)
        assert (await client.request(method, path, json={})).status == 401, (method, path)


def test_section_routes_stay_under_admin_prefix():
    for section in webapp.ADMIN_SECTIONS:
        for method, path, handler in section.ROUTES:
            assert method in ("GET", "POST", "PUT", "DELETE") and path.startswith("/api/admin/") and callable(handler)


@pytest.mark.asyncio
async def test_overview_and_pause(api, ops):
    client, _, _ = api
    context, sent = ops
    await visit(client, ADMIN)
    data = await (await client.get("/api/admin/overview", headers=head(ADMIN))).json()
    search = data["search"]
    assert search["paused"] is False and search["browser"] is True and search["posts_hour"] == 3 and search["blocks_hour"] == 2
    assert 4 <= search["last_check_sec"] <= 60 and search["account"] is True
    assert data["users"] == {"total": 3, "access": 3, "paid": 0, "trial": 0, "free": 3, "paused": 0, "blocked": 0, "expired": 0}
    assert set(data) == {"search", "users", "support", "owner", "money", "sales_open", "payments_on", "autodelete", "erasures"} and data["owner"] is True
    assert data["autodelete"]["hours"] == 0 and [c["title"] for c in data["autodelete"]["choices"]] == ["Выкл", "1 ч", "6 ч", "24 ч"]
    assert data["support"] == {"open": 0} and search["captcha"] is False
    context.monitor.status["captcha_wait"] = True
    waiting = await (await client.get("/api/admin/overview", headers=head(ADMIN))).json()
    assert waiting["search"]["captcha"] is True
    assert (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": "yes"})).status == 400
    paused = await (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": True})).json()
    assert paused["search"]["paused"] is True and context.store.state[BROWSER_PAUSE_KEY] == "" and not sent
    context.store.state[control.MAINTENANCE_KEY] = "1"
    resumed = await (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": False})).json()
    assert resumed["search"]["paused"] is False and sent == [control.RESUMED_TEXT] and context.store.state[control.MAINTENANCE_KEY] == ""


@pytest.mark.asyncio
async def test_overview_resume_tells_every_user_after_a_mass_announcement(api, ops, monkeypatch):
    client, _, _ = api
    context, sent = ops
    mailed = []

    def mail_everyone(bot, text, skip):
        mailed.append((text, skip))
        return 2

    monkeypatch.setattr(control, "mail_everyone", mail_everyone)
    await visit(client, ADMIN)
    context.store.state.update({"paused": "1", control.MAINTENANCE_KEY: control.MAINTENANCE_ALL})
    resumed = await (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": False})).json()
    assert resumed["search"]["paused"] is False and sent == [control.RESUMED_TEXT] and mailed == [(control.RESUMED_TEXT, ADMIN)]
    assert context.store.state[control.MAINTENANCE_KEY] == ""
    await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": True})
    await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": False})
    assert sent == [control.RESUMED_TEXT] and len(mailed) == 1


@pytest.mark.asyncio
async def test_people_search_card_and_actions(api, ops):
    client, app, _ = api
    await visit(client, 3)
    await visit(client, ADMIN)
    listed = await (await client.get("/api/admin/people", headers=head(ADMIN))).json()
    assert listed["items"][0]["id"] == ADMIN and listed["found"] == 4
    assert listed["counts"] == {"total": 4, "access": 3, "paid": 0, "trial": 0, "free": 3, "paused": 0, "blocked": 0, "expired": 0}
    by_nick = await (await client.get("/api/admin/people?q=%40nick", headers=head(ADMIN))).json()
    assert by_nick["found"] == 2
    assert (await client.get("/api/admin/people?q=%C2%B2", headers=head(ADMIN))).status == 200
    by_id = await (await client.get("/api/admin/people?q=3", headers=head(ADMIN))).json()
    assert [p["id"] for p in by_id["items"]] == [3] and by_id["items"][0]["status"] == "guest"
    assert by_id["items"][0]["status_title"] == "Без доступа"
    assert (await client.get("/api/admin/people/5", headers=head(ADMIN))).status == 404
    assert (await client.post("/api/admin/people/5", headers=head(ADMIN), json={"action": "open"})).status == 404

    async def act(uid, action):
        response = await client.post(f"/api/admin/people/{uid}", headers=head(ADMIN), json={"action": action})
        assert response.status == 200, action
        return await response.json()

    card = (await (await client.get("/api/admin/people/3", headers=head(ADMIN))).json())
    assert set(card) == {"id", "name", "username", "status", "status_title", "joined_at", "seen_at", "role", "onboarded", "paused",
                         "admin", "owner", "finds", "searches", "access_until", "trial_used", "ends_at", "sub_active",
                         "payments", "paid_rub"}
    opened = await act(3, "open")
    assert opened["result"] == "Доступ открыт навсегда" and opened["person"]["status"] == "member" and opened["person"]["status_title"] == "С доступом навсегда"
    assert userbot.users.get(3)["role"] == "tester" and userbot.has_access(3)
    assert app.bot.photos[-1] == (3, userbot.ACCESS_OPENED)
    closed = await act(3, "close")
    assert closed["result"] == "Доступ закрыт" and closed["person"]["status"] == "guest" and userbot.users.get(3)["role"] == "guest"
    assert not userbot.has_access(3) and len(app.bot.photos) == 1
    for bad in ({"action": "g8"}, {"action": "x"}, {"action": {"x": 1}}, {"action": None}, {}):
        assert (await client.post("/api/admin/people/3", headers=head(ADMIN), json=bad)).status == 400, bad
    for action in ("block", "close"):
        refused = await act(ADMIN, action)
        assert "нельзя" in refused["result"] and refused["person"]["status"] == "admin" and userbot.has_access(ADMIN)
    blocked = await act(3, "block")
    assert blocked["person"]["status"] == "blocked" and userbot.users.get(3)["role"] == "blocked"
    for action in ("open", "close"):
        assert (await act(3, action))["result"] == "Сначала снимите блок" and userbot.users.get(3)["role"] == "blocked"
    assert (await act(3, "unblock"))["person"]["status"] == "guest"
    await act(1, "close")
    assert not userbot.has_access(1) and userbot.users.get(1)["role"] == "guest"
    granted = await act(3, "g7")
    assert granted["result"].startswith("Подписка до") and granted["person"]["status"] == "paid" and granted["person"]["sub_active"]
    revoked = await act(3, "rev")
    assert revoked["result"] == "Подписка забрана" and revoked["person"]["status"] == "ended" and not revoked["person"]["sub_active"]


@pytest.mark.asyncio
async def test_admin_who_is_not_an_owner_gets_no_money_and_no_sales(api, ops, helper):
    client, app, _ = api
    await visit(client, ADMIN)
    await visit(client, 3)
    me = await (await client.get("/api/me", headers=head(ADMIN))).json()
    assert me["admin"] is True and me["owner"] is False
    assert "owner" not in await (await client.get("/api/me", headers=head(1))).json()
    data = await (await client.get("/api/admin/overview", headers=head(ADMIN))).json()
    assert set(data) == {"search", "users", "support", "owner", "autodelete", "erasures"} and data["owner"] is False
    paused = await (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": True})).json()
    assert set(paused) == {"search", "users", "support", "owner", "autodelete", "erasures"} and paused["search"]["paused"] is True
    card = await (await client.get("/api/admin/people/3", headers=head(ADMIN))).json()
    assert not {"payments", "paid_rub", "trial_used"} & set(card) and card["grant_left"] == 30
    for method, path, body in (("get", "/api/admin/sales", None), ("post", "/api/admin/sales", {"open": True}),
                               ("post", "/api/admin/promos", {"code": "START", "percent": 20}),
                               ("delete", "/api/admin/promos/START", None), ("post", "/api/admin/export", {})):
        response = await getattr(client, method)(path, headers=head(ADMIN), json=body)
        assert response.status == 403, path
        assert (await getattr(client, method)(path, json=body)).status == 401, path
    assert not userbot.billing.sales_open() and userbot.billing.promos() == [] and not app.bot.documents


@pytest.mark.asyncio
async def test_owner_sees_sales_and_money(api, ops):
    client, _, _ = api
    await visit(client, ADMIN)
    me = await (await client.get("/api/me", headers=head(ADMIN))).json()
    assert me["owner"] is True
    sales = await (await client.get("/api/admin/sales", headers=head(ADMIN))).json()
    assert {"open", "plans", "promos"} <= set(sales)
    changed = await (await client.post("/api/admin/sales", headers=head(ADMIN), json={"open": True})).json()
    assert changed["open"] is True and userbot.billing.sales_open()


@pytest.mark.asyncio
async def test_admin_who_is_not_an_owner_grants_days_but_cannot_manage_access_or_revoke(api, ops, helper):
    client, app, _ = api
    await visit(client, ADMIN)
    await visit(client, 3)

    async def post(uid, body):
        return await client.post(f"/api/admin/people/{uid}", headers=head(ADMIN), json=body)

    for body in ({"action": "open"}, {"action": "open30"}, {"action": "days", "days": 5}, {"action": "close"}, {"action": "rev"}):
        assert (await post(3, body)).status == 403, body
        assert (await post(1, body)).status == 403, body
    assert userbot.users.get(3)["role"] == "guest" and userbot.users.get(1)["role"] == "tester" and not app.bot.photos
    granted = await (await post(3, {"action": "g7"})).json()
    assert granted["result"].startswith("Подписка до") and granted["person"]["sub_active"] and granted["person"]["grant_left"] == 23
    assert "payments" not in granted["person"]
    assert (await post(3, {"action": "rev"})).status == 403 and userbot.billing.get(3).active(datetime.now())
    blocked = await (await post(3, {"action": "block"})).json()
    assert blocked["person"]["status"] == "blocked"
    assert (await (await post(3, {"action": "unblock"})).json())["person"]["status"] == "paid"


@pytest.mark.asyncio
async def test_admin_grants_are_limited_to_thirty_days_a_month(api, ops, helper):
    client, _, db = api
    await visit(client, ADMIN)
    await visit(client, 3)

    async def grant(days):
        response = await client.post("/api/admin/people/3", headers=head(ADMIN), json={"action": f"g{days}"})
        assert response.status == 200
        return (await response.json())["result"]

    async def card():
        return await (await client.get("/api/admin/people/3", headers=head(ADMIN))).json()

    fresh = await card()
    assert fresh["grant_left"] == 30 and fresh["grant_frees"] is None
    assert (await grant(7)).startswith("Подписка до") and (await grant(7)).startswith("Подписка до")
    assert await grant(30) == "Можно выдать ещё 16 дн."
    half = await card()
    assert half["grant_left"] == 16 and half["grant_frees"] is None
    for _ in range(16):
        assert (await grant(1)).startswith("Подписка до")
    first = datetime.fromisoformat(db.execute("SELECT MIN(at) FROM admin_grants").fetchone()[0])
    assert await grant(1) == f"Лимит 30 дней за месяц исчерпан до {first + timedelta(days=30):%d.%m}"
    spent = await card()
    assert spent["grant_left"] == 0 and spent["grant_frees"] == (first + timedelta(days=30)).isoformat()
    ends = userbot.billing.get(3).ends_at
    assert timedelta(days=29) < ends - datetime.now() <= timedelta(days=30)
    db.execute("UPDATE admin_grants SET at=?", ((datetime.now() - timedelta(days=30, minutes=1)).isoformat(timespec="seconds"),))
    db.commit()
    assert (await grant(30)).startswith("Подписка до")


@pytest.mark.asyncio
async def test_owner_grants_are_not_limited(api, ops):
    client, _, db = api
    await visit(client, ADMIN)
    await visit(client, 3)
    for _ in range(3):
        response = await client.post("/api/admin/people/3", headers=head(ADMIN), json={"action": "g30"})
        assert (await response.json())["result"].startswith("Подписка до")
    assert userbot.billing.get(3).ends_at - datetime.now() > timedelta(days=89)
    assert db.execute("SELECT COUNT(*) FROM admin_grants").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_export_is_for_owners_only(api, ops, monkeypatch):
    client, app, _ = api
    monkeypatch.setattr(settings, "admin_ids", {7})
    await visit(client, ADMIN)
    assert (await client.post("/api/admin/export", headers=head(ADMIN), json={})).status == 403
    assert not app.bot.documents


@pytest.mark.asyncio
async def test_export_sends_the_file_to_the_admin_chat(api, ops):
    client, app, _ = api
    await visit(client, ADMIN)
    assert (await client.post("/api/admin/export", headers=head(ADMIN), json={})).status == 200
    assert app.bot.documents and app.bot.documents[0][0] == ADMIN and app.bot.documents[0][1].endswith(".xlsx")


@pytest.mark.asyncio
async def test_people_filters_sort_and_validation(api, ops):
    client, _, db = api
    now = datetime.now()
    for uid in (3, 4, 5, 6, ADMIN):
        await visit(client, uid)
    userbot.users.set_role(4, "tester")
    userbot.users.set_role(5, "blocked")
    userbot.users.add_search(1, "a", Filters(cities=frozenset({"krasnodar"})))
    userbot.users.add_search(6, "b", Filters(cities=frozenset({"moskva"})))
    userbot.users.add_search(6, "c", Filters(cities=frozenset({"krasnodar"})))
    userbot.users.add_search(3, "d", Filters(cities=frozenset({"moskva"})))
    for uid, joined, seen in ((1, 10, 1), (2, 40, 5), (3, 100, 3)):
        db.execute("UPDATE users SET joined_at=?, seen_at=? WHERE id=?",
                   ((now - timedelta(days=joined)).isoformat(), (now - timedelta(days=seen)).isoformat(), uid))
    db.commit()

    async def ids(query=""):
        response = await client.get(f"/api/admin/people?{query}", headers=head(ADMIN))
        assert response.status == 200, query
        data = await response.json()
        assert data["found"] == len(data["items"]) and set(data) == {"counts", "found", "items"}
        return [p["id"] for p in data["items"]]

    assert sorted(await ids("status=member")) == [1, 2, 4]
    assert sorted(await ids("status=guest")) == [3, 6]
    assert await ids("status=blocked") == [5]
    assert await ids("status=admin") == [ADMIN]
    assert sorted(await ids("city=krasnodar")) == [1, 6]
    assert sorted(await ids("city=moskva")) == [3, 6]
    assert sorted(await ids("joined=7")) == [4, 5, 6, ADMIN]
    assert sorted(await ids("joined=30")) == [1, 4, 5, 6, ADMIN]
    assert sorted(await ids("joined=90")) == [1, 2, 4, 5, 6, ADMIN]
    newest = await ids()
    assert newest == await ids("sort=joined") and newest.index(1) < newest.index(2) < newest.index(3)
    seen = await ids("sort=seen")
    assert seen.index(1) < seen.index(3) < seen.index(2)
    assert await ids("q=3&status=guest") == [3] and await ids("q=3&status=member") == []
    assert await ids("city=krasnodar&status=member&joined=30") == [1]
    assert await ids("status=member&sort=seen&city=krasnodar") == [1]
    counts = (await (await client.get("/api/admin/people", headers=head(ADMIN))).json())["counts"]
    assert counts == {"total": 7, "access": 4, "paid": 0, "trial": 0, "free": 4, "paused": 0, "blocked": 1, "expired": 0}
    for bad in ("status=vip", "status=tester", "status=none", "promo=%21%21", "city=moscow", "city=sankt-peterburg", "city=stavropol",
                "joined=5", "joined=x", "sort=name", "status=member&sort=up"):
        assert (await client.get(f"/api/admin/people?{bad}", headers=head(ADMIN))).status == 400, bad


@pytest.mark.asyncio
async def test_promo_filter_in_people_is_for_owners_only(api, ops, monkeypatch):
    client, _, _ = api
    for uid in (ADMIN, 2):
        await visit(client, uid)
    userbot.billing.add_promo("FRIENDS50", 50)
    userbot.billing.pay("c1", "p1", 2, "week", 25000, "RUB", datetime.now(), promo="FRIENDS50")
    found = await (await client.get("/api/admin/people?promo=FRIENDS50", headers=head(ADMIN))).json()
    assert found["found"] == 1 and [p["id"] for p in found["items"]] == [2]
    monkeypatch.setattr(settings, "admin_ids", {OTHER_OWNER})
    for promo in ("FRIENDS50", "NOPE", "%21%21"):
        response = await client.get(f"/api/admin/people?promo={promo}", headers=head(ADMIN))
        assert response.status == 403 and "владельц" in (await response.json())["error"], promo
    assert (await client.get("/api/admin/people?status=guest", headers=head(ADMIN))).status == 200
    assert (await client.get("/api/admin/people?promo=FRIENDS50")).status == 401


@pytest.mark.asyncio
async def test_person_card_gives_a_month_or_custom_days(api, ops):
    client, app, _ = api
    await visit(client, ADMIN)
    await visit(client, 3)

    async def post(body):
        return await client.post("/api/admin/people/3", headers=head(ADMIN), json=body)

    month = await (await post({"action": "open30"})).json()
    assert month["result"].startswith("Доступ открыт до ") and month["person"]["status"] == "member"
    assert month["person"]["status_title"].startswith("С доступом до ") and month["person"]["access_until"]
    first = datetime.fromisoformat(month["person"]["access_until"])
    custom = await (await post({"action": "days", "days": 10})).json()
    assert datetime.fromisoformat(custom["person"]["access_until"]) - first == timedelta(days=10)
    for bad in ({"action": "days"}, {"action": "days", "days": 0}, {"action": "days", "days": 4000}, {"action": "days", "days": "5"},
                {"action": "days", "days": True}):
        assert (await post(bad)).status == 400, bad
    forever = await (await post({"action": "open"})).json()
    assert forever["person"]["access_until"] is None and forever["person"]["status_title"] == "С доступом навсегда"
    userbot.users.grant(3, 1, datetime.now() - timedelta(days=3))
    expired = await (await client.get("/api/admin/people?status=expired", headers=head(ADMIN))).json()
    assert [item["id"] for item in expired["items"]] == [3] and expired["items"][0]["status_title"] == "Доступ закончился"


@pytest.mark.asyncio
async def test_administrator_cannot_receive_access_or_subscription(api, ops):
    client, app, _ = api
    await visit(client, ADMIN)
    for action in ("g1", "g7", "g30", "open", "open30", "days"):
        response = await client.post(f"/api/admin/people/{ADMIN}", headers=head(ADMIN), json={"action": action, "days": 30})
        assert response.status == 400 and (await response.json())["error"] == "У админа и так полный доступ"
    assert userbot.billing.get(ADMIN) is None and userbot.users.get(ADMIN)["role"] == "guest" and not app.bot.photos


@pytest.mark.asyncio
async def test_people_ending_soon_counts_access_terms(api, ops):
    client, _, db = api
    now = datetime.now()
    for uid in (3, 4, 5, 6, 7, ADMIN):
        await visit(client, uid)
    userbot.users.grant(3, 3, now)
    userbot.users.grant(4, 10, now)
    userbot.billing.grant(5, 5, ADMIN, now)
    userbot.users.grant(6, None, now)
    userbot.billing.grant(7, 1, ADMIN, now)
    userbot.users.set_role(7, "blocked")
    for uid, days in ((1, 6), (2, 5), (6, 4), (ADMIN, 3), (7, 2)):
        db.execute("UPDATE users SET joined_at=? WHERE id=?", ((now - timedelta(days=days)).isoformat(timespec="seconds"), uid))
    db.commit()

    async def ids(query):
        response = await client.get(f"/api/admin/people?{query}", headers=head(ADMIN))
        assert response.status == 200, query
        return [p["id"] for p in (await response.json())["items"]]

    ending = await ids("sort=ends")
    assert ending[:3] == [3, 5, 4] and ending.index(6) > 2
    assert ending == [3, 5, 4, 1, 2, 6, ADMIN, 7]
    assert await ids("status=member&sort=ends") == [3, 4, 1, 2, 6]
    assert await ids("status=paid&sort=ends") == [5]
