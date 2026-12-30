import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from bot import control, webapp
from bot.config import settings
from bot.monitor import BROWSER_PAUSE_KEY
from test_webapp import api, head  # noqa: F401

ADMIN = 99


@pytest.fixture(autouse=True)
def owner(monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {ADMIN})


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


def test_section_routes_stay_under_admin_prefix():
    for section in webapp.ADMIN_SECTIONS:
        for method, path, handler in section.ROUTES:
            assert method in ("GET", "POST", "PUT", "DELETE") and path.startswith("/api/admin/") and callable(handler)


@pytest.fixture
def ops(monkeypatch):
    remote = SimpleNamespace(closed=0)
    remote.close = lambda: setattr(remote, "closed", remote.closed + 1)
    context = SimpleNamespace(store=FakeStore(), monitor=FakeMonitor())
    context.monitor.lanes, context.monitor.remote = [], remote
    monkeypatch.setattr(control, "ctx", context, raising=False)
    return context


@pytest.mark.asyncio
async def test_every_admin_route_refuses_strangers_and_anonymous(api, ops):
    client, app, _ = api
    routes = {(r.method, re.sub(r"\{[^}]+\}", "1", r.resource.canonical)) for r in app.app.router.routes()
              if r.method != "HEAD" and r.resource.canonical.startswith("/api/admin")}
    assert len(routes) >= 20
    for method, path in sorted(routes):
        assert (await client.request(method, path, headers=head(3), json={})).status == 403, (method, path)
        assert (await client.request(method, path, json={})).status == 401, (method, path)


@pytest.mark.asyncio
async def test_added_admin_reaches_only_the_overview_the_pause_and_the_cleaner(api, ops):
    client, app, _ = api
    everyone = {"/api/admin/overview", "/api/admin/pause", "/api/admin/autodelete"}
    for section in webapp.ADMIN_SECTIONS:
        for method, path, _ in section.ROUTES:
            assert path not in everyone
            assert (await client.request(method, path, headers=head(1), json={})).status == 403, (method, path)
    assert (await (await client.get("/api/admin/overview", headers=head(1))).json())["owner"] is False


@pytest.mark.asyncio
async def test_overview_and_pause(api, ops):
    client, _, _ = api
    data = await (await client.get("/api/admin/overview", headers=head(ADMIN))).json()
    search = data["search"]
    assert set(data) == {"search", "owner", "autodelete"} and data["owner"] is True
    assert search["paused"] is False and search["browser"] is True and search["posts_hour"] == 3 and search["blocks_hour"] == 2
    assert 4 <= search["last_check_sec"] <= 60 and search["account"] is True and search["captcha"] is False
    assert data["autodelete"]["hours"] == 0 and [c["title"] for c in data["autodelete"]["choices"]] == ["Выкл", "1 ч", "6 ч", "24 ч"]
    for broken in ("yes", 1, None):
        assert (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": broken})).status == 400
    paused = await (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": True})).json()
    assert paused["search"]["paused"] is True and ops.store.state[BROWSER_PAUSE_KEY] == "" and ops.monitor.remote.closed == 0
    resumed = await (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": False})).json()
    assert resumed["search"]["paused"] is False and ops.monitor.remote.closed == 1
    ops.monitor.status["captcha_wait"] = True
    waiting = await (await client.post("/api/admin/pause", headers=head(ADMIN), json={"paused": False})).json()
    assert waiting["search"]["captcha"] is True and ops.monitor.remote.closed == 1
