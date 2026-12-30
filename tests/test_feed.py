import asyncio
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import bot.feed as feed
from bot.matching import Filters, Offer
from bot.models import detect_phone
from bot.parser import Card
from bot.users import Users as RealUsers

KRD = frozenset({"krasnodar"})


class Users:
    def __init__(self, recipients):
        self.list = recipients
        self.deliveries: dict[tuple[str, int], int] = {}
        self.offers = {}
        self.checks = {}
        self.companies = {}
        self.profiles = {}
        self.prices = {}
        self.born = {}
        self.times = {}
        self.removed = set()
        self.retracted = set()
        self.drop_rows = []

    def note_drop_sent(self, card_id, uid, price, old_price):
        self.drop_rows = [r for r in self.drop_rows if r[:3] != (card_id, uid, price)] + [(card_id, uid, price, old_price)]

    def drop_receivers(self, card_id, price):
        return {uid for cid, uid, p, _ in self.drop_rows if cid == card_id and p == price}

    def drop_posts(self, card_id):
        return {uid: old for cid, uid, _, old in self.drop_rows if cid == card_id}

    def feed_price(self, card_id):
        return self.prices.get(card_id)

    def note_feed_price(self, card_id, price):
        self.prices[card_id] = price

    def feed_born(self, card_id):
        return self.born.get(card_id)

    def note_feed_born(self, card_id, born):
        self.born[card_id] = min(born, self.born.get(card_id, born))

    def delivery_times(self, card_id):
        return {uid: at for (cid, uid), at in self.times.items() if cid == card_id}

    def check_pending(self, card_id):
        return card_id in self.checks

    def mark_deleted(self, card_id, uid):
        self.removed.add((card_id, uid))

    def recipients(self, admins):
        return self.list

    def quiet_ids(self, hour):
        return set()

    def seller_is_company(self, seller):
        return self.companies.get(seller, False)

    def remember_seller(self, seller, company):
        self.companies[seller] = company

    def profile(self, uid):
        return self.profiles[uid]

    def save_check(self, card_id, region, card, attempt, due_at):
        self.checks[card_id] = (region, card, attempt, due_at)

    def drop_check(self, card_id):
        self.checks.pop(card_id, None)

    def due_checks(self, now):
        return [(cid, region, raw, attempt) for cid, (region, raw, attempt, due) in self.checks.items() if due <= now]

    def live_deliveries(self, card_id):
        return {uid: mid for (cid, uid), mid in self.deliveries.items()
                if cid == card_id and (cid, uid) not in self.removed and (cid, uid) not in self.retracted}

    def delivered(self, card_id):
        return {uid for cid, uid in self.deliveries if cid == card_id}

    def remember_offer(self, card_id, seller, title, url):
        self.offers[card_id] = (seller, title)

    def add_delivery(self, card_id, uid, message_id):
        self.deliveries[(card_id, uid)] = message_id
        self.times[(card_id, uid)] = time.time()

    def mark_retracted(self, card_id, uid):
        self.retracted.add((card_id, uid))


def live(users):
    return {key: mid for key, mid in users.deliveries.items() if key not in users.retracted and key not in users.removed}


class Fanout:
    def __init__(self):
        self.sent, self.edited, self.deleted, self.photos = [], [], [], []
        self.captions = {}

    async def broadcast(self, chats, photo, caption, markup=None, silent=frozenset()):
        self.sent.append((list(chats), caption))
        self.photos.append(photo)
        return {uid: 100 + uid for uid in chats}

    async def edit_caption(self, chat, message_id, caption, markup=None):
        self.edited.append((chat, message_id))
        self.captions[chat] = caption
        return True

    async def delete(self, chat, message_id):
        self.deleted.append((chat, message_id))
        return True


class Monitor:
    def __init__(self):
        self.jobs = []
        self.page_failures = 0
        self.pages = 0
        self.store = SimpleNamespace(is_shop=lambda url: False)

    def reference(self, phone, region, condition="Хорошее"):
        return {"max": 60000, "min": 50000, "median": 55000}

    @staticmethod
    def market_limit(market):
        return market["max"]

    def eval_market(self, phone, condition, region=None):
        return None

    def post_delay(self, card, coarse=True):
        return 10

    def caption(self, card, region, phone, market, dmg, ai, seller, description="", posted="", company=False):
        return f"{card.title} {description}".strip()

    async def item_html(self, url):
        if self.page_failures:
            self.page_failures -= 1
            raise TimeoutError
        return "<html></html>"

    async def item_page(self, url):
        self.pages += 1
        return await self.item_html(url), time.time()



