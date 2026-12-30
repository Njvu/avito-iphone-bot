import json
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from bot import revenue
from bot.billing import Billing, stamp

AMOUNT, PERCENT = "amount", "percent"
KINDS = {AMOUNT: "сумма", PERCENT: "процент"}
INCOME_TITLE = "Доход за месяц"
LOG_SHOWN = 60
SCHEMA = """
CREATE TABLE IF NOT EXISTS partner_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT, partner_id INTEGER NOT NULL, created_at TEXT NOT NULL, actor INTEGER, rule TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_partner_rules ON partner_rules(partner_id, created_at);
CREATE TABLE IF NOT EXISTS partner_pauses (
    id INTEGER PRIMARY KEY AUTOINCREMENT, partner_id INTEGER NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
    started_by INTEGER, ended_by INTEGER);
CREATE TABLE IF NOT EXISTS partner_months (
    id INTEGER PRIMARY KEY AUTOINCREMENT, partner_id INTEGER NOT NULL, month TEXT NOT NULL, version INTEGER NOT NULL,
    rule TEXT NOT NULL, gross INTEGER NOT NULL, net INTEGER NOT NULL, amount INTEGER NOT NULL, reason TEXT NOT NULL,
    actor INTEGER, created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, UNIQUE(partner_id, month, version));
CREATE TABLE IF NOT EXISTS partner_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT, partner_id INTEGER NOT NULL, kind TEXT NOT NULL, month TEXT NOT NULL,
    amount INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, actor INTEGER,
    voided_at TEXT, voided_by INTEGER);
CREATE TABLE IF NOT EXISTS partner_settings (
    partner_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(partner_id, key));
CREATE TABLE IF NOT EXISTS partner_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, partner_id INTEGER NOT NULL, at TEXT NOT NULL, actor INTEGER, action TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}');
"""


def month_of(moment: datetime) -> str:
    return moment.strftime("%Y-%m")


