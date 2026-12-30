import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

import bot.monitor as mon
from bot.catalog import catalog_path, parse_catalog
from bot.config import settings
from bot.db import Store
from bot.matching import Filters
from bot.parser import Card

FIX = Path(__file__).parent / "fixtures"


def _store(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.set_state("eval_location:Краснодар", 633540)
    return store


class Searching:
    def __init__(self, *cities):
        self.list = [(1, Filters(cities=frozenset(cities)), frozenset())]

    def recipients(self):
        return self.list

    def recheck(self):
        pass


def _catalog():
    return json.loads((FIX / "catalog_krasnodar.json").read_text(encoding="utf-8"))


def test_parse_catalog_maps_search_fields():
    cards = parse_catalog(_catalog())
    assert [c.id for c in cards] == ["8369128922", "8340298156", "8368811566"]
    first, second, _ = cards
    assert first.title == "iPhone 11, 128 ГБ" and first.price == 10000 and first.condition == "Хорошее"
    assert first.url == "https://www.avito.ru/krasnodar/telefony/iphone_11_128_gb_8369128922"
    assert first.seller == "Продавец 2" and first.seller_url == "https://www.avito.ru/brands/f43bfdc8811879bff12c5dda239c2fd0"
    assert first.date == "1 час назад" and first.delivery and "636x636" not in first.photos[0]
    assert second.avito_mark == "below" and second.location == "р-н Центральный"
    assert "треснутая задняя" in second.snippet
    assert all(c.published and c.published > 1.7e9 for c in cards)
    assert parse_catalog({}) == [] and parse_catalog(None) == []


def test_catalog_path_has_region_and_page():
    path = catalog_path(633540, 2)
    assert path.startswith("/web/1/js/items?") and "locationId=633540" in path and "&p=2&" in path
    assert "s=104" in path and "user=1" in path


def test_catalog_path_is_unique_to_skip_the_list_cache():
    paths = {catalog_path(633540) for _ in range(5)}
    assert len(paths) > 1
    assert all(900_000 <= int(parse_qs(urlsplit(p).query)["pmax"][0]) <= 999_999 for p in paths)


class Avito:
    def __init__(self, data=None, item_html=""):
        self.data, self.item_html, self.events = data, item_html, []

    async def catalog(self, path):
        self.events.append(("catalog", path))
        return self.data

    async def fetch(self, url, aux=False):
        await asyncio.sleep(0.05)
        self.events.append(("fetch", url))
        return self.item_html


def test_light_cycle_uses_json_and_falls_back_to_html(tmp_path, monkeypatch):
    html_pages = []

    async def search_page(self, region, rname, page):
        html_pages.append(page)
        return []

    monkeypatch.setattr(mon.Monitor, "search_page", search_page)
    monkeypatch.setattr(settings, "fast_json", True)
    m = mon.Monitor(None, _store(tmp_path), Avito(_catalog()))
    cards = asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, light=True))
    assert len(cards) == 3 and html_pages == []
    m.avito = Avito(None)
    for _ in range(mon.LIST_FAILURES_BEFORE_HTML):
        asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, light=True))
    assert html_pages == [1] and len(m.avito.events) == mon.LIST_FAILURES_BEFORE_HTML and m.list_failures == 0
    asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, light=False))
    assert html_pages == [1, 1] and len(m.avito.events) == mon.LIST_FAILURES_BEFORE_HTML


def test_fast_delay_uses_json_interval(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(settings, "fast_json_sec", 15)
    monkeypatch.setattr(settings, "fast_jitter_sec", 10)
    monkeypatch.setattr(settings, "fast_turbo_sec", 30)
    monkeypatch.setattr(mon, "is_night", lambda: False)
    m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), None)
    assert all(11.25 <= m.fast_delay() <= 18.75 for _ in range(50))


class Bot:
    def __init__(self, events):
        self.events, self.deleted, self.edited, self.next_id = events, [], [], 10

    async def send_message(self, chat, text, **kw):
        self.events.append(("post", text))
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id)

    async def send_media_group(self, chat, media, **kw):
        self.events.append(("post", media[0].caption))
        return [SimpleNamespace(message_id=i) for i in (1, 2)]

    async def delete_messages(self, chat, ids):
        self.deleted.append((chat, ids))

    async def edit_message_caption(self, chat_id, message_id, caption):
        self.edited.append((chat_id, message_id, caption))

    async def edit_message_media(self, media, chat_id, message_id):
        self.edited.append((chat_id, message_id, media.caption))