def card(cid="1", price=40000, city="krasnodar"):
    return Card(id=cid, title="iPhone 13, 128 ГБ", price=price, url=f"https://www.avito.ru/{city}/telefony/x_{cid}",
                snippet="Отличное состояние, Face ID работает, iCloud чистый", condition="Отличное")


def make(recipients, monkeypatch, description="Отличное состояние, Face ID работает, iCloud чистый", closed=False,
         label="Частное лицо"):
    async def no_photo(urls):
        return None

    item = SimpleNamespace(params={"Состояние": "Отличное"}, description=description, seller="Иван",
                           seller_url="https://www.avito.ru/user/ivan", seller_label=label, photos=[], posted="")
    monkeypatch.setattr(feed, "parse_item", lambda html: item)
    monkeypatch.setattr(feed, "is_closed", lambda html: closed)
    monkeypatch.setattr(feed.UserFeed, "first_photo", staticmethod(no_photo))
    monkeypatch.setattr(feed, "post_markup", lambda card_id, url: None)
    m = Monitor()
    monkeypatch.setattr(feed.UserFeed, "start", lambda self, job: m.jobs.append(job))
    f = feed.UserFeed(m, Users(recipients), Fanout(), lambda: set())
    return f, m


def run_jobs(m):
    for job in m.jobs:
        asyncio.run(job)
    m.jobs.clear()


def offer(f, c):
    f.offer(c, "Краснодар", detect_phone(c.title, ""))


def no_storage(c):
    c.title = "iPhone 13"
    return c


def test_matching_users_get_post_then_caption_is_completed(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=frozenset({"stavropol"})), frozenset()),
                 (3, Filters(cities=KRD, price_max=30000), frozenset())], monkeypatch)
    offer(f, card())
    run_jobs(m)
    assert f.fanout.sent[0][0] == [1] and f.fanout.edited == [(1, 101)] and not f.fanout.deleted
    assert f.users.deliveries == {("1", 1): 101}


def test_post_removed_for_user_whose_filters_fail_on_the_full_page(monkeypatch):
    strict = Filters(cities=KRD, exclude_words=("разбит",))
    lenient = Filters(cities=KRD)
    f, m = make([(1, strict, frozenset()), (2, lenient, frozenset())], monkeypatch,
                description="Разбит экран, Face ID работает, iCloud чистый")
    offer(f, card())
    run_jobs(m)
    assert sorted(f.fanout.sent[0][0]) == [1, 2]
    assert f.fanout.deleted == [(1, 101)] and f.fanout.edited == [(2, 102)]
    assert live(f.users) == {("1", 2): 102} and f.users.retracted == {("1", 1)} and f.users.delivered("1") == {1, 2}


def test_closed_listing_is_removed_everywhere(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch, closed=True)
    offer(f, card())
    run_jobs(m)
    assert f.fanout.deleted == [(1, 101)] and not live(f.users) and f.users.retracted == {("1", 1)}
    restarted = feed.UserFeed(m, f.users, f.fanout, lambda: set())
    offer(restarted, card(price=39000))
    assert not m.jobs and len(f.fanout.sent) == 1


