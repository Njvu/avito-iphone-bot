import asyncio
import contextvars
import csv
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

from bot import android, audit, autodelete, features, rights
from bot.avito import START_TIMEOUT, direct_ip_info, search_url
from bot.catalog import MODEL_IDS
from bot.models import canonical_model
from bot.config import CITY_NAME, REGIONS, ROOT, settings
from bot.evaluation import city_gap
from bot.matching import CITIES
from bot.db import Store
from bot.monitor import BROWSER_PAUSE_KEY, Monitor
from bot.probe import ListingProbe, item_id
from bot.parser import BASE
from bot.proxies import mask, own_proxies
from bot.race import PageRace
from bot.remote import STILL_BLOCKED, local_ip
from bot.scan import RussiaScan
from bot.text import chunk_lines, number

log = logging.getLogger(__name__)
HTML = "HTML"
LOG = ROOT / "data" / "bot.log"
LOG_BACKUPS = 5
ERROR_SCAN = 5000
LIVE_KEY = "live_status"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
MAINTENANCE_KEY = "maintenance"
MAINTENANCE_ADMINS, MAINTENANCE_ALL = "1", "all"
WHO_ALL, WHO_ADMINS = "mt:who:all", "mt:who:admins"
MAILING_RATE = 20
PEOPLE = ("человек", "человека", "человек")
MAINTENANCE_TIMES = ((15, "15 мин"), (30, "30 мин"), (60, "1 час"), (120, "2 часа"))
MAINTENANCE_CHOICES = frozenset({minutes for minutes, _ in MAINTENANCE_TIMES} | {0, -1})
RESUMED_TEXT = "✅ Технические работы завершены — бот снова работает. Спасибо за терпение!"
GROUP_LIVE_SEC = 10
LOG_MAX_LINES = 200
ERRORS_MAX_MIN = 7 * 24 * 60
PIECE = 500
CHUNK = 3500
NOISE = re.compile(r"aiogram\.event: Update id=|Метки Авито за цикл|Рынок за цикл")
STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
HEADER = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d+ \w+ ([\w.]+): ")
OWNER_LOG = "bot.owner"
OWNER_LOGS = frozenset({OWNER_LOG, "bot.audit", "bot.admin_audit", "bot.admin_revenue", "bot.admin_partner"})
SERVICE_USERS = {777000, 1087968824, 136817688}
GROUP_COMMANDS = frozenset({"id", "status", "status_here", "status_off", "speed"})
OWNER_COMMANDS = frozenset({"browser", "say_admins", "add_tester", "remove_tester", "tariffs", "promos", "export"})


@dataclass
class Context:
    store: Store
    monitor: Monitor
    status_text: Callable[[bool], str]
    stop: Callable[[], Awaitable[None]]
    race: asyncio.Task | None = None
    probe: asyncio.Task | None = None
    scan: asyncio.Task | None = None
    compare: asyncio.Task | None = None
    people: Callable[[], Iterable[int]] = tuple


ctx: Context
router = Router()
mailings: set[asyncio.Task] = set()


def setup(store: Store, monitor: Monitor, status_text: Callable[[bool], str], stop: Callable[[], Awaitable[None]],
          people: Callable[[], Iterable[int]] = tuple):
    global ctx
    ctx = Context(store, monitor, status_text, stop, people=people)


def spawn(job) -> asyncio.Task:
    return asyncio.create_task(job, context=contextvars.Context())


def bounded(raw, default: int, low: int, high: int) -> int:
    value = number(raw)
    return default if value is None else max(low, min(value, high))


def is_admin(uid: int | None) -> bool:
    return uid is not None and uid in ctx.store.admin_ids(settings.admin_ids)


def is_owner(uid: int | None) -> bool:
    return uid in settings.admin_ids


def badges(uid: int | None) -> list[str]:
    if is_owner(uid):
        result = ["Владелец"]
    elif is_admin(uid):
        result = ["Админ"]
    else:
        return []
    if uid in settings.developer_ids:
        result.append("Разработчик")
    return result


async def owner_only(m: Message) -> bool:
    if m.from_user is not None and is_owner(m.from_user.id):
        return True
    audit.denied()
    await m.answer("Только для владельцев из .env.")
    return False


async def finance_only(m: Message) -> bool:
    if m.from_user is not None and rights.finance(m.from_user.id):
        return True
    audit.denied()
    await m.answer(f"{rights.MAIN_ONLY}.")
    return False


def command_name(m: Message) -> str:
    text = m.text or m.caption or ""
    return text.split(maxsplit=1)[0][1:].split("@", 1)[0].lower() if text.startswith("/") else ""


async def from_admin(m: Message) -> bool:
    if m.from_user is None or m.sender_chat is not None or not is_admin(m.from_user.id):
        return False
    if features.closed_command(m.from_user.id, command_name(m)) or features.closed_button(m.from_user.id, m.text):
        return False
    return m.chat.type == "private" or command_name(m) in GROUP_COMMANDS


