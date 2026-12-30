import asyncio
import contextvars
import html
import logging
import re
import statistics
import time
from pathlib import Path
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import (BotCommand, BotCommandScopeChat, BufferedInputFile, CallbackQuery, FSInputFile, InaccessibleMessage,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)

from bot import autodelete, i18n
from bot.avito import START_TIMEOUT, direct_ip_info, search_url
from bot.config import REGIONS, ROOT, settings
from bot.i18n import shown, tr
from bot.matching import CITIES, city_name
from bot.db import Store
from bot.monitor import BROWSER_PAUSE_KEY, Monitor
from bot.parser import BASE, item_id
from bot.proxies import mask, own_proxies
from bot.remote import STILL_BLOCKED, local_ip
from bot.text import chunk_lines, number

log = logging.getLogger(__name__)
HTML = "HTML"
LOG = ROOT / "data" / "bot.log"
LOG_BACKUPS = 5
ERROR_SCAN = 5000
LIVE_KEY = "live_status"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
GROUP_LIVE_SEC = 10
LOG_MAX_LINES = 200
ERRORS_MAX_MIN = 7 * 24 * 60
PIECE = 500
CHUNK = 3500
NOISE = re.compile(r"aiogram\.event: Update id=|Метки Авито за цикл|Рынок за цикл|Avito tags per cycle|Market per cycle")
STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
SERVICE_USERS = {777000, 1087968824, 136817688}
GROUP_COMMANDS = frozenset({"id", "status", "status_here", "status_off", "speed"})


@dataclass
class Context:
    store: Store
    monitor: Monitor
    status_text: Callable[[bool], str]
    stop: Callable[[], Awaitable[None]]
    language_changed: Callable[[], object] | None = None


ctx: Context
router = Router()


def setup(store: Store, monitor: Monitor, status_text: Callable[[bool], str], stop: Callable[[], Awaitable[None]]):
    global ctx
    ctx = Context(store, monitor, status_text, stop)


def spawn(job) -> asyncio.Task:
    return asyncio.create_task(job, context=contextvars.Context())


def bounded(raw, default: int, low: int, high: int) -> int:
    value = number(raw)
    return default if value is None else max(low, min(value, high))


def is_admin(uid: int | None) -> bool:
    return uid is not None and uid in ctx.store.admin_ids(settings.admin_ids)


def is_owner(uid: int | None) -> bool:
    return uid in settings.admin_ids


async def owner_only(m: Message) -> bool:
    if m.from_user is not None and is_owner(m.from_user.id):
        return True
    await m.answer(tr("Только для владельцев из .env."))
    return False


def command_name(m: Message) -> str:
    text = m.text or m.caption or ""
    return text.split(maxsplit=1)[0][1:].split("@", 1)[0].lower() if text.startswith("/") else ""


async def from_admin(m: Message) -> bool:
    if m.from_user is None or m.sender_chat is not None or not is_admin(m.from_user.id):
        return False
    return m.chat.type == "private" or command_name(m) in GROUP_COMMANDS


async def callback_from_admin(c) -> bool:
    return is_admin(c.from_user.id)


def close_browser() -> None:
    monitor = getattr(ctx, "monitor", None)
    remote = getattr(monitor, "remote", None)
    if remote is not None and not monitor.status.get("captcha_wait"):
        remote.close()


router.message.filter(from_admin)
router.callback_query.filter(callback_from_admin)
B_RESTART = "🔁 Рестарт"


AVITO_HOST = re.compile(r"(?:[a-z0-9-]+\.)*avito\.ru")
AVITO_PATH = re.compile(r"/[A-Za-z0-9._~%!$&'()*+,;=:@/-]*")


def avito_url(raw: str) -> str | None:
    text = raw.strip()
    if not text.isascii() or any(ch.isspace() or ch == "\\" or ord(ch) < 32 for ch in text):
        return None
    try:
        u = urlsplit(text)
        port = u.port
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if (u.scheme != "https" or u.username is not None or u.password is not None or port is not None
            or u.netloc.lower() != host or not AVITO_HOST.fullmatch(host) or not AVITO_PATH.fullmatch(u.path)):
        return None
    return f"https://{host}{u.path}"


def modified(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime)


