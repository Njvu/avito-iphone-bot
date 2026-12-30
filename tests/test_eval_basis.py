from datetime import datetime

import pytest

import bot.monitor as mon
from bot.db import Store
from bot.market import Market
from bot.matching import CITIES
from bot.models import PhoneModel

PHONE = PhoneModel("16 Pro Max", 1024)


def _monitor(tmp_path, home: dict, city: dict | None = None):
    store = Store(tmp_path / "t.sqlite")
    for condition, (low, high) in home.items():
        store.save_eval(PHONE.model, PHONE.storage_gb, condition, low, high)
    for condition, (low, high) in (city or {}).items():
        store.save_city_eval("Москва", PHONE.model, PHONE.storage_gb, condition, low, high)
    return mon.Monitor(None, store, None)


@pytest.mark.parametrize("home, wanted, used", [
    ({"Хорошее": (100, 120), "Отличное": (130, 150), "Удовлетворительное": (80, 90)}, "Хорошее", "Хорошее"),
    ({"Отличное": (130, 150), "Удовлетворительное": (150, 170)}, "Хорошее", "Отличное"),
    ({"Отличное": (130, 150)}, "Хорошее", "Отличное"),
    ({"Удовлетворительное": (80, 90)}, "Хорошее", "Удовлетворительное"),
    ({"Удовлетворительное": (80, 90)}, "Отличное", "Удовлетворительное"),
    ({"Хорошее": (100, 120), "Удовлетворительное": (80, 90)}, "Отличное", "Хорошее"),
])
def test_listing_is_compared_with_good_only_when_avito_has_it(tmp_path, home, wanted, used):
    market = _monitor(tmp_path, home).eval_market(PHONE, wanted)
    assert market["condition"] == used and (market["min"], market["max"]) == home[used]


def test_fair_is_ignored_while_any_other_state_exists(tmp_path):
    m = _monitor(tmp_path, {"Отличное": (130, 150), "Удовлетворительное": (150, 170)})
    assert m.eval_market(PHONE, "Хорошее")["condition"] == "Отличное"
    assert m.eval_market(PhoneModel("13", 128), "Хорошее") is None


def test_other_city_uses_its_own_excellent_when_good_is_missing(tmp_path):
    m = _monitor(tmp_path, {"Отличное": (130, 150)}, {"Отличное": (140, 160)})
    market = m.eval_market(PHONE, "Хорошее", "Москва")
    assert market["condition"] == "Отличное" and market["max"] == 160


def _report(tmp_path, home: dict, cities: dict[str, dict]):
    store = Store(tmp_path / "m.sqlite")
    for condition, (low, high) in home.items():
        store.save_eval(PHONE.model, PHONE.storage_gb, condition, low, high)
    for city, states in cities.items():
        for condition, (low, high) in states.items():
            store.save_city_eval(city, PHONE.model, PHONE.storage_gb, condition, low, high)
    return Market(store.db, CITIES, "Краснодар").report(PHONE.model, PHONE.storage_gb, "krasnodar", datetime.now())


def _others(tmp_path, name, home, cities):
    (tmp_path / name).mkdir()
    report = _report(tmp_path / name, home, cities)
    return {item["title"]: item["ref"] for item in report["others"]}


def test_other_cities_show_the_state_the_bot_compares_with(tmp_path):
    home = {"Отличное": (130, 150), "Удовлетворительное": (150, 170)}
    own = _others(tmp_path, "a", home, {"Москва": {"Отличное": (120, 140), "Удовлетворительное": (100, 110)}})["Москва"]
    assert (own["condition"], own["city"], own["max"]) == ("Отличное", "Москва", 140)
    good = _others(tmp_path, "b", home, {"Москва": {"Хорошее": (110, 130), "Отличное": (140, 160)}})["Москва"]
    assert (good["condition"], good["city"]) == ("Хорошее", "Москва")
    fallback = _others(tmp_path, "c", home, {})["Москва"]
    assert (fallback["condition"], fallback["city"]) == ("Отличное", "Краснодар")


def test_other_city_with_only_fair_shows_it_and_without_any_shows_nothing(tmp_path):
    assert _others(tmp_path, "a", {}, {"Москва": {"Удовлетворительное": (100, 110)}})["Москва"]["condition"] == "Удовлетворительное"
    assert _others(tmp_path, "b", {}, {})["Москва"] is None


def test_market_page_explains_which_state_the_bot_compares_with():
    from pathlib import Path
    app = (Path(__file__).parent.parent / "webapp" / "app.js").read_text(encoding="utf-8")
    assert "Оценки «Хорошее» у Авито нет — хорошие объявления бот сравнивает с «Отличным». " in app
    assert "t('Авито оценил только состояние «{0}» — бот сравнивает с этой оценкой все объявления.', e(t(states[0])))" in app
    assert "states.some(state => state !== 'Удовлетворительное') ? t(' «Удовлетворительное» только для справки" in app
    assert "`«${e(t(item.ref.condition))}» ${number(item.ref.min)} – ${money(item.ref.max)}" in app
