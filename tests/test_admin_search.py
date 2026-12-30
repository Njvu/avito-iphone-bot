import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from bot import admin_search, adminapi, control
from bot.config import settings
from bot.db import Store
from bot.models import ALL_MODELS
from test_webapp import api, head  # noqa: F401

ADMIN = 99
BASE = "/api/admin/search"
SCRIPT = Path(__file__).resolve().parent.parent / "webapp" / "admin-search.js"
LISTING = "https://www.avito.ru/krasnodar/telefony/iphone_13_pro_256_gb_1234567890"


class FakeEvaluation:
    def __init__(self):
        self.models = [("iPhone 13 Pro", 1642359), ("iPhone 17 Fold", 98765432)]
        self.error: Exception | None = None
        self.delay = 0.0
        self.calls = 0

    async def catalog_models(self):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.models


class FakeMonitor:
    def __init__(self):
        self.refreshing = False
        self.evaluation = FakeEvaluation()
        self.explained: list[str] = []
        self.error: Exception | None = None
        self.delay = 0.0

    async def explain(self, url):
        self.explained.append(url)
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return ["📄 iPhone 13 Pro <b>256</b>", "✅ Прошло бы — бот опубликует"]


@pytest.fixture
def search(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "admin_ids", {ADMIN})
    store = Store(tmp_path / "search.sqlite")
    monitor = FakeMonitor()
    refreshes = []

    def refresh(bot, chat_id, lines=()):
        refreshes.append((bot, chat_id) + ((lines,) if lines else ()))
        return monitor.refreshing

    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=store, monitor=monitor), raising=False)
    monkeypatch.setitem(adminapi.hooks, "market_status", lambda: "калькулятор Авито, вилок 3 (отл · хор)")
    monkeypatch.setitem(adminapi.hooks, "refresh_prices", refresh)
    yield SimpleNamespace(store=store, monitor=monitor, refreshes=refreshes)
    store.db.close()


async def call(client, method, path, uid=ADMIN, **kwargs):
    response = await client.request(method, BASE + path, headers=head(uid), **kwargs)
    return response.status, await response.json()


async def visit(client, *uids):
    for uid in uids:
        await client.get("/api/me", headers=head(uid))


def test_routes_stay_in_the_section():
    assert {path for _, path, _ in admin_search.ROUTES} == {f"{BASE}/{name}" for name in (
        "status", "models", "market", "overview", "repair", "prices", "catalog", "check", "why", "block", "unblock")}


def test_script_registers_its_section_with_prefixed_names_only():
    script = SCRIPT.read_text(encoding="utf-8")
    assert "key: 'search'" in script and "order: 20" in script
    names = set(re.findall(r"'(search-[a-z-]+)':", script)) | set(re.findall(r'data-action="([^"$]+)"', script))
    names |= set(re.findall(r"actionButton\([^,]+, '([^']+)'", script)) | set(re.findall(r'id="([^"$]+)"', script))
    assert names and all(name.startswith("search-") for name in names), names
    assert not re.search(r"window\.(prompt|alert|confirm)|\balert\(|\bprompt\(", script)
    assert set(re.findall(r"`\$\{BASE\}/([a-z]+)", script)) <= {"status", "market", "overview", "why"}


@pytest.mark.asyncio
async def test_status_shows_every_setting(api, search):
    client, _, _ = api
    await visit(client, ADMIN)
    search.store.set_repair("13 Pro", 9000, 4000)
    search.store.add_shop("https://www.avito.ru/brands/auto", "магазин по тексту объявления")
    status, data = await call(client, "GET", "/status")
    assert status == 200
    assert data["models"] == {"all": ALL_MODELS, "tracked": ALL_MODELS}
    assert data["market"] == {"count": 0, "updated": None, "refreshing": False, "text": "калькулятор Авито, вилок 3 (отл · хор)",
                              "city": settings.avito_eval_city, "min_profit": settings.min_profit}
    repair = {item["model"]: item for item in data["repair"]}
    assert repair["13 Pro"] == {"model": "13 Pro", "tracked": True, "screen": 9000, "back": 4000}
    assert repair["14"]["screen"] is None and len(repair) == len(ALL_MODELS)
    assert data["sellers"] == {"count": 0, "items": []}


