import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

PLANS = {"day": ("1 день", 1), "week": ("1 неделя", 7), "month": ("1 месяц", 30)}
PLAN_TITLE = "Поиск объявлений"
PLAN_TITLES = {**{code: title for code, (title, _) in PLANS.items()}, "two": "2 месяца"}
START_PRICES = {"day": 49, "week": 159, "month": 299}
PRICES_KEY, PRICES_VERSION = "prices_version", "1"
REFERRAL_DAYS = 3
REWARD_TAKEN = 2
RECEIPT_SNO = ("usn_income", "usn_income_outcome", "esn", "patent")
REFERRAL_MIN_PLAN_DAYS = 7
ADMIN_GRANT_DAYS = 30
ADMIN_GRANT_WINDOW = timedelta(days=30)
PROMO_LEN = 30
PROMO_MIN = 6
NEW_PROMO = re.compile(rf"[A-Za-z0-9_-]{{{PROMO_MIN},{PROMO_LEN}}}")
PENDING = "pending"
HELD = f"{PENDING}%"
PROMO_HOLD = timedelta(minutes=30)
PROMO_HOLD_MAX = timedelta(hours=1)
EXPIRY_WINDOW = timedelta(days=7)
REFERRAL_ACTION = re.compile(r"друг: \+(\d+) дн")
REMINDERS = (("hour", timedelta(hours=1)), ("day", timedelta(days=1)), ("3days", timedelta(days=3)))
END_NOTICE = "end"
ENDED = "SELECT user_id, ends_at FROM subscriptions WHERE ends_at<=? AND ends_at>? AND ends_at>started_at"
TRIAL, PAID, MANUAL = "trial", "paid", "manual"
SCHEMA = """
CREATE TABLE IF NOT EXISTS subscriptions (
    user_id INTEGER PRIMARY KEY, ends_at TEXT, started_at TEXT, source TEXT, trial_used INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS payments (
    charge_id TEXT PRIMARY KEY, provider_charge_id TEXT, user_id INTEGER, plan TEXT, amount INTEGER, currency TEXT,
    paid_at TEXT, ends_before TEXT, ends_after TEXT);
CREATE TABLE IF NOT EXISTS subscription_log (
    at TEXT, user_id INTEGER, action TEXT, ends_at TEXT, actor INTEGER);
CREATE TABLE IF NOT EXISTS subscription_notices (
    user_id INTEGER, ends_at TEXT, kind TEXT, PRIMARY KEY(user_id, ends_at, kind));
CREATE TABLE IF NOT EXISTS billing_settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS promo_codes (
    code TEXT PRIMARY KEY, percent INTEGER, max_uses INTEGER, uses INTEGER DEFAULT 0, ends_at TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS promo_uses (code TEXT, user_id INTEGER, charge_id TEXT, at TEXT, PRIMARY KEY(code, user_id));
CREATE TABLE IF NOT EXISTS promo_holds (code TEXT, user_id INTEGER, since TEXT, PRIMARY KEY(code, user_id));
CREATE TABLE IF NOT EXISTS referrals (user_id INTEGER PRIMARY KEY, referrer_id INTEGER, joined_at TEXT, rewarded INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_referrals_referrer ON referrals(referrer_id);
CREATE TABLE IF NOT EXISTS admin_grants (user_id INTEGER, actor INTEGER, days INTEGER, at TEXT);
CREATE INDEX IF NOT EXISTS ix_admin_grants_user ON admin_grants(user_id, at);
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY, user_id INTEGER, amount INTEGER, charge_ids TEXT, at TEXT, actor INTEGER, ticket_id INTEGER);
CREATE INDEX IF NOT EXISTS ix_refunds_user ON refunds(user_id);
CREATE TABLE IF NOT EXISTS yookassa_payments (
    id TEXT PRIMARY KEY, user_id INTEGER, plan TEXT, promo TEXT, hold TEXT, amount INTEGER, method TEXT, test INTEGER,
    status TEXT, url TEXT, created_at TEXT, checked_at TEXT, done_at TEXT);
CREATE INDEX IF NOT EXISTS ix_yookassa_payments_user ON yookassa_payments(user_id, created_at);
CREATE INDEX IF NOT EXISTS ix_yookassa_payments_status ON yookassa_payments(status, created_at);
CREATE TABLE IF NOT EXISTS yookassa_refunds (id TEXT PRIMARY KEY, payment_id TEXT, amount INTEGER, at TEXT, actor INTEGER, ticket INTEGER);
"""


