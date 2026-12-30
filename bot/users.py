import sqlite3
from datetime import datetime, timedelta

from bot.matching import Filters

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined_at TEXT, seen_at TEXT, paused INTEGER DEFAULT 0,
    ttl INTEGER DEFAULT 0, found_before INTEGER DEFAULT 0, quiet_from INTEGER, quiet_to INTEGER);
CREATE TABLE IF NOT EXISTS blocked_sellers (
    user_id INTEGER, seller TEXT, title TEXT, added_at TEXT, PRIMARY KEY(user_id, seller));
CREATE TABLE IF NOT EXISTS deliveries (
    card_id TEXT, user_id INTEGER, message_id INTEGER, sent_at TEXT, deleted INTEGER DEFAULT 0,
    PRIMARY KEY(card_id, user_id));
CREATE TABLE IF NOT EXISTS offers (
    card_id TEXT PRIMARY KEY, seller TEXT, title TEXT, url TEXT, added_at TEXT, name TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS service_messages (user_id INTEGER, message_id INTEGER, PRIMARY KEY(user_id, message_id));
CREATE TABLE IF NOT EXISTS covers (image TEXT PRIMARY KEY, file_id TEXT);
CREATE TABLE IF NOT EXISTS feed_checks (card_id TEXT PRIMARY KEY, region TEXT, card TEXT, attempt INTEGER, due_at REAL);
CREATE TABLE IF NOT EXISTS seller_kinds (seller TEXT PRIMARY KEY, company INTEGER, updated_at TEXT);
CREATE TABLE IF NOT EXISTS searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, filters TEXT, active INTEGER DEFAULT 1, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_searches_user ON searches(user_id);
CREATE TABLE IF NOT EXISTS feed_prices (card_id TEXT PRIMARY KEY, price INTEGER, at TEXT);
CREATE TABLE IF NOT EXISTS feed_born (card_id TEXT PRIMARY KEY, born REAL, at TEXT);
CREATE TABLE IF NOT EXISTS price_drop_sent (
    card_id TEXT, user_id INTEGER, price INTEGER, sent_at TEXT, old_price INTEGER, PRIMARY KEY(card_id, user_id, price));
CREATE INDEX IF NOT EXISTS ix_deliveries_user ON deliveries(user_id, sent_at);
CREATE INDEX IF NOT EXISTS ix_deliveries_live ON deliveries(sent_at) WHERE deleted=0;
"""


SERVICE_KEEP = 20
DELIVERIES_KEEP_DAYS = 90
FEED_PRICES_KEEP_DAYS = 30
FEED_BORN_KEEP_DAYS = 30
QUIET_DEFAULT = (0, 8)
TELEGRAM_DELETE_HOURS = 47
RETRACTED = 2
FINDS_SHOWN = 50


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


class Users:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.db.executescript(SCHEMA)
        self.db.commit()

    def touch(self, uid: int, name: str, username: str) -> bool:
        now = stamp(datetime.now())
        cur = self.db.execute("INSERT OR IGNORE INTO users(id, name, username, joined_at, seen_at, quiet_from, quiet_to) VALUES(?,?,?,?,?,?,?)",
                              (uid, name, username, now, now, *QUIET_DEFAULT))
        new = bool(cur.rowcount)
        if not new:
            self.db.execute("UPDATE users SET name=?, username=?, seen_at=? WHERE id=?", (name, username, now, uid))
        self.db.commit()
        return new

    @staticmethod
    def blank(uid: int, name: str = "", username: str = "") -> dict:
        return {"id": uid, "name": name, "username": username, "paused": 0, "ttl": 0, "quiet_from": QUIET_DEFAULT[0],
                "quiet_to": QUIET_DEFAULT[1]}

    def add_search(self, uid: int, name: str, f: Filters) -> int:
        return self._do("INSERT INTO searches(user_id, name, filters, created_at) VALUES(?,?,?,?)",
                        uid, name, f.to_json(), stamp(datetime.now())).lastrowid

    def recipients(self, admins: set[int]) -> list[tuple[int, Filters, frozenset[str]]]:
        result = []
        for uid, in self.db.execute("SELECT id FROM users WHERE paused=0 ORDER BY id").fetchall():
            active = [s["filters"] for s in self.searches(uid) if s["active"]] if uid in admins else []
            if active:
                result.append((uid, active[0] if len(active) == 1 else active, frozenset(s for s, _ in self.blocked_sellers(uid))))
        return result

    def profile(self, uid: int) -> tuple[Filters, frozenset[str]]:
        active = [s["filters"] for s in self.searches(uid) if s["active"]] or [Filters()]
        return active[0] if len(active) == 1 else active, frozenset(s for s, _ in self.blocked_sellers(uid))

    def remember_offer(self, card_id: str, seller: str, title: str, url: str, name: str = "") -> None:
        self._do("INSERT OR REPLACE INTO offers VALUES(?,?,?,?,?,?)", card_id, seller, title, url, stamp(datetime.now()), name)

    def finds(self, uid: int, limit: int = FINDS_SHOWN) -> list[dict]:
        rows = self.db.execute(
            "SELECT d.card_id, o.name, p.price, o.url, d.sent_at, (SELECT s.old_price FROM price_drop_sent s "
            "WHERE s.card_id=d.card_id AND s.user_id=d.user_id ORDER BY s.rowid DESC LIMIT 1) FROM deliveries d "
            "JOIN offers o ON o.card_id=d.card_id LEFT JOIN feed_prices p ON p.card_id=d.card_id "
            "WHERE d.user_id=? AND d.deleted!=? ORDER BY d.sent_at DESC, d.rowid DESC LIMIT ?", (uid, RETRACTED, limit)).fetchall()
        return [{"id": card, "title": title, "price": price, "old_price": old, "url": url,
                 "at": datetime.fromisoformat(at).astimezone().isoformat(timespec="seconds")} for card, title, price, url, at, old in rows]

    def _do(self, sql, *args):
        cur = self.db.execute(sql, args)
        self.db.commit()
        return cur

    def get(self, uid: int) -> sqlite3.Row | None:
        cur = self.db.cursor()
        cur.row_factory = sqlite3.Row
        return cur.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def searches(self, uid: int) -> list[dict]:
        rows = self.db.execute("SELECT id, name, filters, active FROM searches WHERE user_id=? ORDER BY id", (uid,)).fetchall()
        return [{"id": i, "name": n, "filters": Filters.from_json(raw), "active": bool(a)} for i, n, raw, a in rows]

    def update_search(self, uid: int, search_id: int, name: str, f: Filters) -> bool:
        return bool(self._do("UPDATE searches SET name=?, filters=? WHERE id=? AND user_id=?", name, f.to_json(), search_id,
                             uid).rowcount)

    def set_search_active(self, uid: int, search_id: int, active: bool) -> bool:
        return bool(self._do("UPDATE searches SET active=? WHERE id=? AND user_id=?", int(active), search_id, uid).rowcount)

    def delete_search(self, uid: int, search_id: int) -> bool:
        return bool(self._do("DELETE FROM searches WHERE id=? AND user_id=?", search_id, uid).rowcount)

    def set_quiet(self, uid: int, start: int | None, end: int | None) -> None:
        self._do("UPDATE users SET quiet_from=?, quiet_to=? WHERE id=?", start, end, uid)

    def quiet_ids(self, hour: int) -> set[int]:
        rows = self.db.execute("SELECT id, quiet_from, quiet_to FROM users WHERE quiet_from IS NOT NULL").fetchall()
        return {uid for uid, start, end in rows if (start <= hour < end if start <= end else hour >= start or hour < end)}

    def set_paused(self, uid: int, paused: bool) -> None:
        self._do("UPDATE users SET paused=? WHERE id=?", int(paused), uid)

    def block_seller(self, uid: int, seller: str, title: str) -> bool:
        now = datetime.now().isoformat(timespec="seconds")
        return bool(self._do("INSERT OR IGNORE INTO blocked_sellers VALUES(?,?,?,?)", uid, seller, title, now).rowcount)

    def unblock_seller(self, uid: int, seller: str) -> bool:
        return bool(self._do("DELETE FROM blocked_sellers WHERE user_id=? AND seller=?", uid, seller).rowcount)

    def blocked_sellers(self, uid: int) -> list[tuple[str, str]]:
        return [tuple(r) for r in self.db.execute("SELECT seller, title FROM blocked_sellers WHERE user_id=? "
                                                  "ORDER BY added_at, rowid", (uid,))]

    def add_delivery(self, card_id: str, uid: int, message_id: int) -> None:
        sent_at = datetime.now().isoformat(timespec="seconds")
        self._do("INSERT OR REPLACE INTO deliveries(card_id, user_id, message_id, sent_at, deleted) VALUES(?,?,?,?,0)",
                  card_id, uid, message_id, sent_at)

    def set_ttl(self, uid: int, minutes: int) -> None:
        self._do("UPDATE users SET ttl=? WHERE id=?", minutes, uid)

    def ttl(self, uid: int) -> int:
        row = self.db.execute("SELECT ttl FROM users WHERE id=?", (uid,)).fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    def counts_for(self, uid: int) -> dict:
        today = datetime.now().date().isoformat()
        row = self.db.execute("SELECT COUNT(*), SUM(sent_at >= ?) FROM deliveries WHERE user_id=? AND deleted!=?",
                              (today, uid, RETRACTED)).fetchone()
        before = self.db.execute("SELECT found_before FROM users WHERE id=?", (uid,)).fetchone()
        return {"today": int(row[1] or 0), "total": int(row[0] or 0) + int(before[0] or 0 if before else 0)}

    def expired(self, now: datetime) -> list[tuple[str, int, int]]:
        oldest = (now - timedelta(hours=TELEGRAM_DELETE_HOURS)).isoformat(timespec="seconds")
        rows = self.db.execute("SELECT d.card_id, d.user_id, d.message_id, d.sent_at, u.ttl "
                               "FROM deliveries d JOIN users u ON u.id=d.user_id "
                               "WHERE d.deleted=0 AND u.ttl>0 AND d.sent_at>=?", (oldest,)).fetchall()
        result = []
        for card_id, uid, message_id, sent_at, ttl in rows:
            try:
                sent = datetime.fromisoformat(sent_at)
            except (TypeError, ValueError):
                continue
            age = (now - sent).total_seconds()
            if age >= ttl * 60:
                result.append((card_id, uid, message_id))
        return result

    def mark_deleted(self, card_id: str, uid: int) -> None:
        self._do("UPDATE deliveries SET deleted=1 WHERE card_id=? AND user_id=? AND deleted=0", card_id, uid)

    def mark_retracted(self, card_id: str, uid: int) -> None:
        self._do("UPDATE deliveries SET deleted=? WHERE card_id=? AND user_id=?", RETRACTED, card_id, uid)

    def offer_seller(self, card_id: str) -> tuple[str, str] | None:
        row = self.db.execute("SELECT seller, title FROM offers WHERE card_id=?", (card_id,)).fetchone()
        return tuple(row) if row else None

    def delivered(self, card_id: str) -> set[int]:
        return {row[0] for row in self.db.execute("SELECT user_id FROM deliveries WHERE card_id=?", (card_id,))}

    def deliveries(self, card_id: str) -> list[tuple[int, int]]:
        return [tuple(r) for r in self.db.execute("SELECT user_id, message_id FROM deliveries WHERE card_id=? "
                                                  "ORDER BY rowid", (card_id,))]

    def live_deliveries(self, card_id: str) -> dict[int, int]:
        return dict(self.db.execute("SELECT user_id, message_id FROM deliveries WHERE card_id=? AND deleted=0", (card_id,)))

    def delivery_times(self, card_id: str) -> dict[int, float]:
        result = {}
        for uid, sent_at in self.db.execute("SELECT user_id, sent_at FROM deliveries WHERE card_id=?", (card_id,)):
            try:
                result[uid] = datetime.fromisoformat(sent_at).timestamp()
            except (TypeError, ValueError):
                continue
        return result

    def seller_posts(self, uid: int, seller: str) -> list[tuple[str, int]]:
        edge = stamp(datetime.now() - timedelta(hours=TELEGRAM_DELETE_HOURS))
        return [tuple(r) for r in self.db.execute(
            "SELECT d.card_id, d.message_id FROM deliveries d JOIN offers o ON o.card_id=d.card_id "
            "WHERE d.user_id=? AND o.seller=? AND d.deleted=0 AND d.sent_at>=? ORDER BY d.sent_at, d.rowid", (uid, seller, edge))]

    def feed_price(self, card_id: str) -> int | None:
        row = self.db.execute("SELECT price FROM feed_prices WHERE card_id=?", (card_id,)).fetchone()
        return row[0] if row else None

    def note_feed_price(self, card_id: str, price: int) -> None:
        self._do("INSERT OR REPLACE INTO feed_prices VALUES(?,?,?)", card_id, price, stamp(datetime.now()))

    def note_drop_sent(self, card_id: str, uid: int, price: int, old_price: int) -> None:
        self._do("INSERT OR REPLACE INTO price_drop_sent VALUES(?,?,?,?,?)", card_id, uid, price, stamp(datetime.now()), old_price)

    def drop_receivers(self, card_id: str, price: int) -> set[int]:
        return {r[0] for r in self.db.execute("SELECT user_id FROM price_drop_sent WHERE card_id=? AND price=?", (card_id, price))}

    def drop_posts(self, card_id: str) -> dict[int, int]:
        return dict(self.db.execute("SELECT user_id, old_price FROM price_drop_sent WHERE card_id=? ORDER BY rowid", (card_id,)))

    def feed_born(self, card_id: str) -> float | None:
        row = self.db.execute("SELECT born FROM feed_born WHERE card_id=?", (card_id,)).fetchone()
        return row[0] if row else None

    def note_feed_born(self, card_id: str, born: float) -> None:
        self._do("INSERT INTO feed_born VALUES(?,?,?) ON CONFLICT(card_id) DO UPDATE SET born=MIN(born, excluded.born), at=excluded.at",
                 card_id, born, stamp(datetime.now()))

    def add_service(self, uid: int, ids: tuple[int, ...], trim: bool = True) -> None:
        self.db.executemany("INSERT OR IGNORE INTO service_messages VALUES(?,?)", [(uid, i) for i in ids])
        if trim:
            self.trim_service(uid)
        self.db.commit()

    def trim_service(self, uid: int) -> None:
        self.db.execute("DELETE FROM service_messages WHERE user_id=? AND rowid NOT IN "
                        "(SELECT rowid FROM service_messages WHERE user_id=? ORDER BY rowid DESC LIMIT ?)", (uid, uid, SERVICE_KEEP))

    def drop_service(self, uid: int) -> None:
        self._do("DELETE FROM service_messages WHERE user_id=?", uid)

    def service_ids(self, staff: set[int] = frozenset()) -> dict[int, list[int]]:
        result: dict[int, list[int]] = {}
        for uid, message_id in self.db.execute("SELECT user_id, message_id FROM service_messages ORDER BY rowid"):
            result.setdefault(uid, []).append(message_id)
        for uid, ids in result.items():
            if uid not in staff and len(ids) > SERVICE_KEEP:
                self.trim_service(uid)
                result[uid] = ids[-SERVICE_KEEP:]
        self.db.commit()
        return result

    def save_cover(self, image: str, file_id: str) -> None:
        self._do("INSERT OR REPLACE INTO covers VALUES(?,?)", image, file_id)

    def covers(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT image, file_id FROM covers"))

    def save_check(self, card_id: str, region: str, card: str, attempt: int, due_at: float) -> None:
        self._do("INSERT OR REPLACE INTO feed_checks VALUES(?,?,?,?,?)", card_id, region, card, attempt, due_at)

    def drop_check(self, card_id: str) -> None:
        self._do("DELETE FROM feed_checks WHERE card_id=?", card_id)

    def check_pending(self, card_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM feed_checks WHERE card_id=?", (card_id,)).fetchone() is not None

    def due_checks(self, now: float) -> list[tuple[str, str, str, int]]:
        return [tuple(r) for r in self.db.execute("SELECT card_id, region, card, attempt FROM feed_checks WHERE due_at<=? "
                                                  "ORDER BY due_at", (now,))]

    def remember_seller(self, seller: str, company: bool) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        if seller:
            self._do("INSERT OR REPLACE INTO seller_kinds VALUES(?,?,?)", seller, int(company), now)

    def seller_is_company(self, seller: str) -> bool:
        row = self.db.execute("SELECT company FROM seller_kinds WHERE seller=?", (seller,)).fetchone()
        return bool(row and row[0])

    def prune(self, now: datetime) -> int:
        edge = (now - timedelta(days=DELIVERIES_KEEP_DAYS)).isoformat(timespec="seconds")
        with self.db:
            self.db.execute("UPDATE users SET found_before=found_before+(SELECT COUNT(*) FROM deliveries d "
                            "WHERE d.user_id=users.id AND d.sent_at<? AND d.deleted!=?)", (edge, RETRACTED))
            gone = self.db.execute("DELETE FROM deliveries WHERE sent_at<?", (edge,)).rowcount
            self.db.execute("DELETE FROM offers WHERE added_at<? AND card_id NOT IN (SELECT card_id FROM deliveries)", (edge,))
            self.db.execute("DELETE FROM feed_prices WHERE at<?", (stamp(now - timedelta(days=FEED_PRICES_KEEP_DAYS)),))
            self.db.execute("DELETE FROM feed_born WHERE at<?", (stamp(now - timedelta(days=FEED_BORN_KEEP_DAYS)),))
            self.db.execute("DELETE FROM price_drop_sent WHERE sent_at<?", (edge,))
        return gone


