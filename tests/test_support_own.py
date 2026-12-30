import pytest

from bot import audit, userbot
from test_support import HELPER, OWNER, USER, call, desk, rows  # noqa: F401
from test_webapp import api  # noqa: F401


@pytest.mark.asyncio
async def test_staff_close_their_own_tickets_and_users_cannot(desk):
    client, _, tg = desk
    for uid in (HELPER, OWNER, USER):
        status, data = await call(client, "POST", "/api/support", uid, {"text": f"Вопрос от {uid}"})
        assert status == 200
    mine = {uid: userbot.tickets.mine(uid, 5)[0]["id"] for uid in (HELPER, OWNER, USER)}
    assert (await call(client, "GET", "/api/support", USER))[1]["staff"] is False
    assert (await call(client, "GET", "/api/support", HELPER))[1]["staff"] is True

    status, data = await call(client, "POST", f"/api/support/{mine[USER]}/close", USER, {})
    assert status == 400 and userbot.tickets.ticket(mine[USER])["status"] == "open"
    assert (await call(client, "POST", f"/api/support/{mine[USER]}/close", HELPER, {}))[0] == 404
    assert userbot.tickets.ticket(mine[USER])["status"] == "open"

    for uid in (HELPER, OWNER):
        status, data = await call(client, "POST", f"/api/support/{mine[uid]}/close", uid, {})
        assert status == 200 and data["result"] == "Обращение закрыто" and data["staff"] is True
        assert data["items"][0]["status"] == "closed"
        assert userbot.tickets.ticket(mine[uid])["closed_by"] == uid
        assert (await call(client, "POST", f"/api/support/{mine[uid]}/close", uid, {}))[0] == 400
    assert any(e["action"] == f"Закрыть своё обращение №{mine[HELPER]}" and e["actor"] == HELPER for e in rows("support"))
    assert (await call(client, "POST", "/api/support/999/close", OWNER, {}))[0] == 404


@pytest.mark.asyncio
async def test_owner_makes_and_removes_an_admin_from_the_card(desk):
    client, _, tg = desk
    card = (await call(client, "GET", f"/api/admin/people/{USER}", OWNER))[1]
    assert card["admin"] is False and card["owner"] is False
    assert (await call(client, "GET", f"/api/admin/people/{OWNER}", OWNER))[1]["owner"] is True
    assert (await call(client, "POST", "/api/admin/access/admins", HELPER, {"id": USER}))[0] == 403
    status, data = await call(client, "POST", "/api/admin/access/admins", OWNER, {"id": USER})
    assert status == 200 and USER in userbot.admins()
    card = (await call(client, "GET", f"/api/admin/people/{USER}", OWNER))[1]
    assert card["admin"] is True and card["status_title"] == "Админ"
    assert (await call(client, "DELETE", f"/api/admin/access/admins/{USER}", OWNER))[0] == 200
    assert USER not in userbot.admins()
    userbot.users.block(USER)
    status, data = await call(client, "POST", "/api/admin/access/admins", OWNER, {"id": USER})
    assert status == 400 and data["error"] == "Сначала снимите блок" and USER not in userbot.admins()
    assert audit.entries("admin", limit=50)[0]
