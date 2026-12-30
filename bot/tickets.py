import sqlite3
from datetime import datetime

STATUSES = ("open", "answered", "closed")
TOPICS = {"question": "Вопрос", "refund": "Возврат", "delete": "Удаление данных"}
DEFAULT_TOPIC = "question"
TICKET = "id, user_id, status, created_at, updated_at, closed_at, closed_by, topic"
MESSAGE = "m.id, m.ticket_id, m.author_id, m.role, m.text, m.photo_file_id, m.created_at"
HAS_MESSAGES = "EXISTS (SELECT 1 FROM support_messages m WHERE m.ticket_id=t.id)"
WAITING = ("(SELECT MIN(u.created_at) FROM support_messages u WHERE u.ticket_id=t.id AND u.role='user' AND u.id > "
           "COALESCE((SELECT MAX(s.id) FROM support_messages s WHERE s.ticket_id=t.id AND s.role!='user'), 0))")
UNREAD = "EXISTS (SELECT 1 FROM support_messages s WHERE s.ticket_id=t.id AND s.role!='user' AND s.id > COALESCE(t.user_seen, 0))"
COLUMNS = "id, user_id, status, created_at, updated_at, closed_at, closed_by, user_seen, topic"
REBUILD = f"""
BEGIN;
ALTER TABLE support_tickets RENAME TO support_tickets_old;
CREATE TABLE support_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, status TEXT, created_at TEXT, updated_at TEXT, closed_at TEXT, closed_by INTEGER,
    user_seen INTEGER, topic TEXT DEFAULT 'question');
INSERT INTO support_tickets({COLUMNS}) SELECT {COLUMNS} FROM support_tickets_old;
DROP TABLE support_tickets_old;
CREATE INDEX IF NOT EXISTS ix_support_tickets_user ON support_tickets(user_id, status);
CREATE INDEX IF NOT EXISTS ix_support_tickets_status ON support_tickets(status, updated_at);
COMMIT;
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS support_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, status TEXT, created_at TEXT, updated_at TEXT, closed_at TEXT, closed_by INTEGER,
    user_seen INTEGER, topic TEXT DEFAULT 'question');
CREATE INDEX IF NOT EXISTS ix_support_tickets_user ON support_tickets(user_id, status);
CREATE INDEX IF NOT EXISTS ix_support_tickets_status ON support_tickets(status, updated_at);
CREATE TABLE IF NOT EXISTS support_messages (
    id INTEGER PRIMARY KEY, ticket_id INTEGER, author_id INTEGER, role TEXT, text TEXT, photo_file_id TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_support_messages_ticket ON support_messages(ticket_id, id);
CREATE INDEX IF NOT EXISTS ix_support_messages_author ON support_messages(author_id, created_at);
CREATE TABLE IF NOT EXISTS support_notices (chat_id INTEGER, message_id INTEGER, sent_at TEXT, PRIMARY KEY(chat_id, message_id));
CREATE INDEX IF NOT EXISTS ix_support_notices_sent ON support_notices(sent_at);
"""


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


