import logging
import time
from collections.abc import Callable
from contextlib import suppress

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message

from bot import control

log = logging.getLogger(__name__)
RATE_SEC = 0.7
BURST = 5
KEEP = 10_000
SPARE_RATE = 5.0
SPARE_BURST = 5.0
DROP_LOG_SEC = 60
FIRST_SEC = 600
BUY = ("pay:",)
BUY_RATE = 3.0
BUY_BURST = 20.0
BUY_FIRST_SEC = 60
BLOCKED_NOTE_SEC = 24 * 3600
BLOCKED_TEXT = "⛔ Доступ к боту закрыт."
PAID, FREE, BLOCKED = "paid", "free", "blocked"


def private(event) -> bool:
    chat = event.chat if isinstance(event, Message) else getattr(getattr(event, "message", None), "chat", None)
    return getattr(chat, "type", None) == "private"


class FloodGuard(BaseMiddleware):
    def __init__(self, rate_sec: float = RATE_SEC, burst: int = BURST, clock: Callable[[], float] = time.monotonic,
                 standing: Callable[[int], str] | None = None, spare_rate: float = SPARE_RATE):
        self.rate_sec, self.burst, self.clock, self.standing, self.spare_rate = rate_sec, burst, clock, standing, spare_rate
        self.buckets: dict[int, tuple[float, float]] = {}
        self.spare, self.spare_at = SPARE_BURST, clock()
        self.buy, self.buy_at = BUY_BURST, clock()
        self.buyers: dict[int, float] = {}
        self.noted: dict[int, float] = {}
        self.first: dict[int, float] = {}
        self.dropped, self.logged = 0, float("-inf")

    def allow(self, uid: int) -> bool:
        now = self.clock()
        if len(self.buckets) > KEEP:
            self.prune(now)
        tokens, last = self.buckets.get(uid, (self.burst, now))
        tokens = min(self.burst, tokens + (now - last) / self.rate_sec)
        allowed = tokens >= 1
        self.buckets[uid] = (tokens - 1 if allowed else tokens, now)
        return allowed

    def prune(self, now: float) -> None:
        full = self.burst * self.rate_sec
        self.buckets = {uid: (tokens, last) for uid, (tokens, last) in self.buckets.items() if now - last < full}

    def spend(self) -> bool:
        now = self.clock()
        self.spare = min(SPARE_BURST, self.spare + (now - self.spare_at) * self.spare_rate)
        self.spare_at = now
        if self.spare < 1:
            return False
        self.spare -= 1
        return True

    def first_buy(self, uid: int) -> bool:
        now = self.clock()
        if now - self.buyers.get(uid, float("-inf")) < BUY_FIRST_SEC:
            return False
        if len(self.buyers) > KEEP:
            self.buyers = {k: t for k, t in self.buyers.items() if now - t < BUY_FIRST_SEC}
        self.buyers[uid] = now
        return True

    def spend_buy(self) -> bool:
        now = self.clock()
        self.buy = min(BUY_BURST, self.buy + (now - self.buy_at) * BUY_RATE)
        self.buy_at = now
        if self.buy < 1:
            return False
        self.buy -= 1
        return True

    def drop(self) -> None:
        now = self.clock()
        self.dropped += 1
        if now - self.logged >= DROP_LOG_SEC:
            log.warning("Людям без подписки бот отвечает не больше %s раз в секунду, без ответа оставлено сообщений: %s",
                        f"{self.spare_rate:g}", self.dropped)
            self.dropped, self.logged = 0, now

    def note_due(self, uid: int) -> bool:
        now = self.clock()
        if now - self.noted.get(uid, float("-inf")) < BLOCKED_NOTE_SEC:
            return False
        if len(self.noted) > KEEP:
            self.noted = {k: t for k, t in self.noted.items() if now - t < BLOCKED_NOTE_SEC}
        return True

    def first_contact(self, uid: int) -> bool:
        now = self.clock()
        if now - self.first.get(uid, float("-inf")) < FIRST_SEC:
            return False
        if len(self.first) > KEEP:
            self.first = {k: t for k, t in self.first.items() if now - t < FIRST_SEC}
        self.first[uid] = now
        return True

    async def gate(self, event, uid: int) -> bool:
        kind = self.standing(uid)
        if kind == PAID:
            return True
        if kind == BLOCKED:
            if isinstance(event, Message) and self.note_due(uid) and self.spend():
                self.noted[uid] = self.clock()
                with suppress(Exception):
                    await event.answer(BLOCKED_TEXT)
            return False
        if isinstance(event, CallbackQuery) and (event.data or "").startswith(BUY):
            if self.first_buy(uid) or self.spend_buy():
                return True
            self.drop()
            return False
        if self.first_contact(uid) or self.spend():
            return True
        self.drop()
        return False

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if (user is None or isinstance(event, Message) and event.successful_payment
                or control.is_admin(user.id)):
            return await handler(event, data)
        if self.allow(user.id) and (self.standing is None or not private(event) or await self.gate(event, user.id)):
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            with suppress(Exception):
                await event.answer()
        return None
