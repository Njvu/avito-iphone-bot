import pytest
import time

import bot.feed as feed
from bot import userbot, webapp
from bot.config import settings
from bot.matching import FRESH_SEC, Filters, Offer, why_not, wants
from test_feed import KRD, card, make, offer, run_jobs

FRESH = Filters(cities=KRD, fresh_only=True)


@pytest.fixture(autouse=True)
def day_rule_only(monkeypatch):
    monkeypatch.setattr(settings, "max_send_age_min", 0)


def phone_offer(age):
    return Offer(city="krasnodar", model="13", storage_gb=128, price=40000, market=60000, text="iPhone 13, 128 ГБ",
                 condition="Отличное", age_sec=age)


def test_fresh_only_takes_listings_up_to_ten_minutes_old():
    assert FRESH_SEC == 600
    assert wants(FRESH, phone_offer(0)) and wants(FRESH, phone_offer(600)) and wants(FRESH, phone_offer(None))
    assert not wants(FRESH, phone_offer(601)) and why_not(FRESH, phone_offer(900)) == "выставлено больше 10 минут назад"
    assert wants(Filters(cities=KRD), phone_offer(5000))


def test_price_drops_are_not_cut_by_fresh_only():
    drops = Filters(cities=KRD, fresh_only=True, price_drops=True)
    assert wants(drops, phone_offer(86000), drop=True) and not wants(drops, phone_offer(86000))


def test_fresh_only_is_saved_and_off_by_default():
    assert Filters().fresh_only is False
    assert Filters.from_json(FRESH.to_json()).fresh_only is True
    assert "fresh_only" in webapp.FLAGS


def listing(cid, minutes_ago):
    c = card(cid)
    c.published = time.time() - minutes_ago * 60
    c.date = f"{minutes_ago} минут назад"
    return c


def test_only_fresh_listings_reach_people_with_the_setting(monkeypatch):
    f, m = make([(1, FRESH, frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch)
    offer(f, listing("1", 20))
    run_jobs(m)
    assert [chats for chats, _ in f.fanout.sent] == [[2]]
    offer(f, listing("2", 3))
    run_jobs(m)
    assert sorted(uid for chats, _ in f.fanout.sent[1:] for uid in chats) == [1, 2]


def test_page_date_older_than_ten_minutes_takes_the_post_back(monkeypatch):
    f, m = make([(1, FRESH, frozenset())], monkeypatch)
    item = feed.parse_item("")
    moment = time.localtime(time.time() - 3600)
    day = "сегодня" if moment.tm_yday == time.localtime().tm_yday else "вчера"
    item.posted = time.strftime(f"{day} в %H:%M", moment)
    offer(f, listing("3", 2))
    run_jobs(m)
    assert f.fanout.sent[0][0] == [1] and f.fanout.deleted == [(1, 101)]
