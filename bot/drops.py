import asyncio
import logging
import math
import time
from collections import Counter

from bot.avito import Unavailable
from bot.catalog import MODEL_IDS, catalog_path, parse_catalog
from bot.matching import CITIES, city_of, searches_of
from bot.models import detect_phone

log = logging.getLogger(__name__)

DROP_ROUND_SEC = 900
DROP_MAX_REQUESTS = 40
DROP_MIN_PAUSE_SEC = 5
DROP_PAGE_SIZE = 50
DROP_FULL_PAGE = 45
DROP_IDLE_SEC = 30

Pair = tuple[str, str | None]


def drop_pairs(recipients) -> dict[Pair, int]:
    pairs: dict[Pair, int] = {}
    for _, f, _ in recipients:
        for search in searches_of(f):
            if not search.price_drops:
                continue
            models = sorted(m for m in search.models if m in MODEL_IDS) if search.models else [None]
            for city in sorted(c for c in search.cities if c in CITIES):
                for model in models:
                    pairs[(city, model)] = max(pairs.get((city, model), 0), search.drop_depth)
    return pairs


def drop_plan(pairs: dict[Pair, int]) -> list[tuple[str, str | None, int]]:
    ordered = sorted(pairs.items(), key=lambda item: (item[0][0], item[0][1] or ""))
    return [(city, model, page) for (city, model), depth in ordered
            for page in range(1, math.ceil(depth / DROP_PAGE_SIZE) + 1)]


def what(city: str, model: str | None) -> str:
    return f"{CITIES[city]}, " + (f"iPhone {model}" if model else "все iPhone")


class PriceDrops:
    def __init__(self, monitor, feed):
        self.monitor, self.feed = monitor, feed
        self.cursor = 0
        self.ended: set[Pair] = set()
        self.sleep = asyncio.sleep

    async def run(self) -> None:
        while True:
            started = time.monotonic()
            try:
                await self.round()
            except Exception:
                log.exception("Снижения цен: круг прервался")
            await self.sleep(max(0.0, started + DROP_ROUND_SEC - time.monotonic()))

    def busy(self) -> bool:
        m = self.monitor
        rotation = m.rotation_wanted
        return (m.store.get_state("paused") == "1" or m.held() or time.monotonic() < m.slowed_until() or m.unblocking
                or m.main.away or bool(m.status.get("captcha_wait")) or bool(m.status.get("pause_until"))
                or m.proxy_down > 0 or rotation is not None and not rotation.done())

    async def ready(self) -> None:
        while self.busy():
            await self.sleep(DROP_IDLE_SEC)

    async def round(self) -> Counter:
        stats: Counter = Counter()
        plan = drop_plan(drop_pairs(self.feed.recipients()))
        if not plan:
            return stats
        self.cursor %= len(plan)
        pause = max(DROP_MIN_PAUSE_SEC, DROP_ROUND_SEC / min(DROP_MAX_REQUESTS, len(plan)))
        for _ in range(len(plan)):
            if stats["requests"] >= DROP_MAX_REQUESTS:
                break
            city, model, page = plan[self.cursor]
            self.cursor = (self.cursor + 1) % len(plan)
            if page == 1:
                self.ended.discard((city, model))
            elif (city, model) in self.ended:
                continue
            if stats["requests"]:
                await self.sleep(pause)
            await self.ready()
            cards = await self.fetch(city, model, page)
            stats["requests"] += 1
            if cards is None:
                continue
            if len(cards) < DROP_FULL_PAGE:
                self.ended.add((city, model))
            self.handle(cards, stats)
        log.info("Снижения цен: круг — %s запросов, объявлений %s, снижений %s, разослано %s",
                 stats["requests"], stats["cards"], stats["drops"], stats["sent"])
        return stats

    async def fetch(self, city: str, model: str | None, page: int) -> list | None:
        location = await self.monitor.city_id(city)
        if not location:
            log.info("Снижения цен: %s, стр.%s — нет ID города, пропускаю", what(city, model), page)
            return None
        try:
            data = await self.monitor.avito.catalog(catalog_path(location, page, model, private=False))
        except Unavailable as e:
            log.info("Снижения цен: %s, стр.%s не загрузилась (%s), пропускаю", what(city, model), page, e)
            return None
        if data is None:
            log.info("Снижения цен: %s, стр.%s — Авито не отдал список, пропускаю", what(city, model), page)
            return None
        return parse_catalog(data)

    def handle(self, cards: list, stats: Counter) -> None:
        for card in cards:
            stats["cards"] += 1
            city = city_of(card.url)
            phone = detect_phone(card.title, card.snippet)
            if not phone or not card.price or city not in CITIES or self.feed.young(card):
                continue
            self.monitor.record(card, CITIES[city], fresh=False, quiet=True)
            try:
                sent = self.feed.offer(card, CITIES[city], phone, scan=True)
            except Exception:
                log.exception("Снижения цен: ошибка рассылки %s", card.url)
                continue
            if sent is not None:
                stats["drops"] += 1
                stats["sent"] += sent
