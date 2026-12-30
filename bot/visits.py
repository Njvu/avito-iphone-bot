import sqlite3
from collections.abc import Callable
from datetime import date, timedelta

KINDS = {"start": "/start", "app": "приложение"}
SEEN_KEEP = 50_000


class Visits:
    def __init__(self, db: sqlite3.Connection, today: Callable[[], date] = date.today):
        self.db, self.today, self.seen = db, today, {}
        db.execute("CREATE TABLE IF NOT EXISTS visits (day TEXT NOT NULL, kind TEXT NOT NULL, total INTEGER NOT NULL DEFAULT 0, "
                   "people INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, kind))")
        db.commit()

    def note(self, kind: str, uid: int) -> None:
        if kind not in KINDS:
            raise ValueError(kind)
        day = self.today().isoformat()
        held = self.seen.get(kind)
        if not held or held[0] != day:
            held = self.seen[kind] = (day, set())
        new = uid not in held[1] and len(held[1]) < SEEN_KEEP
        if new:
            held[1].add(uid)
        self.db.execute("INSERT INTO visits (day, kind, total, people) VALUES (?, ?, 1, ?) "
                        "ON CONFLICT(day, kind) DO UPDATE SET total=total+1, people=people+excluded.people",
                        (day, kind, int(new)))
        self.db.commit()

    def day(self, back: int = 0) -> dict[str, tuple[int, int]]:
        day = (self.today() - timedelta(days=back)).isoformat()
        found = {kind: (total, people) for kind, total, people in
                 self.db.execute("SELECT kind, total, people FROM visits WHERE day=?", (day,))}
        return {kind: found.get(kind, (0, 0)) for kind in KINDS}

    def week(self) -> dict[str, int]:
        since = (self.today() - timedelta(days=6)).isoformat()
        found = dict(self.db.execute("SELECT kind, SUM(total) FROM visits WHERE day>=? GROUP BY kind", (since,)).fetchall())
        return {kind: found.get(kind) or 0 for kind in KINDS}

    def line(self) -> str:
        part = lambda counts: " · ".join(f"{KINDS[kind]} {total} (людей {people})" for kind, (total, people) in counts.items())
        week = " · ".join(f"{KINDS[kind]} {total}" for kind, total in self.week().items())
        return f"👣 Заходы сегодня: {part(self.day())}; вчера: {part(self.day(1))}; за 7 дней: {week}"