def _below_market(tmp_path, monkeypatch, item_html, price=30000, published=None, seen_ago=0, date=""):
    async def no_photos(urls, limit):
        return []

    monkeypatch.setattr(mon, "download_photos", no_photos)
    monkeypatch.setattr(mon, "CHECK_POLL_WAIT_SEC", 0)
    monkeypatch.setattr(settings, "ai_provider", "none")
    monkeypatch.setattr(settings, "instant_below_min", True)
    monkeypatch.setattr(settings, "group_chat_id", -5)
    store = Store(tmp_path / "t.sqlite")
    for condition in ("Отличное", "Хорошее"):
        store.save_eval("14 Pro", 128, condition, 40000, 45000)
    if seen_ago:
        store.save_listing("77", "https://www.avito.ru/krasnodar/x_77", "14 Pro", 128, price, "Краснодар", True)
        store.db.execute("UPDATE listings SET seen_at=?", (datetime.fromtimestamp(time.time() - seen_ago).isoformat(),))
    avito = Avito(item_html=item_html)
    bot = Bot(avito.events)
    m = mon.Monitor(bot, store, avito)
    card = Card(id="77", title="iPhone 14 Pro, 128 ГБ", price=price, url="https://www.avito.ru/krasnodar/x_77",
                snippet="Целый, всё работает, Face ID работает", condition="Хорошее",
                seller="Иван", seller_url="https://www.avito.ru/brands/ivan", published=published, date=date)

    async def run():
        outcome = await m.consider(card, "Краснодар")
        await m.drain()
        return outcome

    return m, bot, avito, store, asyncio.run(run())


def test_below_min_posts_before_item_check_and_updates_caption(tmp_path, monkeypatch):
    item = (FIX / "item_14pro.html").read_text(encoding="utf-8")
    m, bot, avito, store, outcome = _below_market(tmp_path, monkeypatch, item)
    assert outcome == "мгновенно"
    assert [e[0] for e in avito.events] == ["post", "fetch"]
    assert "🔥 НИЖЕ РЫНКА" in avito.events[0][1]
    assert bot.deleted == [] and store.get_sent("77") is not None
    assert len(bot.edited) == 1 and bot.edited[0][:2] == (-5, 11)


def test_below_min_post_is_removed_when_item_check_rejects(tmp_path, monkeypatch):
    m, bot, avito, store, outcome = _below_market(tmp_path, monkeypatch, "<main>Снято с публикации</main>")
    assert outcome == "мгновенно"
    assert bot.deleted == [(-5, [11])] and store.get_sent("77") is None
    assert store.was_checked("77", 30000) and m.status["found"] == 0


def test_in_range_price_is_not_posted_early_unless_instant_all(tmp_path, monkeypatch):
    item = (FIX / "item_14pro.html").read_text(encoding="utf-8")
    monkeypatch.setattr(settings, "instant_all", True)
    assert _below_market(tmp_path / "a", monkeypatch, item, price=41000)[4] == "мгновенно"
    monkeypatch.setattr(settings, "instant_all", False)
    m, bot, avito, store, outcome = _below_market(tmp_path / "b", monkeypatch, item, price=41000)
    assert outcome == "открыто" and avito.events[0][0] == "fetch" and bot.edited == []


def test_listings_are_never_compared_with_fair_and_repair_ranges_are_dropped(tmp_path, monkeypatch):
    from bot.evaluation import eval_condition
    from bot.models import PhoneModel
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("12 Pro Max", 256, "Хорошее", 16262, 18338)
    store.save_eval("12 Pro Max", 256, "Удовлетворительное", 12765, 14394)
    store.save_eval("12 Pro Max", 256, "Требуется ремонт", 5000, 6000)
    m = mon.Monitor(None, store, None)
    assert store.get_eval("12 Pro Max", 256, "Удовлетворительное") == (12765, 14394)
    assert store.get_eval("12 Pro Max", 256, "Требуется ремонт") is None
    assert m.eval_market(PhoneModel("12 Pro Max", 128), "Удовлетворительное") is None
    for condition in ("Удовлетворительное", "Требуется ремонт", ""):
        market = m.reference(PhoneModel("12 Pro Max", 256), "Краснодар", eval_condition(condition))
        assert market["condition"] == "Хорошее" and market["min"] == 16262
        assert 15000 <= m.market_limit(market) - settings.min_profit


