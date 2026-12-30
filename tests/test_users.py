import json
import sqlite3
from dataclasses import replace

from bot.matching import Filters
from bot.users import OLD_TTL, RETRACTED, TTL_OFF_KEY, Users


def make_users():
    return Users(sqlite3.connect(":memory:"))


def test_touch_get_and_all_users():
    users = make_users()
    assert users.touch(1, "Алиса", "alice")
    first = users.get(1)
    assert first["name"] == "Алиса"
    joined_at = first["joined_at"]
    assert not users.touch(1, "Алина", "alina")
    second = users.get(1)
    assert second["joined_at"] == joined_at
    assert second["name"] == "Алина"
    assert second["username"] == "alina"
    assert [row["id"] for row in users.all_users()] == [1]


def test_roles_and_testers():
    users = make_users()
    users.set_role(2, "tester")
    row = users.get(2)
    assert row["name"] == ""
    assert row["username"] == ""
    assert users.testers() == [2]
    users.set_role(2, "blocked")
    assert users.testers() == []


def test_filters_and_onboarding():
    users = make_users()
    users.touch(1, "", "")
    filters = Filters(cities=frozenset({"krasnodar"}), models=frozenset({"13"}), price_max=50000)
    users.save_filters(1, filters)
    assert users.filters(1) == filters
    assert users.get(1)["onboarded"] == 1
    users.save_filters(1, filters, False)
    assert users.get(1)["onboarded"] == 0
    users.set_paused(1, True)
    assert users.get(1)["paused"] == 1
    users.set_paused(1, False)
    assert users.get(1)["paused"] == 0


def test_recipients_roles_onboarding_pause_and_blocked_sellers():
    users = make_users()
    for uid in range(1, 6):
        users.touch(uid, str(uid), "")
    users.set_role(1, "tester")
    users.set_role(2, "blocked")
    users.set_role(3, "tester")
    filters = Filters(cities=frozenset({"krasnodar"}))
    users.save_filters(1, filters)
    users.save_filters(2, filters)
    users.save_filters(3, filters)
    users.save_filters(4, filters)
    users.save_filters(5, filters, False)
    users.set_paused(3, True)
    users.block_seller(1, "shop", "Магазин")
    users.block_seller(1, "private", "Частник")
    assert users.recipients(set()) == [(1, filters, frozenset({"shop", "private"}))]
    assert users.recipients({4}) == [(1, filters, frozenset({"shop", "private"})), (4, filters, frozenset())]


def test_blocked_sellers_and_deliveries():
    users = make_users()
    assert users.block_seller(1, "shop", "Первый")
    assert not users.block_seller(1, "shop", "Обновлённый")
    assert users.blocked_sellers(1) == [("shop", "Первый")]
    assert users.unblock_seller(1, "shop")
    assert not users.unblock_seller(1, "shop")
    assert users.blocked_sellers(1) == []
    users.add_delivery("card", 1, 101)
    users.add_delivery("card", 2, 102)
    users.add_delivery("card", 1, 103)
    assert users.deliveries("card") == [(2, 102), (1, 103)]
    users.mark_retracted("card", 2)
    assert users.deliveries("card") == [(2, 102), (1, 103)] and users.live_deliveries("card") == {1: 103}


def test_counts():
    users = make_users()
    for uid in range(1, 5):
        users.touch(uid, "", "")
    users.set_role(1, "tester")
    users.set_role(2, "blocked")
    users.set_role(3, "tester")
    users.set_role(4, "guest")
    users.set_paused(1, True)
    assert users.counts({4}) == {"total": 4, "access": 3, "paid": 0, "trial": 0, "free": 3, "paused": 1, "blocked": 1, "expired": 0}


def test_offers_and_delivery_helpers():
    users = Users(sqlite3.connect(":memory:"))
    assert users.offer_seller("1") is None
    users.remember_offer("1", "https://www.avito.ru/user/a", "Анна", "https://www.avito.ru/krasnodar/x_1")
    users.remember_offer("1", "https://www.avito.ru/user/b", "Борис", "https://www.avito.ru/krasnodar/x_1")
    assert users.offer_seller("1") == ("https://www.avito.ru/user/b", "Борис")
    users.add_delivery("1", 10, 100)
    users.add_delivery("1", 11, 101)
    assert users.delivered("1") == {10, 11}
    users.mark_retracted("1", 10)
    assert users.delivered("1") == {10, 11} and users.delivered("2") == set() and users.live_deliveries("1") == {11: 101}


