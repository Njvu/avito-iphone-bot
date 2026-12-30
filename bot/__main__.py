import asyncio
import html
import logging
import signal
import time
from contextlib import suppress
from logging.handlers import RotatingFileHandler
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramServerError, TelegramUnauthorizedError
from aiogram.utils.token import TokenValidationError
from aiogram.filters import Command, CommandObject
from aiogram.types import (BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats,
                           BotCommandScopeChat, CallbackQuery, ChatMemberUpdated, InaccessibleMessage, InlineKeyboardButton,
                           InlineKeyboardMarkup, MenuButtonWebApp, Message, ReplyKeyboardRemove, WebAppInfo)

from bot import adminapi, adminpanel, audit, autodelete, control, forget_requests, support, userbase, userbot
from bot.avito import Avito
from bot.captcha import NEW_IMAGE
from bot.android import PushWatch, RetryWatch
from bot.remote import RemoteControl
from bot.tunnel import Tunnel
from bot.visits import Visits
from bot.config import CITY_NAME, ROOT, settings
from bot.db import Store
from bot.models import ALL_MODELS, LINES, canonical_model, line_models
from bot.monitor import BROWSER_PAUSE_KEY, EVAL_ALARM_KEY, Monitor, money
from bot.parser import seller_profiles
from bot.proxies import mask
from bot.evaluation import EVAL_CONDITIONS, SHORT, eval_price
from bot.text import chunk_lines, number
from bot.fanout import Fanout
from bot.flood import FloodGuard
from bot.feed import UserFeed
from bot.users import Users
from bot.cleaner import Cleaner
from bot.market import Market
from bot.matching import CITIES, all_cities_in, joined
from bot.renewals import Renewals
from bot.stock import Stock
from bot.webapp import WebApp
from bot.watchdog import SHUTDOWN_HARD_SEC, Watchdog, exit_after, health, stop_within

router = Router()
router.message.filter(control.from_admin)
router.callback_query.filter(control.callback_from_admin)
audit.watch(router)
store: Store
monitor: Monitor
HTML = "HTML"
SHUTDOWN_DRAIN_SEC = 30
STORAGES = (64, 128, 256, 512, 1024, 2048)
MAX_REPAIR = 10_000_000
SHORT_DESCRIPTION = "Выгодные iPhone с Авито: " + joined(CITIES.values())
DESCRIPTION = (f"🔎 Слежу за Авито {all_cities_in()} и сразу присылаю в личку выгодные iPhone X–18 "
               "по вашим фильтрам: модель, цена, выгода, память, состояние. Нажмите «Старт».")

B_STATUS, B_MODELS, B_MARKET, B_REPAIR = "📊 Статус", "📱 Модели", "💰 Рынок", "🔧 Ремонт"
B_PRICES = "🔄 Цены Авито"
B_PAUSE, B_RESUME, B_HELP, B_STATS = "⏸ Пауза", "▶️ Запуск", "❓ Помощь", "📈 Аналитика"

HELP = f"""<b>🔎 Avito iPhone Bot</b>
Ищет б/у iPhone X–18 на Авито ({CITY_NAME}, частники) и присылает находки людям в личку.
Выгодные помечаются 🔥.

Управление — в приложении, вкладка «Админ».

<b>Команды</b>:
/market 13 Pro 256 — цены калькулятора Авито по модели и памяти
/prices — обновить базу цен калькулятора Авито сейчас (≈25 мин, мониторинг не останавливается)
/repair 13 Pro 9000 4000 — ремонт: экран, крышка
/add 13 Pro, /remove 13 Pro, /add all, /remove all
/debug — отладка: живой статус, логи, ошибки, скорость, смена IP, проверка объявления, админы"""


def private(m: Message) -> bool:
    return m.chat.type == "private"


async def reply(m: Message, text: str, markup=None):
    await m.answer(text, parse_mode=HTML, reply_markup=markup)


def split_model(args: str) -> tuple[str | None, list[str]]:
    tokens = (args or "").split()
    for n in range(len(tokens), 0, -1):
        m = canonical_model(" ".join(tokens[:n]))
        if m:
            return m, tokens[n:]
    return None, tokens


def parse_storage(tok: str) -> int | None:
    t = tok.lower().replace("гб", "").replace("gb", "")
    if t.endswith(("тб", "tb")):
        tb = number(t[:-2], 1, 2)
        return tb * 1024 if tb else None
    if t in ("1", "2"):
        return int(t) * 1024
    gb = number(t)
    return gb if gb in STORAGES else None


