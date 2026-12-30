import asyncio
import html
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import unquote

from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import BufferedInputFile
from aiohttp import web

from bot import adminapi, audit, autodelete, control, userbot
from bot.avito import search_url
from bot.config import CITY_NAME, REGIONS, settings
from bot.probe import ListingProbe, item_id
from bot.race import PageRace
from bot.scan import RussiaScan

log = logging.getLogger(__name__)
HTML = "HTML"
TEXT_MAX = 4096
CAPTION_MAX = 1024
UPLOAD_MAX = 20 * 1024 * 1024
PHOTO_MAX = 10 * 1024 * 1024
FIELD_MAX = 16 * 1024
PHOTO_TYPES = ("image/jpeg", "image/png", "image/webp")
VIDEO_TYPES = ("video/mp4", "video/quicktime")
URL_MAX = 500
ERROR_LEN = 200
MINUTES_MIN, MINUTES_MAX, MINUTES_DEFAULT = 5, 120, 30
DEFAULT_CITY = "Москва"
CITY = re.compile(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё .-]{0,39}")
TARGETS = {"admins": "админам в личку", "users": "пользователям в личку"}
MAIL_KINDS = ("service",)
MAIL_RATE = 20
KINDS = ("race", "probe", "scan", "compare")
BUSY = {"race": "Эксперимент уже идёт — итог придёт в чат, когда закончится.",
        "probe": "Проверка уже идёт — итог придёт в чат.",
        "scan": "Тест уже идёт — итог придёт в чат, когда закончится.",
        "compare": "Сравнение уже идёт — итог придёт в чат."}


@dataclass
class Run:
    task: asyncio.Task
    by: int
    started: datetime
    ends: datetime | None
    detail: str


runs: dict[str, Run] = {}
mailing: list[asyncio.Task] = []
MAIL_BUSY = "Рассылка уже идёт — дождитесь итога в чате"
MAIL_STARTED = "Рассылка запущена"


def recipients(target: str, uid: int) -> list[int]:
    admins = control.ctx.store.admin_ids(settings.admin_ids)
    if target == "users":
        return sorted(set(userbot.users.reachable_ids()) - admins - {uid})
    return sorted(admins - {uid})


async def groups_view(request: web.Request) -> dict:
    uid = adminapi.uid_of(request)
    return {"owner": control.is_owner(uid), "admins": len(recipients("admins", uid)), "users": len(recipients("users", uid))}


async def groups_status(request: web.Request) -> web.Response:
    return adminapi.reply(await groups_view(request))


def clean_name(name: str) -> str:
    base = re.split(r"[\\/]", unquote(name or ""))[-1]
    base = "".join(ch for ch in base if ch.isprintable()).strip()[:100]
    return base or "file"


async def say_form(request: web.Request) -> tuple[dict, dict | None]:
    if request.content_type != "multipart/form-data":
        data = await adminapi.body(request)
        return {"to": data.get("to"), "text": data.get("text"), "mail": data.get("mail", "service")}, None
    try:
        reader = await request.multipart()
    except Exception as e:
        raise adminapi.Rejected("Неверный запрос") from e
    fields, upload = {}, None
    while part := await reader.next():
        if part.name == "file" and part.filename and upload is None:
            data = await adminapi.read_part(part, UPLOAD_MAX, "Файл больше 20 МБ")
            if data:
                upload = {"name": clean_name(part.filename), "type": (part.headers.get("Content-Type") or "").split(";")[0].lower(),
                          "data": data}
        elif part.name in ("to", "text", "mail"):
            fields[part.name] = (await adminapi.read_part(part, FIELD_MAX, "Слишком длинный текст")).decode("utf-8", "replace")
    return fields, upload


def upload_kind(upload: dict) -> str:
    if upload["type"] in PHOTO_TYPES and len(upload["data"]) <= PHOTO_MAX:
        return "photo"
    return "video" if upload["type"] in VIDEO_TYPES else "document"


async def send_one(bot, chat: int, text: str, upload: dict | None, file_id: str | None) -> str | None:
    if not upload:
        await bot.send_message(chat, text)
        return None
    kind, caption = upload_kind(upload), text or None
    payload = file_id or BufferedInputFile(upload["data"], upload["name"])
    if kind == "photo":
        sent = await bot.send_photo(chat, payload, caption=caption)
        return sent.photo[-1].file_id
    if kind == "video":
        sent = await bot.send_video(chat, payload, caption=caption)
        return sent.video.file_id
    sent = await bot.send_document(chat, payload, caption=caption)
    return sent.document.file_id


async def send_patient(bot, chat: int, text: str, upload: dict | None, file_id: str | None) -> str | None:
    try:
        return await send_one(bot, chat, text, upload, file_id)
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after)
        return await send_one(bot, chat, text, upload, file_id)


def mail_busy() -> bool:
    return any(not task.done() for task in mailing)