def log_files(border: datetime | None = None) -> list[Path]:
    paths = [LOG.with_name(f"{LOG.name}.{i}") for i in range(LOG_BACKUPS, 0, -1)] + [LOG]
    found = []
    for path in paths:
        with suppress(OSError):
            if path.exists() and (border is None or path == LOG or modified(path) >= border):
                found.append(path)
    return found


def read_log(path: Path, window: int | None = None) -> Iterable[str]:
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            yield from (deque(f, maxlen=window) if window else f)
    except FileNotFoundError:
        return


def log_text(window: int, border: datetime | None = None) -> Iterator[str]:
    if border is not None:
        for path in log_files(border):
            yield from read_log(path)
        return
    chunks = []
    for path in reversed(log_files()):
        chunks.append(list(read_log(path, window)))
        window -= len(chunks[-1])
        if window <= 0:
            break
    for chunk in reversed(chunks):
        yield from chunk


def tail_lines(n: int, keep: Callable[[str], bool] = lambda line: True, border: datetime | None = None) -> list[str]:
    lines = log_text(max(n * 20, 2000), border)
    return list(deque((line.rstrip() for line in lines if keep(line) and not NOISE.search(line)), maxlen=n))


def problems(minutes: int, limit: int = ERROR_SCAN) -> tuple[list[str], datetime | None, bool]:
    border = datetime.now() - timedelta(minutes=minutes)
    recent = since(minutes)
    lines = tail_lines(limit, lambda line: recent(line) and (" WARNING " in line or " ERROR " in line), border)
    start = log_start(border)
    return lines, start, bool(start and start > border)


def log_start(border: datetime) -> datetime | None:
    kept = log_files(border)
    skipped = [path for path in log_files() if path not in kept]
    if skipped:
        with suppress(OSError):
            return modified(skipped[-1])
    for path in kept:
        for line in read_log(path):
            if m := STAMP.match(line):
                return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    return None


def coverage_note(start: datetime | None, partial: bool) -> str:
    return tr("В логе есть записи только с {0:%d.%m %H:%M}", start) if start and partial else ""


def since(minutes: int) -> Callable[[str], bool]:
    border = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")

    def keep(line: str) -> bool:
        m = STAMP.match(line)
        return bool(m) and m.group(1) >= border
    return keep


def short(line: str) -> str:
    return re.sub(r"^\d{4}-\d{2}-\d{2} (\d{2}:\d{2}:\d{2}),\d+ \w+ [\w.]+: ", r"\1 ", line)