class Spent(Exception):
    pass


def migrate(db: sqlite3.Connection) -> None:
    db.executescript(SCHEMA)
    for table, column, definition in (("payments", "promo", "TEXT DEFAULT ''"), ("payments", "full_amount", "INTEGER"),
                                      ("payments", "percent", "INTEGER DEFAULT 0"), ("payments", "seller", "TEXT DEFAULT ''"),
                                      ("payments", "fee_pct", "TEXT DEFAULT ''"), ("payments", "tax_pct", "TEXT DEFAULT ''"),
                                      ("payments", "test", "INTEGER DEFAULT 0"), ("promo_codes", "days", "INTEGER DEFAULT 0"),
                                      ("yookassa_refunds", "status", "TEXT DEFAULT 'succeeded'"), ("yookassa_refunds", "checked_at", "TEXT")):
        if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    if db.execute("SELECT value FROM billing_settings WHERE key=?", (PRICES_KEY,)).fetchone() is None:
        db.execute("DELETE FROM billing_settings WHERE substr(key, 1, 6)='price_'")
        db.executemany("INSERT INTO billing_settings VALUES(?,?)", [(f"price_{plan}", str(rub)) for plan, rub in START_PRICES.items()])
        db.execute("INSERT INTO billing_settings VALUES(?,?)", (PRICES_KEY, PRICES_VERSION))
    db.commit()


def plan_title(code) -> str:
    return PLAN_TITLES.get(code, code or "")


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def discounted(price: int, percent: int) -> int:
    return max(1, round(price * (100 - percent) / 100))


def clean_promo(code) -> str:
    return "".join(str(code or "").split()).upper()[:PROMO_LEN]


def hold_mark(hold: str) -> str:
    return f"{PENDING}:{hold}" if hold else PENDING


def held(charge_id) -> bool:
    return str(charge_id or "").startswith(PENDING)


@dataclass(frozen=True)
class Subscription:
    ends_at: datetime
    started_at: datetime
    source: str
    trial_used: bool

    def active(self, now: datetime) -> bool:
        return self.ends_at > now

    @property
    def placeholder(self) -> bool:
        return self.source == MANUAL and self.ends_at <= self.started_at


