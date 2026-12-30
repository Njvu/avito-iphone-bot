import asyncio
import base64
import logging
import re
from collections import Counter
from collections.abc import Coroutine
from datetime import datetime

from aiogram.exceptions import TelegramAPIError
from aiogram.types import FSInputFile
from aiohttp import web

from bot import adminapi, autodelete, control, rights
from bot.adminapi import Denied, Rejected, owners, reply
from bot.avito import search_url
from bot.captcha import NEW_IMAGE
from bot.config import REGIONS
from bot.monitor import BROWSER_PAUSE_KEY, Monitor

log = logging.getLogger(__name__)
BASE = "/api/admin/ops"
LOG_LINES, LOG_MAX = 30, 200
ERROR_MINUTES, ERROR_MAX = 60, 7 * 24 * 60
ERROR_KINDS, ERROR_LAST = 10, 15
ROTATE_WAIT_SEC = 120
SHOW_WAIT_SEC = 45
CAPTCHA_WAIT_SEC = 30
NUMBER = re.compile(r"[0-9]{1,6}")
CAPTCHA_TEXT = re.compile(r"[0-9A-Za-zА-Яа-яЁё]{1,20}")
ANNOUNCE = {minutes for minutes, _ in control.MAINTENANCE_TIMES} | {0, -1}
SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"))
RESTART_TEXT = "♻️ Перезапускаю бота — вернусь через ~30 с."
background: set[asyncio.Task] = set()
rotation_chats: set[int] = set()


def reason(error: BaseException) -> str:
    return (str(error) or type(error).__name__)[:200]


def data_url(image: bytes) -> str:
    mime = next((kind for head, kind in SIGNATURES if image.startswith(head)), None)
    if not mime:
        raise Rejected("Браузер вернул не картинку")
    return f"data:{mime};base64,{base64.b64encode(image).decode()}"


def query_number(request: web.Request, name: str, default: int, high: int, title: str) -> int:
    raw = request.query.get(name, "")
    if not raw:
        return default
    if not NUMBER.fullmatch(raw) or not 1 <= int(raw) <= high:
        raise Rejected(f"{title}: от 1 до {high}")
    return int(raw)


def spawn(job: Coroutine) -> None:
    task = asyncio.create_task(job)
    background.add(task)
    task.add_done_callback(background.discard)


def browser_until(now: datetime) -> str | None:
    until = float(control.ctx.store.get_state(BROWSER_PAUSE_KEY) or 0)
    return adminapi.stamp(datetime.fromtimestamp(until)) if until > now.timestamp() else None


def live_place(uid: int) -> dict | None:
    target = control.live_target()
    if not target:
        return None
    chat, message, thread = target
    return {"chat": chat, "message": message, "thread": thread, "mine": chat == uid, "group": chat < 0}


def health() -> dict | None:
    hook = adminapi.hooks.get("health")
    if not hook:
        return None
    key, title = hook()
    return {"key": key, "title": title}


def snapshot(uid: int) -> dict:
    store, monitor, now, owner = control.ctx.store, control.ctx.monitor, datetime.now(), control.is_owner(uid)
    audience = control.maintenance_audience()
    return {"status": adminapi.hooks["status"](), "speed": control.speed_text(), "health": health(),
            "paused": store.get_state("paused") == "1", "maintenance": bool(audience),
            "maintenance_all": audience == control.MAINTENANCE_ALL,
            "browser_until": browser_until(now), "captcha_wait": bool(monitor.status.get("captcha_wait")),
            "remote": monitor.remote is not None, "live": live_place(uid), "uid": uid, "owner": owner, "finance": rights.finance(uid),
            "debug": control.debug_help(owner, rights.finance(uid)),
            "announce": [{"minutes": minutes, "title": title} for minutes, title in control.MAINTENANCE_TIMES],
            "at": adminapi.stamp(now)}


async def status(request: web.Request) -> web.Response:
    return reply(snapshot(adminapi.uid_of(request)))


async def log_tail(request: web.Request) -> web.Response:
    count = query_number(request, "lines", LOG_LINES, LOG_MAX, "Строк")
    lines = await asyncio.to_thread(control.tail_lines, count, owner=rights.finance(adminapi.uid_of(request)))
    return reply({"count": count, "lines": [control.short(line) for line in lines]})


async def errors(request: web.Request) -> web.Response:
    minutes = query_number(request, "minutes", ERROR_MINUTES, ERROR_MAX, "Минут")
    lines, start, partial = await asyncio.to_thread(control.problems, minutes, rights.finance(adminapi.uid_of(request)))
    kinds = Counter(re.sub(r"\d+", "#", control.short(line)[9:70]) for line in lines)
    return reply({"minutes": minutes, "count": len(lines),
                  "kinds": [{"text": text, "count": count} for text, count in kinds.most_common(ERROR_KINDS)],
                  "lines": [control.short(line) for line in lines[-ERROR_LAST:]], "from": adminapi.stamp(start),
                  "partial": partial})


