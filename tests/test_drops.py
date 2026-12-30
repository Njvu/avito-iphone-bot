import asyncio
import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

import bot.drops as drops
import bot.feed as feed
import bot.monitor as mon
from bot.avito import Unavailable
from bot.catalog import MODEL_IDS, MODEL_PARAM
from bot.config import settings
from bot.db import Store
from bot.matching import Filters
from bot.models import detect_phone
from bot.users import Users as RealUsers
from test_feed import KRD, Fanout, card, due_now, make, no_storage, real_feed, run_jobs

DROPS = Filters(cities=KRD, price_drops=True)
MSK = frozenset({"moskva"})
NAMES = {v: k for k, v in MODEL_IDS.items()}
LOCATION = 633540


def scan(f, c):
    return f.offer(c, "Краснодар", detect_phone(c.title, ""), scan=True)


def poll(f, c):
    return f.offer(c, "Краснодар", detect_phone(c.title, ""))


def chats(f):
    return [list(sent) for sent, _ in f.fanout.sent]


def first_line(caption):
    return caption.split("\n")[0]


class CountingFanout(Fanout):
    def __init__(self):
        super().__init__()
        self.next = 1000

    async def broadcast(self, chats, photo, caption, markup=None, silent=frozenset()):
        await super().broadcast(chats, photo, caption, markup, silent)
        ids = {}
        for uid in chats:
            self.next += 1
            ids[uid] = self.next
        return ids


def test_price_drop_counts_from_500_rub_below_the_saved_price(monkeypatch):
    f, m = make([(1, DROPS, frozenset())], monkeypatch)
    f.users.prices["1"] = 40000
    assert scan(f, card(price=39600)) is None and not m.jobs and f.users.prices["1"] == 39600
    assert scan(f, card(price=39101)) is None and not m.jobs and f.users.prices["1"] == 39101
    assert scan(f, card(price=38601)) == 1
    run_jobs(m)
    assert chats(f) == [[1]] and first_line(f.fanout.sent[0][1]) == "📉 Цена снижена с 39 101 до 38 601 ₽ (−500 ₽)"