def duration(seconds: int) -> str:
    return tr("{0} ч", seconds // 3600) if seconds >= 3600 and not seconds % 3600 else tr("{0} мин", seconds // 60)


def speed_text() -> str:
    m = ctx.monitor
    checks, blocks, posts = m.count("check"), m.count("block"), m.count("post")
    every = tr("~{0:.1f} с", m.window() / checks) if checks else "—"
    lags = sorted(m.recent_lags())
    fresh = (tr("медиана {0:.0f} с, лучшая {1:.0f} с (по {2} новым)", statistics.median(lags), lags[0], len(lags))
             if lags else tr("новых объявлений пока не было"))
    lines = [tr("<b>⚡ За последний час</b>"),
             tr("🔍 Проверок: {0} (раз в {1}), полной загрузкой страницы: {2}", checks, every, m.count('html')),
             tr("⛔ Блоков: {0} · 🔄 смен IP по запросу: {1}", blocks, m.count('rotation')),
             tr("🎯 Постов: {0} · 🗑 снято после проверки: {1} · ⌛ пропущено поздних (> {2}): {3}", posts, m.count('removed'), duration(settings.max_post_delay_sec), m.count('late')),
             tr("⏱ Свежесть (опубликовано → бот увидел): {0}", fresh)
             + (tr(" · старых, найденных впервые, не считаем: {0}", m.count('old_found')) if m.count("old_found") else "")]
    cities = m.lags_by_city()
    scanned = getattr(m, "scan_cities", None)
    names = [*(CITIES[key] for key in (scanned() if scanned else ()) if key in CITIES), *cities]
    if names:
        lines.append(tr("🏙 По городам: ") + " · ".join(
            tr("{0} — медиана {1:.0f} с, лучшая {2:.0f} с (по {3})", city_name(name), statistics.median(cities[name]), min(cities[name]), len(cities[name]))
            if name in cities else tr("{0} — новых пока нет", city_name(name)) for name in dict.fromkeys(names)))
    recent = ctx.store.recent_sent(5)
    if recent:
        lines.append(tr("<b>Последние посты</b>"))
        lines += [tr("• {0} iPhone {1} {2} ГБ — {3:,} ₽", sent[11:16], model, storage, price).replace(",", " ")
                  + (f' <a href="{html.escape(url, quote=True)}">↗</a>' if url else "")
                  for _, model, storage, price, sent, url in recent]
    return "\n".join(lines)


def live_interval(chat: int) -> int:
    return settings.live_status_sec if chat > 0 else max(GROUP_LIVE_SEC, settings.live_status_sec)


def live_text(interval: int, private: bool = True) -> str:
    return (tr("{0}\n\n{1}\n\n<i>🔄 обновляется каждые {2} с · {3:%H:%M:%S}</i>", ctx.status_text(private), speed_text(), interval, datetime.now()))


def live_target() -> tuple[int, int, int | None] | None:
    raw = ctx.store.get_state(LIVE_KEY)
    if not raw:
        return None
    chat, message, thread = raw.split(":")
    return int(chat), int(message), int(thread) if thread else None


async def live_status_loop(bot):
    interval = settings.live_status_sec
    while True:
        await asyncio.sleep(interval)
        target = live_target()
        if not target:
            continue
        chat, message, _ = target
        interval = live_interval(chat)
        try:
            await bot.edit_message_text(live_text(interval, chat > 0), chat_id=chat, message_id=message, parse_mode=HTML,
                                        disable_web_page_preview=True)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            if "not modified" in str(e):
                continue
            log.warning("Живой статус отключён: %s", e)
            ctx.store.set_state(LIVE_KEY, "")
        except Exception as e:
            log.warning("Не удалось обновить живой статус: %s", e)


@router.message(Command("status_here"))
async def cmd_status_here(m: Message):
    sent = await m.answer(live_text(live_interval(m.chat.id), m.chat.type == "private"), parse_mode=HTML,
                          disable_web_page_preview=True)
    ctx.store.set_state(LIVE_KEY, f"{m.chat.id}:{sent.message_id}:{m.message_thread_id or ''}")
    try:
        await m.bot.pin_chat_message(m.chat.id, sent.message_id, disable_notification=True)
    except Exception as e:
        await m.answer(tr("ℹ️ Не удалось закрепить сообщение ({0}). Дайте боту право закреплять сообщения или закрепите "
                          "вручную.",
                          html.escape(str(e))[:120]), parse_mode=HTML)


@router.message(Command("status_off"))
async def cmd_status_off(m: Message):
    ctx.store.set_state(LIVE_KEY, "")
    await m.answer(tr("⏹ Живой статус больше не обновляется."))


@router.message(Command("speed"))
async def cmd_speed(m: Message):
    await m.answer(speed_text(), parse_mode=HTML, disable_web_page_preview=True)


async def send_lines(m: Message, title: str, lines: list[str]):
    if not lines:
        return await m.answer(tr("{0}: пусто", title))
    pieces = [line[i:i + PIECE] for line in map(short, lines) for i in range(0, max(len(line), 1), PIECE)]
    for body in chunk_lines([html.escape(piece) for piece in pieces], CHUNK):
        await m.answer(f"<b>{title}</b>\n<pre>{body}</pre>", parse_mode=HTML)


@router.message(Command("log"))
async def cmd_log(m: Message, command: CommandObject):
    n = bounded(command.args, 30, 1, LOG_MAX_LINES)
    await send_lines(m, tr("📜 Последние {0} строк лога", n), await asyncio.to_thread(tail_lines, n))


@router.message(Command("logfile"))
async def cmd_logfile(m: Message):
    if await owner_only(m) and LOG.exists():
        await m.answer_document(FSInputFile(LOG, filename="bot.log"))


@router.message(Command("errors"))
async def cmd_errors(m: Message, command: CommandObject):
    minutes = bounded(command.args, 60, 1, ERRORS_MAX_MIN)
    lines, start, partial = await asyncio.to_thread(problems, minutes)
    kinds = Counter(re.sub(r"\d+", "#", short(line)[9:70]) for line in lines)
    summary = "\n".join(f"{n}× {html.escape(k)}" for k, n in kinds.most_common(10))
    note = coverage_note(start, partial)
    await m.answer(tr("<b>⚠️ Предупреждения и ошибки за {0} мин: {1}</b>\n{2}", minutes, len(lines), summary or tr("нет"))
                   + (f"\nℹ️ {note}" if note else ""), parse_mode=HTML)
    await send_lines(m, tr("Последние"), lines[-15:])


@router.message(Command("rotate"))
async def cmd_rotate(m: Message):
    if not await owner_only(m):
        return
    await m.answer(tr("🔄 Меняю IP — выполнится перед следующей проверкой…"))
    try:
        rotated = await asyncio.wait_for(asyncio.shield(ctx.monitor.request_rotation()), 120)
        await m.answer(tr("✅ IP сменён.") if rotated else tr("⚠️ Сменить IP не удалось (или прокси без смены по ссылке)."))
    except asyncio.TimeoutError:
        await m.answer(tr("⏳ Смена IP ещё не выполнена — бот занят (блок/пауза). Статус: /status"))
    except Exception as e:
        await m.answer(tr("⚠️ Сменить IP не удалось: {0}", html.escape(str(e))))


ACCOUNT_WORD = {True: "есть", False: "нет", None: "не определён"}


async def lane_ip(lane) -> dict:
    ip, account = await asyncio.gather(direct_ip_info(lane.proxy), lane.avito.login_state())
    return {"n": lane.n, "ip": ip, "proxy": mask(lane.proxy), "account": account}


async def ip_report() -> list[dict]:
    return list(await asyncio.gather(*map(lane_ip, ctx.monitor.shown_lanes())))


def ip_text(rows: list[dict]) -> str:
    return "\n\n".join("\n".join(([tr("🛣 <b>Линия {0}</b>", r['n'])] if len(rows) > 1 else [])
                                  + [tr("🌐 Авито видит: <code>{0}</code>", html.escape(r['ip'])), tr("🔌 Прокси: {0}", html.escape(shown(r['proxy']))),
                                     tr("👤 Вход в аккаунт Авито: {0}", tr(ACCOUNT_WORD.get(r['account'], ACCOUNT_WORD[None])))])
                         for r in rows)


@router.message(Command("ip"))
async def cmd_ip(m: Message):
    await m.answer(ip_text(await ip_report()), parse_mode=HTML)


@router.message(Command("screen"))
async def cmd_screen(m: Message):
    if not await owner_only(m):
        return
    try:
        shot = await asyncio.wait_for(ctx.monitor.avito.page_screenshot(), 60)
    except Exception as e:
        return await m.answer(tr("Не удалось сделать скриншот: {0}", html.escape(str(e))[:200]), parse_mode=HTML)
    await m.answer_photo(BufferedInputFile(shot, "screen.png"), caption=tr("🖥 Браузер бота сейчас"))


def why_text(arg: str) -> str:
    arg = arg.strip()
    card_id = arg if number(arg) is not None else item_id(arg)
    if not card_id:
        return tr("Укажите ссылку или номер объявления: /why https://www.avito.ru/…_1234567890")
    info = ctx.store.listing_info(card_id)
    history = ctx.store.listing_history(card_id)
    if not info and not history:
        return tr("Объявления {0} нет в базе: бот его не видел или не встречал больше 90 дней.", card_id)
    lines = [tr("<b>🔎 Объявление {0}</b>", card_id)]
    if info:
        url, model, storage, price, region, seller, seen = info
        lines.append(tr("iPhone {0} {1} ГБ · {2} ₽ · {3} · {4}\nВпервые увидел: {5}", html.escape(model or '?'), storage or '?', price or '?', html.escape(city_name(region) if region else '?'), html.escape(seller or tr("продавец не указан")), (seen or '?')[:19].replace('T', ' ')))
    lines += [f"{at[5:16].replace('T', ' ')} — {html.escape(shown(state))}" for at, state in history] or [tr("Истории пока нет.")]
    return "\n".join(lines)


@router.message(Command("why"))
async def cmd_why(m: Message, command: CommandObject):
    await m.answer(why_text(command.args or ""), parse_mode=HTML)


@router.message(Command("browser"))
async def cmd_browser(m: Message):
    if not await owner_only(m):
        return
    remote = ctx.monitor.remote
    if not remote:
        return await m.answer(tr("Страница браузера выключена: REMOTE_ENABLED=false или занят REMOTE_PORT."))
    if m.chat.type != "private":
        return await m.answer(tr("Ссылку на браузер бота присылаю только в личке — напишите /browser мне в личные сообщения."))
    ctx.store.set_state("paused", "1")
    ctx.store.set_state(BROWSER_PAUSE_KEY, str(time.time() + remote.ttl))
    remote.hold(ctx.monitor.avito)
    try:
        await asyncio.wait_for(ctx.monitor.avito.show(search_url(next(iter(REGIONS)))), 45)
    except Exception as e:
        log.info("/browser: не удалось открыть Авито: %s", e)
    note = await unblock_screen(m, remote, ctx.monitor.avito)
    urls = remote.open()
    ctx.store.set_state(BROWSER_PAUSE_KEY, str(remote.expires))
    await m.answer(note + tr("🖥 Браузер бота на 15 минут, поиск на паузе. Войдите в Авито (или решите капчу):\n")
                   + "\n".join(html.escape(u) for u in urls)
                   + tr("\nСсылка открывается на одном устройстве. После входа — /resume.")
                   + browser_hint(urls, remote.port), parse_mode=HTML, disable_web_page_preview=True)


@router.message(Command("browser2"))
async def cmd_browser2(m: Message):
    if not await owner_only(m):
        return
    monitor = ctx.monitor
    remote = monitor.remote
    if not remote:
        return await m.answer(tr("Страница браузера выключена: REMOTE_ENABLED=false или занят REMOTE_PORT."))
    if m.chat.type != "private":
        return await m.answer(tr("Ссылку на браузер бота присылаю только в личке — напишите /browser2 мне в личные сообщения."))
    proxies = list(own_proxies())
    if len(proxies) < 2:
        return await m.answer(tr("Второго прокси нет — второму браузеру не через что работать."))
    lane = next((lane for lane in monitor.lanes[1:] if lane.started), None)
    browser = lane.avito if lane else monitor.lane_browser(proxies[1])
    if not lane:
        try:
            await asyncio.wait_for(browser.start(), START_TIMEOUT)
        except Exception as e:
            log.warning("/browser2: второй браузер не запустился: %s", e)
            with suppress(Exception):
                await browser.close()
            return await m.answer(tr("⚠️ Второй браузер не запустился — попробуйте через минуту."))
    ctx.store.set_state("paused", "1")
    ctx.store.set_state(BROWSER_PAUSE_KEY, str(time.time() + remote.ttl))
    remote.hold(browser)
    try:
        await asyncio.wait_for(browser.show(BASE), 45)
    except Exception as e:
        log.info("/browser2: не удалось открыть Авито: %s", e)
    note = await unblock_screen(m, remote, browser)
    urls = remote.open(browser, own=lane is None)
    ctx.store.set_state(BROWSER_PAUSE_KEY, str(remote.expires))
    await m.answer(note + tr("🖥 Второй браузер бота (второй прокси) на 15 минут, поиск на паузе. Войдите в Авито — со входом "
                             "второй браузер блокируют реже:\n")
                   + "\n".join(html.escape(u) for u in urls)
                   + tr("\nСсылка открывается на одном устройстве. После входа — /resume.")
                   + browser_hint(urls, remote.port), parse_mode=HTML, disable_web_page_preview=True)


async def unblock_screen(m: Message, remote, browser) -> str:
    try:
        blocked = await asyncio.wait_for(browser.ip_blocked(), 15)
    except Exception as e:
        log.info("Браузер бота: не удалось проверить блок IP: %s", e)
        return ""
    if not blocked:
        return ""
    with suppress(Exception):
        await m.answer(tr("⛔ Авито заблокировал IP этого браузера — меняю IP, это до минуты…"))
    try:
        note = await asyncio.wait_for(remote.unblock(browser), 90)
    except Exception as e:
        log.warning("Браузер бота: смена IP при открытии не удалась: %s", type(e).__name__)
        note = tr(STILL_BLOCKED)
    log.info("Браузер бота: IP был заблокирован при открытии — %s", note)
    return f"{note}\n"


def browser_hint(urls: list[str], port: int) -> str:
    if any(urlsplit(u).hostname in LOOPBACK_HOSTS for u in urls):
        return (tr("\n\n🔐 Ссылка откроется только через туннель. На ПК в PowerShell выполните и не закрывайте окно:\n"
                   "<code>ssh -i $HOME\\.ssh\\id_ed25519 -N -L {0}:127.0.0.1:{0} root@{1}</code>",
                   port, local_ip()))
    if all(u.startswith("https://") for u in urls):
        return ""
    return tr("\n\n⚠️ Соединение без шифрования — вводите пароль только из своей домашней сети.")


@router.message(Command("check"))
async def cmd_check(m: Message, command: CommandObject):
    url = avito_url(command.args or "")
    if not url:
        return await m.answer(tr("Пришлите: /check https://www.avito.ru/…ссылка_на_объявление"))
    await m.answer(tr("🔎 Проверяю объявление…"))
    try:
        lines = await asyncio.wait_for(ctx.monitor.explain(url), 90)
    except Exception as e:
        return await m.answer(tr("Не удалось проверить: {0}", html.escape(shown(e))[:200]), parse_mode=HTML)
    await m.answer(html.escape("\n".join(lines)), parse_mode=HTML, disable_web_page_preview=True)


def schedule_restart(user_id: int):
    log.warning("Перезапуск по команде от %s", user_id)
    asyncio.get_running_loop().call_later(1, lambda: asyncio.ensure_future(ctx.stop()))


@router.message(Command("restart"))
async def cmd_restart(m: Message):
    if not await owner_only(m):
        return
    await m.answer(tr("♻️ Перезапускаю бота — вернусь через ~30 с."))
    schedule_restart(m.from_user.id)


@router.message(F.text == B_RESTART)
async def cmd_restart_button(m: Message):
    if not await owner_only(m):
        return
    await m.answer(tr("Перезапустить бота? Поиск остановится примерно на 30 секунд."),
                   reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                       InlineKeyboardButton(text=tr("✅ Да, перезапустить"), callback_data="rs:yes"),
                       InlineKeyboardButton(text=tr("Отмена"), callback_data="rs:no")]]))