def test_same_card_is_offered_once_unless_price_changes(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    offer(f, card())
    offer(f, card())
    assert len(m.jobs) == 1
    run_jobs(m)
    offer(f, card(price=39000))
    assert not m.jobs


def test_profit_filter_and_blocked_seller(monkeypatch):
    f, m = make([(1, Filters(cities=KRD, profit_pct=50), frozenset()),
                 (2, Filters(cities=KRD), frozenset({"https://www.avito.ru/user/ivan"}))], monkeypatch)
    c = card()
    c.seller_url = "https://www.avito.ru/user/ivan"
    offer(f, c)
    assert not m.jobs


def due_now(f):
    f.users.checks = {k: (*v[:3], 0.0) for k, v in f.users.checks.items()}


def test_failed_page_is_retried_and_the_post_is_completed(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 1
    offer(f, card())
    run_jobs(m)
    assert f.fanout.sent[0][0] == [1] and not f.fanout.edited and f.users.checks["1"][2] == 0
    f.recheck()
    assert not m.jobs
    due_now(f)
    f.recheck()
    run_jobs(m)
    assert f.fanout.edited == [(1, 101)] and not f.users.checks


def test_retries_end_after_the_last_delay_and_keep_the_post(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 99
    offer(f, card())
    run_jobs(m)
    for attempt in range(len(feed.RECHECK_DELAYS)):
        due_now(f)
        f.recheck()
        run_jobs(m)
        assert f.users.checks["1"][2] == attempt + 1
    due_now(f)
    f.recheck()
    assert not f.users.checks and not f.fanout.deleted and f.users.deliveries == {("1", 1): 101}


def test_check_survives_a_restart_of_the_feed(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 1
    offer(f, card())
    run_jobs(m)
    fresh = feed.UserFeed(m, f.users, f.fanout, lambda: set())
    due_now(fresh)
    fresh.recheck()
    run_jobs(m)
    assert fresh.fanout.edited == [(1, 101)] and not fresh.users.checks


def test_user_matching_only_by_full_text_gets_the_post_after_a_check_opened_for_someone_else(monkeypatch):
    needs_storage = Filters(cities=KRD, storages=frozenset({256}))
    f, m = make([(1, needs_storage, frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch,
                description="Отличное состояние, Face ID работает, iCloud чистый, память 256 ГБ")
    offer(f, no_storage(card()))
    run_jobs(m)
    assert [chats for chats, _ in f.fanout.sent] == [[2], [1]] and "256 ГБ" in f.fanout.sent[1][1]
    assert f.users.deliveries == {("1", 2): 102, ("1", 1): 101} and m.pages == 1


def test_shop_found_on_the_page_is_taken_back_from_users(monkeypatch):
    f, m = make([(2, Filters(cities=KRD), frozenset())], monkeypatch, label="Компания")
    f.users.profiles[2] = (Filters(cities=KRD), frozenset())
    offer(f, card())
    run_jobs(m)
    assert [chats for chats, _ in f.fanout.sent] == [[2]] and f.fanout.deleted == [(2, 102)] and not live(f.users)
    assert f.users.retracted == {("1", 2)}


@pytest.mark.parametrize("delay", [10, feed.OLD_POST_SEC + 1])
def test_page_is_not_checked_when_the_card_suits_nobody(monkeypatch, delay):
    f, m = make([(1, Filters(cities=KRD, storages=frozenset({256})), frozenset()),
                 (2, Filters(cities=KRD, price_max=30000), frozenset())], monkeypatch,
                description="Отличное состояние, Face ID работает, iCloud чистый, память 256 ГБ")
    monkeypatch.setattr(m, "post_delay", lambda c, coarse=True: delay)
    offer(f, no_storage(card()))
    assert not m.jobs and not f.checking and not f.users.checks
    run_jobs(m)
    assert m.pages == 0 and not f.fanout.sent and not f.users.offers


def test_known_shop_never_reaches_private_users_instantly(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch, label="Компания")
    named = card("2")
    named.seller_url = "https://www.avito.ru/brands/seller1dfc"
    offer(f, named)
    assert not m.jobs
    learned = card("3")
    learned.seller_url = "https://www.avito.ru/user/shop"
    f.users.companies[learned.seller_url] = True
    offer(f, learned)
    assert not m.jobs


def test_private_seller_links_are_not_named_brands():
    assert not feed.named_brand("https://www.avito.ru/brands/f43bfdc8811879bff12c5dda239c2fd0")
    assert not feed.named_brand("https://www.avito.ru/brands/" + "i186111406")
    assert not feed.named_brand("https://www.avito.ru/user/ivan")
    assert feed.named_brand("https://www.avito.ru/brands/seller1dfc")


def test_pausing_during_the_check_keeps_the_post(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    f.users.profiles[1] = (Filters(cities=KRD), frozenset())
    real = m.item_html

    async def pause_first(url):
        f.users.list = []
        f._recipients = (float("-inf"), [])
        return await real(url)

    m.item_html = pause_first
    offer(f, card())
    run_jobs(m)
    assert not f.fanout.deleted and f.fanout.edited == [(1, 101)] and f.users.deliveries == {("1", 1): 101}


def test_failed_delete_still_remembers_the_post_as_taken_back(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch, closed=True)

    async def no_delete(chat, message_id):
        return False

    f.fanout.delete = no_delete
    offer(f, card())
    run_jobs(m)
    assert f.users.deliveries == {("1", 1): 101} and f.users.retracted == {("1", 1)} and not live(f.users)


def test_crash_during_sending_is_still_rechecked(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)

    async def crash(chats, photo, caption, markup=None, silent=frozenset()):
        raise RuntimeError("упал посреди рассылки")

    f.fanout.broadcast = crash
    offer(f, card())
    try:
        run_jobs(m)
    except RuntimeError:
        m.jobs.clear()
    assert "1" in f.users.checks


def test_photo_failure_does_not_stop_the_post(monkeypatch):
    async def broken(urls, limit):
        raise OSError("сеть")

    monkeypatch.setattr(feed, "download_photos", broken)
    assert asyncio.run(feed.UserFeed.first_photo(["u"])) is None


MARKET = {"min": 52000, "max": 56500, "median": 54000, "condition": "Отличное", "wanted": "Отличное"}
CLEAN = "Face ID работает, iCloud чистый, АКБ 91%, отличное состояние"


def caption_of(price=48000, market=None, text=CLEAN, seller="Иван", esim=False, **view):
    c = Card(id="1", title="iPhone 15 Pro, 256 ГБ", price=price, url="https://www.avito.ru/krasnodar/x_1",
             published=time.time() - 60)
    dmg = feed.caption_damage(text, "Отличное")
    return feed.user_caption(Monitor(), c, "Краснодар", detect_phone(c.title, ""), MARKET if market is None else market, dmg,
                             "Отличное", seller, text, esim=esim, view=Filters(**view))


def test_user_caption_keeps_market_range_and_escapes_text():
    from bot.damage import PROBLEMS, inspect_damage
    c = Card(id="1", title="iPhone 15 Pro, 256 ГБ", price=48000, url="https://www.avito.ru/krasnodar/x_1",
             published=time.time() - 60)
    text = "Face ID работает, iCloud чистый, АКБ 91%, отличное состояние <b>скидка</b>"
    dmg = inspect_damage(text, "Отличное", "warn", PROBLEMS)
    caption = feed.user_caption(Monitor(), c, "Краснодар", detect_phone(c.title, ""), MARKET, dmg, "Отличное",
                                "Иван <ип>", text)
    assert "🔥 <b>НИЖЕ РЫНКА</b>" in caption and "💰 <b>48 000 ₽</b>\n" in caption
    assert "🧮 Оценка Авито: 52 000 – 56 500 ₽\n" in caption and "средняя" not in caption and "↓" not in caption
    assert "🔋 91%" in caption and "&lt;b&gt;скидка&lt;/b&gt;" in caption and "Иван &lt;ип&gt;" in caption
    plain = feed.user_caption(Monitor(), c, "Ставрополь", detect_phone(c.title, ""), None, dmg, "", "", "", company=True)
    assert "📊" not in plain and "🧮" not in plain and "компания" in plain and "\n\n\n" not in plain
    assert caption.endswith('🔗 <a href="https://www.avito.ru/krasnodar/x_1">Объявление на Авито</a>')
    odd = Card(id="2", title="iPhone 15 Pro, 256 ГБ", price=48000, url='javascript:"x"', published=time.time() - 60)
    assert "<a " not in feed.user_caption(Monitor(), odd, "Краснодар", detect_phone(odd.title, ""), None, dmg, "", "", "")


def test_card_in_delivery_is_not_offered_again_and_is_freed_after_a_crash(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)

    async def crash(chats, photo, caption, markup=None, silent=frozenset()):
        raise RuntimeError("упал посреди рассылки")

    f.fanout.broadcast = crash
    offer(f, card())
    assert "1" in f.checking
    offer(f, card(price=39000))
    assert len(m.jobs) == 1
    try:
        run_jobs(m)
    except RuntimeError:
        m.jobs.clear()
    assert "1" not in f.checking


def test_restart_does_not_resend_a_card_that_was_taken_back(monkeypatch):
    strict = Filters(cities=KRD, exclude_words=("разбит",))
    f, m = make([(1, strict, frozenset())], monkeypatch, description="Разбит экран, Face ID работает, iCloud чистый")
    offer(f, card())
    run_jobs(m)
    assert f.fanout.deleted == [(1, 101)] and not live(f.users) and f.users.retracted == {("1", 1)}
    sent, deleted = list(f.fanout.sent), list(f.fanout.deleted)
    restarted = feed.UserFeed(m, f.users, f.fanout, lambda: set())
    offer(restarted, card())
    assert not m.jobs and f.fanout.sent == sent and f.fanout.deleted == deleted
    offer(restarted, card(price=39000))
    assert not m.jobs and f.fanout.sent == sent and m.pages == 1


def test_price_drop_reaches_only_people_who_match_at_the_new_price(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, price_max=39500), frozenset())], monkeypatch)
    offer(f, card())
    run_jobs(m)
    assert [chats for chats, _ in f.fanout.sent] == [[1]]
    offer(f, card(price=39000))
    run_jobs(m)
    assert [chats for chats, _ in f.fanout.sent] == [[1], [2]] and not f.fanout.deleted
    assert f.users.deliveries == {("1", 1): 101, ("1", 2): 102} and f.fanout.edited == [(1, 101), (2, 102)]


def test_price_drop_skips_people_who_rejected_or_lost_the_post(monkeypatch):
    lenient = Filters(cities=KRD)
    f, m = make([(1, lenient, frozenset()), (2, Filters(cities=KRD, exclude_words=("разбит",)), frozenset()),
                 (3, Filters(cities=KRD, price_max=39500), frozenset())], monkeypatch,
                description="Разбит экран, Face ID работает, iCloud чистый")
    offer(f, card())
    run_jobs(m)
    assert sorted(f.fanout.sent[0][0]) == [1, 2] and f.fanout.deleted == [(2, 102)]
    f.users.mark_deleted("1", 1)
    offer(f, card(price=39000))
    run_jobs(m)
    assert [sorted(chats) for chats, _ in f.fanout.sent] == [[1, 2], [3]] and f.fanout.deleted == [(2, 102)]
    assert set(f.users.deliveries) == {("1", 1), ("1", 2), ("1", 3)} and set(live(f.users)) == {("1", 3)}


def test_price_drop_during_a_pending_check_also_checks_the_first_post(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, price_max=39500), frozenset())], monkeypatch)
    m.page_failures = 1
    offer(f, card())
    run_jobs(m)
    assert not f.fanout.edited and "1" in f.users.checks
    offer(f, card(price=39000))
    run_jobs(m)
    assert [chats for chats, _ in f.fanout.sent] == [[1], [2]]
    assert sorted(f.fanout.edited) == [(1, 101), (2, 102)] and not f.users.checks


def test_price_drop_of_a_long_published_listing_is_not_sent(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, price_max=39500), frozenset())], monkeypatch)
    offer(f, card())
    run_jobs(m)
    monkeypatch.setattr(feed.settings, "max_post_delay_sec", 3600)
    monkeypatch.setattr(m, "post_delay", lambda c, coarse=True: 7200)
    offer(f, card(price=39000))
    assert not m.jobs and [chats for chats, _ in f.fanout.sent] == [[1]]


