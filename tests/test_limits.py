import asyncio
import sqlite3
from datetime import datetime

import pytest

from bot import userbot
from bot.billing import Billing
from bot.config import settings
from bot.db import Store
from bot.drops import drop_pairs
from bot import limits
from bot.limits import ADMIN, ONE_SEARCH, PLAN, PLAN_LIMITS, ROLE_LIMITS, Limits, city_set, limit_note, limits_for, scope, too_many
from bot.matching import Filters
from bot.users import Users
from test_drops import LOCATION, Feed, scanner
from test_userbot import Callback, Message, run, start_tester, store  # noqa: F401
from test_webapp import FILTERS, api, head  # noqa: F401

KRD, MSK = frozenset({"krasnodar"}), frozenset({"moskva"})
OWNERS = {1000000002, 1000000001}
ONE = "Доступен один поиск — измените текущий"


def people():
    users = Users(sqlite3.connect(":memory:"))
    for uid in (1, 2, 3, 99):
        users.touch(uid, "", "")
    users.set_role(2, "tester")
    Billing(users.db).grant(1, 5, 99, datetime.now())
    return users


def working(users, admins=frozenset()):
    return {uid: f for uid, f, _ in users.recipients(set(admins))}


def test_plan_and_role_limits_are_one_search_with_one_text_for_everyone():
    assert PLAN_LIMITS == {PLAN: Limits(1, 1)} and ROLE_LIMITS == {ADMIN: Limits(1, 1)} and ONE_SEARCH == Limits(1, 1)
    assert scope(PLAN_LIMITS[PLAN]) == "один поиск по выбранному городу"
    assert limit_note(ONE_SEARCH) == "Один поиск по вашему городу" and too_many(ONE_SEARCH) == ONE
    assert too_many(Limits(3, None)) == "Доступно до 3 поисков — измените текущие" and limit_note(Limits(3, None)) == "До 3 поисков по всем городам"
    assert city_set(Limits(1, 1), "moskva", KRD | MSK) == MSK and city_set(Limits(10, None), "moskva", KRD) == KRD
    assert city_set(Limits(1, 1), None, KRD) == KRD and city_set(Limits(3, 2), "moskva", KRD) == KRD | MSK


