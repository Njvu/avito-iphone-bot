import html
import logging
import sqlite3
from contextlib import suppress
from datetime import datetime, timedelta

from aiohttp import web

from bot import adminapi, audit, consent, deadlines, forget, forget_requests, support, userbot
from bot.adminapi import Rejected
from bot.config import settings
from bot.tickets import TOPICS

log = logging.getLogger(__name__)
TOTAL_DAYS = deadlines.WORKDAYS
REMIND_REPEAT = timedelta(hours=24)
REMINDED = "deadline_reminded"
DONE_SHOWN = 20
OPEN, DONE = "open", "done"
APP, TICKET = "app", "ticket"
SCHEMA = ("CREATE TABLE IF NOT EXISTS erasure_requests (id INTEGER PRIMARY KEY, user_id INTEGER, at TEXT, source TEXT, ticket_id INTEGER, "
          "status TEXT, actor INTEGER, closed_at TEXT)",)
ADMIN_SELF = "Вы админ: чтобы удалить данные, сначала попросите владельца снять права"
ADMIN_TARGET = "Это админ или владелец: сначала снимите права, потом удаляйте данные"
CLOSED, MISSING, FAILED = "Заявка уже закрыта", "Заявка не найдена", "Данные не удалились, попробуйте ещё раз"
ACCEPTED = "Заявка принята. Данные будут удалены не позже чем через 10 дней"
EXISTS = "Заявка уже принята. Данные будут удалены не позже чем через 10 дней"
NOTHING = "Профиля у нас нет — удалять нечего"
DELETED = "Данные удалены по заявке человека"
STALE = "Заявка устарела: человек уже удалён или зарегистрировался заново. Заявка закрыта, данные не тронуты"
ERASED, KEPT = consent.ERASED, consent.KEPT


def table() -> sqlite3.Connection:
    db = userbot.users.db
    for sql in SCHEMA:
        db.execute(sql)
    return db


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def day(value: str | datetime) -> str:
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    return moment.strftime("%d.%m.%Y")


def find(rid: int) -> tuple | None:
    return table().execute("SELECT id, user_id, at, status, source FROM erasure_requests WHERE id=?", (rid,)).fetchone()


def open_of(uid: int) -> tuple | None:
    return table().execute("SELECT id, at FROM erasure_requests WHERE user_id=? AND status=?", (uid, OPEN)).fetchone()


def open_count() -> int:
    return table().execute("SELECT COUNT(*) FROM erasure_requests WHERE status=?", (OPEN,)).fetchone()[0]


def add(uid: int, source: str, now: datetime, ticket: int | None = None) -> bool:
    db = table()
    if uid in userbot.admins() or open_of(uid):
        return False
    with db:
        db.execute("INSERT INTO erasure_requests(user_id, at, source, ticket_id, status) VALUES(?,?,?,?,?)",
                   (uid, stamp(now), source, ticket, OPEN))
    return True


async def tell_staff(bot, uid: int, now: datetime) -> None:
    text = f"🗑 Заявка на удаление данных от {support.who(uid)}. Ответить до {deadlines.view(now, now)['due']}"
    for admin in sorted(userbot.admins() - {uid}):
        await support.notice(bot, admin, text, support.app_markup("admin-erasures", "🗑 Открыть заявки"), now, True)


async def submit(bot, uid: int, source: str, now: datetime | None = None, ticket: int | None = None) -> bool:
    now = now or datetime.now()
    created = add(uid, source, now, ticket)
    if created:
        audit.record("support", "Заявка на удаление данных", uid, "", {"via": source, "ticket": ticket}, now=now)
        log.info("Заявка на удаление данных от %s (%s)", uid, source)
        if source != TICKET:
            with suppress(Exception):
                await tell_staff(bot, uid, now)
    return created


def person(uid: int) -> dict:
    row = userbot.users.get(uid)
    return {"id": uid, "name": (row["name"] if row else "") or "", "username": (row["username"] if row else "") or ""}


def listing(now: datetime | None = None) -> dict:
    now, db = now or datetime.now(), table()
    items = [{"id": rid, "user": person(uid), "at": at, **deadlines.view(at, now), "source": source}
             for rid, uid, at, source in db.execute("SELECT id, user_id, at, source FROM erasure_requests WHERE status=? "
                                                    "ORDER BY at, id", (OPEN,))]
    done = [{"id": rid, "user_id": uid, "at": at, "closed_at": closed, "actor": person(actor) if actor else None}
            for rid, uid, at, closed, actor in db.execute("SELECT id, user_id, at, closed_at, actor FROM erasure_requests "
                                                          "WHERE status=? ORDER BY closed_at DESC, id DESC LIMIT ?", (DONE, DONE_SHOWN))]
    return {"open": items, "done": done, "total": TOTAL_DAYS}