def test_old_deliveries_get_a_send_time_from_the_offer():
    db = sqlite3.connect(":memory:")
    users = Users(db)
    users.remember_offer("c", "s", "t", "u")
    db.execute("INSERT INTO deliveries(card_id, user_id, message_id) VALUES('c', 1, 5)")
    db.commit()
    Users(db)
    assert db.execute("SELECT sent_at FROM deliveries").fetchone()[0]


def test_live_deliveries_skip_removed_and_seller_kind_is_remembered():
    users = Users(sqlite3.connect(":memory:"))
    users.add_delivery("c", 1, 11)
    users.add_delivery("c", 2, 22)
    users.mark_deleted("c", 2)
    assert users.live_deliveries("c") == {1: 11} and users.delivered("c") == {1, 2}
    users.remember_seller("s", True)
    users.remember_seller("p", False)
    users.remember_seller("", True)
    assert users.seller_is_company("s") and not users.seller_is_company("p") and not users.seller_is_company("")


def test_checks_come_back_when_due():
    users = Users(sqlite3.connect(":memory:"))
    users.save_check("c", "Краснодар", "{}", 2, 100.0)
    assert users.due_checks(99.0) == [] and users.due_checks(100.0) == [("c", "Краснодар", "{}", 2)]
    assert users.check_pending("c") and not users.check_pending("x")
    users.drop_check("c")
    assert users.due_checks(100.0) == [] and not users.check_pending("c")


def test_feed_prices_survive_a_restart_and_old_ones_are_pruned():
    from datetime import datetime, timedelta
    db = sqlite3.connect(":memory:")
    users = Users(db)
    assert users.feed_price("c") is None
    users.note_feed_price("c", 40000)
    users.note_feed_price("c", 39000)
    users.note_feed_price("old", 50000)
    users.note_feed_price("hanging", 45000)
    now = datetime.now()
    for card_id, days in (("old", 31), ("hanging", 29)):
        db.execute("UPDATE feed_prices SET at=? WHERE card_id=?", ((now - timedelta(days=days)).isoformat(timespec="seconds"), card_id))
    db.commit()
    assert Users(db).feed_price("c") == 39000 and Users(db).feed_price("old") == 50000
    users.prune(now)
    assert users.feed_price("c") == 39000 and users.feed_price("old") is None and users.feed_price("hanging") == 45000


def test_saved_publish_time_keeps_the_earliest_survives_a_restart_and_is_pruned():
    from datetime import datetime, timedelta
    db = sqlite3.connect(":memory:")
    users = Users(db)
    assert users.feed_born("c") is None
    for born in (2000.0, 1000.0, 1500.0):
        users.note_feed_born("c", born)
    users.note_feed_born("old", 500.0)
    now = datetime.now()
    db.execute("UPDATE feed_born SET at=? WHERE card_id='old'", ((now - timedelta(days=31)).isoformat(timespec="seconds"),))
    db.commit()
    assert Users(db).feed_born("c") == 1000.0 and Users(db).feed_born("old") == 500.0
    users.prune(now)
    assert users.feed_born("c") == 1000.0 and users.feed_born("old") is None


def test_delivery_times_come_from_sent_at():
    import time
    db = sqlite3.connect(":memory:")
    users = Users(db)
    users.add_delivery("c", 1, 11)
    db.execute("INSERT INTO deliveries(card_id, user_id, message_id, sent_at) VALUES('c', 2, 12, 'bad')")
    users.add_delivery("d", 3, 13)
    times = users.delivery_times("c")
    assert set(times) == {1} and abs(times[1] - time.time()) < 2


def test_seller_posts_are_live_recent_posts_of_that_seller():
    from datetime import datetime, timedelta
    db = sqlite3.connect(":memory:")
    users = Users(db)
    for card, seller in (("a", "ivan"), ("b", "ivan"), ("c", "ivan"), ("d", "ivan"), ("e", "anna")):
        users.remember_offer(card, seller, "", "u")
        users.add_delivery(card, 1, ord(card))
    users.add_delivery("a", 2, 7)
    users.mark_deleted("c", 1)
    db.execute("UPDATE deliveries SET sent_at=? WHERE card_id='d'", ((datetime.now() - timedelta(hours=48)).isoformat(timespec="seconds"),))
    db.commit()
    assert users.seller_posts(1, "ivan") == [("a", 97), ("b", 98)] and users.seller_posts(2, "ivan") == [("a", 7)]
    assert users.seller_posts(1, "anna") == [("e", 101)] and users.seller_posts(1, "") == []


