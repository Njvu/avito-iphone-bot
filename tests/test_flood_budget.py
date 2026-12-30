import asyncio
import inspect
import logging
from datetime import datetime

from aiogram.types import CallbackQuery, Chat, SuccessfulPayment, User
from aiogram.types import Message as TgMessage

import bot.__main__ as ui
from bot import control, userbot
from bot.flood import BLOCKED, BLOCKED_TEXT, FREE, PAID, FloodGuard
from bot.users import SERVICE_KEEP
from test_userbot import store  # noqa: F401

SAID: list[tuple[int, str]] = []
PRESSED: list[str] = []


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Said(TgMessage):
    async def answer(self, text, **kwargs):
        SAID.append((self.chat.id, text))


class Press(CallbackQuery):
    async def answer(self, *args, **kwargs):
        PRESSED.append(self.id)


def person(uid):
    return User(id=uid, is_bot=False, first_name="Тест")


def message(uid, n, chat="private", paid=False):
    payment = SuccessfulPayment(currency="RUB", total_amount=100, invoice_payload="sub:day::",
                                telegram_payment_charge_id="c", provider_payment_charge_id="p") if paid else None
    return Said(message_id=n, date=datetime.now(), chat=Chat(id=uid if chat == "private" else -100500, type=chat),
                from_user=person(uid), text="/terms", successful_payment=payment)


def press(uid, key):
    return Press(id=key, from_user=person(uid), chat_instance="c", data="um:home",
                 message=message(uid, 1))


def feed(guard, events):
    handled = []

    async def handler(event, data):
        handled.append(event.from_user.id)

    async def go():
        for event in events:
            await guard(handler, event, {})

    asyncio.run(go())
    return handled


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "bot.flood"]


def test_people_without_subscription_share_five_replies_a_second(monkeypatch, caplog):
    monkeypatch.setattr(control, "is_admin", lambda uid: uid == 99)
    clock = Clock()
    guard = FloodGuard(clock=clock, standing=lambda uid: PAID if uid in (1, 2) else FREE)
    for uid in [*range(100, 120), *range(200, 210), 300, *range(400, 406)]:
        guard.first[uid] = clock.now
    with caplog.at_level(logging.WARNING, logger="bot.flood"):
        assert feed(guard, [message(uid, uid) for uid in range(100, 120)]) == list(range(100, 105))
        assert feed(guard, [*(message(1, n) for n in range(5)), message(99, 7), message(2, 8)]) == [1] * 5 + [99, 2]
        assert feed(guard, [message(130, 9, paid=True), message(140, 10, chat="supergroup")]) == [130, 140]
        assert len(warnings(caplog)) == 1 and warnings(caplog)[0].endswith("сообщений: 1")
        clock.now += 1
        assert feed(guard, [message(uid, uid) for uid in range(200, 210)]) == list(range(200, 205))
        clock.now += 30
        assert feed(guard, [message(300, 1)]) == [300] and len(warnings(caplog)) == 1
        clock.now += 30
        assert feed(guard, [message(uid, uid) for uid in range(400, 406)]) == list(range(400, 405))
    assert len(warnings(caplog)) == 2 and warnings(caplog)[1].endswith("сообщений: 20")


def test_dropped_buttons_of_people_without_subscription_are_answered_silently(monkeypatch):
    monkeypatch.setattr(control, "is_admin", lambda uid: False)
    PRESSED.clear()
    guard = FloodGuard(clock=Clock(), standing=lambda uid: FREE)
    guard.first.update({uid: guard.clock() for uid in range(10, 17)})
    assert feed(guard, [press(uid, f"p{uid}") for uid in range(10, 17)]) == list(range(10, 15))
    assert PRESSED == ["p15", "p16"]