class Tickets:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        db.executescript(SCHEMA)
        if "user_seen" not in {row[1] for row in db.execute("PRAGMA table_info(support_tickets)")}:
            db.execute("ALTER TABLE support_tickets ADD COLUMN user_seen INTEGER")
            db.execute("UPDATE support_tickets SET user_seen=(SELECT MAX(m.id) FROM support_messages m WHERE m.ticket_id=support_tickets.id)")
        if "topic" not in {row[1] for row in db.execute("PRAGMA table_info(support_tickets)")}:
            db.execute("ALTER TABLE support_tickets ADD COLUMN topic TEXT DEFAULT 'question'")
        db.commit()
        if "AUTOINCREMENT" not in (db.execute("SELECT sql FROM sqlite_master WHERE name='support_tickets'").fetchone()[0] or "").upper():
            db.executescript(REBUILD)
            self.keep_numbers()

    def keep_numbers(self) -> None:
        top = 0
        for sql in ("SELECT MAX(id) FROM support_tickets", "SELECT MAX(ticket_id) FROM refunds", "SELECT MAX(ticket_id) FROM erasure_requests"):
            try:
                top = max(top, self.db.execute(sql).fetchone()[0] or 0)
            except sqlite3.Error:
                continue
        with self.db:
            if not self.db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='support_tickets' AND seq<?", (top, top)).rowcount:
                self.db.execute("INSERT INTO sqlite_sequence(name, seq) SELECT 'support_tickets', ? "
                                "WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name='support_tickets')", (top,))

    def rows(self, sql: str, *args) -> list[dict]:
        cur = self.db.execute(sql, args)
        names = [c[0].split(".")[-1] for c in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

    def ticket(self, number: int) -> dict | None:
        found = self.rows(f"SELECT {TICKET} FROM support_tickets WHERE id=?", number)
        return found[0] if found else None

    def create(self, uid: int, now: datetime, topic: str = DEFAULT_TOPIC) -> int:
        with self.db:
            return self.db.execute("INSERT INTO support_tickets(user_id, status, created_at, updated_at, topic) VALUES(?,?,?,?,?)",
                                   (uid, "open", stamp(now), stamp(now), topic)).lastrowid

    def remove(self, number: int) -> list[str] | None:
        with self.db:
            if not self.db.execute("SELECT 1 FROM support_tickets WHERE id=?", (number,)).fetchone():
                return None
            photos = [r[0] for r in self.db.execute("SELECT photo_file_id FROM support_messages WHERE ticket_id=? AND photo_file_id IS NOT NULL",
                                                    (number,))]
            self.db.execute("DELETE FROM support_messages WHERE ticket_id=?", (number,))
            self.db.execute("DELETE FROM support_tickets WHERE id=?", (number,))
        return photos

    def drop(self, number: int, owner: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM support_tickets WHERE id=? AND user_id=? AND NOT EXISTS "
                            "(SELECT 1 FROM support_messages WHERE ticket_id=?)", (number, owner, number))

    def add(self, number: int, author: int, role: str, text: str, photo: str | None, now: datetime,
            owner: int | None = None) -> int | None:
        with self.db:
            cur = self.db.execute("INSERT INTO support_messages(ticket_id, author_id, role, text, photo_file_id, created_at) "
                                  "SELECT ?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM support_tickets WHERE id=? AND (? IS NULL OR user_id=?))",
                                  (number, author, role, text, photo, stamp(now), number, owner, owner))
            if not cur.rowcount:
                return None
            self.db.execute("UPDATE support_tickets SET status=?, updated_at=?, user_seen=CASE WHEN ?='user' THEN ? ELSE user_seen END "
                            "WHERE id=?", ("open" if role == "user" else "answered", stamp(now), role, cur.lastrowid, number))
        return cur.lastrowid

    def close(self, number: int, actor: int, now: datetime) -> bool:
        with self.db:
            return bool(self.db.execute("UPDATE support_tickets SET status='closed', updated_at=?, closed_at=?, closed_by=? "
                                        "WHERE id=? AND status!='closed'", (stamp(now), stamp(now), actor, number)).rowcount)

    def messages(self, number: int) -> list[dict]:
        return self.rows(f"SELECT {MESSAGE} FROM support_messages m WHERE m.ticket_id=? ORDER BY m.id", number)

    def message(self, mid: int) -> dict | None:
        found = self.rows(f"SELECT {MESSAGE}, t.user_id FROM support_messages m JOIN support_tickets t ON t.id=m.ticket_id "
                          "WHERE m.id=?", mid)
        return found[0] if found else None

    def mine(self, uid: int, limit: int) -> list[dict]:
        return self.rows(f"SELECT {TICKET}, {UNREAD} AS unread FROM support_tickets t WHERE user_id=? AND {HAS_MESSAGES} "
                         "ORDER BY updated_at DESC, id DESC LIMIT ?", uid, limit)

    def listing(self, status: str, limit: int) -> list[dict]:
        last = "(SELECT {} FROM support_messages m WHERE m.ticket_id=t.id ORDER BY m.id DESC LIMIT 1)"
        return self.rows(f"SELECT {TICKET}, (SELECT COUNT(*) FROM support_messages m WHERE m.ticket_id=t.id) AS messages, "
                         "(SELECT COUNT(photo_file_id) FROM support_messages m WHERE m.ticket_id=t.id) AS photos, "
                         f"{last.format('text')} AS last_text, {last.format('role')} AS last_role, "
                         f"{last.format('photo_file_id IS NOT NULL')} AS last_photo, {WAITING} AS waiting_since "
                         f"FROM support_tickets t WHERE {HAS_MESSAGES} AND (?='' OR status=?) "
                         f"ORDER BY {'waiting_since, id' if status == 'open' else 'updated_at DESC, id DESC'} LIMIT ?", status, status, limit)

    def deadline_open(self, topics: tuple[str, ...]) -> list[dict]:
        marks = ",".join("?" * len(topics))
        return self.rows(f"SELECT {TICKET} FROM support_tickets t WHERE status!='closed' AND topic IN ({marks}) AND {HAS_MESSAGES} "
                         "ORDER BY created_at, id", *topics)

    def asked_at(self, number: int) -> str | None:
        row = self.db.execute(f"SELECT COALESCE({WAITING}, (SELECT MAX(u.created_at) FROM support_messages u WHERE u.ticket_id=t.id "
                              "AND u.role='user'), t.created_at) FROM support_tickets t WHERE t.id=?", (number,)).fetchone()
        return row[0] if row else None

    def waiting_since(self, number: int) -> str | None:
        row = self.db.execute(f"SELECT {WAITING} FROM support_tickets t WHERE t.id=?", (number,)).fetchone()
        return row[0] if row else None

    def newer_from_user(self, number: int, last: int) -> int:
        return self.db.execute("SELECT COUNT(*) FROM support_messages WHERE ticket_id=? AND role='user' AND id>?",
                               (number, last)).fetchone()[0]

    def seen(self, number: int, owner: int, last: int) -> bool:
        with self.db:
            return bool(self.db.execute("UPDATE support_tickets SET user_seen=MAX(COALESCE(user_seen, 0), "
                                        "MIN(?, (SELECT COALESCE(MAX(id), 0) FROM support_messages WHERE ticket_id=?))) "
                                        "WHERE id=? AND user_id=?", (last, number, number, owner)).rowcount)

    def unread(self, uid: int) -> int:
        return self.db.execute(f"SELECT COUNT(*) FROM support_tickets t WHERE user_id=? AND {UNREAD}", (uid,)).fetchone()[0]

    def counts(self) -> dict:
        found = dict(self.db.execute(f"SELECT status, COUNT(*) FROM support_tickets t WHERE {HAS_MESSAGES} GROUP BY status").fetchall())
        return {status: found.get(status, 0) for status in STATUSES}

    def open_count(self, uid: int) -> int:
        return self.db.execute("SELECT COUNT(*) FROM support_tickets WHERE user_id=? AND status='open'", (uid,)).fetchone()[0]

    def sent_since(self, uid: int, since: datetime) -> int:
        return self.db.execute("SELECT COUNT(*) FROM support_messages WHERE author_id=? AND role='user' AND created_at>=?",
                               (uid, stamp(since))).fetchone()[0]

    def add_notice(self, chat: int, message_id: int, now: datetime) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO support_notices VALUES(?,?,?)", (chat, message_id, stamp(now)))

    def due_notices(self, before: datetime) -> list[tuple[int, int, str]]:
        return [tuple(row) for row in self.db.execute("SELECT chat_id, message_id, sent_at FROM support_notices WHERE sent_at<=? "
                                                      "ORDER BY chat_id, message_id", (stamp(before),)).fetchall()]

    def drop_notices(self, pairs: list[tuple[int, int]]) -> None:
        with self.db:
            self.db.executemany("DELETE FROM support_notices WHERE chat_id=? AND message_id=?", pairs)
