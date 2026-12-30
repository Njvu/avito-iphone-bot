import json
import logging
import random
import time
from types import SimpleNamespace

import pytest

import bot.monitor as mon
import bot.phase as ph
import bot.watchdog as wd
from bot.config import settings
from bot.parser import Card
from bot.phase import SwitchClock
from test_lanes import lanes, second  # noqa: F401

BASE = 1_795_000_020.0


def sightings(clock, count, phase=16.0, spread=3.0, gap=3.0, start=BASE, seed=1):
    rng = random.Random(seed)
    for n in range(count):
        appeared = start + n * 60 + phase + rng.uniform(0, spread)
        clock.observe(appeared + rng.uniform(0, gap), gap)


def fixed(start=12.0, span=9.0):
    clock = SwitchClock()
    clock.found = (start, span)
    return clock


def test_base_moment_sits_on_the_half_minute():
    assert BASE % ph.PERIOD == 0


def test_clock_learns_the_window_from_new_listings_seen_with_a_short_list_step(caplog):
    clock = SwitchClock()
    with caplog.at_level(logging.INFO, logger="bot.phase"):
        sightings(clock, ph.MIN_SAMPLES - 1)
        assert clock.window() is None and clock.note() == "" and not clock.hot(BASE + 17)
        sightings(clock, 40, start=BASE + 6000, seed=2)
    start, span = clock.window()
    assert 14.0 <= start <= 16.0 and 6.0 <= span <= 8.0
    low, width = clock.core
    assert 15.0 <= low <= 17.0 and width <= 4.5 and 16.0 <= clock.peak <= 19.0
    assert clock.hot(BASE + 17) and clock.hot(BASE + 30 * 7 + 19) and not clock.hot(BASE + 25) and not clock.hot(BASE + 5)
    assert caplog.text.count("окно определено") == 1 and "каждых 30 с" in caplog.text
    note = clock.note()
    assert note.startswith(f"с {start:.0f}-й по {start + span:.0f}-ю с каждых 30 с (смена: 85% — с {low:.3f} по ")
    assert f"чаще всего около {clock.peak:.3f} с" in note and f"(замеров {len(clock.samples)}," in note


def test_window_ignores_the_few_listings_that_show_up_at_other_moments():
    clock = SwitchClock()
    rng = random.Random(3)
    for n in range(120):
        phase = rng.uniform(0, 30) if n % 12 == 0 else 16 + rng.uniform(0, 5)
        clock.observe(BASE + n * 90 + phase, 2.0)
    start, span = clock.window()
    assert 12.5 <= start <= 15.0 and span <= 10.0
    assert clock.misses() < ph.MAX_MISSES and clock.relearned == 0


def test_listings_spread_over_the_whole_cycle_give_no_window_and_no_change_in_pace():
    clock = SwitchClock()
    rng = random.Random(4)
    for n in range(200):
        clock.observe(BASE + n * 60 + rng.uniform(0, 30), 3.0)
    assert clock.window() is None
    assert clock.due(BASE + 5.5, BASE + 2.0, 1.4, 12.0) == BASE + 5.5


def test_long_steps_restarts_and_shop_bursts_teach_nothing():
    clock = SwitchClock()
    clock.observe(BASE + 16, None)
    clock.observe(BASE + 46, 0)
    clock.observe(BASE + 76, 23.0)
    clock.observe(BASE + 106, 8.0)
    assert not clock.samples
    clock.observe(BASE + 136, 3.0)
    clock.observe(BASE + 136.2, 3.0)
    clock.observe(BASE + 136.9, 3.0)
    assert list(clock.samples) == [(BASE + 136, 3.0)]


def test_old_sightings_are_dropped_after_a_day():
    clock = SwitchClock()
    clock.observe(BASE + 16, 3.0)
    clock.observe(BASE + ph.KEEP_SEC + 60 + 16, 3.0)
    assert list(clock.samples) == [(BASE + ph.KEEP_SEC + 76, 3.0)]