async def log_file(request: web.Request) -> web.Response:
    if not control.LOG.exists():
        raise Rejected("Файла лога пока нет")
    uid = adminapi.uid_of(request)
    try:
        await adminapi.bot_of(request).send_document(uid, FSInputFile(control.LOG, filename="bot.log"))
    except TelegramAPIError as e:
        raise Rejected(f"Не удалось отправить файл: {reason(e)}") from e
    log.info("Админ %s в приложении: файл лога в чат", uid)
    return reply()


async def ip(request: web.Request) -> web.Response:
    rows = await control.ip_report()
    return reply({key: value for key, value in rows[0].items() if key != "n"} | ({"lanes": rows} if len(rows) > 1 else {}))


async def rotation_text(wanted: asyncio.Future) -> str:
    try:
        rotated = await asyncio.wait_for(asyncio.shield(wanted), ROTATE_WAIT_SEC)
    except TimeoutError:
        return "⏳ Смена IP ещё не выполнена — бот занят (блок/пауза). Статус: /status"
    except Exception as e:
        return f"⚠️ Сменить IP не удалось: {reason(e)}"
    return "✅ IP сменён." if rotated else "⚠️ Сменить IP не удалось (или прокси без смены по ссылке)."


async def report_rotation(bot, wanted: asyncio.Future) -> None:
    try:
        text = await rotation_text(wanted)
    finally:
        chats = sorted(rotation_chats)
        rotation_chats.clear()
    for chat in chats:
        try:
            await autodelete.send(bot, chat, text)
        except Exception as e:
            log.warning("Итог смены IP не ушёл админу %s: %s", chat, e)


