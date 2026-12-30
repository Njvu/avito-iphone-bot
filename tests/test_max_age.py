import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot.feed as feed
import bot.monitor as mon
from bot import userbot
from bot.config import settings


@pytest.fixture(autouse=True)
def day_rule_only(monkeypatch):
    monkeypatch.setattr(settings, "max_send_age_min", 0)
from bot.db import Store
from bot.matching import Filters
from bot.parser import MAX_USER_AGE_HOURS, Card, listing_age, parse_age, parse_item, too_old
from test_fast_json import Avito, Bot
from test_feed import KRD, Fanout, Users, card, due_now, live, make, no_storage, offer, run_jobs
from test_userbot import start_tester, store  # noqa: F401

ROOT = Path(__file__).parent.parent
HOUR = 3600
NOW = datetime(2026, 11, 8, 15, 0).timestamp()
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября",
          "декабря")
CLEAN = "Отличное состояние, Face ID работает, iCloud чистый"
HINT = "Приходят только объявления не старше 24 часов"


def listing(**kw):
    return Card(id="1", title="iPhone 13, 128 ГБ", price=40000, url="https://www.avito.ru/krasnodar/telefony/x_1", **kw)


def aged(cid="1", price=40000, published=None, date=""):
    c = card(cid, price)
    c.published, c.date = published, date
    return c


def ago(hours):
    d = datetime.now() - timedelta(hours=hours)
    return f"{d.day} {MONTHS[d.month - 1]} {d.year} в {d:%H:%M}"


def page(monkeypatch, posted, description=CLEAN):
    item = SimpleNamespace(params={"Состояние": "Отличное"}, description=description, seller="Иван",
                           seller_url="https://www.avito.ru/user/ivan", seller_label="Частное лицо", photos=[],
                           posted=posted)
    monkeypatch.setattr(feed, "parse_item", lambda html: item)


def chats(f):
    return [list(sent) for sent, _ in f.fanout.sent]


def test_fresh_listing_is_young():
    age = listing_age(listing(published=NOW - 600, date="10 минут назад"), now=NOW)
    assert age == pytest.approx(1 / 6) and not too_old(age)
    assert not too_old(listing_age(listing(date="23 часа назад"), now=NOW))
    assert not too_old(listing_age(listing(), "сегодня в 14:30", now=NOW))


def test_listing_older_than_a_day_is_too_old():
    assert MAX_USER_AGE_HOURS == 24
    assert listing_age(listing(published=NOW - 25 * HOUR), now=NOW) == 25
    assert too_old(listing_age(listing(published=NOW - 25 * HOUR, date="1 день назад"), now=NOW))
    assert too_old(listing_age(listing(), "вчера в 14:00", now=NOW))
    assert too_old(listing_age(listing(date="1 день назад"), now=NOW))


def test_raised_listing_counts_from_its_original_date():
    raised = listing(published=NOW - 60, date="2 дня назад")
    assert listing_age(raised, now=NOW) == 48 and too_old(listing_age(raised, now=NOW))
    assert too_old(listing_age(listing(published=NOW - 60, date="1 день назад"), now=NOW))
    only_raise = listing(published=NOW - 60, date="1 минуту назад")
    assert not too_old(listing_age(only_raise, now=NOW))
    assert listing_age(only_raise, "5 ноября в 10:00", now=NOW) == 77


def test_page_date_comes_from_the_listing_page():
    html = '<html><body><h1>iPhone 13</h1><span data-marker="item-view/item-date">· 5 ноября в 10:00</span></body></html>'
    posted = parse_item(html).posted
    assert posted == "5 ноября в 10:00"
    assert too_old(listing_age(listing(published=NOW - 60, date="1 минуту назад"), posted, now=NOW))


def test_unknown_age_is_none_and_not_too_old():
    assert listing_age(listing(), now=NOW) is None and listing_age(listing(date="недавно"), "", now=NOW) is None
    assert not too_old(None)