async def callback_from_admin(c) -> bool:
    return is_admin(c.from_user.id) and not features.closed_callback(c.from_user.id, c.data or "")


def has_chats() -> bool:
    channels = getattr(getattr(ctx, "store", None), "channels", None)
    return bool(channels and channels(settings.group_chat_id))


def maintenance_question(everyone: bool = False) -> str:
    who = {(False, False): "админам", (True, False): "группам и админам",
           (False, True): "админам и всем пользователям", (True, True): "группам, админам и всем пользователям"}[(has_chats(), everyone)]
    return f"Сообщить {who} о технических работах? Выберите, сколько примерно займёт:"


def maintenance_kb(everyone: bool = False) -> InlineKeyboardMarkup:
    tail = f":{MAINTENANCE_ALL}" if everyone else ""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=title, callback_data=f"mt:{minutes}{tail}") for minutes, title in MAINTENANCE_TIMES],
        [InlineKeyboardButton(text="Без срока", callback_data=f"mt:0{tail}"),
         InlineKeyboardButton(text="🔕 Не сообщать", callback_data="mt:-1")],
        [InlineKeyboardButton(text=f"{'☑' if everyone else '☐'} Всем пользователям", callback_data=WHO_ADMINS if everyone else WHO_ALL)]])


def maintenance_minutes(raw: str) -> int | None:
    minutes = -1 if raw == "-1" else number(raw)
    return minutes if minutes in MAINTENANCE_CHOICES else None


def maintenance_choice(raw: str) -> tuple[int, bool] | None:
    value, everyone, audience = raw.partition(":")
    minutes = maintenance_minutes(value)
    if minutes is None or (everyone and audience != MAINTENANCE_ALL):
        return None
    return minutes, bool(everyone)


def maintenance_audience() -> str:
    value = ctx.store.get_state(MAINTENANCE_KEY) or ""
    return value if value in (MAINTENANCE_ADMINS, MAINTENANCE_ALL) else ""


def maintenance_text(minutes: int, now: datetime | None = None) -> str:
    text = "🛠 Бот временно остановлен для технических работ. Приносим извинения за неудобства!"
    if minutes > 0:
        text += f"\nОриентировочно заработает к {(now or datetime.now()) + timedelta(minutes=minutes):%H:%M} (МСК)."
    return text


async def broadcast(bot, text: str, skip: int | None = None) -> tuple[int, int]:
    chats = admins = 0
    for chat in ctx.store.channels(settings.group_chat_id):
        try:
            await bot.send_message(chat, text)
            chats += 1
        except Exception as e:
            log.warning("Объявление не ушло в %s: %s", chat, e)
    for uid in sorted(ctx.store.admin_ids(settings.admin_ids) - {skip}):
        try:
            await autodelete.send(bot, uid, text)
            admins += 1
        except Exception as e:
            log.info("Объявление не ушло админу %s: %s", uid, e)
    return chats, admins


async def deliver(bot, uid: int, text: str, retry: bool = True) -> bool:
    try:
        await bot.send_message(uid, text)
    except TelegramRetryAfter as e:
        if not retry:
            return False
        await asyncio.sleep(e.retry_after)
        return await deliver(bot, uid, text, False)
    except Exception:
        return False
    return True


async def mailing(bot, people: list[int], text: str) -> tuple[int, int]:
    sent = done = 0
    try:
        for uid in people:
            if done:
                await asyncio.sleep(1 / MAILING_RATE)
            sent += await deliver(bot, uid, text)
            done += 1
    finally:
        log.info("Рассылка всем пользователям: доставлено %s, не доставлено %s из %s%s", sent, done - sent, len(people),
                 "" if done == len(people) else ", прервана")
    return sent, done - sent


def mail_everyone(bot, text: str, skip: int | None) -> int:
    people = sorted(set(ctx.people()) - ctx.store.admin_ids(settings.admin_ids) - {skip})
    for task in list(mailings):
        task.cancel()
    task = spawn(mailing(bot, people, text))
    mailings.add(task)
    task.add_done_callback(mailings.discard)
    return len(people)


async def announce(bot, text: str, skip: int | None, everyone: bool) -> str:
    chats, admins = await broadcast(bot, text, skip)
    result = f"групп {chats}, админам {admins}." if chats else f"админам {admins}."
    if everyone:
        result += f"\n📢 Рассылка всем пользователям запущена: {audit.plural(mail_everyone(bot, text, skip), PEOPLE)}."
    return result


async def announce_maintenance(bot, minutes: int, skip: int | None, everyone: bool) -> str:
    ctx.store.set_state(MAINTENANCE_KEY, MAINTENANCE_ALL if everyone else MAINTENANCE_ADMINS)
    done = await announce(bot, maintenance_text(minutes), skip, everyone)
    return f"📢 Сообщил о технических работах: {done} При запуске сообщу о возобновлении."


def close_browser() -> None:
    monitor = getattr(ctx, "monitor", None)
    remote = getattr(monitor, "remote", None)
    if remote is not None and not monitor.status.get("captcha_wait"):
        remote.close()


