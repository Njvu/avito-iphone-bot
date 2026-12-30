import asyncio
import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from bot import clean, features, forget, support, userbot, webapp
from bot.billing import Billing
from bot.config import settings
from test_support import GUEST, HELPER, OTHER, OWNER, USER, call, desk, form  # noqa: F401
from test_webapp import FILTERS, api, head, init_data  # noqa: F401

JSON = {"Content-Type": "application/json"}


def test_hidden_pause_closes_the_ops_pause_and_resume_routes(monkeypatch):
    partner = 98
    monkeypatch.setattr(settings, "admin_ids", {99, partner})
    monkeypatch.setattr(settings, "partner_ids", {partner})
    hidden = {partner: ["pause"]}
    monkeypatch.setattr(userbot, "partners", SimpleNamespace(hidden=lambda uid: hidden.get(uid, [])), raising=False)
    for path in ("/api/admin/pause", "/api/admin/ops/pause", "/api/admin/ops/resume"):
        assert features.closed_path(partner, path), path
        assert not features.closed_path(99, path)
    assert not features.closed_path(partner, "/api/admin/ops/status")
    hidden[partner] = []
    assert not features.closed_path(partner, "/api/admin/ops/pause")


def test_forget_wipes_access_requests_and_promo_holds(api):
    _, _, db = api
    db.execute("CREATE TABLE access_requests (user_id INTEGER PRIMARY KEY, requested_at TEXT, status TEXT)")
    db.executemany("INSERT INTO access_requests VALUES(?,?,'pending')", [(7, "x"), (8, "x")])
    db.execute("INSERT INTO promo_holds VALUES('SALE', 7, 'x')")
    db.execute("INSERT INTO promo_holds VALUES('SALE', 8, 'x')")
    userbot.users.touch(7, "", "")
    forget.forget_rows(7)
    assert [r[0] for r in db.execute("SELECT user_id FROM access_requests")] == [8]
    assert [r[0] for r in db.execute("SELECT user_id FROM promo_holds")] == [8]


@pytest.mark.asyncio
async def test_login_from_the_future_is_refused(api):
    client, _, _ = api
    assert (await client.get("/api/me", headers={"Authorization": f"tma {init_data(1, age=-3600)}"})).status == 401
    assert (await client.get("/api/me", headers={"Authorization": f"tma {init_data(1, age=-120)}"})).status == 401
    assert (await client.get("/api/me", headers={"Authorization": f"tma {init_data(1, age=-20)}"})).status == 200


@pytest.mark.asyncio
async def test_nested_json_and_lone_surrogates_get_a_400(api, caplog):
    client, _, _ = api
    for raw in ("[" * 30000 + "]" * 30000, '{"name": "\\ud800", "filters": %s}' % json.dumps(FILTERS)):
        with caplog.at_level(logging.ERROR):
            r = await client.post("/api/searches", headers={**head(1), **JSON}, data=raw)
        assert r.status == 400 and (await r.json())["error"] == "Неверный запрос"
    assert not [x for x in caplog.records if x.levelno >= logging.ERROR]


@pytest.mark.asyncio
async def test_admin_json_with_surrogates_gets_a_400(desk):
    client, _, _ = desk
    for raw in ('{"id": "\\ud800"}', "[" * 30000 + "]" * 30000):
        r = await client.post("/api/admin/access/admins", headers={**head(OWNER), **JSON}, data=raw)
        assert r.status == 400


def test_control_and_bidi_characters_are_removed():
    assert clean.visible("a‮b\x00c​d\ud800") == "abcd"
    assert clean.visible("a\tb\r\nc") == "a b  c"
    assert clean.visible("a‮\nb\x00 c", True) == "a\nb c"
    assert webapp.text_value("  Ио‮се\x00ф  ", 40) == "Иосеф"


@pytest.mark.asyncio
async def test_search_names_and_support_texts_lose_control_characters(desk):
    client, _, _ = desk
    r = await client.post("/api/searches", headers={**head(1), **JSON}, json={"name": "Мой\x00 по‮иск", "filters": FILTERS})
    assert r.status == 200
    assert userbot.users.searches(1)[-1]["name"] == "Мой поиск"
    status, data = await call(client, "POST", "/api/support", USER, {"text": "Привет\x00‮\nмир"})
    assert status == 200
    assert userbot.tickets.messages(data["ticket_id"])[0]["text"] == "Привет\nмир"