def test_saved_search_label_keeps_ageing_while_the_check_waits():
    c = listing(date="23 часа назад")
    assert listing_age(c, now=NOW, read_at=NOW) == 23
    assert listing_age(c, now=NOW, read_at=NOW - 2 * HOUR) == 25
    assert listing_age(listing(published=NOW - 2 * HOUR), now=NOW, read_at=NOW - HOUR) == 2


def test_fresh_listing_reaches_users_instantly_and_after_the_page(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    page(monkeypatch, ago(0.1))
    offer(f, aged(published=time.time() - 60, date="1 минуту назад"))
    run_jobs(m)
    assert chats(f) == [[1]] and f.fanout.edited == [(1, 101)] and not f.fanout.deleted
    assert f.users.deliveries == {("1", 1): 101}


def test_listing_older_than_a_day_never_reaches_users(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="bot.feed")
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    offer(f, aged(published=time.time() - 25 * HOUR, date="1 день назад"))
    assert not m.jobs and not f.fanout.sent and not f.users.checks and not f.users.deliveries
    assert any(r.levelno == logging.INFO and "старше 24 ч" in r.getMessage() for r in caplog.records)


def test_raised_listing_with_an_old_original_date_never_reaches_users(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    offer(f, aged(published=time.time() - 60, date="2 дня назад"))
    offer(f, aged("2", published=time.time() - 60, date="1 день назад"))
    assert not m.jobs and not f.fanout.sent


def test_page_with_an_old_original_date_takes_the_instant_post_back(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="bot.feed")
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    page(monkeypatch, ago(72))
    offer(f, aged(published=time.time() - 60, date="1 минуту назад"))
    run_jobs(m)
    assert chats(f) == [[1]] and f.fanout.deleted == [(1, 101)] and not f.fanout.edited
    assert not live(f.users) and f.users.retracted == {("1", 1)} and not f.users.checks
    assert any(r.getMessage().startswith("Пользователям: снято у 1: объявление старше 24 ч — iPhone 13 128 ГБ, цена 40 000 ₽")
               for r in caplog.records)


def test_late_send_after_the_page_check_respects_the_age(monkeypatch):
    needs_storage = Filters(cities=KRD, storages=frozenset({256}))
    description = f"{CLEAN}, память 256 ГБ"
    f, m = make([(1, needs_storage, frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch,
                description=description)
    page(monkeypatch, ago(25), description)
    offer(f, no_storage(aged(published=time.time() - 60, date="1 минуту назад")))
    run_jobs(m)
    assert chats(f) == [[2]] and f.fanout.deleted == [(2, 102)] and not live(f.users) and not f.users.checks
    page(monkeypatch, ago(1), description)
    offer(f, no_storage(aged("2", published=time.time() - 60, date="1 минуту назад")))
    run_jobs(m)
    assert chats(f) == [[2], [2], [1]] and live(f.users) == {("2", 2): 102, ("2", 1): 101}


@pytest.mark.parametrize("waited, late", [(2, []), (0, [[2]])])
def test_restored_check_sends_late_only_while_the_listing_is_young(monkeypatch, waited, late):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 1
    offer(f, aged(date="23 часа назад"))
    run_jobs(m)
    assert chats(f) == [[1]] and "1" in f.users.checks
    region, raw, attempt, _ = f.users.checks["1"]
    data = json.loads(raw)
    data["read_at"] -= waited * HOUR
    f.users.checks["1"] = (region, json.dumps(data, ensure_ascii=False), attempt, 0.0)
    f.users.list.append((2, Filters(cities=KRD), frozenset()))
    restarted = feed.UserFeed(m, f.users, f.fanout, lambda: set())
    restarted.recheck()
    run_jobs(m)
    assert chats(f) == [[1], *late] and f.fanout.edited == [(1, 101)] and not f.fanout.deleted
    assert not f.users.checks


def test_retry_after_a_failed_page_takes_back_a_post_whose_page_shows_an_old_original(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 1
    offer(f, aged(published=time.time() - 60, date="1 минуту назад"))
    run_jobs(m)
    assert chats(f) == [[1]] and not f.fanout.edited
    page(monkeypatch, ago(30))
    restarted = feed.UserFeed(m, f.users, f.fanout, lambda: set())
    due_now(restarted)
    restarted.recheck()
    run_jobs(m)
    assert f.fanout.deleted == [(1, 101)] and not live(f.users) and not f.users.checks


def test_price_drop_of_a_listing_older_than_a_day_reaches_nobody_new(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, price_max=39500), frozenset())],
                monkeypatch)
    offer(f, aged(published=time.time() - 23 * HOUR, date="23 часа назад"))
    run_jobs(m)
    assert chats(f) == [[1]]
    offer(f, aged(price=39000, published=time.time() - 25 * HOUR, date="1 день назад"))
    assert not m.jobs and chats(f) == [[1]] and not f.fanout.deleted


def test_unknown_age_keeps_the_old_behaviour_and_is_logged(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="bot.feed")
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    offer(f, card())
    run_jobs(m)
    assert chats(f) == [[1]] and f.fanout.edited == [(1, 101)] and f.users.deliveries == {("1", 1): 101}
    info = [r.getMessage() for r in caplog.records if r.name == "bot.feed" and r.levelno == logging.INFO]
    assert any("возраст объявления по выдаче неизвестен" in line for line in info)
    assert any("возраст объявления неизвестен и по странице" in line for line in info)


def test_group_posting_ignores_the_user_age_rule(tmp_path, monkeypatch):
    async def no_photos(urls, limit):
        return []

    monkeypatch.setattr(mon, "download_photos", no_photos)
    monkeypatch.setattr(mon, "CHECK_POLL_WAIT_SEC", 0)
    monkeypatch.setattr(settings, "instant_below_min", True)
    monkeypatch.setattr(settings, "group_chat_id", -5)
    monkeypatch.setattr(settings, "max_post_delay_sec", 0)
    store = Store(tmp_path / "t.sqlite")
    for condition in ("Отличное", "Хорошее"):
        store.save_eval("14 Pro", 128, condition, 40000, 45000)
    avito = Avito(item_html=(ROOT / "tests" / "fixtures" / "item_14pro.html").read_text(encoding="utf-8"))
    m = mon.Monitor(Bot(avito.events), store, avito)
    users = Users([(1, Filters(cities=KRD), frozenset())])
    m.feed = feed.UserFeed(m, users, Fanout(), lambda: set())

    def phone(cid, seller, published, date):
        return Card(id=cid, title="iPhone 14 Pro, 128 ГБ", price=30000, url=f"https://www.avito.ru/krasnodar/x_{cid}",
                    snippet="Целый, всё работает, Face ID работает", condition="Хорошее", seller=seller,
                    seller_url=f"https://www.avito.ru/user/{cid}", published=published, date=date)

    async def run(c):
        outcome = await m.consider(c, "Краснодар")
        await m.drain()
        return outcome

    old = phone("77", "Иван", time.time() - 60, "2 дня назад")
    assert asyncio.run(run(old)) == "мгновенно" and store.get_sent("77") is not None
    assert not m.feed.fanout.sent and not users.deliveries
    young = phone("78", "Пётр", time.time() - 60, "1 минуту назад")
    assert asyncio.run(run(young)) == "мгновенно" and store.get_sent("78") is not None
    assert [list(sent) for sent, _ in m.feed.fanout.sent] == [[1]] and set(users.deliveries) == {("78", 1)}


def test_search_editor_says_only_fresh_listings_arrive():
    app = (ROOT / "webapp" / "app.js").read_text(encoding="utf-8")
    editor = app.split("function renderSearchEditorNow", 1)[1].split("function renderSearchEditor()", 1)[0]
    assert f'<div class="tiny field-hint">{HINT}.</div>' in editor


@pytest.mark.parametrize("label, instant", [("1 минуту назад", [[1]]), ("", [])])
def test_page_verdict_is_saved_so_an_old_listing_never_comes_back(monkeypatch, label, instant):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, price_max=39500), frozenset())],
                monkeypatch)
    page(monkeypatch, ago(72))
    offer(f, aged(published=time.time() - 60, date=label))
    run_jobs(m)
    assert chats(f) == instant and f.fanout.deleted == [(1, 101)] * len(instant) and not live(f.users)
    offer(f, aged(price=39000, published=time.time() - 30, date=label))
    assert not m.jobs and chats(f) == instant
    restarted = feed.UserFeed(m, f.users, f.fanout, lambda: set())
    offer(restarted, aged(price=38000, published=time.time() - 10, date=label))
    assert not m.jobs and chats(f) == instant and not live(f.users)