def test_prune_keeps_the_total_and_expired_ignores_undeletable():
    from datetime import datetime, timedelta
    db = sqlite3.connect(":memory:")
    users = Users(db)
    users.touch(1, "", "")
    users.set_ttl(1, 720)
    now = datetime(2026, 11, 10, 12, 0)
    for card, age in (("old", timedelta(days=100)), ("week", timedelta(days=7)), ("hour", timedelta(hours=13))):
        users.add_delivery(card, 1, 5)
        db.execute("UPDATE deliveries SET sent_at=? WHERE card_id=?", ((now - age).isoformat(timespec="seconds"), card))
    users.remember_offer("old", "s", "t", "u")
    db.execute("UPDATE offers SET added_at=?", ((now - timedelta(days=100)).isoformat(),))
    db.commit()
    assert [row[0] for row in users.expired(now)] == ["hour"]
    assert users.prune(now) == 1 and users.delivered("old") == set() and users.offer_seller("old") is None
    assert users.counts_for(1)["total"] == 3 and users.prune(now) == 0 and users.counts_for(1)["total"] == 3


def test_indexes_serve_the_frequent_queries():
    db = sqlite3.connect(":memory:")
    Users(db)
    plan = " ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN SELECT COUNT(*) FROM deliveries WHERE user_id=1"))
    assert "ix_deliveries_user" in plan


def test_old_filters_become_the_first_search_and_recipients_see_the_first_active():
    from bot.matching import Filters
    db = sqlite3.connect(":memory:")
    users = Users(db)
    users.touch(1, "", "")
    users.set_role(1, "tester")
    db.execute("UPDATE users SET onboarded=1, filters=? WHERE id=1", (Filters(cities=frozenset({"krasnodar"})).to_json(),))
    db.commit()
    Users(db)
    Users(db)
    assert len(users.searches(1)) == 1
    second = users.add_search(1, "Второй", Filters(cities=frozenset({"stavropol"}), models=frozenset({"13"})))
    assert users.recipients({1})[0][1] == Filters(cities=frozenset({"krasnodar"}))
    users.set_search_active(1, users.searches(1)[0]["id"], False)
    assert users.recipients({1})[0][1] == Filters(cities=frozenset({"krasnodar"}), models=frozenset({"13"}))
    users.set_search_active(1, second, False)
    assert users.recipients({1}) == [] and len(users.searches(1)) == 2


def test_quiet_hours_cross_midnight():
    users = Users(sqlite3.connect(":memory:"))
    users.touch(1, "", "")
    users.touch(2, "", "")
    users.set_quiet(1, 23, 8)
    users.set_quiet(2, 1, 5)
    assert users.quiet_ids(23) == {1} and users.quiet_ids(3) == {1, 2} and users.quiet_ids(8) == set()


def test_searches_above_the_limit_do_not_work():
    db = sqlite3.connect(":memory:")
    users = Users(db)
    users.touch(1, "", "")
    users.set_role(1, "tester")
    for i in range(15):
        users.add_search(1, str(i), Filters(cities=frozenset({"krasnodar"})))
    assert len(users.searches(1)) == 15
    assert users.recipients({1})[0][1] == Filters(cities=frozenset({"krasnodar"}))
    assert users.recipients(set())[0][1] == Filters(cities=frozenset({"krasnodar"}))


def test_only_people_with_access_receive():
    users = make_users()
    for uid, role in ((1, "tester"), (2, "guest"), (3, "blocked"), (4, "guest"), (5, "tester")):
        users.touch(uid, "", "")
        users.set_role(uid, role)
        users.save_filters(uid, Filters(cities=frozenset({"krasnodar"})))
    users.set_paused(5, True)
    assert sorted(r[0] for r in users.recipients({4})) == [1, 4]


def test_subscribers_testers_and_admins_receive_one_search():
    from datetime import datetime

    from bot.billing import Billing
    db = sqlite3.connect(":memory:")
    users = Users(db)
    for uid in (1, 2):
        users.touch(uid, "", "")
        for i in range(12):
            users.add_search(uid, str(i), Filters(cities=frozenset({"krasnodar"})))
    assert users.recipients(set()) == []
    Billing(db).grant(1, 5, 99, datetime.now())
    users.set_role(2, "tester")
    found = {uid: f for uid, f, _ in users.recipients(set())}
    assert set(found) == {1, 2} and all(isinstance(f, Filters) for f in found.values())
    assert {uid: f for uid, f, _ in users.recipients({1, 2})}[2] == Filters(cities=frozenset({"krasnodar"}))
    assert len(users.searches(2)) == 12
    counts = users.counts(set())
    assert counts["paid"] == 1 and counts["free"] == 1 and counts["access"] == 2