def shift(key: str, months: int) -> str:
    year, month = map(int, key.split("-"))
    index = year * 12 + month - 1 + months
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def half_up(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def step(value: int, entry: dict) -> int:
    if entry["kind"] == PERCENT:
        return value + half_up(Decimal(value) * entry["amount"] / 10000)
    return value + entry["amount"]


def adjusted(base: int, entries: list[dict]) -> tuple[int, list[dict]]:
    value, steps = base, []
    for entry in entries:
        after = step(value, entry)
        steps.append({**entry, "before": value, "after": after})
        value = after
    return max(0, value), steps


def spread(days: dict[str, int], keys: list[str], base: int, total: int) -> list[tuple[str, int]]:
    if not keys:
        return []
    if base > 0:
        shares = [half_up(Decimal(days.get(key, 0)) * total / base) for key in keys]
        largest = max(range(len(keys)), key=lambda index: (days.get(keys[index], 0), index))
        shares[largest] += total - sum(shares)
        return list(zip(keys, shares))
    part, rest = divmod(total, len(keys))
    return [(key, part + (1 if index >= len(keys) - rest else 0)) for index, key in enumerate(keys)]


def day_keys(month: str, until: datetime) -> list[str]:
    day = datetime.fromisoformat(f"{month}-01T00:00:00")
    result = []
    while day < until and month_of(day) == month:
        result.append(day.date().isoformat())
        day += timedelta(days=1)
    return result


class Partners:
    def __init__(self, billing: Billing):
        self.billing, self.db = billing, billing.db
        self.db.executescript(SCHEMA)

    def log(self, pid: int, actor: int | None, action: str, details: dict, now: datetime) -> None:
        self.db.execute("INSERT INTO partner_log(partner_id, at, actor, action, details) VALUES(?,?,?,?,?)",
                        (pid, stamp(now), actor, action, json.dumps(details, ensure_ascii=False, sort_keys=True)))

    def history(self, pid: int, limit: int = LOG_SHOWN) -> list[dict]:
        rows = self.db.execute("SELECT at, actor, action, details FROM partner_log WHERE partner_id=? ORDER BY id DESC LIMIT ?", (pid, limit))
        return [{"at": at, "actor": actor, "action": action, "details": json.loads(details)} for at, actor, action, details in rows]

    def setting(self, pid: int, key: str, default):
        row = self.db.execute("SELECT value FROM partner_settings WHERE partner_id=? AND key=?", (pid, key)).fetchone()
        return json.loads(row[0]) if row else default

    def hidden(self, pid: int) -> list[str]:
        return list(self.setting(pid, "hidden", []))

    def set_hidden(self, pid: int, keys: list[str], actor: int, now: datetime) -> None:
        before = self.hidden(pid)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO partner_settings VALUES(?,?,?)", (pid, "hidden", json.dumps(keys)))
            self.log(pid, actor, "layout", {"before": before, "after": keys}, now)

    def entries(self, pid: int) -> list[dict]:
        rows = self.db.execute("SELECT id, kind, month, amount, note, created_at, actor, voided_at, voided_by FROM partner_entries "
                               "WHERE partner_id=? AND kind IN (?, ?) ORDER BY created_at, id", (pid, AMOUNT, PERCENT))
        return [dict(zip(("id", "kind", "month", "amount", "note", "created_at", "actor", "voided_at", "voided_by"), row)) for row in rows]

    def add_entry(self, pid: int, kind: str, month: str, amount: int, note: str, actor: int, now: datetime) -> int:
        with self.db:
            cursor = self.db.execute("INSERT INTO partner_entries(partner_id, kind, month, amount, note, created_at, actor) VALUES(?,?,?,?,?,?,?)",
                                     (pid, kind, month, amount, note, stamp(now), actor))
            self.log(pid, actor, "entry", {"id": cursor.lastrowid, "kind": kind, "month": month, "amount": amount, "note": note}, now)
        return cursor.lastrowid

    def void_entry(self, pid: int, entry: int, actor: int, now: datetime) -> bool:
        with self.db:
            done = self.db.execute("UPDATE partner_entries SET voided_at=?, voided_by=? WHERE partner_id=? AND id=? AND voided_at IS NULL "
                                   "AND kind IN (?, ?)", (stamp(now), actor, pid, entry, AMOUNT, PERCENT)).rowcount
            if done:
                self.log(pid, actor, "void", {"id": entry}, now)
        return bool(done)

    def income_by_day(self, until: datetime) -> dict[str, dict]:
        b, edge, found = self.billing, stamp(until), {}
        for item in revenue.entries(b.revenue_rows(), b.setting("fee_pct"), b.setting("tax_pct")):
            if item["paid_at"] >= edge:
                continue
            month = found.setdefault(item["paid_at"][:7], {"net": 0, "gross": 0, "count": 0, "days": {}})
            month["net"] += item["net"]
            month["gross"] += item["gross"]
            month["count"] += 1
            day = item["paid_at"][:10]
            month["days"][day] = month["days"].get(day, 0) + item["net"]
        return found

    def ledger(self, pid: int, now: datetime, until: datetime) -> dict:
        current, income = month_of(now), self.income_by_day(until)
        active: dict[str, list[dict]] = {}
        for entry in self.entries(pid):
            if not entry["voided_at"]:
                active.setdefault(entry["month"], []).append(entry)
        months = []
        for key in sorted(set(income) | set(active) | {current}, reverse=True):
            if key > current:
                continue
            month = income.get(key, {"net": 0, "gross": 0, "count": 0, "days": {}})
            total, steps = adjusted(month["net"], active.get(key, []))
            months.append({"month": key, "title": revenue.month_title(key), "current": key == current, "net": month["net"],
                           "gross": month["gross"], "count": month["count"], "days": month["days"], "total": total, "steps": steps})
        return {"current": current, "months": months, "until": until}

    def income(self, pid: int, now: datetime) -> dict:
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        data = self.ledger(pid, now, day)
        current = data["months"][0]
        days = spread(current["days"], day_keys(current["month"], day), current["net"], current["total"])
        return {"title": INCOME_TITLE, "month": current["month"], "month_title": current["title"], "amount": revenue.rub(current["total"]),
                "as_of": (day - timedelta(days=1)).date().isoformat(),
                "days": [{"day": key, "amount": revenue.rub(value)} for key, value in days]}
