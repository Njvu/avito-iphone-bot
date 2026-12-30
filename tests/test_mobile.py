import asyncio
import logging

import bot.mobile as mob
from bot.mobile import MobileProbe, mobile_path
from test_lanes import cities, lanes, second

BOTH = ["krasnodar", "moskva"]


def test_mobile_path_asks_the_same_category_sorted_by_date_without_the_seller_filter():
    path = mobile_path(633540)
    assert path.startswith("/api/11/items?") and "locationId=633540" in path and "sort=date" in path
    assert "categoryId=84" in path and "owner" not in path and "key=" in path


def test_probe_compares_new_items_seen_by_both_sources_and_ignores_the_first_list(caplog):
    caplog.set_level(logging.INFO)
    probe = MobileProbe(40)
    t = 10_000.0
    probe.note_poll({"status": 200, "items": [("old", t - 50)], "head": "status,result"}, t, 0.0)
    assert probe.end == 40 * 60
    probe.observe("web", [("old", t - 50)], t + 1)
    probe.observe("web", [("b", t + 5)], t + 20)
    probe.note_poll({"status": 200, "items": [("a", t), ("old", t - 50)]}, t + 30, 10.0)
    probe.observe("web", [("b", t + 5)], t + 35)
    probe.observe("web", [("a", t), ("b", t + 5)], t + 45)
    probe.note_poll({"status": 200, "items": [("a", t), ("b", t + 5)]}, t + 50, 20.0)
    duel = probe.duel()
    assert duel["pairs"] == 2 and duel["mobile_first"] == 1 and duel["median"] == -7.5
    assert duel["mobile_sure"] == 1 and duel["web_sure"] == 1
    assert probe.lags["mobile"] == [(30.0, 30.0), (45.0, 20.0)]
    assert probe.avito_part("mobile") == 12.5
    assert "a — мобильное API раньше на 15 с" in caplog.text and "b — мобильное API позже на 30 с" in caplog.text
    assert "увидело a через 30 с после публикации" in caplog.text
    assert "ответ — 2 шт., самое новое 45 с назад, моложе 15 мин — 2 шт." in caplog.text
    text = probe.summary()
    assert "запросов мобильного API 3" in text and "увиденных обоими: 2" in text


def test_probe_stops_on_refusal_or_after_answers_without_a_list():
    probe = MobileProbe(40)
    probe.note_poll({"status": 403, "items": []}, 1.0, 5.0)
    assert not probe.stopped and probe.active(6.0) and probe.wait(6.0) == mob.MOBILE_COOLDOWN - 1
    assert probe.wait(40.0) == mob.MOBILE_INTERVAL
    probe.note_poll({"status": 200, "items": [("a", 1.0)]}, 41.0, 41.0)
    for n in range(mob.MOBILE_FAILS - 1):
        probe.note_poll({"status": 429, "items": []}, 50.0, 50.0)
    assert probe.active(51.0) and probe.fails == mob.MOBILE_FAILS - 1
    probe.note_poll({"status": 429, "items": []}, 60.0, 60.0)
    assert "5 ответов подряд без списка (последний HTTP 429" in probe.stopped and not probe.active(61.0) and probe.expired(61.0)
    probe = MobileProbe(40)
    for n in range(mob.MOBILE_FAILS):
        assert probe.active(1.0)
        probe.note_poll({"status": "redirect", "items": [], "head": "https://www.avito.ru/"}, 1.0, 1.0)
    assert "5 ответов подряд без списка" in probe.stopped and not probe.active(1.0)
    assert probe.finish().startswith("запросов мобильного API 5") and probe.done


def test_lane_one_leaves_the_web_list_to_the_other_lane_while_the_probe_runs(lanes):
    m = lanes.m
    lane = second(lanes)
    cities(lanes, "moskva")
    assert m.leaders() == []
    assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
    m.probe = MobileProbe(40)
    assert m.mobile_busy(m.main) and not m.mobile_busy(lane)
    assert m.lane_cities(m.main) == [] and m.lane_cities(lane) == BOTH
    m.probe.stop("тест")
    assert m.lane_cities(m.main) == ["krasnodar"]
    m.probe = MobileProbe(40, 120)
    assert not m.mobile_busy(m.main) and m.lane_cities(m.main) == ["krasnodar"]


def test_probe_alone_keeps_lane_one_on_the_web_list(lanes):
    m = lanes.m
    m.probe = MobileProbe(40)
    assert m.lane_cities(m.main) == ["krasnodar"]


def test_probe_loop_polls_lane_one_every_ten_seconds_until_the_end(lanes, monkeypatch):
    m = lanes.m
    m.probe = MobileProbe(1, 20)
    asked = []

    async def mobile(path):
        asked.append((path, lanes.clock))
        return {"status": 200, "items": [("x", 0)]}

    async def location(region):
        return 633540

    m.main.avito.mobile = mobile
    monkeypatch.setattr(m, "city_id", location)
    asyncio.run(m.run_mobile())
    assert m.probe.done and len(asked) == 3
    assert all(path == mobile_path(633540) for path, _ in asked)
    assert [b - a for (_, a), (_, b) in zip(asked, asked[1:])] == [20, 20]
