import re
import sqlite3
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from bot import admin_revenue, adminapi, billing as billing_module, consent, forget, userbot, webapp
from bot.billing import RECEIPT_SNO, Billing
from bot.config import settings
from bot.renewals import Renewals
from bot.users import Users
from test_paywall import PayBot, customer, now, owner, payment, token  # noqa: F401
from test_userbot import Message, run, store  # noqa: F401

NOW = datetime(2026, 11, 10, 12, 0, 0)
TEST_KEY = "123456789:TEST:abcd1234"
LIVE_KEY = "123456789:LIVE:abcd1234"


def books():
    db = sqlite3.connect(":memory:")
    return Users(db), Billing(db)


def test_test_key_invoice_is_open_to_everyone_but_changes_nothing(store, token):
    uid, admin = customer(store, 1), customer(store, 99)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.set_setting("payment_token", TEST_KEY)
    args = userbot.invoice_args(uid, "week", "")
    assert args["payload"] == "sub:week:search::test" and args["provider_token"] == TEST_KEY
    assert userbot.checkout_error(uid, args["payload"], 50000, "RUB") is None
    assert userbot.checkout_error(admin, args["payload"], 50000, "RUB") is None
    assert userbot.checkout_error(uid, "sub:week:search:", 50000, "RUB") == userbot.SANDBOX_CLOSED
    for who, charge in ((uid, "t0"), (admin, "t1")):
        m = Message(who)
        run(payment(m, charge, args["payload"], 50000))
        assert userbot.billing.get(who) is None and "тестовая оплата" in m.photos[-1][1]
    assert userbot.billing.payments() == [] and userbot.billing.revenue_rows() == []
    userbot.billing.set_setting("payment_token", LIVE_KEY)
    assert userbot.checkout_error(uid, args["payload"], 50000, "RUB") == userbot.SANDBOX_CLOSED
    live = userbot.invoice_args(uid, "week", "")["payload"]
    assert live == "sub:week:search:" and userbot.checkout_error(uid, live, 50000, "RUB") is None
    run(payment(Message(uid), "r1", live, 50000))
    assert userbot.billing.get(uid).active(now())
    assert [p[5] for p in userbot.billing.payments()] == ["r1"]
    assert adminapi.money(now())["money"]["total"] == 500 and adminapi.person_money(admin)["payments"] == 0


def test_test_payment_gives_no_invite_bonus_and_drops_the_promo_hold(store, token):
    friend, inviter = customer(store, 99), customer(store, 2)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("LASTONE", 50, 1)
    userbot.billing.set_referrer(friend, inviter, now())
    run(payment(Message(friend), "t1", "sub:week:search::test", 50000))
    assert userbot.billing.get(friend) is None and userbot.billing.referral_counts(inviter) == (1, 0)
    assert userbot.billing.get(inviter) is None
    payload = "sub:week:search:LASTONE:test:ab12cd34"
    userbot.billing.set_setting("payment_token", TEST_KEY)
    userbot.billing.set_sales_open(True)
    assert userbot.checkout_error(friend, payload, 25000, "RUB") is None
    assert userbot.billing.promos()[0][3] == 1 and userbot.billing.promo_pending("LASTONE", friend)
    run(payment(Message(friend), "t2", payload, 25000))
    assert userbot.billing.get(friend) is None and userbot.billing.payments() == []
    assert userbot.billing.promos()[0][3] == 0 and not userbot.billing.promo_pending("LASTONE", friend)
    assert userbot.billing.promo_percent("LASTONE", 5, now()) == 50


def test_test_payment_is_logged_for_owners(store, token, monkeypatch):
    uid = customer(store, 1)
    seen = []

    async def notify(bot, text):
        seen.append(text)

    monkeypatch.setattr(userbot, "notify_owners", notify)
    run(payment(Message(uid), "t1", "sub:week:search::test", 50000))
    assert seen == [f"🧪 Тестовая оплата от <code>{uid}</code>, подписку не трогаю"]