def test_catalog_path_filters_one_model():
    assert "params%5B110617%5D%5B%5D=1642358" in catalog_path(633540, 1, "13")
    assert "110617" not in catalog_path(633540, 1)


def test_light_cycle_sweeps_models_round_robin(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(settings, "model_sweep", 2)
    store = _store(tmp_path)
    monkeypatch.setattr(store, "tracked", lambda: ["13", "14", "15 Pro"])
    avito = Avito(_catalog())
    m = mon.Monitor(None, store, avito)
    m.city_ids["stavropol"] = 777

    async def consider(card, region, deferred=None, group=True):
        return "нет выгоды"

    monkeypatch.setattr(m, "consider", consider)
    asyncio.run(m.cycle(pages=[1], light=True))
    asyncio.run(m.cycle(pages=[1], light=True))
    paths = [p for kind, p in avito.events if kind == "catalog"]
    swept = [p.rsplit("=", 1)[1] for p in paths if "110617" in p]
    assert len(paths) == 6 and swept == ["1642358", "17605542", "18720713", "1642358"]
    assert m.sweep_models("krasnodar", light=False) == []


def test_text_only_early_post_is_replaced_by_album_after_check(tmp_path, monkeypatch):
    item = (FIX / "item_14pro.html").read_text(encoding="utf-8")
    item_photos = []

    async def photos(urls, limit):
        item_photos.append(list(urls))
        return [b"jpg"] if len(item_photos) > 1 else []

    m, bot, avito, store, outcome = _below_market(tmp_path, monkeypatch, item)
    monkeypatch.setattr(mon, "download_photos", photos)
    card = Card(id="78", title="iPhone 14 Pro, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/x_78",
                snippet="Целый, всё работает", condition="Хорошее", seller="Пётр",
                seller_url="https://www.avito.ru/brands/petr")
    avito.events.clear()

    async def run():
        outcome = await m.consider(card, "Краснодар")
        await m.drain()
        return outcome

    assert asyncio.run(run()) == "мгновенно"
    assert [e[0] for e in avito.events] == ["post", "fetch", "post"]
    assert bot.deleted and bot.deleted[-1][0] == -5 and store.get_sent("78")[1] == [(-5, 1)]


def test_early_album_photos_are_upgraded_after_check(tmp_path, monkeypatch):
    item = (FIX / "item_14pro.html").read_text(encoding="utf-8")
    m, bot, avito, store, _ = _below_market(tmp_path, monkeypatch, item)

    async def photos(urls, limit):
        return [b"a", b"b"]

    monkeypatch.setattr(mon, "download_photos", photos)
    card = Card(id="79", title="iPhone 14 Pro, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/x_79",
                snippet="Целый, всё работает", condition="Хорошее", seller="Олег",
                seller_url="https://www.avito.ru/brands/oleg", photos=["https://img/1", "https://img/2"])
    bot.edited.clear()

    async def run():
        await m.consider(card, "Краснодар")
        await m.drain()

    asyncio.run(run())
    assert [(c, mid) for c, mid, _ in bot.edited] == [(-5, 1), (-5, 2)]
    assert "🔥 НИЖЕ РЫНКА" in bot.edited[0][2] and bot.edited[1][2] is None and not bot.deleted


def test_unverified_instant_post_is_rechecked_next_cycle(tmp_path, monkeypatch):
    from bot.avito import Blocked
    m, bot, avito, store, _ = _below_market(tmp_path, monkeypatch, "<main>Снято с публикации</main>")
    calls = []
    real_fetch = avito.fetch

    async def flaky_fetch(url, aux=False):
        calls.append(url)
        if len(calls) == 1:
            raise Blocked("Доступ ограничен")
        return await real_fetch(url)

    avito.fetch = flaky_fetch
    card = Card(id="80", title="iPhone 14 Pro, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/x_80",
                snippet="Целый, всё работает", condition="Хорошее", seller="Ира",
                seller_url="https://www.avito.ru/brands/ira")

    async def first():
        try:
            await m.consider(card, "Краснодар")
        except Blocked:
            pass
        await m.drain()

    asyncio.run(first())
    assert "80" in m.unverified and store.get_sent("80") is not None and m.unverified["80"][5] == 1

    async def second():
        m.recheck()
        await m.drain()

    asyncio.run(second())
    assert "80" in m.unverified and len(calls) == 1
    m.unverified["80"] = m.unverified["80"][:6] + (0.0,)
    asyncio.run(second())
    assert not m.unverified and store.get_sent("80") is None and bot.deleted


def test_unverified_post_survives_a_restart_and_is_settled(tmp_path, monkeypatch):
    from bot.avito import Blocked
    m, bot, avito, store, _ = _below_market(tmp_path, monkeypatch, "<main>Снято с публикации</main>")
    real_fetch = avito.fetch
    fail = [True]

    async def flaky_fetch(url, aux=False):
        if fail.pop() if fail else False:
            raise Blocked("Доступ ограничен")
        return await real_fetch(url)

    avito.fetch = flaky_fetch
    card = Card(id="80", title="iPhone 14 Pro, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/x_80",
                snippet="Целый, всё работает", condition="Хорошее", seller="Ира",
                seller_url="https://www.avito.ru/brands/ira")

    async def first():
        try:
            await m.consider(card, "Краснодар")
        except Blocked:
            pass
        await m.drain()

    asyncio.run(first())
    assert [row[0] for row in store.unverified_posts()] == ["80"]
    m.unverified.clear()

    async def after_restart():
        m.restore_unverified()
        assert m.unverified["80"][5] == 1 and m.unverified["80"][0].title == card.title
        m.unverified["80"] = m.unverified["80"][:6] + (0.0,)
        m.recheck()
        await m.drain()

    asyncio.run(after_restart())
    assert not m.unverified and not store.unverified_posts() and bot.deleted and store.get_sent("80") is None
    states = [state for _, state in store.listing_history("80")]
    assert states[0].startswith("страница не открылась") and "отсев: снято с публикации" in states
    assert states[-1] == "пост снят после проверки"


def test_user_feed_failure_does_not_stop_the_group(tmp_path, monkeypatch):
    m, _, _, store, _ = _below_market(tmp_path, monkeypatch, "<main>x</main>")

    class Broken:
        def offer(self, card, region, phone):
            raise ValueError("битый фильтр")

    m.feed = Broken()
    card = Card(id="81", title="iPhone 14 Pro, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/x_81",
                snippet="Целый, всё работает", condition="Хорошее")

    async def go():
        result = await m.consider(card, "Краснодар", [])
        await m.drain()
        return result

    assert asyncio.run(go()) in ("мгновенно", "открыто")


def test_database_uses_wal_with_full_sync(tmp_path, monkeypatch):
    m, _, _, store, _ = _below_market(tmp_path, monkeypatch, "<main>x</main>")
    assert store.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store.db.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_listing_state_keeps_changes_and_skips_repeats(tmp_path, monkeypatch):
    m, _, _, store, _ = _below_market(tmp_path, monkeypatch, "<main>x</main>")
    for state in ("нет выгоды", "нет выгоды", "проверено ранее", "мгновенно", "мгновенно", "нет выгоды"):
        m.mark("5", state)
    assert [s for _, s in store.listing_history("5")] == ["нет выгоды", "мгновенно", "нет выгоды"]
    m.states.clear()
    m.mark("5", "нет выгоды")
    assert len(store.listing_history("5")) == 3


def test_failed_background_checks_postpone_instant_posts_and_the_queue_keeps_going(tmp_path, monkeypatch, caplog):
    import logging
    from bot.avito import Blocked, ProxyDown, Unavailable
    m, bot, avito, store, _ = _below_market(tmp_path, monkeypatch, "<main>Снято с публикации</main>")
    checked = []
    errors = [Blocked("Доступ ограничен"), ProxyDown("прокси не отвечает"), Unavailable("страница не загрузилась")]

    async def verify(card, region, phone, market, claimed=False):
        checked.append(card)
        raise errors[len(checked) - 1]

    m.verify = verify
    cards = [Card(id=f"c{i}", title="iPhone 14 Pro, 128 ГБ", price=30000, url=f"https://www.avito.ru/krasnodar/x_{i}")
             for i in range(3)]

    async def run():
        m.check_deferred([(card, "Краснодар", None, None, "early") for card in cards])
        assert m.queued == {"c0", "c1", "c2"} and checked == []
        await m.drain()

    with caplog.at_level(logging.WARNING, logger="bot.monitor"):
        asyncio.run(run())
    assert checked == cards and not m.queued and not m.checks
    assert {k: v[5] for k, v in m.unverified.items()} == {"c0": 1, "c1": 1, "c2": 1}
    background = [r for r in caplog.records if "IP сменит основной цикл" in r.getMessage()]
    assert len(background) == 2 and all(r.levelno == logging.WARNING for r in background)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    m.postpone(cards[0], "Краснодар", None, None, "early", len(mon.RECHECK_DELAYS) + 1)
    assert m.unverified["c0"][5] == 1


def test_model_sweep_pauses_when_avito_refuses_model_list(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(settings, "model_sweep", 2)
    store = _store(tmp_path)
    m = mon.Monitor(None, store, Avito(None))
    assert asyncio.run(m.model_cards("krasnodar", "Краснодар", "13")) == []
    assert m.sweep_models("krasnodar", light=True) == []


def test_night_refresh_treats_ranges_from_before_this_night_as_stale(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    monkeypatch.setattr(mon, "is_night", lambda now=None: True)
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("13", 128, "Хорошее", 40000, 45000)
    m = mon.Monitor(None, store, None)
    assert m.evaluation._is_fresh("13", 128, "Хорошее")
    m.evaluation.fresh_since = datetime.now() + timedelta(minutes=1)
    assert not m.evaluation._is_fresh("13", 128, "Хорошее")


def test_deal_older_than_the_posting_deadline_is_not_posted(tmp_path, monkeypatch):
    item = (FIX / "item_14pro.html").read_text(encoding="utf-8")
    monkeypatch.setattr(settings, "max_post_delay_sec", 120)
    m, bot, avito, store, outcome = _below_market(tmp_path / "a", monkeypatch, item, published=time.time() - 300)
    assert outcome == "поздно" and avito.events == [] and m.count("late") == 1 and store.was_checked("77", 30000)
    assert _below_market(tmp_path / "b", monkeypatch, item, published=time.time() - 30)[4] == "мгновенно"
    assert _below_market(tmp_path / "c", monkeypatch, item, seen_ago=3 * 3600)[4] == "поздно"
    bumped = _below_market(tmp_path / "e", monkeypatch, item, published=time.time() - 10, date="1 час назад")
    assert bumped[4] == "поздно"
    assert _below_market(tmp_path / "f", monkeypatch, item, published=time.time() - 10, date="1 минуту назад")[4] == "мгновенно"
    monkeypatch.setattr(settings, "max_post_delay_sec", 0)
    assert _below_market(tmp_path / "d", monkeypatch, item, published=time.time() - 300)[4] == "мгновенно"
    monkeypatch.setattr(settings, "max_post_delay_sec", 12 * 3600)
    assert _below_market(tmp_path / "g", monkeypatch, item, published=time.time() - 13 * 3600)[4] == "поздно"
    assert _below_market(tmp_path / "h", monkeypatch, item, published=time.time() - 11 * 3600)[4] == "мгновенно"


def test_all_instant_posts_go_out_before_item_checks(tmp_path, monkeypatch):
    item = (FIX / "item_14pro.html").read_text(encoding="utf-8")

    async def no_photos(urls, limit):
        return []

    monkeypatch.setattr(mon, "download_photos", no_photos)
    monkeypatch.setattr(mon, "CHECK_POLL_WAIT_SEC", 0)
    monkeypatch.setattr(settings, "ai_provider", "none")
    monkeypatch.setattr(settings, "instant_below_min", True)
    monkeypatch.setattr(settings, "group_chat_id", -5)
    store = Store(tmp_path / "t.sqlite")
    for condition in ("Отличное", "Хорошее"):
        store.save_eval("14 Pro", 128, condition, 40000, 45000)
    avito = Avito(item_html=item)
    m = mon.Monitor(Bot(avito.events), store, avito)
    cards = [Card(id=str(i), title="iPhone 14 Pro, 128 ГБ", price=30000 + i, url=f"https://www.avito.ru/krasnodar/x_{i}",
                  snippet="Целый, всё работает, Face ID работает", condition="Хорошее",
                  seller=f"Продавец {i}", seller_url=f"https://www.avito.ru/brands/s{i}") for i in (1, 2)]

    async def run():
        deferred = []
        outcomes = [await m.consider(c, "Краснодар", deferred) for c in cards]
        await asyncio.sleep(0.1)
        posted_first = [e[0] for e in avito.events]
        for args in deferred:
            await m.deep_check(*args)
        await m.drain()
        return outcomes, posted_first

    outcomes, posted_first = asyncio.run(run())
    assert outcomes == ["мгновенно", "мгновенно"] and posted_first == ["post", "post"]
    assert [e[0] for e in avito.events][2:] == ["fetch", "fetch"]


def test_server_error_retries_json_instead_of_loading_the_page(tmp_path, monkeypatch):
    from bot.avito import Unavailable
    monkeypatch.setattr(mon, "SERVER_ERROR_RETRY_SEC", 0)
    monkeypatch.setattr(settings, "fast_json", True)
    calls = []

    class Flaky:
        proxy = None

        def __init__(self, failures):
            self.failures = failures

        async def catalog(self, path):
            calls.append("json")
            if self.failures:
                self.failures -= 1
                raise Unavailable(503)
            return _catalog()

        async def fetch(self, url, aux=False):
            calls.append("html")
            return ""

    async def location():
        return 1

    def cards_with(failures, name):
        m = mon.Monitor(None, Store(tmp_path / name), Flaky(failures))
        m.location_id = location
        return asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, True))

    assert cards_with(2, "a.sqlite") == [] and calls == ["json", "json"]
    calls.clear()
    assert len(cards_with(1, "b.sqlite")) == 3 and calls == ["json", "json"]


def test_repeated_list_failures_back_off_and_reload_the_page_on_the_third(tmp_path, monkeypatch):
    from bot.avito import Unavailable
    monkeypatch.setattr(mon, "SERVER_ERROR_RETRY_SEC", 0)
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(mon, "is_night", lambda: False)
    calls = []

    class Down:
        proxy = None

        async def catalog(self, path):
            calls.append("json")
            raise Unavailable("timeout")

        async def fetch(self, url, aux=False):
            calls.append("html")
            return ""

    async def location():
        return 1

    m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), Down())
    m.location_id = location

    async def run():
        results = []
        for _ in range(3):
            results.append(await m.page_cards("krasnodar", "Краснодар", 1, True))
            results.append(m.fast_delay())
        return results

    first, delay1, second, delay2, third, delay3 = asyncio.run(run())
    assert first == second == [] and delay1 >= 2 and delay2 >= 4
    assert calls == ["json", "json", "json", "html", "html"] and m.list_failures == 0