def test_inside_the_window_the_lane_polls_at_its_usual_pace_and_outside_waits_for_the_next_one():
    clock = fixed()
    assert clock.due(BASE + 13.0) == BASE + 13.0
    assert clock.due(BASE + 21.0) == BASE + 21.0
    assert clock.due(BASE + 22.0) == BASE + 42.0
    assert clock.due(BASE + 5.0) == BASE + 12.0
    assert clock.due(BASE + 30 * 40 + 29.5) == BASE + 30 * 41 + 12.0


def test_second_lane_starts_later_in_the_window_so_requests_interleave():
    clock = fixed()
    assert clock.due(BASE + 12.5, offset=1.4) == pytest.approx(BASE + 13.4)
    assert clock.due(BASE + 20.0, offset=1.4) == BASE + 20.0
    assert clock.due(BASE + 21.5, offset=1.4) == pytest.approx(BASE + 43.4)


def test_span_limit_shortens_the_window():
    clock = fixed()
    assert clock.due(BASE + 16.0, span=5.0) == BASE + 16.0
    assert clock.due(BASE + 18.0, span=5.0) == BASE + 42.0
    assert clock.hot(BASE + 16.0, 5.0) and not clock.hot(BASE + 18.0, 5.0) and clock.hot(BASE + 18.0)


def test_insurance_poll_keeps_the_city_from_staying_too_long_without_a_list():
    clock = fixed()
    assert clock.due(BASE + 22.0, last=BASE + 20.5, idle=12.0) == BASE + 32.5
    assert clock.due(BASE + 35.35, last=BASE + 32.5, idle=12.0) == BASE + 42.0
    assert clock.due(BASE + 25.0, last=BASE + 1.0, idle=12.0) == BASE + 25.0
    assert clock.due(BASE + 22.0, last=None, idle=12.0) == BASE + 42.0
    assert clock.due(BASE + 22.0, last=BASE + 20.5, idle=0.0) == BASE + 42.0


def test_listing_counts_as_outside_only_when_it_could_not_have_appeared_in_the_window():
    clock = fixed()
    assert not clock.missed(BASE + 16.0, 3.0)
    assert not clock.missed(BASE + 23.0, 12.0)
    assert not clock.missed(BASE + 26.0, 3.0)
    assert clock.missed(BASE + 28.0, 3.0)
    assert clock.missed(BASE + 4.0, 3.0)
    assert not clock.missed(BASE + 13.5, 10.0)
    assert not clock.missed(BASE + 13.5, 1.0)
    assert not SwitchClock().missed(BASE + 4.0, 3.0)


def test_window_moves_to_the_new_place_learning_from_fresh_listings_only(caplog):
    clock = SwitchClock()
    sightings(clock, 40)
    old, _ = clock.window()
    with caplog.at_level(logging.INFO, logger="bot.phase"):
        seen = 0
        while clock.relearned == 0 and seen < 20:
            clock.observe(BASE + 9000 + seen * 60 + 3.0, 2.0)
            seen += 1
    assert seen <= ph.MAX_MISSES and clock.relearned == 1 and not clock.recent
    assert all(at >= BASE + 9000 for at, _ in clock.samples) and len(clock.samples) == seen
    assert "окно сдвинулось, учусь по свежим замерам" in caplog.text
    sightings(clock, 40, phase=3.0, start=BASE + 21000, seed=5)
    start, _ = clock.window()
    assert start >= 29.0 or start <= 3.5
    assert abs(clock.peak - 4.5) < 2.0 and abs(old - start) > 8


def test_window_follows_a_slow_drift_without_starting_over():
    clock = SwitchClock()
    sightings(clock, 60, phase=12.0)
    first, _ = clock.window()
    for step in range(1, 7):
        sightings(clock, 30, phase=12.0 + step, start=BASE + step * 3 * 3600, seed=10 + step)
    last, _ = clock.window()
    assert clock.relearned == 0 and 4.0 <= last - first <= 7.0


def test_known_window_is_kept_when_the_estimate_briefly_falls_apart(monkeypatch, caplog):
    clock = SwitchClock()
    sightings(clock, 40)
    window, core, peak, kept = clock.window(), clock.core, clock.peak, len(clock.samples)
    monkeypatch.setattr(clock, "learn", lambda now=None: None)
    with caplog.at_level(logging.INFO, logger="bot.phase"):
        clock.observe(BASE + 9000 + 27.0, 2.0)
        clock.observe(BASE + 9060 + 17.0, 2.0)
    assert clock.window() == window and clock.core == core and clock.peak == peak
    assert clock.relearned == 0 and len(clock.samples) == kept + 2 and clock.misses() == 1
    assert "сдвинулось" not in caplog.text and "забыто" not in caplog.text


