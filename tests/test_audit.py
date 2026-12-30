import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from bot import audit, userbase, userbot, webapp
from test_admin_access import access  # noqa: F401
from test_webapp import api, init_data  # noqa: F401

OWNER, HELPER, USER, GUEST = 99, 98, 1, 3
LIST = "/api/admin/audit/list"


def head(uid=USER, ip=None, data=None):
    return {"Authorization": f"tma {data or init_data(uid)}", **({"X-Forwarded-For": ip} if ip else {})}


async def visit(client, uid):
    assert (await client.get("/api/me", headers=head(uid))).status == 200


async def journal(client, query="", uid=OWNER):
    response = await client.get(f"{LIST}{query}", headers=head(uid))
    return response.status, await response.json()


def rows(kind=""):
    return audit.entries(kind, limit=1000)[0]


@pytest.fixture
def staff(access):
    client, app, store, calls = access
    store.add_admin(HELPER, "Модератор")
    return client, app, store, calls


@pytest.mark.asyncio
async def test_owner_reads_app_actions_admin_gets_403_and_stranger_401(staff):
    client, _, _, _ = staff
    for uid in (OWNER, HELPER, USER):
        await visit(client, uid)
    added = await client.post("/api/admin/access/admins", headers=head(OWNER, "203.0.113.9"),
                              json={"id": 5, "token": "very-secret", "note": "x" * 1000})
    assert added.status == 200
    assert (await client.post("/api/admin/people/1", headers=head(HELPER), json={"action": "g7"})).status == 200
    assert (await client.post("/api/admin/people/1", headers=head(HELPER), json={"action": "bogus"})).status == 400
    assert (await client.get("/api/admin/people", headers=head(HELPER))).status == 200
    status, data = await journal(client)
    assert status == 200 and data["more"] is False and data["page"] == 100
    grant, admin = data["items"]
    assert grant["action"] == "Выдать подписку на 7 дней" and grant["role"] == "admin" and grant["role_title"] == "админ"
    assert grant["actor"] == {"id": HELPER, "name": "Имя", "username": "nick"} and grant["target"] == "Имя @nick · ID 1"
    assert "action: g7" in grant["details"] and "итог: Подписка до" in grant["details"] and grant["via"] == "в приложении"
    assert admin["action"] == "Добавить админа" and admin["role"] == "owner" and admin["kind"] == "admin" and admin["target"] == "ID 5"
    assert admin["ip"] == "203.0.113.9" and "итог: ✓ 5 — админ." in admin["details"] and grant["id"] > admin["id"]
    stored = next(r for r in rows() if r["action"] == "Добавить админа")["details"]
    assert "token" not in stored["data"] and "very-secret" not in str(stored) and len(stored["data"]["note"]) == audit.TEXT_MAX
    assert stored["path"] == "POST /api/admin/access/admins"
    assert (await client.get(LIST, headers=head(HELPER))).status == 403
    assert (await client.get(LIST)).status == 401
    _, security = await journal(client, "?kind=security")
    found = {(item["action"], item["actor"]["id"] if item["actor"] else None) for item in security["items"]}
    assert found == {("Админ открыл раздел владельца", HELPER), ("Вход в приложение отклонён", None)}


