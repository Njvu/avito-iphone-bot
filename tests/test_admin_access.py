from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendPhoto

from bot import adminpanel, control, userbot
from bot.config import settings
from bot.db import Store
from test_webapp import api, head  # noqa: F401

OWNER, HELPER, USER = 99, 98, 1
URL = "/api/admin/access"


@pytest.fixture
def access(api, monkeypatch, tmp_path):
    client, app, _ = api
    store = Store(tmp_path / "bot.db")
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=store, monitor=None), raising=False)
    monkeypatch.setattr(settings, "admin_ids", {OWNER})
    monkeypatch.setattr(settings, "developer_ids", set())
    monkeypatch.setattr(settings, "webapp_url", "")
    monkeypatch.setattr(userbot, "admins", lambda: store.admin_ids(settings.admin_ids))
    calls = {"set": [], "delete": [], "wiped": []}

    async def set_my_commands(commands, scope=None):
        calls["set"].append(scope.chat_id)

    async def delete_my_commands(scope=None):
        calls["delete"].append(scope.chat_id)

    async def delete_messages(chat_id, message_ids):
        calls["wiped"].append((chat_id, list(message_ids)))

    async def send_photo(chat_id, photo, **kwargs):
        app.bot.photos.append((chat_id, kwargs.get("caption")))
        return SimpleNamespace(message_id=1000 + len(app.bot.photos), photo=None)

    for name, fake in (("set_my_commands", set_my_commands), ("delete_my_commands", delete_my_commands),
                       ("delete_messages", delete_messages), ("send_photo", send_photo)):
        monkeypatch.setattr(app.bot, name, fake, raising=False)
    yield client, app, store, calls
    store.db.close()


async def visit(client, uid):
    assert (await client.get("/api/me", headers=head(uid))).status == 200
    userbot.users.touch(uid, "Имя", "nick", False)


async def call(client, method, path, uid=OWNER, payload=None):
    response = await client.request(method, f"{URL}{path}", headers=head(uid), json={} if payload is None else payload)
    return response.status, await response.json()


def failing_send(app, monkeypatch):
    async def refuse(chat_id, photo, **kwargs):
        raise TelegramForbiddenError(SendPhoto(chat_id=chat_id, photo="x"), "bot was blocked by the user")

    monkeypatch.setattr(app.bot, "send_photo", refuse)


@pytest.mark.asyncio
async def test_status_shows_owners_admins_people_with_access_feedback_and_clean_chat(access):
    client, _, store, _ = access
    for uid in (USER, OWNER):
        await visit(client, uid)
    store.add_admin(HELPER, "Модератор")
    store.add_admin(OWNER, "")
    userbot.users.set_role(USER, "tester")
    userbot.users.db.execute("INSERT INTO offers VALUES(?,?,?,?,?)", ("c1", "s", "iPhone 13 Pro", "https://www.avito.ru/1", "2026-11-05T10:00:00"))
    userbot.users.add_feedback("c1", USER)
    userbot.users.add_feedback("gone", OWNER)
    status, data = await call(client, "GET", "/status")
    assert status == 200 and data["owner"] is True and data["me"] == OWNER
    assert data["owners"] == [{"id": OWNER, "name": "Имя", "username": "nick", "badges": ["Владелец"]}]
    assert data["admins"] == [{"id": HELPER, "name": "Модератор", "username": "", "badges": ["Админ"]}]
    assert [(t["id"], t["onboarded"], t["paused"]) for t in data["testers"]] == [(USER, False, False), (2, False, False)]
    feedback = {item["user"]["id"]: item for item in data["feedback"]}
    assert feedback[USER]["url"] == "https://www.avito.ru/1" and feedback[USER]["title"] == "iPhone 13 Pro"
    assert feedback[OWNER]["url"] == "" and feedback[OWNER]["title"] == ""
    assert data["ttl"] == 0 and [o["minutes"] for o in data["ttl_options"]] == list(userbot.TTL_TITLES)
    assert data["help"] == control.debug_help(True) and "/add_tester" in data["help"] and data["webapp"] is False


@pytest.mark.asyncio
async def test_owner_adds_and_removes_admins_with_command_menu(access):
    client, _, store, calls = access
    await visit(client, OWNER)
    await visit(client, USER)
    assert (await client.get(f"{URL}/status", headers=head(USER))).status == 403
    for bad in ({"id": "1"}, {"id": True}, {"id": 0}, {"id": -5}, {"id": 10 ** 15}, {"id": 777000}, {"id": None}, {}):
        assert (await call(client, "POST", "/admins", payload=bad))[0] == 400, bad
    status, data = await call(client, "POST", "/admins", payload={"id": OWNER})
    assert status == 400 and "владелец" in data["error"]
    status, data = await call(client, "POST", "/admins", payload={"id": USER})
    assert status == 200 and data["result"] == "✓ Имя — админ." and store.admins() == {USER: "Имя"}
    assert calls["set"] == [USER] and [a["id"] for a in data["admins"]] == [USER]
    assert (await call(client, "GET", "/status", uid=USER))[0] == 200
    assert (await call(client, "POST", "/admins", payload={"id": USER}))[1]["result"] == "Уже админ."
    assert (await call(client, "DELETE", f"/admins/{OWNER}"))[0] == 400
    assert (await call(client, "DELETE", "/admins/5"))[0] == 400 and not calls["delete"]
    status, data = await call(client, "DELETE", f"/admins/{USER}")
    assert status == 200 and data["admins"] == [] and calls["delete"] == [USER] and store.admins() == {}
    assert data["result"] == "Админка снята."
    assert (await call(client, "GET", "/status", uid=USER))[0] == 403


