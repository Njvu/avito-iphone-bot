import sqlite3
from datetime import date, datetime, timedelta

STATUSES = {"stock": "В наличии", "transit": "В пути", "repair": "Ремонт", "sold": "Продан"}
PERIODS = {"week": 7, "month": 30, "all": None}
SIMS = {"sim": "SIM", "sim_esim": "SIM + eSIM", "esim": "eSIM", "dual": "2 SIM"}
GRADES = {"fair": "Удовлетворительное", "good": "Хорошее", "excellent": "Отличное"}
COLUMNS = ("id", "title", "model", "storage_gb", "sim", "grade", "imei", "buy_price", "extra_cost", "status", "bought_at", "sold_price", "sold_at", "note")
SCHEMA = """
CREATE TABLE IF NOT EXISTS stock_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT, model TEXT DEFAULT '', storage_gb INTEGER DEFAULT 0,
    buy_price INTEGER, extra_cost INTEGER DEFAULT 0, status TEXT DEFAULT 'stock', bought_at TEXT, sold_price INTEGER,
    sold_at TEXT, note TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_stock_user ON stock_items(user_id, status);
CREATE TABLE IF NOT EXISTS stock_repairs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER, user_id INTEGER, amount INTEGER, comment TEXT DEFAULT '', created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_stock_repairs_item ON stock_repairs(item_id);
"""
MAX_REPAIRS = 50


def days_between(start: str, end: str) -> int:
    return max(0, (date.fromisoformat(end[:10]) - date.fromisoformat(start[:10])).days)