def test_list_is_slimmed_in_the_browser_without_losing_parsed_fields():
    from playwright.async_api import async_playwright
    from bot.avito import SLIM_JS
    data = _catalog()

    async def run():
        async with async_playwright() as pw:
            try:
                browser = await pw.chromium.launch(headless=True)
            except Exception as e:
                pytest.skip(f"Chromium недоступен: {e}")
            page = await browser.new_page()
            items = await page.evaluate(f"(body) => ({SLIM_JS})(body)", data)
            await browser.close()
            return items

    items = asyncio.run(run())
    assert parse_catalog({"catalog": {"items": items}}) == parse_catalog(data)
    assert len(json.dumps(items, ensure_ascii=False)) < 0.6 * len(json.dumps(data, ensure_ascii=False))


def test_release_memory_runs_everywhere():
    from bot.watchdog import release_memory
    release_memory()


def test_search_tab_recycling_avoids_the_deep_pass_and_recent_blocks(tmp_path):
    calls = []

    class Tabs:
        proxy = None

        async def recycle(self, url):
            calls.append(url)
            return True

    m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), Tabs())

    async def run():
        now = time.monotonic()
        m.recycled, m.next_deep, m.last_block = now - mon.RECYCLE_SEC - 1, now + 30, float("-inf")
        m.recycle_tab()
        m.next_deep = now + 300
        m.last_block = now
        m.recycle_tab()
        m.last_block = float("-inf")
        m.recycle_tab()
        m.recycle_tab()
        await asyncio.sleep(0)

    asyncio.run(run())
    assert len(calls) == 1 and "/krasnodar/" in calls[0]