def test_window_moves_at_once_when_most_new_listings_show_up_far_from_it(caplog):
    clock = SwitchClock()
    sightings(clock, 40)
    with caplog.at_level(logging.INFO, logger="bot.phase"):
        for n in range(ph.MAX_MISSES):
            clock.observe(BASE + 9000 + n * 60 + 8.0, 8.0)
    assert clock.window() is None and clock.relearned == 1 and not clock.samples
    assert f"{ph.MAX_MISSES} из последних" in caplog.text and "появились вне окна" in caplog.text


def test_estimate_is_quick_enough_for_the_event_loop():
    clock = SwitchClock()
    sightings(clock, ph.KEEP)
    started = time.perf_counter()
    clock.learn()
    assert time.perf_counter() - started < 0.5


def card(n=1, published=None):
    return Card(id=str(n), title="iPhone 13, 128 ГБ", price=30000,
                url=f"https://www.avito.ru/krasnodar/telefony/iphone_13_128_gb_{n}", published=published)


def wall(state, moment):
    return SimpleNamespace(monotonic=lambda: state.clock, time=lambda: state.clock - 1000.0 + moment)


def test_new_listing_in_the_list_feeds_the_clock_with_the_list_step(lanes, monkeypatch):
    m = lanes.m
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 17.0))
    m.list_gap["krasnodar"] = 3.0
    m.record(card(1, BASE - 60.0), "Краснодар")
    m.record(card(2, BASE - 55.0), "Краснодар")
    assert list(m.switch.samples) == [(BASE + 17.0, 3.0)]
    lanes.clock += 30
    m.record(card(1, BASE - 60.0), "Краснодар")
    m.record(card(3, BASE - 5000.0), "Краснодар")
    m.record(card(4), "Краснодар")
    assert len(m.switch.samples) == 1
    del m.list_gap["krasnodar"]
    m.record(card(5, BASE - 20.0), "Краснодар")
    assert len(m.switch.samples) == 1


def test_pace_is_untouched_while_phase_polling_is_off(lanes, monkeypatch):
    m = lanes.m
    lane = second(lanes)
    m.switch.found = (12.0, 9.0)
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 22.0))
    lane.polled, lane.delay = 999.0, 2.0
    assert not settings.phase_poll
    assert m.lane_due(lane) == 1001.0 and m.phase_delay(m.main, 2.0) == 2.0 and not m.phase_hot()


def test_lanes_wait_for_the_window_when_phase_polling_is_on(lanes, monkeypatch):
    m = lanes.m
    lane = second(lanes)
    m.switch.found = (12.0, 9.0)
    monkeypatch.setattr(settings, "phase_poll", True)
    monkeypatch.setattr(settings, "phase_idle_sec", 0)
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 22.0))
    lane.polled, lane.delay = 999.0, 2.0
    assert m.lane_due(lane) == pytest.approx(1021.4)
    assert m.phase_delay(m.main, 2.0) == pytest.approx(20.0)
    monkeypatch.setattr(settings, "phase_idle_sec", 12)
    assert m.lane_due(lane) == pytest.approx(1011.0)
    assert not m.phase_hot()
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 14.0))
    assert m.lane_due(lane) == 1001.0 and m.phase_delay(m.main, 2.0) == 2.0 and m.phase_hot()
    lane.polled = 990.0
    assert m.lane_due(lane) == 1000.0
    m.switch.found = None
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 22.0))
    lane.polled = 999.0
    assert m.lane_due(lane) == 1001.0 and m.phase_delay(m.main, 2.0) == 2.0


