import asyncio
import logging
import statistics
import time
from datetime import datetime

from bot.parser import is_blocked, parse_search

log = logging.getLogger(__name__)

FRESH_HOURS = 0.25
CATCH_UP_SEC = 600


class PageRace:
    def __init__(self, avito, store, url: str, minutes: int, interval: float = 5.0):
        self.avito, self.store, self.url = avito, store, url
        self.minutes, self.interval = minutes, interval
        self.html_first: dict[str, float] = {}
        self.leads: list[float] = []
        self.loads = self.blocks = 0
        self.known: set[str] = set()

    def seen_by_json(self, card_id: str) -> float | None:
        seen = self.store.seen_at(card_id)
        return datetime.fromisoformat(seen).timestamp() if seen else None

    def observe(self, cards, now: float, baseline: bool = False) -> None:
        for card in cards:
            if card.id in self.known:
                continue
            self.known.add(card.id)
            if baseline or card.age_hours is None or card.age_hours > FRESH_HOURS:
                continue
            json_at = self.seen_by_json(card.id)
            if json_at is None or json_at > now:
                self.html_first[card.id] = now
            else:
                self.leads.append(json_at - now)
                log.info("Гонка: JSON увидел раньше на %.0f с — %s", now - json_at, card.id)

    def settle(self, now: float) -> None:
        for card_id, html_at in list(self.html_first.items()):
            json_at = self.seen_by_json(card_id)
            if json_at is not None:
                self.leads.append(json_at - html_at)
                log.info("Гонка: перезагрузка увидела раньше на %.0f с — %s", json_at - html_at, card_id)
                del self.html_first[card_id]
            elif now - html_at > CATCH_UP_SEC:
                del self.html_first[card_id]

    async def run(self) -> str:
        page = await self.avito.open_tab(light=True)
        end = time.monotonic() + self.minutes * 60
        baseline = True
        try:
            while time.monotonic() < end:
                started = time.monotonic()
                try:
                    await page.goto(self.url, wait_until="domcontentloaded", timeout=30000)
                    html, title = await page.content(), await page.title()
                except Exception as e:
                    log.info("Гонка: перезагрузка не удалась: %s", str(e).split("\n")[0][:150])
                    await asyncio.sleep(self.interval)
                    if page.is_closed():
                        page = await self.reopen(page)
                    continue
                self.loads += 1
                if is_blocked(title, html):
                    self.blocks += 1
                    log.warning("Гонка: блок на перезагружаемой вкладке — останавливаю эксперимент")
                    break
                self.observe(parse_search(html), time.time(), baseline)
                baseline = False
                self.settle(time.time())
                await asyncio.sleep(max(0.0, self.interval - (time.monotonic() - started)))
        finally:
            await self.avito.close_tab(page)
        text = self.summary()
        log.info("Гонка: итог — %s", text.replace("\n", " | "))
        return text

    async def reopen(self, page):
        await self.avito.close_tab(page)
        try:
            return await self.avito.open_tab(light=True)
        except Exception as e:
            log.info("Гонка: вкладку пока не открыть: %s", str(e).split("\n")[0][:150])
            return page

    def summary(self) -> str:
        html_wins = [x for x in self.leads if x > 0]
        lines = [f"🏁 Эксперимент «перезагрузка страницы» ({self.minutes} мин): загрузок {self.loads}, блоков {self.blocks}",
                 f"Новых объявлений сравнено: {len(self.leads)}",
                 f"• перезагрузка увидела раньше: {len(html_wins)}"
                 + (f" (медиана на {statistics.median(html_wins):.0f} с)" if html_wins else ""),
                 f"• JSON увидел раньше или одновременно: {len(self.leads) - len(html_wins)}"]
        return "\n".join(lines)