def test_unknown_city_id_falls_back_to_pages_and_retries_later(tmp_path, monkeypatch):
    html_pages, lookups = [], []

    async def search_page(self, region, rname, page):
        html_pages.append(page)
        return []

    async def failing_lookup():
        lookups.append(1)
        raise RuntimeError("429")

    monkeypatch.setattr(mon.Monitor, "search_page", search_page)
    monkeypatch.setattr(settings, "fast_json", True)
    m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), Avito(_catalog()))
    monkeypatch.setattr(m.evaluation, "location_id", failing_lookup)
    asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, light=True))
    asyncio.run(m.page_cards("krasnodar", "Краснодар", 1, light=True))
    assert html_pages == [1, 1] and len(lookups) == 1 and not m.avito.events


def test_light_checks_alternate_cities_with_their_own_location(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "fast_json", True)
    store = _store(tmp_path)
    store.set_state("eval_location:Москва", "777")
    avito = Avito(_catalog())
    m = mon.Monitor(None, store, avito)
    m.feed = Searching("moskva")

    async def consider(card, region, deferred=None, group=True):
        return "нет выгоды"

    monkeypatch.setattr(m, "consider", consider)
    for _ in range(4):
        asyncio.run(m.cycle(pages=[1], light=True))
    locations = [p.split("locationId=")[1].split("&")[0] for kind, p in avito.events
                 if kind == "catalog" and "110617" not in p]
    assert locations[0] != "777" and locations[1] == "777" and locations[0] == locations[2] and locations[3] == "777"
    assert not any("user=1" in p for kind, p in avito.events if kind == "catalog")
    assert not any("621540" in p for kind, p in avito.events if kind == "catalog")


