import asyncio
import io
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from aiohttp import FormData

from bot import audit, control, support, userbot
from bot.config import settings
from bot.db import Store
from bot.tickets import Tickets
from test_webapp import api, head  # noqa: F401

OWNER, HELPER, USER, OTHER, GUEST = 99, 98, 1, 2, 3
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 200
ADMIN = "/api/admin/support"


class Telegram:
    def __init__(self):
        self.messages, self.photos, self.deleted, self.files = [], [], [], {}
        self.last_id, self.fail_photo, self.fail_delete, self.refuse = 500, False, False, set()

    def next_id(self) -> int:
        self.last_id += 1
        return self.last_id

    def to(self, chat):
        return [text for c, text, _ in self.messages if c == chat]


@pytest.fixture
def desk(api, monkeypatch, tmp_path):
    client, app, _ = api
    store = Store(tmp_path / "bot.db")
    store.add_admin(HELPER, "Модератор")
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=store, monitor=SimpleNamespace(status={}, count=lambda kind: 0)), raising=False)
    monkeypatch.setattr(settings, "admin_ids", {OWNER})
    monkeypatch.setattr(settings, "developer_ids", set())
    monkeypatch.setattr(settings, "webapp_url", "")
    monkeypatch.setattr(userbot, "admins", lambda: store.admin_ids(settings.admin_ids))
    tg = Telegram()

    async def send_message(chat_id, text, reply_markup=None, **kwargs):
        if chat_id in tg.refuse:
            raise RuntimeError("bot was blocked by the user")
        tg.messages.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=tg.next_id())

    async def send_photo(chat_id, photo, caption=None, **kwargs):
        if tg.fail_photo:
            raise RuntimeError("PHOTO_INVALID_DIMENSIONS")
        file_id = f"file-{len(tg.files) + 1}"
        tg.files[file_id] = photo.data
        tg.photos.append((chat_id, caption, kwargs.get("disable_notification")))
        return SimpleNamespace(message_id=tg.next_id(), photo=[SimpleNamespace(file_id="small"), SimpleNamespace(file_id=file_id)])

    async def get_file(file_id):
        return SimpleNamespace(file_path=f"photos/{file_id}", file_size=len(tg.files[file_id]))

    async def download_file(path, timeout=30, **kwargs):
        return io.BytesIO(tg.files[path.rsplit("/", 1)[-1]])

    async def delete_messages(chat_id, message_ids):
        if tg.fail_delete:
            raise RuntimeError("Forbidden")
        tg.deleted.append((chat_id, list(message_ids)))

    for name, fake in (("send_message", send_message), ("send_photo", send_photo), ("get_file", get_file),
                       ("download_file", download_file), ("delete_messages", delete_messages)):
        monkeypatch.setattr(app.bot, name, fake, raising=False)
    for uid in (OWNER, HELPER, USER, OTHER, GUEST):
        userbot.users.touch(uid, "Имя", "nick")
    yield client, app, tg
    store.db.close()


async def call(client, method, path, uid=GUEST, payload=None, data=None):
    response = await client.request(method, path, headers=head(uid), **({"data": data} if data is not None else {"json": payload}))
    try:
        body = await response.json()
    except Exception:
        body = await response.read()
    return response.status, body


def form(text="", photo=None, ticket=None, name="photo.jpg"):
    data = FormData()
    data.add_field("text", text)
    if ticket is not None:
        data.add_field("ticket_id", str(ticket))
    if photo is not None:
        data.add_field("photo", photo, filename=name, content_type="image/jpeg")
    return data


def rows(kind):
    return audit.entries(kind, limit=1000)[0]


