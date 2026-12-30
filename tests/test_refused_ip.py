import asyncio
from collections import deque

import bot.monitor as mon
from bot.config import settings
from test_lanes import L1, cities, lanes, second, spin  # noqa: F401


def refused(state, browser, refusals, answers=20):
    browser.json_times = deque([(state.clock, 1.0, 403)] * refusals + [(state.clock, 1.0, 200)] * (answers - refusals))


def test_lane_without_login_refused_often_changes_ip_and_hands_its_cities_over(lanes):
    m, links = lanes.m, lanes.links
    lane = second(lanes)
    lane.account_seen, m.main.account_seen = True, False
    cities(lanes, "moskva")

    async def run():
        lanes.clock += mon.REFUSED_IP_GAP_SEC
        refused(lanes, m.main.avito, 9)
        assert m.swap_refused(m.main)
        assert m.main.away and m.main.ip_at == lanes.clock and m.lane_cities(lane) == ["krasnodar", "moskva"]
        await spin()
        assert links.calls == [L1]
        await m.main_back()
        assert not m.main.away
        refused(lanes, m.main.avito, 20)
        lanes.clock += mon.PACE_STEP_SEC
        assert not m.swap_refused(m.main)
        lanes.clock += mon.REFUSED_IP_GAP_SEC
        refused(lanes, m.main.avito, 20)
        assert m.swap_refused(m.main)
        await spin()
        assert links.calls == [L1, L1]
        await m.main_back()

    asyncio.run(run())


def test_lane_with_login_or_few_refusals_keeps_its_ip(lanes, monkeypatch):
    m = lanes.m
    lane = second(lanes)
    cities(lanes, "moskva")
    lanes.clock += mon.REFUSED_IP_GAP_SEC
    lane.account_seen = True
    refused(lanes, lane.avito, 20)
    assert not m.swap_refused(lane)
    refused(lanes, m.main.avito, 7)
    assert not m.swap_refused(m.main)
    refused(lanes, m.main.avito, 9, answers=9)
    assert not m.swap_refused(m.main)
    monkeypatch.setattr(settings, "refused_ip", False)
    refused(lanes, m.main.avito, 20)
    assert not m.swap_refused(m.main)
    assert not m.main.away and not lane.away and lanes.links.calls == []


def test_no_ip_change_right_after_start_a_block_or_without_a_second_lane(lanes):
    m = lanes.m
    refused(lanes, m.main.avito, 20)
    assert not m.swap_refused(m.main)
    lanes.clock += mon.REFUSED_IP_GAP_SEC
    assert not m.swap_refused(m.main) and m.main.ip_at == float("-inf")
    lane = second(lanes)
    cities(lanes, "moskva")
    m.main.last_block = lanes.clock - 60
    assert not m.swap_refused(m.main)
    lane.away = True
    m.main.last_block = float("-inf")
    assert not m.swap_refused(m.main)
    assert not m.main.away and lanes.links.calls == []
