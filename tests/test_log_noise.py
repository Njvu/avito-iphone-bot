import asyncio
import logging

from aiogram.exceptions import TelegramBadRequest

import bot.fanout as fanout
import bot.monitor as mon
from bot.db import Store
from bot.evaluation import why
from test_fanout import METHOD, Bot, Clock

GONE = "Bad Request: message to edit not found"


def fan(monkeypatch, fail):
    clock = Clock()
    monkeypatch.setattr(fanout.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(fanout.asyncio, "sleep", clock.sleep)
    bot = Bot(clock, fail)
    return bot, fanout.Fanout(bot, rate=0, per_chat=0)


def test_post_deleted_by_the_person_is_remembered_and_not_edited_again(monkeypatch, caplog):
    bot, f = fan(monkeypatch, {5: TelegramBadRequest(METHOD, GONE)})
    with caplog.at_level(logging.INFO, logger="bot.fanout"):
        assert asyncio.run(f.edit_caption(5, 10, "новый текст")) is False
        assert asyncio.run(f.edit_caption(5, 10, "ещё раз")) is False
        assert asyncio.run(f.edit_text(5, 10, "текст")) is False
    assert [c[1] for c in bot.calls] == ["edit"]
    levels = [r.levelname for r in caplog.records if r.name == "bot.fanout"]
    assert levels == ["INFO"] and "удалён в чате" in caplog.records[-1].getMessage()


def test_other_edit_failures_are_still_warnings(monkeypatch, caplog):
    bot, f = fan(monkeypatch, {6: TelegramBadRequest(METHOD, "Bad Request: chat not found")})
    with caplog.at_level(logging.INFO, logger="bot.fanout"):
        assert asyncio.run(f.edit_caption(6, 11, "x")) is False
        assert asyncio.run(f.edit_caption(6, 11, "x")) is False
    assert len(bot.calls) == 2 and all(r.levelname == "WARNING" for r in caplog.records if r.name == "bot.fanout")


def test_error_text_always_names_the_error():
    assert why(TimeoutError()) == "TimeoutError"
    assert why(RuntimeError("строка 1\nстрока 2")) == "RuntimeError: строка 1"


def test_odd_avito_prices_are_one_summary_line(tmp_path, monkeypatch, caplog):
    found = [f"Москва, iPhone 1{i} 128 ГБ: «Хорошее» дороже «Отличного»" for i in range(7)]
    monkeypatch.setattr(mon, "price_anomalies", lambda rows: found)
    m = mon.Monitor(None, Store(tmp_path / "t.sqlite"), None)
    sent = []

    async def notify(text):
        sent.append(text)

    m.notify_owners = notify
    with caplog.at_level(logging.WARNING, logger="bot.monitor"):
        assert asyncio.run(m.check_price_base("2026-11-15")) == found
    lines = [r.getMessage() for r in caplog.records if r.name == "bot.monitor"]
    assert len(lines) == 1 and "7 странных оценок" in lines[0] and found[0] in lines[0] and found[3] not in lines[0]
    assert len(sent) == 1 and found[6] in sent[0]


def test_no_group_means_no_photo_post_and_no_warning(tmp_path, monkeypatch, caplog):
    from test_fast_json import FIX, Avito, Bot
    from bot.config import settings
    from bot.parser import Card
    item = (FIX / "item_14pro.html").read_text(encoding="utf-8")
    calls = []

    async def photos(urls, limit):
        calls.append(1)
        return [b"jpg"] if len(calls) > 1 else []

    monkeypatch.setattr(mon, "download_photos", photos)
    monkeypatch.setattr(mon, "CHECK_POLL_WAIT_SEC", 0)
    monkeypatch.setattr(settings, "ai_provider", "none")
    monkeypatch.setattr(settings, "instant_below_min", True)
    monkeypatch.setattr(settings, "group_chat_id", 0)
    store = Store(tmp_path / "t.sqlite")
    for condition in ("Отличное", "Хорошее"):
        store.save_eval("14 Pro", 128, condition, 40000, 45000)
    avito = Avito(item_html=item)
    m = mon.Monitor(Bot(avito.events), store, avito)
    card = Card(id="79", title="iPhone 14 Pro, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/x_79",
                snippet="Целый, всё работает", condition="Хорошее", seller="Пётр",
                seller_url="https://www.avito.ru/brands/petr")

    async def run():
        await m.consider(card, "Краснодар")
        await m.drain()

    with caplog.at_level(logging.WARNING, logger="bot.monitor"):
        asyncio.run(run())
    assert "post" not in [e[0] for e in avito.events]
    assert not [r for r in caplog.records if "Пост с фото не ушёл" in r.getMessage()]