@pytest.mark.asyncio
async def test_only_owners_reach_search_and_prices_and_users_are_refused(api, search, monkeypatch):
    client, _, _ = api
    await visit(client, 1, ADMIN)
    assert (await call(client, "POST", "/models", uid=1, json={"all": False}))[0] == 403
    assert (await call(client, "POST", "/models", json={"model": "13 Pro", "tracked": False}))[0] == 200
    monkeypatch.setattr(settings, "admin_ids", set())
    assert (await call(client, "POST", "/models", json={"model": "13 Pro", "tracked": True}))[0] == 403
    assert (await call(client, "GET", "/status"))[0] == 403
    assert "13 Pro" not in search.store.tracked()


@pytest.mark.asyncio
async def test_models_toggle_one_or_all(api, search):
    client, _, _ = api
    await visit(client, ADMIN)
    status, data = await call(client, "POST", "/models", json={"model": "13 Pro", "tracked": False})
    assert status == 200 and "13 Pro" not in data["models"]["tracked"] and "13 Pro" not in search.store.tracked()
    repair = {item["model"]: item for item in data["repair"]}
    assert "13 Pro" not in repair
    await call(client, "POST", "/models", json={"model": "13 Pro", "tracked": True})
    assert "13 Pro" in search.store.tracked()
    assert (await call(client, "POST", "/models", json={"all": False}))[1]["models"]["tracked"] == []
    assert search.store.tracked() == []
    await call(client, "POST", "/models", json={"all": True})
    assert search.store.tracked() == ALL_MODELS
    for broken in ({"model": "Nokia", "tracked": True}, {"model": "13 Pro", "tracked": "yes"}, {"model": "13 Pro"},
                   {"all": "no"}, {"all": 1}, {}):
        assert (await call(client, "POST", "/models", json=broken))[0] == 400, broken
    response = await client.post(BASE + "/models", headers=head(ADMIN), data="{")
    assert response.status == 400 and search.store.tracked() == ALL_MODELS


@pytest.mark.asyncio
async def test_market_by_model_and_storage(api, search):
    client, _, _ = api
    await visit(client, ADMIN)
    store = search.store
    store.save_eval("13 Pro", 256, "Отличное", 50000, 55000)
    store.save_eval("13 Pro", 256, "Хорошее", 45000, 50001)
    store.save_eval("13 Pro", 128, "Хорошее", 40000, 44000)
    store.save_eval("13 Pro", 512, "Удовлетворительное", 30000, 35000)
    store.save_eval("13 Pro", 1024, "Отличное", 0, 0)
    status, data = await call(client, "GET", "/market?model=13+Pro")
    assert status == 200 and data["model"] == "13 Pro" and data["storage"] is None and data["storages"] == [128, 256, 512]
    assert data["rows"] == [
        {"storage": 128, "conditions": [{"condition": "Хорошее", "short": "хор", "min": 40000, "max": 44000, "avg": 42000}]},
        {"storage": 256, "conditions": [{"condition": "Отличное", "short": "отл", "min": 50000, "max": 55000, "avg": 52500},
                                        {"condition": "Хорошее", "short": "хор", "min": 45000, "max": 50001, "avg": 47500}]},
        {"storage": 512, "conditions": [{"condition": "Удовлетворительное", "short": "удовл", "min": 30000, "max": 35000, "avg": 32500}]}]
    assert data["updated"] and len(data["updated"]) == 19 and data["min_profit"] == settings.min_profit
    single = (await call(client, "GET", "/market?model=13+Pro&storage=256"))[1]
    assert single["storage"] == 256 and [row["storage"] for row in single["rows"]] == [256]
    assert (await call(client, "GET", "/market?model=13+Pro&storage=2048"))[1]["rows"] == []
    assert (await call(client, "GET", "/market?model=14"))[1]["rows"] == []
    for query in ("model=Nokia", "", "model=13+Pro&storage=100", "model=13+Pro&storage=abc", "model=13+Pro&storage=%C2%B2"):
        assert (await call(client, "GET", f"/market?{query}"))[0] == 400, query


@pytest.mark.asyncio
async def test_overview_covers_tracked_models_and_shows_freshness(api, search):
    client, _, _ = api
    await visit(client, ADMIN)
    empty = (await call(client, "GET", "/overview"))[1]
    assert empty["updated"] is None and empty["models"] == []
    search.store.save_eval("13 Pro", 256, "Отличное", 50000, 55000)
    search.store.save_eval("15", 128, "Хорошее", 41000, 45000)
    data = (await call(client, "GET", "/overview"))[1]
    assert [item["model"] for item in data["models"]] == ["13 Pro", "15"] and data["updated"]
    assert data["conditions"] == [{"condition": "Отличное", "short": "отл"}, {"condition": "Хорошее", "short": "хор"},
                                  {"condition": "Удовлетворительное", "short": "удовл"}]
    search.store.remove_tracked("13 Pro")
    assert [item["model"] for item in (await call(client, "GET", "/overview"))[1]["models"]] == ["15"]
    market = (await call(client, "GET", "/status"))[1]["market"]
    assert market["updated"] == data["updated"] and market["count"] == 2


