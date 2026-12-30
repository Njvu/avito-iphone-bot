import logging
import time
from collections.abc import Callable
from contextlib import suppress

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery

from bot import control

log = logging.getLogger(__name__)
RATE_SEC = 0.7
BURST = 5
KEEP = 10_000
SPARE_RATE = 5.0
SPARE_BURST = 5.0
DROP_LOG_SEC = 60


class FloodGuard(BaseMiddleware):
    def __init__(self, rate_sec: float = RATE_SEC, burst: int = BURST, clock: Callable[[], float] = time.monotonic,
                 spare_rate: float = SPARE_RATE):
        self.rate_sec, self.burst, self.clock, self.spare_rate = rate_sec, burst, clock, spare_rate
        self.buckets: dict[int, tuple[float, float]] = {}
        self.spare, self.spare_at = SPARE_BURST, clock()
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
            self.drop(now)
            return False
        self.spare -= 1
        return True

    def drop(self, now: float) -> None:
        self.dropped += 1
        if now - self.logged >= DROP_LOG_SEC:
            log.warning("Чужим людям бот отвечает не больше %s раз в секунду, без ответа оставлено сообщений: %s",
                        f"{self.spare_rate:g}", self.dropped)
            self.dropped, self.logged = 0, now

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user is None or control.is_admin(user.id):
            return await handler(event, data)
        if self.allow(user.id) and self.spend():
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            with suppress(Exception):
                await event.answer()
        return None
