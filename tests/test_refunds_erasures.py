import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from bot import audit, control, deadlines, erasures, forget, refunds, userbot
from bot.billing import Billing
from bot.config import settings
from bot.tickets import Tickets
from test_support import ADMIN, GUEST, HELPER, OTHER, OWNER, USER, call, desk  # noqa: F401
from test_webapp import api  # noqa: F401

NOW = datetime(2026, 11, 16, 12, 0)
ERASURES = "/api/admin/erasures"


def paid(billing, charge, uid, moment, plan="month", amount=29900, currency="RUB", test=False):
    return billing.pay(charge, f"p-{charge}", uid, plan, amount, currency, moment, test=test)


@pytest.fixture
def covers(desk):
    client, app, tg = desk
    real = app.bot.send_photo

    async def send_photo(chat_id, photo, caption=None, **kwargs):
        if hasattr(photo, "data"):
            return await real(chat_id, photo, caption=caption, **kwargs)
        tg.photos.append((chat_id, caption, kwargs.get("disable_notification")))
        return SimpleNamespace(message_id=tg.next_id(), photo=[SimpleNamespace(file_id="small"), SimpleNamespace(file_id="cover")])

    app.bot.send_photo = send_photo
    return desk


@pytest.fixture
def billing():
    db = sqlite3.connect(":memory:")
    yield Billing(db)
    db.close()


def test_partly_used_month_returns_the_unused_part_rounded_down(billing):
    paid(billing, "a", 1, NOW - timedelta(days=10))
    items = refunds.calculate(billing, 1, NOW)
    assert [(p.amount, p.paid, p.left_days, p.total_days) for p in items] == [(199, 299, 20, 30)]
    assert refunds.total(items) == 199


def test_future_extended_period_is_returned_whole_and_the_old_one_by_time(billing):
    paid(billing, "a", 1, NOW - timedelta(days=10))
    paid(billing, "b", 1, NOW - timedelta(days=5))
    items = refunds.calculate(billing, 1, NOW)
    assert [(p.charge_id, p.amount, p.left_days, p.total_days) for p in items] == [("a", 199, 20, 30), ("b", 299, 30, 30)]
    assert refunds.total(items) == 498


def test_free_days_are_not_money(billing):
    billing.set_trial_hours(24)
    billing.start_trial(1, NOW)
    billing.grant(2, 30, 99, NOW)
    billing.admin_grant(3, 5, 99, NOW)
    for uid in (1, 2, 3):
        assert refunds.calculate(billing, uid, NOW) == []
    paid(billing, "a", 4, NOW - timedelta(days=15))
    billing.grant(4, 30, 99, NOW)
    assert refunds.total(refunds.calculate(billing, 4, NOW)) == 149


def test_ended_period_stars_and_test_payments_give_nothing(billing):
    paid(billing, "old", 1, NOW - timedelta(days=40))
    paid(billing, "stars", 1, NOW, amount=300, currency="XTR")
    paid(billing, "test", 1, NOW, test=True)
    assert refunds.calculate(billing, 1, NOW) == []
    assert refunds.view(billing, 1, NOW) == {"total": 0, "items": []}


def test_refunded_payments_are_not_counted_again(billing):
    paid(billing, "a", 1, NOW - timedelta(days=10))
    paid(billing, "b", 1, NOW - timedelta(days=5))
    assert refunds.make(billing, 1, 99, NOW, None) == 498
    assert refunds.calculate(billing, 1, NOW) == []
    assert refunds.make(billing, 1, 99, NOW, None) == 0
    assert billing.db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 1
    assert not billing.get(1).active(NOW)
    paid(billing, "c", 1, NOW + timedelta(days=1))
    assert [p.charge_id for p in refunds.calculate(billing, 1, NOW + timedelta(days=1))] == ["c"]