ASK = "❔ Не указано: Face ID, iCloud — уточните у продавца"


def test_post_names_what_the_seller_did_not_confirm(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch, description="Отличное состояние, торг")
    silent = card()
    silent.snippet = "Отличное состояние, торг"
    offer(f, silent)
    run_jobs(m)
    assert ASK in f.fanout.sent[0][1] and ASK in f.fanout.captions[1] and "уточнить у продавца" not in f.fanout.sent[0][1]
    offer(f, card("2"))
    run_jobs(m)
    assert "❔" not in f.fanout.sent[1][1] and "✅ Face ID, iCloud чистый" in f.fanout.sent[1][1]
    half = feed.caption_damage("Отличное состояние, Face ID работает", "Отличное")
    caption = feed.user_caption(Monitor(), card(), "Краснодар", detect_phone("iPhone 13, 128 ГБ"), None, half, "Отличное", "", "")
    assert "❔ Не указано: iCloud — уточните у продавца" in caption and "✅ Face ID" in caption and "⚠️" not in caption
    unclear = feed.caption_damage("Продаю iPhone 13, Face ID работает", "")
    assert not unclear.accepted and unclear.faceid_ok and not unclear.icloud_ok
    caption = feed.user_caption(Monitor(), card(), "Краснодар", detect_phone("iPhone 13, 128 ГБ"), None, unclear, "", "", "")
    assert "❔ Не указано: iCloud — уточните у продавца" in caption
    assert ASK in caption_of(text="Продаю, торг") and "❔" not in caption_of()


