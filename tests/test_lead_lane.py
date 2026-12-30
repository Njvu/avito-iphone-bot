import asyncio
import logging
import time
from contextlib import suppress

import pytest

import bot.avito as av
import bot.monitor as mon
import bot.watchdog as wd
from bot.avito import Blocked
from bot.config import settings
from bot.parser import Card
from test_fast_json import _below_market
from test_json_pacing import JsonPage, _avito, slept  # noqa: F401
from test_lanes import blocked, cities, lanes, second, spin  # noqa: F401
from test_login_check import two_lanes

BOTH = ["krasnodar", "moskva"]


@pytest.fixture
def lead(lanes, monkeypatch):
    for name, value in (("lead_lane", True), ("lead_gap_sec", 2.0), ("lead_brake_min", 30), ("cover_sec", 12),
                        ("fast_return", True), ("partner_calm_min", 0)):
        monkeypatch.setattr(settings, name, value)
    lane = second(lanes)
    cities(lanes, "moskva")
    lane.account_seen, lanes.m.main.account_seen = True, False
    lanes.lane = lane
    return lanes


def test_leader_takes_all_cities_and_the_spare_lane_only_polls_abandoned_ones(lead):
    m, lane = lead.m, lead.lane
    assert m.leaders() == [lane] and m.lane_cities(lane) == BOTH and m.lane_cities(m.main) == []
    assert m.backing(m.main) and not m.backing(lane)
    assert m.search_cities(True, m.main) == [] and not m.has_cover(m.main)
    assert [key for key, _ in m.search_cities(True, lane)] == ["krasnodar"]
    lead.clock += settings.cover_sec + 1
    assert m.has_cover(m.main)
    assert m.search_cities(True, m.main) == [("krasnodar", "Краснодар")] and m.count("cover") == 1
    m.note_list("krasnodar", lane)
    m.note_list("moskva", lane)
    assert not m.has_cover(m.main) and m.search_cities(True, m.main) == []


def test_spare_lane_two_idles_without_requests_until_a_city_is_abandoned(lead, monkeypatch):
    m, lane = lead.m, lead.lane
    m.main.account_seen, lane.account_seen = True, False
    calls = []

    async def cycle(pages=None, light=False, lane=None):
        calls.append(lane.n)
        lane.polled = lead.clock

    async def run(times):
        task = asyncio.create_task(m.run_lane(lane))
        await spin(times)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    monkeypatch.setattr(m, "cycle", cycle)
    asyncio.run(run(6))
    assert calls == [] and m.backing(lane) and lead.slept and set(lead.slept) == {mon.LANE_IDLE_SEC}
    lead.clock += 30
    asyncio.run(run(6))
    assert calls and set(calls) == {2}


def test_leader_lane_two_runs_cycles(lead, monkeypatch):
    m, lane = lead.m, lead.lane
    calls = []

    async def cycle(pages=None, light=False, lane=None):
        calls.append(lane.n)
        lane.polled = lead.clock
        raise asyncio.CancelledError

    monkeypatch.setattr(m, "cycle", cycle)

    async def run():
        with suppress(asyncio.CancelledError):
            await m.run_lane(lane)

    asyncio.run(run())
    assert calls == [2]


def test_lead_lane_off_keeps_the_even_split_and_the_old_pace(lead, monkeypatch):
    monkeypatch.setattr(settings, "lead_lane", False)
    m, lane = lead.m, lead.lane
    assert m.leaders() == [] and not m.backing(m.main)
    assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
    assert m.fast_delay(lane) == 2.0 and lane.avito.lead_gap is None and "ведущая" not in m.lane_state(lane)
    assert m.pages_ready() is True


def test_without_a_confirmed_login_the_even_split_stays(lanes):
    m, lane = lanes.m, second(lanes)
    cities(lanes, "moskva")
    assert m.leaders() == [] and m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
    lane.account_seen = False
    m.main.account_seen = False
    assert m.leaders() == [] and m.lane_state(lane) == "работает"