def test_first_contact_and_buy_buttons_never_wait_for_the_shared_budget(monkeypatch):
    monkeypatch.setattr(control, "is_admin", lambda uid: False)
    clock = Clock()
    guard = FloodGuard(clock=clock, standing=lambda uid: FREE)
    assert feed(guard, [message(uid, uid) for uid in range(500, 560)]) == list(range(500, 560))
    assert feed(guard, [message(uid, uid) for uid in range(500, 520)]) == list(range(500, 505))
    buy = [Press(id=f"b{uid}", from_user=person(uid), chat_instance="c", data="pay:month", message=message(uid, 1))
           for uid in range(505, 520)]
    assert feed(guard, buy) == list(range(505, 520))
    clock.now += 601
    assert feed(guard, [message(uid, uid) for uid in range(520, 540)]) == list(range(520, 540))


def test_blocked_person_gets_one_short_text_a_day_and_nothing_else(monkeypatch):
    monkeypatch.setattr(control, "is_admin", lambda uid: False)
    SAID.clear()
    PRESSED.clear()
    clock = Clock()
    guard = FloodGuard(clock=clock, standing=lambda uid: BLOCKED if uid == 3 else PAID)
    assert feed(guard, [message(3, 1), message(3, 2), press(3, "b1")]) == []
    assert SAID == [(3, BLOCKED_TEXT)] and PRESSED == ["b1"]
    clock.now += 23 * 3600
    assert feed(guard, [message(3, 3)]) == [] and len(SAID) == 1
    clock.now += 3600
    assert feed(guard, [message(3, 4), message(3, 5)]) == [] and SAID == [(3, BLOCKED_TEXT)] * 2
    assert feed(guard, [message(3, 6, paid=True), message(4, 7)]) == [3, 4]


def test_blocked_notes_also_respect_the_shared_budget(monkeypatch):
    monkeypatch.setattr(control, "is_admin", lambda uid: False)
    SAID.clear()
    guard = FloodGuard(clock=Clock(), standing=lambda uid: BLOCKED)
    assert feed(guard, [message(uid, uid) for uid in range(500, 520)]) == []
    assert [uid for uid, _ in SAID] == list(range(500, 505))


def test_standing_tells_blocked_paying_and_free_people_apart(store):
    store.touch(5, "Гость", "")
    store.set_role(6, "tester")
    store.set_role(7, "blocked")
    assert [userbot.standing(uid) for uid in (5, 6, 7, 99, 404)] == [FREE, PAID, BLOCKED, PAID, FREE]
    store.set_role(99, "blocked")
    assert userbot.standing(99) == BLOCKED


def test_bot_passes_standing_to_the_flood_guard():
    assert "FloodGuard(standing=userbot.standing)" in inspect.getsource(ui.serve)


def table(store, uid):
    return [r[0] for r in store.db.execute("SELECT message_id FROM service_messages WHERE user_id=? ORDER BY rowid", (uid,))]


def test_service_messages_keep_only_the_last_twenty_per_person(store):
    for uid in (5, 99):
        store.touch(uid, "Имя", "nick")
    for n in range(1, 31):
        userbot.remember(5, n)
    userbot.remember(5, 31, 32)
    assert userbot.service_messages[5] == list(range(13, 33)) and table(store, 5) == list(range(13, 33))
    assert len(table(store, 5)) == SERVICE_KEEP == 20
    for n in range(1, 31):
        userbot.remember(99, n)
    assert userbot.service_messages[99] == list(range(1, 31)) and table(store, 99) == list(range(1, 31))


def test_service_messages_left_from_before_are_trimmed_on_start(store):
    store.db.executemany("INSERT INTO service_messages VALUES(?,?)", [(6, n) for n in range(1, 41)])
    store.db.executemany("INSERT INTO service_messages VALUES(?,?)", [(99, n) for n in range(1, 41)])
    store.db.commit()
    userbot.setup(store, lambda: {99})
    assert userbot.service_messages[6] == list(range(21, 41)) and table(store, 6) == list(range(21, 41))
    assert userbot.service_messages[99] == list(range(1, 41)) and len(table(store, 99)) == 40