@pytest.mark.asyncio
async def test_support_ticket_needs_a_person_who_started_the_bot(desk):
    client, _, tg = desk
    assert (await call(client, "POST", "/api/consent", 4242, {"kinds": ["pd"]}))[0] == 200
    status, data = await call(client, "POST", "/api/support", 4242, {"text": "Привет"})
    assert status == 400 and data["error"] == support.NOT_STARTED
    assert userbot.tickets.mine(4242, 5) == [] and not tg.to(OWNER)
    userbot.users.touch(4242, "Имя", "nick")
    status, data = await call(client, "POST", "/api/support", 4242, {"text": "Привет"})
    assert status == 200 and data["new"] is True
    status, _ = await call(client, "GET", "/api/me", 5151)
    assert status == 200 and not userbot.users.started(5151)


@pytest.mark.asyncio
async def test_admin_notices_from_support_are_capped_with_one_summary(desk, monkeypatch):
    client, _, tg = desk
    monkeypatch.setattr(support, "STAFF_NOTICES", 3)
    monkeypatch.setattr(support, "STAFF_WINDOW", 0.3)
    ticket = (await call(client, "POST", "/api/support", USER, {"text": "Сообщение 0"}))[1]["ticket_id"]
    for index in range(1, 7):
        assert (await call(client, "POST", "/api/support", USER, {"text": f"Сообщение {index}", "ticket_id": ticket}))[0] == 200
    assert len([t for t in tg.to(OWNER) if "Новое обращение" in t or "ещё сообщение" in t]) == 3
    await asyncio.sleep(0.6)
    summary = [t for t in tg.to(OWNER) if t.startswith("📨 Ещё")]
    assert len(summary) == 1 and "4 сообщения" in summary[0]
    assert len(tg.to(HELPER)) == 4


def test_global_wrong_promo_limit_pauses_checks_and_logs_once(api, caplog):
    _, app, _ = api
    assert app.all_fails.limit == webapp.PROMO_WRONG_ALL + 1
    with caplog.at_level(logging.WARNING):
        for index in range(webapp.PROMO_WRONG_ALL + 50):
            app.promo_missed(1000 + index, f"10.1.{index // 200}.{index % 200}", 100.0 + index / 100)
    assert len([r for r in caplog.records if "подбор" in r.getMessage()]) == 1
    assert app.promo_locked(1000, "10.1.0.0", 110.0) == webapp.PROMO_BUSY
    assert app.promo_locked(5, "10.1.0.9", 110.0) == webapp.PROMO_BUSY
    assert app.promo_locked(5, "10.9.9.9", 110.0) == ""
    app.promo_missed(5, "10.9.9.9", 111.0)
    assert app.promo_locked(5, "10.9.9.9", 112.0) == webapp.PROMO_BUSY
    assert app.promo_locked(1000, "10.1.0.0", 100.0 + webapp.PROMO_PAUSE + 10) == ""


@pytest.mark.asyncio
async def test_global_promo_pause_stops_guessers_but_not_honest_people(desk):
    client, app, _ = desk
    userbot.billing.set_sales_open(True)
    userbot.billing.add_promo("SALE", 20)
    app.all_fails = webapp.Throttle(2, 3600)

    async def check(uid, ip, code):
        response = await client.post("/api/promo", headers={**head(uid), "X-Forwarded-For": ip}, json={"code": code})
        return response.status, await response.json()

    for _ in range(2):
        assert (await check(USER, "10.0.0.1", "NOPE"))[0] == 400
    status, data = await check(USER, "10.0.0.1", "SALE")
    assert status == 400 and "позже" in data["error"]
    status, data = await check(OTHER, "10.0.0.2", "SALE")
    assert status == 200 and "позже" not in json.dumps(data, ensure_ascii=False)


def test_promo_hold_cannot_be_stretched_beyond_an_hour():
    billing = Billing(sqlite3.connect(":memory:"))
    billing.add_promo("SALE", 20)
    start = datetime(2026, 11, 1, 12, 0)
    assert billing.reserve_promo("SALE", 1, start, "h1")
    for minutes in (20, 40, 55):
        assert billing.reserve_promo("SALE", 1, start + timedelta(minutes=minutes), "h1")
    assert billing.release_promos(start + timedelta(minutes=59)) == 0 and billing.promo_hold("SALE", 1) == "h1"
    assert billing.release_promos(start + timedelta(minutes=61)) == 1 and billing.promo_hold("SALE", 1) is None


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


def test_privacy_text_is_truthful_and_has_no_exact_limits():
    for text in ((Path(webapp.ROOT).parent / "docs" / "legal" / "privacy.md").read_text(encoding="utf-8"),):
        assert "300 запросов" not in text and "10 неверных промокодов" not in text
        assert "журнал HTTP-запросов приложение не ведёт" not in text and "Тексты сообщений пользователя бот не сохраняет" not in text
        assert "обращения в поддержку" in text and "тексты и фотографии" in text and "IP-адреса отклонённых и подозрительных запросов" in text
