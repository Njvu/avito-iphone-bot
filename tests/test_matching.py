import json

import pytest

from bot.damage import inspect_damage
from bot.matching import (CITIES, DROP_DEPTHS, LOCATIVE, SUSPICIOUS_RATIO, TOO_MANY_WORDS, VIEW_FIELDS, WORD_LEN, WORDS_TOO_LONG,
                          Filters, Offer, all_cities_in, chosen, city_of, clean_words, joined, mismatch, view_of, wants, why_not)


def filters(**kwargs):
    return Filters(cities=frozenset({"krasnodar"}), **kwargs)


def offer(**kwargs):
    data = {"city": "krasnodar", "model": "13", "storage_gb": 128, "price": 50000,
            "market": 60000, "text": "Отличное состояние, Face ID работает, iCloud чистый",
            "condition": "Отличное", "seller": "seller"}
    data.update(kwargs)
    return Offer(**data)


def test_city_helper():
    assert city_of("https://www.avito.ru/krasnodar/telefony/iphone") == "krasnodar"
    assert city_of("https://www.avito.ru") == ""


def test_two_cities_in_order_with_avito_slugs_and_locatives():
    assert list(CITIES.items()) == [("krasnodar", "Краснодар"), ("moskva", "Москва")]
    assert city_of("https://www.avito.ru/moskva/telefony/iphone_13_128_gb_4567890123") == "moskva"
    assert city_of("https://www.avito.ru/sankt-peterburg/telefony/iphone_15_pro_256_gb_7654321098") not in CITIES
    assert city_of("https://www.avito.ru/stavropol/telefony/iphone_13_128_gb_4567890123") not in CITIES
    assert city_of("https://www.avito.ru/moskva_i_mo/telefony/x_1") not in CITIES
    assert city_of("https://www.avito.ru/sankt_peterburg_i_lo/telefony/x_1") not in CITIES
    assert list(LOCATIVE) == list(CITIES) and LOCATIVE["moskva"] == "Москве"
    assert all_cities_in() == "в Краснодаре и Москве"
    assert joined(["Москва"]) == "Москва" and joined(["А", "Б"]) == "А и Б"
    msk = Filters(cities=frozenset({"moskva"}))
    assert wants(msk, offer(city="moskva")) and mismatch(msk, offer(city="krasnodar")) == "другой город"
    assert Filters.from_json(Filters(cities=frozenset(CITIES)).to_json()).cities == set(CITIES)


def test_filters_json_round_trip_and_unknown_keys():
    value = Filters(cities=frozenset({"krasnodar"}), models=frozenset({"13"}), storages=frozenset({128}),
                    price_min=30000, price_max=60000, profit_rub=5000, profit_pct=10, exclude_words=("ремонт", "витрина"),
                    esim_only_ok=False, compare_market=False, mark_suspicious=False, skip_suspicious=True, send_photos=False,
                    send_description=False, show_seller=False, price_drops=True, drop_depth=500, drops_only=True)
    raw = value.to_json()
    assert Filters.from_json(raw) == value and '"exclude_words": ["ремонт", "витрина"]' in raw
    assert Filters.from_json('{"cities": ["krasnodar"], "unknown": 1}') == Filters(cities=frozenset({"krasnodar"}))
    old = '{"cities": ["krasnodar"], "conditions": ["good"], "sellers": "all", "limits": {"13|128": 20000}}'
    assert Filters.from_json(old) == Filters(cities=frozenset({"krasnodar"}))
    broken_era = ('{"cities": ["krasnodar"], "allowed": ["faceid", "screen"], "battery_min": 85, '
                  '"battery_unknown_ok": false, "profit_pct": 10}')
    assert Filters.from_json(broken_era) == Filters(cities=frozenset({"krasnodar"}), profit_pct=10)
    assert not {"allowed", "battery_min", "battery_unknown_ok"} & set(json.loads(Filters().to_json()))


def test_wants_city_models_storage_and_price():
    f = filters(models=frozenset({"13"}), storages=frozenset({128}), price_min=40000, price_max=55000)
    assert wants(f, offer())
    assert not wants(f, offer(city="stavropol"))
    assert not wants(f, offer(model="12"))
    assert not wants(f, offer(storage_gb=256))
    assert not wants(f, offer(price=39999))
    assert not wants(f, offer(price=55001))


