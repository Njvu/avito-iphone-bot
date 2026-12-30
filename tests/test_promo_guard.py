from datetime import datetime, timedelta

import pytest

from bot import userbot, webapp
from test_admin_access import OWNER, access, visit  # noqa: F401
from test_admin_access import call as access_call
from test_support import OTHER, USER, call, desk  # noqa: F401
from test_webapp import api, head  # noqa: F401


@pytest.mark.asyncio
async def test_gift_code_in_the_discount_field_is_explained_and_not_counted(desk):
    client, _, _ = desk
    b = userbot.billing
    b.set_sales_open(True)
    b.add_promo("GIFT777", 0, 0, None, 7)
    b.add_promo("SALE", 20)
    for _ in range(12):
        status, data = await call(client, "POST", "/api/promo", USER, {"code": "gift777"})
        assert status == 400 and data["error"] == "Это промокод на дни подписки: активируйте его в карточке «Промокод на дни подписки»"
    assert await call(client, "POST", "/api/promo", USER, {"code": "SALE"}) == (200, {"percent": 20})
    for _ in range(12):
        status, data = await call(client, "POST", "/api/promo/redeem", OTHER, {"code": "SALE"})
        assert status == 400 and "при оплате" in data["error"]
    assert (await call(client, "POST", "/api/promo/redeem", OTHER, {"code": "GIFT777"}))[0] == 200
    for _ in range(10):
        assert (await call(client, "POST", "/api/promo", USER, {"code": "NOPE"}))[1]["error"] == "Промокод не подходит"
    status, data = await call(client, "POST", "/api/promo", USER, {"code": "SALE"})
    assert status == 400 and "через час" in data["error"]


@pytest.mark.asyncio
async def test_used_gift_code_in_the_discount_field_counts_as_a_miss(desk):
    client, _, _ = desk
    b = userbot.billing
    b.set_sales_open(True)
    b.add_promo("GIFT777", 0, 0, None, 7)
    assert (await call(client, "POST", "/api/promo/redeem", USER, {"code": "GIFT777"}))[0] == 200
    status, data = await call(client, "POST", "/api/promo", USER, {"code": "GIFT777"})
    assert status == 400 and data["error"] == "Промокод не подходит"


@pytest.mark.asyncio
async def test_promo_guessing_is_limited_per_address(desk):
    client, _, _ = desk
    b = userbot.billing
    b.set_sales_open(True)
    b.add_promo("REALGIFT", 0, 0, None, 3)
    b.add_promo("SALE", 20)
    for uid in (11, 12, 13):
        for _ in range(10):
            assert (await call(client, "POST", "/api/promo/redeem", uid, {"code": "WRONG"}))[0] == 400
    status, data = await call(client, "POST", "/api/promo/redeem", 14, {"code": "REALGIFT"})
    assert status == 400 and "через час" in data["error"] and b.get(14) is None
    status, data = await call(client, "POST", "/api/promo", USER, {"code": "SALE"})
    assert status == 400 and "через час" in data["error"]
    other = await client.post("/api/promo/redeem", headers={**head(15), "X-Forwarded-For": "10.0.0.15"}, json={"code": "REALGIFT"})
    assert other.status == 200 and b.get(15)


@pytest.mark.asyncio
async def test_promo_guessing_is_limited_overall(desk):
    client, app, _ = desk
    b = userbot.billing
    b.add_promo("REALGIFT", 0, 0, None, 3)
    assert (app.ip_fails.limit, app.all_fails.limit) == (30, webapp.PROMO_WRONG_ALL + 1)
    app.all_fails = webapp.Throttle(5, 3600)

    async def redeem(uid, code):
        response = await client.post("/api/promo/redeem", headers={**head(uid), "X-Forwarded-For": f"10.0.0.{uid}"}, json={"code": code})
        return response.status, await response.json()

    for uid in (21, 22, 23, 24, 25):
        assert (await redeem(uid, "WRONG"))[0] == 400
    status, data = await redeem(21, "REALGIFT")
    assert status == 400 and "позже" in data["error"] and b.get(21) is None
    status, _ = await redeem(26, "REALGIFT")
    assert status == 200 and b.get(26) is not None


@pytest.mark.asyncio
async def test_right_codes_leave_no_trace_in_the_guess_limits(desk):
    client, app, _ = desk
    userbot.billing.set_sales_open(True)
    userbot.billing.add_promo("SALE", 20)
    for _ in range(3):
        assert await call(client, "POST", "/api/promo", USER, {"code": "SALE"}) == (200, {"percent": 20})
    assert app.promo_fails.hits == {} and app.ip_fails.hits == {} and app.all_fails.hits == {}
    assert (await call(client, "POST", "/api/promo", USER, {"code": "NOPE"}))[0] == 400
    assert list(app.promo_fails.hits) == [USER] and len(app.ip_fails.hits) == 1 and list(app.all_fails.hits) == ["all"]


@pytest.mark.asyncio
async def test_days_left_rounds_up(desk):
    client, _, _ = desk
    b = userbot.billing
    b.set_sales_open(True)
    b.set_trial_hours(24)
    me = (await call(client, "POST", "/api/trial", 3))[1]
    assert me["ends_at"]
    assert (await call(client, "GET", "/api/me", 3))[1]["sub"]["days_left"] == 1
    b.pay("c", "p", 3, "week", 1, "RUB", datetime.now())
    assert (await call(client, "GET", "/api/me", 3))[1]["sub"]["days_left"] == 8


@pytest.mark.asyncio
async def test_app_convert_skips_people_whose_access_ran_out(access):
    client, app, _, _ = access
    await visit(client, OWNER)
    userbot.users.grant(USER, None, datetime.now())
    userbot.users.grant(2, 1, datetime.now() - timedelta(days=3))
    status, data = await access_call(client, "POST", "/testers/convert", payload={"days": 30})
    assert status == 200 and data["result"] == "Переведено на подписку: 1."
    assert userbot.billing.get(USER).active(datetime.now()) and userbot.users.get(USER)["role"] == "guest"
    assert userbot.billing.get(2) is None and userbot.users.get(2)["role"] == "tester"