def test_two_leaders_take_every_city_on_one_account_pace_and_the_logged_out_lane_is_spare(lead):
    m, lane = lead.m, lead.lane
    m.main.account_seen = True
    assert m.leaders() == [m.main, lane] and m.shared(m.leaders())
    assert m.lane_cities(m.main) == BOTH and m.lane_cities(lane) == BOTH
    assert m.sync_gap(m.main) == m.sync_gap(lane) == 2.0
    assert m.main.avito.pace is m.pace and lane.avito.pace is m.pace and m.pace.gap == settings.account_gap_sec
    assert m.lead_note().startswith(f"ведущая: линия 1, 2 (общий шаг аккаунта {settings.account_gap_sec:g} с), ")
    m.main.account_seen = False
    assert m.lane_cities(m.main) == [] and m.lane_cities(lane) == BOTH
    assert m.sync_gap(lane) == 2.0 and lane.avito.pace is None and not m.shared(m.leaders())


def test_without_the_account_pace_two_leaders_split_the_cities_as_before(lead, monkeypatch):
    m, lane = lead.m, lead.lane
    monkeypatch.setattr(settings, "account_gap_sec", 0)
    m.main.account_seen = True
    assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
    m.sync_gap(lane)
    assert lane.avito.pace is None


def test_a_lane_away_leaves_the_whole_account_pace_to_the_other(lead):
    m, lane = lead.m, lead.lane
    m.main.account_seen = True
    m.sync_gap(lane)
    assert lane.avito.pace is m.pace
    m.main.away = True
    assert m.leaders() == [lane] and m.lane_cities(lane) == BOTH
    m.sync_gap(lane)
    assert lane.avito.pace is None and lane.avito.lead_gap == 2.0


def test_two_leaders_never_ask_for_the_same_city_at_once(lead):
    m, lane = lead.m, lead.lane
    m.main.account_seen = True
    for key in BOTH:
        m.note_list(key, lane)
    lead.clock += 20
    first = m.search_cities(True, m.main)
    second_pick = m.search_cities(True, lane)
    third = m.search_cities(True, m.main)
    assert first and second_pick and third
    assert first[0][0] != second_pick[0][0] and {first[0][0], second_pick[0][0], third[0][0]} == set(BOTH) and m.count("cover") == 0


def test_shared_pace_spaces_requests_of_both_lanes(slept):
    pace = av.Pace(3.0)
    a, b = _avito(JsonPage()), _avito(JsonPage())
    a.pace = b.pace = pace
    assert asyncio.run(a.catalog("/web/1/js/items?a=1"))
    assert max(slept) == 0.0
    slept.clear()
    assert asyncio.run(b.catalog("/web/1/js/items?a=1"))
    assert 2.7 - 0.1 <= slept[1] <= 3.3
    slept.clear()
    c = _avito(JsonPage())
    assert asyncio.run(c.catalog("/web/1/js/items?a=1"))
    assert slept == [0.0, 0.0] and c.pace is None


def test_refusals_and_blocks_are_counted_per_lane_for_the_five_minute_line(lead, monkeypatch):
    m, lane = lead.m, lead.lane
    monkeypatch.setattr(m, "retire", lambda *a: None)
    lane.avito.login = True
    m.keep_json(lane)
    m.keep_json(m.main)
    m.keep_json(lane)
    m.lane_blocked(lane, blocked())
    assert m.lane_count(lane, "refused") == 2 and m.lane_count(lane, "block") == 1 and m.lane_count(m.main, "refused") == 1
    assert m.lead_note().endswith("отказов JSON / блоков: линия 1 — 1/0, линия 2 — 2/1; ")