def test_old_payments_table_gets_the_test_column():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE payments(charge_id TEXT PRIMARY KEY, provider_charge_id TEXT, user_id INTEGER, plan TEXT, amount INTEGER, "
               "currency TEXT, paid_at TEXT, ends_before TEXT, ends_after TEXT)")
    db.execute("INSERT INTO payments VALUES('old','p',1,'week',100,'RUB',?,?,?)", (NOW.isoformat(),) * 3)
    b = Billing(db)
    assert [r["charge_id"] for r in b.revenue_rows()] == ["old"] and len(b.payments(with_test=False)) == 1


def test_forgotten_person_gets_no_trial_or_invite_link():
    _, b = books()
    b.set_trial_hours(24)
    assert b.trial_available(1) and b.set_referrer(5, 6, NOW)
    b.db.execute(forget.SCHEMA)
    b.db.execute("INSERT INTO forgotten VALUES(1, ?)", (NOW.isoformat(),))
    assert not b.trial_available(1) and b.start_trial(1, NOW) is None and not b.set_referrer(1, 2, NOW)
    assert b.get(1) is None and [r[0] for r in b.referral_rows()] == [5]
    assert b.trial_available(3) and b.start_trial(3, NOW)


def test_after_data_deletion_the_trial_and_invite_bonus_are_not_given_again(store, monkeypatch):
    monkeypatch.setattr(userbot, "live_id", lambda: None)
    monkeypatch.setattr(consent, "pending_referrers", {})
    customer(store, 2)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_trial_hours(24)
    uid = customer(store, 1)
    assert userbot.billing.start_trial(uid, now())
    forget.forget_rows(uid)
    run(userbot.cmd_start(Message(uid, "/start ref_2")))
    assert store.get(uid) is None and consent.pending_referrers.get(uid) == 2
    assert userbot.enroll(uid, "Имя", "nick") and uid not in consent.pending_referrers
    assert store.get(uid) and not userbot.billing.trial_available(uid) and userbot.billing.start_trial(uid, now()) is None
    assert userbot.billing.referral_counts(2) == (0, 0)


def test_discount_is_held_at_checkout_and_turned_into_the_payment():
    _, b = books()
    b.add_promo("ONE", 20, 1)
    assert b.reserve_promo("one ", 1, NOW) and b.promos()[0][3] == 1
    assert b.promo_percent("ONE", 1, NOW) == 20 and b.promo_percent("ONE", 2, NOW) is None
    assert b.promo_pending("ONE", 1) and not b.reserve_promo("ONE", 1, NOW) and not b.reserve_promo("ONE", 2, NOW)
    b.set_price("week", 500)
    assert b.promo_users() == {} and b.final_price("week", "ONE", 1, NOW) == 400
    b.pay("c1", "p", 1, "week", 40000, "RUB", NOW + timedelta(minutes=5), promo="ONE", percent=20)
    assert b.promos()[0][3] == 1 and not b.promo_pending("ONE", 1) and b.promo_percent("ONE", 1, NOW) is None
    assert b.db.execute("SELECT code, charge_id FROM promo_uses").fetchall() == [("ONE", "c1")] and b.promo_users() == {1: ["ONE"]}
    assert b.release_promos(NOW + timedelta(hours=1)) == 0 and b.promos()[0][3] == 1


def test_unpaid_holds_are_released_after_half_an_hour_and_gift_codes_are_never_held():
    _, b = books()
    b.add_promo("TWO", 10, 1)
    b.add_promo("GIFT77", 0, 0, None, 5)
    assert not b.reserve_promo("GIFT77", 1, NOW) and b.db.execute("SELECT COUNT(*) FROM promo_uses").fetchone()[0] == 0
    assert b.reserve_promo("TWO", 1, NOW)
    assert b.release_promos(NOW + timedelta(minutes=29)) == 0 and b.promo_percent("TWO", 2, NOW) is None
    assert b.release_promos(NOW + timedelta(minutes=31)) == 1
    assert b.promos()[1][3] == 0 and b.promo_percent("TWO", 2, NOW) == 10 and b.promo_percent("TWO", 1, NOW) == 10
    assert b.reserve_promo("TWO", 2, NOW)