def test_ticket_topic_column_is_added_to_old_databases():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE support_tickets (id INTEGER PRIMARY KEY, user_id INTEGER, status TEXT, created_at TEXT, updated_at TEXT, "
               "closed_at TEXT, closed_by INTEGER)")
    db.execute("INSERT INTO support_tickets(user_id, status) VALUES(1, 'open')")
    store = Tickets(db)
    assert store.ticket(1)["topic"] == "question"
    assert store.ticket(store.create(1, NOW, "refund"))["topic"] == "refund"


async def ask(client, uid, text, topic=None, ticket=None):
    payload = {"text": text, **({"topic": topic} if topic is not None else {}), **({"ticket_id": ticket} if ticket else {})}
    return await call(client, "POST", "/api/support", uid, payload)


@pytest.mark.asyncio
async def test_topic_is_chosen_checked_and_shown_to_staff(desk):
    client, _, _ = desk
    assert (await ask(client, GUEST, "Вопрос про поиск"))[0] == 200
    assert (await ask(client, GUEST, "Верните деньги", "refund"))[0] == 200
    for bad in ("money", 5, ["refund"]):
        assert (await ask(client, GUEST, "Что-то", bad))[0] == 400
    status, mine = await call(client, "GET", "/api/support", GUEST)
    assert {t["id"]: t["topic"] for t in mine["items"]} == {1: "question", 2: "refund"}
    assert [t["key"] for t in mine["topics"]] == ["question", "refund", "delete"]
    status, listing = await call(client, "GET", f"{ADMIN}/?status=open", OWNER)
    assert {i["id"]: i["topic_title"] for i in listing["items"]} == {1: "Вопрос", 2: "Возврат"}
    status, ticket = await call(client, "GET", f"{ADMIN}/2", OWNER)
    assert ticket["topic"] == "refund" and ticket["topic_title"] == "Возврат"
    status, more = await ask(client, GUEST, "Ещё слово", "delete", 2)
    assert status == 200 and userbot.tickets.ticket(2)["topic"] == "refund" and erasures.open_count() == 0


async def refund_case(desk, developers):
    client, _, tg = desk
    settings.developer_ids = developers
    control.ctx.store.add_admin(OTHER, "Третий")
    now = datetime.now()
    paid(userbot.billing, "a", GUEST, now - timedelta(days=10))
    assert (await ask(client, GUEST, "Хочу вернуть деньги", "refund"))[0] == 200
    return client, tg


@pytest.mark.asyncio
async def test_refund_is_shown_to_money_staff_and_pressed_only_by_the_developer(desk):
    client, tg = await refund_case(desk, {HELPER})
    status, view = await call(client, "GET", f"{ADMIN}/1", HELPER)
    refund = view["refund"]
    assert refund["can"] is True and refund["total"] == 199 and refund["items"][0]["left_days"] == 20 and refund["items"][0]["total_days"] == 30
    status, view = await call(client, "GET", f"{ADMIN}/1", OWNER)
    assert view["refund"]["total"] == 199 and view["refund"]["can"] is False
    status, view = await call(client, "GET", f"{ADMIN}/1", OTHER)
    assert view["refund"] is None
    for uid in (OWNER, OTHER):
        assert (await call(client, "POST", f"{ADMIN}/1/refund", uid, {}))[0] == 403
    assert userbot.billing.get(GUEST).active(datetime.now()) and userbot.tickets.ticket(1)["status"] != "closed"
    assert userbot.users.db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_refund_done_closes_the_subscription_tells_the_person_and_cannot_repeat(covers):
    client, tg = await refund_case(covers, {HELPER})
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {})
    assert status == 200 and "199" in data["result"] and data["ticket"]["refund"]["done"]["amount"] == 199
    db = userbot.users.db
    assert db.execute("SELECT user_id, amount, actor, ticket_id FROM refunds").fetchall() == [(GUEST, 199, HELPER, 1)]
    assert not userbot.billing.get(GUEST).active(datetime.now())
    assert db.execute("SELECT action, actor FROM subscription_log WHERE user_id=? ORDER BY rowid DESC LIMIT 1", (GUEST,)).fetchone() == ("возврат", HELPER)
    assert userbot.tickets.ticket(1)["status"] == "closed"
    caption = [c for chat, c, _ in tg.photos if chat == GUEST][-1]
    assert caption == "Возврат 199 ₽ оформлен. Деньги придут тем же способом, которым вы платили. Подписка закрыта."
    assert any(r["action"].startswith("Возврат оформлен") and r["target"] == str(GUEST) for r in audit.entries("support", limit=50)[0])
    for _ in range(2):
        assert (await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {}))[0] == 400
    assert db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_nothing_to_refund_when_the_paid_term_is_over_or_topic_is_not_refund(desk):
    client, _, tg = desk
    settings.developer_ids = {HELPER}
    paid(userbot.billing, "old", GUEST, datetime.now() - timedelta(days=60))
    assert (await ask(client, GUEST, "Верните", "refund"))[0] == 200
    assert (await ask(client, USER, "Вопрос"))[0] == 200
    status, view = await call(client, "GET", f"{ADMIN}/1", HELPER)
    assert view["refund"]["total"] == 0 and view["refund"]["items"] == []
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {})
    assert status == 400 and data["error"] == "Возвращать нечего: оплаченный срок закончился"
    assert (await call(client, "POST", f"{ADMIN}/2/refund", HELPER, {}))[0] == 400
    assert (await call(client, "GET", f"{ADMIN}/2", HELPER))[1]["refund"] is None