def test_losing_the_login_returns_the_even_split_the_slow_pace_and_tells_the_owner(tmp_path, monkeypatch):
    m, lane, store, bot = two_lanes(tmp_path, monkeypatch, [None, None, None, None], [True, False, False, True])
    monkeypatch.setattr(settings, "lead_lane", True)
    monkeypatch.setattr(settings, "lead_gap_sec", 2.0)
    monkeypatch.setattr(settings, "lead_brake_min", 30)
    m.scanned, m.scanned_at = ["krasnodar", "moskva"], time.monotonic()
    asyncio.run(m.check_accounts())
    assert m.leaders() == [lane] and m.lane_cities(lane) == ["krasnodar", "moskva"] and m.lane_cities(m.main) == []
    assert lane.avito.lead_gap == 2.0 and m.lane_state(lane) == "ведущая (вход)" and m.lane_state(m.main) == "запасная"
    asyncio.run(m.check_accounts())
    assert m.leaders() == [] and lane.account_seen is False and lane.avito.lead_gap is None
    assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
    assert lane.brake_until > time.monotonic() and bot.sent == []
    asyncio.run(m.check_accounts())
    assert len(bot.sent) == 1 and "у линии 2" in bot.sent[0]
    assert "была ведущей" in bot.sent[0] and "поровну" in bot.sent[0] and "Вернуть вход — /browser2" in bot.sent[0]
    asyncio.run(m.check_accounts())
    assert m.leaders() == [lane] and m.lane_cities(lane) == ["krasnodar", "moskva"]
    assert lane.avito.lead_gap is None and "прежний темп ещё" in m.lane_state(lane)


def test_lost_login_of_one_of_two_leaders_says_cities_stay_with_the_other(tmp_path, monkeypatch):
    m, lane, store, bot = two_lanes(tmp_path, monkeypatch, [True, True, True], [True, False, False])
    monkeypatch.setattr(settings, "lead_lane", True)
    asyncio.run(m.check_accounts())
    assert m.leaders() == [m.main, lane]
    asyncio.run(m.check_accounts())
    asyncio.run(m.check_accounts())
    assert m.leaders() == [m.main] and "города остаются у ведущей линии 1" in bot.sent[-1]


def test_unknown_login_after_a_browser_restart_keeps_the_role(tmp_path, monkeypatch):
    m, lane, store, bot = two_lanes(tmp_path, monkeypatch, [None, None], [None, None])
    monkeypatch.setattr(settings, "lead_lane", True)
    lane.account_seen = True
    asyncio.run(m.check_accounts())
    asyncio.run(m.check_accounts())
    assert lane.account is None and lane.account_seen is True and m.leaders() == [lane]
    assert lane.brake_until == float("-inf") and bot.sent == []


def test_leader_pace_is_two_seconds_and_the_brake_after_a_block_lasts_thirty_minutes(lead, monkeypatch):
    m, lane = lead.m, lead.lane
    assert m.fast_delay(m.main) == 2.0 and m.main.avito.lead_gap is None
    assert m.fast_delay(lane) == mon.LEAD_PAUSE_SEC and lane.avito.lead_gap == settings.lead_gap_sec == 2.0
    monkeypatch.setattr(m, "retire", lambda *args, **kw: None)
    m.lane_blocked(lane, blocked())
    assert lane.away and m.leaders() == [] and lane.avito.lead_gap is None
    assert lane.brake_until == lead.clock + 30 * 60
    lane.away = False
    assert m.leaders() == [lane] and m.fast_delay(lane) == 2.0 * settings.block_slowdown_factor
    lead.clock += settings.block_slowdown_min * 60
    assert m.fast_delay(lane) == 2.0 and lane.avito.lead_gap is None
    lead.clock += 30 * 60
    assert m.fast_delay(lane) == mon.LEAD_PAUSE_SEC and lane.avito.lead_gap == 2.0


def test_block_of_lane_one_as_leader_brakes_it_too(lead):
    m, lane = lead.m, lead.lane
    m.main.account_seen, lane.account_seen = True, False
    assert m.fast_delay(m.main) == mon.LEAD_PAUSE_SEC and m.main.avito.lead_gap == 2.0
    asyncio.run(m.on_blocked(blocked()))
    assert m.main.brake_until == lead.clock + 30 * 60 and m.main.avito.lead_gap is None