@router.callback_query(F.data.startswith("rs:"))
async def cb_restart(c: CallbackQuery):
    if not is_owner(c.from_user.id):
        return await c.answer(tr("Перезапускать бота могут только владельцы"), show_alert=True)
    confirmed = c.data == "rs:yes"
    if c.message and not isinstance(c.message, InaccessibleMessage):
        with suppress(TelegramBadRequest):
            await c.message.edit_text(tr("♻️ Перезапускаю бота — вернусь через ~30 с.") if confirmed else tr("Перезапуск отменён."))
    await c.answer()
    if confirmed:
        schedule_restart(c.from_user.id)


def person(u) -> tuple[int | None, str]:
    if u is None or getattr(u, "is_bot", False) or u.id in SERVICE_USERS:
        return None, ""
    return u.id, u.full_name


def target_user(m: Message, args: str | None) -> tuple[int | None, str]:
    replied = m.reply_to_message
    if replied:
        origin = getattr(replied, "forward_origin", None)
        if origin is not None:
            return person(getattr(origin, "sender_user", None))
        if getattr(replied, "sender_chat", None):
            return None, ""
        return person(replied.from_user)
    uid = number((args or "").split()[0] if args and args.strip() else "", 1)
    return (uid, "") if uid is not None and uid not in SERVICE_USERS else (None, "")