@pytest.mark.asyncio
async def test_forget_me_button_makes_one_request_and_admins_cannot(desk):
    client, _, tg = desk
    status, data = await call(client, "POST", "/api/forget-me", GUEST, {})
    assert status == 200 and data["created"] is True
    status, again = await call(client, "POST", "/api/forget-me", GUEST, {})
    assert status == 200 and again["created"] is False
    assert [r[0:2] for r in userbot.users.db.execute("SELECT user_id, source FROM erasure_requests")] == [(GUEST, "app")]
    assert "Заявка на удаление данных от" in tg.to(OWNER)[0] and tg.to(GUEST) == []
    status, data = await call(client, "POST", "/api/forget-me", HELPER, {})
    assert status == 400 and erasures.open_count() == 1


@pytest.mark.asyncio
async def test_delete_topic_makes_the_request_once_even_with_the_button(desk):
    client, _, _ = desk
    assert (await ask(client, GUEST, "Удалите мои данные", "delete"))[0] == 200
    assert (await call(client, "POST", "/api/forget-me", GUEST, {}))[1]["created"] is False
    assert (await ask(client, GUEST, "Ещё одно", "delete"))[0] == 200
    assert [r[0:2] for r in userbot.users.db.execute("SELECT user_id, source FROM erasure_requests")] == [(GUEST, "ticket")]
    assert userbot.users.db.execute("SELECT ticket_id FROM erasure_requests").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_admin_section_lists_and_deletes_and_sends_the_act_after_the_data_is_gone(covers, monkeypatch):
    client, _, tg = covers
    monkeypatch.setattr(settings, "seller_name", "Иванов И. И.")
    monkeypatch.setattr(settings, "seller_inn", "123456789012")
    await call(client, "POST", "/api/forget-me", GUEST, {})
    userbot.users.db.execute("UPDATE erasure_requests SET at=?", ((datetime.now() - timedelta(days=3)).isoformat(timespec="seconds"),))
    userbot.users.db.execute("UPDATE users SET joined_at=? WHERE id=?", ((datetime.now() - timedelta(days=9)).isoformat(timespec="seconds"), GUEST))
    paid(userbot.billing, "a", GUEST, datetime.now() - timedelta(days=1))
    status, data = await call(client, "GET", f"{ERASURES}/", HELPER)
    assert status == 200 and data["total"] == 10 and data["done"] == []
    item = data["open"][0]
    assert (item["user"]["id"], item["user"]["name"], item["user"]["username"], item["left"], item["total"]) == (GUEST, "Имя", "nick", deadlines.left(item["at"], datetime.now()), 10)
    assert (await call(client, "GET", f"{ERASURES}/", USER))[0] == 403
    assert (await call(client, "POST", f"{ERASURES}/{item['id']}/delete", USER, {}))[0] == 403

    seen = []
    real = forget.forget

    async def spy(bot, uid, actor, now=None):
        seen.append([c for chat, c, _ in tg.photos if chat == uid])
        return await real(bot, uid, actor, now)

    monkeypatch.setattr(forget, "forget", spy)
    status, done = await call(client, "POST", f"{ERASURES}/{item['id']}/delete", HELPER, {})
    assert status == 200 and done["open"] == [] and done["done"][0]["actor"]["id"] == HELPER and done["done"][0]["user_id"] == 0
    assert seen == [[]]
    act = [c for chat, c, _ in tg.photos if chat == GUEST][0]
    assert act.startswith("<b>Акт об уничтожении персональных данных</b>") and "Иванов И. И., ИНН 123456789012" in act
    assert "заявление субъекта персональных данных от" in act and "поиски" in act and "удаление из базы данных" in act
    assert userbot.users.get(GUEST) is None and forget.is_forgotten(GUEST)
    assert userbot.users.db.execute("SELECT COUNT(*) FROM payments WHERE user_id=?", (GUEST,)).fetchone()[0] == 0
    assert userbot.users.db.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 1
    assert (await call(client, "POST", f"{ERASURES}/{item['id']}/delete", HELPER, {}))[0] == 400
    assert any(r["action"] == erasures.DELETED for r in audit.entries("support", limit=50)[0])


