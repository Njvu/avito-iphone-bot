import logging
from datetime import datetime

from aiogram.exceptions import TelegramAPIError

from aiohttp import web

from bot import adminpanel, control, rights, userbot
from bot.adminapi import Rejected, body, bot_of, reply, require_owner, uid_of, whole
from bot.config import settings
from bot.users import MAX_ACCESS_DAYS
from bot.userbot import TTL_TITLES

log = logging.getLogger(__name__)
BASE = "/api/admin/access"
MAX_ID = 10 ** 15 - 1
MAX_CONVERT_DAYS = 365
BAD_ID = "Проверьте ID: это число, человек узнаёт его командой /myid в личке с ботом"


def person_id(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_ID or value in control.SERVICE_USERS:
        raise Rejected(BAD_ID)
    return value


def path_id(request: web.Request) -> int:
    return person_id(int(request.match_info["id"]))


def brief(uid: int, fallback: str = "", with_badges: bool = False) -> dict:
    row = userbot.users.get(uid)
    result = {"id": uid, "name": (row["name"] if row else "") or fallback, "username": (row["username"] if row else "") or ""}
    if with_badges:
        result["badges"] = control.badges(uid)
    return result


def tester(row) -> dict:
    return {**brief(row["id"]), "onboarded": bool(row["onboarded"]), "paused": bool(row["paused"]), "joined_at": row["joined_at"],
            "access_until": row["access_until"], "live": userbot.has_access(row["id"])}


def view(uid: int) -> dict:
    owners = settings.admin_ids
    testers = sorted(filter(None, map(userbot.users.get, userbot.users.testers())), key=lambda r: (r["joined_at"] or "", r["id"]))
    return {"owner": control.is_owner(uid), "me": uid,
            "owners": [brief(i, with_badges=True) for i in sorted(owners)],
            "admins": [brief(i, name, with_badges=True) for i, name in control.ctx.store.admins().items() if i not in owners],
            "testers": [tester(r) for r in testers],
            "feedback": [{"at": at, "user": brief(user), "url": url or "", "title": title or ""}
                         for at, user, url, title in userbot.users.feedback()],
            "ttl": userbot.users.ttl(uid), "ttl_options": [{"minutes": k, "title": v} for k, v in TTL_TITLES.items()],
            "webapp": bool(settings.webapp_url), "help": control.debug_help(control.is_owner(uid), rights.finance(uid))}


def answer(uid: int, result: str) -> web.Response:
    return reply({**view(uid), "result": result})


async def sync(bot, uid: int, admin: bool) -> None:
    try:
        await control.sync_commands(bot, uid, admin)
    except Exception as e:
        log.warning("Меню команд для %s не обновилось: %s", uid, e)


async def status(request: web.Request) -> web.Response:
    return reply(view(uid_of(request)))


async def add_admin(request: web.Request) -> web.Response:
    actor = uid_of(request)
    require_owner(actor)
    uid = person_id((await body(request)).get("id"))
    if control.is_owner(uid):
        raise Rejected("Это владелец из .env — он и так админ")
    row = userbot.users.get(uid)
    if row and row["role"] == "blocked":
        raise Rejected("Сначала снимите блок")
    name = brief(uid)["name"]
    added = control.ctx.store.add_admin(uid, name)
    await sync(bot_of(request), uid, True)
    log.info("Админ %s в приложении: %s стал админом (%s)", actor, uid, "новый" if added else "уже был")
    return answer(actor, f"✓ {name or uid} — админ." if added else "Уже админ.")


async def remove_admin(request: web.Request) -> web.Response:
    actor = uid_of(request)
    require_owner(actor)
    uid = path_id(request)
    if control.is_owner(uid):
        raise Rejected("Владельца из .env удалить нельзя")
    if not control.ctx.store.remove_admin(uid):
        raise Rejected("Такого админа нет")
    await sync(bot_of(request), uid, False)
    log.info("Админ %s в приложении: %s больше не админ", actor, uid)
    return answer(actor, "Админка снята.")


async def add_tester(request: web.Request) -> web.Response:
    actor = uid_of(request)
    require_owner(actor)
    data = await body(request)
    uid = person_id(data.get("id"))
    if uid in userbot.admins():
        raise Rejected("У админа и так полный доступ")
    days = None if data.get("days") in (None, 0) else whole(data.get("days"), 1, MAX_ACCESS_DAYS, "Дней доступа")
    row = userbot.users.get(uid)
    if row and row["role"] == "blocked":
        raise Rejected("Человек заблокирован, сначала снимите блок в «Людях»")
    until = userbot.users.grant(uid, days, datetime.now())
    term, lost = userbot.term_title(until), userbot.forever_lost(row, until)
    log.info("Админ %s в приложении: доступ открыт для %s %s", actor, uid, term)
    try:
        await userbot.send_cover(bot_of(request), uid, "welcome", userbot.access_opened(until))
    except Exception as e:
        log.info("Уведомление о доступе для %s не ушло: %s", uid, e)
        return answer(actor, f"✓ Доступ для {uid} открыт {term}. Человек ещё не нажимал Start или сообщение недоступно.{lost}")
    return answer(actor, f"✓ Доступ для {uid} открыт {term}, уведомление отправлено.{lost}")


async def remove_tester(request: web.Request) -> web.Response:
    actor = uid_of(request)
    require_owner(actor)
    uid = path_id(request)
    row = userbot.users.get(uid)
    if not row or row["role"] != "tester":
        raise Rejected("У этого человека нет доступа")
    userbot.users.set_role(uid, "guest")
    log.info("Админ %s в приложении: доступ закрыт для %s", actor, uid)
    return answer(actor, f"🗑 Доступ для {uid} закрыт.")


async def convert_testers(request: web.Request) -> web.Response:
    actor, bot = uid_of(request), bot_of(request)
    require_owner(actor)
    days = whole((await body(request)).get("days"), 1, MAX_CONVERT_DAYS, "Дней подписки")
    testers = await userbot.convert_testers(bot, days, actor, datetime.now())
    log.info("Админ %s в приложении: люди с доступом %s переведены на подписку на %s дн", actor, testers, days)
    return answer(actor, f"Переведено на подписку: {len(testers)}.")


async def set_ttl(request: web.Request) -> web.Response:
    uid, minutes = uid_of(request), (await body(request)).get("minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes not in TTL_TITLES:
        raise Rejected("Проверьте срок")
    userbot.users.set_ttl(uid, minutes)
    return answer(uid, f"Автоудаление: {TTL_TITLES[minutes]}")


async def wipe(request: web.Request) -> web.Response:
    uid = uid_of(request)
    await adminpanel.wipe(bot_of(request), uid)
    return answer(uid, "Чат очищен")


async def client(request: web.Request) -> web.Response:
    uid, bot = uid_of(request), bot_of(request)
    try:
        await userbot.send_app_welcome(bot, uid)
    except TelegramAPIError as e:
        log.warning("Экран клиента не ушёл админу %s: %s", uid, e)
        raise Rejected("Не получилось отправить: откройте чат с ботом, нажмите Start и попробуйте ещё раз") from e
    return answer(uid, "Экран клиента отправлен в чат")


ROUTES = [("GET", f"{BASE}/status", status),
          ("POST", f"{BASE}/admins", add_admin),
          ("DELETE", f"{BASE}/admins/{{id:\\d{{1,15}}}}", remove_admin),
          ("POST", f"{BASE}/testers", add_tester),
          ("DELETE", f"{BASE}/testers/{{id:\\d{{1,15}}}}", remove_tester),
          ("POST", f"{BASE}/testers/convert", convert_testers),
          ("POST", f"{BASE}/ttl", set_ttl),
          ("POST", f"{BASE}/wipe", wipe),
          ("POST", f"{BASE}/client", client)]
