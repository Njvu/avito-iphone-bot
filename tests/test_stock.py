import sqlite3
from datetime import datetime, timedelta

from bot.stock import Stock

NOW = datetime(2026, 11, 10, 12, 0)


def make():
    return Stock(sqlite3.connect(":memory:"))


def test_summary_counts_only_held_goods_and_days():
    s = make()
    s.add(1, "A", 10000, NOW - timedelta(days=10), extra_cost=500)
    b = s.add(1, "B", 20000, NOW - timedelta(days=2), status="repair")
    sold = s.add(1, "C", 5000, NOW)
    s.sell(1, sold, 7000, NOW)
    r = s.summary(1, NOW, lambda item: 30000 if item["title"] == "A" else None)
    assert r["money"] == 30500 and r["count"] == 2 and r["avg_days"] == 6 and r["market_value"] == 30000 and r["market_count"] == 1
    assert r["counts"] == {"stock": 1, "transit": 0, "repair": 1, "sold": 1, "all": 3} and b


def test_deals_by_period_with_profit_and_roi():
    s = make()
    old = s.add(1, "old", 10000, NOW - timedelta(days=60))
    s.sell(1, old, 20000, NOW - timedelta(days=40))
    new = s.add(1, "new", 10000, NOW - timedelta(days=4), extra_cost=1000)
    s.sell(1, new, 16500, NOW - timedelta(days=1))
    month = s.deals(1, "month", NOW)
    assert month["profit"] == 5500 and month["count"] == 1 and month["avg_days"] == 3 and month["roi"] == 50 and month["turnover"] == 16500
    assert s.deals(1, "all", NOW)["profit"] == 15500 and s.deals(2, "all", NOW)["count"] == 0
    assert s.deals(1, "week", NOW)["chart"][0]["profit"] == 5500


def test_all_time_chart_is_monthly_and_losses_stay_negative():
    s = make()
    for days, price in ((70, 12000), (65, 11000), (3, 7000)):
        item = s.add(1, f"t{days}", 10000, NOW - timedelta(days=days + 5))
        s.sell(1, item, price, NOW - timedelta(days=days))
    every = s.deals(1, "all", NOW)
    assert every["step"] == "month" and every["chart"] == [{"day": "2026-09", "profit": 3000}, {"day": "2026-11", "profit": -3000}]
    assert every["profit"] == 0 and every["count"] == 3 and every["roi"] == 0
    week = s.deals(1, "week", NOW)
    assert week["step"] == "day" and week["chart"] == [{"day": "2026-11-07", "profit": -3000}]
    assert week["profit"] == -3000 and week["avg_profit"] == -3000 and week["roi"] == -30 and week["items"][0]["profit"] == -3000


def test_sale_price_can_be_fixed_without_moving_the_sale_date():
    s = make()
    sold, held = s.add(1, "A", 1000, NOW - timedelta(days=30)), s.add(1, "B", 1000, NOW)
    s.sell(1, sold, 2000, NOW - timedelta(days=20))
    before = s.get(1, sold)["sold_at"]
    assert s.update(1, sold, sold_price=2500) and s.update(1, held, sold_price=9000, note="x")
    fixed, kept = s.get(1, sold), s.get(1, held)
    assert fixed["sold_price"] == 2500 and fixed["sold_at"] == before and fixed["status"] == "sold"
    assert kept["sold_price"] is None and kept["sold_at"] is None and kept["note"] == "x" and kept["status"] == "stock"
    assert s.deals(1, "all", NOW)["profit"] == 1500 and s.deals(1, "all", NOW)["chart"] == [{"day": before[:7], "profit": 1500}]
    assert not s.update(2, sold, sold_price=1) and s.get(1, sold)["sold_price"] == 2500 and s.get(2, sold) is None


def test_imei_holder_ignores_sold_items_and_other_people():
    s = make()
    first = s.add(1, "Первый", 1000, NOW, imei="350766430875825")
    s.add(2, "Чужой", 1000, NOW, imei="490154203237518")
    assert s.holder(1, "350766430875825") == "Первый" and s.holder(1, "350766430875825", first) is None
    assert s.holder(1, "490154203237518") is None and s.holder(2, "350766430875825") is None and s.holder(1, "") is None
    s.sell(1, first, 2000, NOW)
    assert s.holder(1, "350766430875825") is None


