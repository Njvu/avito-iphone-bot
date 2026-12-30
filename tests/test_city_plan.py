import json
import sqlite3
from datetime import timedelta
from types import SimpleNamespace

import pytest

from bot import userbot
from bot.billing import PLAN_TITLE, PLANS, START_PRICES, Billing, plan_title
from bot.config import settings
from bot.matching import Filters
from bot.users import Users
from test_paywall import PayBot, customer, now, payment, token  # noqa: F401
from test_userbot import Callback, Message, run, store  # noqa: F401

LIVE_KEY = "123456789:LIVE:abcd1234"
TEST_KEY = "123456789:TEST:abcd1234"


@pytest.fixture(autouse=True)
def _no_live_status(monkeypatch):
    monkeypatch.setattr(userbot, "live_id", lambda: None)


def test_one_plan_with_three_terms_and_start_prices():
    b = Billing(sqlite3.connect(":memory:"))
    assert PLAN_TITLE == "Поиск объявлений" and list(PLANS) == ["day", "week", "month"]
    assert {plan: b.price(plan) for plan in PLANS} == {"day": 49, "week": 159, "month": 299} == START_PRICES
    assert b.price("two") is None and plan_title("two") == "2 месяца" and plan_title("month") == "1 месяц"


def test_old_prices_are_replaced_once_and_new_ones_are_kept():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE billing_settings (key TEXT PRIMARY KEY, value TEXT)")
    db.executemany("INSERT INTO billing_settings VALUES(?,?)",
                   [("price_day", "79"), ("price_day_pro", "129"), ("price_two", "1699"), ("sales_open", "0")])
    b = Billing(db)
    assert b.price("day") == 49 and b.setting("price_day_pro") is None and b.setting("price_two") is None
    assert b.setting("sales_open") == "0"
    b.set_price("day", 59)
    assert Billing(db).price("day") == 59


def test_subscriber_and_admin_both_get_one_search(store):
    uid = customer(store, 1)
    for n in range(12):
        store.add_search(uid, f"П{n}", Filters(cities=frozenset({"krasnodar"})))
    userbot.billing.pay("c1", "p", uid, "week", 15900, "RUB", now())
    found = {person: f for person, f, _ in store.recipients(set())}
    assert len(store.searches(uid)) == 13 and found[uid] == Filters(cities=frozenset({"krasnodar"}))
    found = {person: f for person, f, _ in store.recipients({uid})}
    assert found[uid] == Filters(cities=frozenset({"krasnodar"})) and len(store.searches(uid)) == 13


def test_invoice_is_one_plan_in_rubles_with_a_receipt(store, token):
    uid = customer(store, 1)
    userbot.billing.set_setting("payment_token", LIVE_KEY)
    userbot.billing.set_setting("receipt_sno", "usn_income")
    args = userbot.invoice_args(uid, "month", "")
    assert args["title"] == "Поиск объявлений: 1 месяц" and args["currency"] == "RUB" and args["provider_token"] == LIVE_KEY
    assert args["prices"][0].amount == 29900 and args["payload"] == "sub:month:search:"
    receipt = json.loads(args["provider_data"])["Receipt"]
    assert receipt["sno"] == "usn_income" and receipt["items"][0]["sum"] == 299
    assert receipt["items"][0]["name"] == "Поиск объявлений: 1 месяц"


@pytest.mark.parametrize("plan, kopecks, days", [("day", 4900, 1), ("week", 15900, 7), ("month", 29900, 30)])
def test_paid_invoice_extends_the_subscription_by_its_term(store, token, plan, kopecks, days):
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_setting("payment_token", LIVE_KEY)
    payload = userbot.invoice_args(uid, plan, "")["payload"]
    assert userbot.checkout_error(uid, payload, kopecks, "RUB") is None
    assert userbot.checkout_error(uid, payload, kopecks - 100, "RUB") == userbot.PRICE_CHANGED
    start = now().replace(microsecond=0)
    run(payment(Message(uid), "r1", payload, kopecks))
    first = userbot.billing.get(uid).ends_at
    assert timedelta(days=days) <= first - start < timedelta(days=days, minutes=1)
    run(payment(Message(uid), "r2", payload, kopecks))
    assert userbot.billing.get(uid).ends_at - first == timedelta(days=days)
    rows = userbot.billing.revenue_rows()
    assert [(r["plan"], r["amount"], r["currency"]) for r in rows] == [(plan, kopecks, "RUB")] * 2 and "tier" not in rows[0]


def test_old_payload_still_works_and_removed_term_is_refused(store, token):
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    assert userbot.parse_payload("sub:week:base:") == ("week", "")
    assert userbot.checkout_error(uid, "sub:week:pro:", 15900, "RUB") is None
    assert userbot.checkout_error(uid, "sub:two:base:", 169900, "RUB") == userbot.PRICE_CHANGED


def test_test_key_gives_nobody_real_days(store, token):
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_setting("payment_token", TEST_KEY)
    m = Message(uid)
    m.bot = PayBot()
    c = Callback(m, "pay:week")
    c.bot = m.bot
    run(userbot.cb_pay(c))
    assert len(m.bot.invoices) == 1 and m.bot.invoices[0][1].endswith(":test")
    payload = userbot.invoice_args(uid, "week", "")["payload"]
    assert payload.endswith(":test") and userbot.checkout_error(uid, payload, 15900, "RUB") is None
    paid = Message(uid)
    run(payment(paid, "t1", payload, 15900))
    assert userbot.billing.get(uid) is None and userbot.billing.payments() == []
    assert "тестовая" in paid.photos[-1][1]
    run(payment(Message(99), "t2", payload, 15900))
    assert userbot.billing.get(99) is None and userbot.billing.revenue_rows() == []


def test_set_price_takes_a_term_and_rubles_only(store, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {99})
    m = Message(99)
    run(userbot.cmd_set_price(m, SimpleNamespace(args="day 59")))
    assert userbot.billing.price("day") == 59 and "Поиск объявлений" in m.answers[-1][0]
    run(userbot.cmd_set_price(m, SimpleNamespace(args="day 99 pro")))
    run(userbot.cmd_set_price(m, SimpleNamespace(args="two 99")))
    assert userbot.billing.price("day") == 59 and m.answers[-1][0].startswith("Формат: /set_price day 49")


def test_users_store_city_column():
    users = Users(sqlite3.connect(":memory:"))
    users.touch(1, "Имя", "")
    assert users.city(1) is None and users.city(404) is None
    users.set_city(1, "krasnodar")
    assert users.city(1) == "krasnodar"
