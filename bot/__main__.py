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
                           InlineKeyboardMarkup, MenuButtonWebApp, Message, WebAppInfo)

from bot import adminapi, adminpanel, autodelete, control, i18n, userbot
from bot.avito import Avito
from bot.captcha import NEW_IMAGE
from bot.i18n import shown, tr
from bot.remote import RemoteControl
from bot.config import ROOT, settings
from bot.db import Store
from bot.models import ALL_MODELS, LINES, canonical_model, line_models
from bot.monitor import BROWSER_PAUSE_KEY, EVAL_ALARM_KEY, Monitor, money
from bot.parser import seller_profiles
from bot.proxies import mask
from bot.evaluation import EVAL_CONDITIONS, SHORT, eval_price
from bot.text import chunk_lines, number, redact
from bot.fanout import Fanout
from bot.flood import FloodGuard
from bot.feed import UserFeed
from bot.users import Users
from bot.cleaner import Cleaner
from bot.market import Market
from bot.matching import CITIES, all_cities, all_cities_in, city_name
from bot.webapp import WebApp
from bot.watchdog import SHUTDOWN_HARD_SEC, Watchdog, exit_after, health, stop_within

router = Router()
router.message.filter(control.from_admin)
router.callback_query.filter(control.callback_from_admin)
store: Store
monitor: Monitor
HTML = "HTML"
SHUTDOWN_DRAIN_SEC = 30
STORAGES = (64, 128, 256, 512, 1024, 2048)
MAX_REPAIR = 10_000_000


def short_description() -> str:
    return tr("Выгодные iPhone с Авито: {0}", all_cities())


def description() -> str:
    return tr("🔎 Слежу за Авито {0} и сразу присылаю в личку выгодные iPhone X–18 "
              "по вашим фильтрам: модель, цена, выгода, память, состояние. Нажмите «Старт».", all_cities_in())



B_STATUS, B_MODELS, B_MARKET, B_REPAIR = "📊 Статус", "📱 Модели", "💰 Рынок", "🔧 Ремонт"
B_PRICES = "🔄 Цены Авито"
B_PAUSE, B_RESUME, B_HELP, B_STATS = "⏸ Пауза", "▶️ Запуск", "❓ Помощь", "📈 Аналитика"


HELP = """<b>🔎 iPhone Finder</b>
Ищет б/у iPhone X–18 на Авито ({0}, частники) и присылает находки в личку.
Города, модели, цены и остальные настройки меняются в приложении.

<b>Команды</b>:
/status — что сейчас делает поиск
/pause, /resume — остановить и запустить поиск
/market 13 Pro 256 — цены калькулятора Авито по модели и памяти
/prices — обновить базу цен калькулятора Авито сейчас (около 25 минут, поиск не останавливается)
/repair 13 Pro 9000 4000 — ремонт: экран, крышка
/add 13 Pro, /remove 13 Pro, /add all, /remove all — какие модели искать для групп
/debug — остальное: логи, ошибки, смена IP, вход в Авито, проверка объявления, доступ для других
/lang en, /lang ru — язык бота и приложения"""