def test_caption_marks_esim_only_phones():
    assert "📱 <b>iPhone 15 Pro · 256 ГБ</b> · только eSIM\n" in caption_of(esim=True)
    assert "только eSIM" not in caption_of()


@pytest.mark.parametrize("price, line", [(48000, "📊 На 11% ниже средней цены рынка (54 000 ₽)"),
                                         (56700, "📊 На 5% выше средней цены рынка (54 000 ₽)"),
                                         (54300, "📊 На уровне средней цены рынка (54 000 ₽)"),
                                         (53500, "📊 На уровне средней цены рынка (54 000 ₽)")])
def test_caption_compares_the_price_with_the_market(price, line):
    caption = caption_of(price)
    assert f"💰 <b>{feed.rub(price)} ₽</b>\n{line}\n🧮 Оценка Авито: 52 000 – 56 500 ₽\n" in caption
    off = caption_of(price, compare_market=False)
    assert "📊" not in off and "🧮 Оценка Авито: 52 000 – 56 500 ₽" in off


def test_caption_keeps_the_condition_note_and_skips_comparison_without_a_median():
    used = caption_of(market={**MARKET, "condition": "Хорошее"})
    assert "🧮 Оценка Авито: 52 000 – 56 500 ₽, по «Хорошее»" in used
    assert "📊" not in caption_of(market={**MARKET, "median": None}) and "📊" not in caption_of(market={})