class Stock:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.db.executescript(SCHEMA)
        present = {row[1] for row in self.db.execute("PRAGMA table_info(stock_items)")}
        for column in ("sim", "grade", "imei"):
            if column not in present:
                self.db.execute(f"ALTER TABLE stock_items ADD COLUMN {column} TEXT DEFAULT ''")
        self.db.execute("INSERT INTO stock_repairs(item_id, user_id, amount, comment, created_at) "
                        "SELECT id, user_id, extra_cost, 'Расходы', bought_at FROM stock_items "
                        "WHERE extra_cost>0 AND id NOT IN (SELECT item_id FROM stock_repairs)")
        self.db.commit()

    def items(self, uid: int) -> list[dict]:
        rows = self.db.execute(f"SELECT {', '.join(COLUMNS)} FROM stock_items WHERE user_id=? ORDER BY bought_at DESC, id DESC", (uid,))
        items = [dict(zip(COLUMNS, row), repairs=[]) for row in rows]
        by_id = {item["id"]: item for item in items}
        for rid, item_id, amount, comment, at in self.db.execute(
                "SELECT id, item_id, amount, comment, created_at FROM stock_repairs WHERE user_id=? ORDER BY id", (uid,)):
            if item_id in by_id:
                by_id[item_id]["repairs"].append({"id": rid, "amount": amount, "comment": comment, "at": at})
        return items

    def _owned(self, uid: int, item_id: int) -> bool:
        return bool(self.db.execute("SELECT 1 FROM stock_items WHERE id=? AND user_id=?", (item_id, uid)).fetchone())

    def get(self, uid: int, item_id: int) -> dict | None:
        row = self.db.execute(f"SELECT {', '.join(COLUMNS)} FROM stock_items WHERE id=? AND user_id=?", (item_id, uid)).fetchone()
        return dict(zip(COLUMNS, row)) if row else None

    def holder(self, uid: int, imei: str, except_id: int = 0) -> str | None:
        if not imei:
            return None
        row = self.db.execute("SELECT title FROM stock_items WHERE user_id=? AND imei=? AND status!='sold' AND id!=? ORDER BY id LIMIT 1",
                              (uid, imei, except_id)).fetchone()
        return row[0] if row else None

    def _recount(self, item_id: int) -> None:
        self.db.execute("UPDATE stock_items SET extra_cost=(SELECT COALESCE(SUM(amount), 0) FROM stock_repairs WHERE item_id=?) "
                        "WHERE id=?", (item_id, item_id))

    def add_repair(self, uid: int, item_id: int, amount: int, comment: str, now: datetime) -> bool:
        if not self._owned(uid, item_id):
            return False
        if self.db.execute("SELECT COUNT(*) FROM stock_repairs WHERE item_id=?", (item_id,)).fetchone()[0] >= MAX_REPAIRS:
            raise ValueError(f"У товара уже {MAX_REPAIRS} записей ремонта")
        with self.db:
            self.db.execute("INSERT INTO stock_repairs(item_id, user_id, amount, comment, created_at) VALUES(?,?,?,?,?)",
                            (item_id, uid, amount, comment, now.isoformat(timespec="seconds")))
            self._recount(item_id)
        return True

    def delete_repair(self, uid: int, item_id: int, repair_id: int) -> bool:
        with self.db:
            done = self.db.execute("DELETE FROM stock_repairs WHERE id=? AND item_id=? AND user_id=?",
                                   (repair_id, item_id, uid)).rowcount
            if done:
                self._recount(item_id)
        return bool(done)

    def add(self, uid: int, title: str, buy_price: int, now: datetime, model: str = "", storage_gb: int = 0, extra_cost: int = 0,
            status: str = "stock", note: str = "", sim: str = "", grade: str = "", imei: str = "") -> int:
        with self.db:
            item_id = self.db.execute("INSERT INTO stock_items(user_id, title, model, storage_gb, sim, grade, imei, buy_price, status, "
                                      "bought_at, note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                      (uid, title, model, storage_gb, sim, grade, imei, buy_price, status,
                                       now.isoformat(timespec="seconds"), note)).lastrowid
            if extra_cost:
                self.db.execute("INSERT INTO stock_repairs(item_id, user_id, amount, comment, created_at) VALUES(?,?,?,?,?)",
                                (item_id, uid, extra_cost, "Расходы", now.isoformat(timespec="seconds")))
                self._recount(item_id)
        return item_id

    def update(self, uid: int, item_id: int, **fields) -> bool:
        allowed = {k: v for k, v in fields.items()
                   if k in ("title", "model", "storage_gb", "sim", "grade", "imei", "buy_price", "status", "note", "sold_price")}
        if not allowed:
            return False
        guarded = {"status": "status=CASE WHEN status='sold' THEN status ELSE ? END",
                   "sold_price": "sold_price=CASE WHEN status='sold' THEN ? ELSE sold_price END"}
        sets = ", ".join(guarded.get(k, f"{k}=?") for k in allowed)
        with self.db:
            return bool(self.db.execute(f"UPDATE stock_items SET {sets} WHERE id=? AND user_id=?", (*allowed.values(), item_id, uid)).rowcount)

    def sell(self, uid: int, item_id: int, price: int, now: datetime) -> bool:
        with self.db:
            return bool(self.db.execute("UPDATE stock_items SET status='sold', sold_price=?, sold_at=? WHERE id=? AND user_id=?",
                                        (price, now.isoformat(timespec="seconds"), item_id, uid)).rowcount)

    def unsell(self, uid: int, item_id: int) -> bool:
        with self.db:
            return bool(self.db.execute("UPDATE stock_items SET status='stock', sold_price=NULL, sold_at=NULL WHERE id=? AND user_id=?",
                                        (item_id, uid)).rowcount)

    def delete(self, uid: int, item_id: int) -> bool:
        with self.db:
            done = self.db.execute("DELETE FROM stock_items WHERE id=? AND user_id=?", (item_id, uid)).rowcount
            if done:
                self.db.execute("DELETE FROM stock_repairs WHERE item_id=?", (item_id,))
        return bool(done)

    def summary(self, uid: int, now: datetime, market=lambda item: None) -> dict:
        items = self.items(uid)
        held = [i for i in items if i["status"] != "sold"]
        values = [market(i) for i in held]
        today = now.isoformat(timespec="seconds")
        counts = {key: sum(i["status"] == key for i in items) for key in STATUSES}
        return {"money": sum(i["buy_price"] + i["extra_cost"] for i in held), "count": len(held),
                "market_value": sum(v for v in values if v) if any(values) else None, "market_count": sum(1 for v in values if v),
                "avg_days": round(sum(days_between(i["bought_at"], today) for i in held) / len(held)) if held else 0,
                "counts": {**counts, "all": len(items)}}

    def deals(self, uid: int, period: str, now: datetime) -> dict:
        days = PERIODS[period]
        edge = (now - timedelta(days=days)).isoformat(timespec="seconds") if days else ""
        sold = [i for i in self.items(uid) if i["status"] == "sold" and i["sold_at"] and i["sold_at"] >= edge]
        spent = sum(i["buy_price"] + i["extra_cost"] for i in sold)
        turnover = sum(i["sold_price"] for i in sold)
        profit = turnover - spent
        count = len(sold)
        step = "month" if period == "all" else "day"
        buckets: dict[str, int] = {}
        for item in sorted(sold, key=lambda i: i["sold_at"]):
            key = item["sold_at"][:7] if step == "month" else item["sold_at"][:10]
            buckets[key] = buckets.get(key, 0) + item["sold_price"] - item["buy_price"] - item["extra_cost"]
        return {"profit": profit, "count": count, "turnover": turnover, "avg_profit": round(profit / count) if count else None,
                "avg_days": round(sum(days_between(i["bought_at"], i["sold_at"]) for i in sold) / count) if count else None,
                "roi": round(profit * 100 / spent) if spent else None, "chart": [{"day": k, "profit": v} for k, v in buckets.items()],
                "step": step,
                "items": [{**i, "profit": i["sold_price"] - i["buy_price"] - i["extra_cost"]}
                          for i in sorted(sold, key=lambda i: i["sold_at"], reverse=True)]}
