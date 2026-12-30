import json
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from aiohttp import web

from bot import autodelete, control
from bot.i18n import tr
from bot.monitor import BROWSER_PAUSE_KEY

log = logging.getLogger(__name__)


BOT: web.AppKey[Any] = web.AppKey("bot")
hooks: dict[str, Callable[..., Any]] = {}


class Rejected(Exception):
    pass


class Denied(Exception):
    pass


def owners(handler):
    async def checked(request: web.Request) -> web.StreamResponse:
        if not control.is_owner(uid_of(request)):
            raise Denied(tr("Только для владельцев из ADMIN_IDS"))
        return await handler(request)
    return checked


def bot_of(request: web.Request):
    return request.app[BOT]


def uid_of(request: web.Request) -> int:
    return request["uid"]


async def read_json(request: web.Request):
    data = await request.json()
    json.dumps(data, ensure_ascii=False).encode("utf-8")
    return data


async def body(request: web.Request) -> dict:
    try:
        data = await read_json(request)
    except (ValueError, RecursionError) as e:
        raise Rejected(tr("Неверный запрос")) from e
    if not isinstance(data, dict):
        raise Rejected(tr("Неверный запрос"))
    return data


def reply(data: Any = None) -> web.Response:
    return web.json_response({"ok": True} if data is None else data)


def whole(value, low: int, high: int, title: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Rejected(tr("{0}: от {1} до {2}", title, low, high))
    return value


def stamp(moment: datetime | None) -> str | None:
    return moment.isoformat(timespec="seconds") if moment else None


def overview(uid: int, now: datetime) -> dict:
    store, monitor = control.ctx.store, control.ctx.monitor
    last = monitor.status.get("last_check")
    return {"search": {"paused": store.get_state("paused") == "1",
                       "browser": float(store.get_state(BROWSER_PAUSE_KEY) or 0) > now.timestamp(),
                       "last_check_sec": round((now - last).total_seconds()) if last else None,
                       "posts_hour": store.sent_count(1), "posts_day": store.sent_count(24),
                       "blocks_hour": monitor.count("block"), "account": monitor.status.get("account"),
                       **({"accounts": [{"n": lane.n, "account": lane.account} for lane in monitor.lanes]}
                          if len(getattr(monitor, "lanes", ())) > 1 else {}),
                       "captcha": bool(monitor.status.get("captcha_wait"))},
            "owner": control.is_owner(uid), "autodelete": autodelete_view(uid)}


def autodelete_view(uid: int) -> dict:
    return {"hours": autodelete.hours_of(uid), "choices": [{"hours": hours, "title": tr(title)} for hours, title in autodelete.CHOICES.items()]}


def set_autodelete(uid: int, hours) -> dict:
    if isinstance(hours, bool) or not isinstance(hours, int) or hours not in autodelete.CHOICES:
        raise Rejected(tr("Проверьте срок"))
    autodelete.set_hours(uid, hours)
    return {**autodelete_view(uid), "result": autodelete.result(hours)}


def set_paused(paused: bool, actor: int) -> None:
    store = control.ctx.store
    store.set_state("paused", "1" if paused else "0")
    store.set_state(BROWSER_PAUSE_KEY, "")
    log.info("Админ %s в приложении: поиск %s", actor, "на паузе" if paused else "запущен")
    if not paused:
        control.close_browser()