def test_caption_warns_about_suspiciously_cheap_listings():
    cheap = caption_of(20000).split("\n")
    assert cheap[-2] == feed.SUSPICIOUS_NOTE == "⚠️ Подозрительно дёшево — часто это обман, iCloud или брак"
    assert cheap[-1].startswith("🔗 ")
    assert feed.SUSPICIOUS_NOTE not in caption_of(20000, mark_suspicious=False)
    assert feed.SUSPICIOUS_NOTE not in caption_of(21700)
    assert feed.SUSPICIOUS_NOTE not in caption_of(20000, market={**MARKET, "median": None})


def test_caption_hides_description_and_seller_on_request():
    full = caption_of()
    assert "📝 <i>«" in full and "📍 Краснодар · частное лицо (Иван)" in full
    bare = caption_of(send_description=False, show_seller=False)
    assert "📝" not in bare and "Иван" not in bare and "\n📍 Краснодар · частное лицо\n" in bare


def photo_counter(monkeypatch):
    calls = []

    async def photo(urls):
        calls.append(list(urls))
        return b"img"

    monkeypatch.setattr(feed.UserFeed, "first_photo", staticmethod(photo))
    return calls


def test_people_get_posts_grouped_by_their_view_settings(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, send_photos=False), frozenset()),
                 (3, Filters(cities=KRD, send_description=False, show_seller=False), frozenset()),
                 (4, Filters(cities=KRD), frozenset())], monkeypatch)
    calls = photo_counter(monkeypatch)
    c = card()
    c.seller, c.photos = "Иван", ["https://img/1.jpg"]
    offer(f, c)
    run_jobs(m)
    assert [chats for chats, _ in f.fanout.sent] == [[1, 4], [2], [3]] and f.fanout.photos == [b"img", None, b"img"]
    assert calls == [["https://img/1.jpg"]]
    full, text_only, bare = (caption for _, caption in f.fanout.sent)
    assert full == text_only and "📝" in full and "(Иван)" in full
    assert "📝" not in bare and "Иван" not in bare
    assert sorted(f.fanout.edited) == [(1, 101), (2, 102), (3, 103), (4, 104)]
    assert "📝" in f.fanout.captions[1] and "📝" not in f.fanout.captions[3] and "Иван" not in f.fanout.captions[3]
    assert f.fanout.captions[1] == f.fanout.captions[2] == f.fanout.captions[4]


