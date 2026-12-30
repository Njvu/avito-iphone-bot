import asyncio
import logging
import re
import time
from datetime import datetime
from urllib.parse import urlsplit

from bot.parser import is_blocked, is_closed, parse_item

log = logging.getLogger(__name__)

ITEM_ID = re.compile(r"_(\d{6,})$")
PENDING = re.compile(r"на проверке|проходит проверку|на модерации", re.I)


def item_id(url: str) -> str | None:
    m = ITEM_ID.search(urlsplit(url).path)
    return m.group(1) if m else None


def page_state(title: str, html: str) -> str:
    if is_blocked(title, html):
        return "blocked"
    item = parse_item(html)
    content = item.title and (item.params or item.photos or item.price)
    if content and not is_closed(html) and not PENDING.search(item.title + " " + html[:50000]):
        return "open"
    return "hidden"


class ListingProbe:
    def __init__(self, avito, store, url: str, minutes: int = 20, interval: float = 5.0):
        self.avito, self.store, self.url = avito, store, url
        self.id = item_id(url)
        self.minutes, self.interval = minutes, interval
        self.started = time.time()
        self.page_at: float | None = None
        self.search_at: float | None = None
        self.posted = ""
        self.loads = 0
        self.note = ""

    def check_search(self) -> None:
        if self.search_at is None and (seen := self.store.seen_at(self.id)):
            self.search_at = datetime.fromisoformat(seen).timestamp()
            log.info("Тест объявления %s: в выдаче бота через %.0f с после команды", self.id,
                     self.search_at - self.started)

    def check_page(self, title: str, html: str) -> None:
        self.loads += 1
        state = page_state(title, html)
        if state == "blocked":
            self.note = "блок на вкладке проверки"
        elif state == "open":
            self.page_at = time.time()
            self.posted = parse_item(html).posted
            log.info("Тест объявления %s: страница открылась через %.0f с после команды (на Авито: %s)", self.id,
                     self.page_at - self.started, self.posted or "?")

    @property
    def done(self) -> bool:
        return bool(self.note) or (self.page_at is not None and self.search_at is not None)

    async def run(self) -> str:
        page = await self.avito.open_tab(light=True)
        end = time.monotonic() + self.minutes * 60
        try:
            while time.monotonic() < end and not self.done:
                started = time.monotonic()
                self.check_search()
                if self.page_at is None:
                    try:
                        await page.goto(self.url, wait_until="domcontentloaded", timeout=30000)
                        self.check_page(await page.title(), await page.content())
                    except Exception as e:
                        log.info("Тест объявления %s: страница не загрузилась: %s", self.id, type(e).__name__)
                        if page.is_closed():
                            page = await self.avito.open_tab(light=True)
                self.check_search()
                await asyncio.sleep(max(0.0, self.interval - (time.monotonic() - started)))
        finally:
            await self.avito.close_tab(page)
        text = self.summary()
        log.info("Тест объявления: итог — %s", text.replace("\n", " | "))
        return text

    def summary(self) -> str:
        def at(t: float | None) -> str:
            return f"через {t - self.started:.0f} с ({datetime.fromtimestamp(t):%H:%M:%S})" if t else "не дождался"

        lines = [f"🔬 Тестовое объявление {self.id} (загрузок страницы {self.loads})",
                 f"• страница открылась для всех: {at(self.page_at)}" + (f", на Авито «{self.posted}»" if self.posted else ""),
                 f"• появилось в выдаче бота: {at(self.search_at)}"]
        if self.note:
            lines.append(f"⚠️ {self.note}")
        if self.page_at and self.search_at:
            gap = self.search_at - self.page_at
            lines.append(f"Страница доступна раньше поиска на {gap:.0f} с — есть куда ускоряться" if gap > 10 else
                         "Страница и поиск почти одновременно — раньше поиска объявление не видит никто")
        return "\n".join(lines)
