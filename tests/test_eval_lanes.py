import asyncio
import logging
from datetime import datetime

import pytest

import bot.evaluation as evaluation
import bot.monitor as mon
from bot.config import settings
from bot.db import Store
from test_monitor import FakeBot, FakeEvalAvito

MODELS = ["13", "XS Max"]


class LaneAvito(FakeEvalAvito):
    def __init__(self, limited=False, screen=False, gate=None):
        super().__init__()
        self.limited, self.screen, self.gate = limited, screen, gate
        self.predictions = []

    def on_screen(self):
        return self.screen

    async def api(self, path, body=None):
        if path.endswith("prediction"):
            self.predictions.append(body)
            if self.gate is not None:
                await self.gate.wait()
            if self.limited:
                return {"__status": 429}
        return await super().api(path, body)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(evaluation, "PAUSE", (0.0, 0.0))
    monkeypatch.setattr(evaluation, "RETRY_WAIT", 0)
    monkeypatch.setattr(mon, "REFRESH_RETRY_SEC", 0)
    monkeypatch.setattr(settings, "avito_eval_per_step", 1000)
    monkeypatch.setattr(settings, "avito_eval_lanes", 2)

    def make(av1, av2):
        m = mon.Monitor(FakeBot(), Store(tmp_path / "t.sqlite"), av1)
        m.evaluation.extra_cities = ()
        lane = mon.Lane(2, av2)
        lane.started = True
        m.lanes.append(lane)
        return m

    return make


def keys(av):
    return [(b["params"][1]["valueId"], b["params"][0]["valueId"], b["params"][3]["valueId"]) for b in av.predictions]


def test_work_is_split_without_repeats(setup, caplog):
    a1, a2 = LaneAvito(), LaneAvito()
    m = setup(a1, a2)
    with caplog.at_level(logging.INFO):
        assert asyncio.run(m.refresh_prices(models=MODELS)) == 12
    assert len(a1.predictions) == 6 and len(a2.predictions) == 6
    assert len(set(keys(a1)) | set(keys(a2))) == 12
    assert any("линия 1 — 6" in r.message and "линия 2 — 6" in r.message for r in caplog.records)


def test_three_rejections_take_lane_out_and_other_finishes(setup):
    a1, a2 = LaneAvito(), LaneAvito(limited=True)
    m = setup(a1, a2)
    assert asyncio.run(m.refresh_prices(models=MODELS)) == 12
    assert len(a2.predictions) == 3 and len(a1.predictions) == 12
    assert m.eval_out[2] > 0 and not m.refreshing


def test_browser_on_owner_screen_is_not_used(setup):
    a1, a2 = LaneAvito(), LaneAvito(screen=True)
    m = setup(a1, a2)
    assert asyncio.run(m.refresh_prices(models=MODELS)) == 12
    assert a2.calls == [] and len(a1.predictions) == 12


def test_away_lane_is_not_used(setup):
    a1, a2 = LaneAvito(), LaneAvito()
    m = setup(a1, a2)
    m.lanes[1].away = True
    assert asyncio.run(m.refresh_prices(models=MODELS)) == 12
    assert a2.calls == []


def test_end_eval_stops_both_lanes(setup):
    async def go():
        gate = asyncio.Event()
        a1, a2 = LaneAvito(gate=gate), LaneAvito(gate=gate)
        m = setup(a1, a2)
        m.eval_task = asyncio.create_task(m.refresh_prices(models=MODELS))
        for _ in range(50):
            await asyncio.sleep(0)
        assert a1.predictions and a2.predictions
        assert m.end_eval(datetime(2026, 11, 18, 8, 0))
        with pytest.raises(asyncio.CancelledError):
            await m.eval_task
        await asyncio.sleep(0)
        assert not m.refreshing
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    asyncio.run(go())


def test_single_lane_setting_works_as_before(setup, monkeypatch):
    a1, a2 = LaneAvito(), LaneAvito()
    m = setup(a1, a2)
    monkeypatch.setattr(settings, "avito_eval_lanes", 1)
    assert asyncio.run(m.refresh_prices(models=MODELS)) == 12
    assert a2.calls == [] and len(a1.predictions) == 12