@router.message(Command("admins"))
async def cmd_admins(m: Message):
    extra = ctx.store.admins()
    lines = [tr("<b>👑 Владельцы</b> (из .env, управляют списком):")]
    lines += [f"• <code>{uid}</code>" for uid in sorted(settings.admin_ids)]
    lines.append(tr("<b>🛡 Админы</b> (добавлены через чат):"))
    lines += [f"• <code>{uid}</code> {html.escape(name)}" for uid, name in extra.items()] or [tr("• нет")]
    if is_owner(m.from_user.id):
        lines.append(tr("\nДобавить: ответьте на сообщение человека командой /add_admin или /add_admin ID\nСвой ID "
                        "человек узнаёт командой /myid в личке с ботом."))
    await m.answer("\n".join(lines), parse_mode=HTML)


@router.message(Command("autodelete"))
async def cmd_autodelete(m: Message):
    await m.answer(autodelete.text(m.from_user.id), reply_markup=autodelete.markup(m.from_user.id))


@router.callback_query(F.data.startswith(autodelete.PREFIX))
async def cb_autodelete(c: CallbackQuery):
    uid, hours = c.from_user.id, number(c.data[len(autodelete.PREFIX):])
    if hours not in autodelete.CHOICES:
        return await c.answer()
    if hours != autodelete.hours_of(uid):
        autodelete.set_hours(uid, hours)
        if c.message and not isinstance(c.message, InaccessibleMessage):
            with suppress(TelegramBadRequest):
                await c.message.edit_text(autodelete.text(uid), reply_markup=autodelete.markup(uid))
    await c.answer(autodelete.result(hours))


