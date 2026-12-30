import sqlite3

from bot.matching import Filters
from bot.users import RETRACTED, Users


def make_users():
    return Users(sqlite3.connect(":memory:"))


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


def test_quiet_hours_cross_midnight():
    users = Users(sqlite3.connect(":memory:"))
    users.touch(1, "", "")
    users.touch(2, "", "")
    users.set_quiet(1, 23, 8)
    users.set_quiet(2, 1, 5)
    assert users.quiet_ids(23) == {1} and users.quiet_ids(3) == {1, 2} and users.quiet_ids(8) == set()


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
    users.mark_deleted("kept", 1)
    assert db.execute("SELECT card_id, deleted FROM deliveries ORDER BY card_id").fetchall() == [("gone", RETRACTED), ("kept", 1)]
    later = datetime.now() + timedelta(days=400)
    users.prune(later)
    assert users.counts_for(1)["total"] == 1


KRASNODAR, MOSCOW = Filters(cities=frozenset({"krasnodar"})), Filters(cities=frozenset({"moskva"}))


def test_touch_keeps_the_first_visit_and_updates_the_name():
    users = make_users()
    assert users.touch(1, "Алиса", "alice")
    joined = users.get(1)["joined_at"]
    assert not users.touch(1, "Алина", "alina")
    row = users.get(1)
    assert (row["joined_at"], row["name"], row["username"]) == (joined, "Алина", "alina")
    assert row["ttl"] == 0 and (row["quiet_from"], row["quiet_to"]) == (0, 8)
    users.set_quiet(1, None, None)
    users.touch(1, "Алина", "alina")
    assert users.get(1)["quiet_from"] is None and users.quiet_ids(5) == set()


def test_only_admins_with_active_searches_and_without_a_pause_receive():
    users = make_users()
    for uid in range(1, 5):
        users.touch(uid, "", "")
        users.add_search(uid, "Поиск", KRASNODAR)
    users.set_paused(2, True)
    users.set_search_active(3, users.searches(3)[0]["id"], False)
    users.block_seller(1, "shop", "Магазин")
    assert users.recipients(set()) == []
    assert users.recipients({1, 2, 3, 77}) == [(1, KRASNODAR, frozenset({"shop"}))]
    users.set_paused(2, False)
    assert [r[0] for r in users.recipients({1, 2, 3})] == [1, 2]


def test_every_active_search_of_a_person_works():
    users = make_users()
    users.touch(1, "", "")
    assert users.profile(1) == (Filters(), frozenset())
    first, second = users.add_search(1, "Дом", KRASNODAR), users.add_search(1, "Столица", MOSCOW)
    assert users.recipients({1}) == [(1, [KRASNODAR, MOSCOW], frozenset())] and users.profile(1)[0] == [KRASNODAR, MOSCOW]
    users.set_search_active(1, first, False)
    assert users.recipients({1})[0][1] == MOSCOW
    users.update_search(1, second, "Дом", KRASNODAR)
    assert users.recipients({1})[0][1] == KRASNODAR
    users.delete_search(1, second)
    assert users.recipients({1}) == []


def test_database_opens_twice_and_keeps_everything(tmp_path):
    path = tmp_path / "t.sqlite"
    users = Users(sqlite3.connect(path))
    users.touch(1, "Имя", "nick")
    users.add_search(1, "Поиск", KRASNODAR)
    users.remember_offer("c", "s", "Анна", "https://www.avito.ru/x_1", "iPhone 13")
    users.add_delivery("c", 1, 5)
    users.db.close()
    again = Users(sqlite3.connect(path))
    assert again.searches(1)[0]["filters"] == KRASNODAR and again.finds(1)[0]["title"] == "iPhone 13" and again.live_deliveries("c") == {1: 5}