async def announce_resumed(bot, skip: int | None) -> str:
    audience = maintenance_audience()
    if not audience:
        return ""
    ctx.store.set_state(MAINTENANCE_KEY, "")
    return f"📢 Сообщил о возобновлении работы: {await announce(bot, RESUMED_TEXT, skip, audience == MAINTENANCE_ALL)}"


router.message.filter(from_admin)
router.callback_query.filter(callback_from_admin)
audit.watch(router)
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


def public(lines: Iterable[str]) -> Iterator[str]:
    hidden = True
    for line in lines:
        if header := HEADER.match(line):
            hidden = header.group(1) in OWNER_LOGS
        if not hidden:
            yield line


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


def tail_lines(n: int, keep: Callable[[str], bool] = lambda line: True, owner: bool = True,
               border: datetime | None = None) -> list[str]:
    lines = log_text(max(n * 20, 2000), border)
    return list(deque((line.rstrip() for line in (lines if owner else public(lines))
                       if keep(line) and not NOISE.search(line)), maxlen=n))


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


def problems(minutes: int, owner: bool, limit: int = ERROR_SCAN) -> tuple[list[str], datetime | None, bool]:
    border = datetime.now() - timedelta(minutes=minutes)
    recent = since(minutes)
    lines = tail_lines(limit, lambda line: recent(line) and (" WARNING " in line or " ERROR " in line), owner, border)
    start = log_start(border)
    return lines, start, bool(start and start > border)


def coverage_note(start: datetime | None, partial: bool) -> str:
    return f"В логе есть записи только с {start:%d.%m %H:%M}" if start and partial else ""


def since(minutes: int) -> Callable[[str], bool]:
    border = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")

    def keep(line: str) -> bool:
        m = STAMP.match(line)
        return bool(m) and m.group(1) >= border
    return keep


def short(line: str) -> str:
    return re.sub(r"^\d{4}-\d{2}-\d{2} (\d{2}:\d{2}:\d{2}),\d+ \w+ [\w.]+: ", r"\1 ", line)


def duration(seconds: int) -> str:
    return f"{seconds // 3600} ч" if seconds >= 3600 and not seconds % 3600 else f"{seconds // 60} мин"


def speed_text() -> str:
    m = ctx.monitor
    checks, blocks, posts = m.count("check"), m.count("block"), m.count("post")
    every = f"~{m.window() / checks:.1f} с" if checks else "—"
    lags = sorted(m.recent_lags())
    fresh = (f"медиана {statistics.median(lags):.0f} с, лучшая {lags[0]:.0f} с (по {len(lags)} новым)"
             if lags else "новых объявлений пока не было")
    lines = ["<b>⚡ За последний час</b>",
             f"🔍 Проверок: {checks} (раз в {every}), полной загрузкой страницы: {m.count('html')}",
             f"⛔ Блоков: {blocks} · 🔄 смен IP по запросу: {m.count('rotation')}",
             f"🎯 Постов: {posts} · 🗑 снято после проверки: {m.count('removed')}"
             f" · ⌛ пропущено поздних (> {duration(settings.max_post_delay_sec)}): {m.count('late')}",
             f"⏱ Свежесть (опубликовано → бот увидел): {fresh}"
             + (f" · старых, найденных впервые, не считаем: {m.count('old_found')}" if m.count("old_found") else "")]
    cities = m.lags_by_city()
    scanned = getattr(m, "scan_cities", None)
    names = [*(CITIES[key] for key in (scanned() if scanned else ()) if key in CITIES), *cities]
    if names:
        lines.append("🏙 По городам: " + " · ".join(
            f"{name} — медиана {statistics.median(cities[name]):.0f} с, лучшая {min(cities[name]):.0f} с (по {len(cities[name])})"
            if name in cities else f"{name} — новых пока нет" for name in dict.fromkeys(names)))
    recent = ctx.store.recent_sent(5)
    if recent:
        lines.append("<b>Последние посты</b>")
        lines += [f"• {sent[11:16]} iPhone {model} {storage} ГБ — {price:,} ₽".replace(",", " ")
                  + (f' <a href="{html.escape(url, quote=True)}">↗</a>' if url else "")
                  for _, model, storage, price, sent, url in recent]
    return "\n".join(lines)


def live_interval(chat: int) -> int:
    return settings.live_status_sec if chat > 0 else max(GROUP_LIVE_SEC, settings.live_status_sec)


def live_text(interval: int, private: bool = True) -> str:
    return (f"{ctx.status_text(private)}\n\n{speed_text()}\n\n"
            f"<i>🔄 обновляется каждые {interval} с · {datetime.now():%H:%M:%S}</i>")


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
        await m.answer(f"ℹ️ Не удалось закрепить сообщение ({html.escape(str(e))[:120]}). "
                       "Дайте боту право закреплять сообщения или закрепите вручную.", parse_mode=HTML)


@router.message(Command("status_off"))
async def cmd_status_off(m: Message):
    ctx.store.set_state(LIVE_KEY, "")
    await m.answer("⏹ Живой статус больше не обновляется.")