def test_leader_catalog_gap_is_about_two_seconds_and_other_lanes_keep_three(slept):
    a = _avito(JsonPage())
    a.lead_gap = 2.0
    assert asyncio.run(a.catalog("/web/1/js/items?a=1"))
    assert 1.8 - 0.1 <= a.json_wait() <= 2.0
    b = _avito(JsonPage())
    assert asyncio.run(b.catalog("/web/1/js/items?a=1"))
    assert av.JSON_GAP[0] - 0.1 <= b.json_wait() <= av.JSON_GAP[1] and b.lead_gap is None


def test_leader_in_the_status_and_in_the_five_minute_line(lead, caplog):
    m, lane = lead.m, lead.lane
    assert m.lane_state(lane) == "ведущая (вход)" and m.lane_state(m.main) == "запасная"
    assert [v["state"] for v in m.lanes_view()] == ["запасная", "ведущая (вход)"]
    for _ in range(3):
        m.count_list(lane)
    m.count_list(m.main)
    lead.clock += 301
    m.count_list(lane)
    assert m.lead_note() == ("ведущая: линия 2, запросов списка: линия 1 — 0, линия 2 — 1; "
                             "отказов JSON / блоков: линия 1 — 0/0, линия 2 — 0/0; ")
    dog = wd.Watchdog(m, m.store)
    with caplog.at_level(logging.INFO, logger="bot.watchdog"):
        dog.report_lag()
    assert "ведущая: линия 2, запросов списка: линия 1 — 0, линия 2 — 1; " in caplog.records[-1].getMessage()


def test_list_requests_are_counted_per_lane(lead, monkeypatch):
    m, lane = lead.m, lead.lane

    async def listing(lane, region, rname):
        return []

    monkeypatch.setattr(m, "lane_list", listing)
    m.note_poll()
    asyncio.run(m.lane_cards(lane, "moskva", "Москва"))
    asyncio.run(m.lane_cards(lane, "moskva", "Москва"))
    assert m.lists_count(m.main) == 1 and m.lists_count(lane) == 2


def test_role_changes_are_logged_once(lead, caplog):
    m, lane = lead.m, lead.lane
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        m.lane_cities(lane)
        m.lane_cities(lane)
        m.lane_cities(m.main)
        lane.account_seen = False
        m.lane_cities(lane)
    messages = [r.getMessage() for r in caplog.records if "ведущ" in r.getMessage() or "запасн" in r.getMessage()]
    assert messages == ["Линия 2: ведущая (вход в аккаунт есть), берёт все города",
                        "Линия 1: запасная, опрашивает только города без списка дольше 12 с",
                        "Линия 2: ведущей линии нет, города делятся поровну"]


def test_page_checks_wait_while_lane_one_is_blocked_away_or_just_blocked(lead, monkeypatch):
    m = lead.m
    assert m.pages_ready()
    m.unblocking = True
    assert not m.pages_ready()
    m.unblocking = False
    m.main.away = True
    assert not m.pages_ready()
    m.main.away = False
    m.main.last_block = lead.clock
    assert not m.pages_ready()
    lead.clock += mon.PAGE_CALM_SEC
    assert m.pages_ready()
    monkeypatch.setattr(settings, "lead_lane", False)
    m.unblocking = True
    assert m.pages_ready()


def test_unverified_posts_are_not_rechecked_while_lane_one_is_in_a_block(tmp_path, monkeypatch):
    m, bot, avito, store, _ = _below_market(tmp_path, monkeypatch, "<main>Снято с публикации</main>")
    monkeypatch.setattr(settings, "lead_lane", True)
    calls = []
    real_fetch = avito.fetch

    async def flaky_fetch(url, aux=False):
        calls.append(url)
        if len(calls) == 1:
            raise Blocked("Доступ ограничен")
        return await real_fetch(url)

    avito.fetch = flaky_fetch
    card = Card(id="80", title="iPhone 14 Pro, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/x_80",
                snippet="Целый, всё работает", condition="Хорошее", seller="Ира",
                seller_url="https://www.avito.ru/brands/ira")

    async def first():
        try:
            await m.consider(card, "Краснодар")
        except Blocked:
            pass
        await m.drain()

    asyncio.run(first())
    assert "80" in m.unverified and len(calls) == 1
    attempt = m.unverified["80"][5]
    m.unverified["80"] = m.unverified["80"][:6] + (0.0,)
    m.main.away = True

    async def again():
        m.recheck()
        await m.drain()

    asyncio.run(again())
    assert len(calls) == 1 and m.unverified["80"][5] == attempt
    m.main.away = False
    asyncio.run(again())
    assert len(calls) == 2 and "80" not in m.unverified