def test_last_discount_cannot_be_taken_twice_between_checkout_and_payment(store, token):
    a, b = customer(store, 1), customer(store, 2)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("LAST", 50, 1)
    payload = "sub:week:search:LAST"
    assert userbot.checkout_error(a, payload, 25000, "RUB") is None
    assert userbot.checkout_error(b, payload, 25000, "RUB") == "Промокод больше не действует."
    assert userbot.checkout_error(a, payload, 25000, "RUB") == userbot.PROMO_BUSY
    m = Message(a)
    run(payment(m, "c1", payload, 25000))
    assert not any("Проверьте оплату" in text for _, text in m.bot.sent)
    sale = userbot.billing.revenue_rows()[0]
    assert (sale["promo"], sale["percent"], sale["full_amount"]) == ("LAST", 50, 50000) and userbot.billing.promos()[0][3] == 1
    assert userbot.checkout_error(a, payload, 25000, "RUB") == "Промокод больше не действует."
    assert userbot.checkout_error(b, payload, 25000, "RUB") == "Промокод больше не действует."


def test_same_person_cannot_pay_twice_with_one_code(store, token):
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("MANY", 20)
    payload = "sub:week:search:MANY"
    assert userbot.checkout_error(uid, payload, 40000, "RUB") is None
    assert userbot.checkout_error(uid, payload, 40000, "RUB") == userbot.PROMO_BUSY
    run(payment(Message(uid), "c1", payload, 40000))
    assert userbot.checkout_error(uid, payload, 40000, "RUB") == "Промокод больше не действует."
    assert userbot.billing.promos()[0][3] == 1


def test_two_open_discount_invoices_cannot_both_be_paid(store, token):
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("TWICE", 20, 5)
    first = userbot.invoice_args(uid, "week", "TWICE")["payload"]
    second = userbot.invoice_args(uid, "week", "TWICE")["payload"]
    assert userbot.checkout_error(uid, first, 40000, "RUB") is None
    assert userbot.checkout_error(uid, second, 40000, "RUB") == userbot.PROMO_BUSY
    run(payment(Message(uid), "c1", first, 40000))
    assert userbot.checkout_error(uid, second, 40000, "RUB") == "Промокод больше не действует."
    assert userbot.billing.promos()[0][3] == 1 and len(userbot.billing.revenue_rows()) == 1


def test_abandoned_discount_invoice_frees_the_code_after_the_hold(store, token):
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("LATER", 20, 5)
    first = userbot.invoice_args(uid, "week", "LATER")["payload"]
    second = userbot.invoice_args(uid, "week", "LATER")["payload"]
    assert userbot.checkout_error(uid, first, 40000, "RUB") is None
    assert userbot.checkout_error(uid, second, 40000, "RUB") == userbot.PROMO_BUSY
    assert userbot.billing.release_promos(datetime.now() + timedelta(minutes=31)) == 1
    assert userbot.checkout_error(uid, second, 40000, "RUB") is None and userbot.billing.promos()[0][3] == 1


def test_renewal_sweep_releases_old_holds(store):
    customer(store, 1)
    userbot.billing.add_promo("HOLD", 20, 1)
    assert userbot.billing.reserve_promo("HOLD", 1, now() - timedelta(minutes=31))
    run(Renewals(PayBot()).sweep())
    assert userbot.billing.promos()[0][3] == 0 and not userbot.billing.promo_pending("HOLD", 1)


def test_discounted_payment_gives_no_invite_bonus(store):
    friend, inviter = customer(store, 1), customer(store, 2)
    userbot.billing.set_referrer(friend, inviter, now())
    userbot.billing.add_promo("HALF", 50)
    run(payment(Message(friend), "c1", "sub:week:search:HALF", 25000))
    assert userbot.billing.get(inviter) is None and userbot.billing.referral_counts(inviter) == (1, 0)
    run(payment(Message(friend), "c2", "sub:week", 50000))
    assert userbot.billing.referral_counts(inviter) == (1, 1) and userbot.billing.get(inviter).active(now())


