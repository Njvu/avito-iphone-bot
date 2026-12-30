import asyncio
import logging
import re
import sqlite3
import time
from collections import OrderedDict, deque
from contextlib import suppress
from datetime import datetime, timedelta

from aiogram.types import BufferedInputFile, InlineKeyboardMarkup
from aiohttp import web

from bot import adminapi, audit, autodelete, control, deadlines, refunds, rights, userbot, yookassa
from bot.adminapi import Rejected
from bot.clean import visible
from bot.monitor import plural
from bot.tickets import DEFAULT_TOPIC, STATUSES, TOPICS, stamp

log = logging.getLogger(__name__)
TEXT_MAX = 2000
PHOTO_MAX = 5 * 1024 * 1024
BODY_MAX = 6 * 1024 * 1024
FIELD_MAX = 16 * 1024
PARTS_MAX = 5
OPEN_MAX = 3
HOUR_MAX = 10
PREVIEW = 300
LIST_PREVIEW = 120
AUDIT_TEXT = 100
MINE_SHOWN = 50
ADMIN_SHOWN = 100
MAX_NUMBER = 10 ** 9
NOTICE_TTL = timedelta(hours=12)
STAFF_NOTICES, STAFF_WINDOW = 20, 60.0
NOTICE_GIVE_UP = timedelta(hours=47)
NOTICE_SWEEP_SEC = 600
DELETE_BATCH = 100
DOWNLOAD_SEC = 30
DOWNLOADS = 3
PHOTO_CACHE_BYTES = 20 * 1024 * 1024
PHOTO_CACHE_SEC = 600
IMAGES = ((b"\xff\xd8\xff", "image/jpeg", "jpg"), (b"\x89PNG\r\n\x1a\n", "image/png", "png"))
USER_PATH = re.compile(r"/api/support(/photo/\d{1,9}|/\d{1,9}/seen)?")
STATUS_TITLES = {"open": "Ждёт ответа", "answered": "Есть ответ", "closed": "Закрыто"}
ROLE_TITLES = {"user": "Пользователь", "admin": "Админ", "owner": "Владелец"}
CLOSED = "Доступ закрыт"
PHOTO_FAILED = "Фото не загрузилось из Telegram, попробуйте позже"
BUSY = "Подождите, отправляем прошлое сообщение"
BAD_REQUEST = "Проверьте запрос"
WROTE_MORE = "Человек дописал в обращение — проверьте переписку"
NOT_STARTED = "Сначала откройте бота и нажмите /start"
sending: set[int] = set()
photo_cache: OrderedDict[str, tuple[float, bytes, str]] = OrderedDict()
photo_jobs: dict[str, asyncio.Future] = {}
limiter: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
staff_sent: deque[float] = deque()
staff_held = [0]
staff_summary: list[asyncio.Task | None] = [None]


def user_path(path: str) -> bool:
    return bool(USER_PATH.fullmatch(path))


def allowed(uid: int) -> bool:
    row = userbot.users.get(uid)
    return bool(row and row["role"] != "blocked")


def readable(uid: int) -> bool:
    row = userbot.users.get(uid)
    return not row or row["role"] != "blocked"


def forgotten_since(uid: int, moment: datetime) -> bool:
    with suppress(sqlite3.Error):
        row = userbot.users.db.execute("SELECT at FROM forgotten WHERE user_id=?", (uid,)).fetchone()
        return bool(row and row[0] and row[0] >= stamp(moment))
    return False


def image_type(data: bytes) -> tuple[str, str] | None:
    return next(((kind, ext) for magic, kind, ext in IMAGES if data.startswith(magic)), None)


