import asyncio
import logging
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

log = logging.getLogger(__name__)
CHOICES = {0: "Выкл", 1: "1 ч", 6: "6 ч", 24: "24 ч"}
TITLE = "Автоудаление служебных сообщений"
HINT = "Технические уведомления и сообщения поддержки в вашем чате с ботом"
PREFIX = "ad:"
KEEP_HOURS = 47
SWEEP_SEC = 180
BATCH = 100
SCHEMA = """
CREATE TABLE IF NOT EXISTS autodelete (user_id INTEGER PRIMARY KEY, hours INTEGER);
CREATE TABLE IF NOT EXISTS autodelete_messages (user_id INTEGER, message_id INTEGER, sent_at TEXT, PRIMARY KEY(user_id, message_id));
CREATE INDEX IF NOT EXISTS ix_autodelete_sent ON autodelete_messages(sent_at);
"""
db: sqlite3.Connection | None = None
admins: Callable[[], set[int]] = lambda: set()


def setup(connection: sqlite3.Connection, admin_ids: Callable[[], set[int]]) -> None:
    global db, admins
    db, admins = connection, admin_ids
    db.executescript(SCHEMA)
    db.commit()


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def hours_of(uid: int) -> int:
    if db is None:
        return 0
    row = db.execute("SELECT hours FROM autodelete WHERE user_id=?", (uid,)).fetchone()
    return row[0] if row and row[0] in CHOICES else 0


def set_hours(uid: int, hours: int) -> None:
    if hours not in CHOICES:
        raise ValueError(hours)
    with db:
        if hours:
            db.execute("INSERT OR REPLACE INTO autodelete VALUES(?,?)", (uid, hours))
        else:
            db.execute("DELETE FROM autodelete WHERE user_id=?", (uid,))
            db.execute("DELETE FROM autodelete_messages WHERE user_id=?", (uid,))
    log.info("Автоудаление служебных сообщений у %s: %s", uid, CHOICES[hours])


def result(hours: int) -> str:
    return f"Служебные сообщения удалятся через {CHOICES[hours]}" if hours else f"{TITLE} выключено"


def ids_of(sent) -> list[int]:
    items = sent if isinstance(sent, (list, tuple)) else [sent]
    found = (getattr(item, "message_id", item) for item in items)
    return [i for i in found if isinstance(i, int) and not isinstance(i, bool)]


def note(uid: int, sent, now: datetime | None = None) -> int:
    ids = ids_of(sent)
    if not ids or db is None:
        return 0
    try:
        if uid not in admins() or not hours_of(uid):
            return 0
        moment = stamp(now or datetime.now())
        with db:
            db.executemany("INSERT OR REPLACE INTO autodelete_messages VALUES(?,?,?)", [(uid, i, moment) for i in ids])
    except sqlite3.Error as e:
        log.warning("Не удалось запомнить служебное сообщение %s для автоудаления: %s", uid, e)
        return 0
    return len(ids)


async def send(bot, uid: int, text: str, **kwargs):
    sent = await bot.send_message(uid, text, **kwargs)
    note(uid, sent)
    return sent


def due(now: datetime) -> dict[int, list[int]]:
    found = {}
    for uid, hours in db.execute("SELECT user_id, hours FROM autodelete WHERE hours>0").fetchall():
        ids = [r[0] for r in db.execute("SELECT message_id FROM autodelete_messages WHERE user_id=? AND sent_at<=? ORDER BY message_id",
                                        (uid, stamp(now - timedelta(hours=hours))))]
        if ids:
            found[uid] = ids
    return found


def drop(uid: int, ids: list[int]) -> None:
    with db:
        db.executemany("DELETE FROM autodelete_messages WHERE user_id=? AND message_id=?", [(uid, i) for i in ids])


def prune(now: datetime) -> int:
    with db:
        return db.execute("DELETE FROM autodelete_messages WHERE sent_at<? OR user_id NOT IN (SELECT user_id FROM autodelete WHERE hours>0)",
                          (stamp(now - timedelta(hours=KEEP_HOURS)),)).rowcount


async def sweep(bot, now: datetime | None = None, gone: Callable[[list[tuple[int, int]]], None] | None = None) -> int:
    if db is None:
        return 0
    now = now or datetime.now()
    prune(now)
    removed = 0
    for uid, ids in due(now).items():
        for i in range(0, len(ids), BATCH):
            batch = ids[i:i + BATCH]
            try:
                await bot.delete_messages(uid, batch)
            except TelegramRetryAfter as e:
                log.info("Автоудаление служебных сообщений: Telegram просит подождать %s с", e.retry_after)
                return removed
            except (TelegramBadRequest, TelegramForbiddenError) as e:
                log.info("Служебные сообщения у %s уже не удалить: %s", uid, e)
            except Exception as e:
                log.warning("Служебные сообщения у %s не удалились, попробую позже: %s", uid, e)
                continue
            drop(uid, batch)
            if gone:
                gone([(uid, message_id) for message_id in batch])
            removed += len(batch)
    return removed


async def loop(bot, gone: Callable[[list[tuple[int, int]]], None] | None = None) -> None:
    while True:
        await sweep(bot, gone=gone)
        await asyncio.sleep(SWEEP_SEC)


def text(uid: int) -> str:
    hours = hours_of(uid)
    return f"🧹 {TITLE}: {'через ' + CHOICES[hours] if hours else 'выключено'}.\n{HINT}."


def markup(uid: int) -> InlineKeyboardMarkup:
    current = hours_of(uid)
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=("✅ " if hours == current else "") + title,
                                                                       callback_data=f"{PREFIX}{hours}")
                                                  for hours, title in CHOICES.items()]])
