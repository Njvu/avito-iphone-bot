import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from bot.models import ALL_MODELS

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    id TEXT PRIMARY KEY, url TEXT, model TEXT, storage_gb INTEGER, price INTEGER,
    region TEXT, clean INTEGER, seller TEXT, seen_at TEXT);
CREATE INDEX IF NOT EXISTS ix_listings_ms ON listings(model, storage_gb, seen_at);
CREATE INDEX IF NOT EXISTS ix_listings_region_seen ON listings(region, seen_at);
CREATE TABLE IF NOT EXISTS sent (
    id TEXT PRIMARY KEY, model TEXT, storage_gb INTEGER, price INTEGER, seller TEXT,
    chat_id INTEGER, message_id INTEGER, sent_at TEXT);
CREATE TABLE IF NOT EXISTS sent_posts (id TEXT, chat_id INTEGER, message_id INTEGER, PRIMARY KEY(id, chat_id));
CREATE TABLE IF NOT EXISTS checked (id TEXT PRIMARY KEY, price INTEGER, checked_at TEXT);
CREATE TABLE IF NOT EXISTS tracked (model TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS repair (model TEXT PRIMARY KEY, screen INTEGER, back INTEGER);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS shop_sellers (seller TEXT PRIMARY KEY, reason TEXT, added_at TEXT);
CREATE TABLE IF NOT EXISTS avito_eval (model TEXT, storage_gb INTEGER, condition TEXT, min INTEGER, max INTEGER,
    updated_at TEXT, PRIMARY KEY(model, storage_gb, condition));
CREATE TABLE IF NOT EXISTS avito_eval_city (city TEXT, model TEXT, storage_gb INTEGER, condition TEXT, min INTEGER,
    max INTEGER, updated_at TEXT, PRIMARY KEY(city, model, storage_gb, condition));
CREATE TABLE IF NOT EXISTS avito_eval_history (day TEXT, city TEXT, model TEXT, storage_gb INTEGER, condition TEXT,
    min INTEGER, max INTEGER, PRIMARY KEY(day, city, model, storage_gb, condition));
CREATE TRIGGER IF NOT EXISTS avito_eval_history_home AFTER INSERT ON avito_eval WHEN NEW.min > 0 BEGIN
    INSERT OR REPLACE INTO avito_eval_history VALUES(substr(NEW.updated_at, 1, 10), '', NEW.model, NEW.storage_gb,
        NEW.condition, NEW.min, NEW.max);
END;
CREATE TRIGGER IF NOT EXISTS avito_eval_history_city AFTER INSERT ON avito_eval_city WHEN NEW.min > 0 BEGIN
    INSERT OR REPLACE INTO avito_eval_history VALUES(substr(NEW.updated_at, 1, 10), NEW.city, NEW.model, NEW.storage_gb,
        NEW.condition, NEW.min, NEW.max);
END;
CREATE TABLE IF NOT EXISTS listing_states (id TEXT, at TEXT, state TEXT);
CREATE INDEX IF NOT EXISTS ix_listing_states ON listing_states(id, at);
CREATE INDEX IF NOT EXISTS ix_listing_states_at ON listing_states(at);
CREATE INDEX IF NOT EXISTS ix_sent_seller ON sent(seller, sent_at);
CREATE INDEX IF NOT EXISTS ix_sent_at ON sent(sent_at);
CREATE INDEX IF NOT EXISTS ix_eval_history_key ON avito_eval_history(city, model, storage_gb, day);
CREATE TABLE IF NOT EXISTS unverified_posts (id TEXT PRIMARY KEY, data TEXT, attempt INTEGER, due_at REAL);
"""
LISTING_STATES_DAYS = 30
LISTINGS_KEEP_DAYS = 90
EVAL_HOURS = 48
EVAL_FALLBACK_HOURS = 7 * 24


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)
        if self.get_state("eval_history_v1") is None:
            self.db.execute("INSERT OR IGNORE INTO avito_eval_history SELECT substr(updated_at, 1, 10), '', model, storage_gb, "
                            "condition, min, max FROM avito_eval WHERE min>0")
            self.db.execute("INSERT OR IGNORE INTO avito_eval_history SELECT substr(updated_at, 1, 10), city, model, storage_gb, "
                            "condition, min, max FROM avito_eval_city WHERE min>0")
            self.set_state("eval_history_v1", "1")
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(listings)")}
        if "avito_mark" not in columns:
            self.db.execute("ALTER TABLE listings ADD COLUMN avito_mark TEXT DEFAULT ''")
        if "last_at" not in columns:
            self.db.execute("ALTER TABLE listings ADD COLUMN last_at TEXT")
        self.db.execute("UPDATE listings SET last_at=? WHERE last_at IS NULL", (datetime.now().date().isoformat(),))
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_listings_last ON listings(last_at)")
        if self.get_state("tracked_init") is None:
            self.db.executemany("INSERT OR IGNORE INTO tracked VALUES(?)", [(m,) for m in ALL_MODELS])
            self.set_state("tracked_init", "1")
        if self.get_state("tracked_v2") is None:
            self.db.executemany("INSERT OR IGNORE INTO tracked VALUES(?)",
                                [(m,) for m in ("X", "XR", "XS", "XS Max", "11", "11 Pro", "11 Pro Max")])
            self.set_state("tracked_v2", "1")
        if self.get_state("tracked_v3") is None:
            self.db.executemany("INSERT OR IGNORE INTO tracked VALUES(?)", [(m,) for m in ALL_MODELS])
            self.set_state("tracked_v3", "1")
        if self.get_state("tracked_v4") is None:
            self.db.executemany("INSERT OR IGNORE INTO tracked VALUES(?)",
                                [(m,) for m in ("17e", "18 Pro", "18 Pro Max", "Duo")])
            self.set_state("tracked_v4", "1")
        self.db.execute("DELETE FROM state WHERE key='allowed_defects'")
        self._prune_states(datetime.now())
        self.db.commit()

    def _prune_states(self, now: datetime) -> None:
        self.db.execute("DELETE FROM listing_states WHERE at<?",
                        ((now - timedelta(days=LISTING_STATES_DAYS)).isoformat(timespec="seconds"),))

    def prune(self, now: datetime) -> int:
        edge = (now - timedelta(days=LISTINGS_KEEP_DAYS)).date().isoformat()
        with self.db:
            gone = self.db.execute("DELETE FROM listings WHERE last_at<? AND id NOT IN (SELECT id FROM sent)", (edge,)).rowcount
            self.db.execute("DELETE FROM checked WHERE checked_at<? AND id NOT IN (SELECT id FROM listings)", (edge,))
            self._prune_states(now)
        return gone

    def _one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def _do(self, sql, *args):
        self.db.execute(sql, args)
        self.db.commit()

    def get_state(self, key, default=None):
        row = self._one("SELECT value FROM state WHERE key=?", key)
        return row[0] if row else default

    def set_state(self, key, value):
        self._do("INSERT OR REPLACE INTO state VALUES(?,?)", key, str(value))

    def save_listing(self, id, url, model, storage_gb, price, region, clean, seller="", avito_mark=""):
        now = datetime.now()
        cur = self.db.execute(
            "INSERT OR IGNORE INTO listings(id, url, model, storage_gb, price, region, clean, seller, seen_at, avito_mark, last_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (id, url, model, storage_gb, price, region, int(clean), seller, now.isoformat(), avito_mark, now.date().isoformat()))
        if not cur.rowcount:
            self.db.execute("UPDATE listings SET price=?, clean=?, avito_mark=?, last_at=? WHERE id=?",
                            (price, int(clean), avito_mark, now.date().isoformat(), id))
        self.db.commit()
        return bool(cur.rowcount)

    def note_listing(self, id, state):
        last = self._one("SELECT state FROM listing_states WHERE id=? ORDER BY rowid DESC LIMIT 1", id)
        if not last or last[0] != state:
            self._do("INSERT INTO listing_states VALUES(?,?,?)", id, datetime.now().isoformat(timespec="seconds"), state)

    def listing_history(self, id) -> list[tuple[str, str]]:
        return [tuple(r) for r in self.db.execute("SELECT at, state FROM listing_states WHERE id=? ORDER BY rowid", (id,))]

    def listing_info(self, id):
        return self._one("SELECT url, model, storage_gb, price, region, seller, seen_at FROM listings WHERE id=?", id)

    def save_unverified(self, id, data, attempt, due_at):
        self._do("INSERT OR REPLACE INTO unverified_posts VALUES(?,?,?,?)", id, data, attempt, due_at)

    def drop_unverified(self, id):
        self._do("DELETE FROM unverified_posts WHERE id=?", id)

    def unverified_posts(self) -> list[tuple]:
        return [tuple(r) for r in self.db.execute("SELECT id, data, attempt, due_at FROM unverified_posts")]

    def save_eval(self, model, storage_gb, condition, low, high):
        self._save_price("avito_eval", "", (model, storage_gb, condition), low, high)

    def save_city_eval(self, city, model, storage_gb, condition, low, high):
        self._save_price("avito_eval_city", city, (city, model, storage_gb, condition), low, high)

    def _save_price(self, table, city, key, low, high):
        moment = datetime.now()
        now = moment.isoformat()
        since = (moment - timedelta(hours=EVAL_FALLBACK_HOURS)).date().isoformat()
        keep = low <= 0 and self._one("SELECT 1 FROM avito_eval_history WHERE day>? AND city=? AND model=? "
                                      "AND storage_gb=? AND condition=?", since, city, *key[-3:]) is not None
        columns = ("city, " if len(key) == 4 else "") + "model, storage_gb, condition"
        self.db.execute(f"INSERT INTO {table} VALUES({','.join('?' * (len(key) + 3))}) ON CONFLICT({columns}) DO UPDATE SET "
                        f"min=CASE WHEN ? THEN {table}.min ELSE excluded.min END, "
                        f"max=CASE WHEN ? THEN {table}.max ELSE excluded.max END, "
                        "updated_at=excluded.updated_at", (*key, low, high, now, keep, keep))
        if low > 0:
            self.db.execute("INSERT OR REPLACE INTO avito_eval_history VALUES(?,?,?,?,?,?,?)",
                            (now[:10], city, *key[-3:], low, high))
        self.db.commit()

    def city_eval_fresh(self, city, model, storage_gb, condition, hours=24):
        since = (datetime.now() - timedelta(hours=hours)).isoformat()
        return bool(self._one("SELECT 1 FROM avito_eval_city WHERE city=? AND model=? AND storage_gb=? AND condition=? "
                              "AND updated_at>=?", city, model, storage_gb, condition, since))

    def get_city_eval(self, city, model, storage_gb, condition, hours=EVAL_HOURS):
        since = (datetime.now() - timedelta(hours=hours)).isoformat()
        row = self._one("SELECT min, max FROM avito_eval_city WHERE city=? AND model=? AND storage_gb=? AND condition=? "
                        "AND updated_at>=? AND min>0", city, model, storage_gb, condition, since)
        return (row[0], row[1]) if row else None

    def eval_fresh(self, model, storage_gb, condition, hours=24):
        since = (datetime.now() - timedelta(hours=hours)).isoformat()
        return bool(self._one("SELECT 1 FROM avito_eval WHERE model=? AND storage_gb=? AND condition=? AND updated_at>=?",
                              model, storage_gb, condition, since))

    def get_eval(self, model, storage_gb, condition, hours=EVAL_HOURS):
        since = (datetime.now() - timedelta(hours=hours)).isoformat()
        row = self._one("SELECT min, max FROM avito_eval WHERE model=? AND storage_gb=? AND condition=? "
                        "AND updated_at>=? AND min>0", model, storage_gb, condition, since)
        return (row[0], row[1]) if row else None

    def evals_for(self, model):
        return self.db.execute("SELECT storage_gb, condition, min, max FROM avito_eval WHERE model=? AND min>0 "
                               "ORDER BY storage_gb", (model,)).fetchall()

    def eval_storages(self, model):
        return sorted(r[0] for r in self.db.execute("SELECT DISTINCT storage_gb FROM avito_eval WHERE model=?", (model,)))

    def evals_updated(self):
        return self._one("SELECT MAX(updated_at) FROM avito_eval")[0]

    def seen_at(self, id) -> str:
        row = self._one("SELECT seen_at FROM listings WHERE id=?", id)
        return row[0] if row else ""

    def recent_sent(self, limit: int = 5) -> list[tuple]:
        return [tuple(r) for r in self.db.execute(
            "SELECT s.id, s.model, s.storage_gb, s.price, s.sent_at, l.url FROM sent s LEFT JOIN listings l ON l.id=s.id "
            "ORDER BY s.sent_at DESC LIMIT ?", (limit,))]

    def admins(self) -> dict[int, str]:
        raw = self.get_state("admins") or ""
        pairs = (item.split(":", 1) for item in raw.split(";") if item)
        return {int(uid): name for uid, name in pairs}

    def admin_ids(self, owners: set[int]) -> set[int]:
        return set(owners) | set(self.admins())

    def add_admin(self, uid: int, name: str = "") -> bool:
        current = self.admins()
        added = uid not in current
        current[uid] = name.replace(";", " ").replace(":", " ")
        self.set_state("admins", ";".join(f"{u}:{n}" for u, n in current.items()))
        return added

    def remove_admin(self, uid: int) -> bool:
        current = self.admins()
        if uid not in current:
            return False
        del current[uid]
        self.set_state("admins", ";".join(f"{u}:{n}" for u, n in current.items()))
        return True

    def keep_evals(self, conditions):
        marks = ",".join("?" * len(conditions))
        self._do(f"DELETE FROM avito_eval WHERE condition NOT IN ({marks})", *conditions)

    def evals_since(self, since: datetime) -> int:
        return self._one("SELECT COUNT(*) FROM avito_eval WHERE updated_at>=?", since.isoformat())[0]

    def evals_count(self):
        return self._one("SELECT COUNT(*) FROM avito_eval WHERE min>0")[0]

    def add_shop(self, seller, reason):
        if seller:
            self._do("INSERT OR IGNORE INTO shop_sellers VALUES(?,?,?)", seller, reason, datetime.now().isoformat())

    def remove_shop(self, seller):
        cur = self.db.execute("DELETE FROM shop_sellers WHERE seller=?", (seller,))
        self.db.commit()
        return bool(cur.rowcount)

    def blocked_sellers(self, reason: str) -> list[tuple[str, str]]:
        return [tuple(r) for r in self.db.execute("SELECT seller, added_at FROM shop_sellers WHERE reason=? ORDER BY added_at DESC",
                                                  (reason,))]

    def is_shop(self, seller):
        return bool(seller) and bool(self._one("SELECT 1 FROM shop_sellers WHERE seller=?", seller))

    def was_checked(self, id, price):
        row = self._one("SELECT price FROM checked WHERE id=?", id)
        return bool(row) and row[0] <= price

    def mark_checked(self, id, price):
        self._do("INSERT OR REPLACE INTO checked VALUES(?,?,?)", id, price, datetime.now().isoformat())

    def get_sent(self, id) -> tuple[int, list[tuple[int, int]]] | None:
        row = self._one("SELECT price, chat_id, message_id FROM sent WHERE id=?", id)
        if not row:
            return None
        posts = [tuple(r) for r in self.db.execute("SELECT chat_id, message_id FROM sent_posts WHERE id=? ORDER BY rowid", (id,))]
        if not posts and row[1] and row[2]:
            posts = [(row[1], row[2])]
        return row[0], posts

    def find_duplicate(self, seller, model, storage_gb, price, hours=24):
        if not seller:
            return False
        since = (datetime.now() - timedelta(hours=hours)).isoformat()
        return bool(self._one(
            "SELECT 1 FROM sent WHERE seller=? AND model=? AND storage_gb=? AND price=? AND sent_at>=?",
            seller, model, storage_gb, price, since))

    def mark_sent(self, id, model, storage_gb, price, seller, posts: list[tuple[int, int]]):
        chat_id, message_id = posts[0] if posts else (0, 0)
        self.db.execute("INSERT OR REPLACE INTO sent VALUES(?,?,?,?,?,?,?,?)",
                        (id, model, storage_gb, price, seller, chat_id, message_id, datetime.now().isoformat()))
        self.db.executemany("INSERT OR REPLACE INTO sent_posts VALUES(?,?,?)", [(id, c, m) for c, m in posts])
        self.db.commit()

    def channels(self, default: int = 0) -> list[int]:
        raw = self.get_state("chat_ids")
        if raw is None:
            first = int(self.get_state("group_chat_id") or default or 0)
            return [first] if first else []
        return [int(x) for x in raw.split(",") if x]

    def add_channel(self, chat_id: int, default: int = 0) -> bool:
        current = self.channels(default)
        if chat_id in current:
            return False
        self.set_state("chat_ids", ",".join(str(c) for c in current + [chat_id]))
        return True

    def remove_channel(self, chat_id: int, default: int = 0) -> bool:
        current = self.channels(default)
        if chat_id not in current:
            return False
        self.set_state("chat_ids", ",".join(str(c) for c in current if c != chat_id))
        return True

    def replace_channel(self, old: int, new: int, default: int = 0) -> bool:
        current = self.channels(default)
        if old not in current:
            return False
        self.set_state("chat_ids", ",".join(dict.fromkeys(str(new if c == old else c) for c in current)))
        return True

    def sent_count(self, hours):
        since = (datetime.now() - timedelta(hours=hours)).isoformat()
        return self._one("SELECT COUNT(*) FROM sent WHERE sent_at>=?", since)[0]

    def update_sent_price(self, id, price):
        self._do("UPDATE sent SET price=? WHERE id=?", price, id)

    def unmark_sent(self, id):
        self.db.execute("DELETE FROM sent WHERE id=?", (id,))
        self.db.execute("DELETE FROM sent_posts WHERE id=?", (id,))
        self.db.commit()

    def tracked(self):
        order = {m: i for i, m in enumerate(ALL_MODELS)}
        return sorted((r[0] for r in self.db.execute("SELECT model FROM tracked")), key=lambda m: order.get(m, 99))

    def add_tracked(self, model):
        self._do("INSERT OR IGNORE INTO tracked VALUES(?)", model)

    def remove_tracked(self, model):
        self._do("DELETE FROM tracked WHERE model=?", model)

    def set_repair(self, model, screen, back):
        self._do("INSERT OR REPLACE INTO repair VALUES(?,?,?)", model, screen, back)

    def get_repair(self, model):
        row = self._one("SELECT screen, back FROM repair WHERE model=?", model)
        return row if row else None

    def storages_seen(self, model):
        rows = self.db.execute(
            "SELECT DISTINCT storage_gb FROM listings WHERE model=? AND storage_gb>0 "
            "UNION SELECT storage_gb FROM avito_eval WHERE model=? AND storage_gb>0",
            (model, model))
        return sorted(r[0] for r in rows)

