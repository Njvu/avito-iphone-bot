import logging
import sqlite3
from contextlib import suppress
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InaccessibleMessage, InlineKeyboardButton, InlineKeyboardMarkup

from bot import audit, autodelete, control, features, forget, userbot
from bot.config import settings
from bot.text import number

log = logging.getLogger(__name__)
PREFIX = "fq:"
REPEAT = timedelta(hours=24)
OPEN, DONE, REJECTED = "open", "done", "rejected"
SCHEMA = ("CREATE TABLE IF NOT EXISTS forget_requests (id INTEGER PRIMARY KEY, user_id INTEGER, admin_id INTEGER, at TEXT, "
          "status TEXT, actor INTEGER, closed_at TEXT)",
          "CREATE TABLE IF NOT EXISTS forget_request_messages (request_id INTEGER, chat_id INTEGER, message_id INTEGER, "
          "PRIMARY KEY(request_id, chat_id, message_id))")
SENT, ALREADY = "Запрос отправлен владельцам", "Запрос уже отправлен владельцам"
NOT_SENT = "Запрос не дошёл до владельцев, попробуйте позже"
OWNERS_ONLY, CLOSED, MISSING = "Удалять данные могут только владельцы", "Запрос уже закрыт", "Запрос не найден"
ADMIN_TARGET = "Это админ: сначала снимите права, потом удаляйте данные"
FAILED = "Данные не удалились, попробуйте ещё раз"
DELETED, DECLINED = "Данные удалены по требованию", "Запрос на удаление данных отклонён"
router = Router()
router.callback_query.filter(F.data.startswith(PREFIX))
audit.watch(router)


def table() -> sqlite3.Connection:
    db = userbot.users.db
    for sql in SCHEMA:
        db.execute(sql)
    return db


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def label(uid: int, nick: bool = True) -> str:
    row = userbot.users.get(uid)
    name, username = (row["name"] or "", row["username"] or "") if row else ("", "")
    return " · ".join(x for x in (name, f"@{username}" if nick and username else "", f"ID {uid}") if x)


def who(uid: int) -> str:
    row = userbot.users.get(uid)
    return (row["name"] if row else "") or f"ID {uid}"


def recipients() -> list[int]:
    return sorted(uid for uid in settings.admin_ids if not features.closed_callback(uid, PREFIX))


def request_text(uid: int, admin: int) -> str:
    return f"🗑 Админ {label(admin, False)} просит удалить данные {label(uid)}"


def confirm_text(uid: int) -> str:
    return f"Точно удалить все данные {label(uid)}? Это нельзя отменить."


def outcome_text(uid: int, admin: int, actor: int, status: str) -> str:
    if status == DONE:
        return f"✅ Данные ID {uid} удалены ({who(actor)})"
    return f"{request_text(uid, admin)}\n❌ Отклонено ({who(actor)})"


def admin_text(uid: int, actor: int, status: str) -> str:
    if status == DONE:
        return f"✅ Данные ID {uid} удалены по вашему запросу ({who(actor)})"
    return f"❌ Владелец отклонил запрос на удаление данных {label(uid)} ({who(actor)})"


def keyboard(*buttons: tuple[str, str]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=f"{PREFIX}{data}") for text, data in buttons]])


def request_markup(rid: int) -> InlineKeyboardMarkup:
    return keyboard(("Удалить данные", f"ask:{rid}"), ("Отклонить", f"no:{rid}"))


def confirm_markup(rid: int) -> InlineKeyboardMarkup:
    return keyboard(("Да, удалить", f"yes:{rid}"), ("Отмена", f"back:{rid}"))


def find(rid: int | None) -> tuple | None:
    if rid is None:
        return None
    return table().execute("SELECT id, user_id, admin_id, status, actor FROM forget_requests WHERE id=?", (rid,)).fetchone()


def open_of(uid: int) -> tuple | None:
    return table().execute("SELECT id, admin_id, at FROM forget_requests WHERE user_id=? AND status=?", (uid, OPEN)).fetchone()


def messages(rid: int) -> list[tuple[int, int]]:
    return table().execute("SELECT chat_id, message_id FROM forget_request_messages WHERE request_id=?", (rid,)).fetchall()


def claim(rid: int, actor: int, status: str, now: datetime | None = None) -> bool:
    with table() as db:
        return db.execute("UPDATE forget_requests SET status=?, actor=?, closed_at=? WHERE id=? AND status=?",
                          (status, actor, stamp(now or datetime.now()), rid, OPEN)).rowcount == 1


def reopen(rid: int) -> None:
    with table() as db:
        db.execute("UPDATE forget_requests SET status=?, actor=NULL, closed_at=NULL WHERE id=?", (OPEN, rid))