def fmt_storage(gb: int) -> str:
    return f"{gb // 1024} ТБ" if gb >= 1024 else f"{gb} ГБ"


def models_kb() -> InlineKeyboardMarkup:
    tracked = set(store.tracked())
    rows, row = [], []
    for model in ALL_MODELS:
        row.append(InlineKeyboardButton(text=("✅ " if model in tracked else "▫️ ") + model, callback_data=f"tg:{model}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="✅ Все", callback_data="tg:*all"),
                 InlineKeyboardButton(text="▫️ Ни одной", callback_data="tg:*none")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def models_text() -> str:
    return f"<b>📱 Отслеживаемые модели</b> ({len(store.tracked())} из {len(ALL_MODELS)})\nНажмите на модель, чтобы включить или выключить."


def thousands(n: int) -> str:
    return f"{n / 1000:.1f}".rstrip("0").rstrip(".").replace(".", ",")


def price_range(low: int, high: int) -> str:
    return f"{low:,}".replace(",", " ") + "–" + money(high)


def eval_lines(model: str, storage: int | None = None, full: bool = False) -> list[str]:
    by_storage: dict[int, dict[str, tuple[int, int]]] = {}
    for s, cond, low, high in store.evals_for(model):
        if not storage or s == storage:
            by_storage.setdefault(s, {})[cond] = (low, high)
    lines = []
    for s, conds in by_storage.items():
        if full:
            lines.append(f"<b>{fmt_storage(s)}</b>")
            lines += [f"  {c}: <b>{price_range(*conds[c])}</b> (ср. {money(eval_price(*conds[c], 'avg'))})"
                      for c in EVAL_CONDITIONS if c in conds]
        else:
            lines.append(f"• {fmt_storage(s)}: " + " · ".join(
                f"{SHORT[c]} {thousands(conds[c][0])}–{thousands(conds[c][1])}" for c in EVAL_CONDITIONS if c in conds))
    return lines


def market_text(model: str, storage: int | None = None) -> str:
    lines = eval_lines(model, storage, full=True)
    title = f"<b>💰 iPhone {html.escape(model)}</b>"
    if not lines:
        return f"{title}\nКалькулятор Авито ещё не оценил эту модель — оценки обновляются раз в сутки."
    return "\n".join([f"{title} — калькулятор Авито, {html.escape(settings.avito_eval_city)}",
                      f"Вилка цен и средняя. Публикуем, если цена ≤ максимум − {money(settings.min_profit)}; ниже минимума — 🔥.", "", *lines])


def market_kb() -> InlineKeyboardMarkup:
    models = store.tracked()
    rows = [[InlineKeyboardButton(text=m, callback_data=f"mk:{m}") for m in models[i:i + 3]]
            for i in range(0, len(models), 3)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def repair_text() -> str:
    lines = ["<b>🔧 Стоимость ремонта</b> (экран / крышка)"]
    for model in store.tracked():
        r = store.get_repair(model)
        lines.append(f"• {model}: " + (f"{money(r[0])} / {money(r[1])}" if r else "не задано"))
    lines.append("\nЗадать: <code>/repair 13 Pro 9000 4000</code>")
    return "\n".join(lines)


def eval_updated_text() -> str:
    updated = store.evals_updated()
    return f"{datetime.fromisoformat(updated):%d.%m %H:%M}" if updated else "—"


def market_status() -> str:
    now = datetime.now()
    text = f"калькулятор Авито, вилок {store.evals_count()} (отл · хор), обновлено {eval_updated_text()}"
    if monitor.evals_stale(now):
        text += " · ⚠️ база старше суток"
    if store.get_state(EVAL_ALARM_KEY) == now.date().isoformat():
        text += "\n⚠️ Ночное обновление цен прошло не до конца"
    since = monitor.evaluation.refresh_since
    if monitor.refreshing and since:
        text += f"\n⏳ Идёт обновление цен с {since:%H:%M}: обновлено {store.evals_since(since)} из ~{store.evals_count()}"
    elif monitor.refreshing or monitor.eval_task and not monitor.eval_task.done():
        text += "\n⏳ Идёт обновление цен"
    return text


def ago(d: datetime | None) -> str:
    if not d:
        return "—"
    sec = int((datetime.now() - d).total_seconds())
    return f"{d:%d.%m %H:%M:%S} ({sec} с назад)" if sec < 120 else f"{d:%d.%m %H:%M:%S} ({sec // 60} мин назад)"


def short_ago(d: datetime | None, now: datetime) -> str:
    if not d:
        return "ещё не было"
    sec = max(0, int((now - d).total_seconds()))
    if sec < 120:
        return f"{sec} с назад"
    return f"{sec // 60} мин назад" if sec < 7200 else f"{sec // 3600} ч назад"


def cities_line() -> str:
    now, seen, scanned = datetime.now(), monitor.status.get("cities") or {}, monitor.scan_cities()
    return "🏙 " + " · ".join(f"{name}: {short_ago(seen.get(region), now) if region in scanned else 'нет поисков'}"
                             for region, name in CITIES.items())


def lanes_lines() -> list[str]:
    now = datetime.now()
    return [f"🛣 Линия {v['n']}: {html.escape(v['proxy'])} · {', '.join(v['cities']) or 'без городов'} · "
            + (f"проверка {short_ago(v['checked'], now)}" if v["checked"] else "проверок ещё не было") + f" · {v['state']}"
            for v in monitor.lanes_view()]


def connection_lines() -> list[str]:
    if len(monitor.lanes) < 2:
        return [f"🌐 Соединение: {html.escape(mask(monitor.avito.proxy))}"]
    return [f"🌐 Соединение: {len(monitor.lanes)} линии параллельно", *lanes_lines()]


def health_now() -> tuple[str, str]:
    now = datetime.now()
    started = now - timedelta(seconds=time.monotonic() - monitor.started)
    return health(monitor.status, now, store.get_state("paused") == "1", float(store.get_state(BROWSER_PAUSE_KEY) or 0),
                  monitor.held(), started)


ACCOUNT = {True: "вход есть", False: "без входа", None: "не определён"}


def account_line() -> str:
    s = monitor.status
    if len(monitor.lanes) < 2:
        return f"👤 Аккаунт Авито: {ACCOUNT.get(s['account'], 'не определён') if 'account' in s else 'ещё не проверен'}"
    return "👤 Аккаунт Авито: " + " · ".join(
        f"линия {lane.n} — {ACCOUNT.get(lane.account, 'не определён') if lane.account_checked else 'ещё не проверен'}"
        for lane in monitor.lanes)


def status_text(private: bool = True) -> str:
    s = monitor.status
    t = lambda d: d.strftime("%d.%m %H:%M") if d else "—"
    lines = [
        "<b>📊 Статус</b>",
        health_now()[1],
        f"🕒 Последняя проверка: {ago(s['last_check'])}",
        cities_line(),
        f"⏱ Ритм: {monitor.rhythm()}",
        f"⛔ Блокировок: {s['blocks']} (последняя: {t(s['last_block'])})",
        *([f"⚠️ Ошибка: {html.escape(s['last_error'] or 'нет')}"] if private else []),
        f"🎯 Постов: за час {store.sent_count(1)}, за сутки {store.sent_count(24)}",
        *([userbot.users_line()] if private else []),
        *([userbot.visits.line()] if private and userbot.visits else []),
        *(connection_lines() if private else []),
        f"💰 Рынок: {market_status()}",
        account_line(),
        f"📱 Моделей: {len(store.tracked())} · 🤖 ИИ: {settings.ai_provider} (сбоев: {s['ai_fail']})",
    ]
    return "\n".join(lines)


STATUS_KB = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔄 Обновить", callback_data="st")]])


@router.message(F.text, lambda m: monitor.captcha.is_reply(m))
async def captcha_answer(m: Message):
    monitor.captcha.answer(m.text)
    await m.answer("⏳ Ввожу символы на Авито…")


@router.callback_query(F.data == "cap:new")
async def cb_captcha_new(c: CallbackQuery):
    monitor.captcha.answer(NEW_IMAGE)
    await c.answer("Запрашиваю другую картинку…")


@router.message(Command("start", "menu"))
@router.message(F.text == "🏠 Панель", F.chat.type == "private")
async def cmd_panel(m: Message):
    if private(m):
        with suppress(Exception):
            temporary = await m.answer("⌛", reply_markup=ReplyKeyboardRemove())
            await m.bot.delete_message(m.chat.id, temporary.message_id)
        markup = InlineKeyboardMarkup(inline_keyboard=[[userbot.app_button()]]) if settings.webapp_url else None
        return await userbot.send_cover(m.bot, m.chat.id, "admin", "Админка — во вкладке «Админ» приложения.", markup)
    await reply(m, HELP)


@router.message(Command("help"))
@router.message(F.text == B_HELP)
async def cmd_help(m: Message):
    await reply(m, HELP)


def channels() -> list[int]:
    return store.channels(settings.group_chat_id)


@router.message(Command("id"))
async def cmd_id(m: Message):
    await reply(m, f"ID этого чата: <code>{m.chat.id}</code>")


@router.message(Command("block", "unblock"))
async def cmd_block(m: Message, command: CommandObject):
    profiles = seller_profiles((command.args or "").strip())
    if not profiles:
        return await reply(m, "Пришлите ссылку на профиль продавца: <code>/block https://www.avito.ru/brands/…</code>")
    if command.command == "block":
        for p in profiles:
            store.add_shop(p, "заблокирован админом")
        return await reply(m, f"⛔ Продавец заблокирован, его объявления больше не публикуются ({len(profiles)} ID).")
    removed = sum(store.remove_shop(p) for p in profiles)
    await reply(m, "✅ Продавец разблокирован." if removed else "Этого продавца нет в чёрном списке.")


@router.my_chat_member()
async def on_added(e: ChatMemberUpdated):
    status = e.new_chat_member.status
    if e.chat.type == "private" and not userbot.users.get(e.from_user.id):
        logging.info("Личный чат без профиля: бот %s", status)
        return
    logging.info("Бот в чате %s (%s, %s): %s, действие от %s", e.chat.title, e.chat.id, e.chat.type,
                 status, e.from_user.id)
    if e.chat.type not in ("group", "supergroup", "channel") or status not in ("member", "administrator"):
        return
    if not control.is_admin(e.from_user.id):
        if e.old_chat_member.status in ("left", "kicked") and e.chat.id not in channels():
            logging.info("Бота добавил в %s (%s) не админ %s — выхожу", e.chat.title, e.chat.id, e.from_user.id)
            with suppress(Exception):
                await e.bot.leave_chat(e.chat.id)
        return


@router.message(Command("list"))
@router.message(F.text == B_MODELS)
async def cmd_list(m: Message):
    await reply(m, models_text(), models_kb())


@router.callback_query(F.data.startswith("tg:"))
async def cb_toggle(c: CallbackQuery):
    key = c.data[3:]
    if key == "*all":
        for x in ALL_MODELS:
            store.add_tracked(x)
    elif key == "*none":
        for x in ALL_MODELS:
            store.remove_tracked(x)
    elif key in store.tracked():
        store.remove_tracked(key)
    elif key in ALL_MODELS:
        store.add_tracked(key)
    if c.message and not isinstance(c.message, InaccessibleMessage):
        with suppress(TelegramBadRequest):
            await c.message.edit_text(models_text(), parse_mode=HTML, reply_markup=models_kb())
    await c.answer("Сохранено")


@router.message(Command("add", "remove"))
async def cmd_add_remove(m: Message, command: CommandObject):
    add = command.command == "add"
    if (command.args or "").strip().lower() == "all":
        for x in ALL_MODELS:
            store.add_tracked(x) if add else store.remove_tracked(x)
        return await reply(m, "✅ Все модели " + ("добавлены" if add else "убраны"))
    model, _ = split_model(command.args)
    if not model:
        return await reply(m, "Не понял модель. Доступны: " + ", ".join(ALL_MODELS))
    store.add_tracked(model) if add else store.remove_tracked(model)
    await reply(m, f"✅ iPhone {model} " + ("добавлен" if add else "убран"))


@router.message(F.text == B_MARKET)
async def btn_market(m: Message):
    await reply(m, "<b>💰 Рынок</b>\nВыберите модель:", market_kb())


@router.callback_query(F.data.startswith("mk:"))
async def cb_market(c: CallbackQuery):
    model = c.data[3:]
    if model in ALL_MODELS and isinstance(c.message, Message):
        await c.message.answer(market_text(model), parse_mode=HTML)
    await c.answer()


@router.message(Command("market"))
async def cmd_market(m: Message, command: CommandObject):
    model, rest = split_model(command.args)
    if not model:
        return await reply(m, "Формат: <code>/market 13 Pro</code> или <code>/market 13 Pro 256</code>")
    storage = parse_storage(rest[0]) if rest else None
    if rest and storage is None:
        return await reply(m, "Память: 64, 128, 256, 512, 1тб, 2тб")
    await reply(m, market_text(model, storage))


@router.message(Command("stats"))
@router.message(F.text == B_STATS)
async def btn_stats(m: Message):
    updated = store.evals_updated()
    if not updated:
        return await reply(m, "📈 Калькулятор Авито ещё не заполнен — оценки появятся в течение часа.")
    lines = [f"<b>📈 Рынок Авито</b> (калькулятор, {html.escape(settings.avito_eval_city)}, "
             f"обновлено {datetime.fromisoformat(updated):%d.%m %H:%M})",
             "вилка цен по состоянию, тыс. ₽: отл · хор", ""]
    for model in store.tracked():
        rows = eval_lines(model)
        if rows:
            lines += [f"<b>📱 iPhone {model}</b>", *rows, ""]
    for chunk in chunk_lines(lines):
        await reply(m, chunk)


@router.message(F.text == B_REPAIR)
async def btn_repair(m: Message):
    await reply(m, repair_text())


@router.message(Command("repair"))
async def cmd_repair(m: Message, command: CommandObject):
    model, rest = split_model(command.args)
    nums = [number("".join(ch for ch in x if "0" <= ch <= "9") or "0", 0, MAX_REPAIR) for x in rest]
    if not model:
        return await reply(m, repair_text())
    if None in nums[:2]:
        return await reply(m, f"Цена ремонта — до {money(MAX_REPAIR)}. Пример: <code>/repair 13 Pro 9000 4000</code>")
    if len(nums) < 2:
        r = store.get_repair(model)
        return await reply(m, f"🔧 iPhone {model}: " + (f"экран {money(r[0])}, крышка {money(r[1])}" if r else "не задан"))
    store.set_repair(model, nums[0], nums[1])
    await reply(m, f"✅ Ремонт iPhone {model}: экран <b>{money(nums[0])}</b>, крышка <b>{money(nums[1])}</b>")


BACKGROUND: set[asyncio.Task] = set()
PRICE_CHATS: set[tuple[int, tuple[int, ...]]] = set()
PRICES_PENDING = "⏳ Обновление базы цен уже запущено — дождитесь итога, потом можно запустить следующее."


def lines_title(lines: tuple[int, ...]) -> str:
    return ", ".join(map(str, lines))


def coverage_text(models: list[str]) -> str:
    return "\n".join(f"• {model}: {count} вилок" if (count := len(store.evals_for(model))) else f"• {model}: Авито не даёт оценку"
                     for model in models)


async def run_price_refresh(bot: Bot, chat_id: int, lines: tuple[int, ...] = ()):
    started = datetime.now()
    models = line_models(lines) if lines else None
    try:
        count = await monitor.refresh_prices(models=models)
        while count is None:
            while monitor.refreshing:
                await asyncio.sleep(10)
            if not models:
                break
            count = await monitor.refresh_prices(models=models)
        mins = max(1, round((datetime.now() - started).total_seconds() / 60))
        done = f"запросов {count}, " if count is not None else ""
        scope = f" для линеек {lines_title(lines)}" if lines else ""
        text = f"✅ База цен{scope} обновлена за {mins} мин: {done}цен в базе {store.evals_count()}."
        await autodelete.send(bot, chat_id, f"{text}\n{coverage_text(models)}" if models else text)
    except Exception as e:
        logging.warning("Обновление базы цен для %s: %s", chat_id, e)
        with suppress(Exception):
            await autodelete.send(bot, chat_id, f"⚠️ Обновление базы цен прервалось: {e}")
    finally:
        PRICE_CHATS.discard((chat_id, lines))


def start_price_refresh(bot: Bot, chat_id: int, lines: tuple[int, ...] = ()) -> bool | None:
    if PRICE_CHATS:
        return None
    busy = monitor.refreshing
    PRICE_CHATS.add((chat_id, lines))
    task = control.spawn(run_price_refresh(bot, chat_id, lines))
    BACKGROUND.add(task)
    task.add_done_callback(BACKGROUND.discard)
    return busy


def parse_lines(args: str | None) -> tuple[int, ...] | None:
    numbers = [number(t) for t in (args or "").replace(",", " ").split()]
    if not all(n in LINES for n in numbers):
        return None
    return tuple(sorted(set(numbers)))


@router.message(Command("prices"))
@router.message(F.text == B_PRICES)
async def cmd_prices(m: Message, command: CommandObject | None = None):
    lines = parse_lines(command.args if command else None)
    if lines is None:
        return await reply(m, f"Формат: /prices — все модели, или /prices 10 18 — только эти линейки "
                              f"(10 — X, XR, XS, XS Max; есть {lines_title(tuple(LINES))}).")
    busy = start_price_refresh(m.bot, m.chat.id, lines)
    if busy is None:
        return await reply(m, PRICES_PENDING)
    if lines:
        note = " Сейчас идёт другое обновление — выбранные начну сразу после него." if busy else ""
        return await reply(m, f"🔄 Обновляю базу цен для линеек {lines_title(lines)}: {', '.join(line_models(lines))} — "
                              f"все города, вся память, «отличное» и «хорошее». Это несколько минут.{note} Пришлю итог.")
    if busy:
        return await reply(m, "⏳ База цен уже обновляется, дождитесь сообщения о завершении.")
    await reply(m, "🔄 Обновляю базу цен по калькулятору Авито: все модели, память и состояния.\n"
                   "Это около 25 минут, мониторинг идёт параллельно. Пришлю сообщение, когда закончу.")


@router.message(Command("pause", "resume"))
@router.message(F.text.in_({B_PAUSE, B_RESUME}))
async def cmd_pause(m: Message):
    pause = m.text in (B_PAUSE,) or (m.text or "").startswith("/pause")
    audit.note(action="Пауза поиска" if pause else "Запуск поиска")
    if pause and store.get_state("paused") != "1":
        store.set_state(control.MAINTENANCE_KEY, "")
    store.set_state("paused", "1" if pause else "0")
    store.set_state(BROWSER_PAUSE_KEY, "")
    if not pause:
        control.close_browser()
    await reply(m, "⏸ Мониторинг на паузе" if pause else "▶️ Мониторинг запущен")
    if pause and not control.is_owner(m.from_user.id):
        return
    if pause:
        return await m.answer(control.maintenance_question(), reply_markup=control.maintenance_kb())
    if note := await control.announce_resumed(m.bot, m.from_user.id):
        await reply(m, note)


@router.callback_query(F.data.startswith("mt:"))
async def cb_maintenance(c: CallbackQuery):
    if not control.is_owner(c.from_user.id):
        audit.denied()
        return await c.answer("Объявлять о технических работах могут только владельцы", show_alert=True)
    shown = c.message and not isinstance(c.message, InaccessibleMessage)
    if c.data in (control.WHO_ALL, control.WHO_ADMINS):
        everyone = c.data == control.WHO_ALL
        if shown:
            with suppress(TelegramBadRequest):
                await c.message.edit_text(control.maintenance_question(everyone), reply_markup=control.maintenance_kb(everyone))
        return await c.answer()
    choice = control.maintenance_choice(c.data[3:])
    if choice is None:
        return await c.answer()
    minutes, everyone = choice
    if minutes < 0:
        text = "🔕 Пауза без объявления."
    elif store.get_state("paused") != "1":
        text = "Мониторинг уже запущен — объявлять не нужно."
    elif control.maintenance_audience():
        text = "О технических работах уже сообщил. При запуске сообщу о возобновлении."
    else:
        text = await control.announce_maintenance(c.bot, minutes, c.from_user.id, everyone)
    if shown:
        with suppress(TelegramBadRequest):
            await c.message.edit_text(text)
    await c.answer()


@router.message(Command("status"))
@router.message(F.text == B_STATUS)
async def cmd_status(m: Message):
    await reply(m, status_text(private(m)), STATUS_KB)


@router.callback_query(F.data == "st")
async def cb_status(c: CallbackQuery):
    try:
        await c.message.edit_text(status_text(c.message.chat.type == "private"), parse_mode=HTML, reply_markup=STATUS_KB)
    except Exception:
        pass
    await c.answer("Обновлено")


service_router = Router()


@service_router.message(F.migrate_to_chat_id)
@service_router.message(F.migrate_from_chat_id)
async def on_migrated(m: Message):
    old, new = (m.chat.id, m.migrate_to_chat_id) if m.migrate_to_chat_id else (m.migrate_from_chat_id, m.chat.id)
    if store.replace_channel(old, new, settings.group_chat_id):
        logging.info("Группа %s стала супергруппой %s, рассылка перенесена", old, new)


debug_router = Router()


@debug_router.message()
async def unhandled(m: Message):
    logging.debug("Необработанное сообщение: chat=%s from=%s", m.chat.id, m.from_user and m.from_user.id)


async def setup_bot_profile(bot: Bot):
    user_cmds = [BotCommand(command="start", description="Меню"),
                 BotCommand(command="terms", description="Условия подписки"),
                 BotCommand(command="paysupport", description="Вопрос по оплате"),
                 BotCommand(command="myid", description="Мой Telegram ID")]
    try:
        await bot.set_my_commands(user_cmds, scope=BotCommandScopeAllPrivateChats())
        for uid in store.admin_ids(settings.admin_ids):
            with suppress(TelegramBadRequest):
                await bot.set_my_commands(control.commands_for(uid), scope=BotCommandScopeChat(chat_id=uid))
        await bot.delete_my_commands(scope=BotCommandScopeAllGroupChats())
        userbot.bot_name = (await bot.get_me()).username or ""
        if settings.webapp_url:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Приложение", web_app=WebAppInfo(url=userbot.app_url())))
        await bot.set_my_short_description(SHORT_DESCRIPTION)
        await bot.set_my_description(DESCRIPTION)
    except Exception as e:
        logging.warning("Не удалось обновить профиль бота: %s", e)


NO_TOKEN = ("Не задан BOT_TOKEN в .env — получите токен у @BotFather и впишите его.\n"
            "BOT_TOKEN is not set in .env — get a token from @BotFather and put it there.")
BAD_TOKEN = ("Неверный BOT_TOKEN в .env — проверьте токен у @BotFather.\n"
             "BOT_TOKEN in .env is invalid — check the token with @BotFather.")
NO_TELEGRAM = ("Нет связи с Telegram (api.telegram.org): %s — поиск и сайт работают, к Telegram подключусь, "
               "когда он ответит. Если Telegram заблокирован, укажите прокси TG_PROXY в .env (например socks5://127.0.0.1:10808). / "
               "Cannot reach Telegram: %s — search and site keep running; if Telegram is blocked, set TG_PROXY in .env.")
TG_CHECK_SEC = 30
TG_RETRY_SEC = 30
TG_DOWN = (TelegramNetworkError, TelegramServerError, asyncio.TimeoutError, OSError)


def telegram_session() -> AiohttpSession:
    if settings.tg_api_url:
        return AiohttpSession(api=TelegramAPIServer.from_base(settings.tg_api_url))
    return AiohttpSession(proxy=settings.tg_proxy) if settings.tg_proxy else AiohttpSession()


def make_bot() -> Bot:
    token = settings.bot_token
    if not token or "your-token" in token or "ваш-токен" in token:
        raise SystemExit(NO_TOKEN)
    session = telegram_session()
    try:
        return Bot(token, session=session)
    except TokenValidationError:
        raise SystemExit(BAD_TOKEN) from None


async def wait_telegram(bot: Bot, stop: asyncio.Event) -> bool:
    loop = asyncio.get_running_loop()
    signals = (signal.SIGTERM, signal.SIGINT)
    for sig in signals:
        with suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    failed = 0
    try:
        while not stop.is_set():
            try:
                me = await asyncio.wait_for(bot.me(), TG_CHECK_SEC)
            except TelegramUnauthorizedError:
                raise SystemExit(BAD_TOKEN) from None
            except TG_DOWN as e:
                failed += 1
                if failed == 1:
                    logging.warning(NO_TELEGRAM, type(e).__name__, type(e).__name__)
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), TG_RETRY_SEC)
                continue
            if failed:
                logging.info("Telegram снова отвечает после %s неудачных попыток: бот @%s", failed, me.username)
            else:
                logging.info("Telegram: бот @%s", me.username)
            return True
        return False
    finally:
        for sig in signals:
            with suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(sig)


async def start_remote(avito: Avito) -> RemoteControl | None:
    if not settings.remote_enabled:
        return None
    remote = RemoteControl(avito, settings.remote_host, settings.remote_port, settings.public_url,
                           settings.captcha_wait_min + 5)
    try:
        await remote.start()
    except OSError as e:
        logging.warning("Порт %s занят — страница капчи отключена (смените REMOTE_PORT). "
                        "Port %s is busy — captcha page disabled (change REMOTE_PORT): %s",
                        settings.remote_port, settings.remote_port, e)
        return None
    return remote


async def keep_running(job, name: str):
    while True:
        try:
            await job()
        except Exception:
            logging.exception("%s остановился, перезапуск через 30 с", name)
        await asyncio.sleep(30)


class OneLineFormatter(logging.Formatter):
    def formatMessage(self, record: logging.LogRecord) -> str:
        return super().formatMessage(record).replace("\r", "").replace("\n", "\n    ")

    def format(self, record: logging.LogRecord) -> str:
        return audit.redact(super().format(record))


QUIET_LOGGERS = ("httpx", "aiogram.event")


def quiet_loggers() -> None:
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


async def main():
    handlers = [logging.StreamHandler(), RotatingFileHandler(control.LOG, maxBytes=5_000_000, backupCount=control.LOG_BACKUPS, encoding="utf-8")]
    for handler in handlers:
        handler.setFormatter(OneLineFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=handlers)
    quiet_loggers()
    bot = make_bot()
    try:
        await serve(bot)
    finally:
        await bot.session.close()


async def serve(bot: Bot):
    global store, monitor
    if not settings.admin_ids:
        logging.warning("ADMIN_IDS пуст: напишите боту /myid и впишите ID в .env. / "
                        "ADMIN_IDS is empty: send /myid to the bot and put the ID into .env.")
    store = Store(settings.db_path)
    users_store = Users(store.db)
    userbot.setup(users_store, lambda: store.admin_ids(settings.admin_ids))
    userbot.visits = Visits(store.db)
    avito = Avito()
    await avito.start()
    remote = await start_remote(avito)
    tunnel = None
    if remote and settings.tunnel == "cloudflared":
        tunnel = Tunnel(settings.cloudflared_path, settings.remote_port, lambda url: setattr(remote, "tunnel_url", url))
        await tunnel.start()
    monitor = Monitor(bot, store, avito, remote)
    if remote:
        remote.renew = monitor._rotate_by_link
    fanout = Fanout(bot, on_forbidden=lambda uid: users_store.set_paused(uid, True))
    monitor.feed = UserFeed(monitor, users_store, fanout,
                            lambda: store.admin_ids(settings.admin_ids))
    cleaner = Cleaner(users_store, fanout, store)
    dp = Dispatcher()
    stopping = asyncio.Event()

    async def stop():
        stopping.set()
        with suppress(RuntimeError):
            await dp.stop_polling()

    control.setup(store, monitor, status_text, stop, users_store.reachable_ids)
    bot.session.middleware(adminpanel.TrackReplies())
    dp.update.outer_middleware(adminpanel.admin_scope)
    flood = FloodGuard(standing=userbot.standing)
    dp.message.outer_middleware(flood)
    dp.callback_query.outer_middleware(flood)
    adminapi.hooks.update(status=status_text, market_status=market_status, refresh_prices=start_price_refresh, health=health_now)
    dp.include_router(adminpanel.router)
    dp.include_router(control.router)
    dp.include_router(forget_requests.router)
    dp.include_router(router)
    dp.include_router(userbase.router)
    dp.include_router(userbot.admin_router)
    dp.include_router(userbot.router)
    dp.include_router(control.public_router)
    dp.include_router(service_router)
    dp.include_router(debug_router)
    tasks = [asyncio.create_task(keep_running(monitor.run, "Мониторинг")),
             asyncio.create_task(keep_running(cleaner.run, "Автоудаление")),
             asyncio.create_task(keep_running(Renewals(bot).run, "Подписки")),
             asyncio.create_task(keep_running(WebApp(bot, Market(store.db, CITIES, settings.avito_eval_city), Stock(store.db)).run, "Приложение")),
             asyncio.create_task(keep_running(Watchdog(monitor, store, stop).run, "Сторож")),
             asyncio.create_task(keep_running(lambda: control.live_status_loop(bot), "Живой статус")),
             asyncio.create_task(keep_running(lambda: userbot.access_watch(bot), "Сроки доступа")),
             asyncio.create_task(keep_running(audit.retention_loop, "Журнал")),
             asyncio.create_task(keep_running(lambda: support.notices_loop(bot), "Поддержка")),
             asyncio.create_task(keep_running(lambda: autodelete.loop(bot, userbot.tickets.drop_notices), "Служебные сообщения")),
             asyncio.create_task(keep_running(PushWatch().run, "Пуши Авито")),
             asyncio.create_task(keep_running(RetryWatch().run, "Повтор в Авито"))]
    try:
        if await wait_telegram(bot, stopping) and not stopping.is_set():
            await setup_bot_profile(bot)
            await dp.start_polling(bot, close_bot_session=False)
    finally:
        exit_after(SHUTDOWN_HARD_SEC)
        for task in tasks:
            task.cancel()
        await stop_within(asyncio.gather(*tasks, return_exceptions=True), "фоновые задачи")
        await stop_within(monitor.drain(), "проверка объявлений", SHUTDOWN_DRAIN_SEC)
        jobs = {*monitor.pending, *monitor.background, *([monitor.eval_task] if monitor.eval_task else [])}
        for task in jobs:
            task.cancel()
        await stop_within(asyncio.gather(*jobs, return_exceptions=True), "фоновые проверки и обновление цен")
        if tunnel:
            await stop_within(tunnel.stop(), "туннель")
        if remote:
            await stop_within(remote.stop(), "страница капчи")
        await stop_within(monitor.close_lanes(), "браузер второй линии")
        await stop_within(avito.close(), "браузер")


if __name__ == "__main__":
    (ROOT / "data").mkdir(exist_ok=True)
    asyncio.run(main())
