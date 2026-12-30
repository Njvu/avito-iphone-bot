import asyncio
from datetime import datetime

import bot.avito as av
from bot.parser import Card
from bot.race import PageRace


class Store:
    def __init__(self):
        self.seen = {}

    def seen_at(self, card_id):
        return self.seen.get(card_id, "")


def _card(card_id, date="2 минуты назад"):
    return Card(id=card_id, title="iPhone 13, 128 ГБ", price=30000, url=f"https://www.avito.ru/krasnodar/x_{card_id}",
                date=date)


def test_race_counts_who_saw_new_listings_first():
    t = 1_790_000_000.0
    store = Store()
    race = PageRace(None, store, "https://www.avito.ru/krasnodar", 30)
    race.observe([_card("old", "1 час назад")], t, baseline=True)
    store.seen["a"] = datetime.fromtimestamp(t - 10).isoformat()
    race.observe([_card("a"), _card("b"), _card("stale", "3 часа назад"), _card("old")], t)
    assert race.leads == [-10.0] and list(race.html_first) == ["b"]
    store.seen["b"] = datetime.fromtimestamp(t + 4).isoformat()
    race.settle(t + 5)
    assert race.leads == [-10.0, 4.0] and not race.html_first
    text = race.summary()
    assert "перезагрузка увидела раньше: 1 (медиана на 4 с)" in text and "одновременно: 1" in text


def test_kept_tab_survives_item_checks():
    class Tab:
        def __init__(self, url):
            self.url = url

        async def close(self):
            Ctx.pages.remove(self)

        async def route(self, pattern, handler):
            self.routed = pattern

    search = Tab("https://www.avito.ru/krasnodar/telefony")

    class Ctx:
        pages = [search]

        async def new_page(self):
            tab = Tab("about:blank")
            Ctx.pages.append(tab)
            return tab

    avito = av.Avito()
    avito._ctx = Ctx()

    async def run():
        kept = await avito.open_tab()
        await avito._tab(True)
        item, _ = await avito._tab(True)
        await avito.close_tab(kept)
        return kept, item

    kept, item = asyncio.run(run())
    assert kept.routed == "**/*" and Ctx.pages == [search, item]


def test_race_reopens_its_tab_after_the_browser_closed_it():
    opened = []

    class Page:
        def __init__(self, dead):
            self.dead = dead

        async def goto(self, url, **kw):
            if self.dead:
                raise Exception("Page.goto: Target page, context or browser has been closed")

        async def content(self):
            return "<html></html>"

        async def title(self):
            return "Купить iPhone"

        def is_closed(self):
            return self.dead

    class Avito:
        async def open_tab(self, light=True):
            page = Page(dead=not opened)
            opened.append(page)
            return page

        async def close_tab(self, page):
            pass

    race = PageRace(Avito(), Store(), "https://www.avito.ru/krasnodar", 1, interval=0.05)
    race.minutes = 0.01
    text = asyncio.run(race.run())
    assert len(opened) == 2 and race.loads >= 1 and "Эксперимент" in text
