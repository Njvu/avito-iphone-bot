import json
import logging
import re
import sqlite3
from contextlib import suppress
from datetime import datetime, timedelta

from bot import support, userbot
from bot.billing import END_NOTICE, HELD, MANUAL

log = logging.getLogger(__name__)
SCHEMA = "CREATE TABLE IF NOT EXISTS forgotten (user_id INTEGER PRIMARY KEY, at TEXT)"
DELETE_WINDOW = timedelta(hours=47)
DELETE_BATCH = 100
GONE = "удалён"
REQUEST_OPEN, REQUEST_DONE = "open", "done"
ERASED_PROMO = "erased"
PRIVATE_KEYS = frozenset({"text", "args", "name", "username", "message", "note", "comment"})
BY_USER = (("searches", "user_id"), ("drafts", "user_id"), ("deliveries", "user_id"), ("blocked_sellers", "user_id"),
           ("feedback", "user_id"), ("service_messages", "user_id"), ("subscriptions", "user_id"),
           ("subscription_notices", "user_id"), ("admin_grants", "user_id"),
           ("referrals", "user_id"), ("referrals", "referrer_id"), ("support_notices", "chat_id"),
           ("price_drop_sent", "user_id"), ("access_requests", "user_id"), ("promo_holds", "user_id"))


def setup(db: sqlite3.Connection) -> None:
    db.execute(SCHEMA)
    db.commit()


def tables(db: sqlite3.Connection) -> set[str]:
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def is_forgotten(uid: int) -> bool:
    db = userbot.users.db
    with suppress(sqlite3.Error):
        return db.execute("SELECT 1 FROM forgotten WHERE user_id=?", (uid,)).fetchone() is not None
    return False


def scrub(value):
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if k not in PRIVATE_KEYS}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def chat_messages(db: sqlite3.Connection, have: set[str], uid: int, now: datetime) -> list[int]:
    edge = (now - DELETE_WINDOW).isoformat(timespec="seconds")
    ids = list(userbot.service_messages.get(uid, []))
    if "service_messages" in have:
        ids += [r[0] for r in db.execute("SELECT message_id FROM service_messages WHERE user_id=?", (uid,))]
    if "deliveries" in have:
        ids += [r[0] for r in db.execute("SELECT message_id FROM deliveries WHERE user_id=? AND deleted=0 AND sent_at>=?", (uid, edge))]
    if "support_notices" in have:
        ids += [r[0] for r in db.execute("SELECT message_id FROM support_notices WHERE chat_id=? AND sent_at>=?", (uid, edge))]
    return sorted({i for i in ids if isinstance(i, int) and i > 0})


def unlink(db: sqlite3.Connection, have: set[str], uid: int, actor: int | None, now: datetime) -> None:
    def run(name: str, sql: str, *args) -> None:
        if name in have:
            db.execute(sql, args)

    moment = now.isoformat(timespec="seconds")
    closer = actor if actor != uid else None
    run("erasure_requests", "UPDATE erasure_requests SET status=?, actor=?, closed_at=? WHERE user_id=? AND status=?",
        REQUEST_DONE, closer, moment, uid, REQUEST_OPEN)
    run("erasure_requests", "UPDATE erasure_requests SET user_id=0, ticket_id=NULL WHERE user_id=?", uid)
    run("payments", "UPDATE payments SET user_id=0, provider_charge_id='' WHERE user_id=?", uid)
    run("subscription_log", "UPDATE subscription_log SET user_id=0 WHERE user_id=?", uid)
    run("subscription_log", "UPDATE subscription_log SET actor=NULL WHERE actor=?", uid)
    run("refunds", "UPDATE refunds SET user_id=0, ticket_id=NULL WHERE user_id=?", uid)
    run("yookassa_payments", "UPDATE yookassa_payments SET user_id=0, promo='', hold='', url='' WHERE user_id=?", uid)
    run("promo_uses", "UPDATE promo_uses SET charge_id=?, at='' WHERE user_id=? AND charge_id NOT LIKE ?", ERASED_PROMO, uid, HELD)


def wipe_rows(db: sqlite3.Connection, have: set[str], uid: int, username: str, now: datetime, keep_block: bool,
              actor: int | None = None) -> dict[str, int]:
    counts: dict[str, int] = {}

    def run(name: str, sql: str, *args) -> None:
        if name in have:
            counts[name] = counts.get(name, 0) + db.execute(sql, args).rowcount

    run("support_messages", "DELETE FROM support_messages WHERE ticket_id IN (SELECT id FROM support_tickets WHERE user_id=?)", uid)
    run("support_tickets", "DELETE FROM support_tickets WHERE user_id=?", uid)
    run("stock_repairs", "DELETE FROM stock_repairs WHERE user_id=? OR item_id IN (SELECT id FROM stock_items WHERE user_id=?)", uid, uid)
    run("stock_items", "DELETE FROM stock_items WHERE user_id=?", uid)
    for table, column in BY_USER:
        run(table, f"DELETE FROM {table} WHERE {column}=?", uid)
    run("users", "DELETE FROM users WHERE id=?", uid)
    if keep_block:
        db.execute("INSERT INTO users(id, name, username, joined_at, seen_at, role, ttl) VALUES(?, '', '', ?, ?, 'blocked', 0)",
                   (uid, now.isoformat(timespec="seconds"), now.isoformat(timespec="seconds")))
    if "subscriptions" in have:
        stub(db, have, uid, now)
    if "audit_log" in have:
        counts["audit_log"] = scrub_audit(db, uid, username)
    unlink(db, have, uid, actor, now)
    db.execute("INSERT OR REPLACE INTO forgotten VALUES(?, ?)", (uid, now.isoformat(timespec="seconds")))
    return counts