def city_monitor(tmp_path, monkeypatch, avito):
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(settings, "avito_eval", False)
    store = _store(tmp_path)
    store.set_state("eval_location:Москва", "777")
    m = mon.Monitor(None, store, avito)
    m.feed = Searching("moskva")

    async def consider(card, region, deferred=None, group=True):
        return "нет выгоды"

    async def search_page(region, rname, page):
        return []

    monkeypatch.setattr(m, "consider", consider)
    monkeypatch.setattr(m, "search_page", search_page)
    return m


def test_status_remembers_when_each_city_last_returned_listings(tmp_path, monkeypatch):
    m = city_monitor(tmp_path, monkeypatch, Avito(_catalog()))
    assert m.status["cities"] == {}
    asyncio.run(m.cycle(pages=[1], light=True))
    assert list(m.status["cities"]) == ["krasnodar"]
    asyncio.run(m.cycle(pages=[1], light=True))
    assert set(m.status["cities"]) == {"krasnodar", "moskva"}
    before = dict(m.status["cities"])
    m.avito = Avito(None)
    asyncio.run(m.cycle(pages=[1], light=True))
    asyncio.run(m.cycle(pages=[1], light=True))
    assert m.status["cities"] == before and m.status["last_check"] > max(before.values())


def test_light_cycles_keep_routine_lines_out_of_the_info_log(tmp_path, monkeypatch, caplog):
    import logging
    m = city_monitor(tmp_path, monkeypatch, Avito(_catalog()))
    m.store.set_state("bootstrapped", "1")
    monkeypatch.setattr(mon.Monitor, "fresh_enough", staticmethod(lambda card, page, max_age: False))
    with caplog.at_level(logging.DEBUG, logger="bot.monitor"):
        asyncio.run(m.cycle(pages=[1], light=True))
    info = [r.getMessage() for r in caplog.records if r.name == "bot.monitor" and r.levelno >= logging.INFO]
    debug = [r.getMessage() for r in caplog.records if r.name == "bot.monitor" and r.levelno == logging.DEBUG]
    assert not [line for line in info if "за цикл" in line or "(JSON)" in line]
    assert any("Рынок за цикл" in line for line in debug) and any("стр.1 (JSON): 3 объявлений" in line for line in debug)
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="bot.monitor"):
        asyncio.run(m.cycle(light=True))
    info = [r.getMessage() for r in caplog.records if r.name == "bot.monitor" and r.levelno >= logging.INFO]
    for line in ("Метки Авито за цикл", "Рынок за цикл", "Кандидаты за цикл: нет", "стр.1 (JSON): 3 объявлений"):
        assert any(line in message for message in info), line
    monkeypatch.setattr(mon.Monitor, "fresh_enough", staticmethod(lambda card, page, max_age: True))
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        asyncio.run(m.cycle(pages=[1], light=True))
    assert [r.getMessage() for r in caplog.records if "Кандидаты за цикл" in r.getMessage()] == ["Кандидаты за цикл: нет выгоды 3"]