def test_age_from_an_earlier_page_check_blocks_a_later_raise(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, price_max=39500), frozenset())],
                monkeypatch)
    page(monkeypatch, ago(20))
    offer(f, aged(published=time.time() - 60, date="1 минуту назад"))
    run_jobs(m)
    assert chats(f) == [[1]] and f.fanout.edited == [(1, 101)]
    f.users.born["1"] -= 5 * HOUR
    restarted = feed.UserFeed(m, f.users, f.fanout, lambda: set())
    offer(restarted, aged(price=39000, published=time.time() - 30, date="1 минуту назад"))
    assert not m.jobs and chats(f) == [[1]]


def test_card_with_only_the_raise_time_waits_for_the_page_date(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, price_max=39500), frozenset())],
                monkeypatch)
    page(monkeypatch, ago(0.1))
    offer(f, aged(published=time.time() - 60))
    run_jobs(m)
    assert chats(f) == [[1]] and not f.fanout.edited and f.users.deliveries == {("1", 1): 101}
    offer(f, aged(price=39000, published=time.time() - 30))
    run_jobs(m)
    assert chats(f) == [[1], [2]] and f.fanout.edited == [(2, 102)] and not f.fanout.deleted
    page(monkeypatch, "")
    offer(f, aged("2", published=time.time() - 60))
    run_jobs(m)
    assert chats(f) == [[1], [2], [1]] and f.fanout.edited == [(2, 102)] and ("2", 1) in f.users.deliveries