@router.message(Command("speed"))
async def cmd_speed(m: Message):
    await m.answer(speed_text(), parse_mode=HTML, disable_web_page_preview=True)


async def send_lines(m: Message, title: str, lines: list[str]):
    if not lines:
        return await m.answer(f"{title}: пусто")
    pieces = [line[i:i + PIECE] for line in map(short, lines) for i in range(0, max(len(line), 1), PIECE)]
    for body in chunk_lines([html.escape(piece) for piece in pieces], CHUNK):
        await m.answer(f"<b>{title}</b>\n<pre>{body}</pre>", parse_mode=HTML)


@router.message(Command("log"))
async def cmd_log(m: Message, command: CommandObject):
    n = bounded(command.args, 30, 1, LOG_MAX_LINES)
    await send_lines(m, f"📜 Последние {n} строк лога", await asyncio.to_thread(tail_lines, n, owner=rights.finance(m.from_user.id)))


@router.message(Command("logfile"))
async def cmd_logfile(m: Message):
    if await finance_only(m) and LOG.exists():
        await m.answer_document(FSInputFile(LOG, filename="bot.log"))


@router.message(Command("errors"))
async def cmd_errors(m: Message, command: CommandObject):
    minutes = bounded(command.args, 60, 1, ERRORS_MAX_MIN)
    lines, start, partial = await asyncio.to_thread(problems, minutes, rights.finance(m.from_user.id))
    kinds = Counter(re.sub(r"\d+", "#", short(line)[9:70]) for line in lines)
    summary = "\n".join(f"{n}× {html.escape(k)}" for k, n in kinds.most_common(10))
    note = coverage_note(start, partial)
    await m.answer(f"<b>⚠️ Предупреждения и ошибки за {minutes} мин: {len(lines)}</b>\n{summary or 'нет'}"
                   + (f"\nℹ️ {note}" if note else ""), parse_mode=HTML)
    await send_lines(m, "Последние", lines[-15:])


@router.message(Command("rotate"))
async def cmd_rotate(m: Message):
    if not await owner_only(m):
        return
    await m.answer("🔄 Меняю IP — выполнится перед следующей проверкой…")
    try:
        rotated = await asyncio.wait_for(asyncio.shield(ctx.monitor.request_rotation()), 120)
        await m.answer("✅ IP сменён." if rotated else "⚠️ Сменить IP не удалось (или прокси без смены по ссылке).")
    except asyncio.TimeoutError:
        await m.answer("⏳ Смена IP ещё не выполнена — бот занят (блок/пауза). Статус: /status")
    except Exception as e:
        await m.answer(f"⚠️ Сменить IP не удалось: {html.escape(str(e))}")


ACCOUNT_WORD = {True: "есть", False: "нет", None: "не определён"}


async def lane_ip(lane) -> dict:
    ip, account = await asyncio.gather(direct_ip_info(lane.proxy), lane.avito.login_state())
    return {"n": lane.n, "ip": ip, "proxy": mask(lane.proxy), "account": account}


async def ip_report() -> list[dict]:
    return list(await asyncio.gather(*map(lane_ip, ctx.monitor.shown_lanes())))