def test_lane_without_login_joins_the_leader_after_ten_calm_minutes_and_leaves_on_a_block(lead, monkeypatch):
    m, lane = lead.m, lead.lane
    monkeypatch.setattr(settings, "partner_calm_min", 10)
    m.started = lead.clock - 60
    assert m.lane_cities(m.main) == [] and m.backing(m.main)
    lead.clock += 600
    mine, theirs = m.lane_cities(m.main), m.lane_cities(lane)
    assert mine and theirs and set(mine) | set(theirs) == set(BOTH) and not set(mine) & set(theirs)
    assert not m.backing(m.main) and m.main.role == "partner" and m.lane_state(m.main).startswith("напарница")
    assert m.sync_gap(lane) == settings.lead_gap_sec and m.sync_gap(m.main) is None
    m.main.last_block = lead.clock
    assert m.lane_cities(m.main) == [] and m.lane_cities(lane) == BOTH and m.backing(m.main)


def test_partner_needs_a_leader_and_a_clean_proxy(lead, monkeypatch):
    m, lane = lead.m, lead.lane
    monkeypatch.setattr(settings, "partner_calm_min", 10)
    m.started = lead.clock - 3600
    m.main.downs = 1
    assert m.partners(m.leaders()) == []
    m.main.downs = 0
    assert m.partners(m.leaders()) == [m.main]
    lane.account_seen = False
    assert m.leaders() == [] and m.partners([]) == []


def test_cities_of_a_lane_in_a_json_pause_are_covered_at_once_only_with_separate_accounts(lead, monkeypatch):
    m, lane = lead.m, lead.lane
    assert m.lane_cities(lane) == BOTH and not m.has_cover(m.main)
    lane.avito.json_paused = lambda: True
    assert m.stand_by(lane) and not m.has_cover(m.main)
    monkeypatch.setattr(settings, "separate_accounts", True)
    assert m.has_cover(m.main)
    assert m.search_cities(True, m.main)[0][0] in BOTH
    lane.avito.json_paused = lambda: False
    assert not m.has_cover(m.main)


def test_a_working_lane_takes_the_city_of_a_paused_neighbour_at_once_unless_both_share_the_account(lead):
    m, lane = lead.m, lead.lane
    lane.account_seen = False
    assert m.leaders() == []
    assert m.lane_cities(m.main) == ["krasnodar"] and m.lane_cities(lane) == ["moskva"]
    m.note_list("moskva", lane)
    lead.clock += 1
    m.note_list("krasnodar", m.main)
    assert m.cover_pool(m.main, ["krasnodar"]) == ["krasnodar"]
    lane.avito.json_paused = lambda: True
    assert m.cover_pool(m.main, ["krasnodar"]) == ["krasnodar", "moskva"]
    assert m.search_cities(True, m.main) == [("moskva", "Москва")]
    assert m.cover_pool(m.main, []) == []
    lane.account_seen = m.main.account_seen = True
    assert m.cover_pool(m.main, ["krasnodar"]) == ["krasnodar"]
    m.main.account_seen = False
    assert m.cover_pool(m.main, ["krasnodar"]) == ["krasnodar", "moskva"]
    lane.avito.json_paused = lambda: False
    assert m.cover_pool(m.main, ["krasnodar"]) == ["krasnodar"]


