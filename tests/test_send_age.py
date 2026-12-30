import pytest

from bot import avito
from bot.config import settings
from bot.matching import Filters, Offer, too_old, why_not, wants

KRD = frozenset({"krasnodar"})


def offer(age):
    return Offer(city="krasnodar", model="13", storage_gb=128, price=40000, market=60000, text="iPhone 13, 128 ГБ",
                 condition="Отличное", age_sec=age)


def test_new_listing_older_than_five_minutes_from_publication_is_not_sent():
    assert settings.max_send_age_min == 5
    f = Filters(cities=KRD)
    assert wants(f, offer(299)) and wants(f, offer(None))
    assert not wants(f, offer(301)) and why_not(f, offer(301)) == "выставлено больше 5 минут назад"


def test_price_drop_of_an_old_listing_comes_only_with_the_old_listings_switch():
    old = offer(3 * 86400)
    assert wants(Filters(cities=KRD, price_drops=True), old, drop=True)
    assert not wants(Filters(cities=KRD), old, drop=True)


@pytest.mark.parametrize("minutes, age, old", [(0, 10 ** 6, False), (10, 599, False), (10, 601, True)])
def test_limit_is_set_in_env_and_zero_turns_it_off(monkeypatch, minutes, age, old):
    monkeypatch.setattr(settings, "max_send_age_min", minutes)
    assert too_old(age) is old


def test_list_pages_wait_thirty_seconds_and_the_limit_is_set_in_env(monkeypatch):
    assert avito.goto_timeout(avito.search_url("krasnodar", private=False)) == 30000
    monkeypatch.setattr(settings, "list_page_timeout_sec", 15)
    assert avito.goto_timeout(avito.search_url("krasnodar", private=False)) == 15000
    assert avito.goto_timeout("https://www.avito.ru/krasnodar/telefony/iphone_13_128_gb_123") == avito.PAGE_TIMEOUT