def test_wants_sellers_and_blocklist():
    assert wants(filters(), offer(company=False))
    assert not wants(filters(), offer(company=True))
    assert not wants(filters(), offer(company=True), early=True)
    assert not wants(filters(), offer(seller="blocked"), {"blocked"})


def test_never_above_market_even_without_profit():
    assert wants(filters(), offer(price=60000)) and not wants(filters(), offer(price=60001))
    assert not wants(filters(), offer(market=None)) and not wants(filters(), offer(market=None), early=True)


def test_wants_profit():
    assert wants(filters(profit_rub=10000), offer())
    assert not wants(filters(profit_rub=10001), offer())
    assert wants(filters(profit_pct=16), offer())
    assert not wants(filters(profit_pct=17), offer())
    assert not wants(filters(profit_rub=1), offer(market=None))


def test_damage_policy_is_fixed_for_every_search():
    damaged = offer(text="Разбит экран, Face ID работает, iCloud чистый", condition="Хорошее")
    assert wants(filters(), damaged) and wants(filters(), damaged, early=True)
    assert wants(filters(), offer(text="Разбита задняя крышка, Face ID работает", condition="Хорошее"))
    unclear = offer(text="Продаю iPhone 13", condition="")
    assert inspect_damage(unclear.text, unclear.condition).reason == "состояние не подтверждено"
    assert wants(filters(), unclear) and wants(filters(), unclear, early=True)
    for text, condition in (("Не работает Face ID, в остальном отлично", "Хорошее"), ("Заблокирован iCloud", "Хорошее"),
                            ("Утопленник, не включается", ""), ("Продаю iPhone 13", "Требуется ремонт"),
                            ("На запчасти", ""), ("Не ловит сеть", "Хорошее")):
        broken = offer(text=text, condition=condition)
        assert not wants(filters(), broken) and not wants(filters(), broken, early=True), text
        assert mismatch(filters(), broken).startswith("поломка: "), text


def card_offer(**kw):
    base = dict(city="krasnodar", model="13", storage_gb=128, price=40000, market=60000, condition="Хорошее",
                text="Отличное состояние, Face ID работает, iCloud чистый")
    return Offer(**{**base, **kw})


def test_any_of_several_searches_matches():
    city = frozenset({"krasnodar"})
    assert wants([Filters(cities=city, models=frozenset({"14"})), Filters(cities=city)], card_offer())
    assert not wants([Filters(cities=city, models=frozenset({"14"}))], card_offer())


def test_post_view_comes_from_the_first_search_the_listing_suits():
    city = frozenset({"krasnodar"})
    other = Filters(cities=city, models=frozenset({"14"}), send_photos=False)
    first = Filters(cities=city, show_seller=False)
    second = Filters(cities=city, compare_market=False)
    assert chosen([other, first, second], card_offer()) is first and chosen([second, first], card_offer()) is second
    assert chosen(first, card_offer()) is first
    assert chosen([other, first], card_offer(model="14")) is other
    assert chosen([other, first], card_offer(seller="s"), frozenset({"s"})) is other
    drops = Filters(cities=city, price_drops=True, send_description=False)
    assert chosen([first, drops], card_offer(), drop=True) is drops and chosen([first, drops], card_offer()) is first
    assert chosen([], card_offer()) == Filters()


def test_why_not_names_every_search_reason_once():
    city = frozenset({"krasnodar"})
    pricey = Filters(cities=city, price_max=30000)
    words = Filters(cities=city, exclude_words=("состояние",))
    assert why_not([pricey, words], card_offer()) == "цена выше 30 000; слово-исключение «состояние»"
    assert why_not([pricey, pricey], card_offer()) == "цена выше 30 000" and why_not(pricey, card_offer()) == "цена выше 30 000"
    assert why_not([pricey, Filters(cities=city)], card_offer()) is None
    assert why_not(Filters(cities=city), card_offer(seller="s"), frozenset({"s"})) == "продавец в чёрном списке"


def test_view_of_lists_only_display_settings():
    assert VIEW_FIELDS == ("send_photos", "send_description", "show_seller", "compare_market", "mark_suspicious")
    assert view_of(Filters()) == (True, True, True, True, True)
    assert view_of(Filters(send_photos=False, mark_suspicious=False)) == (False, True, True, True, False)
    assert view_of(Filters(cities=frozenset({"krasnodar"}), price_max=1, skip_suspicious=True)) == view_of(Filters())