def commands_for(uid: int) -> list:
    return [BotCommand(command="start", description=tr("Открыть приложение")),
            BotCommand(command="myid", description=tr("Мой Telegram ID"))]


async def sync_commands(bot, uid: int, admin: bool) -> None:
    scope = BotCommandScopeChat(chat_id=uid)
    with suppress(TelegramBadRequest):
        if admin:
            await bot.set_my_commands(commands_for(uid), scope=scope)
        else:
            await bot.delete_my_commands(scope=scope)


@router.message(Command("add_admin", "remove_admin"))
async def cmd_admin_edit(m: Message, command: CommandObject):
    if not is_owner(m.from_user.id):
        return await m.answer(tr("⛔ Менять список админов могут только владельцы."))
    uid, name = target_user(m, command.args)
    if not uid:
        return await m.answer(tr("Ответьте на сообщение человека этой командой или укажите его ID: /{0} 123456789", command.command))
    if command.command == "add_admin":
        added = ctx.store.add_admin(uid, name)
        await sync_commands(m.bot, uid, True)
        await m.answer(tr("✅ {0} — админ.", html.escape(name) or uid) if added else tr("Уже админ."), parse_mode=HTML)
    elif uid in settings.admin_ids:
        await m.answer(tr("Владельца из .env удалить через чат нельзя."))
    else:
        removed = ctx.store.remove_admin(uid)
        if removed:
            await sync_commands(m.bot, uid, False)
        await m.answer(tr("🗑 Админ удалён.") if removed else tr("Такого админа нет."))