def act_text(at: str, now: datetime) -> str:
    seller = html.escape(settings.seller_name or "—")
    inn = f", ИНН {html.escape(settings.seller_inn)}" if settings.seller_inn else ""
    return (f"<b>Акт об уничтожении персональных данных</b>\n\nДата: {day(now)}\nОператор: {seller}{inn}\n"
            f"Основание: заявление субъекта персональных данных от {day(at)}\nУничтожено: {ERASED}\n"
            f"Способ: удаление из базы данных\n\n{KEPT}")


async def send_act(bot, uid: int, at: str, now: datetime) -> bool:
    try:
        sent = await bot.send_photo(uid, userbot.cover("terms"), caption=act_text(at, now), parse_mode=userbot.HTML)
    except Exception as e:
        log.warning("Акт об уничтожении данных не дошёл до %s: %s", uid, e)
        return False
    userbot.keep_cover("terms", sent)
    return True


def stale(uid: int, at: str) -> bool:
    row = userbot.users.get(uid)
    return not row or str(row["joined_at"] or "") > at


def claim(rid: int, actor: int, now: datetime) -> bool:
    with table() as db:
        return db.execute("UPDATE erasure_requests SET status=?, actor=?, closed_at=? WHERE id=? AND status=?",
                          (DONE, actor, stamp(now), rid, OPEN)).rowcount == 1


def reopen(rid: int) -> None:
    with table() as db:
        db.execute("UPDATE erasure_requests SET status=?, actor=NULL, closed_at=NULL WHERE id=?", (OPEN, rid))


async def delete(bot, actor: int, rid: int, now: datetime | None = None) -> dict:
    now = now or datetime.now()
    row = find(rid)
    if not row:
        raise Rejected(MISSING)
    _, uid, at, status, _ = row
    if status != OPEN:
        raise Rejected(CLOSED)
    if uid in userbot.admins():
        raise Rejected(ADMIN_TARGET)
    if not claim(rid, actor, now):
        raise Rejected(CLOSED)
    if stale(uid, at):
        raise Rejected(STALE)
    try:
        done = await forget.forget(bot, uid, actor, now)
    except Exception as e:
        reopen(rid)
        log.exception("Удаление данных %s по заявке %s не прошло", uid, rid)
        raise Rejected(FAILED) from e
    await send_act(bot, uid, at, now)
    await forget_requests.deleted(bot, uid, actor)
    audit.note(kind="support", action=DELETED, target=str(uid), details={"request": rid})
    log.info("Данные %s удалены по заявке %s, исполнитель %s", uid, rid, actor)
    return {"result": f"Данные удалены. Сообщений в чате убрано: {done['messages']}", **listing(now)}


def deadline_line(title: str, start: str, now: datetime) -> str:
    info = deadlines.view(start, now)
    rest = info["left"]
    state = f"просрочено на {-rest} раб. дн." if rest < 0 else f"осталось {rest} раб. дн."
    return f"{title} — ответить до {info['due']}, {state}"


async def remind(bot, now: datetime | None = None) -> int:
    now = now or datetime.now()
    last = userbot.billing.setting(REMINDED)
    if last and datetime.fromisoformat(last) > now - REMIND_REPEAT:
        return 0
    tickets = userbot.tickets.deadline_open(deadlines.TOPICS)
    lines = [deadline_line(f"Обращение №{t['id']} ({TOPICS[t['topic']]})", t["created_at"], now)
             for t in tickets if deadlines.view(t["created_at"], now)["alert"]]
    linked = {t["id"] for t in tickets}
    for rid, uid, at, ticket in table().execute("SELECT id, user_id, at, ticket_id FROM erasure_requests WHERE status=? ORDER BY at, id", (OPEN,)).fetchall():
        if ticket not in linked and deadlines.view(at, now)["alert"]:
            lines.append(deadline_line(f"Заявка на удаление данных ID {uid}", at, now))
    if not lines:
        return 0
    text = "\n".join(["⏰ Срок ответа близко или вышел:", *lines[:20]])
    sent = 0
    for admin in sorted(userbot.admins()):
        sent += await support.notice(bot, admin, text, support.app_markup("admin-support", "📨 Открыть поддержку"), now, True)
    userbot.billing.set_setting(REMINDED, stamp(now))
    return sent


async def forget_me(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    if uid in userbot.admins():
        raise Rejected(ADMIN_SELF)
    if not userbot.users.get(uid):
        return adminapi.reply({"result": NOTHING, "created": False})
    created = await submit(adminapi.bot_of(request), uid, APP)
    return adminapi.reply({"result": ACCEPTED if created else EXISTS, "created": created})