def test_invite_bonus_survives_a_redelivered_payment(store):
    friend, inviter = customer(store, 1), customer(store, 2)
    userbot.billing.set_referrer(friend, inviter, now())
    userbot.billing.pay("ch1", "p-ch1", friend, "week", 50000, "RUB", now())
    m = Message(friend)
    run(payment(m, "ch1"))
    assert userbot.billing.referral_counts(inviter) == (1, 1) and userbot.billing.get(inviter).active(now())
    assert len(userbot.billing.payments()) == 1 and m.bot.sent[-1][0] == inviter and "+3 дня" in m.bot.sent[-1][1]
    run(payment(m, "ch1"))
    assert m.bot.sent == [] and userbot.billing.referral_counts(inviter) == (1, 1)


def test_payment_reply_names_the_real_invite_days(store, monkeypatch):
    friend, inviter = customer(store, 1), customer(store, 2)
    userbot.billing.set_referrer(friend, inviter, now())
    m = Message(friend)
    run(payment(m))
    assert any("С учётом +3 дней за приглашение." in caption for _, caption, _ in m.photos)
    monkeypatch.setattr(billing_module, "REFERRAL_DAYS", 1)
    monkeypatch.setattr(userbot, "REFERRAL_DAYS", 1)
    other, host = customer(store, 3), customer(store, 4)
    userbot.billing.set_referrer(other, host, now())
    m = Message(other)
    run(payment(m, "ch2"))
    assert any("С учётом +1 дня за приглашение." in caption for _, caption, _ in m.photos)
    assert "вам +1 день," in m.bot.sent[-1][1]


def test_bonus_days_come_from_the_subscription_log(store):
    for uid in (7, 8):
        store.db.execute("INSERT INTO subscription_log VALUES(?,?,?,?,?)", (NOW.isoformat(), uid, "друг: +3 дн", NOW.isoformat(), uid))
    customer(store, 1)
    customer(store, 2)
    userbot.billing.set_referrer(1, 2, NOW)
    userbot.billing.reward_referral(1, NOW)
    userbot.billing.grant(1, 4, 99, NOW)
    assert userbot.billing.referral_bonus_days() == 12
    assert admin_revenue.view(now())["referrals"] == {"invited": 1, "rewarded": 1, "bonus_days": 12}


def test_general_tax_system_is_not_offered_for_receipts():
    _, b = books()
    b.set_setting("receipt_sno", "osn")
    assert b.receipt_sno() == "" and "osn" not in RECEIPT_SNO
    b.set_setting("receipt_sno", "usn_income")
    assert b.receipt_sno() == "usn_income"


def test_invoice_numbers_never_repeat_after_a_restore(monkeypatch):
    _, b = books()
    clock = [1_800_000_000.4]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    assert b.next_invoice() == 1_800_000_000 and b.next_invoice() == 1_800_000_001
    b.set_setting("invoice_seq", "7")
    clock[0] += 60
    assert b.next_invoice() == 1_800_000_060 and b.next_invoice() == 1_800_000_061


def test_stars_invoice_never_carries_a_provider_key(store, monkeypatch):
    monkeypatch.setattr(settings, "payment_token", LIVE_KEY, raising=False)
    monkeypatch.setattr(settings, "payment_currency", "XTR", raising=False)
    uid = customer(store)
    userbot.billing.set_price("week", 300)
    userbot.billing.set_setting("payment_token", TEST_KEY)
    args = userbot.invoice_args(uid, "week", "")
    assert args["provider_token"] == "" and args["payload"] == "sub:week:search:" and not userbot.sandbox()


def test_old_end_notice_is_not_sent_again_after_cleanup():
    users, b = books()
    ends = b.pay("c", "p", 1, "day", 1, "RUB", NOW)
    assert b.take_expired(ends + timedelta(days=3), set()) == [1]
    later = ends + timedelta(days=91)
    users.prune(later)
    assert b.db.execute("SELECT COUNT(*) FROM subscription_notices").fetchone()[0] == 0
    assert b.take_expired(later, set()) == [] and b.take_expired(later + timedelta(days=1), set()) == []
    _, b = books()
    b.grant(2, 3, 99, NOW)
    b.revoke(2, 99, NOW + timedelta(days=1))
    b.db.execute("DELETE FROM subscription_notices")
    assert b.take_expired(NOW + timedelta(days=2), set()) == []