def test_broken_clock_never_stops_the_search(lanes, monkeypatch, caplog):
    m = lanes.m
    lane = second(lanes)

    def broken(*args, **kwargs):
        raise RuntimeError("часы сломаны")

    monkeypatch.setattr(m.switch, "observe", broken)
    monkeypatch.setattr(m.switch, "due", broken)
    monkeypatch.setattr(settings, "phase_poll", True)
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 22.0))
    m.list_gap["krasnodar"] = 3.0
    lane.polled, lane.delay = 999.0, 2.0
    with caplog.at_level(logging.ERROR, logger="bot.monitor"):
        assert m.record(card(1, BASE - 60.0), "Краснодар") == "в рынок"
        assert m.lane_due(lane) == 1001.0 and m.phase_delay(m.main, 2.0) == 2.0
    assert "замер не учтён" in caplog.text and "опрашиваю как обычно" in caplog.text


def test_second_page_is_left_for_the_quiet_part_of_the_cycle(lanes, monkeypatch):
    m = lanes.m
    m.switch.found = (12.0, 9.0)
    monkeypatch.setattr(settings, "phase_poll", True)
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 14.0))
    assert m.phase_hot()
    monkeypatch.setattr(settings, "phase_idle_sec", 0)
    assert not m.phase_hot()


def test_five_minute_line_names_the_window_once_it_is_known(lanes, caplog):
    m = lanes.m
    dog = wd.Watchdog(m, m.store)
    with caplog.at_level(logging.INFO, logger="bot.watchdog"):
        dog.report_lag()
        sightings(m.switch, 40)
        dog.report_lag()
    first, last = [r.getMessage() for r in caplog.records if r.name == "bot.watchdog"]
    start, span = m.switch.window()
    assert "окно смены выдачи" not in first
    assert f"окно смены выдачи: с {start:.0f}-й по {start + span:.0f}-ю с каждых 30 с (смена: 85% — с " in last
    assert f"чаще всего около {m.switch.peak:.3f} с) (замеров 40," in last
    assert "опрос по окну выключен; задержка цикла событий" in last


def test_only_the_listed_lanes_poll_by_the_window(lanes, monkeypatch):
    m = lanes.m
    lane = second(lanes)
    m.switch.found = (12.0, 9.0)
    monkeypatch.setattr(settings, "phase_poll", True)
    monkeypatch.setattr(settings, "phase_idle_sec", 0)
    monkeypatch.setattr(settings, "phase_lanes", frozenset({1}))
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 22.0))
    lane.polled, lane.delay = 999.0, 2.0
    assert m.lane_due(lane) == 1001.0
    assert m.phase_delay(m.main, 2.0) == pytest.approx(20.0)
    monkeypatch.setattr(settings, "phase_lanes", frozenset({2}))
    assert m.lane_due(lane) == pytest.approx(1021.4)
    assert m.phase_delay(m.main, 2.0) == 2.0
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 14.0))
    assert not m.phase_hot()


def test_learned_window_survives_a_restart_of_the_bot(lanes, monkeypatch, caplog):
    m = lanes.m
    for n in range(30):
        moment = BASE + n * 60 + 16.0 + (n % 4)
        monkeypatch.setattr(mon, "time", wall(lanes, moment))
        m.list_gap["krasnodar"] = 3.0
        m.record(card(100 + n, moment - 70.0), "Краснодар")
    learned = m.switch.window()
    assert learned is not None
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 3600.0))
    again = mon.Monitor(lanes.bot, m.store, lanes.one)
    assert again.switch.window() == learned and len(again.switch.samples) == 30
    assert "окно по сохранённым замерам" in caplog.text and "загружено сохранённых замеров 30" in caplog.text


def test_saved_sightings_older_than_a_day_or_broken_are_not_used(lanes, monkeypatch, caplog):
    m = lanes.m
    clock = SwitchClock()
    sightings(clock, 30)
    m.store.set_state(mon.PHASE_KEY, json.dumps(clock.dump()))
    monkeypatch.setattr(mon, "time", wall(lanes, BASE + 2 * 86400.0))
    assert mon.Monitor(lanes.bot, m.store, lanes.one).switch.window() is None
    m.store.set_state(mon.PHASE_KEY, "не json")
    again = mon.Monitor(lanes.bot, m.store, lanes.one)
    assert again.switch.window() is None and "сохранённые замеры не прочитаны" in caplog.text

