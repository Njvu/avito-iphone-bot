from datetime import datetime, timedelta

import pytest

from bot import audit, forget, support, userbot
from bot.matching import Filters
from test_support import ADMIN, GUEST, HELPER, JPEG, OTHER, OWNER, USER, call, desk, form, rows  # noqa: F401
from test_webapp import api  # noqa: F401

FORGET = "/api/admin/people/{}/forget"
TABLES = ("searches", "drafts", "deliveries", "blocked_sellers", "feedback", "service_messages", "admin_grants", "stock_items",
          "stock_repairs", "support_tickets", "price_drop_sent")


def count(db, table, column, uid):
    return db.execute(f"SELECT COUNT(*) FROM {table} WHERE {column}=?", (uid,)).fetchone()[0]


def fill(uid, now):
    users, db = userbot.users, userbot.users.db
    users.add_search(uid, "Поиск", Filters())
    users.save_draft(uid, "model", "{}", False)
    users.add_feedback(f"card-{uid}", uid)
    users.block_seller(uid, f"seller-{uid}", "Продавец")
    users.note_drop_sent(f"card-{uid}", uid, 40000, 45000)
    db.execute("INSERT INTO deliveries VALUES(?,?,?,?,0)", (f"old-{uid}", uid, uid * 1000 + 1, (now - timedelta(hours=60)).isoformat(timespec="seconds")))
    db.execute("INSERT INTO deliveries VALUES(?,?,?,?,0)", (f"new-{uid}", uid, uid * 1000 + 2, (now - timedelta(hours=1)).isoformat(timespec="seconds")))
    db.execute("INSERT INTO service_messages VALUES(?,?)", (uid, uid * 1000 + 3))
    userbot.billing.grant(uid, 7, OWNER, now)
    userbot.billing.admin_grant(uid, 1, HELPER, now)
    db.execute("INSERT INTO payments(charge_id, user_id, plan, amount, currency, paid_at) VALUES(?,?,?,?,?,?)", (f"ch-{uid}", uid, "month", 49000, "RUB", now.isoformat()))
    db.execute("INSERT INTO promo_uses VALUES(?,?,?,?)", ("SALE", uid, f"ch-{uid}", now.isoformat()))
    db.execute("INSERT INTO referrals VALUES(?,?,?,0)", (uid, 77, now.isoformat()))
    db.execute("INSERT INTO stock_items(user_id, title, buy_price) VALUES(?,?,?)", (uid, "iPhone", 30000))
    item = db.execute("SELECT MAX(id) FROM stock_items").fetchone()[0]
    db.execute("INSERT INTO stock_repairs(item_id, user_id, amount) VALUES(?,?,?)", (item, uid, 2000))
    db.commit()


