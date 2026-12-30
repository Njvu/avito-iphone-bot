import asyncio
import itertools
from datetime import datetime
from pathlib import Path

import bot.probe as pr
from bot.probe import ListingProbe, item_id, page_state

ITEM = (Path(__file__).parent / "fixtures" / "item_14pro.html").read_text(encoding="utf-8")


class Store:
    def __init__(self):
        self.seen = {}

    def seen_at(self, card_id):
        return self.seen.get(card_id, "")


def test_item_id_and_page_state():
    assert item_id("https://www.avito.ru/krasnodar/telefony/iphone_14_pro_1234567890") == "1234567890"
    assert item_id("https://www.avito.ru/krasnodar/telefony") is None
    assert page_state("iPhone 14 Pro", ITEM) == "open"
    assert page_state("Доступ ограничен", "") == "blocked"
    assert page_state("Ошибка 404", "<html><h1>Такой страницы нет</h1></html>") == "hidden"


def test_probe_waits_for_page_then_search(monkeypatch):
    store = Store()
    pages = itertools.chain(["<html><h1>Такой страницы нет</h1></html>"], itertools.repeat(ITEM))

    class Tab:
        async def goto(self, url, **kw):
            self.html = next(pages)

        async def title(self):
            return "Авито"

        async def content(self):
            return self.html

        def is_closed(self):
            return False

    class Avito:
        closed = False

        async def open_tab(self, light=True):
            return Tab()

        async def close_tab(self, page):
            Avito.closed = True

    calls = []

    async def sleep(sec):
        calls.append(sec)
        assert len(calls) < 10
        if len(calls) == 2:
            store.seen["1234567890"] = datetime.now().isoformat()

    monkeypatch.setattr(pr.asyncio, "sleep", sleep)
    probe = ListingProbe(Avito(), store, "https://www.avito.ru/krasnodar/telefony/x_1234567890")
    text = asyncio.run(probe.run())
    assert probe.page_at and probe.search_at and probe.loads == 2 and Avito.closed
    assert "страница открылась для всех: через" in text and "появилось в выдаче бота: через" in text
    assert "одновременно" in text
