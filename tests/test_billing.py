import sqlite3
from datetime import datetime, timedelta

import pytest

from bot.billing import Billing

NOW = datetime(2026, 11, 10, 12, 0, 0)


@pytest.fixture
def billing():
    return Billing(sqlite3.connect(":memory:"))


def pay(b, charge="c1", uid=1, plan="week", now=NOW):
    return b.pay(charge, f"p-{charge}", uid, plan, 50000, "RUB", now)


def test_repeated_payment_extends_only_once(billing):
    first = pay(billing)
    assert first == NOW + timedelta(days=7)
    assert pay(billing) is None and pay(billing, now=NOW + timedelta(hours=1)) is None
    assert billing.get(1).ends_at == first and len(billing.payments()) == 1


def test_new_payment_extends_from_end_date_not_from_today(billing):
    pay(billing, "a")
    assert pay(billing, "b", plan="day", now=NOW + timedelta(days=2)) == NOW + timedelta(days=8)


def test_payment_after_expiry_counts_from_now(billing):
    pay(billing, "a", plan="day")
    later = NOW + timedelta(days=5)
    assert pay(billing, "b", plan="day", now=later) == later + timedelta(days=1)


def test_payment_during_trial_keeps_the_trial_days(billing):
    billing.set_trial_hours(24)
    assert billing.start_trial(1, NOW) == NOW + timedelta(hours=24)
    assert 1 in billing.trial_ids(NOW)
    assert pay(billing, plan="day", now=NOW + timedelta(hours=1)) == NOW + timedelta(days=2)
    assert 1 not in billing.trial_ids(NOW) and billing.get(1).trial_used


def test_trial_is_given_once_per_person(billing):
    assert not billing.trial_available(1) and billing.start_trial(1, NOW) is None
    billing.set_trial_hours(48)
    assert billing.trial_available(1)
    assert billing.start_trial(1, NOW)
    later = NOW + timedelta(days=30)
    assert not billing.trial_available(1) and billing.start_trial(1, later) is None
    assert billing.get(1).ends_at == NOW + timedelta(hours=48)


def test_trial_is_not_given_after_a_payment_or_a_grant(billing):
    billing.set_trial_hours(24)
    pay(billing, uid=1)
    billing.grant(2, 3, 99, NOW)
    assert billing.start_trial(1, NOW) is None and billing.start_trial(2, NOW) is None


def test_active_ids_end_exactly_at_the_end_date(billing):
    ends = pay(billing, plan="day")
    assert billing.active_ids(ends - timedelta(seconds=1)) == {1} and billing.active_ids(ends) == set()


def test_grant_extends_and_revoke_stops_without_end_notice(billing):
    assert billing.grant(1, 10, 99, NOW) == NOW + timedelta(days=10)
    assert billing.grant(1, 5, 99, NOW) == NOW + timedelta(days=15)
    assert billing.revoke(1, 99, NOW + timedelta(days=1))
    assert not billing.revoke(1, 99, NOW + timedelta(days=1))
    assert billing.active_ids(NOW + timedelta(days=1)) == set()
    assert billing.take_expired(NOW + timedelta(days=2), set()) == []
    assert [row[2] for row in billing.log_rows()] == ["выдано дней: 10", "выдано дней: 5", "забрано"]


def test_reminders_fire_once_each_and_skip_stages_longer_than_the_plan(billing):
    ends = pay(billing, plan="month")
    assert billing.due_reminders(ends - timedelta(days=4), set()) == []
    assert billing.due_reminders(ends - timedelta(days=3), set()) == [(1, "3days", ends)]
    assert billing.due_reminders(ends - timedelta(days=3), set()) == []
    assert billing.due_reminders(ends - timedelta(days=1), set()) == [(1, "day", ends)]
    assert billing.due_reminders(ends - timedelta(minutes=30), set()) == [(1, "hour", ends)]
    day = pay(billing, "d", uid=2, plan="day")
    assert billing.due_reminders(day - timedelta(hours=20), set()) == []
    assert billing.due_reminders(day - timedelta(minutes=59), set()) == [(2, "hour", day)]


def test_after_downtime_only_the_nearest_reminder_is_sent(billing):
    ends = pay(billing, plan="month")
    assert billing.due_reminders(ends - timedelta(minutes=10), set()) == [(1, "hour", ends)]
    assert billing.due_reminders(ends - timedelta(minutes=5), set()) == []