def test_single_lead_keeps_one_logged_in_lane_leading_and_the_other_as_a_spare(lead, monkeypatch):
    from collections import deque
    monkeypatch.setattr(settings, "lead_single", True)
    m, lane = lead.m, lead.lane
    m.main.account_seen = True
    now = lead.clock
    m.main.avito.json_times = deque([(now, 4.0, 200)])
    lane.avito.json_times = deque([(now, 1.5, 200)])
    assert m.leaders() == [lane] and m.lead_pick == 2
    assert m.backing(m.main) and m.partners([lane]) == [] and not m.shared(m.leaders())
    lane.avito.json_times = deque([(now, 9.0, 200)])
    assert m.leaders() == [lane]
    lane.away = True
    assert m.leaders() == [m.main] and m.lead_pick == 1
    lane.away = False
    assert m.leaders() == [m.main]


def test_without_single_lead_both_logged_in_lanes_still_lead(lead):
    m, lane = lead.m, lead.lane
    m.main.account_seen = True
    assert set(m.leaders()) == {m.main, lane}


def test_pace_backs_off_on_refusals_and_comes_back_to_the_lead_step(lead, monkeypatch):
    from collections import deque
    m, lane = lead.m, lead.lane
    monkeypatch.setattr(m, "in_background", lambda job, name: job.close())
    assert m.sync_gap(lane) == 2.0
    lane.avito.json_times = deque([(lead.clock, 1.0, 403 if i % 3 == 0 else 200) for i in range(30)])
    lead.clock += mon.PACE_STEP_SEC
    assert m.sync_gap(lane) == pytest.approx(2.5) and m.pace_factor == pytest.approx(1.25)
    assert m.sync_gap(lane) == pytest.approx(2.5)
    for _ in range(10):
        lead.clock += mon.PACE_STEP_SEC
        lane.avito.json_times = deque([(lead.clock, 1.0, 403 if i % 3 == 0 else 200) for i in range(30)])
        m.sync_gap(lane)
    assert m.pace_factor == mon.PACE_MAX and m.sync_gap(lane) == pytest.approx(4.0)
    assert "темп снижен" in m.lead_note()
    for _ in range(20):
        lead.clock += mon.PACE_STEP_SEC
        lane.avito.json_times = deque([(lead.clock, 1.0, 200) for _ in range(30)])
        m.sync_gap(lane)
    assert m.pace_factor == 1.0 and m.sync_gap(lane) == 2.0


def test_pace_ignores_too_few_answers_and_timeouts_and_can_be_switched_off(lead, monkeypatch):
    from collections import deque
    m, lane = lead.m, lead.lane
    monkeypatch.setattr(m, "in_background", lambda job, name: job.close())
    lane.avito.json_times = deque([(lead.clock, 1.0, 403)] * 10 + [(lead.clock, 10.0, "timeout")] * 30)
    lead.clock += mon.PACE_STEP_SEC
    m.sync_gap(lane)
    assert m.pace_factor == 1.0
    monkeypatch.setattr(settings, "pace_adapt", False)
    lane.avito.json_times = deque([(lead.clock, 1.0, 403)] * 30)
    lead.clock += mon.PACE_STEP_SEC
    m.sync_gap(lane)
    assert m.pace_factor == 1.0


def test_single_lead_moves_to_the_other_lane_when_its_session_is_refused(lead, monkeypatch):
    from collections import deque
    monkeypatch.setattr(settings, "lead_single", True)
    m, lane = lead.m, lead.lane
    m.main.account_seen = True
    m.lead_pick = 2
    assert m.leaders() == [lane]
    lane.avito.json_times = deque([(lead.clock, 1.0, 403 if i % 2 else 200) for i in range(10)])
    m.main.avito.json_times = deque()
    lead.clock += mon.LEAD_CHECK_SEC
    assert m.leaders() == [lane]
    lane.reset_at = lead.clock - mon.LEAD_RESET_GRACE_SEC
    lead.clock += mon.LEAD_CHECK_SEC
    lane.avito.json_times = deque([(lead.clock, 1.0, 403 if i % 2 else 200) for i in range(10)])
    assert m.leaders() == [m.main] and m.lead_pick == 1
    m.main.avito.json_times = deque([(lead.clock, 1.0, 403)] * 10)
    lane.avito.json_times = deque()
    lead.clock += mon.LEAD_CHECK_SEC
    assert m.leaders() == [m.main]
    lead.clock += mon.LEAD_SWAP_SEC
    m.main.avito.json_times = deque([(lead.clock, 1.0, 403)] * 10)
    m.main.reset_at = lead.clock - mon.LEAD_RESET_GRACE_SEC
    assert m.leaders() == [lane]


