import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta

import pytest

from bot import consent, control, userbot
from bot.billing import REFERRAL_DAYS, Billing
from bot.config import settings
from bot.fanout import Fanout
from test_city_plan import LIVE_KEY
from test_paywall import PayBot, customer, token  # noqa: F401
from test_refunds_erasures import ADMIN, refund_case, covers  # noqa: F401
from test_support import GUEST, HELPER, call, desk  # noqa: F401
from test_userbot import Callback, Message, run, store  # noqa: F401
from test_webapp import api, head  # noqa: F401


def stamp(moment):
    return moment.isoformat(timespec="seconds")


@pytest.mark.asyncio
async def test_refund_date_is_the_first_message_after_the_last_staff_reply(covers):
    client, tg = await refund_case(covers, {HELPER})
    now, db = datetime.now(), userbot.tickets.db
    db.execute("UPDATE support_tickets SET created_at=? WHERE id=1", (stamp(now - timedelta(days=9)),))
    db.execute("UPDATE support_messages SET created_at=? WHERE ticket_id=1", (stamp(now - timedelta(days=9)),))
    db.execute("INSERT INTO support_messages(ticket_id, author_id, role, text, created_at) VALUES(1, ?, 'staff', 'Ответ', ?)",
               (HELPER, stamp(now - timedelta(days=8))))
    db.execute("INSERT INTO support_messages(ticket_id, author_id, role, text, created_at) VALUES(1, ?, 'user', 'Верните', ?)",
               (GUEST, stamp(now - timedelta(days=2))))
    status, view = await call(client, "GET", f"{ADMIN}/1", HELPER)
    assert view["refund"]["items"][0]["left_days"] == 22 and view["refund"]["total"] == 219


@pytest.mark.asyncio
async def test_closed_refund_ticket_cannot_be_refunded(covers):
    client, tg = await refund_case(covers, {HELPER})
    userbot.tickets.db.execute("UPDATE support_tickets SET status='closed' WHERE id=1")
    status, view = await call(client, "GET", f"{ADMIN}/1", HELPER)
    assert view["refund"]["can"] is False
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {})
    assert status == 400 and "закрыто" in data["error"]
    assert userbot.users.db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 0


def test_refund_takes_the_friend_bonus_back_from_the_referrer():
    billing = Billing(sqlite3.connect(":memory:"))
    now = datetime(2026, 11, 17, 12, 0)
    billing.pay("a", "pa", 1, "month", 29900, "RUB", now - timedelta(days=1))
    before = billing.get(1).ends_at
    assert billing.set_referrer(2, 1, now)
    billing.pay("b", "pb", 2, "week", 15900, "RUB", now)
    billing.reward_referral(2, now)
    assert billing.get(1).ends_at == before + timedelta(days=REFERRAL_DAYS)
    billing.record_refund(2, 159, ["b"], 99, now, None)
    assert billing.get(1).ends_at == before
    assert billing.db.execute("SELECT rewarded FROM referrals WHERE user_id=2").fetchone()[0] == 2
    assert billing.referral_counts(1) == (1, 0)
    billing.pay("c", "pc", 2, "week", 15900, "RUB", now + timedelta(hours=1))
    assert billing.reward_referral(2, now + timedelta(hours=1)) is None and billing.get(1).ends_at == before
    notices = billing.db.execute("SELECT user_id FROM subscription_notices").fetchall()
    assert notices == [(2,)]


@pytest.mark.asks_consent
def test_chat_payment_needs_the_consent_and_the_trial_does_not(store, token, monkeypatch):
    monkeypatch.setattr(settings, "webapp_url", "https://example.com/")
    uid = customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_trial_hours(24)
    userbot.billing.set_setting("payment_token", LIVE_KEY)
    payload = userbot.invoice_args(uid, "week", "")["payload"]
    assert userbot.checkout_error(uid, payload, 15900, "RUB") == consent.PAY_IN_APP
    m = Message(uid)
    m.bot = PayBot()
    c = Callback(m, "pay:week")
    c.bot = m.bot
    run(userbot.cb_pay(c))
    assert m.bot.invoices == [] and c.answers[-1] == (consent.PAY_IN_APP, {"show_alert": True})
    assert m.bot.sent[-1] == (uid, consent.PAY_IN_APP)
    c = Callback(Message(uid), "trial:")
    run(userbot.cb_trial(c))
    assert "Пробный период до" in c.answers[-1][0] and userbot.billing.get(uid)
    store.accept_consent(uid, "pd", datetime.now())
    assert userbot.checkout_error(uid, payload, 15900, "RUB") is None
    m = Message(uid)
    m.bot = PayBot()
    c = Callback(m, "pay:week")
    c.bot = m.bot
    run(userbot.cb_pay(c))
    assert len(m.bot.invoices) == 1


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_consent_with_a_nested_list_is_a_bad_request_not_a_crash(api, caplog):
    client, _, _ = api
    with caplog.at_level(logging.ERROR):
        answer = await client.post("/api/consent", headers=head(7), json={"kinds": [[1]]})
    assert answer.status == 400 and not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_quiet_fanout_keeps_ids_out_of_the_log(caplog):
    class Broken:
        async def send_message(self, *args, **kwargs):
            raise RuntimeError("нет")

    with caplog.at_level(logging.WARNING):
        asyncio.run(Fanout(Broken(), rate=0, per_chat=0, quiet=True).send(555777, None, "текст"))
        asyncio.run(Fanout(Broken(), rate=0, per_chat=0).send(555888, None, "текст"))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "555777" not in text and "получатель" in text and "555888" in text


class Saying:
    def __init__(self):
        self.said = 0

    async def answer(self, text, **kwargs):
        self.said += 1
        raise RuntimeError("telegram недоступен")


class Blocked:
    proxy = "http://p.example:1"

    async def ip_blocked(self):
        return True


class Remote:
    async def unblock(self, browser):
        return "IP сменён"


def test_browser_unblock_survives_a_failed_message():
    chat = Saying()
    assert asyncio.run(control.unblock_screen(chat, Remote(), Blocked())) == "IP сменён\n" and chat.said == 1