def test_profit_counts_from_the_average_market_price_and_no_filter_takes_everything_up_to_the_top():
    from bot.matching import Filters, Offer, wants
    offer = Offer(city="Краснодар", model="13 Pro", storage_gb=128, price=40000, market=46000, text="", condition="Хорошее", average=43000)
    assert offer.profit == 3000 and offer.base == 43000
    base = Filters(cities={"Краснодар"})
    assert wants(base, offer)
    assert wants(Filters(cities={"Краснодар"}, profit_rub=3000), offer) and not wants(Filters(cities={"Краснодар"}, profit_rub=3500), offer)
    assert wants(Filters(cities={"Краснодар"}, profit_pct=6), offer) and not wants(Filters(cities={"Краснодар"}, profit_pct=7), offer)
    pricey = Offer(city="Краснодар", model="13 Pro", storage_gb=128, price=45000, market=46000, text="", condition="Хорошее", average=43000)
    assert pricey.profit == -2000 and wants(base, pricey) and not wants(Filters(cities={"Краснодар"}, profit_rub=0), pricey)
    above = Offer(city="Краснодар", model="13 Pro", storage_gb=128, price=46500, market=46000, text="", condition="Хорошее", average=43000)
    assert not wants(base, above)
    old = Offer(city="Краснодар", model="13 Pro", storage_gb=128, price=40000, market=46000, text="", condition="Хорошее")
    assert old.profit == 6000


def test_mismatch_names_the_reason_with_numbers():
    base = filters()
    assert mismatch(base, offer()) is None
    assert mismatch(base, offer(city="stavropol")) == "другой город"
    assert mismatch(base, offer(seller="s"), {"s"}) == "продавец в чёрном списке"
    assert mismatch(base, offer(price=65000)) == "дороже рынка: 65 000 > 60 000"
    assert mismatch(base, offer(market=None)) == "нет рыночной цены"
    assert mismatch(filters(models=frozenset({"13 Pro"})), offer()) == "модель 13 не выбрана"
    assert mismatch(filters(storages=frozenset({256})), offer()) == "память 128 ГБ не выбрана"
    assert mismatch(filters(storages=frozenset({256})), offer(storage_gb=1024)) == "память 1 ТБ не выбрана"
    assert mismatch(filters(storages=frozenset({256})), offer(storage_gb=0)) == "память не указана"
    assert mismatch(filters(price_min=20000, price_max=40000), offer()) == "цена вне 20 000–40 000"
    assert mismatch(filters(price_min=55000), offer()) == "цена ниже 55 000"
    assert mismatch(filters(price_max=45000), offer()) == "цена выше 45 000"
    assert mismatch(base, offer(company=True)) == "компания"
    assert mismatch(filters(profit_rub=15000), offer()) == "мала выгода: 10 000 ₽ при пороге 15 000 ₽"
    assert mismatch(filters(profit_pct=20), offer()) == "мала выгода: 16% при пороге 20%"
    assert mismatch(base, offer(text="Не работает Face ID", condition="Хорошее")).startswith("поломка: не работает Face ID")
    words = filters(exclude_words=("ремонт",))
    assert mismatch(words, offer(city="stavropol", text="ремонт")) == "другой город"
    assert mismatch(words, offer(company=True, text="ремонт")) == "компания"


def test_exclude_words_match_from_the_start_of_a_word():
    f = filters(exclude_words=("витрин", "ремонт", "емкость"))
    good = "\nОтличное состояние, Face ID работает, iCloud чистый"
    assert mismatch(f, offer(text="iPhone 13 с Витрины" + good)) == "слово-исключение «витрин»"
    assert mismatch(f, offer(text="iPhone 13" + good + ", РЕМОНТ не нужен")) == "слово-исключение «ремонт»"
    assert mismatch(f, offer(text="iPhone 13" + good + ", Ёмкость 90%")) == "слово-исключение «емкость»"
    assert wants(f, offer(text="iPhone 13, отремонтирован в сервисе" + good))
    assert wants(f, offer(text="iPhone 13, предвитринный" + good))
    assert wants(filters(), offer(text="iPhone 13 с витрины" + good))


