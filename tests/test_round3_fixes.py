from datetime import datetime, timedelta

from bot import control, forget, userbot
from bot.flood import BUY_BURST, BUY_RATE, FREE, FloodGuard
from test_flood_budget import Clock, Press, feed, message, person
from test_userbot import store  # noqa: F401


def buy(uid, n):
    return Press(id=f"b{uid}_{n}", from_user=person(uid), chat_instance="c", data="pay:month", message=message(uid, 1))


def test_repeated_pay_presses_share_a_small_budget_but_a_first_press_always_passes(monkeypatch):
    monkeypatch.setattr(control, "is_admin", lambda uid: False)
    clock = Clock()
    guard = FloodGuard(clock=clock, standing=lambda uid: FREE)
    first = [buy(uid, 0) for uid in range(600, 640)]
    assert len(feed(guard, first)) == 40
    repeated = [buy(uid, n) for n in (1, 2) for uid in range(600, 640)]
    assert len(feed(guard, repeated)) == int(BUY_BURST)
    assert feed(guard, [buy(777, 0)]) == [777]
    clock.now += 1
    assert len(feed(guard, [buy(uid, 9) for uid in range(600, 640)])) == int(BUY_RATE)


def test_erased_person_does_not_get_the_app_back_through_the_placeholder(store):
    now = datetime.now()
    for uid in (31, 32):
        store.touch(uid, "", "")
        store.set_role(uid, "guest")
    db = userbot.billing.db
    forget.stub(db, forget.tables(db), 31, now)
    userbot.billing.grant(32, 1, 99, now - timedelta(days=10))
    assert userbot.billing.get(31).placeholder and not userbot.billing.get(32).placeholder
    assert not userbot.has_access(31) and userbot.has_access(32)