def ip_text(rows: list[dict]) -> str:
    return "\n\n".join("\n".join(([f"🛣 <b>Линия {r['n']}</b>"] if len(rows) > 1 else [])
                                  + [f"🌐 Авито видит: <code>{html.escape(r['ip'])}</code>", f"🔌 Прокси: {html.escape(r['proxy'])}",
                                     f"👤 Вход в аккаунт Авито: {ACCOUNT_WORD.get(r['account'], 'не определён')}"])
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
        return await m.answer(f"Не удалось сделать скриншот: {html.escape(str(e))[:200]}", parse_mode=HTML)
    await m.answer_photo(BufferedInputFile(shot, "screen.png"), caption="🖥 Браузер бота сейчас")


async def relay(m: Message, command: CommandObject, chats: list[int], where: str):
    if not is_owner(m.from_user.id):
        audit.denied()
        return await m.answer("Писать от имени бота могут только владельцы из .env.")
    if m.chat.type != "private":
        return await m.answer("Эта команда работает только в личке с ботом.")
    source, text = m.reply_to_message, (command.args or "").strip()
    if not source and not text:
        return await m.answer(f"Напишите /{command.command} текст — или ответьте /{command.command} на сообщение "
                              f"(фото, видео, файл), и бот перешлёт его {where} от своего имени.")
    if not chats:
        return await m.answer(f"Некому отправить: список пуст ({where}).")
    failed = []
    for chat in chats:
        try:
            if source:
                await m.bot.copy_message(chat, m.chat.id, source.message_id)
            else:
                await m.bot.send_message(chat, text)
        except Exception as e:
            failed.append(chat)
            log.warning("Сообщение от имени бота в %s не доставлено: %s", chat, e)
    log.info("Владелец %s написал от имени бота %s: доставлено %s из %s", m.from_user.id, where,
             len(chats) - len(failed), len(chats))
    note = f"\nНе доставлено: {', '.join(map(str, failed))} (не открывали бота или бот удалён из чата)." if failed else ""
    await m.answer(f"✅ Отправлено {where}: {len(chats) - len(failed)} из {len(chats)}.{note}")


@router.message(Command("say_admins"))
async def cmd_say_admins(m: Message, command: CommandObject):
    admins = sorted(ctx.store.admin_ids(settings.admin_ids) - {m.from_user.id})
    await relay(m, command, admins, "админам в личку")


@router.message(Command("race"))
async def cmd_race(m: Message, command: CommandObject):
    if not await owner_only(m):
        return
    if ctx.race and not ctx.race.done():
        return await m.answer("Эксперимент уже идёт — итог придёт сюда, когда закончится.")
    minutes = bounded(command.args, 30, 5, 120)
    race = PageRace(ctx.monitor.avito, ctx.store, search_url(next(iter(REGIONS))), minutes)
    await m.answer(f"🏁 Запускаю эксперимент на {minutes} мин: третья вкладка перезагружает поиск раз в ~5 с, "
                   "бот сравнивает, кто первым видит новые объявления. Итог пришлю сюда.")

    async def run():
        try:
            text = await race.run()
        except Exception as e:
            log.exception("Эксперимент «перезагрузка» упал")
            text = f"⚠️ Эксперимент прервался: {html.escape(str(e))[:200]}"
        await m.answer(text)

    ctx.race = spawn(run())


@router.message(Command("avito_models"))
async def cmd_avito_models(m: Message):
    try:
        models = await ctx.monitor.evaluation.catalog_models()
    except Exception as e:
        return await m.answer(f"⚠️ Каталог Авито не ответил: {html.escape(str(e))[:200]}")
    unknown = [(label, vid) for label, vid in models if canonical_model(label) not in MODEL_IDS]
    log.info("Модели iPhone в каталоге Авито: %s", "; ".join(f"{label}={vid}" for label, vid in models))
    lines = [f"📱 Моделей iPhone в каталоге Авито: {len(models)}, новых для бота: {len(unknown)}"]
    lines += [f"• {html.escape(label)} — <code>{vid}</code>" for label, vid in unknown]
    await m.answer("\n".join(lines), parse_mode=HTML)


def compare_file(city: str) -> Path:
    return ROOT / "data" / f"compare_{re.sub(r'[^\w-]+', '_', city.lower()).strip('_') or 'city'}.csv"


def compare_text(city: str, rows: list[tuple], stats: dict) -> str:
    if not stats["count"]:
        return f"⚠️ Сравнить с городом «{html.escape(city)}» не удалось: калькулятор не дал ни одной пары оценок."
    rub = lambda x: f"{x:+,.0f} ₽".replace(",", " ")
    verdict = ("✅ Разница меньше 100 ₽ — одна база цен на оба города" if stats["mean_abs"] < 100 else
               "⚠️ Разница 100 ₽ и больше — нужны отдельные цены для города")
    worst = sorted(rows, key=lambda r: -abs((r[5] - r[3]) + (r[6] - r[4])))[:5]
    lines = [f"<b>🏙 {html.escape(CITY_NAME)} ↔ {html.escape(city)}: калькулятор Авито</b>",
             f"Сравнено оценок: {stats['count']}, совпали точно: {stats['same']}",
             f"Средняя разница: {rub(stats['mean'])} (по модулю {abs(stats['mean_abs']):,.0f} ₽)".replace(",", " "),
             f"Самая большая: {stats['max_abs']:,.0f} ₽".replace(",", " "), verdict, "", "Больше всего отличаются:"]
    lines += [f"• {m} {s} ГБ «{c}»: {lo1}–{hi1} → {lo2}–{hi2}" for m, s, c, lo1, hi1, lo2, hi2 in worst]
    return "\n".join(lines)


def why_text(arg: str) -> str:
    arg = arg.strip()
    card_id = arg if number(arg) is not None else item_id(arg)
    if not card_id:
        return "Укажите ссылку или номер объявления: /why https://www.avito.ru/…_1234567890"
    info = ctx.store.listing_info(card_id)
    history = ctx.store.listing_history(card_id)
    if not info and not history:
        return f"Объявления {card_id} нет в базе: бот его не видел или не встречал больше 90 дней."
    lines = [f"<b>🔎 Объявление {card_id}</b>"]
    if info:
        url, model, storage, price, region, seller, seen = info
        lines.append(f"iPhone {html.escape(model or '?')} {storage or '?'} ГБ · {price or '?'} ₽ · {html.escape(region or '?')} · "
                     f"{html.escape(seller or 'продавец не указан')}\nВпервые увидел: {(seen or '?')[:19].replace('T', ' ')}")
    lines += [f"{at[5:16].replace('T', ' ')} — {html.escape(state)}" for at, state in history] or ["Истории пока нет."]
    return "\n".join(lines)


@router.message(Command("why"))
async def cmd_why(m: Message, command: CommandObject):
    await m.answer(why_text(command.args or ""), parse_mode=HTML)


@router.message(Command("compare_city"))
async def cmd_compare_city(m: Message, command: CommandObject):
    if not await owner_only(m):
        return
    if ctx.compare and not ctx.compare.done():
        return await m.answer("Сравнение уже идёт — итог придёт сюда.")
    city = (command.args or "").strip() or "Москва"
    await m.answer(f"🏙 Сравниваю цены калькулятора Авито: {CITY_NAME} и {html.escape(city)} — по всем моделям, "
                   "памяти и состояниям из базы, оба города подряд. Это ~400 запросов, около получаса. Итог пришлю сюда.")

    async def run():
        try:
            text = await compare_report(city)
        except Exception as e:
            return await m.answer(f"⚠️ Сравнение прервалось: {html.escape(str(e))[:200]}")
        await m.answer(text, parse_mode=HTML)

    ctx.compare = spawn(run())


async def compare_report(city: str) -> str:
    try:
        rows = await ctx.monitor.evaluation.compare_cities(city)
    except Exception:
        log.exception("Сравнение городов упало")
        raise
    path = compare_file(city)
    with path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([("model", "storage", "condition", f"{CITY_NAME} min", f"{CITY_NAME} max",
                                  f"{city} min", f"{city} max"), *rows])
    stats = city_gap(rows)
    log.info("Сравнение городов %s/%s: %s, файл %s", CITY_NAME, city, stats, path)
    return compare_text(city, rows, stats)


@router.message(Command("scan"))
async def cmd_scan(m: Message, command: CommandObject):
    if not await owner_only(m):
        return
    if ctx.scan and not ctx.scan.done():
        return await m.answer("Тест уже идёт — итог придёт сюда, когда закончится.")
    if ctx.store.get_state("paused") == "1":
        return await m.answer("Поиск на паузе — сначала /resume, потом /scan.")
    args = (command.args or "").lower().split()
    numbers = [n for n in map(number, args) if n is not None]
    minutes = max(5, min(numbers[0], 120)) if numbers else 30
    private = not ({"все", "all"} & set(args))
    scan = RussiaScan(ctx.monitor, minutes, private=private)
    sellers = "частников" if private else "частников и компаний"
    await m.answer(f"🇷🇺 Запускаю тест на {minutes} мин: поиск по Краснодару стоит, раз в ~3 с смотрю новые объявления "
                   f"{sellers} по всей России. Людям ничего не уходит. Итог пришлю сюда.")

    async def run():
        try:
            text = await scan.run()
        except Exception as e:
            log.exception("Тест поиска по России упал")
            text = f"⚠️ Тест прервался: {html.escape(str(e))[:200]}\n\n{scan.summary()}"
        await m.answer(text)

    ctx.scan = spawn(run())


@router.message(Command("probe"))
async def cmd_probe(m: Message, command: CommandObject):
    if not await owner_only(m):
        return
    if ctx.probe and not ctx.probe.done():
        return await m.answer("Проверка уже идёт — итог придёт сюда.")
    url = avito_url(command.args or "")
    if not url or not item_id(url):
        return await m.answer("Пришлите так: /probe https://www.avito.ru/krasnodar/telefony/..._1234567890")
    probe = ListingProbe(ctx.monitor.avito, ctx.store, url)
    await m.answer(f"🔬 Слежу за объявлением {probe.id}: раз в 5 с открываю его страницу и смотрю, когда оно появится "
                   "в выдаче бота (до 20 мин). Итог пришлю сюда.")

    async def run():
        try:
            text = await probe.run()
        except Exception as e:
            log.exception("Тест объявления упал")
            text = f"⚠️ Проверка прервалась: {html.escape(str(e))[:200]}\n\n{probe.summary()}"
        await m.answer(text)

    ctx.probe = spawn(run())


@router.message(Command("browser"))
async def cmd_browser(m: Message):
    if not await owner_only(m):
        return
    remote = ctx.monitor.remote
    if not remote:
        return await m.answer("Страница браузера выключена: REMOTE_ENABLED=false или занят REMOTE_PORT.")
    if m.chat.type != "private":
        return await m.answer("Ссылку на браузер бота присылаю только в личке — напишите /browser мне в личные сообщения.")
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
    await m.answer(note + "🖥 Браузер бота на 15 минут, поиск на паузе. Войдите в Авито (или решите капчу):\n"
                   + "\n".join(html.escape(u) for u in urls)
                   + "\nСсылка открывается на одном устройстве. После входа — /resume."
                   + browser_hint(urls, remote.port), parse_mode=HTML, disable_web_page_preview=True)


@router.message(Command("browser2"))
async def cmd_browser2(m: Message):
    if not await owner_only(m):
        return
    monitor = ctx.monitor
    remote = monitor.remote
    if not remote:
        return await m.answer("Страница браузера выключена: REMOTE_ENABLED=false или занят REMOTE_PORT.")
    if m.chat.type != "private":
        return await m.answer("Ссылку на браузер бота присылаю только в личке — напишите /browser2 мне в личные сообщения.")
    proxies = list(own_proxies())
    if len(proxies) < 2:
        return await m.answer("Второго прокси нет — второму браузеру не через что работать.")
    lane = next((lane for lane in monitor.lanes[1:] if lane.started), None)
    browser = lane.avito if lane else monitor.lane_browser(proxies[1])
    if not lane:
        try:
            await asyncio.wait_for(browser.start(), START_TIMEOUT)
        except Exception as e:
            log.warning("/browser2: второй браузер не запустился: %s", e)
            with suppress(Exception):
                await browser.close()
            return await m.answer("⚠️ Второй браузер не запустился — попробуйте через минуту.")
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
    await m.answer(note + "🖥 Второй браузер бота (второй прокси) на 15 минут, поиск на паузе. Войдите в Авито — "
                   "со входом второй браузер блокируют реже:\n"
                   + "\n".join(html.escape(u) for u in urls)
                   + "\nСсылка открывается на одном устройстве. После входа — /resume."
                   + browser_hint(urls, remote.port), parse_mode=HTML, disable_web_page_preview=True)


@router.message(Command("emu"))
async def cmd_emu(m: Message):
    if not await owner_only(m):
        return
    remote = ctx.monitor.remote
    if not remote:
        return await m.answer("Страница экрана выключена: REMOTE_ENABLED=false или занят REMOTE_PORT.")
    if m.chat.type != "private":
        return await m.answer("Ссылку на эмулятор присылаю только в личке — напишите /emu мне в личные сообщения.")
    if not android.available() or not await android.online():
        return await m.answer("Эмулятор Android не на связи. Он работает службой android-emu на сервере — попробуйте через пару минут.")
    urls = remote.open(android.AndroidScreen())
    await m.answer("📱 Экран эмулятора Android на 15 минут, поиск не останавливаю. Нажатие — тап, протяжка — свайп, "
                   "удержание — долгое нажатие; кнопка «Обновить» — «Назад». Текст (латиница и цифры) — в поле снизу:\n"
                   + "\n".join(html.escape(u) for u in urls)
                   + "\nСсылка открывается на одном устройстве."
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
        await m.answer("⛔ Авито заблокировал IP этого браузера — меняю IP, это до минуты…")
    try:
        note = await asyncio.wait_for(remote.unblock(browser), 90)
    except Exception as e:
        log.warning("Браузер бота: смена IP при открытии не удалась: %s", type(e).__name__)
        note = STILL_BLOCKED
    log.info("Браузер бота: IP был заблокирован при открытии — %s", note)
    return f"{note}\n"


def browser_hint(urls: list[str], port: int) -> str:
    if any(urlsplit(u).hostname in LOOPBACK_HOSTS for u in urls):
        return ("\n\n🔐 Ссылка откроется только через туннель. На ПК в PowerShell выполните и не закрывайте окно:\n"
                f"<code>ssh -i $HOME\\.ssh\\id_ed25519 -N -L {port}:127.0.0.1:{port} root@{local_ip()}</code>")
    if all(u.startswith("https://") for u in urls):
        return ""
    return "\n\n⚠️ Соединение без шифрования — вводите пароль только из своей домашней сети."


@router.message(Command("check"))
async def cmd_check(m: Message, command: CommandObject):
    url = avito_url(command.args or "")
    if not url:
        return await m.answer("Пришлите: /check https://www.avito.ru/…ссылка_на_объявление")
    await m.answer("🔎 Проверяю объявление…")
    try:
        lines = await asyncio.wait_for(ctx.monitor.explain(url), 90)
    except Exception as e:
        return await m.answer(f"Не удалось проверить: {html.escape(str(e))[:200]}", parse_mode=HTML)
    await m.answer(html.escape("\n".join(lines)), parse_mode=HTML, disable_web_page_preview=True)


def schedule_restart(user_id: int):
    log.warning("Перезапуск по команде от %s", user_id)
    asyncio.get_running_loop().call_later(1, lambda: asyncio.ensure_future(ctx.stop()))


@router.message(Command("restart"))
async def cmd_restart(m: Message):
    if not await owner_only(m):
        return
    await m.answer("♻️ Перезапускаю бота — вернусь через ~30 с.")
    schedule_restart(m.from_user.id)


@router.message(F.text == B_RESTART)
async def cmd_restart_button(m: Message):
    if not await owner_only(m):
        return
    await m.answer("Перезапустить бота? Поиск остановится примерно на 30 секунд.",
                   reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                       InlineKeyboardButton(text="✅ Да, перезапустить", callback_data="rs:yes"),
                       InlineKeyboardButton(text="Отмена", callback_data="rs:no")]]))