@pytest.mark.asyncio
async def test_security_events_for_bad_login_wrong_role_and_rate_limit(staff, caplog):
    client, app, _, _ = staff
    for uid in (OWNER, HELPER, USER):
        await visit(client, uid)
    assert (await client.get("/api/me")).status == 401
    assert (await client.get("/api/me", headers=head(data=init_data(OWNER, "wrong:token")))).status == 401
    assert (await client.get("/api/me", headers=head(data=init_data(USER, age=90000)))).status == 401
    assert (await client.get("/api/admin/overview", headers=head(USER))).status == 403
    assert (await client.get("/api/admin/overview", headers=head(GUEST))).status == 403
    assert (await client.get("/api/admin/sales", headers=head(HELPER))).status == 403
    assert (await client.get("/api/searches", headers=head(GUEST))).status == 403
    app.writes = webapp.Throttle(1, 60)
    assert [(await client.post("/api/pause", headers=head(USER), json={"paused": False})).status for _ in range(2)] == [200, 429]
    events = [(r["action"], r["actor"], r["role"], r["details"]["status"], r["details"]["reason"]) for r in rows("security")][::-1]
    assert events == [
        ("Вход в приложение отклонён", None, "user", 401, "нет данных входа"),
        ("Вход в приложение отклонён", None, "user", 401, "подпись не сходится: данные подделаны или от другого бота"),
        ("Вход в приложение отклонён", USER, "user", 401, "вход устарел: приложение открыто больше суток назад"),
        ("Не админ открыл админку", USER, "user", 403, "не админ"),
        ("Не админ открыл админку", GUEST, "user", 403, "нет доступа к боту"),
        ("Админ открыл раздел владельца", HELPER, "admin", 403, "раздел только для владельцев"),
        ("Слишком много запросов", USER, "user", 429, "больше 1 изменений за 60 с")]
    forged = rows("security")[-2]
    assert forged["details"]["claimed"] == OWNER and forged["target"] == "GET /api/me" and forged["ip"] == "127.0.0.1"
    assert sum("Безопасность:" in r.message and r.levelname == "WARNING" for r in caplog.records) == 7


@pytest.mark.asyncio
async def test_burst_alerts_go_to_owners_only_once_per_hour(staff, monkeypatch):
    client, app, _, _ = staff
    now, sent = [1000.0], []

    async def send_message(chat_id, text, **kwargs):
        sent.append((chat_id, text))

    monkeypatch.setattr(audit, "clock", lambda: now[0])
    monkeypatch.setattr(app.bot, "send_message", send_message, raising=False)
    await visit(client, USER)
    bad = {"Authorization": "tma hash=00&user=%7B%7D", "X-Forwarded-For": "198.51.100.23"}
    for _ in range(19):
        assert (await client.get("/api/me", headers=bad)).status == 401
    assert sent == []
    assert (await client.get("/api/me", headers=bad)).status == 401
    assert [chat for chat, _ in sent] == [OWNER]
    assert "IP 198.51.100.23: 20 отказов за 10 минут (неверный вход — 20)" in sent[0][1]
    for _ in range(10):
        await client.get("/api/me", headers=bad)
    assert len(sent) == 1
    now[0] += 3601
    for _ in range(19):
        await client.get("/api/me", headers=bad)
    assert len(sent) == 1
    await client.get("/api/me", headers=bad)
    assert len(sent) == 2
    now[0] += audit.ALERT_GAP
    for _ in range(20):
        assert (await client.get("/api/admin/overview", headers=head(USER, "192.0.2.10"))).status == 403
    assert [chat for chat, _ in sent] == [OWNER] * 3
    assert "IP 192.0.2.10: 20 отказов" in sent[2][1] and "Пользователь Имя @nick (ID 1): 20 отказов" in sent[2][1]
    alerts = [r for r in rows("security") if r["action"] == "Тревога владельцам"]
    assert len(alerts) == 3 and {r["role"] for r in alerts} == {"system"} and alerts[0]["target"] == "IP 192.0.2.10, ID 1"


@pytest.mark.asyncio
async def test_flood_is_counted_but_not_written_endlessly(staff, monkeypatch):
    client, app, _, _ = staff
    monkeypatch.setattr(audit, "RECORD_CAP", 5)
    monkeypatch.setattr(app.bot, "send_message", lambda *a, **k: None, raising=False)
    for _ in range(8):
        await client.get("/api/me", headers={"X-Forwarded-For": "198.51.100.77"})
    assert len(rows("security")) == 5 and audit.bursts.count(("ip", "198.51.100.77")) == 8