def test_single_lead_stays_when_the_other_lane_is_refused_too(lead, monkeypatch):
    from collections import deque
    monkeypatch.setattr(settings, "lead_single", True)
    m, lane = lead.m, lead.lane
    m.main.account_seen = True
    m.lead_pick = 2
    lane.avito.json_times = deque([(lead.clock, 1.0, 403)] * 10)
    m.main.avito.json_times = deque([(lead.clock, 1.0, 403)] * 5 + [(lead.clock, 1.0, 200)] * 5)
    lead.clock += mon.LEAD_CHECK_SEC
    assert m.leaders() == [lane]


def test_a_lane_refused_half_the_time_gets_a_fresh_session_once_in_twenty_minutes(lead, monkeypatch):
    from collections import deque
    monkeypatch.setattr(settings, "refused_reset", True)
    m, lane = lead.m, lead.lane
    renewed = []

    async def renew(target):
        renewed.append(target.n)

    started = []
    monkeypatch.setattr(m, "renew_session", renew)
    monkeypatch.setattr(m, "in_background", lambda job, name: started.append(name) or job.close())
    lane.avito.new_session = lambda: None
    lane.avito.json_times = deque([(lead.clock, 1.0, 403 if i % 2 else 200) for i in range(12)])
    lead.clock += mon.PACE_STEP_SEC
    m.sync_gap(lane)
    assert started == ["Новая сессия линии 2"] and lane.reset_at == lead.clock
    lead.clock += mon.PACE_STEP_SEC
    lane.avito.json_times = deque([(lead.clock, 1.0, 403)] * 12)
    m.sync_gap(lane)
    assert len(started) == 1
    lead.clock += mon.REFUSED_RESET_GAP_SEC
    lane.avito.json_times = deque([(lead.clock, 1.0, 403)] * 12)
    m.sync_gap(lane)
    assert len(started) == 2


def test_pace_listens_to_the_lead_lane_not_to_the_spare(lead, monkeypatch):
    from collections import deque
    m, lane = lead.m, lead.lane
    monkeypatch.setattr(m, "in_background", lambda job, name: job.close())
    assert m.leaders() == [lane]
    lane.avito.json_times = deque([(lead.clock, 1.0, 200)] * 30)
    m.main.avito.json_times = deque([(lead.clock, 1.0, 403)] * 30)
    lead.clock += mon.PACE_STEP_SEC
    m.sync_gap(lane)
    assert m.pace_factor == 1.0


def test_preferred_lead_keeps_all_account_work_on_one_lane_and_comes_back(lead, monkeypatch):
    from collections import deque
    monkeypatch.setattr(settings, "lead_single", True)
    monkeypatch.setattr(settings, "lead_prefer", 1)
    m, lane = lead.m, lead.lane
    m.main.account_seen = True
    m.main.avito.json_times = deque([(lead.clock, 9.0, 403)] * 20)
    lane.avito.json_times = deque([(lead.clock, 1.0, 200)] * 20)
    assert m.leaders() == [m.main] and m.backing(lane)
    m.main.away = True
    assert m.leaders() == [lane]
    m.main.away = False
    assert m.leaders() == [m.main]


def test_refused_lane_keeps_its_cookies_unless_the_reset_is_switched_on(lead, monkeypatch):
    from collections import deque
    m, lane = lead.m, lead.lane
    started = []
    monkeypatch.setattr(m, "in_background", lambda job, name: started.append(name) or job.close())
    lane.avito.new_session = lambda: None
    lane.avito.json_times = deque([(lead.clock, 1.0, 403)] * 20)
    lead.clock += mon.PACE_STEP_SEC
    m.sync_gap(lane)
    assert started == []