@router.callback_query(F.data.startswith("rs:"))
async def cb_restart(c: CallbackQuery):
    if not is_owner(c.from_user.id):
        audit.denied()
        return await c.answer("Перезапускать бота могут только владельцы", show_alert=True)
    confirmed = c.data == "rs:yes"
    if c.message and not isinstance(c.message, InaccessibleMessage):
        with suppress(TelegramBadRequest):
            await c.message.edit_text("♻️ Перезапускаю бота — вернусь через ~30 с." if confirmed else "Перезапуск отменён.")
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


def blocked_user(uid: int) -> bool:
    row = ctx.store.db.execute("SELECT role FROM users WHERE id=?", (uid,)).fetchone()
    return bool(row) and row[0] == "blocked"


@router.message(Command("admins"))
async def cmd_admins(m: Message):
    extra = ctx.store.admins()
    lines = ["<b>👑 Владельцы</b> (из .env, управляют списком):"]
    lines += [f"• <code>{uid}</code>" for uid in sorted(settings.admin_ids)]
    lines.append("<b>🛡 Админы</b> (добавлены через чат):")
    lines += [f"• <code>{uid}</code> {html.escape(name)}" for uid, name in extra.items()] or ["• нет"]
    if is_owner(m.from_user.id):
        lines.append("\nДобавить: ответьте на сообщение человека командой /add_admin или /add_admin ID\n"
                     "Свой ID человек узнаёт командой /myid в личке с ботом.")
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
    return [BotCommand(command="start", description="Открыть приложение"),
            BotCommand(command="myid", description="Мой Telegram ID")]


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
        audit.denied()
        return await m.answer("⛔ Менять список админов могут только владельцы.")
    uid, name = target_user(m, command.args)
    audit.note(target=uid or "")
    if not uid:
        return await m.answer("Ответьте на сообщение человека этой командой или укажите его ID: "
                              f"/{command.command} 123456789")
    if command.command == "add_admin":
        if blocked_user(uid):
            return await m.answer("Человек заблокирован — сначала снимите блок.")
        added = ctx.store.add_admin(uid, name)
        await sync_commands(m.bot, uid, True)
        await m.answer(f"✅ {html.escape(name) or uid} — админ." if added else "Уже админ.", parse_mode=HTML)
    elif uid in settings.admin_ids:
        await m.answer("Владельца из .env удалить через чат нельзя.")
    else:
        removed = ctx.store.remove_admin(uid)
        if removed:
            await sync_commands(m.bot, uid, False)
        await m.answer("🗑 Админ удалён." if removed else "Такого админа нет.")