def test_limits_for_owners_admins_subscribers_and_testers(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", set(OWNERS))
    base = Store(tmp_path / "bot.sqlite")
    base.add_admin(777, "Админ")
    admins = base.admin_ids(settings.admin_ids)
    assert admins == OWNERS | {777} and all(limits_for(uid, admins) == ONE_SEARCH for uid in admins)
    users = people()
    assert [limits_for(uid, admins) for uid in (1, 2, 3)] == [Limits(1, 1)] * 3
    userbot.setup(users, lambda: admins)
    try:
        assert userbot.person_limits(1000000002) == userbot.person_limits(1000000001) == userbot.person_limits(777) == ONE_SEARCH
        assert userbot.person_limits(1) == userbot.person_limits(2) == PLAN_LIMITS[PLAN]
        monkeypatch.setitem(limits.ROLE_LIMITS, ADMIN, Limits(10, None))
        assert userbot.person_limits(777) == Limits(10, None) and userbot.person_limits(1) == ONE_SEARCH
    finally:
        userbot.users, userbot.admins = None, lambda: set()
        base.db.close()


def test_recipients_keep_one_search_in_the_city_of_everyone_and_leave_the_base_alone():
    users = people()
    for uid in (1, 2, 99):
        users.add_search(uid, "Оба", Filters(cities=KRD | MSK, models=frozenset({"13"})))
        users.add_search(uid, "Второй", Filters(cities=KRD))
    users.set_city(1, "moskva")
    users.set_city(2, "krasnodar")
    found = working(users, {99})
    assert found[1] == Filters(cities=MSK, models=frozenset({"13"})) and found[2] == Filters(cities=KRD, models=frozenset({"13"}))
    assert found[99] == Filters(cities=KRD, models=frozenset({"13"})) and [s["filters"].cities for s in users.searches(99)] == [KRD | MSK, KRD]
    users.set_city(99, "moskva")
    assert working(users, {99})[99] == Filters(cities=MSK, models=frozenset({"13"})) and len(users.searches(99)) == 2
    assert [s["filters"].cities for s in users.searches(1)] == [KRD | MSK, KRD]
    users.set_search_active(1, users.searches(1)[0]["id"], False)
    assert working(users, {99})[1] == Filters(cities=MSK)
    users.set_city(1, "krasnodar")
    assert working(users, {99})[1] == Filters(cities=KRD) and len(users.searches(1)) == 2


def test_home_city_without_a_chosen_city_is_the_first_city_of_the_first_search():
    users = people()
    assert users.home_city(1) is None and users.home_city(404) is None
    users.add_search(1, "Первый", Filters(cities=MSK | KRD))
    users.add_search(1, "Второй", Filters(cities=MSK))
    users.add_search(1, "Третий", Filters(cities=MSK))
    assert users.home_city(1) == "krasnodar" and users.db.execute("SELECT city FROM users WHERE id=1").fetchone()[0] is None
    assert working(users)[1] == Filters(cities=KRD)
    assert users.city(1) == "krasnodar" == users.home_city(1)
    users.add_search(2, "Москва", Filters(cities=MSK))
    users.add_search(2, "Краснодар", Filters(cities=KRD))
    assert users.home_city(2) == "moskva" and working(users)[2] == Filters(cities=MSK)
    users.set_city(2, "krasnodar")
    assert users.home_city(2) == "krasnodar" and working(users)[2] == Filters(cities=KRD)


@pytest.mark.asyncio
async def test_second_search_of_a_subscriber_is_refused(api):
    client, _, _ = api
    userbot.users.touch(3, "", "")
    userbot.billing.grant(3, 5, 99, datetime.now())
    assert (await client.post("/api/searches", headers=head(3), json={"filters": FILTERS})).status == 200
    over = await client.post("/api/searches", headers=head(3), json={"name": "Ещё", "filters": FILTERS})
    assert over.status == 400 and (await over.json())["error"] == ONE and len(userbot.users.searches(3)) == 1
    me = await (await client.get("/api/me", headers=head(3))).json()
    listed = await (await client.get("/api/searches", headers=head(3))).json()
    assert me["limits"]["searches"] == listed["limit"] == 1 and me["limits"]["cities"] == 1


@pytest.mark.asyncio
async def test_saved_search_takes_the_city_of_the_person(api):
    client, _, db = api
    made = await client.post("/api/searches", headers=head(), json={"filters": {**FILTERS, "cities": ["moskva", "krasnodar"]}})
    sid = (await made.json())["id"]
    assert made.status == 200 and userbot.users.city(1) == "moskva" and userbot.users.searches(1)[0]["filters"].cities == MSK
    assert (await client.post("/api/city", headers=head(), json={"city": "krasnodar"})).status == 200
    assert working(userbot.users, userbot.admins())[1].cities == KRD and userbot.users.searches(1)[0]["filters"].cities == MSK
    edited = await client.put(f"/api/searches/{sid}", headers=head(), json={"name": "Мой", "filters": {**FILTERS, "cities": ["moskva"]}})
    assert edited.status == 200 and userbot.users.searches(1)[0]["filters"].cities == KRD
    both = await client.post("/api/searches", headers=head(99), json={"filters": {**FILTERS, "cities": ["moskva", "krasnodar"]}})
    assert both.status == 200 and userbot.users.searches(99)[0]["filters"].cities == MSK
    assert db.execute("SELECT city FROM users WHERE id=99").fetchone()[0] == "moskva"


def test_price_drop_scanner_looks_only_at_the_city_of_the_person(tmp_path):
    users = people()
    both = Filters(cities=KRD | MSK, price_drops=True, drop_depth=50)
    users.add_search(1, "Оба", both)
    users.set_city(1, "moskva")
    assert drop_pairs(users.recipients(set())) == {("moskva", None): 50}

    class Live(Feed):
        def recipients(self):
            return users.recipients(set())

    d, m = scanner(tmp_path, None, feed_=Live([]))
    asked = []

    async def city_id(region):
        asked.append(region)
        return LOCATION

    m.city_id = city_id
    asyncio.run(d.round())
    users.set_city(1, "krasnodar")
    asyncio.run(d.round())
    assert asked == ["moskva", "krasnodar"] and users.searches(1)[0]["filters"] == both
    users.add_search(99, "Оба", both)
    assert drop_pairs(users.recipients({99})) == {("krasnodar", None): 50}
    users.set_city(99, "moskva")
    assert drop_pairs(users.recipients({99})) == {("krasnodar", None): 50, ("moskva", None): 50}