async def mail_job(bot, uid: int, chats: list[int], text: str, upload: dict | None, mail: str) -> None:
    failed, file_id, done = [], None, 0
    kind = upload_kind(upload) if upload else "text"
    try:
        for number, chat in enumerate(chats):
            if number:
                await asyncio.sleep(1 / MAIL_RATE)
            done += 1
            try:
                file_id = await send_patient(bot, chat, text, upload, file_id) or file_id
            except Exception as e:
                failed.append(chat)
                log.warning("Сообщение от имени бота в %s не доставлено: %s", chat, e)
    finally:
        delivered = done - len(failed)
        cut = done < len(chats)
        view = f"{delivered} из {len(chats)}{', прервана' if cut else ''}"
        log.info("Владелец %s: рассылка пользователям (служебное, %s): доставлено %s", uid, kind, view)
        audit.record("admin", "Рассылка пользователям завершена", uid, "",
                     {"mail": mail, "kind": kind, "delivered": delivered, "total": len(chats), "failed": len(failed), "cut": cut})
        with suppress(Exception):
            await autodelete.send(bot, uid, f"📢 Рассылка пользователям завершена: доставлено {view}, не доставлено {len(failed)}")


def start_mail(bot, uid: int, chats: list[int], text: str, upload: dict | None, mail: str) -> None:
    mailing[:] = [task for task in mailing if not task.done()]
    mailing.append(control.spawn(mail_job(bot, uid, chats, text, upload, mail)))