@pytest.mark.asyncio
async def test_repair_is_validated_and_saved_atomically(api, search):
    client, _, _ = api
    await visit(client, ADMIN)
    status, data = await call(client, "POST", "/repair", json={"items": [{"model": "13 Pro", "screen": 9000, "back": 4000},
                                                                         {"model": "14", "screen": 0, "back": 0}]})
    assert status == 200 and search.store.get_repair("13 Pro") == (9000, 4000) and search.store.get_repair("14") == (0, 0)
    assert {"model": "13 Pro", "tracked": True, "screen": 9000, "back": 4000} in data["repair"]
    broken_items = ({"model": "15", "screen": -1, "back": 0}, {"model": "15", "screen": "9000", "back": 0},
                    {"model": "15", "screen": True, "back": 0}, {"model": "15", "screen": 1, "back": 500_001},
                    {"model": "15", "screen": 1.5, "back": 1}, {"model": "Nokia", "screen": 1, "back": 1}, {"model": "15", "screen": 1}, "15")
    for item in broken_items:
        body = {"items": [{"model": "16", "screen": 5000, "back": 3000}, item]}
        assert (await call(client, "POST", "/repair", json=body))[0] == 400, item
    for body in ({"items": []}, {"items": "13 Pro"}, {}, {"items": [{"model": "15", "screen": 1, "back": 1}] * (len(ALL_MODELS) + 1)}):
        assert (await call(client, "POST", "/repair", json=body))[0] == 400, body
    assert search.store.get_repair("16") is None and search.store.get_repair("15") is None


@pytest.mark.asyncio
async def test_old_damage_filter_is_gone(api, search):
    client, _, _ = api
    await visit(client, ADMIN)
    response = await client.request("POST", BASE + "/filter", headers=head(ADMIN), json={"key": "water", "allowed": True})
    assert response.status in (404, 405)
    status, data = await call(client, "GET", "/status")
    assert status == 200 and "filter" not in data
    script = SCRIPT.read_text(encoding="utf-8")
    assert "search-filter" not in script and "Фильтр поломок" not in script and "defects" not in script
    assert not hasattr(search.store, "allowed_defects") and not hasattr(search.store, "set_allowed_defects")


@pytest.mark.asyncio
async def test_price_refresh_starts_the_chat_job_once_and_says_when_busy(api, search):
    client, app, _ = api
    await visit(client, ADMIN)
    status, data = await call(client, "POST", "/prices", json={})
    assert status == 200 and data["busy"] is False and "25 минут" in data["message"] and "чат" in data["message"]
    assert search.refreshes == [(app.bot, ADMIN)] and data["status"]["market"]["refreshing"] is True
    search.monitor.refreshing = True
    data = (await call(client, "POST", "/prices", json={}))[1]
    assert data["busy"] is True and "уже обновляется" in data["message"] and data["status"]["market"]["refreshing"] is True
    assert len(search.refreshes) == 2
    search.monitor.refreshing = False
    status, data = await call(client, "POST", "/prices", json={"lines": [18, 10, 18]})
    assert status == 200 and search.refreshes[-1] == (app.bot, ADMIN, (10, 18)) and "XS Max" in data["message"] and "Duo" in data["message"]
    for bad in ({"lines": [9]}, {"lines": "10"}, {"lines": [True]}, {"lines": [10.0]}):
        assert (await call(client, "POST", "/prices", json=bad))[0] == 400, bad
    assert data["status"]["lines"] == [10, 11, 12, 13, 14, 15, 16, 17, 18]


@pytest.mark.asyncio
async def test_avito_catalog_lists_models_unknown_to_the_bot(api, search, monkeypatch):
    client, _, _ = api
    await visit(client, ADMIN)
    status, data = await call(client, "POST", "/catalog", json={})
    assert status == 200 and data == {"total": 2, "unknown": [{"label": "iPhone 17 Fold", "id": 98765432}]}
    assert search.monitor.evaluation.calls == 1
    search.monitor.evaluation.error = RuntimeError("layout: 429")
    status, data = await call(client, "POST", "/catalog", json={})
    assert status == 502 and data["error"] == "Каталог Авито не ответил: layout: 429"
    search.monitor.evaluation.error, search.monitor.evaluation.delay = None, 1
    monkeypatch.setattr(admin_search, "CATALOG_SEC", 0.01)
    status, data = await call(client, "POST", "/catalog", json={})
    assert status == 502 and "нет ответа за" in data["error"]