def test_page_check_takes_back_only_posts_sent_when_the_listing_was_already_old(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, price_max=39500), frozenset())],
                monkeypatch)
    offer(f, aged(date="1 час назад"))
    run_jobs(m)
    assert chats(f) == [[1]] and f.fanout.edited == [(1, 101)]
    f.users.times[("1", 1)] -= 23 * HOUR
    m.page_failures = 1
    offer(f, aged(price=39000, date="23 часа назад"))
    run_jobs(m)
    assert chats(f) == [[1], [2]] and "1" in f.users.checks
    page(monkeypatch, ago(24.5))
    due_now(f)
    f.recheck()
    run_jobs(m)
    assert f.fanout.deleted == [(2, 102)] and live(f.users) == {("1", 1): 101} and f.users.retracted == {("1", 2)}
    assert f.fanout.edited == [(1, 101), (1, 101)] and chats(f) == [[1], [2]] and not f.users.checks


@pytest.mark.parametrize("posted_hours, deleted", [(25, []), (72, [(1, 101)])])
def test_check_saved_without_read_at_keeps_posts_that_were_young_when_sent(monkeypatch, posted_hours, deleted):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 1
    offer(f, aged(date="23 часа назад"))
    run_jobs(m)
    region, raw, attempt, _ = f.users.checks["1"]
    data = json.loads(raw)
    del data["read_at"]
    f.users.checks["1"] = (region, json.dumps(data, ensure_ascii=False), attempt, 0.0)
    f.users.times[("1", 1)] -= 2 * HOUR
    f.users.list.append((2, Filters(cities=KRD), frozenset()))
    page(monkeypatch, ago(posted_hours))
    restarted = feed.UserFeed(m, f.users, f.fanout, lambda: set())
    restarted.recheck()
    run_jobs(m)
    assert chats(f) == [[1]] and f.fanout.deleted == deleted and not f.users.checks
    assert f.fanout.edited == ([] if deleted else [(1, 101)])