async def groups_say(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    adminapi.require_owner(uid)
    data, upload = await say_form(request)
    target, text, mail = data.get("to"), data.get("text"), data.get("mail", "service")
    audit.note(details={"to": target, "text": text, **({"mail": mail} if target == "users" else {}),
                        **({"file": upload["name"]} if upload else {})})
    if not isinstance(target, str) or target not in TARGETS:
        raise adminapi.Rejected("Выберите, кому писать")
    if mail not in MAIL_KINDS:
        raise adminapi.Rejected("Выберите вид рассылки")
    text = text.strip() if isinstance(text, str) else ""
    if upload and len(text) > CAPTION_MAX:
        raise adminapi.Rejected(f"Подпись к файлу — до {CAPTION_MAX} символов")
    if not upload and (not text or len(text) > TEXT_MAX):
        raise adminapi.Rejected(f"Напишите текст — до {TEXT_MAX} символов")
    where, chats = TARGETS[target], recipients(target, uid)
    if not chats:
        raise adminapi.Rejected(f"Некому отправить: список пуст ({where}).")
    bot, failed, file_id = adminapi.bot_of(request), [], None
    if target == "users":
        if mail_busy():
            raise adminapi.Rejected(MAIL_BUSY)
        start_mail(bot, uid, chats, text, upload, mail)
        log.info("Владелец %s в приложении запустил рассылку пользователям (%s): получателей %s", uid, mail, len(chats))
        return adminapi.reply({"to": target, "started": True, "total": len(chats), "mail": mail,
                               "kind": upload_kind(upload) if upload else "text", "result": MAIL_STARTED})
    for chat in chats:
        try:
            file_id = await send_one(bot, chat, text, upload, file_id) or file_id
        except Exception as e:
            failed.append(chat)
            log.warning("Сообщение от имени бота в %s не доставлено: %s", chat, e)
    delivered = len(chats) - len(failed)
    kind = upload_kind(upload) if upload else "text"
    log.info("Владелец %s в приложении написал от имени бота %s (%s): доставлено %s из %s", uid, where, kind, delivered, len(chats))
    return adminapi.reply({"to": target, "delivered": delivered, "total": len(chats), "failed": failed, "kind": kind})


def experiment(kind: str, uid: int) -> dict:
    task, run = getattr(control.ctx, kind), runs.get(kind)
    running = bool(task and not task.done())
    known = running and run is not None and run.task is task
    return {"key": kind, "running": running, "source": ("app" if known else "chat") if running else None,
            "mine": known and run.by == uid, "started_at": adminapi.stamp(run.started) if known else None,
            "ends_at": adminapi.stamp(run.ends) if known else None, "detail": run.detail if known else ""}


def lab_view(uid: int) -> dict:
    return {"experiments": [experiment(kind, uid) for kind in KINDS], "paused": control.ctx.store.get_state("paused") == "1",
            "city": CITY_NAME, "default_city": DEFAULT_CITY,
            "minutes": {"min": MINUTES_MIN, "max": MINUTES_MAX, "default": MINUTES_DEFAULT}}


def ensure_free(kind: str) -> None:
    task = getattr(control.ctx, kind)
    if task and not task.done():
        raise adminapi.Rejected(BUSY[kind])


def minutes_of(data: dict) -> int:
    return adminapi.whole(data.get("minutes", MINUTES_DEFAULT), MINUTES_MIN, MINUTES_MAX, "Минуты")


def escaped(job: Callable[[], Awaitable[str]]) -> Callable[[], Awaitable[str]]:
    async def run() -> str:
        return html.escape(await job())
    return run


async def outcome(job: Callable[[], Awaitable[str]], failure: str, summary: Callable[[], str] | None) -> str:
    try:
        return await job()
    except Exception as e:
        log.exception("%s (запуск из приложения)", failure)
        text = f"⚠️ {failure}: {html.escape(str(e)[:ERROR_LEN])}"
        return f"{text}\n\n{html.escape(summary())}" if summary else text


def launch(request: web.Request, kind: str, job: Callable[[], Awaitable[str]], failure: str, detail: str,
           minutes: int | None, summary: Callable[[], str] | None = None) -> None:
    bot, uid, now = adminapi.bot_of(request), adminapi.uid_of(request), datetime.now()

    async def run() -> None:
        text = await outcome(job, failure, summary)
        try:
            await autodelete.send(bot, uid, text, parse_mode=HTML, disable_web_page_preview=True)
        except Exception as e:
            log.warning("Итог эксперимента %s не ушёл админу %s: %s", kind, uid, e)

    task = asyncio.create_task(run())
    setattr(control.ctx, kind, task)
    runs[kind] = Run(task, uid, now, now + timedelta(minutes=minutes) if minutes else None, detail)
    log.info("Админ %s в приложении: запущен эксперимент %s (%s)", uid, kind, detail)


def started(request: web.Request, notice: str) -> web.Response:
    return adminapi.reply({**lab_view(adminapi.uid_of(request)), "notice": notice})


async def lab_status(request: web.Request) -> web.Response:
    return adminapi.reply(lab_view(adminapi.uid_of(request)))


async def lab_race(request: web.Request) -> web.Response:
    minutes = minutes_of(await adminapi.body(request))
    ensure_free("race")
    race = PageRace(control.ctx.monitor.avito, control.ctx.store, search_url(next(iter(REGIONS))), minutes)
    launch(request, "race", escaped(race.run), "Эксперимент прервался", f"{minutes} мин", minutes)
    return started(request, f"🏁 Запустил эксперимент на {minutes} мин: третья вкладка перезагружает поиск раз в ~5 с, "
                            "бот сравнивает, кто первым видит новые объявления. Итог пришлю в чат.")


async def lab_probe(request: web.Request) -> web.Response:
    raw = (await adminapi.body(request)).get("url")
    ensure_free("probe")
    url = control.avito_url(raw) if isinstance(raw, str) and len(raw) <= URL_MAX else None
    if not url or not item_id(url):
        raise adminapi.Rejected("Пришлите ссылку на объявление: https://www.avito.ru/krasnodar/telefony/..._1234567890")
    probe = ListingProbe(control.ctx.monitor.avito, control.ctx.store, url)
    launch(request, "probe", escaped(probe.run), "Проверка прервалась", f"объявление {probe.id}", probe.minutes, probe.summary)
    return started(request, f"🔬 Слежу за объявлением {probe.id}: раз в 5 с открываю его страницу и смотрю, когда оно "
                            f"появится в выдаче бота (до {probe.minutes} мин). Итог пришлю в чат.")


async def lab_scan(request: web.Request) -> web.Response:
    data = await adminapi.body(request)
    minutes, everyone = minutes_of(data), data.get("all", False)
    if not isinstance(everyone, bool):
        raise adminapi.Rejected("Проверьте, кого искать")
    ensure_free("scan")
    if control.ctx.store.get_state("paused") == "1":
        raise adminapi.Rejected("Поиск на паузе — сначала запустите его, потом тест.")
    scan = RussiaScan(control.ctx.monitor, minutes, private=not everyone)
    sellers = "частников и компаний" if everyone else "частников"
    launch(request, "scan", escaped(scan.run), "Тест прервался", f"{minutes} мин, {sellers}", minutes, scan.summary)
    return started(request, f"🇷🇺 Запустил тест на {minutes} мин: основной поиск стоит, раз в ~3 с смотрю новые объявления "
                            f"{sellers} по всей России. Людям ничего не уходит. Итог пришлю в чат.")


async def lab_compare(request: web.Request) -> web.Response:
    raw = (await adminapi.body(request)).get("city", "")
    city = (raw.strip() or DEFAULT_CITY) if isinstance(raw, str) else None
    if city is None or not CITY.fullmatch(city):
        raise adminapi.Rejected("Город: буквы, пробелы и дефис, до 40 символов")
    ensure_free("compare")
    launch(request, "compare", lambda: control.compare_report(city), "Сравнение прервалось", f"{CITY_NAME} ↔ {city}", None)
    return started(request, f"🏙 Сравниваю цены калькулятора Авито: {CITY_NAME} и {city} — по всем моделям, памяти и "
                            "состояниям из базы, оба города подряд. Это ~400 запросов, около получаса. Итог пришлю в чат.")


ROUTES = [("GET", "/api/admin/groups/status", groups_status),
          ("POST", "/api/admin/groups/say", groups_say),
          ("GET", "/api/admin/lab/status", adminapi.owners(lab_status)),
          ("POST", "/api/admin/lab/race", adminapi.owners(lab_race)),
          ("POST", "/api/admin/lab/probe", adminapi.owners(lab_probe)),
          ("POST", "/api/admin/lab/scan", adminapi.owners(lab_scan)),
          ("POST", "/api/admin/lab/compare", adminapi.owners(lab_compare))]