@pytest.mark.asyncio
async def test_person_without_access_writes_sees_own_tickets_and_staff_get_notices(desk):
    client, _, tg = desk
    assert not userbot.has_access(GUEST)
    assert (await call(client, "GET", "/api/searches"))[0] == 403
    status, data = await call(client, "POST", "/api/support", payload={"text": "  Не приходят объявления  "})
    assert status == 200 and data["ticket_id"] == 1 and data["new"] is True
    ticket = data["items"][0]
    assert (ticket["id"], ticket["status"], ticket["status_title"]) == (1, "open", "Ждёт ответа")
    assert ticket["messages"] == [{"id": 1, "mine": True, "author": "Вы", "text": "Не приходят объявления", "photo": None,
                                   "at": ticket["messages"][0]["at"]}]
    assert data["limits"] == {"text": 2000, "photo_mb": 5, "open": 3, "hour": 10}
    notice = "📨 Новое обращение №1 от Имя (@nick, 3): Не приходят объявления"
    assert tg.to(OWNER) == [notice] and tg.to(HELPER) == [notice] and tg.to(GUEST) == []
    assert len(userbot.tickets.due_notices(datetime.now() + timedelta(days=1))) == 2
    status, again = await call(client, "POST", "/api/support", payload={"ticket_id": 1, "text": "Дополню"})
    assert status == 200 and again["new"] is False and len(again["items"]) == 1 and len(again["items"][0]["messages"]) == 2
    assert (await call(client, "GET", "/api/support", USER))[1]["items"] == []
    assert (await call(client, "POST", "/api/support", USER, {"ticket_id": 1, "text": "чужое"}))[0] == 404
    mine = (await call(client, "GET", "/api/support"))[1]
    assert [len(t["messages"]) for t in mine["items"]] == [2]
    assert [(r["action"], r["actor"], r["role"], r["details"]["text"]) for r in rows("support")] == [
        ("Сообщение в обращение №1", GUEST, "user", "Дополню"), ("Новое обращение №1", GUEST, "user", "Не приходят объявления")]


@pytest.mark.asyncio
async def test_blocked_people_and_strangers_are_refused(desk):
    client, _, _ = desk
    userbot.users.set_role(GUEST, "blocked")
    me = (await call(client, "GET", "/api/me"))[1]
    assert me["support"] is False and me["access"] is False
    assert (await call(client, "GET", "/api/support"))[0] == 403
    assert (await call(client, "POST", "/api/support", payload={"text": "Пустите"}))[0] == 403
    assert (await call(client, "GET", "/api/support/photo/1"))[0] == 403
    assert userbot.tickets.counts() == {"open": 0, "answered": 0, "closed": 0}
    for method, path in (("GET", "/api/support"), ("POST", "/api/support"), ("GET", "/api/support/photo/1")):
        assert (await client.request(method, path, json={"text": "x"})).status == 401
    assert (await call(client, "GET", "/api/me", USER))[1]["support"] is True


