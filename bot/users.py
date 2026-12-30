import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta

from bot import consent
from bot.billing import TRIAL, migrate
from bot.limits import city_set, limits_for
from bot.matching import CITIES, Filters

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined_at TEXT, seen_at TEXT,
    role TEXT DEFAULT 'guest', paused INTEGER DEFAULT 0, onboarded INTEGER DEFAULT 0, filters TEXT DEFAULT '',
    ttl INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS blocked_sellers (
    user_id INTEGER, seller TEXT, title TEXT, added_at TEXT, PRIMARY KEY(user_id, seller));
CREATE TABLE IF NOT EXISTS deliveries (
    card_id TEXT, user_id INTEGER, message_id INTEGER, sent_at TEXT, deleted INTEGER DEFAULT 0,
    PRIMARY KEY(card_id, user_id));
CREATE TABLE IF NOT EXISTS offers (
    card_id TEXT PRIMARY KEY, seller TEXT, title TEXT, url TEXT, added_at TEXT);
CREATE TABLE IF NOT EXISTS service_messages (user_id INTEGER, message_id INTEGER, PRIMARY KEY(user_id, message_id));
CREATE TABLE IF NOT EXISTS drafts (user_id INTEGER PRIMARY KEY, step TEXT, filters TEXT, editing INTEGER);
CREATE TABLE IF NOT EXISTS covers (image TEXT PRIMARY KEY, file_id TEXT);
CREATE TABLE IF NOT EXISTS feed_checks (card_id TEXT PRIMARY KEY, region TEXT, card TEXT, attempt INTEGER, due_at REAL);
CREATE TABLE IF NOT EXISTS seller_kinds (seller TEXT PRIMARY KEY, company INTEGER, updated_at TEXT);
CREATE TABLE IF NOT EXISTS searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, filters TEXT, active INTEGER DEFAULT 1, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_searches_user ON searches(user_id);
CREATE TABLE IF NOT EXISTS feedback (card_id TEXT, user_id INTEGER, at TEXT, PRIMARY KEY(card_id, user_id));
CREATE TABLE IF NOT EXISTS feed_prices (card_id TEXT PRIMARY KEY, price INTEGER, at TEXT);
CREATE TABLE IF NOT EXISTS feed_born (card_id TEXT PRIMARY KEY, born REAL, at TEXT);
CREATE TABLE IF NOT EXISTS price_drop_sent (
    card_id TEXT, user_id INTEGER, price INTEGER, sent_at TEXT, old_price INTEGER, PRIMARY KEY(card_id, user_id, price));
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
"""


MAX_ACCESS_DAYS = 3650
SERVICE_KEEP = 20
DELIVERIES_KEEP_DAYS = 90
FEED_PRICES_KEEP_DAYS = 30
FEED_BORN_KEEP_DAYS = 30
QUIET_DEFAULT = (0, 8)
TELEGRAM_DELETE_HOURS = 47
OLD_TTL = 720
TTL_OFF_KEY = "users_ttl_off_v1"
CITY_FROM_SEARCH_KEY = "users_city_from_search_v1"
RETRACTED = 2
CONSENTS = ("pd",)
LEGACY_CONSENT_VERSION = "2026-11-09"


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def term_live(until: str | None, now: datetime | None = None) -> bool:
    return not until or until > stamp(now or datetime.now())


def clean_filters(raw: str) -> str | None:
    try:
        fixed = Filters.from_json(raw).to_json()
    except (ValueError, TypeError, AttributeError):
        return None
    return None if fixed == raw else fixed


def has_term(row, admins: set[int], now: datetime | None = None) -> bool:
    return bool(row and row["role"] != "blocked" and (row["id"] in admins or (row["role"] == "tester" and term_live(row["access_until"], now))))


class Users:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.db.executescript(SCHEMA)
        migrate(db)
        for table, column, definition in (("users", "ttl", "INTEGER DEFAULT 0"),
                                           ("users", "found_before", "INTEGER DEFAULT 0"),
                                           ("users", "quiet_from", "INTEGER"),
                                           ("users", "quiet_to", "INTEGER"),
                                           ("users", "quiet_init", "INTEGER DEFAULT 0"),
                                           ("users", "access_until", "TEXT"),
                                           ("users", "access_notice", "TEXT"),
                                           ("users", "blocked_from", "TEXT"),
                                           ("users", "city", "TEXT"),
                                           ("users", "started", "INTEGER DEFAULT 1"),
                                           ("users", "offer_at", "TEXT"),
                                           ("users", "consent_pd_at", "TEXT"),
                                           ("users", "consent_mail_at", "TEXT"),
                                           ("users", "ads_off_at", "TEXT"),
                                           ("users", "adult_at", "TEXT"),
                                           ("users", "consent_version", "TEXT"),
                                           ("deliveries", "sent_at", "TEXT"),
                                           ("deliveries", "deleted", "INTEGER DEFAULT 0")):
            columns = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        self.db.execute("UPDATE users SET consent_version=? WHERE consent_version IS NULL AND consent_pd_at IS NOT NULL "
                        "AND consent_mail_at IS NOT NULL", (LEGACY_CONSENT_VERSION,))
        self.db.execute("INSERT INTO searches(user_id, name, filters, created_at) SELECT id, 'Поиск 1', filters, joined_at FROM users "
                        "WHERE onboarded=1 AND filters!='' AND id NOT IN (SELECT user_id FROM searches)")
        if self.db.execute("INSERT OR IGNORE INTO state VALUES(?, '1')", (CITY_FROM_SEARCH_KEY,)).rowcount:
            for uid, in self.db.execute("SELECT id FROM users WHERE city IS NULL OR city=''").fetchall():
                home = self.home_city(uid, [s for s in self.searches(uid) if s["active"]])
                if home:
                    self.db.execute("UPDATE users SET city=? WHERE id=?", (home, uid))
        self.db.execute("UPDATE users SET quiet_from=?, quiet_to=? WHERE quiet_init=0 AND quiet_from IS NULL", QUIET_DEFAULT)
        self.db.execute("UPDATE users SET quiet_init=1 WHERE quiet_init=0")
        if self.db.execute("INSERT OR IGNORE INTO state VALUES(?, '1')", (TTL_OFF_KEY,)).rowcount:
            self.db.execute("UPDATE users SET ttl=0 WHERE ttl=?", (OLD_TTL,))
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_deliveries_user ON deliveries(user_id, sent_at)")
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_deliveries_live ON deliveries(sent_at) WHERE deleted=0")
        self.db.execute("UPDATE deliveries SET sent_at=(SELECT added_at FROM offers WHERE offers.card_id=deliveries.card_id) "
                        "WHERE sent_at IS NULL")
        for table, key in (("searches", "id"), ("users", "id"), ("drafts", "user_id")):
            for row_id, raw in self.db.execute(f"SELECT {key}, filters FROM {table} WHERE filters!=''").fetchall():
                fixed = clean_filters(raw)
                if fixed is not None:
                    self.db.execute(f"UPDATE {table} SET filters=? WHERE {key}=?", (fixed, row_id))
        self.db.execute("UPDATE drafts SET step='more' WHERE step IN ('defects', 'battery')")
        self.db.commit()

    def _do(self, sql, *args):
        cur = self.db.execute(sql, args)
        self.db.commit()
        return cur

    def touch(self, uid: int, name: str, username: str, started: bool = True) -> bool:
        now = datetime.now().isoformat(timespec="seconds")
        cur = self.db.execute("INSERT OR IGNORE INTO users(id, name, username, joined_at, seen_at, quiet_from, quiet_to, quiet_init, ttl, started) "
                              "VALUES(?,?,?,?,?,?,?,1,0,?)", (uid, name, username, now, now, *QUIET_DEFAULT, int(started)))
        new = bool(cur.rowcount)
        if not new:
            self.db.execute("UPDATE users SET name=?, username=?, seen_at=?, started=MAX(started, ?) WHERE id=?",
                            (name, username, now, int(started), uid))
        self.db.commit()
        return new

    @staticmethod
    def blank(uid: int, name: str = "", username: str = "") -> dict:
        return {"id": uid, "name": name, "username": username, "role": "guest", "paused": 0, "ttl": 0, "access_until": None,
                "quiet_from": QUIET_DEFAULT[0], "quiet_to": QUIET_DEFAULT[1], "city": None}

    def started(self, uid: int) -> bool:
        row = self.db.execute("SELECT started FROM users WHERE id=?", (uid,)).fetchone()
        return bool(row and row[0])

    def get(self, uid: int) -> sqlite3.Row | None:
        cur = self.db.cursor()
        cur.row_factory = sqlite3.Row
        return cur.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def set_role(self, uid: int, role: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self._do("INSERT INTO users(id, name, username, joined_at, seen_at, role, ttl) VALUES(?,?,?,?,?,?,0) "
                 "ON CONFLICT(id) DO UPDATE SET role=excluded.role, blocked_from=NULL", uid, "", "", now, now, role)
        if role != "tester":
            self._do("UPDATE users SET access_until=NULL, access_notice=NULL WHERE id=?", uid)

    def block(self, uid: int) -> bool:
        return bool(self._do("UPDATE users SET blocked_from=role, role='blocked' WHERE id=? AND role!='blocked'", uid).rowcount)

    def unblock(self, uid: int) -> bool:
        if not self._do("UPDATE users SET role=COALESCE(blocked_from, 'guest'), blocked_from=NULL WHERE id=? AND role='blocked'", uid).rowcount:
            return False
        self._do("UPDATE users SET access_until=NULL, access_notice=NULL WHERE id=? AND role!='tester'", uid)
        return True

    def grant(self, uid: int, days: int | None, now: datetime) -> datetime | None:
        row = self.get(uid)
        current = row["access_until"] if row and row["role"] == "tester" else None
        until = None
        if days:
            base = max(now, datetime.fromisoformat(current)) if current else now
            until = base + timedelta(days=days)
        self.set_role(uid, "tester")
        self._do("UPDATE users SET access_until=?, access_notice=NULL WHERE id=?", stamp(until) if until else None, uid)
        return until

    def access_expired(self, now: datetime) -> list[tuple[int, str]]:
        return [tuple(r) for r in self.db.execute(
            "SELECT id, access_until FROM users WHERE role='tester' AND access_until IS NOT NULL AND access_until<=? "
            "AND (access_notice IS NULL OR access_notice!=access_until)", (stamp(now),))]

    def mark_expired(self, uid: int, until: str) -> None:
        self._do("UPDATE users SET access_notice=? WHERE id=?", until, uid)

    def city(self, uid: int) -> str | None:
        row = self.db.execute("SELECT city FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            return None
        if row[0] in CITIES:
            return row[0]
        found = self.home_city(uid)
        if found:
            self.set_city(uid, found)
        return found

    def home_city(self, uid: int, searches: list[dict] | None = None) -> str | None:
        row = self.db.execute("SELECT city FROM users WHERE id=?", (uid,)).fetchone()
        if row and row[0] in CITIES:
            return row[0]
        found = self.searches(uid) if searches is None else searches
        return next((key for search in found for key in CITIES if key in search["filters"].cities), None)

    def set_city(self, uid: int, city: str) -> None:
        self._do("UPDATE users SET city=? WHERE id=?", city, uid)

    def testers(self) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT id FROM users WHERE role='tester'")]

    def filters(self, uid: int) -> Filters:
        row = self.db.execute("SELECT filters FROM searches WHERE user_id=? ORDER BY id LIMIT 1", (uid,)).fetchone()
        return Filters.from_json(row[0]) if row else self._chat_filters(uid)

    def _chat_filters(self, uid: int) -> Filters:
        row = self.db.execute("SELECT filters FROM users WHERE id=?", (uid,)).fetchone()
        return Filters.from_json(row[0] if row else None)

    def save_filters(self, uid: int, f: Filters, onboarded: bool = True) -> None:
        raw = f.to_json()
        self._do("UPDATE users SET filters=?, onboarded=? WHERE id=?", raw, int(onboarded), uid)
        if onboarded:
            first = self.db.execute("SELECT id FROM searches WHERE user_id=? ORDER BY id LIMIT 1", (uid,)).fetchone()
            if first:
                self._do("UPDATE searches SET filters=? WHERE id=?", raw, first[0])
            else:
                self.add_search(uid, "Поиск 1", f)

    def searches(self, uid: int) -> list[dict]:
        rows = self.db.execute("SELECT id, name, filters, active FROM searches WHERE user_id=? ORDER BY id", (uid,)).fetchall()
        return [{"id": i, "name": n, "filters": Filters.from_json(raw), "active": bool(a)} for i, n, raw, a in rows]

    def add_search(self, uid: int, name: str, f: Filters) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self.db:
            search = self.db.execute("INSERT INTO searches(user_id, name, filters, created_at) VALUES(?,?,?,?)",
                                     (uid, name, f.to_json(), now)).lastrowid
            self.db.execute("UPDATE users SET onboarded=1 WHERE id=?", (uid,))
        return search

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

    def add_feedback(self, card_id: str, uid: int) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self._do("INSERT OR REPLACE INTO feedback VALUES(?,?,?)", card_id, uid, now)

    def feedback(self, limit: int = 15) -> list[tuple]:
        return [tuple(r) for r in self.db.execute(
            "SELECT f.at, f.user_id, o.url, o.title FROM feedback f LEFT JOIN offers o ON o.card_id=f.card_id ORDER BY f.at DESC LIMIT ?", (limit,))]

    def accept_offer(self, uid: int, now: datetime) -> None:
        self._do("UPDATE users SET offer_at=? WHERE id=?", now.isoformat(timespec="seconds"), uid)

    def consents(self, uid: int) -> dict[str, str | None]:
        row = self.db.execute("SELECT consent_pd_at FROM users WHERE id=?", (uid,)).fetchone()
        return dict(zip(CONSENTS, row or (None,)))

    def consented(self, uid: int) -> bool:
        return all(self.consents(uid).values())

    def accept_consent(self, uid: int, kind: str, now: datetime) -> bool:
        if kind not in CONSENTS:
            raise ValueError(kind)
        return bool(self._do("UPDATE users SET consent_pd_at=?, consent_version=? WHERE id=? AND consent_pd_at IS NULL",
                             now.isoformat(timespec="seconds"), consent.VERSION, uid).rowcount)

    def set_paused(self, uid: int, paused: bool) -> None:
        self._do("UPDATE users SET paused=? WHERE id=?", int(paused), uid)

    def recipients(self, admins: set[int]) -> list[tuple[int, Filters, frozenset[str]]]:
        now = datetime.now()
        rows = self.db.execute("SELECT u.id, u.role, u.access_until, s.ends_at>? FROM users u LEFT JOIN subscriptions s ON s.user_id=u.id "
                               "WHERE u.onboarded=1 AND u.paused=0 AND u.role!='blocked'", (stamp(now),)).fetchall()
        result = []
        for uid, role, until, paid in rows:
            free = uid in admins or (role == "tester" and term_live(until, now))
            if paid or free:
                limits, found = limits_for(uid, admins), self.searches(uid)
                active = [s["filters"] for s in found if s["active"]][:limits.searches]
                home = self.home_city(uid, found) if limits.cities is not None else None
                active = [replace(f, cities=city_set(limits, home, f.cities)) for f in active]
                if active:
                    result.append((uid, active[0] if len(active) == 1 else active, frozenset(s for s, _ in self.blocked_sellers(uid))))
        return result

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

    def remember_offer(self, card_id: str, seller: str, title: str, url: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self._do("INSERT OR REPLACE INTO offers VALUES(?,?,?,?,?)", card_id, seller, title, url, now)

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

    def profile(self, uid: int) -> tuple[Filters, frozenset[str]]:
        active = [s["filters"] for s in self.searches(uid) if s["active"]] or [self._chat_filters(uid)]
        return active[0] if len(active) == 1 else active, frozenset(s for s, _ in self.blocked_sellers(uid))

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

    def save_draft(self, uid: int, step: str, filters: str, editing: bool) -> None:
        self._do("INSERT OR REPLACE INTO drafts VALUES(?,?,?,?)", uid, step, filters, int(editing))

    def drop_draft(self, uid: int) -> None:
        self._do("DELETE FROM drafts WHERE user_id=?", uid)

    def drafts(self) -> list[tuple[int, str, str, int]]:
        return [tuple(r) for r in self.db.execute("SELECT user_id, step, filters, editing FROM drafts")]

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

    def counts(self, admins: set[int]) -> dict:
        now = datetime.now()
        rows = self.db.execute("SELECT u.id, u.role, u.paused, u.access_until, s.ends_at>?, s.source FROM users u "
                               "LEFT JOIN subscriptions s ON s.user_id=u.id", (stamp(now),)).fetchall()
        allowed = [r for r in rows if r[1] != "blocked"]
        paid = [r for r in allowed if r[4] and r[5] != TRIAL]
        trial = [r for r in allowed if r[4] and r[5] == TRIAL]
        free = [r for r in allowed if not r[4] and (r[0] in admins or (r[1] == "tester" and term_live(r[3], now)))]
        members = paid + trial + free
        return {"total": len(rows), "access": len(members), "paid": len(paid), "trial": len(trial), "free": len(free),
                "paused": sum(r[2] == 1 for r in members), "blocked": sum(r[1] == "blocked" for r in rows),
                "expired": sum(r[1] == "tester" and r[0] not in admins and not r[4] and not term_live(r[3], now) for r in rows)}

    def blocked_ids(self) -> set[int]:
        return {r[0] for r in self.db.execute("SELECT id FROM users WHERE role='blocked'")}

    def ids(self) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT id FROM users ORDER BY id")]

    def reachable_ids(self) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT id FROM users WHERE role!='blocked' ORDER BY id")]

    def take_messages(self, uid: int, now: datetime) -> list[int]:
        rows = self.db.execute("SELECT message_id, sent_at FROM deliveries WHERE user_id=? AND deleted=0", (uid,)).fetchall()
        self._do("UPDATE deliveries SET deleted=1 WHERE user_id=? AND deleted=0", uid)
        return [mid for mid, sent in rows
                if sent and (now - datetime.fromisoformat(sent)).total_seconds() <= TELEGRAM_DELETE_HOURS * 3600]

    def prune(self, now: datetime) -> int:
        edge = (now - timedelta(days=DELIVERIES_KEEP_DAYS)).isoformat(timespec="seconds")
        with self.db:
            self.db.execute("UPDATE users SET found_before=found_before+(SELECT COUNT(*) FROM deliveries d "
                            "WHERE d.user_id=users.id AND d.sent_at<? AND d.deleted!=?)", (edge, RETRACTED))
            gone = self.db.execute("DELETE FROM deliveries WHERE sent_at<?", (edge,)).rowcount
            self.db.execute("DELETE FROM offers WHERE added_at<? AND card_id NOT IN (SELECT card_id FROM deliveries)", (edge,))
            self.db.execute("DELETE FROM subscription_notices WHERE ends_at<?", (edge,))
            self.db.execute("DELETE FROM feed_prices WHERE at<?", (stamp(now - timedelta(days=FEED_PRICES_KEEP_DAYS)),))
            self.db.execute("DELETE FROM feed_born WHERE at<?", (stamp(now - timedelta(days=FEED_BORN_KEEP_DAYS)),))
            self.db.execute("DELETE FROM price_drop_sent WHERE sent_at<?", (edge,))
        return gone

    def seen(self, uid: int) -> None:
        self._do("UPDATE users SET seen_at=? WHERE id=?", datetime.now().isoformat(timespec="seconds"), uid)

    def all_users(self) -> list[sqlite3.Row]:
        cur = self.db.cursor()
        cur.row_factory = sqlite3.Row
        return cur.execute("SELECT * FROM users ORDER BY joined_at, id").fetchall()