@pytest.mark.asyncio
async def test_owner_forgets_everything_but_payments_and_other_people_stay(desk):
    client, _, tg = desk
    now, db = datetime.now(), userbot.users.db
    for uid in (USER, OTHER):
        fill(uid, now)
        assert (await call(client, "POST", "/api/support", uid, data=form(f"Помогите, я {uid}", JPEG)))[0] == 200
    ticket = userbot.tickets.mine(USER, 5)[0]["id"]
    assert (await call(client, "POST", f"{ADMIN}/{ticket}/reply", OWNER, {"text": "Ответ про телефон 8-900"}))[0] == 200
    file_id = next(m["photo_file_id"] for m in userbot.tickets.messages(ticket) if m["photo_file_id"])
    support.photo_cache[file_id] = (1e12, b"x", "image/jpeg")
    audit.record("admin", "Выдать подписку", OWNER, "@nick", {"text": "личное"})
    tg.deleted.clear()
    logged = count(db, "subscription_log", "user_id", USER)

    status, data = await call(client, "POST", FORGET.format(USER), OWNER, {})
    assert status == 200 and "Данные удалены" in data["result"]
    assert logged > 0 and count(db, "subscription_log", "user_id", USER) == 0 and count(db, "subscription_log", "user_id", 0) >= logged
    stub = db.execute("SELECT source, trial_used, ends_at=started_at FROM subscriptions WHERE user_id=?", (USER,)).fetchone()
    assert tuple(stub) == ("manual", 1, 1) and not userbot.billing.get(USER).active(datetime.now())
    assert count(db, "subscriptions", "user_id", OTHER) == 1 and userbot.billing.get(OTHER).active(datetime.now())

    assert userbot.users.get(USER) is None and forget.is_forgotten(USER)
    for table in TABLES:
        assert count(db, table, "user_id", USER) == 0, table
        assert count(db, table, "user_id", OTHER) > 0, table
    assert count(db, "support_notices", "chat_id", USER) == 0 and count(db, "referrals", "user_id", USER) == 0
    assert db.execute("SELECT COUNT(*) FROM support_messages WHERE ticket_id=?", (ticket,)).fetchone()[0] == 0
    assert count(db, "payments", "user_id", USER) == 0 and count(db, "payments", "user_id", 0) == 1 and count(db, "promo_uses", "user_id", USER) == 1
    assert db.execute("SELECT charge_id FROM promo_uses WHERE user_id=?", (USER,)).fetchone()[0] == forget.ERASED_PROMO
    assert file_id not in support.photo_cache
    deleted = [i for chat, ids in tg.deleted if chat == USER for i in ids]
    assert USER * 1000 + 2 in deleted and USER * 1000 + 3 in deleted and USER * 1000 + 1 not in deleted
    assert all(chat == USER for chat, _ in tg.deleted)

    mentions = [e for e in rows("") if e["actor"] == USER or e["target"] in (str(USER), "@nick")]
    assert mentions and all("text" not in e["details"] and "args" not in e["details"] for e in mentions)
    last = rows("admin")[0]
    assert last["action"] == "Данные удалены по требованию" and last["target"] == str(USER) and last["actor"] == OWNER
    assert "Имя" not in str(last["details"]) and "nick" not in str(last["details"])
    status, log = await call(client, "GET", "/api/admin/audit/list", OWNER)
    assert status == 200
    seen = [i for i in log["items"] if i["actor"] and i["actor"]["id"] == USER]
    assert seen and all(i["actor"]["name"] == forget.GONE and i["actor"]["username"] == "" for i in seen)
    assert any(f"{forget.GONE} · ID {USER}" == i["target"] for i in log["items"])
    assert (await call(client, "GET", f"/api/admin/people/{USER}", OWNER))[0] == 404


@pytest.mark.asyncio
async def test_only_owner_can_forget_and_never_an_admin(desk):
    client, _, tg = desk
    assert (await call(client, "POST", FORGET.format(USER), HELPER, {}))[0] == 403
    assert userbot.users.get(USER) is not None
    status, data = await call(client, "POST", FORGET.format(HELPER), OWNER, {})
    assert status == 400 and "админ" in data["error"].lower()
    assert (await call(client, "POST", FORGET.format(OWNER), OWNER, {}))[0] == 400
    assert (await call(client, "POST", FORGET.format(123456), OWNER, {}))[0] == 404
    assert userbot.users.get(HELPER) is not None and userbot.users.get(OWNER) is not None


@pytest.mark.asyncio
async def test_blocked_person_stays_blocked_without_name(desk):
    client, _, tg = desk
    userbot.users.block(OTHER)
    assert (await call(client, "POST", FORGET.format(OTHER), OWNER, {}))[0] == 200
    row = userbot.users.get(OTHER)
    assert row["role"] == "blocked" and row["name"] == "" and row["username"] == ""
    assert not userbot.has_access(OTHER)


@pytest.mark.asyncio
async def test_telegram_refusal_does_not_stop_forgetting(desk):
    client, _, tg = desk
    fill(USER, datetime.now())
    tg.fail_delete = True
    status, data = await call(client, "POST", FORGET.format(USER), OWNER, {})
    assert status == 200 and userbot.users.get(USER) is None
    assert count(userbot.users.db, "searches", "user_id", USER) == 0