def stub(db: sqlite3.Connection, have: set[str], uid: int, now: datetime) -> None:
    moment = now.isoformat(timespec="seconds")
    db.execute("INSERT OR REPLACE INTO subscriptions(user_id, ends_at, started_at, source, trial_used) VALUES(?,?,?,?,1)",
               (uid, moment, moment, MANUAL))
    if "subscription_notices" in have:
        db.execute("INSERT OR IGNORE INTO subscription_notices VALUES(?,?,?)", (uid, moment, END_NOTICE))


def loads(raw):
    with suppress(ValueError, TypeError):
        return json.loads(raw) if raw else {}
    return {}


def mentions(uid: int, targets: list[str], row: tuple) -> bool:
    _, actor, target, raw = row
    details = loads(raw)
    claimed = details.get("claimed") if isinstance(details, dict) else None
    named = re.compile(rf"(?<!\d)ID {uid}(?!\d)")
    return (actor == uid or target in targets or bool(named.search(f"{target or ''}\n{raw or ''}"))
            or type(claimed) is int and claimed == uid)


def scrub_audit(db: sqlite3.Connection, uid: int, username: str) -> int:
    targets = [str(uid), *([f"@{username}"] if username else [])]
    marks, named = ",".join("?" * len(targets)), f"%ID {uid}%"
    found = db.execute(f"SELECT id, actor, target, details FROM audit_log WHERE actor=? OR target IN ({marks}) OR target LIKE ? "
                       "OR details LIKE ? OR details LIKE ?", (uid, *targets, named, named, f'%"claimed": {uid}%')).fetchall()
    rows = [row for row in found if mentions(uid, targets, row)]
    for row_id, _, _, raw in rows:
        db.execute("UPDATE audit_log SET details=?, target=CASE WHEN target=? THEN ? ELSE target END, "
                   "ip=CASE WHEN actor=? THEN NULL ELSE ip END WHERE id=?",
                   (json.dumps(scrub(loads(raw)), ensure_ascii=False), targets[-1], str(uid), uid, row_id))
    return len(rows)


def photo_ids(db: sqlite3.Connection, have: set[str], uid: int) -> list[str]:
    if not {"support_messages", "support_tickets"} <= have:
        return []
    return [r[0] for r in db.execute("SELECT m.photo_file_id FROM support_messages m JOIN support_tickets t ON t.id=m.ticket_id "
                                     "WHERE t.user_id=? AND m.photo_file_id IS NOT NULL", (uid,))]


def forget_rows(uid: int, now: datetime | None = None, actor: int | None = None) -> tuple[list[int], dict[str, int]]:
    now, db = now or datetime.now(), userbot.users.db
    setup(db)
    have = tables(db)
    row = db.execute("SELECT username, role FROM users WHERE id=?", (uid,)).fetchone()
    username, role = (row[0] or "", row[1]) if row else ("", "")
    messages, photos = chat_messages(db, have, uid, now), photo_ids(db, have, uid)
    with db:
        counts = wipe_rows(db, have, uid, username, now, role == "blocked", actor)
    for file_id in photos:
        support.photo_cache.pop(file_id, None)
    userbot.service_messages.pop(uid, None)
    support.sending.discard(uid)
    return messages, counts


async def drop_messages(bot, uid: int, ids: list[int]) -> int:
    gone = 0
    for i in range(0, len(ids), DELETE_BATCH):
        batch = ids[i:i + DELETE_BATCH]
        try:
            await bot.delete_messages(uid, batch)
            gone += len(batch)
        except Exception as e:
            log.info("Удаление данных: сообщения в чате %s не удалились: %s", uid, e)
    return gone


async def forget(bot, uid: int, actor: int, now: datetime | None = None) -> dict:
    messages, counts = forget_rows(uid, now, actor)
    gone = await drop_messages(bot, uid, messages) if bot is not None and messages else 0
    log.info("Удаление данных по требованию: владелец %s удалил данные %s, строк %s, сообщений в чате %s из %s",
             actor, uid, sum(counts.values()), gone, len(messages))
    return {"rows": sum(counts.values()), "messages": gone, "tried": len(messages)}
