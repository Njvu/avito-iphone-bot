import asyncio
import logging
import statistics
import time
from collections import Counter
from urllib.parse import urlsplit

from bot.avito import Blocked, Unavailable, search_url
from bot.catalog import RUSSIA, RUSSIA_SLUG, catalog_path, parse_catalog
from bot.monitor import LIST_FAILURES_BEFORE_HTML

log = logging.getLogger(__name__)

FRESH_SEC = 900
MAX_FAILURES = 10
MAX_BLOCKS = 6
HOLD_MARGIN_SEC = 60


def city(url: str) -> str:
    parts = urlsplit(url).path.split("/")
    return parts[1] if len(parts) > 2 else "?"


class RussiaScan:
    def __init__(self, monitor, minutes: int, interval: float = 3.0, private: bool = True):
        self.monitor, self.minutes, self.interval, self.private = monitor, minutes, interval, private
        self.known: set[str] = set()
        self.cities: Counter[str] = Counter()
        self.lags: list[float] = []
        self.requests = self.failures = self.overflows = self.new = self.second_page_new = 0
        self.reloads = self.blocks = 0
        self.elapsed = 0.0
        self.stopped = ""

    async def fetch(self, page: int):
        self.requests += 1
        try:
            data = await self.monitor.avito.catalog(catalog_path(RUSSIA, page, private=self.private))
        except Unavailable:
            return None
        return None if data is None else parse_catalog(data)

    async def recover(self) -> bool:
        self.reloads += 1
        try:
            await self.monitor.avito.fetch(search_url(RUSSIA_SLUG))
        except Blocked as e:
            self.blocks += 1
            await self.monitor.on_blocked(e)
            return True
        except Unavailable as e:
            log.info("Тест России: страница поиска не загрузилась: %s", e)
        return False

    def observe(self, cards, now: float, baseline: bool) -> int:
        fresh = [c for c in cards if c.id not in self.known]
        self.known.update(c.id for c in cards)
        if baseline:
            return len(fresh)
        self.new += len(fresh)
        for card in fresh:
            self.cities[city(card.url)] += 1
            if card.published and 0 <= now - card.published <= FRESH_SEC:
                self.lags.append(now - card.published)
        return len(fresh)

    async def step(self, baseline: bool) -> bool:
        cards = await self.fetch(1)
        if not cards:
            self.failures += 1
            return False
        fresh = self.observe(cards, time.time(), baseline)
        if not baseline and fresh == len(cards):
            self.overflows += 1
            log.info("Тест России: вся стр.1 новая (%s) — смотрю стр.2", fresh)
            self.second_page_new += self.observe(await self.fetch(2) or [], time.time(), False)
        return True

    async def run(self) -> str:
        started = time.monotonic()
        end = started + self.minutes * 60
        self.monitor.held_until = end + HOLD_MARGIN_SEC
        log.info("Тест России: начало, %s мин", self.minutes)
        baseline, failures = True, 0
        try:
            while time.monotonic() < end:
                tick = time.monotonic()
                if await self.step(baseline):
                    baseline, failures = False, 0
                elif (failures := failures + 1) >= MAX_FAILURES or self.blocks >= MAX_BLOCKS:
                    self.stopped = (f"{failures} неудачных запросов подряд" if failures >= MAX_FAILURES
                                    else f"{self.blocks} блоков") + " — остановил, чтобы не довести до бана"
                    log.warning("Тест России: %s", self.stopped)
                    break
                elif failures % LIST_FAILURES_BEFORE_HTML == 0 and await self.recover():
                    failures = 0
                await asyncio.sleep(max(0.0, self.interval - (time.monotonic() - tick)))
        finally:
            self.monitor.held_until = 0.0
            self.elapsed = time.monotonic() - started
        text = self.summary()
        log.info("Тест России: итог — %s", text.replace("\n", " | "))
        return text

    def summary(self) -> str:
        minutes = max(self.elapsed / 60, 1 / 60)
        sellers = "только частники" if self.private else "частники и компании"
        lines = [f"🇷🇺 Тест поиска по всей России, {sellers} ({self.elapsed / 60:.0f} мин): запросов {self.requests}, "
                 f"неудачных {self.failures}, перезагрузок страницы {self.reloads}, блоков (смена IP) {self.blocks}",
                 f"Новых объявлений: {self.new} ({self.new / minutes:.1f} в минуту), городов: {len(self.cities)}",
                 f"Стр.1 целиком новая (возможны пропуски): {self.overflows} раз, на стр.2 нашлось ещё "
                 f"{self.second_page_new}"]
        if self.lags:
            lags = sorted(self.lags)
            lines.append(f"От публикации до выдачи: медиана {statistics.median(lags):.0f} с, "
                         f"90% — до {lags[int(len(lags) * 0.9) - 1 if len(lags) > 1 else 0]:.0f} с")
        if self.cities:
            top = ", ".join(f"{name} {n}" for name, n in self.cities.most_common(10))
            lines.append(f"Чаще всего: {top}")
            lines.append(f"Краснодар: {self.cities.get('krasnodar', 0)}")
        if self.stopped:
            lines.append(f"⚠️ {self.stopped}")
        return "\n".join(lines)
