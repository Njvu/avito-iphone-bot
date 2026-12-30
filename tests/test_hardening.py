import asyncio
import logging
import sys
from datetime import datetime, timedelta

import httpx
import pytest
from playwright.async_api import TimeoutError as BrowserTimeout

from bot import audit, billing, forget, support, userbot, webapp
from bot.adminapi import Rejected
from bot.remote import RemoteControl
from test_admin_access import access  # noqa: F401
from test_remote import FakeAvito
from test_support import JPEG, OTHER, OWNER, USER, call, desk, form, rows  # noqa: F401
from test_webapp import api, init_data  # noqa: F401

BOT_TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawQ"
PAY_TOKEN = "381764678:TEST:12345abcdef"


def fresh(uid, age=0):
    return {"Authorization": f"tma {init_data(uid, age=age)}"}


def test_log_lines_never_carry_bot_or_payment_tokens():
    from bot.__main__ import OneLineFormatter
    try:
        raise RuntimeError(f"GET https://api.telegram.org/file/bot{BOT_TOKEN}/photos/x.jpg 404")
    except RuntimeError:
        info = sys.exc_info()
    record = logging.LogRecord("bot", logging.WARNING, __file__, 1, "Ключ %s, адрес %s", (PAY_TOKEN, f"bot{BOT_TOKEN}/getMe"), info)
    text = OneLineFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s").format(record)
    assert "Traceback" in text and "RuntimeError" in text
    assert BOT_TOKEN not in text and "AAHdqTcvCH1vGWJx" not in text and "12345abcdef" not in text
    assert text.count(audit.HIDDEN) == 3 and f"bot{audit.HIDDEN}/photos/x.jpg" in text
    assert audit.redact("Цена 12:30, заказ 1234567:abc") == "Цена 12:30, заказ 1234567:abc"