public_router = Router()


@public_router.message(Command("myid"), F.chat.type == "private")
async def cmd_myid(m: Message):
    await m.answer(f"Ваш ID: <code>{m.from_user.id}</code>", parse_mode=HTML)


DEBUG_LINES = (
    ("<b>🛠 Отладка и управление</b>", False),
    ("/status_here — живой статус в этом чате (обновляется сам), /status_off — выключить", False),
    ("/speed — проверки, блоки, посты, свежесть за час и последние посты", False),
    ("/log 50 — последние строки лога · /errors 60 — ошибки за N минут", False),
    ("/logfile — файл лога", "finance"),
    ("/ip — какой IP видит Авито и есть ли вход в аккаунт", False),
    ("/rotate — сменить IP · /screen — скриншот браузера бота · /browser — войти в Авито в браузере бота", True),
    ("/browser2 — войти в Авито во втором браузере (второй прокси)", True),
    ("/check ссылка — пройдёт ли объявление и почему", False),
    ("/restart — перезапустить бота", True),
    ("/race 30 — эксперимент: перезагрузка страницы поиска раз в ~5 с против JSON, итог в чат", True),
    ("/probe ссылка — тест: когда страница объявления открылась для всех и когда оно попало в выдачу бота", True),
    ("/scan 30 — тест: поиск по всей России вместо Краснодара (сколько объявлений, успевает ли, какие города), итог в чат;\n"
     "/scan 30 все — то же вместе с компаниями", True),
    ("/avito_models — какие модели iPhone есть в каталоге Авито и каких бот ещё не знает", False),
    ("/why ссылка — почему объявление ушло или не ушло людям", False),
    ("/compare_city Москва — сравнить цены калькулятора Авито с другим городом (~полчаса, итог в чат)", True),
    ("/admins — список админов", False),
    ("/autodelete — автоудаление служебных сообщений в вашем чате с ботом", False),
    ("/add_admin (ответом или ID) · /remove_admin — изменить список админов", True),
    ("/add_tester ID [дней] · /remove_tester ID — открыть и закрыть доступ к личной рассылке", True),
    ("/testers — люди с доступом · /me — пройти путь пользователя", False),
    ("/say_admins текст — написать всем админам в личку от имени бота "
     "(ответом на сообщение — переслать фото/видео/файл)", True),
    ("/myid — узнать свой ID (работает у всех)", False))


def debug_help(owner: bool, finance: bool | None = None) -> str:
    finance = owner if finance is None else finance
    return "\n".join(line for line, only in DEBUG_LINES if not only or (finance if only == "finance" else owner))


@router.message(Command("debug"))
async def cmd_debug(m: Message):
    await m.answer(debug_help(is_owner(m.from_user.id), rights.finance(m.from_user.id)), parse_mode=HTML)
