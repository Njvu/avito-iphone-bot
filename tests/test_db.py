from datetime import datetime, timedelta

from bot.db import Store
from bot.models import ALL_MODELS


def test_sent_dup_checked(tmp_path):
    db = Store(tmp_path / "t.sqlite")
    db.mark_sent("1", "13", 128, 20000, "Иван", [(-100, 5)])
    assert db.find_duplicate("Иван", "13", 128, 20000)
    assert db.get_sent("1") == (20000, [(-100, 5)])
    db.mark_checked("2", 15000)
    assert db.was_checked("2", 15000) and not db.was_checked("2", 14000)


def test_save_listing_updates_clean(tmp_path):
    from bot.db import Store
    s = Store(tmp_path / "t.sqlite")
    s.save_listing("1", "u", "13", 128, 30000, "Краснодар", False)
    s.save_listing("1", "u", "13", 128, 29000, "Краснодар", True)


def _run_plans(db, *calls) -> dict[str, str]:
    seen = []
    db.set_trace_callback(seen.append)
    try:
        for call in calls:
            call()
    finally:
        db.set_trace_callback(None)
    return {sql: " | ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql))
            for sql in seen if sql.split()[0] in ("SELECT", "DELETE")}


def _plan_of(plans: dict[str, str], start: str) -> str:
    found = [plan for sql, plan in plans.items() if sql.startswith(start)]
    assert len(found) == 1, (start, list(plans))
    return found[0]


def test_hot_and_status_queries_use_indexes(tmp_path):
    from bot.market import Market
    s = Store(tmp_path / "t.sqlite")
    now = datetime.now()
    plans = _run_plans(s.db, lambda: s.find_duplicate("Иван", "13", 128, 20000), lambda: s.sent_count(24),
                       lambda: s.recent_sent(5), lambda: s.prune(now), lambda: s.save_eval("13", 128, "Хорошее", 0, 0),
                       lambda: Market(s.db, {}, "Краснодар").history("Краснодар", "13", 128, now - timedelta(days=30)))
    duplicate = _plan_of(plans, "SELECT 1 FROM sent WHERE seller=")
    assert "ix_sent_seller" in duplicate and "SCAN sent" not in duplicate
    assert "ix_sent_at" in _plan_of(plans, "SELECT COUNT(*) FROM sent")
    recent = _plan_of(plans, "SELECT s.id")
    assert "ix_sent_at" in recent and "TEMP B-TREE" not in recent
    assert "ix_listing_states_at" in _plan_of(plans, "DELETE FROM listing_states")
    assert "ix_listings_last" in _plan_of(plans, "DELETE FROM listings")
    assert "ix_eval_history_key" in _plan_of(plans, "SELECT day, condition, min, max FROM avito_eval_history")
    assert "ix_eval_history_key" in _plan_of(plans, "SELECT 1 FROM avito_eval_history")


def test_old_database_gains_indexes_and_last_day(tmp_path):
    import sqlite3
    from contextlib import closing
    from bot import db as schema
    old = schema.SCHEMA
    for name in ("ix_listing_states_at", "ix_sent_seller", "ix_sent_at", "ix_eval_history_key"):
        old = "\n".join(line for line in old.split("\n") if name not in line)
    path = tmp_path / "old.sqlite"
    seen = (datetime.now() - timedelta(days=200)).isoformat()
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(old)
        raw.execute("ALTER TABLE listings ADD COLUMN avito_mark TEXT DEFAULT ''")
        raw.execute("INSERT INTO listings(id, url, model, storage_gb, price, region, clean, seller, seen_at) "
                    "VALUES('1', 'u', '13', 128, 30000, 'Краснодар', 1, 's', ?)", (seen,))
        raw.commit()
        assert "last_at" not in {r[1] for r in raw.execute("PRAGMA table_info(listings)")}
    s = Store(path)
    today = datetime.now().date().isoformat()
    assert s._one("SELECT last_at FROM listings WHERE id='1'")[0] == today and s.seen_at("1") == seen
    names = {r[1] for table in ("sent", "listing_states", "avito_eval_history", "listings")
             for r in s.db.execute(f"PRAGMA index_list({table})")}
    assert {"ix_sent_seller", "ix_sent_at", "ix_listing_states_at", "ix_eval_history_key", "ix_listings_last"} <= names
    assert s.prune(datetime.now() + timedelta(days=90)) == 0 and s.listing_info("1")
    assert s.prune(datetime.now() + timedelta(days=91)) == 1 and s.listing_info("1") is None