def test_clean_words_normalizes_and_limits():
    assert clean_words(" Витрина, РЕМОНТ ,, витрина; копия\n Ёлка  Новая ") == ("витрина", "ремонт", "копия", "елка новая")
    assert clean_words(["Ремонт", "ремонт", " "]) == ("ремонт",) and clean_words("") == () and clean_words([]) == ()
    assert len(clean_words([f"слово{i}" for i in range(20)])) == 20
    for bad, words in (("а", WORD_LEN), ("ремонт, " + "x" * 31, WORD_LEN), (", ".join(f"слово{i}" for i in range(21)), TOO_MANY_WORDS),
                       ("ок, " * 101, WORDS_TOO_LONG), (["ок", 5], WORD_LEN), (5, WORD_LEN), ([f"слово{i}" for i in range(21)], TOO_MANY_WORDS)):
        with pytest.raises(ValueError) as error:
            clean_words(bad)
        assert str(error.value) == words, bad
    assert WORD_LEN == "Слово-исключение: от 2 до 30 символов"


def test_esim_only_setting():
    good = "\nОтличное состояние, Face ID работает, iCloud чистый"
    esim = offer(text="iPhone 13, 128 ГБ, eSIM" + good)
    phrase = offer(text="iPhone 13, 128 ГБ" + good + ", только eSIM")
    dual = offer(text="iPhone 13, 128 ГБ, SIM + eSIM" + good)
    silent = offer()
    off = filters(esim_only_ok=False)
    assert esim.esim_only and phrase.esim_only and not dual.esim_only and not silent.esim_only
    assert wants(filters(), esim) and wants(filters(), phrase)
    assert mismatch(off, esim) == "только eSIM" and mismatch(off, phrase) == "только eSIM"
    assert wants(off, dual) and wants(off, silent)


def test_suspiciously_cheap_listing_can_be_skipped():
    cheap = offer(price=20000, market=60000, average=50000)
    fair = offer(price=20001, market=60000, average=50000)
    unknown = offer(price=10000, market=60000)
    skip = filters(skip_suspicious=True)
    assert SUSPICIOUS_RATIO == 2.5 and wants(filters(), cheap)
    assert mismatch(skip, cheap) == "подозрительно дёшево"
    assert wants(skip, fair) and wants(skip, unknown)
    assert wants(filters(mark_suspicious=False), cheap)


def test_price_drop_rules():
    assert offer().dropped_from is None and offer(dropped_from=55000).dropped_from == 55000
    assert wants(filters(), offer()) and mismatch(filters(), offer(), drop=True) == "снижения цены выключены"
    drops = filters(price_drops=True)
    assert wants(drops, offer()) and wants(drops, offer(dropped_from=55000), drop=True)
    only = filters(price_drops=True, drops_only=True)
    assert mismatch(only, offer()) == "только снижения" and wants(only, offer(), drop=True)
    assert wants([filters(), only], offer()) and not wants([only], offer()) and wants([only], offer(), drop=True)
    assert not wants([filters(), filters()], offer(), drop=True)
    assert DROP_DEPTHS == (50, 150, 250, 500) and Filters().drop_depth == 250


def test_display_settings_do_not_filter_and_defaults_keep_old_behaviour():
    shown = filters(compare_market=False, mark_suspicious=False, send_photos=False, send_description=False, show_seller=False)
    assert wants(shown, offer()) and wants(shown, offer(), early=True)
    f = Filters()
    assert (f.exclude_words, f.esim_only_ok, f.compare_market, f.mark_suspicious, f.skip_suspicious, f.send_photos,
            f.send_description, f.show_seller, f.price_drops, f.drop_depth, f.drops_only) == \
        ((), True, True, True, False, True, True, True, False, 250, False)


def test_cities_off_hides_a_city_from_the_bot_but_never_the_home_one():
    import os
    import subprocess
    import sys
    from pathlib import Path
    code = "from bot.matching import ALL_CITIES, CITIES, all_cities_in; print(list(CITIES), list(ALL_CITIES), all_cities_in())"
    env = {**os.environ, "BOT_SKIP_DOTENV": "1", "CITIES_OFF": "moskva, krasnodar", "CITY": ""}
    out = subprocess.run([sys.executable, "-c", code], env=env, cwd=Path(__file__).resolve().parents[1],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == "['krasnodar'] ['krasnodar', 'moskva'] в Краснодаре"