def test_people_whose_access_ran_out_are_treated_as_customers(store, owner):
    live, expired = customer(store, 1), customer(store, 2)
    store.grant(live, None, now())
    store.grant(expired, 1, now() - timedelta(days=3))
    assert userbot.free_ids() == {live, 99}
    ends = userbot.billing.pay("c", "p", expired, "day", 1, "RUB", now() - timedelta(hours=23, minutes=30))
    assert [due[:2] for due in userbot.billing.due_reminders(now(), userbot.free_ids())] == [(expired, "hour")]
    m = Message(99)
    m.bot = PayBot()
    run(userbot.cmd_convert_testers(m, SimpleNamespace(args="30")))
    assert store.get(live)["role"] == "guest" and store.get(expired)["role"] == "tester"
    assert userbot.billing.get(expired).ends_at == ends.replace(microsecond=0) and m.answers[-1][0] == "Тестеров переведено на подписку: 1."


def test_invite_bonus_after_an_ended_trial_is_not_a_trial():
    _, b = books()
    b.set_trial_hours(1)
    b.start_trial(1, NOW)
    b.pay("c", "p", 2, "month", 1, "RUB", NOW)
    b.set_referrer(1, 2, NOW)
    b.reward_referral(1, NOW + timedelta(days=2))
    assert b.get(1).source == "manual" and b.get(2).source == "paid" and b.trial_ids(NOW + timedelta(days=2)) == set()


class QuietBot(PayBot):
    def __init__(self):
        super().__init__()
        self.flags = []

    async def send_photo(self, uid, photo, caption=None, **kwargs):
        self.flags.append((uid, kwargs.get("disable_notification")))
        return await super().send_photo(uid, photo, caption, **kwargs)


def test_reminders_and_end_notices_are_silent_in_quiet_hours(store):
    hour = datetime.now().hour
    for uid in (1, 2, 3, 4):
        customer(store, uid)
        store.set_quiet(uid, *(((hour - 1) % 24, (hour + 2) % 24) if uid % 2 else (None, None)))
    for uid in (1, 2):
        userbot.billing.grant(uid, 30, 99, now() - timedelta(days=29, hours=23, minutes=30))
    for uid in (3, 4):
        userbot.billing.grant(uid, 1, 99, now() - timedelta(days=2))
    bot = QuietBot()
    run(Renewals(bot).sweep())
    assert sorted(bot.flags, key=lambda x: x[0]) == [(1, True), (2, None), (3, True), (3, True), (4, None), (4, None)]


def test_payment_service_message_stays_in_the_chat(store, monkeypatch):
    monkeypatch.setattr(settings, "webapp_url", "https://app.test/", raising=False)
    uid = customer(store)
    run(payment(Message(uid)))
    assert userbot.service_messages[uid] == [501] and 500 not in store.service_ids()[uid]
    run(payment(Message(uid), "c9", "sub:forever"))
    assert 500 not in userbot.service_messages[uid] and 500 not in store.service_ids()[uid]


def test_fresh_day_trial_shows_one_day_left(store):
    uid = customer(store)
    userbot.billing.set_trial_hours(24)
    userbot.billing.start_trial(uid, now())
    assert webapp.sub_info(uid)["days_left"] == 1
    userbot.billing.pay("c", "p", uid, "week", 1, "RUB", now())
    assert webapp.sub_info(uid)["days_left"] == 8