@pytest.mark.asyncio
async def test_admin_who_is_not_an_owner_cannot_change_admins(access):
    client, _, store, calls = access
    store.add_admin(HELPER, "")
    await visit(client, HELPER)
    status, data = await call(client, "GET", "/status", uid=HELPER)
    assert status == 200 and data["owner"] is False
    assert (await call(client, "POST", "/admins", uid=HELPER, payload={"id": USER}))[0] == 403
    assert (await call(client, "DELETE", f"/admins/{HELPER}", uid=HELPER))[0] == 403
    assert store.admins() == {HELPER: ""} and not calls["set"] and not calls["delete"]


@pytest.mark.asyncio
async def test_admin_who_is_not_an_owner_sees_people_with_access_but_cannot_change_access(access):
    client, app, store, _ = access
    store.add_admin(HELPER, "")
    await visit(client, HELPER)
    await visit(client, USER)
    userbot.users.set_role(USER, "tester")
    status, data = await call(client, "GET", "/status", uid=HELPER)
    assert status == 200 and USER in [t["id"] for t in data["testers"]]
    assert data["help"] == control.debug_help(False) and "/add_tester" not in data["help"]
    for method, path, payload in (("POST", "/testers", {"id": 4242}), ("DELETE", f"/testers/{USER}", None),
                                  ("POST", "/testers/convert", {"days": 30})):
        assert (await call(client, method, path, uid=HELPER, payload=payload))[0] == 403, path
        assert (await client.request(method, f"{URL}{path}", json=payload or {})).status == 401, path
    assert userbot.users.get(4242) is None and userbot.users.get(USER)["role"] == "tester" and not app.bot.photos
    assert userbot.billing.get(USER) is None


@pytest.mark.asyncio
async def test_access_is_opened_with_notice_and_closed(access, monkeypatch):
    client, app, _, _ = access
    await visit(client, OWNER)
    await visit(client, USER)
    assert (await call(client, "POST", "/testers", payload={"id": "1"}))[0] == 400
    status, data = await call(client, "POST", "/testers", payload={"id": USER})
    assert status == 200 and data["result"] == f"✓ Доступ для {USER} открыт навсегда, уведомление отправлено."
    assert userbot.users.get(USER)["role"] == "tester"
    assert app.bot.photos[-1] == (USER, userbot.ACCESS_OPENED) and [t["id"] for t in data["testers"]] == [USER, 2]
    failing_send(app, monkeypatch)
    status, data = await call(client, "POST", "/testers", payload={"id": 4242})
    assert status == 200 and "не нажимал Start" in data["result"] and userbot.users.get(4242)["role"] == "tester"
    assert (await call(client, "DELETE", f"/testers/{OWNER}"))[0] == 400
    status, data = await call(client, "DELETE", "/testers/5")
    assert status == 400 and data["error"] == "У этого человека нет доступа" and userbot.users.get(5) is None
    status, data = await call(client, "DELETE", f"/testers/{USER}")
    assert status == 200 and data["result"] == f"🗑 Доступ для {USER} закрыт." and userbot.users.get(USER)["role"] == "guest"
    assert [t["id"] for t in data["testers"]] == [2, 4242] and not userbot.has_access(USER) and userbot.has_access(4242)


@pytest.mark.asyncio
async def test_convert_people_with_access_grants_subscription_and_notifies(access):
    client, app, _, _ = access
    await visit(client, OWNER)
    for uid in (USER, 2):
        userbot.users.set_role(uid, "tester")
    for bad in ({"days": 0}, {"days": 366}, {"days": "30"}, {"days": True}, {}):
        assert (await call(client, "POST", "/testers/convert", payload=bad))[0] == 400, bad
    assert sorted(userbot.users.testers()) == [USER, 2]
    sent = len(app.bot.photos)
    status, data = await call(client, "POST", "/testers/convert", payload={"days": 30})
    assert status == 200 and data["result"] == "Переведено на подписку: 2." and data["testers"] == []
    for uid in (USER, 2):
        sub = userbot.billing.get(uid)
        assert userbot.users.get(uid)["role"] == "guest" and timedelta(days=29) < sub.ends_at - datetime.now() <= timedelta(days=30)
    assert sorted(chat for chat, _ in app.bot.photos[sent:]) == [USER, 2]
    assert all("Спасибо за тестирование" in caption for _, caption in app.bot.photos[sent:])