def test_no_photo_is_downloaded_when_nobody_wants_it(monkeypatch):
    f, m = make([(1, Filters(cities=KRD, send_photos=False), frozenset()),
                 (2, Filters(cities=KRD, send_photos=False, compare_market=False), frozenset())], monkeypatch)
    calls = photo_counter(monkeypatch)
    c = card()
    c.photos = ["https://img/1.jpg"]
    offer(f, c)
    run_jobs(m)
    assert not calls and f.fanout.photos == [None, None] and [chats for chats, _ in f.fanout.sent] == [[1], [2]]
    assert "📊" in f.fanout.sent[0][1] and "📊" not in f.fanout.sent[1][1]


def test_view_comes_from_the_first_search_the_listing_suits(monkeypatch):
    searches = [Filters(cities=KRD, models=frozenset({"14"}), send_description=False),
                Filters(cities=KRD, show_seller=False), Filters(cities=KRD, compare_market=False)]
    f, m = make([(1, searches, frozenset())], monkeypatch)
    c = card()
    c.seller = "Иван"
    offer(f, c)
    run_jobs(m)
    caption = f.fanout.sent[0][1]
    assert "📝" in caption and "Иван" not in caption and "📊" in caption
    assert "📝" in f.fanout.captions[1] and "Иван" not in f.fanout.captions[1]


def test_late_posts_are_grouped_by_view_too(monkeypatch):
    needs_storage = Filters(cities=KRD, storages=frozenset({256}), send_photos=False, show_seller=False)
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, needs_storage, frozenset()), (3, needs_storage, frozenset())],
                monkeypatch, description="Отличное состояние, Face ID работает, iCloud чистый, память 256 ГБ")
    calls = photo_counter(monkeypatch)
    c = card()
    c.photos = ["https://img/1.jpg"]
    offer(f, no_storage(c))
    run_jobs(m)
    assert [chats for chats, _ in f.fanout.sent] == [[1], [2, 3]] and f.fanout.photos == [b"img", None]
    assert len(calls) == 1 and "256 ГБ" in f.fanout.sent[1][1] and "Иван" not in f.fanout.sent[1][1]
    assert "(Иван)" in f.fanout.captions[1]


def test_kept_posts_are_edited_together_so_a_slow_edit_does_not_hold_the_others(monkeypatch):
    f, m = make([(1, Filters(cities=KRD, send_photos=False), frozenset()), (2, Filters(cities=KRD), frozenset())],
                monkeypatch)
    events = []

    async def slow_edit(chat, message_id, caption, markup=None):
        events.append(("start", chat))
        await asyncio.sleep(0.01)
        events.append(("end", chat))
        return True

    f.fanout.edit_caption = slow_edit
    offer(f, card())
    run_jobs(m)
    assert events == [("start", 1), ("start", 2), ("end", 1), ("end", 2)]


def test_esim_only_listing_says_so_in_the_post(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch,
                description="Отличное состояние, Face ID работает, iCloud чистый, только eSIM")
    c = card()
    c.snippet += ", только eSIM"
    offer(f, c)
    run_jobs(m)
    assert "</b> · только eSIM" in f.fanout.sent[0][1] and "</b> · только eSIM" in f.fanout.captions[1]


def test_removal_reason_is_logged_for_each_person(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="bot.feed")
    f, m = make([(1, Filters(cities=KRD, exclude_words=("разбит",)), frozenset()),
                 (2, [Filters(cities=KRD, exclude_words=("разбит",)), Filters(cities=KRD, price_max=30000)], frozenset()),
                 (3, Filters(cities=KRD), frozenset())], monkeypatch, description="Разбит экран, Face ID работает, iCloud чистый")
    offer(f, card())
    run_jobs(m)
    info = [r.getMessage() for r in caplog.records if r.name == "bot.feed" and r.levelno == logging.INFO]
    tail = ("iPhone 13 128 ГБ, цена 40 000 ₽, рынок 50 000–60 000 ₽, порог 60 000 ₽, состояние «Отличное» — "
            "https://www.avito.ru/krasnodar/telefony/x_1")
    assert f"Пользователям: снято у 1: слово-исключение «разбит» — {tail}" in info
    assert f"Пользователям: снято у 2: слово-исключение «разбит»; цена выше 30 000 — {tail}" in info
    assert not any("снято у 3" in line for line in info)
    assert any("после проверки оставлено 1, снято 2" in line for line in info)


