from aiohttp import web

from bot import adminapi, support, userbot
from bot.adminapi import bot_of, owners, reply, uid_of

BASE = "/api/admin/support"
ID = "{id:\\d{1,9}}"


def number(request: web.Request) -> int:
    return int(request.match_info["id"])


async def listing(request: web.Request) -> web.Response:
    return reply(support.admin_list(request.query.get("status", "")))


async def ticket(request: web.Request) -> web.Response:
    found = support.admin_ticket(number(request), viewer=uid_of(request))
    return reply(found) if found else adminapi.not_found()


async def answer(request: web.Request) -> web.Response:
    data = await adminapi.body(request)
    return reply(await support.answer(bot_of(request), uid_of(request), number(request), data.get("text"), last=support.last_of(data)))


async def close(request: web.Request) -> web.Response:
    data = await adminapi.body(request) if request.can_read_body else {}
    return reply(await support.close(bot_of(request), uid_of(request), number(request), last=support.last_of(data)))


async def refund(request: web.Request) -> web.Response:
    data = await adminapi.body(request) if request.can_read_body else {}
    return reply(await support.refund(bot_of(request), uid_of(request), number(request), api=data.get("api") is True))


async def remove(request: web.Request) -> web.Response:
    return reply(support.remove(number(request)))


async def photo(request: web.Request) -> web.Response:
    return await support.stream_photo(request, userbot.tickets.message(number(request)))


ROUTES = [("GET", f"{BASE}/", listing), ("GET", f"{BASE}/{ID}", ticket), ("POST", f"{BASE}/{ID}/reply", answer),
          ("POST", f"{BASE}/{ID}/close", close), ("POST", f"{BASE}/{ID}/refund", refund), ("DELETE", f"{BASE}/{ID}", owners(remove)), ("GET", f"{BASE}/photo/{ID}", photo)]