class Billing:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        migrate(db)

    def setting(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM billing_settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO billing_settings VALUES(?,?)", (key, str(value)))

    def base_price(self, plan: str) -> int | None:
        raw = self.setting(f"price_{plan}") if plan in PLANS else None
        return int(raw) if raw else None

    def sale_until(self) -> datetime | None:
        raw = self.setting("sale_until")
        return datetime.fromisoformat(raw) if raw else None

    def set_sale_until(self, moment: datetime | None) -> None:
        if moment is None:
            with self.db:
                self.db.execute("DELETE FROM billing_settings WHERE key='sale_until'")
        else:
            self.set_setting("sale_until", moment.isoformat(timespec="seconds"))

    def sale_active(self, now: datetime | None = None) -> bool:
        until = self.sale_until()
        return until is None or (now or datetime.now()) < until

    def _old_raw(self, plan: str) -> int | None:
        raw = self.setting(f"old_price_{plan}") if plan in PLANS else None
        price = self.base_price(plan)
        return int(raw) if raw and price and int(raw) > price else None

    def price(self, plan: str, now: datetime | None = None) -> int | None:
        base = self.base_price(plan)
        old = self._old_raw(plan)
        return old if old and not self.sale_active(now) else base

    def sale_label_until(self, now: datetime | None = None) -> str | None:
        until = self.sale_until()
        if not until or not self.sale_active(now) or not any(self._old_raw(plan) for plan in PLANS):
            return None
        return until.isoformat(timespec="seconds")

    def set_price(self, plan: str, rub: int) -> None:
        self.set_setting(f"price_{plan}", rub)

    def old_price(self, plan: str, now: datetime | None = None) -> int | None:
        return self._old_raw(plan) if self.sale_active(now) else None

    def set_old_price(self, plan: str, rub: int | None) -> None:
        if plan not in PLANS:
            return
        if rub is None:
            with self.db:
                self.db.execute("DELETE FROM billing_settings WHERE key=?", (f"old_price_{plan}",))
        else:
            self.set_setting(f"old_price_{plan}", rub)

    def trial_hours(self) -> int:
        return int(self.setting("trial_hours") or 0)

    def set_trial_hours(self, hours: int) -> None:
        self.set_setting("trial_hours", hours)

    def sales_open(self) -> bool:
        return self.setting("sales_open") == "1"

    def set_sales_open(self, is_open: bool) -> None:
        self.set_setting("sales_open", int(is_open))

    def get(self, uid: int) -> Subscription | None:
        row = self.db.execute("SELECT ends_at, started_at, source, trial_used FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
        if not row:
            return None
        return Subscription(datetime.fromisoformat(row[0]), datetime.fromisoformat(row[1]), row[2], bool(row[3]))

    def active_ids(self, now: datetime) -> set[int]:
        return {r[0] for r in self.db.execute("SELECT user_id FROM subscriptions WHERE ends_at>?", (stamp(now),))}

    def trial_ids(self, now: datetime) -> set[int]:
        return {r[0] for r in self.db.execute("SELECT user_id FROM subscriptions WHERE ends_at>? AND source=?",
                                              (stamp(now), TRIAL))}

    def forgotten(self, uid: int) -> bool:
        try:
            return self.db.execute("SELECT 1 FROM forgotten WHERE user_id=?", (uid,)).fetchone() is not None
        except sqlite3.Error:
            return False

    def trial_available(self, uid: int) -> bool:
        return self.trial_hours() > 0 and self.get(uid) is None and not self.forgotten(uid)

    def _save(self, uid: int, ends: datetime, source: str, now: datetime, action: str, actor: int) -> None:
        self.db.execute("INSERT INTO subscriptions(user_id, ends_at, started_at, source) VALUES(?,?,?,?) "
                        "ON CONFLICT(user_id) DO UPDATE SET ends_at=excluded.ends_at, started_at=excluded.started_at, source=excluded.source",
                        (uid, stamp(ends), stamp(now), source))
        self.db.execute("INSERT INTO subscription_log VALUES(?,?,?,?,?)", (stamp(now), uid, action, stamp(ends), actor))

    def _base(self, uid: int, now: datetime) -> datetime:
        current = self.get(uid)
        return max(now, current.ends_at) if current else now

    def start_trial(self, uid: int, now: datetime) -> datetime | None:
        hours = self.trial_hours()
        if hours <= 0 or self.forgotten(uid):
            return None
        ends = now + timedelta(hours=hours)
        with self.db:
            taken = self.db.execute("INSERT OR IGNORE INTO subscriptions(user_id, ends_at, started_at, source, trial_used) "
                                    "VALUES(?,?,?,?,1)", (uid, stamp(ends), stamp(now), TRIAL)).rowcount
            if not taken:
                return None
            self.db.execute("INSERT INTO subscription_log VALUES(?,?,?,?,?)", (stamp(now), uid, TRIAL, stamp(ends), uid))
        return ends

    def pay(self, charge_id: str, provider_charge_id: str, uid: int, plan: str, amount: int, currency: str,
            now: datetime, promo: str = "", full_amount: int | None = None, percent: int = 0, test: bool = False) -> datetime | None:
        days, promo = PLANS[plan][1], clean_promo(promo)
        with self.db:
            before = self._base(uid, now)
            ends = before + timedelta(days=days)
            new = self.db.execute("INSERT OR IGNORE INTO payments(charge_id, provider_charge_id, user_id, plan, amount, currency, "
                                  "paid_at, ends_before, ends_after, promo, full_amount, percent, seller, fee_pct, tax_pct, test) "
                                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (charge_id, provider_charge_id, uid, plan, amount, currency, stamp(now), stamp(before),
                                   stamp(ends), promo, full_amount, percent or 0, self.setting("seller") or "",
                                   self.setting("fee_pct") or "", self.setting("tax_pct") or "", int(test))).rowcount
            if not new:
                return None
            self._save(uid, ends, PAID, now, f"оплата {plan}", uid)
            if (promo and not self.db.execute("UPDATE promo_uses SET charge_id=?, at=? WHERE code=? AND user_id=? AND charge_id LIKE ?",
                                              (charge_id, stamp(now), promo, uid, HELD)).rowcount
                    and self.db.execute("INSERT OR IGNORE INTO promo_uses VALUES(?,?,?,?)", (promo, uid, charge_id, stamp(now))).rowcount):
                self.db.execute("UPDATE promo_codes SET uses=uses+1 WHERE code=? AND (max_uses=0 OR uses<max_uses)", (promo,))
        return ends

    def grant(self, uid: int, days: int, actor: int, now: datetime) -> datetime:
        with self.db:
            ends = self._base(uid, now) + timedelta(days=days)
            self._save(uid, ends, MANUAL, now, f"выдано дней: {days}", actor)
        return ends

    def admin_room(self, uid: int, now: datetime) -> tuple[int, datetime | None]:
        rows = self.db.execute("SELECT at, days FROM admin_grants WHERE user_id=? AND at>? ORDER BY at",
                               (uid, stamp(now - ADMIN_GRANT_WINDOW))).fetchall()
        left = max(0, ADMIN_GRANT_DAYS - sum(days for _, days in rows))
        return left, datetime.fromisoformat(rows[0][0]) + ADMIN_GRANT_WINDOW if rows else None

    def admin_grant(self, uid: int, days: int, actor: int, now: datetime) -> datetime | None:
        with self.db:
            if days > self.admin_room(uid, now)[0]:
                return None
            ends = self._base(uid, now) + timedelta(days=days)
            self._save(uid, ends, MANUAL, now, f"выдано дней: {days}", actor)
            self.db.execute("INSERT INTO admin_grants VALUES(?,?,?,?)", (uid, actor, days, stamp(now)))
        return ends

    def revoke(self, uid: int, actor: int, now: datetime) -> bool:
        current = self.get(uid)
        if not current or not current.active(now):
            return False
        with self.db:
            self._save(uid, now, MANUAL, now, "забрано", actor)
            self.db.execute("INSERT OR IGNORE INTO subscription_notices VALUES(?,?,?)", (uid, stamp(now), END_NOTICE))
        return True

    def refunded_charges(self, uid: int) -> set[str]:
        found: set[str] = set()
        for (raw,) in self.db.execute("SELECT charge_ids FROM refunds WHERE user_id=?", (uid,)):
            found.update(x for x in (raw or "").split(",") if x)
        return found

    def refund_for_ticket(self, number: int) -> dict | None:
        row = self.db.execute("SELECT id, user_id, amount, charge_ids, at, actor FROM refunds WHERE ticket_id=? ORDER BY id LIMIT 1",
                              (number,)).fetchone()
        if not row:
            return None
        return dict(zip(("id", "user_id", "amount", "charge_ids", "at", "actor"), row))

    def refund_rows(self, uid: int) -> list[tuple]:
        return self.db.execute("SELECT charge_id, plan, amount, currency, paid_at, ends_before, ends_after FROM payments "
                               "WHERE user_id=? AND COALESCE(test, 0)=0 AND charge_id NOT LIKE ? ORDER BY paid_at", (uid, HELD)).fetchall()

    def record_refund(self, uid: int, amount: int, charges: list[str], actor: int, now: datetime, ticket: int | None) -> int:
        with self.db:
            refund = self.db.execute("INSERT INTO refunds(user_id, amount, charge_ids, at, actor, ticket_id) VALUES(?,?,?,?,?,?)",
                                     (uid, amount, ",".join(charges), stamp(now), actor, ticket)).lastrowid
            current = self.get(uid)
            if current and current.active(now):
                self._save(uid, now, MANUAL, now, "возврат", actor)
                self.db.execute("INSERT OR IGNORE INTO subscription_notices VALUES(?,?,?)", (uid, stamp(now), END_NOTICE))
            friend = self.db.execute("SELECT referrer_id FROM referrals WHERE user_id=? AND rewarded=1", (uid,)).fetchone()
            if friend:
                self.db.execute("UPDATE referrals SET rewarded=? WHERE user_id=?", (REWARD_TAKEN, uid))
                other = self.get(friend[0])
                if other and other.active(now):
                    self._save(friend[0], max(now, other.ends_at - timedelta(days=REFERRAL_DAYS)), other.source, now,
                               f"возврат друга: −{REFERRAL_DAYS} дн", actor)
        return refund

    def add_promo(self, code: str, percent: int, max_uses: int = 0, ends_at: datetime | None = None, days: int = 0) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO promo_codes(code, percent, max_uses, uses, ends_at, active, days) "
                            "VALUES(?,?,?,COALESCE((SELECT uses FROM promo_codes WHERE code=?),0),?,1,?)",
                            (code.upper(), percent, max_uses, code.upper(), stamp(ends_at) if ends_at else "", days))

    def stop_promo(self, code: str) -> bool:
        with self.db:
            return bool(self.db.execute("UPDATE promo_codes SET active=0 WHERE code=?", (code.upper(),)).rowcount)

    def promos(self) -> list[tuple]:
        return [tuple(r) for r in self.db.execute("SELECT code, percent, max_uses, uses, ends_at, active, days FROM promo_codes ORDER BY code")]

    def promo_percent(self, code: str, uid: int, now: datetime) -> int | None:
        code = clean_promo(code)
        row = self.db.execute("SELECT percent, max_uses, uses, ends_at, active FROM promo_codes WHERE code=?", (code,)).fetchone()
        if not row or not row[0]:
            return None
        used = self.db.execute("SELECT charge_id FROM promo_uses WHERE code=? AND user_id=?", (code, uid)).fetchone()
        if used:
            return row[0] if held(used[0]) else None
        if not row[4] or (row[3] and row[3] <= stamp(now)) or (row[1] and row[2] >= row[1]):
            return None
        return row[0]

    def promo_hold(self, code: str, uid: int) -> str | None:
        row = self.db.execute("SELECT charge_id FROM promo_uses WHERE code=? AND user_id=? AND charge_id LIKE ?",
                              (clean_promo(code), uid, HELD)).fetchone()
        return row[0].partition(":")[2] if row else None

    def promo_pending(self, code: str, uid: int) -> bool:
        return self.promo_hold(code, uid) is not None

    def hold_edge(self, code: str, uid: int, now: datetime) -> str:
        row = self.db.execute("SELECT since FROM promo_holds WHERE code=? AND user_id=?", (code, uid)).fetchone()
        return min(stamp(now), stamp(datetime.fromisoformat(row[0]) + PROMO_HOLD_MAX - PROMO_HOLD)) if row else stamp(now)

    def reserve_promo(self, code: str, uid: int, now: datetime, hold: str = "") -> bool:
        code = clean_promo(code)
        try:
            with self.db:
                if hold and self.db.execute("UPDATE promo_uses SET at=MAX(at, ?) WHERE code=? AND user_id=? AND charge_id=?",
                                            (self.hold_edge(code, uid, now), code, uid, hold_mark(hold))).rowcount:
                    return True
                if not self.db.execute("INSERT OR IGNORE INTO promo_uses VALUES(?,?,?,?)",
                                       (code, uid, hold_mark(hold), stamp(now))).rowcount:
                    return False
                if hold:
                    self.db.execute("INSERT OR REPLACE INTO promo_holds VALUES(?,?,?)", (code, uid, stamp(now)))
                if not self.db.execute("UPDATE promo_codes SET uses=uses+1 WHERE code=? AND active=1 AND percent>0 "
                                       "AND (max_uses=0 OR uses<max_uses)", (code,)).rowcount:
                    raise Spent
        except Spent:
            return False
        return True

    def drop_hold(self, code: str, uid: int, hold: str) -> None:
        code = clean_promo(code)
        with self.db:
            if self.db.execute("DELETE FROM promo_uses WHERE code=? AND user_id=? AND charge_id=?", (code, uid, hold_mark(hold))).rowcount:
                self.db.execute("UPDATE promo_codes SET uses=uses-1 WHERE code=? AND uses>0", (code,))
            self.db.execute("DELETE FROM promo_holds WHERE code=? AND user_id=?", (code, uid))

    def release_promos(self, now: datetime) -> int:
        with self.db:
            rows = self.db.execute("SELECT code, user_id, charge_id FROM promo_uses u WHERE charge_id LIKE ? AND at<? AND NOT EXISTS "
                                   "(SELECT 1 FROM yookassa_payments y WHERE y.user_id=u.user_id AND y.promo=u.code AND y.status=? "
                                   "AND y.hold<>'' AND u.charge_id=?||':'||y.hold)",
                                   (HELD, stamp(now - PROMO_HOLD), PENDING, PENDING)).fetchall()
            for code, uid, mark in rows:
                if self.db.execute("DELETE FROM promo_uses WHERE code=? AND user_id=? AND charge_id=?", (code, uid, mark)).rowcount:
                    self.db.execute("UPDATE promo_codes SET uses=uses-1 WHERE code=? AND uses>0", (code,))
        return len(rows)

    def gift_days(self, code: str, uid: int, now: datetime) -> int | None:
        code = clean_promo(code)
        row = self.db.execute("SELECT days, max_uses, uses, ends_at, active FROM promo_codes WHERE code=?", (code,)).fetchone()
        if not row or not row[0] or not row[4] or (row[1] and row[2] >= row[1]) or (row[3] and row[3] <= stamp(now)):
            return None
        used = self.db.execute("SELECT 1 FROM promo_uses WHERE code=? AND user_id=?", (code, uid)).fetchone()
        return None if used else row[0]

    def redeem(self, code: str, uid: int, now: datetime) -> datetime | None:
        code = clean_promo(code)
        try:
            with self.db:
                row = self.db.execute("SELECT days, max_uses, uses, ends_at, active FROM promo_codes WHERE code=?", (code,)).fetchone()
                if not row or not row[0] or not row[4] or (row[1] and row[2] >= row[1]) or (row[3] and row[3] <= stamp(now)):
                    return None
                if not self.db.execute("INSERT OR IGNORE INTO promo_uses VALUES(?,?,?,?)", (code, uid, "", stamp(now))).rowcount:
                    return None
                if not self.db.execute("UPDATE promo_codes SET uses=uses+1 WHERE code=? AND active=1 AND (max_uses=0 OR uses<max_uses)",
                                       (code,)).rowcount:
                    raise Spent
                current = self.get(uid)
                ends = self._base(uid, now) + timedelta(days=row[0])
                self._save(uid, ends, current.source if current and current.active(now) else MANUAL, now, f"промокод {code}: +{row[0]} дн", uid)
        except Spent:
            return None
        return ends

    def payment_token(self) -> str:
        return self.setting("payment_token") or ""

    def receipt_sno(self) -> str:
        sno = self.setting("receipt_sno") or ""
        return sno if sno in RECEIPT_SNO else ""

    def next_invoice(self) -> int:
        with self.db:
            number = max(int(self.setting("invoice_seq") or 0) + 1, int(time.time()))
            self.db.execute("INSERT OR REPLACE INTO billing_settings VALUES('invoice_seq', ?)", (str(number),))
        return number

    def final_price(self, plan: str, code: str, uid: int, now: datetime) -> int | None:
        price = self.price(plan, now)
        if not price:
            return None
        percent = self.promo_percent(code, uid, now) if code else None
        return discounted(price, percent) if percent else price

    def set_referrer(self, uid: int, referrer: int, now: datetime) -> bool:
        if uid == referrer or self.forgotten(uid):
            return False
        with self.db:
            return bool(self.db.execute("INSERT OR IGNORE INTO referrals VALUES(?,?,?,0)", (uid, referrer, stamp(now))).rowcount)

    def reward_referral(self, uid: int, now: datetime) -> int | None:
        with self.db:
            row = self.db.execute("SELECT referrer_id FROM referrals WHERE user_id=? AND rewarded=0", (uid,)).fetchone()
            if not row:
                return None
            self.db.execute("UPDATE referrals SET rewarded=1 WHERE user_id=?", (uid,))
            for person in (uid, row[0]):
                current = self.get(person)
                ends = self._base(person, now) + timedelta(days=REFERRAL_DAYS)
                self._save(person, ends, current.source if current and current.active(now) else MANUAL, now, f"друг: +{REFERRAL_DAYS} дн",
                           person)
        return row[0]

    def referral_counts(self, uid: int) -> tuple[int, int]:
        row = self.db.execute("SELECT COUNT(*), COALESCE(SUM(rewarded=1),0) FROM referrals WHERE referrer_id=?", (uid,)).fetchone()
        return int(row[0]), int(row[1])

    def revenue_rows(self) -> list[dict]:
        cursor = self.db.execute(
            "SELECT paid_at, user_id, plan, promo, amount, currency, full_amount, percent, seller, fee_pct, tax_pct, charge_id, "
            "provider_charge_id FROM payments WHERE COALESCE(test,0)=0 ORDER BY paid_at")
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor]

    def referral_rows(self) -> list[tuple]:
        return [tuple(r) for r in self.db.execute("SELECT user_id, referrer_id, joined_at, rewarded FROM referrals ORDER BY joined_at")]

    def referral_bonus_days(self) -> int:
        actions = self.db.execute("SELECT action FROM subscription_log WHERE action LIKE 'друг: +%'")
        return sum(int(found.group(1)) for (action,) in actions if (found := REFERRAL_ACTION.fullmatch(action or "")))

    def _claim(self, uid: int, ends_at: str, kind: str) -> bool:
        return bool(self.db.execute("INSERT OR IGNORE INTO subscription_notices VALUES(?,?,?)",
                                    (uid, ends_at, kind)).rowcount)

    def due_reminders(self, now: datetime, free: set[int]) -> list[tuple[int, str, datetime]]:
        due = []
        rows = self.db.execute("SELECT user_id, ends_at, started_at FROM subscriptions WHERE ends_at>?", (stamp(now),)).fetchall()
        with self.db:
            for uid, ends_raw, started_raw in rows:
                if uid in free:
                    continue
                ends = datetime.fromisoformat(ends_raw)
                length = ends - datetime.fromisoformat(started_raw)
                reached = [kind for kind, before in REMINDERS if length > before and ends - now <= before]
                claimed = [kind for kind in reached if self._claim(uid, ends_raw, kind)]
                if claimed and claimed[0] == reached[0]:
                    due.append((uid, reached[0], ends))
        return due

    def take_expired(self, now: datetime, free: set[int]) -> list[int]:
        rows = self.db.execute(ENDED, (stamp(now), stamp(now - EXPIRY_WINDOW))).fetchall()
        with self.db:
            return [uid for uid, ends in rows if uid not in free and self._claim(uid, ends, END_NOTICE)]

    def take_end(self, uid: int, now: datetime) -> bool:
        row = self.db.execute(ENDED + " AND user_id=?", (stamp(now), stamp(now - EXPIRY_WINDOW), uid)).fetchone()
        with self.db:
            return bool(row and self._claim(uid, row[1], END_NOTICE))

    def payments(self, with_test: bool = True) -> list[tuple]:
        return [tuple(r) for r in self.db.execute(
            "SELECT paid_at, user_id, plan, amount, currency, charge_id, provider_charge_id, ends_before, ends_after, promo "
            "FROM payments WHERE ? OR COALESCE(test,0)=0 ORDER BY paid_at", (int(with_test),))]

    def referrers(self) -> dict[int, int]:
        return dict(self.db.execute("SELECT user_id, referrer_id FROM referrals"))

    def promo_users(self) -> dict[int, list[str]]:
        used: dict[int, list[str]] = {}
        for uid, code in self.db.execute("SELECT user_id, code FROM promo_uses WHERE COALESCE(charge_id, '') NOT LIKE ? ORDER BY code", (HELD,)):
            used.setdefault(uid, []).append(code)
        return used

    def log_rows(self) -> list[tuple]:
        return [tuple(r) for r in self.db.execute("SELECT at, user_id, action, ends_at, actor FROM subscription_log ORDER BY at")]

    def subscriptions(self) -> list[tuple]:
        return [tuple(r) for r in self.db.execute(
            "SELECT user_id, source, started_at, ends_at, trial_used FROM subscriptions ORDER BY ends_at")]
