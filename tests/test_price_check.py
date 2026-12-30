import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace

import bot.monitor as mon
from bot.config import settings
from bot.db import Store

ODD = [
    ("17 Pro", 512, "Отличное", 90000, 97278),
    ("17 Pro", 512, "Хорошее", 78000, 84578),
    ("16 Pro", 256, "Отличное", 60000, 66000),
    ("16 Pro", 256, "Хорошее", 62000, 68000),
    ("17 Pro", 1024, "Отличное", 110000, 122758),
    ("17 Pro", 1024, "Хорошее", 105000, 112000),
    ("17 Pro Max", 1024, "Отличное", 100000, 109578),
    ("17 Pro Max", 1024, "Хорошее", 95000, 101000),
]
NORMAL = [
    ("15 Pro", 128, "Отличное", 60000, 64000),
    ("15 Pro", 128, "Хорошее", 55000, 59000),
    ("15 Pro", 128, "Удовлетворительное", 70000, 80000),
    ("15 Pro Max", 128, "Отличное", 70000, 74000),
    ("17 Pro Max", 512, "Отличное", 95000, 99000),
    ("13", 128, "Отличное", 30000, 32000),
    ("13", 128, "Хорошее", 28000, 30000),
]


def rows(city, data):
    return [(city, *row) for row in data]


def test_price_anomalies_on_real_examples():
    found = mon.price_anomalies(rows("Краснодар", ODD + NORMAL))
    assert found == [
        "Краснодар, iPhone 16 Pro 256 ГБ: «Хорошее» 65 000 ₽ дороже «Отличного» 63 000 ₽",
        "Краснодар, iPhone 17 Pro 512 ГБ: «Отличное» 93 639 ₽ дороже «Хорошего» 81 289 ₽ на 15%",
        "Краснодар, iPhone 17 Pro 1 ТБ: «Отличное» 116 379 ₽ дороже iPhone 17 Pro Max той же памяти (104 789 ₽)",
    ]


def test_normal_prices_and_other_cities_are_not_mixed_up():
    assert mon.price_anomalies(rows("Краснодар", NORMAL)) == []
    cheap_max = [("17 Pro Max", 1024, "Отличное", 50000, 52000), ("16 Pro", 256, "Хорошее", 10000, 12000)]
    assert mon.price_anomalies(rows("Краснодар", [r for r in ODD if r[0] == "17 Pro"]) + rows("Ставрополь", cheap_max)) == [
        "Краснодар, iPhone 17 Pro 512 ГБ: «Отличное» 93 639 ₽ дороже «Хорошего» 81 289 ₽ на 15%"]
    assert mon.price_anomalies([("Краснодар", "13", 128, "Отличное", 0, 0), ("Краснодар", "13", 128, "Хорошее", 5, 7)]) == []


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append((chat, text))
        return SimpleNamespace(message_id=1)


def priced_monitor(tmp_path, monkeypatch, bot):
    monkeypatch.setattr(settings, "admin_ids", {7, 8})
    monkeypatch.setattr(settings, "avito_eval_city", "Краснодар")
    store = Store(tmp_path / "t.sqlite")
    for model, storage, cond, low, high in ODD + NORMAL:
        store.save_eval(model, storage, cond, low, high)
    for storage in range(1, 21):
        store.save_city_eval("Ставрополь", "13", storage, "Отличное", 40000, 40000)
        store.save_city_eval("Ставрополь", "13", storage, "Хорошее", 50000, 50000)
    store.save_city_eval("Ставрополь", "16 Pro", 256, "Хорошее", 10000, 12000)
    return mon.Monitor(bot, store, SimpleNamespace())


def test_price_base_check_logs_one_summary_and_tells_owners_once_a_day(tmp_path, monkeypatch, caplog):
    bot = Bot()
    m = priced_monitor(tmp_path, monkeypatch, bot)
    with caplog.at_level(logging.WARNING, logger="bot.monitor"):
        found = asyncio.run(m.check_price_base("2026-11-08"))
        again = asyncio.run(m.check_price_base("2026-11-08"))
    assert len(found) == 23 and again == found
    assert [chat for chat, _ in bot.sent] == [7, 8] and bot.sent[0][1] == bot.sent[1][1]
    lines = bot.sent[0][1].split("\n")
    assert "(23)" in lines[0] and len(lines) == 1 + mon.PRICE_CHECK_LINES + 1 and lines[-1] == "…и ещё 8"
    assert "Краснодар, iPhone 17 Pro 512 ГБ: «Отличное» 93 639 ₽ дороже «Хорошего» 81 289 ₽ на 15%" in lines
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "База цен" in r.getMessage()]
    assert len(warnings) == 2 and all("23 странных оценок" in r.getMessage() for r in warnings)
    assert all(r.getMessage().count("₽ дороже") == 3 for r in warnings)
    asyncio.run(m.check_price_base("2026-11-09"))
    assert len(bot.sent) == 4


def test_completed_daily_refresh_checks_the_price_base(tmp_path, monkeypatch):
    bot = Bot()
    m = priced_monitor(tmp_path, monkeypatch, bot)

    async def refresh(force=True, since=None):
        return 5

    monkeypatch.setattr(m, "refresh_prices", refresh)
    monkeypatch.setattr(m.evaluation, "pending", lambda models: False)
    asyncio.run(m.daily_eval(datetime.now()))
    assert [chat for chat, _ in bot.sent] == [7, 8] and "16 Pro 256 ГБ" in bot.sent[0][1]
    assert m.store.get_state(mon.PRICE_CHECK_KEY) == datetime.now().date().isoformat()


def test_clean_price_base_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})
    store = Store(tmp_path / "t.sqlite")
    for model, storage, cond, low, high in NORMAL:
        store.save_eval(model, storage, cond, low, high)
    bot = Bot()
    m = mon.Monitor(bot, store, SimpleNamespace())
    assert asyncio.run(m.check_price_base("2026-11-08")) == [] and bot.sent == []