@pytest.mark.asyncio
async def test_photo_download_failure_logs_only_the_error_type(caplog):
    class Refused(Exception):
        status = 404

    class Bot:
        async def get_file(self, file_id):
            return type("File", (), {"file_path": "photos/x.jpg", "file_size": 10})()

        async def download_file(self, path, timeout=30):
            raise Refused(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{path}")

    with caplog.at_level(logging.WARNING):
        assert await support.fetch_photo(Bot(), "file-1") is None
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "Refused, статус 404" in text and BOT_TOKEN not in text and "api.telegram.org" not in text


@pytest.mark.asyncio
async def test_forget_scrubs_alerts_claims_and_own_addresses_but_keeps_accounting(desk):
    client, _, tg = desk
    now, db = datetime.now(), userbot.users.db
    userbot.billing.grant(USER, 30, OWNER, now)
    logged = db.execute("SELECT COUNT(*) FROM subscription_log WHERE user_id=?", (USER,)).fetchone()[0]
    audit.record("security", "Тревога владельцам", None, f"IP 203.0.113.5, ID {USER}",
                 {"via": "system", "message": "Пользователь Имя @nick (ID 1): 20 отказов", "sent": 1}, role="system")
    audit.record("security", "Тревога владельцам", None, "IP 203.0.113.6, ID 12",
                 {"via": "system", "message": "Пользователь Чужой (ID 12)"}, role="system")
    audit.record("security", webapp.BAD_LOGIN, None, "GET /api/me", {"via": "app", "claimed": USER, "message": "Имя"}, "198.51.100.1")
    audit.record("security", webapp.BAD_LOGIN, None, "GET /api/me", {"via": "app", "claimed": 12, "message": "Чужой"}, "198.51.100.3")
    audit.record("admin", "Ответ", OWNER, "", {"text": "Для Имя (ID 1) ответ"}, "198.51.100.4")
    audit.record("support", "Сообщение в обращение №1", USER, "", {"via": "app", "text": "личное"}, "198.51.100.2")

    status, _ = await call(client, "POST", f"/api/admin/people/{USER}/forget", OWNER, {})
    assert status == 200

    entries = {(e["target"], e["details"].get("claimed"), e["action"]): e for e in rows("")}
    mine = entries[(f"IP 203.0.113.5, ID {USER}", None, "Тревога владельцам")]
    assert "message" not in mine["details"] and mine["details"]["sent"] == 1
    assert entries[("IP 203.0.113.6, ID 12", None, "Тревога владельцам")]["details"]["message"] == "Пользователь Чужой (ID 12)"
    claimed = entries[("GET /api/me", USER, webapp.BAD_LOGIN)]
    assert "message" not in claimed["details"] and claimed["ip"] == "198.51.100.1"
    assert entries[("GET /api/me", 12, webapp.BAD_LOGIN)]["details"]["message"] == "Чужой"
    answer = entries[("", None, "Ответ")]
    assert "text" not in answer["details"] and answer["ip"] == "198.51.100.4"
    own = [e for e in rows("") if e["actor"] == USER]
    assert own and all(e["ip"] == "" for e in own)

    assert logged > 0 and db.execute("SELECT COUNT(*) FROM subscription_log WHERE user_id=?", (USER,)).fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM subscription_log WHERE user_id=0").fetchone()[0] >= logged
    sub = userbot.billing.get(USER)
    assert sub.source == "manual" and sub.trial_used and not sub.active(datetime.now())
    userbot.billing.set_trial_hours(24)
    assert not userbot.billing.trial_available(USER) and userbot.billing.start_trial(USER, datetime.now()) is None
    assert USER not in userbot.billing.take_expired(datetime.now() + timedelta(minutes=5), set())


@pytest.mark.asyncio
async def test_message_is_not_saved_when_the_person_is_forgotten_during_upload(desk, monkeypatch):
    client, app, tg = desk
    upload = app.bot.send_photo

    async def forgotten_while_sending(chat_id, photo, caption=None, **kwargs):
        sent = await upload(chat_id, photo, caption=caption, **kwargs)
        forget.forget_rows(USER)
        return sent

    monkeypatch.setattr(app.bot, "send_photo", forgotten_while_sending, raising=False)
    status, data = await call(client, "POST", "/api/support", USER, data=form("Моё личное сообщение", JPEG))
    assert status == 400 and data["error"] == support.CLOSED
    db = userbot.users.db
    assert db.execute("SELECT COUNT(*) FROM support_tickets WHERE user_id=?", (USER,)).fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM support_messages WHERE author_id=?", (USER,)).fetchone()[0] == 0
    assert not [e for e in rows("support") if e["actor"] == USER]
    assert not any("личное" in text for _, text, _ in tg.messages)
    with pytest.raises(Rejected):
        await support.write(app.bot, USER, {"text": "Ещё раз"}, None)
    assert db.execute("SELECT COUNT(*) FROM support_tickets WHERE user_id=?", (USER,)).fetchone()[0] == 0


@pytest.mark.asyncio
async def test_message_is_not_saved_when_the_person_is_forgotten_and_opens_the_app_during_upload(desk, monkeypatch):
    client, app, tg = desk
    upload = app.bot.send_photo

    async def forgotten_and_back(chat_id, photo, caption=None, **kwargs):
        sent = await upload(chat_id, photo, caption=caption, **kwargs)
        forget.forget_rows(USER)
        userbot.users.touch(USER, "Имя", "nick")
        return sent

    monkeypatch.setattr(app.bot, "send_photo", forgotten_and_back, raising=False)
    status, data = await call(client, "POST", "/api/support", USER, data=form("Моё личное сообщение", JPEG))
    assert status == 400 and data["error"] == support.CLOSED
    db = userbot.users.db
    assert db.execute("SELECT COUNT(*) FROM support_tickets WHERE user_id=?", (USER,)).fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM support_messages WHERE author_id=?", (USER,)).fetchone()[0] == 0
    assert not [e for e in rows("support") if e["actor"] == USER]
    assert not any("личное" in text for _, text, _ in tg.messages)
    monkeypatch.setattr(app.bot, "send_photo", upload, raising=False)
    result = await support.write(app.bot, USER, {"text": "Я снова здесь"}, None)
    assert [m["text"] for m in userbot.tickets.messages(result["ticket_id"])] == ["Я снова здесь"]


@pytest.mark.asyncio
async def test_message_never_lands_in_another_persons_ticket_that_took_the_same_number(desk, monkeypatch):
    client, app, tg = desk
    status, data = await call(client, "POST", "/api/support", USER, payload={"text": "Первый вопрос"})
    number = data["ticket_id"]
    upload, taken = app.bot.send_photo, {}

    async def reused_while_sending(chat_id, photo, caption=None, **kwargs):
        sent = await upload(chat_id, photo, caption=caption, **kwargs)
        support.remove(number)
        userbot.tickets.db.execute("DELETE FROM sqlite_sequence WHERE name='support_tickets'")
        taken.update(await support.write(app.bot, OTHER, {"text": "Вопрос другого человека"}, None))
        return sent

    monkeypatch.setattr(app.bot, "send_photo", reused_while_sending, raising=False)
    status, data = await call(client, "POST", "/api/support", USER, data=form("Секрет первого", JPEG, ticket=number))
    assert taken["ticket_id"] == number and userbot.tickets.ticket(number)["user_id"] == OTHER
    assert status == 200 and data["new"] is True and data["ticket_id"] != number
    assert [m["text"] for m in userbot.tickets.messages(number)] == ["Вопрос другого человека"]
    mine = userbot.tickets.messages(data["ticket_id"])
    assert [m["text"] for m in mine] == ["Секрет первого"] and mine[0]["photo_file_id"] == "file-1"
    assert userbot.tickets.ticket(data["ticket_id"])["user_id"] == USER
    others = support.mine(OTHER)["items"]
    assert [t["id"] for t in others] == [number] and all("Секрет" not in m["text"] for m in others[0]["messages"])
    assert userbot.tickets.message(mine[0]["id"])["user_id"] == USER
    assert not [e for e in rows("support") if e["actor"] == USER and e["action"] == f"Сообщение в обращение №{number}"]
    assert [e["action"] for e in rows("support") if e["actor"] == USER][0] == f"Новое обращение №{data['ticket_id']}"


@pytest.mark.asyncio
async def test_ticket_store_writes_and_drops_only_for_the_owner(desk):
    store, now = userbot.tickets, datetime.now()
    number = store.create(OTHER, now)
    assert store.add(number, USER, "user", "Чужое", None, now, USER) is None
    store.drop(number, USER)
    assert store.ticket(number)["user_id"] == OTHER and store.messages(number) == []
    assert store.add(number, OTHER, "user", "Своё", None, now, OTHER) is not None
    assert store.add(number, OWNER, "owner", "Ответ", None, now) is not None
    assert [m["text"] for m in store.messages(number)] == ["Своё", "Ответ"]
    empty = store.create(OTHER, now)
    store.drop(empty, OTHER)
    assert store.ticket(empty) is None


@pytest.mark.asyncio
async def test_forgotten_person_gets_no_end_notice_after_old_notices_are_pruned(desk):
    if not hasattr(billing, "EXPIRY_WINDOW"):
        pytest.skip("needs the take_expired window from the payments group (G1 #12)")
    client, _, _ = desk
    db = userbot.users.db
    status, _ = await call(client, "POST", f"/api/admin/people/{USER}/forget", OWNER, {})
    assert status == 200 and forget.is_forgotten(USER)
    for days in (91, 200, 400):
        later = datetime.now() + timedelta(days=days)
        userbot.users.prune(later)
        assert not db.execute("SELECT 1 FROM subscription_notices WHERE user_id=?", (USER,)).fetchone()
        assert USER not in userbot.billing.take_expired(later, set())
    assert not userbot.billing.get(USER).active(datetime.now())


@pytest.mark.asyncio
async def test_messages_never_land_in_a_deleted_ticket(desk):
    client, _, _ = desk
    store, now = userbot.tickets, datetime.now()
    number = store.create(OTHER, now)
    assert store.add(number, OTHER, "user", "Привет", None, now) is not None
    assert store.remove(number) == []
    assert store.add(number, OTHER, "user", "После удаления", None, now) is None
    assert userbot.users.db.execute("SELECT COUNT(*) FROM support_messages WHERE ticket_id=?", (number,)).fetchone()[0] == 0


@pytest.mark.asyncio
async def test_security_journal_has_a_global_cap_per_minute(desk, monkeypatch, caplog):
    now = [7200.0]
    monkeypatch.setattr(audit, "clock", lambda: now[0])
    monkeypatch.setattr(audit, "RECORD_TOTAL", 5)
    with caplog.at_level(logging.WARNING):
        for n in range(9):
            await audit.security(None, webapp.BAD_LOGIN, None, f"198.51.100.{n}", "GET /api/me", "401", {"via": "app"})
    assert len(rows("security")) == 5
    assert sum("со всех адресов" in r.getMessage() for r in caplog.records) == 1
    assert all(audit.bursts.count(("ip", f"198.51.100.{n}")) == 1 for n in range(9))
    await audit.security(None, webapp.NOT_ADMIN, OWNER, "198.51.100.250", "GET /api/admin/x", "403", {"via": "app"})
    assert len(rows("security")) == 6 and rows("security")[0]["actor"] == OWNER
    now[0] += audit.RECORD_TOTAL_SEC
    await audit.security(None, webapp.BAD_LOGIN, None, "198.51.100.200", "GET /api/me", "401", {"via": "app"})
    journal = rows("security")
    assert len(journal) == 8 and journal[1]["action"] == "Пропущено отказов за минуту: 4"


def test_burst_memory_drops_the_oldest_sources_first(monkeypatch):
    monkeypatch.setattr(audit, "SWEEP_KEYS", 10)
    state = audit.Bursts()
    keep = ("ip", "198.51.100.1")
    for n in range(30):
        state.add([("ip", f"203.0.113.{n}"), keep], "401", 1000.0 + n)
    assert len(state.hits) == 10 and keep in state.hits and ("ip", "203.0.113.29") in state.hits
    assert ("ip", "203.0.113.0") not in state.hits and state.count(keep) == 30
    state.mark([("ip", f"203.0.113.{n}") for n in range(30)], 2000.0)
    state.add([keep], "401", 2001.0)
    assert len(state.alerted) == 10 and ("ip", "203.0.113.29") in state.alerted
    state.add([keep], "401", 2000.0 + audit.ALERT_QUIET)
    assert not state.alerted


@pytest.mark.asyncio
async def test_admin_changes_need_a_login_younger_than_six_hours(access):
    client, _, _, _ = access
    old = 7 * 3600
    assert (await client.get("/api/admin/access/status", headers=fresh(OWNER, old))).status == 200
    response = await client.post("/api/admin/access/ttl", headers=fresh(OWNER, old), json={"minutes": 60})
    assert response.status == 401 and (await response.json())["error"] == "Откройте приложение заново"
    assert userbot.users.ttl(OWNER) != 60
    entry = rows("security")[0]
    assert entry["action"] == webapp.BAD_LOGIN and entry["actor"] == OWNER and "6 часов" in entry["details"]["reason"]
    assert (await client.post("/api/pause", headers=fresh(USER, old), json={"paused": True})).status == 200
    assert (await client.post("/api/admin/access/ttl", headers=fresh(OWNER, 5 * 3600), json={"minutes": 60})).status == 200
    assert userbot.users.ttl(OWNER) == 60


def test_captcha_page_input_rejects_bad_payloads_with_400():
    class Broken(FakeAvito):
        async def remote_key(self, key):
            raise RuntimeError("Target page, context or browser has been closed")

    async def run():
        fa = Broken()
        rc = RemoteControl(fa, "127.0.0.1", 18767, "http://127.0.0.1:18767")
        await rc.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as c:
                link = rc.open()[0]
                assert (await c.get(link)).status_code == 200
                raw = {"Content-Type": "application/json"}
                for body in (b"[1, 2]", b"\"down\"", b"null", b"{bad json", b"\xff\xfe",
                             b'{"type": "down", "x": NaN, "y": 1}', b'{"type": "move", "x": 1, "y": Infinity}',
                             b'{"type": "up", "x": "10", "y": 1}', b'{"type": "down", "x": true, "y": 1}',
                             b'{"type": "down", "y": 1}', b'{"type": "down", "x": 1e300, "y": 1}'):
                    assert (await c.post(link + "/input", content=body, headers=raw)).status_code == 400, body
                assert (await c.post(link + "/input", json={"type": "move", "x": 1.5, "y": 2})).status_code == 200
                assert (await c.post(link + "/input", json={"type": "key", "key": "Enter"})).status_code == 503
        finally:
            await rc.stop()
        assert fa.events == [("move", 1.5, 2.0)]

    asyncio.run(run())


def test_captcha_page_logs_browser_failures_with_the_error_text(caplog):
    class Broken(FakeAvito):
        async def remote_key(self, key):
            raise AttributeError("'NoneType' object has no attribute 'keyboard'")

        async def remote_type(self, text):
            raise BrowserTimeout("Timeout 30000ms exceeded")

    async def run():
        rc = RemoteControl(Broken(), "127.0.0.1", 18768, "http://127.0.0.1:18768")
        await rc.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as c:
                link = rc.open()[0]
                assert (await c.get(link)).status_code == 200
                assert (await c.post(link + "/input", json={"type": "key", "key": "Enter"})).status_code == 503
                assert (await c.post(link + "/input", json={"type": "text", "text": "abc"})).status_code == 503
        finally:
            await rc.stop()

    with caplog.at_level(logging.INFO, logger="bot.remote"):
        asyncio.run(run())
    failed = [r for r in caplog.records if r.name == "bot.remote" and "не принял" in r.getMessage()]
    assert [r.levelno for r in failed] == [logging.WARNING, logging.WARNING]
    bug, slow = failed
    assert "key: AttributeError: 'NoneType' object has no attribute 'keyboard'" in bug.getMessage() and bug.exc_info
    assert "text: TimeoutError: Timeout 30000ms exceeded" in slow.getMessage() and not slow.exc_info