public_router = Router()


def set_language(code: str) -> None:
    ctx.store.set_state(i18n.KEY, i18n.use(code))
    log.info("Язык бота: %s", code)
    if ctx.language_changed:
        ctx.language_changed()


@router.message(Command("lang"))
async def cmd_lang(m: Message, command: CommandObject):
    if not await owner_only(m):
        return
    code = (command.args or "").strip().lower()
    if code not in i18n.LANGS:
        return await m.answer("Язык бота и приложения: /lang en или /lang ru\nBot and app language: /lang en or /lang ru")
    set_language(code)
    await m.answer(tr("✅ Язык бота и приложения: русский."))


@public_router.message(Command("myid"), F.chat.type == "private")
async def cmd_myid(m: Message):
    await m.answer(tr("Ваш ID: <code>{0}</code>", m.from_user.id), parse_mode=HTML)


DEBUG_LINES = (
    ("<b>🛠 Отладка и управление</b>", False),
    ("/status_here — живой статус в этом чате (обновляется сам), /status_off — выключить", False),
    ("/speed — проверки, блоки, посты, свежесть за час и последние посты", False),
    ("/log 50 — последние строки лога · /errors 60 — ошибки за N минут", False),
    ("/logfile — файл лога", True),
    ("/ip — какой IP видит Авито и есть ли вход в аккаунт", False),
    ("/rotate — сменить IP · /screen — скриншот браузера бота · /browser — войти в Авито в браузере бота", True),
    ("/browser2 — войти в Авито во втором браузере (второй прокси)", True),
    ("/check ссылка — пройдёт ли объявление и почему", False),
    ("/why ссылка — почему объявление ушло или не ушло людям", False),
    ("/restart — перезапустить бота", True),
    ("/admins — кто получает находки", False),
    ("/add_admin (ответом или ID) · /remove_admin — открыть и закрыть доступ", True),
    ("/lang en, /lang ru — язык бота и приложения", True),
    ("/autodelete — автоудаление служебных сообщений в вашем чате с ботом", False),
    ("/myid — узнать свой ID (работает у всех)", False))


def debug_help(owner: bool) -> str:
    return "\n".join(tr(line) for line, only in DEBUG_LINES if owner or not only)


@router.message(Command("debug"))
async def cmd_debug(m: Message):
    await m.answer(debug_help(is_owner(m.from_user.id)), parse_mode=HTML)