def test_payment_tables_are_kept():
    db = sqlite3.connect(":memory:")
    Users(db)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"subscriptions", "payments", "billing_settings", "promo_codes", "referrals", "users"} <= tables


OLD_KEYS = {"conditions", "sellers", "limits", "allowed", "battery_min", "battery_unknown_ok"}
OLD = ('{"cities": ["krasnodar"], "conditions": ["good"], "sellers": "all", "limits": {"13|128": 20000}, '
       '"allowed": ["faceid", "water", "screen"], "battery_min": 85, "battery_unknown_ok": false, "profit_pct": 10}')


def test_removed_search_settings_are_reset_on_start():
    db = sqlite3.connect(":memory:")
    users = Users(db)
    users.touch(1, "", "")
    db.execute("INSERT INTO searches(user_id, name, filters, created_at) VALUES(1, 'old', ?, '2026-11-01')", (OLD,))
    db.execute("INSERT INTO drafts VALUES(1, 'battery', ?, 0)", (OLD,))
    db.execute("INSERT INTO drafts VALUES(2, 'price', ?, 1)", (OLD,))
    db.execute("UPDATE users SET filters=? WHERE id=1", (OLD,))
    db.commit()
    Users(db)
    rows = db.execute("SELECT filters FROM searches UNION ALL SELECT filters FROM drafts UNION ALL SELECT filters FROM users").fetchall()
    assert len(rows) == 4 and all(not OLD_KEYS & set(json.loads(raw)) for raw, in rows)
    expected = Filters(cities=frozenset({"krasnodar"}), profit_pct=10)
    assert all(Filters.from_json(raw) == expected for raw, in rows) and users.searches(1)[0]["filters"] == expected
    assert dict(db.execute("SELECT user_id, step FROM drafts").fetchall()) == {1: "more", 2: "price"}
    before = db.execute("SELECT filters FROM searches UNION ALL SELECT filters FROM drafts UNION ALL SELECT filters FROM users").fetchall()
    Users(db)
    assert db.execute("SELECT filters FROM searches UNION ALL SELECT filters FROM drafts UNION ALL SELECT filters FROM users").fetchall() == before
    users.add_search(1, "new", Filters.from_json(OLD))
    assert users.searches(1)[1]["filters"] == expected


def test_legacy_user_filters_load_and_save_with_the_new_settings():
    db = sqlite3.connect(":memory:")
    Users(db)
    db.execute("INSERT INTO users(id, name, username, joined_at, seen_at, onboarded, filters) "
               "VALUES(1, '', '', '2026-11-01', '2026-11-01', 1, ?)", (OLD,))
    db.commit()
    users = Users(db)
    expected = Filters(cities=frozenset({"krasnodar"}), profit_pct=10)
    assert users.filters(1) == expected and users.searches(1)[0]["filters"] == expected
    saved = replace(expected, exclude_words=("витрина",), esim_only_ok=False, price_drops=True, drop_depth=50)
    users.save_filters(1, saved)
    for raw in (db.execute("SELECT filters FROM users WHERE id=1").fetchone()[0],
                db.execute("SELECT filters FROM searches WHERE user_id=1 ORDER BY id LIMIT 1").fetchone()[0]):
        assert Filters.from_json(raw) == saved and not OLD_KEYS & set(json.loads(raw))
    assert users.filters(1) == saved


def test_quiet_hours_are_on_by_default_once_and_turning_off_sticks():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined_at TEXT, seen_at TEXT, role TEXT DEFAULT 'guest', "
               "paused INTEGER DEFAULT 0, onboarded INTEGER DEFAULT 0, filters TEXT DEFAULT '', ttl INTEGER DEFAULT 720, quiet_from INTEGER, quiet_to INTEGER)")
    db.execute("INSERT INTO users(id, quiet_from, quiet_to) VALUES (1, NULL, NULL), (2, 22, 7)")
    db.commit()
    users = Users(db)
    assert (users.get(1)["quiet_from"], users.get(1)["quiet_to"]) == (0, 8) and users.get(2)["quiet_from"] == 22
    users.touch(3, "", "")
    assert users.quiet_ids(5) == {1, 2, 3}
    users.set_quiet(1, None, None)
    Users(db)
    assert users.get(1)["quiet_from"] is None and users.quiet_ids(5) == {2, 3}