def clean_text(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise Rejected("Проверьте текст")
    text = visible(value, True).strip()
    if len(text) > TEXT_MAX:
        raise Rejected(f"Текст — до {TEXT_MAX} символов")
    return text


def number_of(value) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 9:
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < MAX_NUMBER:
        raise Rejected("Неверный номер обращения")
    return value


def topic_of(value) -> str:
    if value in (None, ""):
        return DEFAULT_TOPIC
    if not isinstance(value, str) or value not in TOPICS:
        raise Rejected("Выберите тему обращения")
    return value


def last_of(data: dict, required: bool = False) -> int | None:
    value = data.get("last")
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < MAX_NUMBER:
        raise Rejected(BAD_REQUEST)
    return value


def wait_title(seconds: float) -> str:
    minutes = int(max(seconds, 0) // 60)
    if minutes < 60:
        return f"{minutes} мин" if minutes else "меньше минуты"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} ч {minutes} мин" if minutes else f"{hours} ч"
    days, hours = divmod(hours, 24)
    title = f"{days} {plural(days, 'день', 'дня', 'дней')}"
    return f"{title} {hours} ч" if hours else title


def waited(status: str, since: str | None, now: datetime) -> str:
    return wait_title((now - datetime.fromisoformat(since)).total_seconds()) if status == "open" and since else ""


def staff_role(uid: int) -> str:
    return "owner" if control.is_owner(uid) else "admin"


def person(uid: int | None, names: dict) -> dict | None:
    if uid is None:
        return None
    if uid not in names:
        row = userbot.users.get(uid)
        names[uid] = {"id": uid, "name": (row["name"] if row else "") or "", "username": (row["username"] if row else "") or ""}
    return names[uid]


def who(uid: int) -> str:
    p = person(uid, {})
    handle = f"@{p['username']}, " if p["username"] else ""
    return f"{p['name'] or 'Без имени'} ({handle}{uid})"


def staff_person(uid: int | None, names: dict) -> dict | None:
    result = person(uid, names)
    if result is not None:
        result = {**result, "badges": control.badges(uid)}
    return result


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def app_markup(go: str, title: str) -> InlineKeyboardMarkup | None:
    return userbot.go_markup(go, title)


def keep(chat: int, sent, now: datetime) -> None:
    message_id = getattr(sent, "message_id", None)
    if isinstance(message_id, int):
        userbot.tickets.add_notice(chat, message_id, now)


async def notice(bot, chat: int, text: str, markup, now: datetime, staff: bool = False) -> bool:
    try:
        sent = await bot.send_message(chat, text, reply_markup=markup)
    except Exception as e:
        log.info("Поддержка: сообщение в чат %s не доставлено: %s", chat, e)
        return False
    keep(chat, sent, now)
    if staff:
        autodelete.note(chat, sent, now)
    return True


def staff_turn(moment: float) -> bool:
    while staff_sent and staff_sent[0] <= moment - STAFF_WINDOW:
        staff_sent.popleft()
    if len(staff_sent) >= STAFF_NOTICES:
        return False
    staff_sent.append(moment)
    return True


async def staff_digest(bot) -> None:
    await asyncio.sleep(STAFF_WINDOW)
    count, staff_held[0], staff_summary[0] = staff_held[0], 0, None
    if count:
        text = f"📨 Ещё {count} {plural(count, 'сообщение', 'сообщения', 'сообщений')} в поддержку за минуту — откройте раздел «Поддержка» в админке"
        for admin in sorted(userbot.admins()):
            await notice(bot, admin, text, app_markup("admin-support", "📨 Открыть поддержку"), datetime.now(), True)
        log.warning("Поддержка: за минуту больше %s сообщений, админам ушла одна сводка на %s", STAFF_NOTICES, count)


async def notify_staff(bot, number: int, uid: int, text: str, photo: bool, now: datetime, new: bool) -> int:
    if not staff_turn(time.monotonic()):
        staff_held[0] += 1
        if staff_summary[0] is None:
            staff_summary[0] = asyncio.create_task(staff_digest(bot))
        return 0
    body = "\n".join(x for x in (shorten(text, PREVIEW), "📎 Фото" if photo else "") if x)
    head = f"📨 Новое обращение №{number} от {who(uid)}" if new else f"📨 Обращение №{number}, ещё сообщение от {who(uid)}"
    message, markup = f"{head}: {body}", app_markup(f"admin-support-{number}", "📨 Открыть обращение")
    delivered = 0
    for admin in sorted(userbot.admins() - {uid}):
        delivered += await notice(bot, admin, message, markup, now, True)
    return delivered


async def notify_user(bot, uid: int, number: int, text: str, now: datetime) -> bool:
    return await notice(bot, uid, text, app_markup(f"support-{number}", "💬 Открыть обращение"), now)


async def upload(bot, uid: int, number: int, photo: bytes, now: datetime) -> str:
    _, ext = image_type(photo)
    sent = await bot.send_photo(uid, BufferedInputFile(photo, f"photo.{ext}"), caption=f"📎 Фото к обращению №{number}",
                                disable_notification=True)
    keep(uid, sent, now)
    return sent.photo[-1].file_id


async def write(bot, uid: int, data: dict, photo: bytes | None, ip: str = "", now: datetime | None = None) -> dict:
    now, store = now or datetime.now(), userbot.tickets
    if not allowed(uid):
        raise Rejected(CLOSED)
    text = clean_text(data.get("text"))
    if photo is not None and image_type(photo) is None:
        raise Rejected("Фото — только JPG или PNG")
    if not text and not photo:
        raise Rejected("Напишите сообщение или приложите фото")
    if store.sent_since(uid, now - timedelta(hours=1)) >= HOUR_MAX:
        raise Rejected(f"Не больше {HOUR_MAX} сообщений в час — напишите чуть позже")
    topic = topic_of(data.get("topic"))
    number = number_of(data.get("ticket_id"))
    ticket = store.ticket(number) if number else None
    if number and (not ticket or ticket["user_id"] != uid):
        adminapi.not_found()
    if ticket and ticket["status"] == "closed":
        ticket = None
    if ticket is None and not userbot.users.started(uid):
        raise Rejected(NOT_STARTED)
    if ticket is None and store.open_count(uid) >= OPEN_MAX:
        raise Rejected(f"У вас уже {OPEN_MAX} обращения ждут ответа — допишите в одно из них")
    new = ticket is None
    number = store.create(uid, now, topic) if new else ticket["id"]
    file_id = None
    if photo:
        try:
            file_id = await upload(bot, uid, number, photo, now)
        except Exception as e:
            log.warning("Поддержка: фото к обращению №%s от %s не загрузилось: %s", number, uid, e)
            if new:
                store.drop(number, uid)
            raise Rejected("Не получилось загрузить фото — попробуйте ещё раз или другое фото") from e
        if not allowed(uid) or forgotten_since(uid, now):
            store.drop(number, uid)
            raise Rejected(CLOSED)
        current = store.ticket(number)
        if not current or current["user_id"] != uid or current["status"] == "closed":
            number, new = store.create(uid, now, topic), True
    if store.add(number, uid, "user", text, file_id, now, uid) is None:
        raise Rejected(CLOSED)
    summary = " ".join(x for x in (text, "📎 фото" if file_id else "") if x)
    audit.record("support", f"{'Новое обращение' if new else 'Сообщение в обращение'} №{number}", uid, "",
                 {"via": "app", "text": audit.clip(summary, AUDIT_TEXT)}, ip, now=now)
    log.info("Поддержка: %s №%s от %s%s", "новое обращение" if new else "сообщение в обращение", number, uid, " с фото" if file_id else "")
    if new and topic == "delete":
        from bot import erasures
        await erasures.submit(bot, uid, erasures.TICKET, now, number)
    await notify_staff(bot, number, uid, text, bool(file_id), now, new)
    return {"ticket_id": number, "new": new}


async def answer(bot, actor: int, number: int, raw, now: datetime | None = None, last: int | None = None) -> dict:
    now, store = now or datetime.now(), userbot.tickets
    ticket = store.ticket(number)
    if not ticket:
        adminapi.not_found()
    text = clean_text(raw)
    if not text:
        raise Rejected("Напишите ответ")
    if ticket["status"] == "closed":
        raise Rejected("Обращение закрыто — человек может написать новое")
    newer = store.newer_from_user(number, last) if last else 0
    if store.add(number, actor, staff_role(actor), text, None, now) is None:
        adminapi.not_found()
    audit.note(kind="support", action=f"Ответ на обращение №{number}", target=str(ticket["user_id"]),
               details={"ticket": number, "text": audit.clip(text, AUDIT_TEXT)})
    delivered = await notify_user(bot, ticket["user_id"], number, f"💬 Ответ поддержки по обращению №{number}: {text}", now)
    log.info("Поддержка: %s ответил на обращение №%s, доставлено: %s", actor, number, delivered)
    result = "Ответ отправлен" if delivered else "Ответ сохранён, но в чат не доставлен: человек мог остановить бота"
    if newer:
        result += ". Пока вы писали, человек дописал — проверьте переписку"
    return {"result": result, "delivered": delivered, "ticket": admin_ticket(number, now, actor)}


async def close(bot, actor: int, number: int, now: datetime | None = None, last: int | None = None) -> dict:
    now, store = now or datetime.now(), userbot.tickets
    ticket = store.ticket(number)
    if not ticket:
        adminapi.not_found()
    if ticket["status"] == "closed":
        raise Rejected("Обращение уже закрыто")
    if last and store.newer_from_user(number, last):
        raise Rejected(WROTE_MORE)
    if not store.close(number, actor, now):
        raise Rejected("Обращение уже закрыто")
    audit.note(kind="support", action=f"Закрыть обращение №{number}", target=str(ticket["user_id"]), details={"ticket": number})
    delivered = await notify_user(bot, ticket["user_id"], number,
                                  f"✅ Обращение №{number} закрыто. Если вопрос остался — напишите в поддержку, откроется новое обращение.", now)
    log.info("Поддержка: %s закрыл обращение №%s", actor, number)
    return {"result": "Обращение закрыто", "delivered": delivered, "ticket": admin_ticket(number, now, actor)}


def remove(number: int) -> dict:
    photos = userbot.tickets.remove(number)
    if photos is None:
        adminapi.not_found()
    for file_id in photos:
        photo_cache.pop(file_id, None)
    log.info("Поддержка: обращение №%s удалено", number)
    return {"result": "Обращение удалено"}


def mine(uid: int) -> dict:
    store, items = userbot.tickets, []
    for t in store.mine(uid, MINE_SHOWN):
        messages = [{"id": m["id"], "mine": m["role"] == "user", "author": "Вы" if m["role"] == "user" else "Поддержка",
                     "text": m["text"] or "", "photo": f"/api/support/photo/{m['id']}" if m["photo_file_id"] else None,
                     "at": m["created_at"]} for m in store.messages(t["id"])]
        items.append({"id": t["id"], "topic": t["topic"] or DEFAULT_TOPIC, "topic_title": TOPICS.get(t["topic"], TOPICS[DEFAULT_TOPIC]),
                      "status": t["status"], "status_title": STATUS_TITLES[t["status"]], "created_at": t["created_at"],
                      "updated_at": t["updated_at"], "closed_at": t["closed_at"], "unread": bool(t["unread"]), "messages": messages})
    return {"items": items, "staff": uid in userbot.admins(), "topics": [{"key": k, "title": v} for k, v in TOPICS.items()],
            "limits": {"text": TEXT_MAX, "photo_mb": PHOTO_MAX // 2 ** 20, "open": OPEN_MAX, "hour": HOUR_MAX}}


def admin_list(status: str, now: datetime | None = None) -> dict:
    if status and status not in STATUSES:
        raise Rejected("Неверный фильтр: статус")
    now, store, names = now or datetime.now(), userbot.tickets, {}
    items = [{"id": t["id"], "topic": t["topic"] or DEFAULT_TOPIC, "topic_title": TOPICS.get(t["topic"], TOPICS[DEFAULT_TOPIC]),
              "deadline": deadline_of(t, now), "status": t["status"], "status_title": STATUS_TITLES[t["status"]], "user": person(t["user_id"], names),
              "created_at": t["created_at"], "updated_at": t["updated_at"], "messages": t["messages"], "photos": t["photos"],
              "wait": waited(t["status"], t["waiting_since"], now),
              "last_role": t["last_role"], "preview": shorten(t["last_text"] or "", LIST_PREVIEW) or ("📎 Фото" if t["last_photo"] else "")}
             for t in store.listing(status, ADMIN_SHOWN)]
    return {"status": status, "counts": store.counts(), "items": items}


def deadline_of(t: dict, now: datetime) -> dict | None:
    return deadlines.view(t["created_at"], now) if t["topic"] in deadlines.TOPICS and t["status"] != "closed" else None


def refund_view(t: dict, viewer: int | None, now: datetime) -> dict | None:
    if t["topic"] != "refund" or not rights.developer(viewer) and not rights.finance(viewer):
        return None
    billing = userbot.billing
    done = billing.refund_for_ticket(t["id"])
    if done:
        return {"done": {"amount": done["amount"], "at": done["at"], "actor": person(done["actor"], {})}, "can": False}
    return {**refunds.view(billing, t["user_id"], asked_at(t, now), now), "can": rights.developer(viewer) and t["status"] != "closed"}


def asked_at(t: dict, now: datetime) -> datetime:
    try:
        return min(datetime.fromisoformat(userbot.tickets.asked_at(t["id"]) or t["created_at"]), now)
    except (TypeError, ValueError):
        return now


def admin_ticket(number: int, now: datetime | None = None, viewer: int | None = None) -> dict | None:
    now, store, names = now or datetime.now(), userbot.tickets, {}
    t = store.ticket(number)
    if not t:
        return None
    row = userbot.users.get(t["user_id"])
    user = {**person(t["user_id"], names), "status_title": adminapi.person_status(row, now)[1] if row else ""}
    messages = [{"id": m["id"], "role": m["role"], "role_title": ROLE_TITLES.get(m["role"], m["role"]),
                 "author": staff_person(m["author_id"], names) if m["role"] in ("admin", "owner") else person(m["author_id"], names),
                 "text": m["text"] or "", "photo": f"/api/admin/support/photo/{m['id']}" if m["photo_file_id"] else None,
                 "at": m["created_at"]} for m in store.messages(number)]
    return {"id": t["id"], "topic": t["topic"] or DEFAULT_TOPIC, "topic_title": TOPICS.get(t["topic"], TOPICS[DEFAULT_TOPIC]),
            "refund": refund_view(t, viewer, now), "deadline": deadline_of(t, now), "status": t["status"], "status_title": STATUS_TITLES[t["status"]], "user": user,
            "created_at": t["created_at"],
            "updated_at": t["updated_at"], "closed_at": t["closed_at"], "closed_by": person(t["closed_by"], names),
            "wait": waited(t["status"], store.waiting_since(number), now), "messages": messages}


def failure(e: Exception) -> str:
    status = getattr(e, "status", None)
    return f"{type(e).__name__}, статус {status}" if isinstance(status, int) else type(e).__name__


async def fetch_photo(bot, file_id: str) -> tuple[bytes, str] | None:
    try:
        file = await bot.get_file(file_id)
        if not file.file_path or (file.file_size or 0) > PHOTO_MAX:
            log.warning("Поддержка: фото %s не подходит: %s байт", file_id[:16], file.file_size)
            return None
        data = (await bot.download_file(file.file_path, timeout=DOWNLOAD_SEC)).getvalue()
    except Exception as e:
        log.warning("Поддержка: фото не скачалось из Telegram: %s", failure(e))
        return None
    kind = image_type(data)
    if len(data) > PHOTO_MAX or not kind:
        log.warning("Поддержка: из Telegram пришло не фото или слишком большое: %s байт", len(data))
        return None
    return data, kind[0]


def gate() -> asyncio.Semaphore:
    global limiter
    loop = asyncio.get_running_loop()
    if limiter is None or limiter[0] is not loop:
        limiter = (loop, asyncio.Semaphore(DOWNLOADS))
    return limiter[1]


def cached(file_id: str, moment: float) -> tuple[bytes, str] | None:
    hit = photo_cache.get(file_id)
    if not hit or hit[0] <= moment:
        photo_cache.pop(file_id, None)
        return None
    photo_cache.move_to_end(file_id)
    return hit[1], hit[2]


def keep_photo(file_id: str, found: tuple[bytes, str], moment: float) -> None:
    photo_cache[file_id] = (moment + PHOTO_CACHE_SEC, *found)
    while sum(len(data) for _, data, _ in photo_cache.values()) > PHOTO_CACHE_BYTES:
        photo_cache.popitem(last=False)


async def download(bot, file_id: str) -> tuple[bytes, str] | None:
    async with gate():
        found = await fetch_photo(bot, file_id)
    if found:
        keep_photo(file_id, found, time.monotonic())
    return found


async def photo_of(bot, file_id: str) -> tuple[bytes, str] | None:
    if hit := cached(file_id, time.monotonic()):
        return hit
    job = photo_jobs.get(file_id)
    if job is None:
        job = photo_jobs[file_id] = asyncio.ensure_future(download(bot, file_id))
        job.add_done_callback(lambda _: photo_jobs.pop(file_id, None))
    return await asyncio.shield(job)


async def stream_photo(request: web.Request, message: dict | None) -> web.Response:
    if not message or not message["photo_file_id"]:
        adminapi.not_found()
    found = await photo_of(adminapi.bot_of(request), message["photo_file_id"])
    if not found:
        return web.json_response({"error": PHOTO_FAILED}, status=502)
    data, kind = found
    return web.Response(body=data, content_type=kind, headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"})


async def user_form(request: web.Request) -> tuple[dict, bytes | None]:
    if request.content_type != "multipart/form-data":
        return await adminapi.body(request), None
    if (request.content_length or 0) > BODY_MAX:
        raise Rejected(f"Фото больше {PHOTO_MAX // 2 ** 20} МБ")
    try:
        reader = await request.multipart()
    except Exception as e:
        raise Rejected("Неверный запрос") from e
    fields, photo, parts = {}, None, 0
    while part := await reader.next():
        parts += 1
        name = getattr(part, "name", None)
        if parts > PARTS_MAX:
            raise Rejected("Неверный запрос")
        if name == "photo" and photo is None:
            photo = await adminapi.read_part(part, PHOTO_MAX, f"Фото больше {PHOTO_MAX // 2 ** 20} МБ") or None
        elif name in ("text", "ticket_id", "topic") and name not in fields:
            fields[name] = (await adminapi.read_part(part, FIELD_MAX, "Слишком длинный текст")).decode("utf-8", "replace")
    return fields, photo


def refused() -> web.Response:
    return web.json_response({"error": CLOSED}, status=403)


async def my_tickets(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    return adminapi.reply(mine(uid)) if readable(uid) else refused()


async def send(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    if not allowed(uid):
        return refused()
    if uid in sending:
        raise Rejected(BUSY)
    sending.add(uid)
    try:
        data, photo = await user_form(request)
        result = await write(adminapi.bot_of(request), uid, data, photo, audit.client_ip(request))
    finally:
        sending.discard(uid)
    return adminapi.reply({**result, **mine(uid)})


async def close_mine(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    if uid not in userbot.admins():
        raise Rejected("Обращение закроет поддержка после ответа")
    number = number_of(request.match_info.get("id"))
    ticket = userbot.tickets.ticket(number) if number else None
    if not ticket or ticket["user_id"] != uid:
        adminapi.not_found()
    now = datetime.now()
    if not userbot.tickets.close(number, uid, now):
        raise Rejected("Обращение уже закрыто")
    audit.record("support", f"Закрыть своё обращение №{number}", uid, "", {"via": "app", "ticket": number}, audit.client_ip(request), now=now)
    log.info("Поддержка: %s закрыл своё обращение №%s", uid, number)
    return adminapi.reply({"result": "Обращение закрыто", **mine(uid)})


async def seen_mine(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    if not allowed(uid):
        return refused()
    number = number_of(request.match_info.get("id"))
    last = last_of(await adminapi.body(request), required=True)
    if not userbot.tickets.seen(number, uid, last):
        adminapi.not_found()
    return adminapi.reply({"unread": userbot.tickets.unread(uid)})


async def my_photo(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    if not allowed(uid):
        return refused()
    message = userbot.tickets.message(int(request.match_info["id"]))
    return await stream_photo(request, message if message and message["user_id"] == uid else None)


async def sweep(bot, now: datetime | None = None) -> int:
    now, store = now or datetime.now(), userbot.tickets
    due, chats = store.due_notices(now - NOTICE_TTL), {}
    for chat, message_id, sent_at in due:
        chats.setdefault(chat, []).append((message_id, sent_at))
    gone, give_up = [], (now - NOTICE_GIVE_UP).isoformat(timespec="seconds")
    for chat, items in chats.items():
        for i in range(0, len(items), DELETE_BATCH):
            batch = items[i:i + DELETE_BATCH]
            try:
                await bot.delete_messages(chat, [message_id for message_id, _ in batch])
                gone += [(chat, message_id) for message_id, _ in batch]
            except Exception as e:
                log.info("Поддержка: сообщения в чате %s не удалились: %s", chat, e)
                gone += [(chat, message_id) for message_id, sent_at in batch if sent_at <= give_up]
    store.drop_notices(gone)
    return len(gone)


async def refund(bot, actor: int, number: int, now: datetime | None = None, api: bool = False) -> dict:
    now, store = now or datetime.now(), userbot.tickets
    if not rights.developer(actor):
        raise adminapi.Denied(refunds.DEVELOPER_ONLY)
    ticket = store.ticket(number)
    if not ticket:
        adminapi.not_found()
    if ticket["topic"] != "refund":
        raise Rejected("Это обращение не про возврат")
    uid = ticket["user_id"]
    if userbot.billing.refund_for_ticket(number):
        raise Rejected("Возврат по этому обращению уже оформлен")
    if ticket["status"] == "closed":
        raise Rejected("Обращение закрыто — возврат по нему не оформить, человек может написать снова")
    asked = asked_at(ticket, now)
    items = refunds.calculate(userbot.billing, uid, asked, now)
    if not items:
        raise Rejected(refunds.NOTHING)
    sent = 0
    if api:
        try:
            sent = await yookassa.refund_parts(items, number, actor, now)
        except yookassa.Problem as e:
            raise Rejected(str(e)) from None
    amount = refunds.make(userbot.billing, uid, actor, now, number, asked)
    if not amount:
        raise Rejected(refunds.NOTHING)
    store.close(number, actor, now)
    audit.note(kind="support", action=f"Возврат оформлен по обращению №{number}", target=str(uid),
               details={"ticket": number, "amount": amount, "yookassa": sent, "api": api})
    log.info("Поддержка: %s оформил возврат %s ₽ по обращению №%s (через ЮKassa %s ₽)", actor, amount, number, sent)
    delivered = await refund_notice(bot, uid, amount)
    rest = amount - sent
    note = (f". Через ЮKassa отправлено {sent} ₽" if sent else "") + (f". Вручную вернуть ещё {rest} ₽" if sent and rest > 0 else "")
    return {"result": f"Возврат {amount} ₽ записан, подписка закрыта{note}", "delivered": delivered, "ticket": admin_ticket(number, now, actor)}


async def refund_notice(bot, uid: int, amount: int) -> bool:
    try:
        await userbot.send_cover(bot, uid, "paid", refunds.DONE_TEXT.format(amount=amount))
    except Exception as e:
        log.info("Поддержка: сообщение о возврате не дошло до %s: %s", uid, e)
        return False
    return True


async def notices_loop(bot) -> None:
    while True:
        await sweep(bot)
        with suppress(Exception):
            from bot import erasures
            await erasures.remind(bot)
        await asyncio.sleep(NOTICE_SWEEP_SEC)