def test_late_payment_with_an_already_used_code_is_not_counted_again():
    _, b = books()
    b.add_promo("ONCE", 20, 2)
    b.pay("c1", "p", 1, "week", 1, "RUB", NOW, promo="ONCE", percent=20)
    b.pay("c2", "p", 1, "week", 1, "RUB", NOW + timedelta(minutes=1), promo="once", percent=20)
    assert b.promos()[0][3] == 1 and b.reserve_promo("ONCE", 2, NOW)
    assert b.release_promos(NOW + timedelta(minutes=31)) == 1 and b.reserve_promo("ONCE", 2, NOW + timedelta(minutes=32))
    b.pay("c3", "p", 2, "week", 1, "RUB", NOW + timedelta(minutes=33), promo="ONCE", percent=20)
    b.pay("c4", "p", 2, "week", 1, "RUB", NOW + timedelta(minutes=34), promo="ONCE", percent=20)
    assert b.promos()[0][3] == 2 and b.promo_users() == {1: ["ONCE"], 2: ["ONCE"]}
    assert b.db.execute("SELECT user_id, charge_id FROM promo_uses ORDER BY user_id").fetchall() == [(1, "c1"), (2, "c3")]


def test_held_discount_survives_the_code_ending_before_the_payment(store, token, owner):
    _, b = books()
    b.add_promo("SOON", 30, 0, NOW + timedelta(minutes=1))
    assert b.reserve_promo("SOON", 1, NOW)
    later = NOW + timedelta(minutes=2)
    assert b.promo_percent("SOON", 1, later) == 30 and b.promo_percent("SOON", 2, later) is None
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("LATE", 50)
    payload = userbot.invoice_args(uid, "week", "LATE")["payload"]
    assert userbot.checkout_error(uid, payload, 25000, "RUB") is None
    userbot.billing.stop_promo("LATE")
    assert userbot.billing.promo_percent("LATE", uid, now()) == 50 and userbot.billing.promo_percent("LATE", 2, now()) is None
    m = Message(uid)
    run(payment(m, "c1", payload, 25000))
    assert any("Оплата" in text for _, text in m.bot.sent) and not any("Проверьте оплату" in text for _, text in m.bot.sent)
    sale = userbot.billing.revenue_rows()[0]
    assert (sale["promo"], sale["percent"]) == ("LATE", 50) and userbot.billing.promo_percent("LATE", uid, now()) is None


def test_retry_of_the_same_discount_invoice_reuses_its_hold(store, token):
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("RETRY", 20, 5)
    first = userbot.invoice_args(uid, "week", "retry")["payload"]
    second = userbot.invoice_args(uid, "week", "RETRY")["payload"]
    assert re.fullmatch(r"sub:week:search:RETRY::[0-9a-f]{8}", first) and first != second
    assert userbot.checkout_error(uid, first, 40000, "RUB") is None
    assert userbot.checkout_error(uid, first, 40000, "RUB") is None and userbot.billing.promos()[0][3] == 1
    assert userbot.checkout_error(uid, second, 40000, "RUB") == userbot.PROMO_BUSY and userbot.billing.promos()[0][3] == 1
    assert userbot.billing.promo_hold("RETRY", uid) == first.rsplit(":", 1)[1]
    assert userbot.checkout_error(uid, "sub:week:search:RETRY", 40000, "RUB") == userbot.PROMO_BUSY
    run(payment(Message(uid), "c1", first, 40000))
    assert userbot.checkout_error(uid, first, 40000, "RUB") == "Промокод больше не действует."
    assert userbot.billing.promos()[0][3] == 1 and userbot.billing.promo_users() == {uid: ["RETRY"]}
    sandbox = "sub:week:search:X:test:ab12cd34"
    assert userbot.parse_payload(sandbox) == ("week", "X") and userbot.sandbox_payload(sandbox)
    assert userbot.payload_hold(sandbox) == "ab12cd34" and userbot.payload_hold("sub:week:search:X::a-b") == ""


def test_retried_hold_lasts_another_half_hour():
    _, b = books()
    b.add_promo("KEEP", 10, 1)
    assert b.reserve_promo("KEEP", 1, NOW, "ab12") and b.promo_hold("KEEP", 1) == "ab12" and b.promo_users() == {}
    assert b.reserve_promo("KEEP", 1, NOW + timedelta(minutes=25), "ab12") and b.promos()[0][3] == 1
    assert not b.reserve_promo("KEEP", 1, NOW, "cd34") and not b.reserve_promo("KEEP", 1, NOW) and not b.reserve_promo("KEEP", 2, NOW, "ab12")
    assert b.release_promos(NOW + timedelta(minutes=40)) == 0 and b.promo_pending("KEEP", 1)
    assert b.release_promos(NOW + timedelta(minutes=56)) == 1 and b.promos()[0][3] == 0 and b.promo_hold("KEEP", 1) is None
    assert b.promo_percent("KEEP", 2, NOW) == 10