@pytest.mark.asyncio
async def test_clean_chat_delete_time_and_wipe(access):
    client, _, _, calls = access
    await visit(client, OWNER)
    for bad in ({"minutes": 45}, {"minutes": False}, {"minutes": True}, {"minutes": "60"}, {"minutes": None}):
        assert (await call(client, "POST", "/ttl", payload=bad))[0] == 400, bad
    status, data = await call(client, "POST", "/ttl", payload={"minutes": 60})
    assert status == 200 and data["ttl"] == 60 and userbot.users.ttl(OWNER) == 60
    assert (await call(client, "POST", "/ttl", payload={"minutes": 0}))[1]["ttl"] == 0
    userbot.remember(OWNER, 10, 11)
    status, data = await call(client, "POST", "/wipe")
    assert status == 200 and data["result"] == "Чат очищен" and calls["wiped"] == [(OWNER, [10, 11])]
    assert OWNER not in userbot.service_messages and userbot.users.service_ids().get(OWNER) is None


@pytest.mark.asyncio
async def test_client_screen_goes_to_the_admin_chat(access, monkeypatch):
    client, app, _, _ = access
    await visit(client, OWNER)
    status, _ = await call(client, "POST", "/client")
    assert status == 200 and app.bot.photos[-1] == (OWNER, userbot.APP_WELCOME)
    monkeypatch.setattr(settings, "webapp_url", "https://app.example.test/")
    status, data = await call(client, "POST", "/client")
    assert status == 200 and data["webapp"] is True and app.bot.photos[-1] == (OWNER, userbot.APP_WELCOME)
    failing_send(app, monkeypatch)
    status, data = await call(client, "POST", "/client")
    assert status == 400 and "Start" in data["error"]


@pytest.mark.asyncio
async def test_admins_cannot_be_granted_access_and_are_skipped_in_conversion(access):
    client, app, store, _ = access
    store.add_admin(HELPER, "")
    for uid in (OWNER, HELPER, USER):
        await visit(client, uid)
    for uid in (OWNER, HELPER):
        status, data = await call(client, "POST", "/testers", payload={"id": uid})
        assert status == 400 and data["error"] == "У админа и так полный доступ"
        assert userbot.users.get(uid)["role"] == "guest"
        userbot.users.set_role(uid, "tester")
    userbot.users.set_role(USER, "tester")
    before = len(app.bot.photos)
    status, data = await call(client, "POST", "/testers/convert", payload={"days": 30})
    assert status == 200 and data["result"] == "Переведено на подписку: 2."
    for uid in (OWNER, HELPER):
        assert userbot.users.get(uid)["role"] == "tester" and userbot.billing.get(uid) is None
    assert {uid for uid, _ in app.bot.photos[before:]} == {USER, 2}


@pytest.mark.asyncio
async def test_badges_follow_current_access_and_developer_ids(access, monkeypatch):
    client, _, store, _ = access
    monkeypatch.setattr(settings, "developer_ids", {OWNER, HELPER, USER})
    store.add_admin(HELPER, "Модератор")
    for uid in (OWNER, HELPER, USER):
        await visit(client, uid)
    owner = await (await client.get("/api/me", headers=head(OWNER))).json()
    helper = await (await client.get("/api/me", headers=head(HELPER))).json()
    user = await (await client.get("/api/me", headers=head(USER))).json()
    assert owner["badges"] == ["Владелец", "Разработчик"]
    assert helper["badges"] == ["Админ", "Разработчик"]
    assert "badges" not in user and control.badges(USER) == []
    data = (await call(client, "GET", "/status"))[1]
    assert data["owners"][0]["badges"] == owner["badges"]
    assert data["admins"][0]["badges"] == helper["badges"]
    store.remove_admin(HELPER)
    assert control.badges(HELPER) == []
    monkeypatch.setattr(settings, "developer_ids", set())
    assert control.badges(OWNER) == ["Владелец"]


def test_developer_ids_are_parsed_like_owner_ids(monkeypatch):
    from bot.config import Settings

    monkeypatch.setenv("DEVELOPER_IDS", " 99, 98,, 1 ")
    assert Settings().developer_ids == {99, 98, 1}
    monkeypatch.delenv("DEVELOPER_IDS")
    assert Settings().developer_ids == set()


@pytest.mark.asyncio
async def test_dated_access_over_forever_access_is_flagged_in_the_app(access):
    client, _, _, _ = access
    for uid in (OWNER, 5):
        await visit(client, uid)
    assert userbot.users.get(2)["role"] == "tester" and userbot.users.get(2)["access_until"] is None
    status, data = await call(client, "POST", "/testers", payload={"id": 2, "days": 30})
    until = userbot.users.get(2)["access_until"]
    assert status == 200 and until
    assert data["result"] == (f"✓ Доступ для 2 открыт {userbot.term_title(until)}, уведомление отправлено. "
                              f"Раньше был доступ навсегда — теперь {userbot.term_title(until)}.")
    for uid in (3, 5, 2):
        status, data = await call(client, "POST", "/testers", payload={"id": uid, "days": 30})
        assert status == 200 and "Раньше" not in data["result"], uid
    assert timedelta(days=59, hours=23) < datetime.fromisoformat(userbot.users.get(2)["access_until"]) - datetime.now()