def test_closed_listing_logs_the_reason(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="bot.feed")
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch, closed=True)
    offer(f, card())
    run_jobs(m)
    info = [r.getMessage() for r in caplog.records if r.name == "bot.feed" and r.levelno == logging.INFO]
    assert any(line.startswith("Пользователям: снято у 1: объявление снято с публикации — iPhone 13 128 ГБ, цена 40 000 ₽")
               for line in info)


def test_removal_details_skip_what_is_unknown():
    bare = Offer(city="krasnodar", model="13", storage_gb=0, price=40000, market=None, text="")
    assert feed.removal_details(bare, None) == "iPhone 13, цена 40 000 ₽"


def real_feed(monkeypatch, db, searches):
    _, m = make([], monkeypatch, description="Разбит экран, Face ID работает, iCloud чистый")
    users = RealUsers(db)
    users.touch(1, "", "")
    for f in searches:
        users.add_search(1, "Поиск", f)
    return feed.UserFeed(m, users, Fanout(), lambda: {1}), m


def test_taken_back_post_is_remembered_in_the_database_across_restarts(monkeypatch):
    db = sqlite3.connect(":memory:")
    f, m = real_feed(monkeypatch, db, [Filters(cities=KRD, exclude_words=("разбит",))])
    offer(f, card())
    run_jobs(m)
    assert f.fanout.deleted == [(1, 101)]
    assert db.execute("SELECT message_id, deleted FROM deliveries WHERE card_id='1' AND user_id=1").fetchall() == [(101, 2)]
    users = RealUsers(db)
    assert users.live_deliveries("1") == {} and users.delivered("1") == {1} and users.counts_for(1)["total"] == 0
    restarted = feed.UserFeed(m, users, f.fanout, lambda: {1})
    for price in (40000, 39000, 38000):
        offer(restarted, card(price=price))
    assert not m.jobs and len(f.fanout.sent) == 1
    users.set_ttl(1, 30)
    assert users.expired(datetime.now() + timedelta(hours=1)) == [] and users.take_messages(1, datetime.now()) == []
    users.mark_deleted("1", 1)
    assert db.execute("SELECT deleted FROM deliveries WHERE card_id='1'").fetchone() == (2,)


def test_post_kept_after_the_check_stays_live_in_the_database(monkeypatch):
    db = sqlite3.connect(":memory:")
    f, m = real_feed(monkeypatch, db, [Filters(cities=KRD)])
    offer(f, card())
    run_jobs(m)
    assert f.fanout.edited == [(1, 101)] and f.users.live_deliveries("1") == {1: 101}
    assert db.execute("SELECT deleted FROM deliveries").fetchall() == [(0,)] and f.users.counts_for(1)["total"] == 1


def test_instant_post_log_names_the_phone_the_price_and_the_age(monkeypatch, caplog):
    import logging
    import re
    import time
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    fresh, plain = card("1"), card("2")
    fresh.published, fresh.date = time.time() - 95, "1 минуту назад"
    with caplog.at_level(logging.INFO, logger="bot.feed"):
        offer(f, fresh)
        offer(f, plain)
        run_jobs(m)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Пользователям: мгновенный пост ")]
    assert len(lines) == 2
    assert re.fullmatch(r"Пользователям: мгновенный пост 1 из 1 \(iPhone 13, 128 ГБ, 40 000 ₽, через 9[56] с после "
                        r"публикации\) — https://www\.avito\.ru/krasnodar/telefony/x_1", lines[0])
    assert lines[1] == "Пользователям: мгновенный пост 1 из 1 (iPhone 13, 128 ГБ, 40 000 ₽) — " + plain.url


def test_page_retries_wait_while_lane_one_cannot_open_pages(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 1
    offer(f, card())
    run_jobs(m)
    due_now(f)
    m.pages_ready = lambda: False
    f.recheck()
    run_jobs(m)
    assert f.users.checks["1"][2] == 0 and not f.fanout.edited
    m.pages_ready = lambda: True
    f.recheck()
    run_jobs(m)
    assert f.fanout.edited == [(1, 101)] and not f.users.checks