def test_guess_limits_keep_no_entry_without_a_miss_and_stay_bounded():
    limit = webapp.Throttle(2, 60, keys=3)
    assert not limit.busy("a", 0) and limit.hits == {}
    assert limit.hit("a", 0) and limit.hit("a", 1) and not limit.hit("a", 2) and limit.busy("a", 30)
    assert not limit.busy("a", 61.5) and limit.hits == {}
    for key in "bcde":
        assert limit.hit(key, 100)
    assert list(limit.hits) == ["c", "d", "e"]


def test_demo_sales_offer_only_supported_tax_systems():
    text = (webapp.ROOT / "app.js").read_text(encoding="utf-8")
    options = re.search(r"sno_options: \[([^\]]*)\]", text).group(1)
    assert [option.strip(" '") for option in options.split(",")] == list(RECEIPT_SNO)


def test_test_key_shows_payment_and_test_flag_to_customers(store, token, monkeypatch):
    from bot import webapp
    monkeypatch.setattr(userbot.billing, "payment_token", lambda: "123456789:TEST:abcd1234")
    monkeypatch.setattr(userbot.settings, "payment_token", "")
    monkeypatch.setattr(userbot.settings, "payment_currency", "RUB")
    userbot.billing.set_sales_open(True)
    uid = customer(store, 1)
    assert userbot.sandbox() and userbot.payments_on()
    view = webapp.me_view(uid)
    assert view["payments_on"] is True and view["test_payments"] is True
    monkeypatch.setattr(userbot.billing, "payment_token", lambda: "123456789:LIVE:abcd1234")
    view = webapp.me_view(uid)
    assert view["payments_on"] is True and view["test_payments"] is False
    monkeypatch.setattr(userbot.billing, "payment_token", lambda: "")
    view = webapp.me_view(uid)
    assert view["payments_on"] is False and view["test_payments"] is False


def test_app_shows_the_test_note_only_from_the_test_flag():
    text = (webapp.ROOT / "app.js").read_text(encoding="utf-8")
    assert "const testNote = (me.payments_on && me.test_payments) || (kassa.on && kassa.test);" in text and "testNote ?" in text
    assert text.count("🧪 Тестовый режим: оплата пробная, деньги не спишутся, подписка не включится.") == 1


class MarkupBot(PayBot):
    def __init__(self):
        super().__init__()
        self.markups = []

    async def send_photo(self, uid, photo, caption=None, **kwargs):
        self.markups.append(kwargs.get("reply_markup"))
        return await super().send_photo(uid, photo, caption, **kwargs)


def ending_soon_and_ended(store):
    soon, ended = customer(store, 1), customer(store, 2)
    userbot.billing.grant(soon, 30, 99, now() - timedelta(days=29, hours=23, minutes=30))
    userbot.billing.grant(ended, 1, 99, now() - timedelta(days=2))
    bot = MarkupBot()
    run(Renewals(bot).sweep())
    assert [uid for uid, _ in bot.sent] == [soon, ended, ended]
    return bot