def test_renewal_arms_reminders_again(billing):
    ends = pay(billing, "a", plan="week")
    billing.due_reminders(ends - timedelta(hours=1), set())
    renewed = pay(billing, "b", plan="week", now=ends - timedelta(minutes=30))
    assert billing.due_reminders(renewed - timedelta(hours=1), set()) == [(1, "hour", renewed)]


def test_expiry_is_reported_once_and_again_after_a_renewal(billing):
    ends = pay(billing, "a", plan="day")
    assert billing.take_expired(ends - timedelta(seconds=1), set()) == []
    assert billing.take_expired(ends, set()) == [1] and billing.take_expired(ends, set()) == []
    again = pay(billing, "b", plan="day", now=ends + timedelta(days=1))
    assert billing.take_expired(again, set()) == [1]


def test_free_users_get_no_reminders_or_end_notice(billing):
    ends = pay(billing, plan="day")
    assert billing.due_reminders(ends - timedelta(minutes=5), {1}) == []
    assert billing.take_expired(ends, {1}) == []


def test_prices_trial_and_sales_are_kept(billing):
    assert billing.price("day") == 49 and not billing.sales_open() and billing.trial_hours() == 0
    billing.set_price("day", 150)
    billing.set_trial_hours(12)
    billing.set_sales_open(True)
    again = Billing(billing.db)
    assert again.price("day") == 150 and again.trial_hours() == 12 and again.sales_open()


def test_promo_limits_expiry_and_one_use_per_person(billing):
    billing.set_price("week", 500)
    billing.add_promo("a", 20, 2, NOW + timedelta(days=1))
    assert billing.promo_percent("A", 1, NOW) == 20 and billing.final_price("week", "a", 1, NOW) == 400
    assert billing.final_price("week", "", 1, NOW) == 500 and billing.promo_percent("B", 1, NOW) is None
    assert billing.promo_percent("A", 1, NOW + timedelta(days=2)) is None
    billing.pay("c1", "p", 1, "week", 40000, "RUB", NOW, promo="A")
    assert billing.promo_percent("A", 1, NOW) is None and billing.promo_percent("A", 2, NOW) == 20
    billing.pay("c1", "p", 1, "week", 40000, "RUB", NOW, promo="A")
    assert billing.promos()[0][3] == 1
    billing.pay("c2", "p", 2, "week", 40000, "RUB", NOW, promo="A")
    assert billing.promo_percent("A", 3, NOW) is None


def test_default_prices_and_plan_lengths(billing):
    assert [billing.price(plan) for plan in ("day", "week", "month")] == [49, 159, 299] and billing.price("two") is None
    assert billing.pay("c", "p", 1, "month", 1, "RUB", NOW) == NOW + timedelta(days=30)
    billing.set_price("day", 100)
    assert billing.price("day") == 100


def test_old_database_gets_the_new_columns():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE subscriptions(user_id INTEGER PRIMARY KEY, ends_at TEXT, started_at TEXT, source TEXT, trial_used INTEGER DEFAULT 0)")
    db.execute("INSERT INTO subscriptions VALUES(1,?,?,'paid',0)", (NOW.isoformat(), NOW.isoformat()))
    assert Billing(db).get(1).source == "paid"


def test_promo_counter_never_passes_the_limit(billing):
    billing.add_promo("A", 10, 1)
    billing.pay("a", "p", 1, "week", 1, "RUB", NOW, promo="A")
    billing.pay("b", "p", 2, "week", 1, "RUB", NOW, promo="A")
    assert billing.promos()[0][3] == 1


def test_export_rows_carry_promo(billing):
    billing.pay("c1", "p1", 1, "week", 50000, "RUB", NOW, promo="ZED")
    billing.pay("c2", "p2", 2, "day", 5000, "RUB", NOW, promo="ABC")
    billing.pay("c3", "p3", 1, "day", 5000, "RUB", NOW, promo="ABC")
    assert {s[0] for s in billing.subscriptions()} == {1, 2} and all(len(s) == 5 for s in billing.subscriptions())
    assert [p[9] for p in billing.payments()] == ["ZED", "ABC", "ABC"]
    assert billing.promo_users() == {1: ["ABC", "ZED"], 2: ["ABC"]}
