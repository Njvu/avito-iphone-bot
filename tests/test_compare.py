import asyncio

import bot.control as control
import bot.evaluation as ev
from bot.db import Store


def test_city_gap_averages_min_and_max_differences():
    rows = [("13", 128, "Хорошее", 20000, 30000, 20000, 30000),
            ("13", 256, "Хорошее", 22000, 32000, 22100, 32300),
            ("14", 128, "Отличное", 30000, 40000, 29800, 39800)]
    stats = ev.city_gap(rows)
    assert stats["count"] == 3 and stats["same"] == 1
    assert stats["mean"] == (0 + 200 - 200) / 3 and stats["mean_abs"] == (0 + 200 + 200) / 3 and stats["max_abs"] == 200
    assert ev.city_gap([])["count"] == 0


def test_compare_cities_asks_both_cities_for_every_known_price(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("13", 128, "Хорошее", 20000, 30000)
    store.save_eval("13", 256, "Отличное", 25000, 35000)
    asked = []

    async def call(self, path, body=None, patient=False):
        if path.startswith("/web/1/slocations"):
            return {"result": {"locations": [{"id": 777, "names": {"1": "Москва"}}]}}
        if path == ev.LAYOUT:
            params = {p["attrId"]: p["valueId"] for p in body["params"]}
            if ev.ATTR_MODEL in params:
                return {"layout": [{"fields": [
                    {"attrId": ev.ATTR_MEMORY, "options": [{"label": "128 ГБ", "valueId": 1}, {"label": "256 ГБ", "valueId": 2}]},
                    {"attrId": ev.ATTR_COLOR, "options": [{"label": "чёрный", "valueId": 9}]}]}]}
            return {"layout": [{"fields": [{"attrId": ev.ATTR_MODEL, "options": [{"label": "iPhone 13", "valueId": 13}]}]}]}
        asked.append(body["locationID"])
        shift = 100 if body["locationID"] == 777 else 0
        return {"isPredicted": True, "min": 20000 + shift, "max": 30000 + shift}

    async def no_sleep(_):
        pass

    monkeypatch.setattr(ev.AvitoEvaluation, "_call", call)
    monkeypatch.setattr(ev.asyncio, "sleep", no_sleep)
    store.set_state("eval_location:Краснодар", "633540")
    evaluation = ev.AvitoEvaluation(None, store, "Краснодар")
    rows = asyncio.run(evaluation.compare_cities("Москва"))
    assert asked == [633540, 777, 633540, 777]
    assert rows == [("13", 128, "Хорошее", 20000, 30000, 20100, 30100),
                    ("13", 256, "Отличное", 20000, 30000, 20100, 30100)]
    assert ev.city_gap(rows)["mean_abs"] == 100


def test_compare_text_gives_the_verdict():
    close = [("13", 128, "Хорошее", 20000, 30000, 20050, 30050)]
    far = [("13", 128, "Хорошее", 20000, 30000, 21000, 31000)]
    assert "одна база" in control.compare_text("Москва", close, ev.city_gap(close))
    assert "отдельные цены" in control.compare_text("Москва", far, ev.city_gap(far))
    assert "не удалось" in control.compare_text("Москва", [], ev.city_gap([]))


def test_compare_file_stays_inside_data():
    data = (control.ROOT / "data").resolve()
    for city in ("Москва", "../../bot/x", "..", "/etc/passwd", "Ростов-на-Дону"):
        path = control.compare_file(city).resolve()
        assert path.parent == data and path.name.startswith("compare_")
    assert control.compare_file("Москва").name == "compare_москва.csv"


def test_city_prices_are_stored_separately_and_filled_after_home(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.sqlite")
    store.set_state("eval_location:Краснодар", "633540")
    store.set_state("eval_location:Москва", "777")
    asked = []

    async def call(self, path, body=None, patient=False):
        if path == ev.LAYOUT:
            params = {p["attrId"]: p["valueId"] for p in body["params"]}
            if ev.ATTR_MODEL in params:
                return {"layout": [{"fields": [{"attrId": ev.ATTR_MEMORY, "options": [{"label": "128 ГБ", "valueId": 1}]},
                                               {"attrId": ev.ATTR_COLOR, "options": [{"label": "чёрный", "valueId": 9}]}]}]}
            return {"layout": [{"fields": [{"attrId": ev.ATTR_MODEL, "options": [{"label": "iPhone 13", "valueId": 13}]}]}]}
        asked.append(body["locationID"])
        shift = 1000 if body["locationID"] == 777 else 0
        return {"isPredicted": True, "min": 20000 + shift, "max": 30000 + shift}

    monkeypatch.setattr(ev.AvitoEvaluation, "_call", call)
    evaluation = ev.AvitoEvaluation(None, store, "Краснодар", lambda: ["Краснодар", "Москва"])
    assert evaluation.extra_cities == ("Москва",) and evaluation.priced_cities() == ("Москва",)
    assert ev.AvitoEvaluation(None, store, "Краснодар", lambda: ["Краснодар"]).priced_cities() == ()
    assert asyncio.run(evaluation.step(["13"], budget=50)) == 6
    assert asked == [633540] * 3 + [777] * 3
    assert store.get_eval("13", 128, "Хорошее") == (20000, 30000)
    assert store.get_city_eval("Москва", "13", 128, "Хорошее") == (21000, 31000)
    assert not evaluation.pending(["13"])
    assert asyncio.run(evaluation.step(["13"], budget=50)) == 0


def test_market_uses_city_price_and_falls_back_to_home(tmp_path):
    import bot.monitor as mon
    from bot.models import detect_phone
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("13", 128, "Хорошее", 20000, 30000)
    store.save_eval("14", 128, "Хорошее", 25000, 35000)
    store.save_city_eval("Москва", "13", 128, "Хорошее", 21000, 31000)
    m = mon.Monitor(None, store, None)
    phone13, phone14 = detect_phone("iPhone 13 128 ГБ"), detect_phone("iPhone 14 128 ГБ")
    assert m.eval_market(phone13, "Хорошее", "Москва")["max"] == 31000
    assert m.eval_market(phone13, "Хорошее", "Краснодар")["max"] == 30000
    assert m.eval_market(phone13, "Хорошее")["max"] == 30000
    assert m.eval_market(phone14, "Хорошее", "Москва")["max"] == 35000