@pytest.mark.asyncio
async def test_staff_cannot_be_deleted_through_a_request(desk):
    client, _, _ = desk
    erasures.table()
    userbot.users.db.execute("INSERT INTO erasure_requests(user_id, at, source, status) VALUES(?,?,?,?)",
                             (HELPER, datetime.now().isoformat(timespec="seconds"), "app", "open"))
    rid = userbot.users.db.execute("SELECT id FROM erasure_requests").fetchone()[0]
    status, data = await call(client, "POST", f"{ERASURES}/{rid}/delete", OWNER, {})
    assert status == 400 and userbot.users.get(HELPER) is not None and erasures.open_count() == 1


def test_deadline_is_ten_working_days_without_weekends():
    assert deadlines.due(datetime(2026, 11, 2, 15, 0)).isoformat() == "2026-11-16"
    assert deadlines.due("2026-11-14T10:00:00").isoformat() == "2026-11-27"
    assert deadlines.due(datetime(2026, 11, 13, 23, 59)).isoformat() == "2026-11-27"
    assert deadlines.view(datetime(2026, 11, 2), datetime(2026, 11, 2)) == {"due": "16.11", "left": 10, "total": 10, "alert": False}


def test_working_days_left_overdue_and_alert():
    start = datetime(2026, 11, 2)
    assert deadlines.left(start, datetime(2026, 11, 12)) == 2 and deadlines.view(start, datetime(2026, 11, 12))["alert"] is True
    assert deadlines.left(start, datetime(2026, 11, 11)) == 3 and deadlines.view(start, datetime(2026, 11, 11))["alert"] is False
    assert deadlines.left(start, datetime(2026, 11, 14)) == 1
    assert deadlines.left(start, datetime(2026, 11, 16)) == 0 and deadlines.view(start, datetime(2026, 11, 16))["alert"] is True
    assert deadlines.left(start, datetime(2026, 11, 17)) == -1 and deadlines.left(start, datetime(2026, 11, 23)) == -5