async def rotate(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    started = not rotation_chats
    if started:
        spawn(report_rotation(adminapi.bot_of(request), control.ctx.monitor.request_rotation()))
    rotation_chats.add(uid)
    log.info("Админ %s в приложении: смена IP%s", uid, "" if started else " (уже идёт)")
    return reply({"started": started})


async def restart(request: web.Request) -> web.Response:
    control.schedule_restart(adminapi.uid_of(request))
    return reply({"message": RESTART_TEXT})


async def pause(request: web.Request) -> web.Response:
    uid, data = adminapi.uid_of(request), await adminapi.body(request)
    minutes, everyone = data.get("minutes"), data.get("everyone", False)
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes not in ANNOUNCE:
        raise Rejected("Выберите, сколько примерно займут работы")
    if not isinstance(everyone, bool):
        raise Rejected("«Всем пользователям»: да или нет")
    if everyone and not control.is_owner(uid):
        raise Denied("Рассылать всем пользователям могут только владельцы")
    store = control.ctx.store
    was_paused = store.get_state("paused") == "1"
    store.set_state("paused", "1")
    store.set_state(BROWSER_PAUSE_KEY, "")
    if minutes < 0:
        message = "🔕 Пауза без объявления."
    elif was_paused and control.maintenance_audience():
        message = "📢 О технических работах уже сообщено, повторно не рассылаю."
    else:
        message = await control.announce_maintenance(adminapi.bot_of(request), minutes, uid, everyone)
    log.info("Админ %s в приложении: пауза, объявление %s%s", uid, minutes, ", всем пользователям" if everyone else "")
    return reply({**snapshot(uid), "message": message})


async def resume(request: web.Request) -> web.Response:
    uid, store = adminapi.uid_of(request), control.ctx.store
    store.set_state("paused", "0")
    store.set_state(BROWSER_PAUSE_KEY, "")
    control.close_browser()
    message = "▶️ Мониторинг запущен."
    if note := await control.announce_resumed(adminapi.bot_of(request), uid):
        message += f" {note}"
    log.info("Админ %s в приложении: поиск запущен", uid)
    return reply({**snapshot(uid), "message": message})


async def browser(request: web.Request) -> web.Response:
    uid, store, monitor = adminapi.uid_of(request), control.ctx.store, control.ctx.monitor
    remote = monitor.remote
    if not remote:
        raise Rejected("Страница браузера выключена: REMOTE_ENABLED=false или занят REMOTE_PORT.")
    store.set_state("paused", "1")
    try:
        await asyncio.wait_for(monitor.avito.show(search_url(next(iter(REGIONS)))), SHOW_WAIT_SEC)
    except Exception as e:
        log.info("Браузер из приложения: не удалось открыть Авито: %s", e)
    urls = remote.open()
    store.set_state(BROWSER_PAUSE_KEY, str(remote.expires))
    log.info("Админ %s в приложении: открыл браузер бота", uid)
    return reply({**snapshot(uid), "browser": {"urls": urls, "hint": control.browser_hint(urls, remote.port)}})


async def captcha_kind(monitor: Monitor) -> str | None:
    try:
        return await asyncio.wait_for(monitor.avito.captcha_kind(), CAPTCHA_WAIT_SEC)
    except Exception as e:
        raise Rejected(f"Браузер бота не ответил: {reason(e)}") from e


async def text_captcha() -> Monitor:
    monitor = control.ctx.monitor
    if not monitor.status.get("captcha_wait"):
        raise Rejected("Капчу сейчас не ждём — её уже решили или время вышло")
    if await captcha_kind(monitor) != "text":
        raise Rejected("Эту капчу решают в браузере бота — нажмите «Решить капчу»")
    return monitor


async def captcha(request: web.Request) -> web.Response:
    monitor = control.ctx.monitor
    if not monitor.status.get("captcha_wait"):
        return reply({"waiting": False})
    kind = await captcha_kind(monitor)
    shoot = monitor.avito.captcha_image if kind == "text" else monitor.avito.page_screenshot
    try:
        shot = await asyncio.wait_for(shoot(), CAPTCHA_WAIT_SEC)
    except Exception as e:
        raise Rejected(f"Не удалось показать капчу: {reason(e)}") from e
    remote = getattr(monitor, "remote", None)
    links = [u for u in (remote.links() if remote else []) if u.startswith("https://")]
    return reply({"waiting": True, "kind": kind, "image": data_url(shot), "links": links})


async def captcha_answer(request: web.Request) -> web.Response:
    text = (await adminapi.body(request)).get("text")
    if not isinstance(text, str) or not CAPTCHA_TEXT.fullmatch(text.strip()):
        raise Rejected("Введите символы с картинки: буквы и цифры")
    monitor = await text_captcha()
    monitor.captcha.answer(text.strip())
    log.info("Админ %s в приложении: ответ на капчу", adminapi.uid_of(request))
    return reply({"message": "⏳ Ввожу символы на Авито… Итог придёт в чат."})


async def captcha_new(request: web.Request) -> web.Response:
    monitor = await text_captcha()
    monitor.captcha.answer(NEW_IMAGE)
    return reply({"message": "Запрашиваю другую картинку…"})


async def live_off(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    control.ctx.store.set_state(control.LIVE_KEY, "")
    log.info("Админ %s в приложении: живой статус выключен", uid)
    return reply({**snapshot(uid), "message": "⏹ Живой статус больше не обновляется."})


async def live_here(request: web.Request) -> web.Response:
    uid, bot = adminapi.uid_of(request), adminapi.bot_of(request)
    try:
        sent = await bot.send_message(uid, control.live_text(control.live_interval(uid)), parse_mode=control.HTML,
                                      disable_web_page_preview=True)
    except TelegramAPIError as e:
        raise Rejected(f"Не удалось написать вам в личку: {reason(e)}") from e
    control.ctx.store.set_state(control.LIVE_KEY, f"{uid}:{sent.message_id}:")
    message = "📌 Живой статус теперь у вас в личке с ботом."
    try:
        await bot.pin_chat_message(uid, sent.message_id, disable_notification=True)
    except TelegramAPIError as e:
        message += f" Закрепить не удалось ({reason(e)[:120]}) — закрепите вручную."
    log.info("Админ %s в приложении: живой статус в личке", uid)
    return reply({**snapshot(uid), "message": message})


ROUTES = [("GET", f"{BASE}/status", status), ("GET", f"{BASE}/log", log_tail), ("GET", f"{BASE}/errors", errors),
          ("POST", f"{BASE}/logfile", adminapi.finance_only(log_file)), ("GET", f"{BASE}/ip", ip), ("POST", f"{BASE}/rotate", owners(rotate)),
          ("POST", f"{BASE}/restart", owners(restart)), ("POST", f"{BASE}/pause", pause),
          ("POST", f"{BASE}/resume", resume), ("POST", f"{BASE}/browser", owners(browser)), ("GET", f"{BASE}/captcha", captcha),
          ("POST", f"{BASE}/captcha", captcha_answer), ("POST", f"{BASE}/captcha/new", captcha_new),
          ("POST", f"{BASE}/live/off", live_off), ("POST", f"{BASE}/live/here", live_here)]
ROUTES = [(method, path, owners(handler)) for method, path, handler in ROUTES]
