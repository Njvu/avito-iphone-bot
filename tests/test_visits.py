import sqlite3
from datetime import date

import pytest

from bot import userbot
from bot.visits import Visits
from test_userbot import Message, run, store  # noqa: F401
from test_webapp import api, head  # noqa: F401


class Day:
    def __init__(self, value: date):
        self.value = value

    def __call__(self) -> date:
        return self.value


def test_counts_presses_and_people_per_day_without_ids_in_the_base():
    db, day = sqlite3.connect(":memory:"), Day(date(2026, 11, 19))
    visits = Visits(db, day)
    for uid in (5, 5, 6):
        visits.note("start", uid)
    visits.note("app", 5)
    assert visits.day() == {"start": (3, 2), "app": (1, 1)}
    assert db.execute("SELECT * FROM visits ORDER BY kind").fetchall() == [("2026-11-19", "app", 1, 1), ("2026-11-19", "start", 3, 2)]
    day.value = date(2026, 11, 20)
    visits.note("start", 5)
    assert visits.day() == {"start": (1, 1), "app": (0, 0)} and visits.day(1) == {"start": (3, 2), "app": (1, 1)}
    assert visits.week() == {"start": 4, "app": 1}


def test_week_leaves_out_older_days_and_line_reads_well():
    db, day = sqlite3.connect(":memory:"), Day(date(2026, 11, 10))
    visits = Visits(db, day)
    visits.note("start", 1)
    day.value = date(2026, 11, 19)
    visits.note("app", 2)
    assert visits.week() == {"start": 0, "app": 1}
    assert visits.line() == ("👣 Заходы сегодня: /start 0 (людей 0) · приложение 1 (людей 1); "
                             "вчера: /start 0 (людей 0) · приложение 0 (людей 0); за 7 дней: /start 0 · приложение 1")


def test_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        Visits(sqlite3.connect(":memory:")).note("x", 1)


def test_start_is_counted_even_for_a_person_without_a_profile(store, monkeypatch):
    visits = Visits(store.db)
    monkeypatch.setattr(userbot, "visits", visits)
    run(userbot.cmd_start(Message(77)))
    assert visits.day()["start"] == (1, 1) and store.get(77) is None


@pytest.mark.asyncio
async def test_app_open_is_counted_but_not_for_admins(api, monkeypatch):
    client = api[0]
    visits = Visits(sqlite3.connect(":memory:"))
    monkeypatch.setattr(userbot, "visits", visits)
    for uid in (1, 1, 99):
        assert (await client.get("/api/me", headers=head(uid))).status == 200
    assert visits.day()["app"] == (2, 1)