def test_chat_filters_follow_the_search_the_chat_saves_into():
    users = make_users()
    users.touch(1, "", "")
    krd = frozenset({"krasnodar"})
    users.save_filters(1, Filters(cities=krd, models=frozenset({"13"})))
    first = users.searches(1)[0]["id"]
    users.add_search(1, "Второй", Filters(cities=krd, models=frozenset({"14"}), price_max=40000))
    users.update_search(1, first, "Поиск 1", Filters(cities=frozenset({"stavropol"}), models=frozenset({"13 Pro"})))
    assert users.filters(1).models == {"13 Pro"} and users.filters(1).cities == {"stavropol"}
    users.delete_search(1, first)
    assert users.filters(1).models == {"14"} and users.filters(1).price_max == 40000
    users.save_filters(1, replace(users.filters(1), storages=frozenset({128})))
    [left] = users.searches(1)
    assert left["name"] == "Второй" and left["filters"].models == {"14"} and left["filters"].price_max == 40000
    assert left["filters"].storages == {128} and left["filters"].cities == krd


def test_profile_without_searches_still_uses_the_chat_filters():
    users = make_users()
    users.touch(1, "", "")
    chat = Filters(cities=frozenset({"krasnodar"}), models=frozenset({"13"}), price_max=50000)
    users.save_filters(1, chat)
    users.delete_search(1, users.searches(1)[0]["id"])
    assert users.searches(1) == [] and users.filters(1) == chat and users.profile(1)[0] == chat
    users.add_search(1, "Новый", Filters(cities=frozenset({"stavropol"})))
    users.set_search_active(1, users.searches(1)[0]["id"], False)
    assert users.filters(1).cities == {"stavropol"} and users.profile(1)[0] == chat


def test_taken_back_posts_stay_remembered_but_are_not_counted_or_cleaned():
    from datetime import datetime, timedelta
    db = sqlite3.connect(":memory:")
    users = Users(db)
    users.touch(1, "", "")
    users.set_ttl(1, 30)
    users.remember_offer("kept", "ivan", "t", "u")
    users.remember_offer("gone", "ivan", "t", "u")
    users.add_delivery("kept", 1, 10)
    users.add_delivery("gone", 1, 11)
    users.mark_retracted("gone", 1)
    users.mark_deleted("gone", 1)
    assert db.execute("SELECT card_id, deleted FROM deliveries ORDER BY card_id").fetchall() == [("gone", RETRACTED), ("kept", 0)]
    assert users.delivered("gone") == {1} and users.live_deliveries("gone") == {}
    assert users.counts_for(1) == {"today": 1, "total": 1}
    assert [row[0] for row in users.expired(datetime.now() + timedelta(hours=1))] == ["kept"]
    assert users.seller_posts(1, "ivan") == [("kept", 10)]
    assert users.take_messages(1, datetime.now()) == [10]
    assert db.execute("SELECT card_id, deleted FROM deliveries ORDER BY card_id").fetchall() == [("gone", RETRACTED), ("kept", 1)]
    later = datetime.now() + timedelta(days=400)
    users.prune(later)
    assert users.counts_for(1)["total"] == 1


def test_new_people_have_auto_delete_off():
    users = make_users()
    users.touch(1, "", "")
    users.set_role(2, "tester")
    assert users.ttl(1) == 0 and users.ttl(2) == 0 and users.ttl(3) == 0


def old_ttl_database():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined_at TEXT, seen_at TEXT, role TEXT DEFAULT 'guest', "
               "paused INTEGER DEFAULT 0, onboarded INTEGER DEFAULT 0, filters TEXT DEFAULT '', ttl INTEGER DEFAULT 720)")
    db.execute("INSERT INTO users(id, ttl) VALUES (1, 720), (2, 60), (3, 0), (4, 1440)")
    db.commit()
    return db


def test_old_default_auto_delete_is_switched_off_exactly_once():
    db = old_ttl_database()
    users = Users(db)
    assert [users.ttl(uid) for uid in (1, 2, 3, 4)] == [0, 60, 0, 1440] and OLD_TTL == 720
    assert db.execute("SELECT value FROM state WHERE key=?", (TTL_OFF_KEY,)).fetchone() == ("1",)
    users.set_ttl(1, 720)
    users.touch(5, "", "")
    users.set_role(6, "tester")
    again = Users(db)
    assert [again.ttl(uid) for uid in (1, 2, 3, 4, 5, 6)] == [720, 60, 0, 1440, 0, 0]


def test_migration_flag_shares_the_store_state_table(tmp_path):
    from bot.db import Store
    store = Store(tmp_path / "t.sqlite")
    users = Users(store.db)
    users.touch(1, "", "")
    users.set_ttl(1, 720)
    assert store.get_state(TTL_OFF_KEY) == "1"
    assert Users(store.db).ttl(1) == 720