def help_text() -> str:
    return tr(HELP, all_cities())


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
    return tr("{0} ТБ", gb // 1024) if gb >= 1024 else tr("{0} ГБ", gb)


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
    rows.append([InlineKeyboardButton(text=tr("✅ Все"), callback_data="tg:*all"),
                 InlineKeyboardButton(text=tr("▫️ Ни одной"), callback_data="tg:*none")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def models_text() -> str:
    return tr("<b>📱 Отслеживаемые модели</b> ({0} из {1})\nНажмите на модель, чтобы включить или выключить.", len(store.tracked()), len(ALL_MODELS))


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
            lines += [tr("  {0}: <b>{1}</b> (ср. {2})", tr(c), price_range(*conds[c]), money(eval_price(*conds[c], 'avg')))
                      for c in EVAL_CONDITIONS if c in conds]
        else:
            lines.append(f"• {fmt_storage(s)}: " + " · ".join(
                f"{tr(SHORT[c])} {thousands(conds[c][0])}–{thousands(conds[c][1])}" for c in EVAL_CONDITIONS if c in conds))
    return lines


def market_text(model: str, storage: int | None = None) -> str:
    lines = eval_lines(model, storage, full=True)
    title = f"<b>💰 iPhone {html.escape(model)}</b>"
    if not lines:
        return tr("{0}\nКалькулятор Авито ещё не оценил эту модель — оценки обновляются раз в сутки.", title)
    return "\n".join([tr("{0} — калькулятор Авито, {1}", title, html.escape(city_name(settings.avito_eval_city))),
                      tr("Вилка цен и средняя. Публикуем, если цена ≤ максимум − {0}; ниже минимума — 🔥.", money(settings.min_profit)), "", *lines])


def market_kb() -> InlineKeyboardMarkup:
    models = store.tracked()
    rows = [[InlineKeyboardButton(text=m, callback_data=f"mk:{m}") for m in models[i:i + 3]]
            for i in range(0, len(models), 3)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def repair_text() -> str:
    lines = [tr("<b>🔧 Стоимость ремонта</b> (экран / крышка)")]
    for model in store.tracked():
        r = store.get_repair(model)
        lines.append(f"• {model}: " + (f"{money(r[0])} / {money(r[1])}" if r else tr("не задано")))
    lines.append(tr("\nЗадать: <code>/repair 13 Pro 9000 4000</code>"))
    return "\n".join(lines)


def eval_updated_text() -> str:
    updated = store.evals_updated()
    return f"{datetime.fromisoformat(updated):%d.%m %H:%M}" if updated else "—"


def market_status() -> str:
    now = datetime.now()
    text = tr("калькулятор Авито, вилок {0} (отл · хор), обновлено {1}", store.evals_count(), eval_updated_text())
    if monitor.evals_stale(now):
        text += tr(" · ⚠️ база старше суток")
    if store.get_state(EVAL_ALARM_KEY) == now.date().isoformat():
        text += tr("\n⚠️ Ночное обновление цен прошло не до конца")
    since = monitor.evaluation.refresh_since
    if monitor.refreshing and since:
        text += tr("\n⏳ Идёт обновление цен с {0:%H:%M}: обновлено {1} из ~{2}", since, store.evals_since(since), store.evals_count())
    elif monitor.refreshing or monitor.eval_task and not monitor.eval_task.done():
        text += tr("\n⏳ Идёт обновление цен")
    return text


def ago(d: datetime | None) -> str:
    if not d:
        return "—"
    sec = int((datetime.now() - d).total_seconds())
    return tr("{0:%d.%m %H:%M:%S} ({1} с назад)", d, sec) if sec < 120 else tr("{0:%d.%m %H:%M:%S} ({1} мин назад)", d, sec // 60)


def short_ago(d: datetime | None, now: datetime) -> str:
    if not d:
        return tr("ещё не было")
    sec = max(0, int((now - d).total_seconds()))
    if sec < 120:
        return tr("{0} с назад", sec)
    return tr("{0} мин назад", sec // 60) if sec < 7200 else tr("{0} ч назад", sec // 3600)


def cities_line() -> str:
    now, seen, scanned = datetime.now(), monitor.status.get("cities") or {}, monitor.scan_cities()
    return "🏙 " + " · ".join(f"{city_name(name)}: {short_ago(seen.get(region), now) if region in scanned else tr("нет поисков")}"
                             for region, name in CITIES.items())


def lanes_lines() -> list[str]:
    now = datetime.now()
    return [tr("🛣 Линия {0}: {1} · {2} · ", v['n'], html.escape(shown(v['proxy'])), ', '.join(map(city_name, v['cities'])) or tr("без городов"))
            + (tr("проверка {0}", short_ago(v['checked'], now)) if v["checked"] else tr("проверок ещё не было")) + f" · {v['state']}"
            for v in monitor.lanes_view()]


def connection_lines() -> list[str]:
    if len(monitor.lanes) < 2:
        return [tr("🌐 Соединение: {0}", html.escape(shown(mask(monitor.avito.proxy))))]
    return [tr("🌐 Соединение: {0} линии параллельно", len(monitor.lanes)), *lanes_lines()]


def health_now() -> tuple[str, str]:
    now = datetime.now()
    started = now - timedelta(seconds=time.monotonic() - monitor.started)
    return health(monitor.status, now, store.get_state("paused") == "1", float(store.get_state(BROWSER_PAUSE_KEY) or 0),
                  started)


ACCOUNT = {True: "вход есть", False: "без входа", None: "не определён"}


def account_line() -> str:
    s = monitor.status
    if len(monitor.lanes) < 2:
        return tr("👤 Аккаунт Авито: {0}", tr(ACCOUNT.get(s['account'], ACCOUNT[None])) if 'account' in s else tr("ещё не проверен"))
    return tr("👤 Аккаунт Авито: ") + " · ".join(
        tr("линия {0} — {1}", lane.n, tr(ACCOUNT.get(lane.account, ACCOUNT[None])) if lane.account_checked else tr("ещё не проверен"))
        for lane in monitor.lanes)


def status_text(private: bool = True) -> str:
    s = monitor.status
    t = lambda d: d.strftime("%d.%m %H:%M") if d else "—"
    lines = [
        tr("<b>📊 Статус</b>"),
        health_now()[1],
        tr("🕒 Последняя проверка: {0}", ago(s['last_check'])),
        cities_line(),
        tr("⏱ Ритм: {0}", monitor.rhythm()),
        tr("⛔ Блокировок: {0} (последняя: {1})", s['blocks'], t(s['last_block'])),
        *([tr("⚠️ Ошибка: {0}", html.escape(shown(s['last_error']) if s['last_error'] else tr("нет")))] if private else []),
        tr("🎯 Постов: за час {0}, за сутки {1}", store.sent_count(1), store.sent_count(24)),
        *([userbot.users_line()] if private and userbot.users else []),
        *(connection_lines() if private else []),
        tr("💰 Рынок: {0}", market_status()),
        account_line(),
        tr("📱 Моделей: {0} · 🤖 ИИ: {1} (сбоев: {2})", len(store.tracked()), settings.ai_provider, s['ai_fail']),
    ]
    return "\n".join(lines)


def status_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr("🔄 Обновить"), callback_data="st")]])


@router.message(F.text, lambda m: monitor.captcha.is_reply(m))
async def captcha_answer(m: Message):
    monitor.captcha.answer(m.text)
    await m.answer(tr("⏳ Ввожу символы на Авито…"))


@router.callback_query(F.data == "cap:new")
async def cb_captcha_new(c: CallbackQuery):
    monitor.captcha.answer(NEW_IMAGE)
    await c.answer(tr("Запрашиваю другую картинку…"))


@router.message(Command("start", "menu"))
async def cmd_start(m: Message):
    uid = m.from_user.id
    if not private(m):
        return await reply(m, help_text())
    userbot.users.touch(uid, m.from_user.full_name, m.from_user.username or "")
    await userbot.clear_service(m, uid)
    await userbot.send_cover(m.bot, uid, "welcome", userbot.welcome_text(), userbot.app_markup())


@router.message(Command("help"))
@router.message(F.text == B_HELP)
async def cmd_help(m: Message):
    await reply(m, help_text())


def channels() -> list[int]:
    return store.channels(settings.group_chat_id)


@router.message(Command("id"))
async def cmd_id(m: Message):
    await reply(m, tr("ID этого чата: <code>{0}</code>", m.chat.id))


@router.message(Command("block", "unblock"))
async def cmd_block(m: Message, command: CommandObject):
    profiles = seller_profiles((command.args or "").strip())
    if not profiles:
        return await reply(m, tr("Пришлите ссылку на профиль продавца: <code>/block https://www.avito.ru/brands/…</code>"))
    if command.command == "block":
        for p in profiles:
            store.add_shop(p, "заблокирован админом")
        return await reply(m, tr("⛔ Продавец заблокирован, его объявления больше не публикуются ({0} ID).", len(profiles)))
    removed = sum(store.remove_shop(p) for p in profiles)
    await reply(m, tr("✅ Продавец разблокирован.") if removed else tr("Этого продавца нет в чёрном списке."))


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
    await c.answer(tr("Сохранено"))


@router.message(Command("add", "remove"))
async def cmd_add_remove(m: Message, command: CommandObject):
    add = command.command == "add"
    if (command.args or "").strip().lower() == "all":
        for x in ALL_MODELS:
            store.add_tracked(x) if add else store.remove_tracked(x)
        return await reply(m, tr("✅ Все модели ") + (tr("добавлены") if add else tr("убраны")))
    model, _ = split_model(command.args)
    if not model:
        return await reply(m, tr("Не понял модель. Доступны: ") + ", ".join(ALL_MODELS))
    store.add_tracked(model) if add else store.remove_tracked(model)
    await reply(m, f"✅ iPhone {model} " + (tr("добавлен") if add else tr("убран")))


@router.message(F.text == B_MARKET)
async def btn_market(m: Message):
    await reply(m, tr("<b>💰 Рынок</b>\nВыберите модель:"), market_kb())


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
        return await reply(m, tr("Формат: <code>/market 13 Pro</code> или <code>/market 13 Pro 256</code>"))
    storage = parse_storage(rest[0]) if rest else None
    if rest and storage is None:
        return await reply(m, tr("Память: 64, 128, 256, 512, 1тб, 2тб"))
    await reply(m, market_text(model, storage))


@router.message(Command("stats"))
@router.message(F.text == B_STATS)
async def btn_stats(m: Message):
    updated = store.evals_updated()
    if not updated:
        return await reply(m, tr("📈 Калькулятор Авито ещё не заполнен — оценки появятся в течение часа."))
    lines = [tr("<b>📈 Рынок Авито</b> (калькулятор, {0}, обновлено {1:%d.%m %H:%M})", html.escape(city_name(settings.avito_eval_city)), datetime.fromisoformat(updated)),
             tr("вилка цен по состоянию, тыс. ₽: отл · хор"), ""]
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
        return await reply(m, tr("Цена ремонта — до {0}. Пример: <code>/repair 13 Pro 9000 4000</code>", money(MAX_REPAIR)))
    if len(nums) < 2:
        r = store.get_repair(model)
        return await reply(m, f"🔧 iPhone {model}: " + (tr("экран {0}, крышка {1}", money(r[0]), money(r[1])) if r else tr("не задан")))
    store.set_repair(model, nums[0], nums[1])
    await reply(m, tr("✅ Ремонт iPhone {0}: экран <b>{1}</b>, крышка <b>{2}</b>", model, money(nums[0]), money(nums[1])))


BACKGROUND: set[asyncio.Task] = set()
PRICE_CHATS: set[tuple[int, tuple[int, ...]]] = set()
PRICES_PENDING = "⏳ Обновление базы цен уже запущено — дождитесь итога, потом можно запустить следующее."


def lines_title(lines: tuple[int, ...]) -> str:
    return ", ".join(map(str, lines))


def coverage_text(models: list[str]) -> str:
    return "\n".join(tr("• {0}: {1} вилок", model, count) if (count := len(store.evals_for(model))) else tr("• {0}: Авито не даёт оценку", model)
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
        done = tr("запросов {0}, ", count) if count is not None else ""
        scope = tr(" для линеек {0}", lines_title(lines)) if lines else ""
        text = tr("✅ База цен{0} обновлена за {1} мин: {2}цен в базе {3}.", scope, mins, done, store.evals_count())
        await autodelete.send(bot, chat_id, f"{text}\n{coverage_text(models)}" if models else text)
    except Exception as e:
        logging.warning("Обновление базы цен для %s: %s", chat_id, e)
        with suppress(Exception):
            await autodelete.send(bot, chat_id, tr("⚠️ Обновление базы цен прервалось: {0}", shown(e)))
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
        return await reply(m, tr("Формат: /prices — все модели, или /prices 10 18 — только эти линейки (10 — X, XR, XS, XS Max; "
                                 "есть {0}).",
                                 lines_title(tuple(LINES))))
    busy = start_price_refresh(m.bot, m.chat.id, lines)
    if busy is None:
        return await reply(m, tr(PRICES_PENDING))
    if lines:
        note = tr(" Сейчас идёт другое обновление — выбранные начну сразу после него.") if busy else ""
        return await reply(m, tr("🔄 Обновляю базу цен для линеек {0}: {1} — все города, вся память, «отличное» и «хорошее». Это "
                                 "несколько минут.{2} Пришлю итог.",
                                 lines_title(lines), ', '.join(line_models(lines)), note))
    if busy:
        return await reply(m, tr("⏳ База цен уже обновляется, дождитесь сообщения о завершении."))
    await reply(m, tr("🔄 Обновляю базу цен по калькулятору Авито: все модели, память и состояния.\nЭто около 25 минут, "
                      "мониторинг идёт параллельно. Пришлю сообщение, когда закончу."))


@router.message(Command("pause", "resume"))
@router.message(F.text.in_({B_PAUSE, B_RESUME}))
async def cmd_pause(m: Message):
    pause = m.text == B_PAUSE or (m.text or "").startswith("/pause")
    adminapi.set_paused(pause, m.from_user.id)
    await reply(m, tr("⏸ Поиск на паузе") if pause else tr("▶️ Поиск запущен"))


@router.message(Command("status"))
@router.message(F.text == B_STATUS)
async def cmd_status(m: Message):
    await reply(m, status_text(private(m)), status_kb())


@router.callback_query(F.data == "st")
async def cb_status(c: CallbackQuery):
    try:
        await c.message.edit_text(status_text(c.message.chat.type == "private"), parse_mode=HTML, reply_markup=status_kb())
    except Exception:
        pass
    await c.answer(tr("Обновлено"))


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
    try:
        await bot.set_my_commands([BotCommand(command="start", description=tr("Меню")), BotCommand(command="myid", description=tr("Мой Telegram ID"))],
                                  scope=BotCommandScopeAllPrivateChats())
        for uid in store.admin_ids(settings.admin_ids):
            with suppress(TelegramBadRequest):
                await bot.set_my_commands(control.commands_for(uid), scope=BotCommandScopeChat(chat_id=uid))
        await bot.delete_my_commands(scope=BotCommandScopeAllGroupChats())
        if settings.webapp_url:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text=tr("Приложение"), web_app=WebAppInfo(url=userbot.app_url())))
        await bot.set_my_short_description(short_description())
        await bot.set_my_description(description())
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
        return redact(super().format(record))


QUIET_LOGGERS = ("httpx", "aiogram.event")


def quiet_loggers() -> None:
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


async def main():
    handlers = [logging.StreamHandler(), RotatingFileHandler(control.LOG, maxBytes=5_000_000, backupCount=control.LOG_BACKUPS, encoding="utf-8")]
    for handler in handlers:
        handler.setFormatter(OneLineFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler.addFilter(i18n.LogLanguage())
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
    i18n.use(store.get_state(i18n.KEY))
    users_store = Users(store.db)
    userbot.setup(users_store, lambda: store.admin_ids(settings.admin_ids))
    avito = Avito()
    await avito.start()
    remote = await start_remote(avito)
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

    control.setup(store, monitor, status_text, stop)
    bot.session.middleware(adminpanel.TrackReplies())
    dp.update.outer_middleware(adminpanel.admin_scope)
    flood = FloodGuard()
    dp.message.outer_middleware(flood)
    dp.callback_query.outer_middleware(flood)
    adminapi.hooks.update(status=status_text, market_status=market_status, refresh_prices=start_price_refresh, health=health_now)
    control.ctx.language_changed = lambda: control.spawn(setup_bot_profile(bot))
    dp.include_router(control.router)
    dp.include_router(router)
    dp.include_router(control.public_router)
    dp.include_router(userbot.router)
    dp.include_router(service_router)
    dp.include_router(debug_router)
    tasks = [asyncio.create_task(keep_running(monitor.run, "Мониторинг")),
             asyncio.create_task(keep_running(cleaner.run, "Автоудаление")),
             asyncio.create_task(keep_running(WebApp(bot, Market(store.db, CITIES, settings.avito_eval_city)).run, "Приложение")),
             asyncio.create_task(keep_running(Watchdog(monitor, store, stop).run, "Сторож")),
             asyncio.create_task(keep_running(lambda: control.live_status_loop(bot), "Живой статус")),
             asyncio.create_task(keep_running(lambda: autodelete.loop(bot), "Служебные сообщения"))]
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
        if remote:
            await stop_within(remote.stop(), "страница капчи")
        await stop_within(monitor.close_lanes(), "браузер второй линии")
        await stop_within(avito.close(), "браузер")


if __name__ == "__main__":
    (ROOT / "data").mkdir(exist_ok=True)
    asyncio.run(main())