@pytest.mark.asyncio
async def test_limits_text_open_tickets_and_messages_per_hour(desk):
    client, _, _ = desk
    for payload, error in (({"text": "x" * 2001}, "до 2000"), ({"text": "   "}, "Напишите сообщение"), ({}, "Напишите сообщение"),
                           ({"text": 5}, "Проверьте текст"), ({"text": "ok", "ticket_id": "abc"}, "номер обращения"),
                           ({"text": "ok", "ticket_id": True}, "номер обращения")):
        status, data = await call(client, "POST", "/api/support", payload=payload)
        assert status == 400 and error in data["error"], payload
    assert (await call(client, "POST", "/api/support", payload={"text": "x" * 2000}))[0] == 200
    for text in ("второе", "третье"):
        assert (await call(client, "POST", "/api/support", payload={"text": text}))[1]["new"] is True
    status, data = await call(client, "POST", "/api/support", payload={"text": "четвёртое"})
    assert status == 400 and "уже 3 обращения" in data["error"]
    assert (await call(client, "POST", "/api/support", payload={"ticket_id": 1, "text": "в старое"}))[0] == 200
    assert (await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": "Ответили"}))[0] == 200
    status, data = await call(client, "POST", "/api/support", payload={"text": "четвёртое"})
    assert status == 200 and data["ticket_id"] == 4
    for i in range(5):
        assert (await call(client, "POST", "/api/support", payload={"ticket_id": 4, "text": f"ещё {i}"}))[0] == 200
    status, data = await call(client, "POST", "/api/support", payload={"ticket_id": 4, "text": "одиннадцатое"})
    assert status == 400 and "10 сообщений в час" in data["error"]
    with userbot.tickets.db:
        userbot.tickets.db.execute("UPDATE support_messages SET created_at=?", ((datetime.now() - timedelta(minutes=61)).isoformat(),))
    assert (await call(client, "POST", "/api/support", payload={"ticket_id": 4, "text": "через час"}))[0] == 200


@pytest.mark.asyncio
async def test_message_to_a_closed_ticket_opens_a_new_one(desk):
    client, _, tg = desk
    await call(client, "POST", "/api/support", payload={"text": "Вопрос"})
    assert (await call(client, "POST", f"{ADMIN}/1/close", HELPER, {}))[0] == 200
    status, data = await call(client, "POST", "/api/support", payload={"ticket_id": 1, "text": "Ещё вопрос"})
    assert status == 200 and data["new"] is True and data["ticket_id"] == 2
    assert [(t["id"], t["status"]) for t in data["items"]] == [(2, "open"), (1, "closed")]
    assert tg.to(OWNER)[-1].startswith("📨 Новое обращение №2 от Имя")


@pytest.mark.asyncio
async def test_photo_goes_to_telegram_once_and_is_streamed_back_with_type_check(desk):
    client, _, tg = desk
    status, data = await call(client, "POST", "/api/support", data=form("Скрин оплаты", JPEG))
    assert status == 200 and data["ticket_id"] == 1
    assert tg.photos == [(GUEST, "📎 Фото к обращению №1", True)]
    message = userbot.tickets.message(1)
    assert message["photo_file_id"] == "file-1" and message["text"] == "Скрин оплаты"
    columns = {row[1] for row in userbot.tickets.db.execute("PRAGMA table_info(support_messages)")}
    assert columns == {"id", "ticket_id", "author_id", "role", "text", "photo_file_id", "created_at"}
    assert data["items"][0]["messages"][0]["photo"] == "/api/support/photo/1"
    assert tg.to(OWNER) == ["📨 Новое обращение №1 от Имя (@nick, 3): Скрин оплаты\n📎 Фото"]
    response = await client.get("/api/support/photo/1", headers=head(GUEST))
    assert response.status == 200 and response.content_type == "image/jpeg" and await response.read() == JPEG
    assert response.headers["Cache-Control"] == "no-store" and response.headers["X-Content-Type-Options"] == "nosniff"
    assert (await call(client, "GET", "/api/support/photo/1", USER))[0] == 404
    assert (await call(client, "GET", f"{ADMIN}/photo/1", USER))[0] == 403
    admin = await client.get(f"{ADMIN}/photo/1", headers=head(HELPER))
    assert admin.status == 200 and await admin.read() == JPEG
    status, data = await call(client, "POST", "/api/support", data=form("", PNG, ticket=1, name="shot.png"))
    assert status == 200 and data["items"][0]["messages"][1]["text"] == ""
    png = await client.get("/api/support/photo/2", headers=head(GUEST))
    assert png.status == 200 and png.content_type == "image/png"
    assert tg.to(HELPER)[-1] == "📨 Обращение №1, ещё сообщение от Имя (@nick, 3): 📎 Фото"
    assert list(support.photo_cache) == ["file-1", "file-2"]
    support.photo_cache.clear()
    tg.files["file-2"] = b"<html>not a picture</html>"
    status, data = await call(client, "GET", "/api/support/photo/2")
    assert status == 502 and "не загрузилось" in data["error"]
    tg.files["file-2"] = PNG[:8] + b"x" * support.PHOTO_MAX
    assert (await call(client, "GET", "/api/support/photo/2"))[0] == 502
    assert (await call(client, "GET", "/api/support/photo/3"))[0] == 404
    assert (await call(client, "POST", "/api/support", payload={"text": "без фото", "ticket_id": 1}))[0] == 200
    assert (await call(client, "GET", "/api/support/photo/3"))[0] == 404


@pytest.mark.asyncio
async def test_bad_photos_are_refused_and_leave_no_ticket(desk):
    client, _, tg = desk
    status, data = await call(client, "POST", "/api/support", data=form("gif", b"GIF89a" + b"g" * 50))
    assert status == 400 and "JPG или PNG" in data["error"]
    status, data = await call(client, "POST", "/api/support", data=form("big", JPEG[:4] + b"x" * support.PHOTO_MAX))
    assert status == 400 and "больше 5 МБ" in data["error"]
    tg.fail_photo = True
    status, data = await call(client, "POST", "/api/support", data=form("broken", JPEG))
    assert status == 400 and "Не получилось загрузить фото" in data["error"]
    assert (await call(client, "GET", "/api/support"))[1]["items"] == [] and userbot.tickets.ticket(1) is None
    assert tg.photos == [] and tg.messages == [] and rows("support") == []
    tg.fail_photo = False
    status, data = await call(client, "POST", "/api/support", data=form("", JPEG))
    assert status == 200 and data["ticket_id"] > 1


@pytest.mark.asyncio
async def test_admins_and_owners_list_reply_and_close(desk):
    client, _, tg = desk
    for text in ("Первый вопрос", "Второй вопрос"):
        await call(client, "POST", "/api/support", payload={"text": text})
    await call(client, "POST", "/api/support", USER, {"text": "Вопрос тестера"})
    for uid in (OWNER, HELPER):
        status, data = await call(client, "GET", f"{ADMIN}/", uid)
        assert status == 200 and data["counts"] == {"open": 3, "answered": 0, "closed": 0}
        assert [item["id"] for item in data["items"]] == [3, 2, 1]
    item = data["items"][0]
    assert item["user"] == {"id": USER, "name": "Имя", "username": "nick"} and item["preview"] == "Вопрос тестера"
    assert (item["messages"], item["photos"], item["last_role"], item["status_title"]) == (1, 0, "user", "Ждёт ответа")
    assert (await call(client, "GET", f"{ADMIN}/?status=bogus", HELPER))[0] == 400
    assert (await call(client, "GET", "/api/admin/overview", HELPER))[1]["support"] == {"open": 3}
    status, data = await call(client, "POST", f"{ADMIN}/1/reply", HELPER, {"text": "  Проверим  "})
    assert status == 200 and data["delivered"] is True and data["result"] == "Ответ отправлен"
    ticket = data["ticket"]
    assert ticket["status"] == "answered" and ticket["user"]["id"] == GUEST and ticket["user"]["status_title"]
    assert [(m["role"], m["text"]) for m in ticket["messages"]] == [("user", "Первый вопрос"), ("admin", "Проверим")]
    assert ticket["messages"][1]["author"] == {"id": HELPER, "name": "Имя", "username": "nick", "badges": ["Админ"]}
    assert tg.to(GUEST) == ["💬 Ответ поддержки по обращению №1: Проверим"]
    owner_reply = (await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": "Готово"}))[1]["ticket"]
    assert owner_reply["messages"][-1]["role"] == "owner" and owner_reply["messages"][-1]["role_title"] == "Владелец"
    mine = (await call(client, "GET", "/api/support"))[1]["items"]
    assert [(m["author"], m["mine"]) for m in mine[-1]["messages"]] == [("Вы", True), ("Поддержка", False), ("Поддержка", False)]
    assert "author_id" not in str(mine) and str(HELPER) not in str(mine)
    for payload in ({"text": ""}, {"text": "x" * 2001}, {}):
        assert (await call(client, "POST", f"{ADMIN}/1/reply", HELPER, payload))[0] == 400
    assert (await call(client, "POST", f"{ADMIN}/77/reply", HELPER, {"text": "кому?"}))[0] == 404
    assert (await call(client, "GET", f"{ADMIN}/77", HELPER))[0] == 404
    status, data = await call(client, "POST", f"{ADMIN}/1/close", HELPER, {})
    assert status == 200 and data["ticket"]["status"] == "closed" and data["ticket"]["closed_by"]["id"] == HELPER
    assert tg.to(GUEST)[-1] == "✅ Обращение №1 закрыто. Если вопрос остался — напишите в поддержку, откроется новое обращение."
    assert (await call(client, "POST", f"{ADMIN}/1/close", OWNER, {}))[0] == 400
    status, data = await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": "Ещё"})
    assert status == 400 and "закрыто" in data["error"]
    data = (await call(client, "GET", f"{ADMIN}/?status=closed", OWNER))[1]
    assert [item["id"] for item in data["items"]] == [1] and data["counts"] == {"open": 2, "answered": 0, "closed": 1}
    full = (await call(client, "GET", f"{ADMIN}/1", OWNER))[1]
    assert full["id"] == 1 and len(full["messages"]) == 3 and full["closed_at"]
    actions = [(r["action"], r["actor"], r["role"], r["target"]) for r in rows("support") if r["actor"] in (OWNER, HELPER)]
    assert actions == [("Закрыть обращение №1", HELPER, "admin", str(GUEST)), ("Ответ на обращение №1", OWNER, "owner", str(GUEST)),
                       ("Ответ на обращение №1", HELPER, "admin", str(GUEST))]
    reply_row = next(r for r in rows("support") if r["actor"] == HELPER and r["action"].startswith("Ответ"))
    assert reply_row["details"]["data"] == {"ticket": 1, "text": "Проверим"} and reply_row["details"]["result"] == "Ответ отправлен"
    assert not [r for r in rows("admin") if "/support/" in r["details"].get("path", "")]


@pytest.mark.asyncio
async def test_people_without_admin_rights_cannot_reach_support_admin(desk):
    client, _, _ = desk
    await call(client, "POST", "/api/support", payload={"text": "Вопрос"})
    for uid in (USER, GUEST):
        for method, path in (("GET", f"{ADMIN}/"), ("GET", f"{ADMIN}/1"), ("POST", f"{ADMIN}/1/reply"), ("POST", f"{ADMIN}/1/close"),
                             ("GET", f"{ADMIN}/photo/1")):
            assert (await call(client, method, path, uid, {"text": "x"}))[0] == 403, (uid, path)
            assert (await client.request(method, path, json={"text": "x"})).status == 401, path
    assert userbot.tickets.ticket(1)["status"] == "open"


@pytest.mark.asyncio
async def test_failed_delivery_is_reported_and_buttons_open_the_app(desk, monkeypatch):
    client, _, tg = desk
    monkeypatch.setattr(settings, "webapp_url", "https://app.example/")
    tg.refuse.add(HELPER)
    await call(client, "POST", "/api/support", payload={"text": "Вопрос"})
    (chat, text, markup), = [m for m in tg.messages if m[0] == OWNER]
    assert markup.inline_keyboard[0][0].web_app.url.endswith("&go=admin-support-1") and tg.to(HELPER) == []
    tg.refuse.add(GUEST)
    status, data = await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": "Ответ"})
    assert status == 200 and data["delivered"] is False and "не доставлен" in data["result"]
    tg.refuse.discard(GUEST)
    await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": "Ответ 2"})
    assert tg.messages[-1][2].inline_keyboard[0][0].web_app.url.endswith("&go=support-1")
    await call(client, "POST", f"{ADMIN}/1/close", OWNER, {})
    assert tg.messages[-1][2].inline_keyboard[0][0].web_app.url.endswith("&go=support-1")


@pytest.mark.asyncio
async def test_notices_are_deleted_after_twelve_hours(desk):
    client, app, tg = desk
    await call(client, "POST", "/api/support", data=form("Вопрос", JPEG))
    await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": "Ответ"})
    await call(client, "POST", f"{ADMIN}/1/close", OWNER, {})
    sent = {(GUEST, 501), (HELPER, 502), (OWNER, 503), (GUEST, 504), (GUEST, 505)}
    assert {(chat, mid) for chat, mid, _ in userbot.tickets.due_notices(datetime.now())} == sent
    now = datetime.now()
    assert await support.sweep(app.bot, now + timedelta(hours=11)) == 0 and tg.deleted == []
    assert await support.sweep(app.bot, now + timedelta(hours=12, minutes=1)) == 5
    assert sorted(tg.deleted) == [(GUEST, [501, 504, 505]), (HELPER, [502]), (OWNER, [503])]
    assert userbot.tickets.due_notices(now + timedelta(days=5)) == []
    await call(client, "POST", "/api/support", payload={"text": "Ещё"})
    tg.fail_delete = True
    assert await support.sweep(app.bot, now + timedelta(hours=13)) == 0
    assert len(userbot.tickets.due_notices(now + timedelta(days=5))) == 2
    assert await support.sweep(app.bot, now + timedelta(hours=48)) == 2
    assert userbot.tickets.due_notices(now + timedelta(days=5)) == []


@pytest.mark.asyncio
async def test_parallel_photo_posts_cannot_pass_the_hourly_limit(desk, monkeypatch):
    client, app, tg = desk
    assert (await call(client, "POST", "/api/support", payload={"text": "Вопрос"}))[0] == 200
    fast = app.bot.send_photo

    async def slow(chat_id, photo, caption=None, **kwargs):
        await asyncio.sleep(0.1)
        return await fast(chat_id, photo, caption=caption, **kwargs)

    monkeypatch.setattr(app.bot, "send_photo", slow, raising=False)
    results = await asyncio.gather(*(call(client, "POST", "/api/support", data=form("фото", JPEG, ticket=1)) for _ in range(30)))
    assert [status for status, _ in results].count(200) >= 1
    assert all(status == 200 or (status == 400 and body["error"] == support.BUSY) for status, body in results)
    assert userbot.tickets.sent_since(GUEST, datetime.now() - timedelta(hours=1)) <= support.HOUR_MAX
    assert len(tg.to(OWNER)) <= support.HOUR_MAX and not support.sending
    for i in range(12):
        await call(client, "POST", "/api/support", payload={"ticket_id": 1, "text": f"ещё {i}"})
    assert userbot.tickets.sent_since(GUEST, datetime.now() - timedelta(hours=1)) == support.HOUR_MAX


@pytest.mark.asyncio
async def test_ticket_closed_during_photo_upload_gets_a_new_ticket(desk, monkeypatch):
    client, app, tg = desk
    await call(client, "POST", "/api/support", payload={"text": "Вопрос"})
    upload = app.bot.send_photo

    async def closing(chat_id, photo, caption=None, **kwargs):
        userbot.tickets.close(1, OWNER, datetime.now())
        return await upload(chat_id, photo, caption=caption, **kwargs)

    monkeypatch.setattr(app.bot, "send_photo", closing, raising=False)
    status, data = await call(client, "POST", "/api/support", data=form("скрин", JPEG, ticket=1))
    assert status == 200 and data["new"] is True and data["ticket_id"] == 2
    first, second = userbot.tickets.ticket(1), userbot.tickets.ticket(2)
    assert first["status"] == "closed" and first["closed_at"] and len(userbot.tickets.messages(1)) == 1
    assert second["status"] == "open" and userbot.tickets.messages(2)[0]["photo_file_id"] == "file-1"
    assert tg.to(OWNER)[-1].startswith("📨 Новое обращение №2 от Имя")


@pytest.mark.asyncio
async def test_photo_views_share_one_download_and_run_few_at_once(desk, monkeypatch):
    client, app, _ = desk
    for i in range(5):
        assert (await call(client, "POST", "/api/support", data=form(f"фото {i}", JPEG, ticket=1 if i else None)))[0] == 200
    real, calls, flight = app.bot.download_file, [], {"now": 0, "peak": 0}

    async def slow(path, timeout=30, **kwargs):
        calls.append(path)
        flight["now"] += 1
        flight["peak"] = max(flight["peak"], flight["now"])
        await asyncio.sleep(0.05)
        flight["now"] -= 1
        return await real(path, timeout=timeout, **kwargs)

    monkeypatch.setattr(app.bot, "download_file", slow, raising=False)
    views = await asyncio.gather(*(client.get("/api/support/photo/1", headers=head(GUEST)) for _ in range(40)))
    assert [r.status for r in views] == [200] * 40 and calls == ["photos/file-1"] and not support.photo_jobs
    assert {await r.read() for r in views} == {JPEG}
    views = await asyncio.gather(*(client.get(f"/api/support/photo/{i}", headers=head(GUEST)) for i in range(1, 6)))
    assert [r.status for r in views] == [200] * 5 and len(calls) == 5 and flight["peak"] <= support.DOWNLOADS
    assert list(support.photo_cache) == ["file-1", "file-2", "file-3", "file-4", "file-5"]
    support.photo_cache["file-1"] = (0.0, JPEG, "image/jpeg")
    assert (await client.get(f"{ADMIN}/photo/1", headers=head(OWNER))).status == 200 and len(calls) == 6
    monkeypatch.setattr(support, "PHOTO_CACHE_BYTES", len(JPEG) * 2)
    support.keep_photo("file-9", (JPEG, "image/jpeg"), 0.0)
    assert len(support.photo_cache) == 2 and "file-9" in support.photo_cache


@pytest.mark.asyncio
async def test_support_staff_identity_is_private_and_badges_stay_in_admin_view(desk, monkeypatch):
    client, _, tg = desk
    monkeypatch.setattr(settings, "developer_ids", {OWNER, HELPER, GUEST})
    await call(client, "POST", "/api/support", data=form("Вопрос", JPEG))
    await call(client, "POST", f"{ADMIN}/1/reply", HELPER, {"text": "Ответ"})
    await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": "Готово"})
    full = (await call(client, "GET", f"{ADMIN}/1", HELPER))[1]
    assert full["user"] == {"id": GUEST, "name": "Имя", "username": "nick", "status_title": full["user"]["status_title"]}
    assert full["messages"][1]["author"]["badges"] == ["Админ", "Разработчик"]
    assert full["messages"][2]["author"]["badges"] == ["Владелец", "Разработчик"]
    assert "badges" not in full["messages"][0]["author"]
    await call(client, "POST", f"{ADMIN}/1/close", HELPER, {})
    mine = (await call(client, "GET", "/api/support"))[1]["items"][0]
    assert mine["status"] == "closed"
    assert mine["messages"][0]["photo"] == "/api/support/photo/1"
    for msg in mine["messages"][1:]:
        assert msg["author"] == "Поддержка" and msg["mine"] is False
        assert set(msg) == {"id", "mine", "author", "text", "photo", "at"}
    assert tg.to(GUEST) == ["💬 Ответ поддержки по обращению №1: Ответ", "💬 Ответ поддержки по обращению №1: Готово",
                           "✅ Обращение №1 закрыто. Если вопрос остался — напишите в поддержку, откроется новое обращение."]
    assert tg.photos == [(GUEST, "📎 Фото к обращению №1", True)]
    assert (await client.get("/api/support/photo/1", headers=head(GUEST))).status == 200


def test_wait_title_boundaries():
    seconds = (-5, 59, 60, 3599, 3600, 61 * 60, 90 * 60, 25 * 3600, 2 * 86400, 5 * 86400 + 7200)
    assert [support.wait_title(s) for s in seconds] == ["меньше минуты", "меньше минуты", "1 мин", "59 мин", "1 ч", "1 ч 1 мин",
                                                       "1 ч 30 мин", "1 день 1 ч", "2 дня", "5 дней 2 ч"]


@pytest.mark.asyncio
async def test_open_queue_puts_the_longest_wait_first_and_shows_it(desk):
    client, app, _ = desk
    now = datetime.now().replace(microsecond=0)

    async def write(uid, text, minutes, number=None):
        data = {"text": text, **({"ticket_id": number} if number else {})}
        return await support.write(app.bot, uid, data, None, now=now - timedelta(minutes=minutes))

    await write(GUEST, "Вопрос", 180)
    await support.answer(app.bot, OWNER, 1, "Ответ", now=now - timedelta(hours=2))
    await write(GUEST, "ну что там?", 90, 1)
    await write(GUEST, "ау", 10, 1)
    await write(USER, "Свой вопрос", 5)
    await write(OTHER, "Отвеченный", 300)
    await support.answer(app.bot, HELPER, 3, "Готово", now=now - timedelta(minutes=200))
    await write(OTHER, "Закрытый", 400)
    await support.close(app.bot, OWNER, 4, now=now - timedelta(minutes=350))
    assert [(t["id"], t["wait"]) for t in support.admin_list("open", now)["items"]] == [(1, "1 ч 30 мин"), (2, "5 мин")]
    assert [(t["id"], t["wait"]) for t in support.admin_list("", now)["items"]] == [(2, "5 мин"), (1, "1 ч 30 мин"), (3, ""), (4, "")]
    assert [support.admin_ticket(n, now)["wait"] for n in (1, 2, 3, 4)] == ["1 ч 30 мин", "5 мин", "", ""]
    status, listed = await call(client, "GET", f"{ADMIN}/?status=open", OWNER)
    assert status == 200 and [t["id"] for t in listed["items"]] == [1, 2] and all(t["wait"] for t in listed["items"])
    assert (await call(client, "GET", f"{ADMIN}/1", OWNER))[1]["wait"]
    await support.answer(app.bot, OWNER, 1, "Смотрим", now=now - timedelta(minutes=3))
    await write(GUEST, "жду", 1, 1)
    assert support.admin_ticket(1, now)["wait"] == "1 мин"
    assert [(t["id"], t["wait"]) for t in support.admin_list("open", now)["items"]] == [(2, "5 мин"), (1, "1 мин")]


@pytest.mark.asyncio
async def test_new_support_replies_stay_unread_until_seen(desk):
    client, _, _ = desk

    async def unread():
        me = (await call(client, "GET", "/api/me"))[1]
        return me["support_unread"], [t["unread"] for t in (await call(client, "GET", "/api/support"))[1]["items"]]

    async def reply(text):
        return (await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": text}))[1]["ticket"]["messages"][-1]["id"]

    assert not userbot.has_access(GUEST)
    await call(client, "POST", "/api/support", payload={"text": "Вопрос"})
    assert await unread() == (0, [False])
    first = await reply("Ответ")
    assert await unread() == (1, [True])
    assert await call(client, "POST", "/api/support/1/seen", payload={"last": first}) == (200, {"unread": 0})
    assert await unread() == (0, [False])
    await reply("Ещё ответ")
    assert await unread() == (1, [True])
    assert await call(client, "POST", "/api/support/1/seen", payload={"last": first}) == (200, {"unread": 1})
    assert await call(client, "POST", "/api/support/1/seen", payload={"last": 10 ** 8}) == (200, {"unread": 0})
    await reply("Третий ответ")
    assert await unread() == (1, [True])
    await call(client, "POST", "/api/support", payload={"ticket_id": 1, "text": "Спасибо"})
    assert await unread() == (0, [False])
    for payload in ({}, {"last": "5"}, {"last": "x"}, {"last": True}, {"last": -1}, {"last": 0}, {"last": 10 ** 9}, {"last": 1.5}):
        status, data = await call(client, "POST", "/api/support/1/seen", payload=payload)
        assert status == 400 and data["error"] == "Проверьте запрос", payload
    assert (await call(client, "POST", "/api/support/1/seen", USER, {"last": 1}))[0] == 404
    assert (await call(client, "POST", "/api/support/77/seen", payload={"last": 1}))[0] == 404
    assert (await client.post("/api/support/1/seen", json={"last": 1})).status == 401
    await reply("Последний ответ")
    userbot.users.set_role(GUEST, "blocked")
    assert (await call(client, "POST", "/api/support/1/seen", payload={"last": 1}))[0] == 403
    assert (await call(client, "GET", "/api/me"))[1]["support_unread"] == 0
    assert userbot.tickets.unread(GUEST) == 1


def test_old_database_gets_read_marks_without_new_answers(tmp_path):
    db = sqlite3.connect(tmp_path / "old.db")
    db.executescript("""
CREATE TABLE support_tickets (id INTEGER PRIMARY KEY, user_id INTEGER, status TEXT, created_at TEXT, updated_at TEXT, closed_at TEXT,
                              closed_by INTEGER);
CREATE TABLE support_messages (id INTEGER PRIMARY KEY, ticket_id INTEGER, author_id INTEGER, role TEXT, text TEXT, photo_file_id TEXT,
                               created_at TEXT);
INSERT INTO support_tickets VALUES (1, 5, 'answered', '2026-11-01T10:00:00', '2026-11-01T11:00:00', NULL, NULL);
INSERT INTO support_tickets VALUES (2, 5, 'closed', '2026-11-02T10:00:00', '2026-11-02T12:00:00', '2026-11-02T12:00:00', 99);
INSERT INTO support_messages VALUES (1, 1, 5, 'user', 'Вопрос', NULL, '2026-11-01T10:00:00');
INSERT INTO support_messages VALUES (2, 1, 99, 'owner', 'Ответ', NULL, '2026-11-01T11:00:00');
INSERT INTO support_messages VALUES (3, 2, 5, 'user', 'Ещё', NULL, '2026-11-02T10:00:00');
INSERT INTO support_messages VALUES (4, 2, 98, 'admin', 'Готово', NULL, '2026-11-02T11:00:00');
""")
    store = Tickets(db)
    assert store.unread(5) == 0 and [t["unread"] for t in store.mine(5, 10)] == [0, 0]
    store.add(1, 99, "owner", "Дополнение", None, datetime(2026, 11, 3))
    Tickets(db)
    assert store.unread(5) == 1 and [t["unread"] for t in store.mine(5, 10)] == [1, 0]
    db.close()


@pytest.mark.asyncio
async def test_staff_cannot_close_over_a_follow_up_they_have_not_seen(desk):
    client, _, tg = desk
    await call(client, "POST", "/api/support", payload={"text": "Вопрос"})
    seen = (await call(client, "GET", f"{ADMIN}/1", OWNER))[1]["messages"][-1]["id"]
    await call(client, "POST", "/api/support", payload={"ticket_id": 1, "text": "и ещё вопрос"})
    status, data = await call(client, "POST", f"{ADMIN}/1/close", OWNER, {"last": seen})
    assert status == 400 and data["error"] == "Человек дописал в обращение — проверьте переписку"
    assert userbot.tickets.ticket(1)["status"] == "open" and not [text for text in tg.to(GUEST) if "закрыто" in text]
    status, data = await call(client, "POST", f"{ADMIN}/1/reply", HELPER, {"text": "Смотрим", "last": seen})
    assert status == 200 and data["result"] == "Ответ отправлен. Пока вы писали, человек дописал — проверьте переписку"
    assert [m["text"] for m in data["ticket"]["messages"]] == ["Вопрос", "и ещё вопрос", "Смотрим"]
    fresh = data["ticket"]["messages"][-1]["id"]
    for bad in ("x", "3", True, -1, 0, 10 ** 9, 1.5):
        for path in ("close", "reply"):
            status, data = await call(client, "POST", f"{ADMIN}/1/{path}", OWNER, {"text": "Ок", "last": bad})
            assert status == 400 and data["error"] == "Проверьте запрос", (path, bad)
    assert len(userbot.tickets.messages(1)) == 3 and userbot.tickets.ticket(1)["status"] == "answered"
    assert not [r for r in rows("support") if r["action"] == "Закрыть обращение №1"]
    status, data = await call(client, "POST", f"{ADMIN}/1/reply", OWNER, {"text": "Готово", "last": fresh})
    assert status == 200 and data["result"] == "Ответ отправлен"
    status, data = await call(client, "POST", f"{ADMIN}/1/close", OWNER, {"last": fresh})
    assert status == 200 and data["ticket"]["status"] == "closed" and tg.to(GUEST)[-1].startswith("✅ Обращение №1 закрыто")
    assert (await call(client, "POST", f"{ADMIN}/1/close", OWNER, {"last": fresh}))[1]["error"] == "Обращение уже закрыто"
    assert [(r["actor"], r["target"]) for r in rows("support") if r["action"] == "Закрыть обращение №1"] == [(OWNER, str(GUEST))]
    await call(client, "POST", "/api/support", USER, {"text": "Без отметки"})
    assert (await client.post(f"{ADMIN}/2/close", headers=head(HELPER))).status == 200
    assert userbot.tickets.ticket(2)["status"] == "closed"