class Session(BaseSession):
    def __init__(self):
        super().__init__()
        self.next_id = 100

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.next_id += 1
        return Message(message_id=self.next_id, date=datetime.now(), chat=Chat(id=OWNER, type="private"))

    async def stream_content(self, *args, **kwargs):
        yield b""


def text_update(n, uid, text):
    return Update(update_id=n, message=Message(message_id=n, date=datetime.now(), text=text, chat=Chat(id=uid, type="private"),
                                               from_user=User(id=uid, is_bot=False, first_name="Кто-то"),
                                               entities=[{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]))


def button_update(n, uid, data):
    card = Message(message_id=50, date=datetime.now(), text="карточка", chat=Chat(id=uid, type="private"))
    return Update(update_id=n, callback_query=CallbackQuery(id=str(n), from_user=User(id=uid, is_bot=False, first_name="Кто-то"),
                                                            chat_instance="c", data=data, message=card))


@pytest.mark.asyncio
async def test_chat_admin_commands_and_buttons_are_recorded(staff):
    client, _, _, _ = staff
    for uid in (OWNER, HELPER, USER):
        await visit(client, uid)
    dp, bot = Dispatcher(), Bot("1:test", session=Session())
    dp.include_router(userbot.admin_router)
    dp.include_router(userbase.router)
    try:
        await dp.feed_update(bot, text_update(1, OWNER, "/remove_tester 1"))
        await dp.feed_update(bot, text_update(2, OWNER, "/testers"))
        await dp.feed_update(bot, text_update(3, HELPER, "/add_tester 1 30"))
        await dp.feed_update(bot, button_update(4, HELPER, "ua:1:block"))
        await dp.feed_update(bot, text_update(5, USER, "/remove_tester 2"))
    finally:
        userbot.admin_router._parent_router = None
        userbase.router._parent_router = None
    assert userbot.users.get(1)["role"] == "blocked" and userbot.users.get(2)["role"] == "tester"
    done = [(r["action"], r["actor"], r["role"], r["target"], r["details"]) for r in rows("admin")][::-1]
    assert done == [("Закрыть доступ", OWNER, "owner", "1", {"via": "chat", "command": "/remove_tester", "args": "1"}),
                    ("Заблокировать", HELPER, "admin", "1", {"via": "chat", "button": "ua:1:block", "result": "Заблокирован"})]
    refused = rows("security")
    assert [(r["action"], r["actor"], r["role"], r["target"], r["details"]["attempt"]) for r in refused] == [
        ("Админ вызвал команду владельца", HELPER, "admin", "/add_tester", "Открыть доступ")]
    _, data = await journal(client)
    assert [item["via"] for item in data["items"][:3]] == ["в чате"] * 3
    assert data["items"][-1]["details"] == "/remove_tester 1" and data["items"][-1]["target"] == "Имя @nick · ID 1"


@pytest.mark.asyncio
async def test_payment_question_is_a_support_entry(api, monkeypatch):
    async def say(m, text, image="error", kb=None):
        pass

    monkeypatch.setattr(userbot, "say", say)
    for uid in (USER, USER, USER, GUEST):
        await userbot.cmd_paysupport(SimpleNamespace(from_user=SimpleNamespace(id=uid)))
    entry = rows("support")[-1]
    assert (entry["action"], entry["actor"], entry["role"], entry["details"]["command"]) == ("Вопрос по оплате", USER, "user", "/paysupport")
    assert [r["actor"] for r in rows("support")] == [GUEST, USER]
    with audit.db:
        audit.db.execute("UPDATE audit_log SET at=?", ((datetime.now() - timedelta(minutes=61)).isoformat(timespec="seconds"),))
    await userbot.cmd_paysupport(SimpleNamespace(from_user=SimpleNamespace(id=USER)))
    assert [r["actor"] for r in rows("support")] == [USER, GUEST, USER]


@pytest.mark.asyncio
async def test_filters_pages_and_bad_filters(staff):
    client, _, _, _ = staff
    await visit(client, OWNER)
    now = datetime.now()
    for i in range(150):
        audit.record("admin", f"Действие {i}", OWNER, "", {"via": "app"}, now=now - timedelta(minutes=150 - i))
    audit.record("security", "Старое", USER, "", {}, now=now - timedelta(days=10))
    audit.record("support", "Вопрос по оплате", USER, "", {"via": "chat"}, now=now)
    _, first = await journal(client)
    assert len(first["items"]) == 100 and first["more"] is True and first["items"][0]["action"] == "Вопрос по оплате"
    _, second = await journal(client, f"?before={first['items'][-1]['id']}")
    assert len(second["items"]) == 52 and second["more"] is False and second["items"][-1]["action"] == "Действие 0"
    _, support = await journal(client, "?kind=support")
    assert [item["action"] for item in support["items"]] == ["Вопрос по оплате"]
    _, mine = await journal(client, f"?actor={USER}")
    assert [item["action"] for item in mine["items"]] == ["Вопрос по оплате", "Старое"]
    _, week = await journal(client, f"?actor={USER}&period=7")
    assert [item["action"] for item in week["items"]] == ["Вопрос по оплате"]
    _, month = await journal(client, f"?actor={USER}&period=30")
    assert len(month["items"]) == 2
    _, today = await journal(client, "?period=today&kind=support")
    assert len(today["items"]) == 1
    for query in ("?kind=money", "?actor=abc", "?actor=-1", "?period=year", "?before=x"):
        assert (await journal(client, query))[0] == 400, query


def test_old_entries_are_removed_after_180_days(api):
    now = datetime.now()
    for days in (181, 179, 0):
        audit.record("admin", f"{days} дней", OWNER, now=now - timedelta(days=days))
    assert audit.cleanup(now) == 1 and audit.cleanup(now) == 0
    assert [r["action"] for r in rows()] == ["0 дней", "179 дней"]


def test_client_ip_trusts_forwarded_header_only_from_local_proxy():
    def request(remote, forwarded):
        return SimpleNamespace(remote=remote, headers={"X-Forwarded-For": forwarded})

    assert audit.client_ip(request("127.0.0.1", "10.0.0.1, 203.0.113.4")) == "203.0.113.4"
    assert audit.client_ip(request("198.51.100.1", "203.0.113.4")) == "198.51.100.1"
    assert audit.client_ip(request("127.0.0.1", "not-an-ip")) == "127.0.0.1"


def test_details_never_keep_secrets_or_files():
    data = audit.clean({"token": "x", "Password": "y", "init_data": "z", "url": "https://x.ru/a?token=abc&b=1",
                        "text": "ключ 123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "image": "data:image/png;base64,AAAA",
                        "items": list(range(25)), "deep": {"a": {"b": {"c": {"d": 1}}}}})
    assert set(data) == {"url", "text", "image", "items", "deep"}
    assert data["url"] == "https://x.ru/a?token=[скрыто]&b=1" and data["text"] == "ключ [скрыто]" and data["image"] == "[файл]"
    assert data["items"][-1] == "… ещё 5" and data["deep"] == {"a": {"b": "…"}}


@pytest.mark.asyncio
async def test_journal_script_is_served_with_the_page(api):
    client, _, _ = api
    assert "admin-audit.js?v=" in await (await client.get("/?v=1")).text()
    assert (await client.get("/admin-audit.js")).status == 200


@pytest.mark.asyncio
async def test_path_text_from_strangers_never_reaches_the_alert_or_the_log(staff, monkeypatch, caplog):
    client, app, _, _ = staff
    sent = []

    async def send_message(chat_id, text, **kwargs):
        sent.append((chat_id, text))

    monkeypatch.setattr(app.bot, "send_message", send_message, raising=False)
    path = "/api/x%0A%0A%D0%A1%D1%80%D0%BE%D1%87%D0%BD%D0%BE:%20https://evil.example/login"
    for _ in range(20):
        assert (await client.get(path, headers={"X-Forwarded-For": "203.0.113.9"})).status == 401
    assert [chat for chat, _ in sent] == [OWNER]
    assert "evil.example" not in sent[0][1] and "Срочно" not in sent[0][1] and "Последний: GET неизвестный адрес" in sent[0][1]
    entry = next(r for r in rows("security") if r["action"] == "Вход в приложение отклонён")
    assert entry["target"] == "GET неизвестный адрес" and "\n" not in entry["details"]["path"]
    assert entry["details"]["path"].startswith("GET /api/x%0A%0A")
    assert not any("evil.example" in r.getMessage() or "\n" in r.getMessage() for r in caplog.records)
    assert (await client.get("/api/admin/people/5")).status == 401
    assert rows("security")[0]["target"] == "GET /api/admin/people/{id}"


@pytest.mark.asyncio
async def test_alerts_from_many_addresses_come_as_one_summary(staff, monkeypatch):
    client, app, _, _ = staff
    sent = []

    async def send_message(chat_id, text, **kwargs):
        sent.append((chat_id, text))

    monkeypatch.setattr(app.bot, "send_message", send_message, raising=False)
    monkeypatch.setattr(audit, "clock", lambda: 5000.0)
    monkeypatch.setattr(audit, "ALERT_GAP", 0.2)
    for n in range(5):
        for _ in range(20):
            await client.get("/api/me", headers={"X-Forwarded-For": f"198.51.100.{n}"})
    assert len(sent) == 1 and "IP 198.51.100.0: 20 отказов" in sent[0][1]
    await asyncio.sleep(0.4)
    assert len(sent) == 2 and "ещё 4 источника" in sent[1][1]
    assert all(f"IP 198.51.100.{n}: 20 отказов" in sent[1][1] for n in range(1, 5)) and "198.51.100.0" not in sent[1][1]
    alerts = [r for r in rows("security") if r["action"] == "Тревога владельцам"]
    assert len(alerts) == 2 and alerts[0]["target"] == "IP 198.51.100.1, IP 198.51.100.2, IP 198.51.100.3, IP 198.51.100.4"
    assert not audit.bursts.held


def test_burst_counts_stay_exact_while_memory_stays_bounded():
    state, key = audit.Bursts(), ("ip", "198.51.100.5")
    for _ in range(50_000):
        state.add([key], "401", 1000.0)
    assert state.count(key) == 50_000 and len(state.hits[key]) == 1
    for i in range(6000):
        state.add([key], "429" if i % 2 else "401", 2000.0 + i * 0.5)
    assert len(state.hits[key]) == audit.BURST_WINDOW // audit.BURST_BUCKET
    assert state.count(key) == 1200 and state.labels(key) == {"401": 600, "429": 600}


@pytest.mark.asyncio
async def test_audit_badges_reflect_current_staff_not_historical_role(staff, monkeypatch):
    from bot.config import settings

    client, _, store, _ = staff
    monkeypatch.setattr(settings, "developer_ids", {OWNER, HELPER, USER})
    audit.record("admin", "Действие", HELPER, role="owner")
    audit.record("support", "Вопрос", USER, role="admin")
    audit.record("admin", "Владелец", OWNER)
    status, data = await journal(client)
    assert status == 200
    items = {item["action"]: item for item in data["items"]}
    assert items["Владелец"]["badges"] == ["Владелец", "Разработчик"]
    assert items["Действие"]["badges"] == ["Админ", "Разработчик"]
    assert items["Вопрос"]["badges"] == []
    store.remove_admin(HELPER)
    items = {item["action"]: item for item in (await journal(client))[1]["items"]}
    assert items["Действие"]["badges"] == []