def test_listing_left_without_last_day_is_filled_on_next_start(tmp_path):
    s = Store(tmp_path / "t.sqlite")
    s.save_listing("1", "u", "13", 128, 30000, "Краснодар", True)
    s.db.execute("UPDATE listings SET last_at=NULL")
    s.db.commit()
    again = Store(tmp_path / "t.sqlite")
    assert again._one("SELECT last_at FROM listings WHERE id='1'")[0] == datetime.now().date().isoformat()


def test_reseen_listing_keeps_first_seen_and_moves_last_day(tmp_path):
    s = Store(tmp_path / "t.sqlite")
    s.save_listing("1", "u", "13", 128, 30000, "Краснодар", True)
    first = (datetime.now() - timedelta(days=200)).isoformat()
    s.db.execute("UPDATE listings SET seen_at=?, last_at=?", (first, first[:10]))
    s.db.commit()
    s.save_listing("1", "u", "13", 128, 29000, "Краснодар", True)
    assert s.seen_at("1") == first
    assert s._one("SELECT last_at FROM listings WHERE id='1'")[0] == datetime.now().date().isoformat()


def test_prune_drops_only_long_unseen_unposted_listings(tmp_path):
    s = Store(tmp_path / "t.sqlite")
    now = datetime.now()
    old = (now - timedelta(days=200)).isoformat()
    for card in ("live", "edge", "gone", "posted"):
        s.save_listing(card, f"https://www.avito.ru/x_{card}", "13", 128, 30000, "Краснодар", True)
        s.mark_checked(card, 30000)
    s.mark_checked("orphan", 30000)
    s.mark_sent("posted", "13", 128, 30000, "s", [(-5, 1)])
    s.db.execute("UPDATE listings SET seen_at=?", (old,))
    s.db.execute("UPDATE checked SET checked_at=?", (old,))
    s.db.execute("UPDATE sent SET sent_at=?", (old,))
    s.db.execute("UPDATE listings SET last_at=? WHERE id='live'", ((now - timedelta(days=1)).date().isoformat(),))
    s.db.execute("UPDATE listings SET last_at=? WHERE id='edge'", ((now - timedelta(days=90)).date().isoformat(),))
    s.db.execute("UPDATE listings SET last_at=? WHERE id IN ('gone', 'posted')", ((now - timedelta(days=91)).date().isoformat(),))
    s.db.execute("INSERT INTO listing_states VALUES('gone', ?, 'x')", ((now - timedelta(days=40)).isoformat(timespec="seconds"),))
    s.db.execute("INSERT INTO listing_states VALUES('live', ?, 'y')", (now.isoformat(timespec="seconds"),))
    s.db.commit()
    assert s.prune(now) == 1
    assert s.listing_info("gone") is None and not s.was_checked("gone", 30000) and not s.was_checked("orphan", 30000)
    assert s.seen_at("live") == old and s.was_checked("live", 30000)
    assert s.seen_at("edge") == old and s.was_checked("edge", 30000)
    assert s.listing_info("posted") and s.was_checked("posted", 30000)
    assert s.get_sent("posted") == (30000, [(-5, 1)])
    assert any(r[5] == "https://www.avito.ru/x_posted" for r in s.recent_sent(5))
    assert s.listing_history("gone") == [] and s.listing_history("live")
    assert s.prune(now) == 0


def test_search_preview_count_uses_an_index_when_no_model_is_chosen(tmp_path):
    from bot.db import Store
    store = Store(tmp_path / "p.sqlite")
    plan = " ".join(str(r[-1]) for r in store.db.execute(
        "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM listings WHERE region IN (?, ?) AND seen_at>=? AND clean=1",
        ("Краснодар", "Ставрополь", "2026-11-01")))
    assert "ix_listings_region_seen" in plan and "SCAN listings" not in plan
