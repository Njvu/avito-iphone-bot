from datetime import datetime

from aiohttp import web

from bot import rights, userbot
from bot.adminapi import Denied, reply, uid_of

BASE = "/api/admin/income"


async def mine(request: web.Request) -> web.Response:
    uid = uid_of(request)
    if not rights.can(uid, rights.OWN_INCOME):
        raise Denied("Страница дохода — только для второго владельца")
    return reply(userbot.partners.income(uid, datetime.now()))


ROUTES = [("GET", f"{BASE}/view", mine)]