@pytest.mark.asyncio
async def test_staff_see_the_deadline_only_for_refund_and_delete_topics(desk):
    client, _, _ = desk
    await ask(client, GUEST, "Вопрос")
    await ask(client, GUEST, "Верните", "refund")
    await ask(client, USER, "Удалите", "delete")
    status, listing = await call(client, "GET", f"{ADMIN}/", OWNER)
    by_id = {i["id"]: i["deadline"] for i in listing["items"]}
    assert by_id[1] is None and by_id[2]["total"] == 10 and by_id[3]["due"] == by_id[2]["due"]
    assert by_id[2]["left"] == deadlines.left(datetime.now(), datetime.now()) == 10 and by_id[2]["alert"] is False
    status, ticket = await call(client, "GET", f"{ADMIN}/2", OWNER)
    assert ticket["deadline"]["due"] == by_id[2]["due"]
    await call(client, "POST", f"{ADMIN}/2/close", OWNER, {})
    assert (await call(client, "GET", f"{ADMIN}/2", OWNER))[1]["deadline"] is None


@pytest.mark.asyncio
async def test_daily_reminder_covers_tickets_and_requests_near_the_deadline(desk):
    client, app, tg = desk
    now = datetime(2026, 11, 16, 12, 0)
    store = userbot.tickets
    for uid, topic, age in ((GUEST, "refund", 14), (USER, "delete", 2), (OTHER, "question", 40)):
        number = store.create(uid, now - timedelta(days=age), topic)
        store.add(number, uid, "user", "Текст", None, now - timedelta(days=age), uid)
    erasures.add(GUEST, "app", now - timedelta(days=14))
    erasures.add(USER, "app", now - timedelta(days=2))
    assert await erasures.remind(app.bot, now) == 2
    text = tg.to(OWNER)[0]
    assert tg.to(HELPER) == [text]
    assert "Обращение №1 (Возврат)" in text and "Заявка на удаление данных ID 3" in text
    assert "Обращение №2" not in text and "Обращение №3" not in text and f"ID {USER}" not in text
    assert await erasures.remind(app.bot, now + timedelta(hours=5)) == 0
    assert await erasures.remind(app.bot, now + timedelta(hours=25)) == 2
    assert len(tg.to(OWNER)) == 2


@pytest.mark.asyncio
async def test_reminder_is_silent_when_nothing_is_close(desk):
    client, app, tg = desk
    now = datetime(2026, 11, 16, 12, 0)
    erasures.add(GUEST, "app", now - timedelta(days=2))
    assert await erasures.remind(app.bot, now) == 0 and tg.to(OWNER) == []


def test_refund_counts_whole_used_days_up_to_the_request_date(billing):
    paid(billing, "a", 1, NOW - timedelta(days=10, hours=12))
    asked = NOW
    items = refunds.calculate(billing, 1, asked)
    assert [(p.amount, p.left_days, p.total_days) for p in items] == [(199, 20, 30)]
    assert refunds.make(billing, 1, 99, NOW + timedelta(days=7), None, asked) == 199


@pytest.mark.asyncio
async def test_refund_is_counted_on_the_day_of_the_request_not_the_day_it_is_done(covers):
    client, tg = await refund_case(covers, {HELPER})
    asked = datetime.now() - timedelta(days=5)
    userbot.tickets.db.execute("UPDATE support_tickets SET created_at=? WHERE id=1", (asked.isoformat(timespec="seconds"),))
    userbot.tickets.db.execute("UPDATE support_messages SET created_at=? WHERE ticket_id=1", (asked.isoformat(timespec="seconds"),))
    status, view = await call(client, "GET", f"{ADMIN}/1", HELPER)
    assert view["refund"]["total"] == 249 and view["refund"]["items"][0]["left_days"] == 25
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {})
    assert status == 200 and data["ticket"]["refund"]["done"]["amount"] == 249


def test_payment_made_after_the_request_is_counted_on_the_day_of_the_refund(billing):
    paid(billing, "old", 1, NOW - timedelta(days=50))
    paid(billing, "new", 1, NOW - timedelta(days=15))
    asked = NOW - timedelta(days=20)
    items = refunds.calculate(billing, 1, asked, NOW)
    assert [(p.charge_id, p.amount, p.left_days) for p in items] == [("new", 149, 15)]
    assert refunds.make(billing, 1, 99, NOW, None, asked) == 149