@pytest.mark.asyncio
async def test_check_explains_a_listing_by_its_avito_link(api, search, monkeypatch):
    client, _, _ = api
    await visit(client, ADMIN)
    status, data = await call(client, "POST", "/check", json={"url": f" {LISTING}?context=abc "})
    assert status == 200 and data == {"url": LISTING, "lines": ["📄 iPhone 13 Pro <b>256</b>", "✅ Прошло бы — бот опубликует"]}
    assert search.monitor.explained == [LISTING]
    for broken in ("http://www.avito.ru/x_1234567890", "https://evil.ru/x_1234567890", "https://avito.ru.evil.com/x", "", "   ",
                   "https://[::1", 1234567890, None, "https://www.avito.ru/" + "a" * 600):
        assert (await call(client, "POST", "/check", json={"url": broken}))[0] == 400, broken
    assert search.monitor.explained == [LISTING]
    search.monitor.error = RuntimeError("Авито: доступ ограничен")
    status, data = await call(client, "POST", "/check", json={"url": LISTING})
    assert status == 502 and data["error"] == "Не удалось проверить: Авито: доступ ограничен"
    search.monitor.error, search.monitor.delay = None, 1
    monkeypatch.setattr(admin_search, "CHECK_SEC", 0.01)
    status, data = await call(client, "POST", "/check", json={"url": LISTING})
    assert status == 502 and "нет ответа за" in data["error"]


@pytest.mark.asyncio
async def test_why_tells_the_listing_story_by_link_or_number(api, search):
    client, _, _ = api
    await visit(client, ADMIN)
    search.store.save_listing("1234567890", LISTING, "13 Pro", 256, 52000, "Краснодар", True, "Андрей <script>")
    search.store.note_listing("1234567890", "опубликовано в группу")
    for link in ("1234567890", LISTING, f"{LISTING}?context=abc"):
        status, data = await call(client, "GET", "/why", params={"link": link})
        assert status == 200 and "Объявление 1234567890" in data["text"] and "опубликовано в группу" in data["text"], link
        assert "<script>" not in data["text"] and "&lt;script&gt;" in data["text"]
    assert "нет в базе" in (await call(client, "GET", "/why", params={"link": "777777777"}))[1]["text"]
    for broken in ("", "abc", "²³", "https://www.avito.ru/krasnodar", "1" * 21, "https://[::1"):
        assert (await call(client, "GET", "/why", params={"link": broken}))[0] == 400, broken


@pytest.mark.asyncio
async def test_sellers_are_blocked_listed_and_unblocked(api, search):
    client, _, _ = api
    await visit(client, ADMIN)
    store = search.store
    store.add_shop("https://www.avito.ru/brands/auto", "магазин по тексту объявления")
    status, data = await call(client, "POST", "/block", json={"url": "https://www.avito.ru/brands/sellera719/all?sellerId=abc"})
    blocked = ["https://www.avito.ru/brands/sellera719", "https://www.avito.ru/brands/abc"]
    assert status == 200 and "(2 ID)" in data["result"] and all(store.is_shop(url) for url in blocked)
    sellers = data["status"]["sellers"]
    assert sellers["count"] == 2 and {item["url"] for item in sellers["items"]} == set(blocked)
    assert all(len(item["added_at"]) == 19 for item in sellers["items"])
    status, data = await call(client, "POST", "/unblock", json={"url": blocked[0]})
    assert status == 200 and data["removed"] is True and data["result"] == "Продавец разблокирован."
    assert not store.is_shop(blocked[0]) and store.is_shop(blocked[1]) and data["status"]["sellers"]["count"] == 1
    data = (await call(client, "POST", "/unblock", json={"url": blocked[0]}))[1]
    assert data["removed"] is False and data["result"] == "Этого продавца нет в чёрном списке."
    for broken in ("https://www.avito.ru/krasnodar/telefony", "", 42, None, "https://www.avito.ru/brands/" + "a" * 600, "https://[::1"):
        assert (await call(client, "POST", "/block", json={"url": broken}))[0] == 400, broken
        assert (await call(client, "POST", "/unblock", json={"url": broken}))[0] == 400, broken
    assert store.db.execute("SELECT COUNT(*) FROM shop_sellers").fetchone()[0] == 2
