from aiohttp import web

from bot import erasures
from bot.adminapi import bot_of, reply, uid_of

BASE = "/api/admin/erasures"
ID = "{id:\\d{1,9}}"


async def listing(request: web.Request) -> web.Response:
    return reply(erasures.listing())


async def remove(request: web.Request) -> web.Response:
    return reply(await erasures.delete(bot_of(request), uid_of(request), int(request.match_info["id"])))


ROUTES = [("GET", f"{BASE}/", listing), ("POST", f"{BASE}/{ID}/delete", remove)]