def test_page_date_is_read_against_the_time_the_page_was_fetched(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    fetched = time.time() - 100

    async def cached(url):
        return "<html></html>", fetched

    m.item_page = cached
    seen = []
    real = feed.listing_born

    def spy(c, posted="", now=None, read_at=None, page_at=None):
        seen.append(page_at)
        return real(c, posted, now, read_at, page_at)

    monkeypatch.setattr(feed, "listing_born", spy)
    offer(f, aged(date="1 минуту назад"))
    run_jobs(m)
    assert seen[-1] == fetched and chats(f) == [[1]]


def test_cached_page_date_is_not_misread_after_midnight():
    fetched = datetime(2026, 11, 8, 23, 59).timestamp()
    now = datetime(2026, 11, 9, 0, 0, 30).timestamp()
    assert too_old(listing_age(listing(), "вчера в 23:58", now=now, page_at=fetched))
    assert listing_age(listing(), "сегодня в 23:50", now=now, page_at=fetched) == pytest.approx(10.5 / 60)
    assert not too_old(listing_age(listing(), "вчера в 23:58", now=now))


def test_cached_item_page_keeps_the_time_it_was_fetched(tmp_path):
    avito = Avito(item_html="<html>x</html>")
    m = mon.Monitor(Bot(avito.events), Store(tmp_path / "t.sqlite"), avito)

    async def twice():
        first = await m.item_page("u")
        await asyncio.sleep(0.05)
        return first, await m.item_page("u"), await m.item_html("u")

    before = time.time()
    first, second, html = asyncio.run(twice())
    assert first == second and first[0] == html == "<html>x</html>"
    assert before + 0.04 <= first[1] <= time.time() - 0.04 and avito.events == [("fetch", "u")]


def test_coarse_labels_give_only_a_lower_bound_for_the_user_rule():
    after_midnight = datetime(2026, 11, 8, 0, 20)
    assert parse_age("вчера", after_midnight) == 24.0
    assert parse_age("вчера", after_midnight, strict=True) == pytest.approx(1 / 3)
    assert parse_age("сегодня", after_midnight, strict=True) == 0.0
    assert parse_age("7 ноября", after_midnight) == pytest.approx(24 + 1 / 3)
    assert parse_age("7 ноября", after_midnight, strict=True) == pytest.approx(1 / 3)
    assert parse_age("6 ноября", after_midnight, strict=True) == pytest.approx(24 + 1 / 3)
    afternoon = datetime(2026, 11, 8, 15, 0)
    assert parse_age("9 ноября в 12:00", afternoon) == 0.0
    assert parse_age("9 ноября в 12:00", afternoon, strict=True) is None
    assert parse_age("8 ноября в 15:05", afternoon, strict=True) == 0.0
    assert parse_age("8 ноября 2025 в 15:00", afternoon, strict=True) == 8760
    moment = after_midnight.timestamp()
    assert not too_old(listing_age(listing(date="вчера"), now=moment))
    assert not too_old(listing_age(listing(), "7 ноября", now=moment))
    assert too_old(listing_age(listing(date="6 ноября"), now=moment))


def test_one_hour_label_of_the_list_does_not_age_a_fresh_listing():
    fresh = listing(published=NOW - 70, date="1 час назад")
    assert listing_age(fresh, now=NOW) == pytest.approx(70 / HOUR) and not too_old(listing_age(fresh, now=NOW))
    assert listing_age(listing(date="1 час назад"), now=NOW) == 1
    assert listing_age(listing(published=NOW - 70, date="2 часа назад"), now=NOW) == 2