def test_scanner_without_a_saved_price_only_remembers_it(monkeypatch):
    f, m = make([(1, DROPS, frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch)
    assert scan(f, card(price=40000)) is None
    assert not m.jobs and not f.fanout.sent and f.users.prices == {"1": 40000} and not f.users.checks
    assert scan(f, card(price=40000)) is None and not m.jobs


def test_drop_post_starts_with_the_price_drop_and_says_the_listing_is_old(monkeypatch):
    f, m = make([(1, DROPS, frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch)
    monkeypatch.setattr(m, "post_delay", lambda c, coarse=True: 7200)
    f.users.prices["1"] = 45000
    assert scan(f, card(price=39000)) == 1
    run_jobs(m)
    caption = f.fanout.sent[0][1]
    assert first_line(caption) == "📉 Цена снижена с 45 000 до 39 000 ₽ (−6 000 ₽)"
    assert caption.split(chr(10))[1].startswith("🕰 <b>Старое объявление</b> — опубликовано")
    assert "💰 <b>39 000 ₽</b>" in caption and "✨ Отличное" in caption
    assert f.fanout.edited == [(1, 101)] and first_line(f.fanout.captions[1]) == first_line(caption)
    assert "Старое объявление" in f.fanout.captions[1] and not f.fanout.deleted
    plain = feed.user_caption(m, card(price=39000), "Краснодар", detect_phone("iPhone 13, 128 ГБ"), None,
                              feed.caption_damage("", ""), "", "", "")
    assert first_line(plain).startswith("🕰 <b>Старое объявление</b>")


def test_drop_is_not_repeated_for_the_same_price_but_a_lower_one_is_sent(monkeypatch):
    f, m = make([(1, DROPS, frozenset())], monkeypatch)
    f.users.prices["1"] = 45000
    assert scan(f, card(price=40000)) == 1
    run_jobs(m)
    assert scan(f, card(price=45000)) is None and not m.jobs
    assert scan(f, card(price=40000)) == 0 and not m.jobs
    assert poll(f, card(price=45000)) is None and poll(f, card(price=40000)) == 0 and not m.jobs
    assert scan(f, card(price=39000)) == 1
    run_jobs(m)
    assert chats(f) == [[1], [1]]
    assert first_line(f.fanout.sent[1][1]) == "📉 Цена снижена с 40 000 до 39 000 ₽ (−1 000 ₽)"


def test_drop_post_replaces_the_delivery_and_is_remembered_across_restarts(monkeypatch):
    db = sqlite3.connect(":memory:")
    f, m = real_feed(monkeypatch, db, [DROPS])
    f.fanout = CountingFanout()
    poll(f, card(price=45000))
    run_jobs(m)
    assert db.execute("SELECT message_id, deleted FROM deliveries").fetchall() == [(1001, 0)]
    restarted = feed.UserFeed(m, RealUsers(db), f.fanout, lambda: {1})
    assert scan(restarted, card(price=40000)) == 1
    run_jobs(m)
    assert chats(restarted) == [[1], [1]] and first_line(f.fanout.sent[1][1]).startswith("📉 Цена снижена с 45 000 до 40 000")
    assert db.execute("SELECT message_id, deleted FROM deliveries").fetchall() == [(1002, 0)]
    assert db.execute("SELECT card_id, user_id, price, old_price FROM price_drop_sent").fetchall() == [("1", 1, 40000, 45000)]
    assert f.fanout.edited == [(1, 1001), (1, 1002)] and not f.fanout.deleted
    again = feed.UserFeed(m, RealUsers(db), f.fanout, lambda: {1})
    for price in (40000, 45000, 40000):
        scan(again, card(price=price))
    assert not m.jobs and len(f.fanout.sent) == 2
    assert again.users.live_deliveries("1") == {1: 1002}


def test_drops_only_search_gets_only_price_drops_and_keeps_them_after_the_check(monkeypatch):
    only = Filters(cities=KRD, price_drops=True, drops_only=True)
    f, m = make([(1, only, frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch)
    poll(f, card(price=45000))
    run_jobs(m)
    assert chats(f) == [[2]]
    assert poll(f, card(price=44800)) is None and not m.jobs
    assert poll(f, card(price=40000)) == 1
    run_jobs(m)
    assert chats(f) == [[2], [1]] and first_line(f.fanout.sent[1][1]) == "📉 Цена снижена с 44 800 до 40 000 ₽ (−4 800 ₽)"
    assert not f.fanout.deleted and (1, 101) in f.fanout.edited and set(f.users.deliveries) == {("1", 1), ("1", 2)}


def test_scanner_sends_nothing_to_people_without_price_drops(monkeypatch):
    f, m = make([(1, DROPS, frozenset()), (2, Filters(cities=KRD), frozenset()),
                 (3, Filters(cities=KRD, price_max=41000), frozenset())], monkeypatch)
    f.users.prices["1"] = 45000
    assert scan(f, card(price=40000)) == 1
    run_jobs(m)
    assert chats(f) == [[1]] and set(f.users.deliveries) == {("1", 1)}


def test_regular_poll_sends_drops_only_to_people_who_catch_them(monkeypatch):
    f, m = make([(1, DROPS, frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch)
    poll(f, card(price=45000))
    run_jobs(m)
    assert chats(f) == [[1, 2]]
    assert poll(f, card(price=40000)) == 1
    run_jobs(m)
    assert chats(f) == [[1, 2], [1]] and first_line(f.fanout.sent[1][1]).startswith("📉")


def test_person_in_both_lists_gets_one_post_with_the_drop(monkeypatch):
    f, m = make([(1, Filters(cities=KRD, price_max=41000, price_drops=True), frozenset()),
                 (2, Filters(cities=KRD, price_max=41000), frozenset())], monkeypatch)
    assert poll(f, card(price=45000)) is None and not m.jobs
    assert poll(f, card(price=40000)) == 1
    run_jobs(m)
    assert sorted((sent, caption.startswith("📉"), "Старое объявление" in caption) for sent, caption in f.fanout.sent) == [
        ([1], True, True), ([2], True, False)]
    assert f.users.deliveries == {("1", 1): 101, ("1", 2): 102}


@pytest.mark.parametrize("was, line", [(17000, "📉 Цена снижена с 17 000 до 15 999 ₽ (−1 001 ₽)"),
                                       (16200, "📉 Цена снижена с 16 200 до 15 999 ₽ (−201 ₽)")])
def test_listing_seen_at_a_higher_price_comes_to_ordinary_people_as_a_price_drop_not_as_old(monkeypatch, was, line):
    f, m = make([(1, Filters(cities=KRD, price_max=16000), frozenset())], monkeypatch)
    monkeypatch.setattr(m, "post_delay", lambda c, coarse=True: 978)
    assert poll(f, card(price=was)) is None and not m.jobs
    poll(f, card(price=15999))
    run_jobs(m)
    caption = f.fanout.sent[0][1]
    assert chats(f) == [[1]] and first_line(caption) == line and "Старое объявление" not in caption
    assert "💰 <b>15 999 ₽</b>" in caption and not f.users.drop_rows
    assert f.fanout.edited == [(1, 101)] and first_line(f.fanout.captions[1]) == line
    assert "Старое объявление" not in f.fanout.captions[1]


def test_price_drop_of_an_ordinary_post_survives_a_retried_check_and_a_held_post(monkeypatch):
    f, m = make([(1, Filters(cities=KRD, price_max=16000), frozenset())], monkeypatch)
    monkeypatch.setattr(m, "post_delay", lambda c, coarse=True: 978)
    m.page_failures = 1
    poll(f, card(price=17000))
    poll(f, card(price=15999))
    run_jobs(m)
    assert json.loads(f.users.checks["1"][1])["was"] == 17000 and not f.fanout.edited
    due_now(f)
    f.recheck()
    run_jobs(m)
    assert first_line(f.fanout.captions[1]) == "📉 Цена снижена с 17 000 до 15 999 ₽ (−1 001 ₽)"
    held = card(price=15999)
    asyncio.run(f.release(held, "Краснодар", detect_phone(held.title, ""), None, False, [1], 17000))
    assert first_line(f.fanout.sent[-1][1]) == "📉 Цена снижена с 17 000 до 15 999 ₽ (−1 001 ₽)"


def test_listing_first_seen_long_after_publication_still_comes_as_old(monkeypatch):
    f, m = make([(1, Filters(cities=KRD, price_max=16000), frozenset())], monkeypatch)
    monkeypatch.setattr(m, "post_delay", lambda c, coarse=True: 978)
    poll(f, card(price=15999))
    run_jobs(m)
    caption = f.fanout.sent[0][1]
    assert first_line(caption).startswith("🕰 <b>Старое объявление</b> — опубликовано") and "📉" not in caption
    assert first_line(f.fanout.captions[1]).startswith("🕰 <b>Старое объявление</b>")


def test_price_rise_is_not_called_a_drop(monkeypatch):
    f, m = make([(1, Filters(cities=KRD, price_max=16500), frozenset())], monkeypatch)
    poll(f, card(price=15000))
    run_jobs(m)
    f.users.deliveries.clear()
    poll(f, card(price=16000))
    run_jobs(m)
    assert len(f.fanout.sent) == 2 and "📉" not in f.fanout.sent[1][1]


def test_drop_reaches_people_on_an_old_listing_while_ordinary_posts_keep_the_age_rules(monkeypatch):
    f, m = make([(1, DROPS, frozenset()), (2, Filters(cities=KRD, price_max=41000), frozenset())], monkeypatch)
    monkeypatch.setattr(feed.settings, "max_post_delay_sec", 3600)
    monkeypatch.setattr(m, "post_delay", lambda c, coarse=True: 3 * 86400)
    old = card(price=45000)
    old.date = "3 дня назад"
    assert poll(f, old) is None and not m.jobs
    cheaper = card(price=40000)
    cheaper.date = "3 дня назад"
    assert poll(f, cheaper) == 1
    run_jobs(m)
    assert chats(f) == [[1]] and f.fanout.edited == [(1, 101)] and not f.fanout.deleted
    assert set(f.users.deliveries) == {("1", 1)}


def test_drop_reaches_a_person_who_matches_only_by_the_full_page(monkeypatch):
    f, m = make([(1, DROPS, frozenset()), (2, Filters(cities=KRD, storages=frozenset({128}), price_drops=True), frozenset())],
                monkeypatch, description="128 ГБ, Face ID работает, iCloud чистый")
    f.users.prices["1"] = 45000
    assert scan(f, no_storage(card(price=40000))) == 1
    run_jobs(m)
    assert chats(f) == [[1], [2]] and all(first_line(c).startswith("📉 Цена снижена с 45 000 до 40 000") for _, c in f.fanout.sent)
    assert f.users.drop_receivers("1", 40000) == {1, 2}


def test_retried_check_of_a_scanner_drop_keeps_the_drop_and_skips_ordinary_people(monkeypatch):
    f, m = make([(1, DROPS, frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 1
    f.users.prices["1"] = 45000
    scan(f, card(price=40000))
    run_jobs(m)
    saved = json.loads(f.users.checks["1"][1])
    assert saved["dropped_from"] == 45000 and saved["ordinary"] is False and not f.fanout.edited
    due_now(f)
    f.recheck()
    run_jobs(m)
    assert chats(f) == [[1]] and f.fanout.edited == [(1, 101)] and not f.users.checks
    assert first_line(f.fanout.captions[1]) == "📉 Цена снижена с 45 000 до 40 000 ₽ (−5 000 ₽)"


def test_scanner_leaves_young_listings_to_the_regular_poll(monkeypatch):
    monkeypatch.setattr(feed.settings, "max_post_delay_sec", 12 * 3600)
    f, m = make([], monkeypatch)
    young = card()
    young.published = time.time() - 3600
    old = card("2")
    old.date = "2 дня назад"
    assert f.young(young) and not f.young(old)
    monkeypatch.setattr(m, "post_delay", lambda c, coarse=True: 13 * 3600)
    assert not f.young(young)


def test_price_drop_posts_are_stored_per_price_and_pruned_with_deliveries():
    db = sqlite3.connect(":memory:")
    users = RealUsers(db)
    users.note_drop_sent("c", 1, 40000, 45000)
    users.note_drop_sent("c", 2, 40000, 45000)
    users.note_drop_sent("c", 1, 38000, 40000)
    users.note_drop_sent("d", 3, 10000, 12000)
    assert users.drop_receivers("c", 40000) == {1, 2} and users.drop_receivers("c", 38000) == {1}
    assert users.drop_posts("c") == {1: 40000, 2: 45000}
    db.execute("UPDATE price_drop_sent SET sent_at=? WHERE card_id='d'", ((datetime.now() - timedelta(days=91)).isoformat(),))
    db.commit()
    users.prune(datetime.now())
    assert users.drop_posts("d") == {} and users.drop_posts("c") == {1: 40000, 2: 45000}


def item(cid, title="Samsung Galaxy S20", price=40000, city="krasnodar", hours=72):
    return {"id": cid, "type": "item", "urlPath": f"/{city}/telefony/x_{cid}", "title": title,
            "priceDetailed": {"value": price}, "sortTimeStamp": int((time.time() - hours * 3600) * 1000)}


FULL = [item(i) for i in range(1, 51)]


class Catalog:
    def __init__(self, pages=None):
        self.pages, self.calls = pages or {}, []

    async def catalog(self, path):
        q = parse_qs(urlsplit(path).query)
        assert "user" not in q and q["s"] == ["104"] and q["locationId"] == [str(LOCATION)]
        key = (NAMES[int(q[MODEL_PARAM][0])] if MODEL_PARAM in q else None, int(q["p"][0]))
        self.calls.append(key)
        page = self.pages.get(key, FULL)
        if isinstance(page, Exception):
            raise page
        return None if page is None else {"catalog": {"items": page}}


class Feed:
    def __init__(self, recipients, young=(), found=None):
        self.list, self.young_ids, self.found, self.offered = recipients, set(young), found or {}, []

    def recipients(self):
        return self.list

    def young(self, c):
        return c.id in self.young_ids

    def offer(self, c, region, phone, scan=False):
        self.offered.append((c.id, region, phone.model, scan))
        return self.found.get(c.id)


class Sleeps:
    def __init__(self):
        self.calls = []

    async def __call__(self, seconds):
        self.calls.append(seconds)


def scanner(tmp_path, searches, pages=None, feed_=None, name="t.sqlite"):
    m = mon.Monitor(None, Store(tmp_path / name), Catalog(pages))

    async def city_id(region):
        return LOCATION

    m.city_id = city_id
    d = drops.PriceDrops(m, feed_ or Feed([(1, searches, frozenset())]))
    d.sleep = Sleeps()
    return d, m


def test_pairs_take_cities_and_models_with_the_deepest_search():
    recipients = [(1, [Filters(cities=KRD, models=frozenset({"13", "14"}), price_drops=True, drop_depth=150),
                       Filters(cities=KRD | MSK, price_drops=True, drop_depth=50)], frozenset()),
                  (2, Filters(cities=KRD, models=frozenset({"13"}), price_drops=True, drop_depth=500), frozenset()),
                  (3, Filters(cities=MSK, price_drops=False, drop_depth=500), frozenset()),
                  (4, Filters(cities=MSK, models=frozenset({"13"}), drops_only=True, drop_depth=500), frozenset())]
    pairs = drops.drop_pairs(recipients)
    assert pairs == {("krasnodar", "13"): 500, ("krasnodar", "14"): 150, ("krasnodar", None): 50, ("moskva", None): 50}
    plan = drops.drop_plan(pairs)
    assert plan == ([("krasnodar", None, 1)] + [("krasnodar", "13", p) for p in range(1, 11)]
                    + [("krasnodar", "14", p) for p in range(1, 4)] + [("moskva", None, 1)])
    assert drops.drop_plan(drops.drop_pairs([(1, Filters(cities=KRD, price_drops=True, drop_depth=250), frozenset())])) == [
        ("krasnodar", None, p) for p in range(1, 6)]


def test_round_makes_at_most_40_requests_and_the_next_round_continues(tmp_path):
    models = ["13", "14", "15", "16", "17"]
    d, m = scanner(tmp_path, Filters(cities=KRD, models=frozenset(models), price_drops=True, drop_depth=500))
    plan = [(model, page) for model in models for page in range(1, 11)]
    assert asyncio.run(d.round())["requests"] == 40
    assert m.avito.calls == plan[:40]
    assert asyncio.run(d.round())["requests"] == 40
    assert m.avito.calls[40:] == plan[40:] + plan[:30]


def test_requests_of_a_round_are_spread_evenly_over_15_minutes(tmp_path):
    d, m = scanner(tmp_path, Filters(cities=KRD, price_drops=True, drop_depth=150))
    asyncio.run(d.round())
    assert len(m.avito.calls) == 3 and d.sleep.calls == [300, 300]
    models = frozenset({"13", "14", "15", "16", "17"})
    many, m2 = scanner(tmp_path, Filters(cities=KRD, models=models, price_drops=True, drop_depth=500), name="many.sqlite")
    asyncio.run(many.round())
    assert len(m2.avito.calls) == 40 and many.sleep.calls == [22.5] * 39 and drops.DROP_MIN_PAUSE_SEC == 5


def test_loop_waits_out_the_rest_of_the_15_minutes_after_a_round(tmp_path):
    class Stop(Exception):
        pass

    d, m = scanner(tmp_path, Filters(cities=KRD, price_drops=True, drop_depth=100))
    calls = []

    async def sleep(seconds):
        calls.append(seconds)
        if seconds > 600:
            raise Stop

    d.sleep = sleep
    with pytest.raises(Stop):
        asyncio.run(d.run())
    assert calls[0] == 450 and 899 < calls[1] <= 900 and len(m.avito.calls) == 2


def test_short_or_empty_page_ends_the_pair_until_its_next_pass(tmp_path):
    searches = [Filters(cities=KRD, models=frozenset({"13"}), price_drops=True, drop_depth=250),
                Filters(cities=KRD, price_drops=True, drop_depth=150)]
    d, m = scanner(tmp_path, searches, pages={("13", 2): [item(i) for i in range(1, 45)], (None, 1): []})
    asyncio.run(d.round())
    assert m.avito.calls == [(None, 1), ("13", 1), ("13", 2)]
    asyncio.run(d.round())
    assert m.avito.calls[3:] == [(None, 1), ("13", 1), ("13", 2)]


def test_unavailable_page_is_skipped_and_the_pair_goes_on(tmp_path, caplog):
    d, m = scanner(tmp_path, Filters(cities=KRD, price_drops=True, drop_depth=150),
                   pages={(None, 1): Unavailable("503"), (None, 2): None})
    with caplog.at_level(logging.INFO, logger="bot.drops"):
        stats = asyncio.run(d.round())
    assert m.avito.calls == [(None, 1), (None, 2), (None, 3)] and stats["requests"] == 3 and stats["cards"] == 50
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "стр.1 не загрузилась (503)" in text and "стр.2 — Авито не отдал список" in text


def test_no_requests_without_searches_that_catch_price_drops(tmp_path):
    d, m = scanner(tmp_path, [Filters(cities=KRD, drop_depth=500), Filters(cities=KRD, drops_only=True)])
    assert asyncio.run(d.round())["requests"] == 0
    d.feed.list = []
    assert asyncio.run(d.round())["requests"] == 0
    assert not m.avito.calls and not d.sleep.calls


def test_no_requests_while_the_bot_is_paused(tmp_path):
    d, m = scanner(tmp_path, Filters(cities=KRD, price_drops=True, drop_depth=50))
    m.store.set_state("paused", "1")
    seen = []

    async def sleep(seconds):
        seen.append((seconds, len(m.avito.calls)))
        if len(seen) == 2:
            m.store.set_state("paused", "0")

    d.sleep = sleep
    asyncio.run(d.round())
    assert seen == [(drops.DROP_IDLE_SEC, 0), (drops.DROP_IDLE_SEC, 0)] and m.avito.calls == [(None, 1)]


@pytest.mark.parametrize("hold", ["paused", "held", "block", "unblocking", "captcha", "full_pause", "proxy", "rotation"])
def test_scanner_waits_during_pauses_blocks_ip_changes_and_captcha(tmp_path, monkeypatch, hold):
    monkeypatch.setattr(settings, "block_slowdown_min", 5)
    d, m = scanner(tmp_path, DROPS)

    async def check():
        assert not d.busy()
        if hold == "paused":
            m.store.set_state("paused", "1")
        elif hold == "held":
            m.held_until = time.monotonic() + 60
        elif hold == "block":
            m.last_block = time.monotonic()
        elif hold == "unblocking":
            m.unblocking = True
        elif hold == "captcha":
            m.status["captcha_wait"] = True
        elif hold == "full_pause":
            m.status["pause_until"] = time.time() + 600
        elif hold == "proxy":
            m.proxy_down = 1
        else:
            m.rotation_wanted = asyncio.get_running_loop().create_future()
        return d.busy()

    assert asyncio.run(check())


def test_each_old_card_is_recorded_quietly_and_offered_as_a_scan(tmp_path, caplog):
    page = [item(1, "iPhone 13, 128 ГБ"), item(2, "iPhone 14, 256 ГБ", hours=1), item(3), item(4, "iPhone 15, 128 ГБ", city="sochi"),
            item(5, "iPhone 15 Pro, 256 ГБ", price=60000), item(6, "iPhone 12, 64 ГБ", price=0)]
    found = Feed([(1, DROPS, frozenset())], young={"2"}, found={"1": 2, "5": 0})
    d, m = scanner(tmp_path, DROPS, pages={(None, 1): page}, feed_=found)
    with caplog.at_level(logging.INFO):
        stats = asyncio.run(d.round())
    assert found.offered == [("1", "Краснодар", "13", True), ("5", "Краснодар", "15 Pro", True)]
    assert m.store.seen_at("1") and m.store.seen_at("5") and not any(m.store.seen_at(i) for i in "2346")
    assert m.store.db.execute("SELECT clean FROM listings WHERE id='1'").fetchone() == (0,)
    assert m.count("old_found") == 0 and not any("Новое в выдаче" in r.getMessage() for r in caplog.records)
    assert stats == {"requests": 1, "cards": 6, "drops": 2, "sent": 2}
    assert "Снижения цен: круг — 1 запросов, объявлений 6, снижений 2, разослано 2" in [r.getMessage() for r in caplog.records]


def test_monitor_starts_the_price_drop_loop_once(tmp_path, monkeypatch):
    class Stop(Exception):
        pass

    store = Store(tmp_path / "t.sqlite")
    store.set_state("paused", "1")
    m = mon.Monitor(None, store, type("A", (), {"proxy": None})())
    m.feed = Feed([])
    real_sleep = asyncio.sleep

    async def direct_ip_info(proxy):
        return "RU"

    async def sleep(seconds):
        if seconds == 30:
            raise Stop
        await real_sleep(0)

    monkeypatch.setattr(mon, "direct_ip_info", direct_ip_info)
    monkeypatch.setattr(settings, "proxy_url", "")
    monkeypatch.setattr(mon.asyncio, "sleep", sleep)

    async def twice():
        for _ in range(2):
            with pytest.raises(Stop):
                await m.run()
        return [t.get_name() for t in m.background]

    assert asyncio.run(twice()).count("Снижения цен") == 1