@pytest.mark.parametrize("sales_open", [False, True])
def test_reminder_and_end_notice_open_the_subscription_tab(store, monkeypatch, sales_open):
    monkeypatch.setattr(settings, "webapp_url", "https://app.test/", raising=False)
    userbot.billing.set_sales_open(sales_open)
    bot = ending_soon_and_ended(store)
    remind, ended = bot.sent[0][1], bot.sent[1][1]
    remind_button, ended_button = bot.markups[0].inline_keyboard[0][0], bot.markups[1].inline_keyboard[0][0]
    assert "Подписка закончится через час" in remind and "Подписка закончилась" in ended
    assert remind_button.web_app.url.endswith("&go=subscription") and ended_button.web_app.url.endswith("&go=subscription")
    assert remind_button.web_app.url.startswith("https://app.test/?v=") and remind_button.callback_data is None
    if sales_open:
        assert "Продлите" in remind and "промокод" not in remind and "промокод" not in ended
        assert (remind_button.text, ended_button.text) == ("🔄 Продлить", "💳 Продлить в приложении")
    else:
        assert "Продлите" not in remind and "Есть промокод на дни? Введите его во вкладке «Подписка»." in remind
        assert "Продлите" not in ended and "Есть промокод на дни" in ended
        assert (remind_button.text, ended_button.text) == ("📱 Открыть приложение", "📱 Открыть приложение")


def test_reminder_without_the_app_opens_the_chat_subscription_screen(store, monkeypatch):
    monkeypatch.setattr(settings, "webapp_url", "", raising=False)
    bot = ending_soon_and_ended(store)
    remind_button = bot.markups[0].inline_keyboard[0][0]
    assert remind_button.callback_data == "um:sub" and remind_button.text == "💳 Подписка"
    assert "Продлите" not in bot.sent[0][1] and "промокод" not in bot.sent[0][1] and bot.sent[0][1].endswith(".")
    assert bot.markups[1] is None
    text = userbot.sub_view(2)[0]
    assert text.startswith("<b>💳 Подписки нет</b>") and "Подписки скоро" in text and "продолжает работать" not in text
    userbot.billing.set_sales_open(True)
    bot = MarkupBot()
    run(userbot.remind(bot, 1, "hour", now()))
    assert bot.markups[0].inline_keyboard[0][0].text == "🔄 Продлить" and "Продлите" in bot.sent[0][1]


def test_chat_soon_screen_shows_the_own_status(store):
    uid, tester = customer(store, 1), customer(store, 2)
    userbot.billing.grant(uid, 5, 99, now())
    store.grant(tester, 10, now())
    assert "<b>💳 Подписка до " in userbot.sub_view(uid)[0] and "Подписки скоро" in userbot.sub_view(uid)[0]
    assert "<b>🔑 Доступ до " in userbot.sub_view(tester)[0]


def test_invited_access_ended_subscription_and_ended_trial_in_the_app(store):
    tester, forever, paid, trial = customer(store, 1), customer(store, 2), customer(store, 3), customer(store, 4)
    until = store.grant(tester, 5, now())
    store.grant(forever, None, now())
    info = webapp.sub_info(tester)
    assert info["status"] == "tester" and info["ends_at"] == until.isoformat(timespec="seconds")
    assert (info["days_left"], info["hours_left"]) == (5, 120) and "ended_at" not in info
    assert webapp.sub_info(forever)["ends_at"] is None and webapp.sub_info(forever)["days_left"] == 0
    userbot.billing.pay("c1", "p", paid, "week", 1, "RUB", now() - timedelta(days=10))
    userbot.billing.set_trial_hours(24)
    userbot.billing.start_trial(trial, now() - timedelta(days=2))
    ended = webapp.sub_info(paid)
    assert ended["status"] == "none" and ended["ends_at"] is None
    assert ended["ended_at"] == userbot.billing.get(paid).ends_at.isoformat() and ended["ended_trial"] is False
    assert webapp.sub_info(trial)["ended_trial"] is True and webapp.sub_info(trial)["status"] == "none"
    assert webapp.sub_info(customer(store, 5)) == {"status": "none", "ends_at": None, "days_left": 0, "hours_left": 0}


def test_hours_left_next_to_the_rounded_up_days(store):
    short, fresh = customer(store, 1), customer(store, 2)
    userbot.billing.set_trial_hours(24)
    userbot.billing.start_trial(short, now() - timedelta(hours=21, minutes=30))
    userbot.billing.start_trial(fresh, now())
    assert (webapp.sub_info(short)["days_left"], webapp.sub_info(short)["hours_left"]) == (1, 3)
    assert (webapp.sub_info(fresh)["days_left"], webapp.sub_info(fresh)["hours_left"]) == (1, 24)


