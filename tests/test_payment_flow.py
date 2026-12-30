from datetime import datetime

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerPreCheckoutQuery
from aiogram.types import Chat, Message, PreCheckoutQuery, SuccessfulPayment, Update, User

from bot import userbot
from bot.config import settings
from bot.matching import Filters
from test_userbot import store  # noqa: F401

PERSON = User(id=1, is_bot=False, first_name="Имя")
CHAT = Chat(id=1, type="private")


class Session(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, AnswerPreCheckoutQuery):
            return True
        return Message(message_id=len(self.calls) + 10, date=datetime.now(), chat=CHAT)

    async def stream_content(self, *args, **kwargs):
        yield b""


@pytest.fixture
def flow(store, monkeypatch):
    monkeypatch.setattr(settings, "payment_token", "test-token", raising=False)
    monkeypatch.setattr(settings, "payment_currency", "RUB", raising=False)
    store.touch(1, "Имя", "")
    store.save_filters(1, Filters(cities=frozenset({"krasnodar"})))
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    dp = Dispatcher()
    dp.include_router(userbot.router)
    bot = Bot("1:test", session=Session())
    yield dp, bot, store
    userbot.router._parent_router = None


def query(amount=50000):
    return Update(update_id=1, pre_checkout_query=PreCheckoutQuery(
        id="q", from_user=PERSON, currency="RUB", total_amount=amount, invoice_payload="sub:week"))


def payment(charge="tg-1", update_id=2):
    paid = SuccessfulPayment(currency="RUB", total_amount=50000, invoice_payload="sub:week",
                             telegram_payment_charge_id=charge, provider_payment_charge_id="rk-1")
    return Update(update_id=update_id, message=Message(message_id=7, date=datetime.now(), chat=CHAT, from_user=PERSON,
                                                       successful_payment=paid))


@pytest.mark.asyncio
async def test_real_updates_go_through_checkout_and_payment_once(flow):
    dp, bot, users = flow
    await dp.feed_update(bot, query())
    answer = bot.session.calls[-1]
    assert isinstance(answer, AnswerPreCheckoutQuery) and answer.ok is True
    await dp.feed_update(bot, query(amount=1))
    assert bot.session.calls[-1].ok is False and bot.session.calls[-1].error_message
    await dp.feed_update(bot, payment())
    ends = userbot.billing.get(1).ends_at
    assert userbot.receives(1) and [r[0] for r in users.recipients(set())] == [1]
    await dp.feed_update(bot, payment(update_id=3))
    assert userbot.billing.get(1).ends_at == ends and len(userbot.billing.payments()) == 1
    assert userbot.billing.payments()[0][5:7] == ("tg-1", "rk-1")