def test_empty_period_has_no_division_errors_and_unsell_returns_item():
    s = make()
    item = s.add(1, "A", 1000, NOW)
    assert s.deals(1, "month", NOW)["avg_profit"] is None and s.deals(1, "month", NOW)["roi"] is None
    s.sell(1, item, 2000, NOW)
    s.unsell(1, item)
    assert s.items(1)[0]["status"] == "stock" and s.items(1)[0]["sold_price"] is None


def test_sim_type_and_condition_are_kept_and_old_tables_get_the_columns():
    s = make()
    item = s.add(1, "A", 10000, NOW, model="13", storage_gb=128, sim="esim", grade="good")
    assert s.items(1)[0]["sim"] == "esim" and s.items(1)[0]["grade"] == "good"
    assert s.update(1, item, sim="dual", grade="excellent") and s.items(1)[0]["sim"] == "dual" and s.items(1)[0]["grade"] == "excellent"
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE stock_items (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT, model TEXT DEFAULT '', "
               "storage_gb INTEGER DEFAULT 0, buy_price INTEGER, extra_cost INTEGER DEFAULT 0, status TEXT DEFAULT 'stock', "
               "bought_at TEXT, sold_price INTEGER, sold_at TEXT, note TEXT DEFAULT '')")
    db.execute("INSERT INTO stock_items(user_id, title, buy_price, bought_at) VALUES(1, 'old', 5000, '2026-11-01T10:00:00')")
    old = Stock(db)
    assert old.items(1)[0]["sim"] == "" and old.items(1)[0]["grade"] == "" and old.add(1, "new", 1, NOW, sim="sim_esim", grade="fair")


def test_repairs_add_up_into_costs_and_old_costs_become_a_repair():
    s = make()
    item = s.add(1, "A", 10000, NOW, imei="350766430875825")
    assert s.add_repair(1, item, 700, "Экран", NOW) and s.add_repair(1, item, 300, "", NOW)
    assert not s.add_repair(2, item, 100, "чужой", NOW)
    got = s.items(1)[0]
    assert got["extra_cost"] == 1000 and got["imei"] == "350766430875825" and [r["amount"] for r in got["repairs"]] == [700, 300]
    assert s.summary(1, NOW)["money"] == 11000
    assert not s.delete_repair(2, item, got["repairs"][0]["id"])
    assert s.delete_repair(1, item, got["repairs"][0]["id"]) and s.items(1)[0]["extra_cost"] == 300
    assert s.delete(1, item) and s.db.execute("SELECT COUNT(*) FROM stock_repairs").fetchone()[0] == 0
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE stock_items (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT, model TEXT DEFAULT '', "
               "storage_gb INTEGER DEFAULT 0, buy_price INTEGER, extra_cost INTEGER DEFAULT 0, status TEXT DEFAULT 'stock', "
               "bought_at TEXT, sold_price INTEGER, sold_at TEXT, note TEXT DEFAULT '')")
    db.execute("INSERT INTO stock_items(user_id, title, buy_price, extra_cost, bought_at) VALUES(1, 'old', 5000, 800, '2026-11-01T10:00:00')")
    old = Stock(db)
    Stock(db)
    assert [(r["amount"], r["comment"]) for r in old.items(1)[0]["repairs"]] == [(800, "Расходы")] and old.items(1)[0]["extra_cost"] == 800


def test_editing_a_sold_item_keeps_it_sold():
    s = make()
    sold, held = s.add(1, "A", 1000, NOW), s.add(1, "B", 1000, NOW)
    s.sell(1, sold, 2000, NOW)
    assert s.update(1, sold, title="A2", status="stock") and s.update(1, held, status="repair")
    items = {item["id"]: item for item in s.items(1)}
    assert items[sold]["status"] == "sold" and items[sold]["title"] == "A2" and items[sold]["sold_price"] == 2000
    assert items[held]["status"] == "repair" and s.deals(1, "all", NOW)["count"] == 1