async def post(bot, rid: int, uid: int, admin: int) -> int:
    sent = 0
    for owner in recipients():
        try:
            message = await bot.send_message(owner, request_text(uid, admin), reply_markup=request_markup(rid))
        except Exception as e:
            log.warning("Запрос на удаление данных %s не ушёл владельцу %s: %s", uid, owner, e)
            continue
        with table() as db:
            db.execute("INSERT OR IGNORE INTO forget_request_messages VALUES(?,?,?)", (rid, owner, message.message_id))
        sent += 1
    return sent


async def ask(bot, uid: int, admin: int, now: datetime | None = None) -> str:
    now, db = now or datetime.now(), table()
    row = open_of(uid)
    if row and datetime.fromisoformat(row[2]) > now - REPEAT:
        return ALREADY
    with db:
        if row:
            db.execute("UPDATE forget_requests SET admin_id=?, at=? WHERE id=?", (admin, stamp(now), row[0]))
        rid = row[0] if row else db.execute("INSERT INTO forget_requests(user_id, admin_id, at, status) VALUES(?,?,?,?)",
                                            (uid, admin, stamp(now), OPEN)).lastrowid
    if not await post(bot, rid, uid, admin):
        with db:
            if row:
                db.execute("UPDATE forget_requests SET admin_id=?, at=? WHERE id=?", (row[1], row[2], rid))
            else:
                db.execute("DELETE FROM forget_requests WHERE id=?", (rid,))
        return NOT_SENT
    log.info("Админ %s попросил владельцев удалить данные %s, запрос %s", admin, uid, rid)
    return SENT


async def announce(bot, rid: int, uid: int, admin: int, actor: int, status: str) -> None:
    text = outcome_text(uid, admin, actor, status)
    for chat, message_id in messages(rid):
        try:
            await bot.edit_message_text(text=text, chat_id=chat, message_id=message_id)
        except Exception as e:
            log.info("Запрос на удаление данных у владельца %s не обновился: %s", chat, e)
    try:
        await autodelete.send(bot, admin, admin_text(uid, actor, status))
    except Exception as e:
        log.warning("Итог запроса на удаление данных не ушёл админу %s: %s", admin, e)
    log.info("Запрос %s на удаление данных %s: %s, владелец %s", rid, uid, status, actor)


async def deleted(bot, uid: int, actor: int) -> None:
    row = open_of(uid)
    if row and claim(row[0], actor, DONE):
        await announce(bot, row[0], uid, row[1], actor, DONE)


async def edit(c: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    if c.message and not isinstance(c.message, InaccessibleMessage):
        with suppress(TelegramBadRequest):
            await c.message.edit_text(text, reply_markup=markup)


async def remove(c: CallbackQuery, rid: int, uid: int, admin: int, actor: int):
    if uid in userbot.admins():
        return await c.answer(ADMIN_TARGET, show_alert=True)
    if not claim(rid, actor, DONE):
        return await c.answer(CLOSED, show_alert=True)
    try:
        await forget.forget(c.bot, uid, actor)
    except Exception:
        reopen(rid)
        log.exception("Удаление данных %s по запросу %s не прошло", uid, rid)
        return await c.answer(FAILED, show_alert=True)
    audit.note(action=DELETED)
    await announce(c.bot, rid, uid, admin, actor, DONE)
    await c.answer("Данные удалены")


@router.callback_query()
async def cb_request(c: CallbackQuery):
    actor = c.from_user.id
    if not control.is_owner(actor) or features.closed_callback(actor, c.data):
        audit.denied()
        return await c.answer(OWNERS_ONLY, show_alert=True)
    _, step, raw = (c.data.split(":", 2) + ["", ""])[:3]
    found = find(number(raw, 1))
    if found is None:
        return await c.answer(MISSING, show_alert=True)
    rid, uid, admin, status, closer = found
    audit.note(target=str(uid))
    if status != OPEN:
        await edit(c, outcome_text(uid, admin, closer, status))
        return await c.answer(CLOSED, show_alert=True)
    if step == "ask":
        await edit(c, confirm_text(uid), confirm_markup(rid))
    elif step == "back":
        await edit(c, request_text(uid, admin), request_markup(rid))
    elif step == "yes":
        return await remove(c, rid, uid, admin, actor)
    elif step == "no":
        if not claim(rid, actor, REJECTED):
            return await c.answer(CLOSED, show_alert=True)
        audit.note(action=DECLINED)
        await announce(c.bot, rid, uid, admin, actor, REJECTED)
        return await c.answer("Отклонено")
    await c.answer()
