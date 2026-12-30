import asyncio
import html
import json
import logging
import re
import secrets
from datetime import datetime, timedelta
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import (CallbackQuery, FSInputFile, InaccessibleMessage, InlineKeyboardButton, InlineKeyboardMarkup,
                           InputMediaPhoto, LabeledPrice, Message, PreCheckoutQuery, ReplyKeyboardRemove, WebAppInfo)

from bot import audit, autodelete, consent, control, rights
from bot.flood import BLOCKED, BLOCKED_TEXT, FREE, PAID
from bot.billing import NEW_PROMO, PLAN_TITLE, PLANS, PROMO_MIN, REFERRAL_DAYS, REFERRAL_MIN_PLAN_DAYS, TRIAL, Billing, clean_promo
from bot.config import settings
from bot.limits import Limits, city_set, limits_for
from bot.matching import CITIES, Filters
from bot.text import chunk_lines, number
from bot.partners import Partners
from bot.tickets import Tickets
from bot.users import MAX_ACCESS_DAYS, SERVICE_KEEP, Users, has_term
from bot.visits import Visits

log = logging.getLogger(__name__)
owner_log = logging.getLogger(control.OWNER_LOG)
HTML = "HTML"
CARD_ID = re.compile(r"[\w-]{1,40}", re.ASCII)
STORAGES = (64, 128, 256, 512, 1024, 2048)
APP_WELCOME = "Фильтры, рынок и склад — в приложении.\nОбъявления будут приходить сюда, в чат."
TTL_TITLES = {0: "Не удалять", 30: "30 мин", 60: "1 ч", 480: "8 ч", 720: "12 ч", 1440: "24 ч"}
ASSETS = Path(__file__).parent / "assets"
DELETE_BATCH = 100
B_MENU = "🏠 Меню"
ACCESS_OPENED = "✅ Вам открыт доступ. Нажмите /start"
ACCESS_ENDED = "⏰ Срок доступа закончился, объявления больше не приходят. Чтобы продлить, напишите админу. Ваш ID: <code>{uid}</code>"
ACCESS_ENDED_SUB = "🔑 Доступ по приглашению закончился. {name} до {when}, объявления приходят как обычно."
FOREVER_LOST = " Раньше был доступ навсегда — теперь {term}."
EXPIRY_SWEEP_SEC = 60
SELLER_TITLE = 60
REFERRAL = re.compile(r"/start ref_([0-9]{1,15})")


users: Users | None = None
billing: Billing | None = None
visits: Visits | None = None
tickets: Tickets | None = None
bot_name = ""
admins: Callable[[], set[int]] = lambda: set()
service_messages: dict[int, list[int]] = {}
cover_ids: dict[str, str] = {}
router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")
admin_router = Router()
admin_router.message.filter(control.from_admin)
audit.watch(admin_router)


def setup(users_store: Users, admin_ids: Callable[[], set[int]], billing_store: Billing | None = None) -> None:
    global users, admins, billing, tickets, partners
    users, admins = users_store, admin_ids
    billing = billing_store or Billing(users_store.db)
    partners = Partners(billing)
    tickets = Tickets(users_store.db)
    audit.setup(users_store.db, lambda: admins())
    autodelete.setup(users_store.db, lambda: admins())
    service_messages.clear()
    cover_ids.clear()
    service_messages.update(users.service_ids(admins()))
    cover_ids.update(users.covers())


def free_access(uid: int) -> bool:
    return has_term(users.get(uid) or users.blank(uid), admins())


def term_title(until) -> str:
    if not until:
        return "навсегда"
    moment = until if isinstance(until, datetime) else datetime.fromisoformat(until)
    return f"до {moment:%d.%m.%Y %H:%M}"


def access_opened(until) -> str:
    return ACCESS_OPENED if not until else f"✅ Вам открыт доступ {term_title(until)}. Нажмите /start"


def forever_lost(row, until) -> str:
    return FOREVER_LOST.format(term=term_title(until)) if until and row and row["role"] == "tester" and not row["access_until"] else ""


async def expire_access(bot, now: datetime) -> list[int]:
    ended = []
    for uid, until in users.access_expired(now):
        users.mark_expired(uid, until)
        ended.append(uid)
        log.info("Доступ закончился: %s (%s)", uid, until)
        row = users.get(uid)
        who = f"{html.escape((row['name'] if row else '') or '—')} · <code>{uid}</code>"
        sub = billing.get(uid)
        if sub and sub.active(now):
            with suppress(Exception):
                name = "Пробный период действует" if sub.source == TRIAL else "Подписка действует"
                await send_cover(bot, uid, "sub", ACCESS_ENDED_SUB.format(name=name, when=when(sub.ends_at)), silent=True)
            await notify_admins(bot, f"⏰ Доступ закончился: {who}, подписка до {when(sub.ends_at)}.")
            continue
        if billing.take_end(uid, now):
            try:
                await close_subscription(bot, uid)
            except Exception:
                log.exception("Не удалось закрыть подписку %s", uid)
        else:
            with suppress(Exception):
                await send_cover(bot, uid, "closed", ACCESS_ENDED.format(uid=uid))
        await notify_admins(bot, f"⏰ Доступ закончился: {who}.", f" Продлить на месяц: /add_tester {uid} 30")
    return ended


async def notify_admins(bot, text: str, owner_note: str = "") -> None:
    for admin in admins():
        with suppress(Exception):
            await autodelete.send(bot, admin, text + (owner_note if control.is_owner(admin) else ""), parse_mode=HTML)


async def notify_owners(bot, text: str) -> None:
    for owner in rights.main_owners():
        with suppress(Exception):
            await bot.send_message(owner, text, parse_mode=HTML)


async def access_watch(bot):
    while True:
        await expire_access(bot, datetime.now())
        await asyncio.sleep(EXPIRY_SWEEP_SEC)


def has_access(uid: int) -> bool:
    row = users.get(uid)
    if row and row["role"] == "blocked":
        return False
    sub = billing.get(uid)
    return bool(free_access(uid) or billing.sales_open() or (sub and not sub.placeholder))


def receives(uid: int) -> bool:
    sub = billing.get(uid)
    row = users.get(uid)
    return free_access(uid) or bool(row and row["role"] != "blocked" and sub and sub.active(datetime.now()))


def standing(uid: int) -> str:
    row = users.get(uid)
    if row and row["role"] == "blocked":
        return BLOCKED
    return PAID if uid in admins() or receives(uid) else FREE


def free_ids() -> set[int]:
    return {uid for uid in users.testers() if free_access(uid)} | admins() | users.blocked_ids()


def quiet_now(uid: int) -> bool:
    return uid in users.quiet_ids(datetime.now().hour)


def closed_plain(uid: int) -> str:
    return re.sub(r"<[^>]+>", "", closed_text(uid))


def invite_link(uid: int) -> str:
    return f"https://t.me/{bot_name}?start=ref_{uid}"


def app_url() -> str:
    newest = max(f.stat().st_mtime for f in (Path(__file__).parent.parent / "webapp").iterdir() if f.is_file())
    return f"{settings.webapp_url}?v={int(newest)}"


def app_button(text: str = "📱 Открыть приложение") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=app_url()))


def app_markup() -> InlineKeyboardMarkup | None:
    return InlineKeyboardMarkup(inline_keyboard=[[app_button()]]) if settings.webapp_url else None


def renew_button(uid: int, title: str = "🔄 Продлить") -> InlineKeyboardButton:
    if not settings.webapp_url:
        return button(title if can_buy(uid) else "💳 Подписка", "um:sub")
    return InlineKeyboardButton(text=title if can_buy(uid) else "📱 Открыть приложение",
                                web_app=WebAppInfo(url=f"{app_url()}&go=subscription"))


def go_markup(go: str, title: str) -> InlineKeyboardMarkup | None:
    if not settings.webapp_url:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=title, web_app=WebAppInfo(url=f"{app_url()}&go={go}"))]])


def closed_text(uid: int) -> str:
    row = users.get(uid)
    if row and row["role"] == "blocked":
        return BLOCKED_TEXT
    return f"🛠 Бот в разработке.\nВаш ID: <code>{uid}</code>"


def money(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def when(moment: datetime) -> str:
    return f"{moment:%d.%m %H:%M}"


def sub_line(uid: int) -> str:
    sub = billing.get(uid)
    if sub and sub.active(datetime.now()):
        name = "🎁 Пробный период" if sub.source == TRIAL else "💳 Подписка"
        return f"{name} до {when(sub.ends_at)}"
    if free_access(uid):
        row = users.get(uid)
        return f"🔑 Доступ {term_title(row['access_until'])}" if uid not in admins() and row["role"] == "tester" else "💳 Бесплатный доступ"
    return "💳 Подписки нет"


def payment_token() -> str:
    return billing.payment_token() or settings.payment_token


def payments_on() -> bool:
    return bool(payment_token()) or settings.payment_currency == "XTR"


def sandbox() -> bool:
    return settings.payment_currency != "XTR" and ":TEST:" in payment_token()


def sandbox_payload(payload: str) -> bool:
    return payload.split(":")[4:5] == [TEST_MARK]


def receipt_data(title: str, rub: int) -> str | None:
    sno = billing.receipt_sno()
    if not sno or settings.payment_currency != "RUB":
        return None
    item = {"name": title[:128], "quantity": 1, "sum": rub, "payment_method": "full_payment", "payment_object": "service", "tax": "none"}
    return json.dumps({"InvoiceId": billing.next_invoice(), "Receipt": {"sno": sno, "items": [item]}}, ensure_ascii=False)


def minor_units(price: int) -> int:
    return price if settings.payment_currency == "XTR" else price * 100


def price_text(price: int) -> str:
    return f"{money(price)} ⭐" if settings.payment_currency == "XTR" else f"{money(price)} ₽"


def can_buy(uid: int) -> bool:
    return billing.sales_open() or uid in admins()


SUB_SOON = ("🚀 <b>Подписки скоро</b>\n\nСейчас бот работает по приглашению. "
            "Когда подписки откроются, здесь появятся цены и пробный период.")


def plan_rows(uid: int) -> list[list[InlineKeyboardButton]]:
    rows = []
    if not can_buy(uid):
        return rows
    if billing.trial_available(uid):
        rows.append([button(f"🎁 Пробный период: {billing.trial_hours()} ч", "trial:")])
    if payments_on():
        rows += [[button(f"{title} — {price_text(price)}", f"pay:{plan}")] for plan, (title, _) in PLANS.items()
                 if (price := billing.price(plan))]
    return rows


def sub_view(uid: int) -> tuple[str, InlineKeyboardMarkup]:
    if not can_buy(uid):
        return f"<b>{sub_line(uid)}</b>\n\n{SUB_SOON}", InlineKeyboardMarkup(inline_keyboard=home_row())
    rows = plan_rows(uid)
    lines = [f"<b>{sub_line(uid)}</b>", ""]
    if rows:
        lines.append("Новая оплата продлевает подписку от даты её окончания. Без подписки объявления не приходят, "
                     "фильтры сохраняются. Отказ от подписки и возврат денег — по разделу 6 публичной оферты.")
    else:
        lines.append("Оплата скоро появится.")
    if settings.offer_url:
        lines.append(f'\nОплачивая, вы подтверждаете: с условиями <a href="{html.escape(settings.offer_url)}">публичной оферты</a> ознакомлен и согласен.')
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows + home_row())


def post_markup(card_id: str, url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔗 Открыть на Авито", url=url)],
        [InlineKeyboardButton(text="🚫 Продавец", callback_data=f"ub:{card_id}"),
         InlineKeyboardButton(text="👎 Не то", callback_data=f"un:{card_id}"),
         InlineKeyboardButton(text="⏸ Пауза", callback_data="up:")],
    ])


def home_row() -> list[list[InlineKeyboardButton]]:
    return [[app_button()]] if settings.webapp_url else []


def remember(uid: int, *ids: int) -> None:
    if not users.get(uid):
        return
    kept, trim = service_messages.setdefault(uid, []), uid not in admins()
    kept.extend(ids)
    if trim:
        del kept[:-SERVICE_KEEP]
    users.add_service(uid, ids, trim)


def cover_key(image: str) -> str:
    return f"{settings.bot_token.partition(':')[0]}:{image}:{(ASSETS / f'{image}.png').stat().st_size}"


def cover(image: str):
    return cover_ids.get(cover_key(image)) or FSInputFile(ASSETS / f"{image}.png")


def keep_cover(image: str, sent) -> None:
    if isinstance(getattr(sent, "photo", None), list) and sent.photo:
        key, file_id = cover_key(image), sent.photo[-1].file_id
        if cover_ids.get(key) != file_id:
            cover_ids[key] = file_id
            users.save_cover(key, file_id)


async def send_screen(message, uid: int, view, image: str):
    text, kb = view
    sent = await message.answer_photo(cover(image), caption=text, parse_mode=HTML, reply_markup=kb)
    keep_cover(image, sent)
    remember(uid, sent.message_id)
    return sent


async def show(message, view, image: str):
    if not message or isinstance(message, InaccessibleMessage):
        return None
    text, kb = view
    if not message.photo:
        with suppress(TelegramBadRequest):
            await message.delete()
        return await send_screen(message, message.chat.id, view, image)
    with suppress(TelegramBadRequest):
        keep_cover(image, await message.edit_media(InputMediaPhoto(media=cover(image), caption=text, parse_mode=HTML),
                                                   reply_markup=kb))
    return message


def live_id() -> int | None:
    with suppress(AttributeError):
        target = control.live_target()
        return target[1] if target else None
    return None


async def clear_service(m: Message, uid: int | None = None) -> None:
    live, uid = live_id(), uid or m.from_user.id
    ids = [i for i in (*service_messages.pop(uid, []), m.message_id) if i != live]
    users.drop_service(uid)
    for i in range(0, len(ids), DELETE_BATCH):
        with suppress(Exception):
            await m.bot.delete_messages(m.chat.id, ids[i:i + DELETE_BATCH])


async def say(m: Message, text: str, image: str = "error", kb=None) -> None:
    sent = await m.answer_photo(cover(image), caption=text, parse_mode=HTML, reply_markup=kb)
    keep_cover(image, sent)
    remember(m.from_user.id, m.message_id, sent.message_id)


async def send_app_welcome(bot, uid: int):
    return await send_cover(bot, uid, "welcome", APP_WELCOME, app_markup())


async def send_cover(bot, uid: int, image: str, text: str, kb=None, silent: bool = False):
    sent = await bot.send_photo(uid, cover(image), caption=text, parse_mode=HTML, reply_markup=kb,
                                **({"disable_notification": True} if silent else {}))
    keep_cover(image, sent)
    remember(uid, sent.message_id)
    return sent


async def closed_screen(m: Message, kb=None):
    await m.answer_photo(cover("closed"), caption=closed_text(m.chat.id), parse_mode=HTML, reply_markup=kb)


async def send_start_cover(bot, uid: int, text: str, kb=None, image: str = "welcome"):
    sent = await bot.send_photo(uid, cover(image), caption=text, parse_mode=HTML, reply_markup=kb or app_markup())
    keep_cover(image, sent)
    return sent


def enroll(uid: int, name: str, username: str, start_param: str | None = None, started: bool = False) -> bool:
    new = users.touch(uid, name, username, started)
    referrer = consent.referrer_in(start_param) or consent.pending_referrers.get(uid)
    if new and referrer and users.get(referrer):
        billing.set_referrer(uid, referrer, datetime.now())
    consent.pending_referrers.pop(uid, None)
    if new:
        log.info("Новый профиль: %s", uid)
    return new


@router.message(Command("start", "menu", "me"))
@router.message(F.text == B_MENU)
async def cmd_start(m: Message):
    uid = m.from_user.id
    if visits:
        visits.note("start", uid)
    if not users.get(uid):
        referrer = REFERRAL.fullmatch(m.text or "")
        if referrer:
            consent.hold_referrer(uid, int(referrer.group(1)))
        return await send_start_cover(m.bot, uid, consent.START_NEW, image=consent.START_IMAGE)
    users.touch(uid, m.from_user.full_name, m.from_user.username or "")
    await start_screen(m, uid)


async def start_screen(m: Message, uid: int):
    if not has_access(uid):
        return await closed_screen(m, ReplyKeyboardRemove())
    await clear_service(m, uid)
    await send_app_welcome(m.bot, uid)


@router.callback_query(F.data.startswith(consent.PREFIX))
async def cb_consent(c: CallbackQuery):
    with suppress(Exception):
        await c.message.delete()
    await c.answer(consent.DONE_IN_APP, show_alert=True)


@router.callback_query(F.data.regexp(r"^(um|uw|city):"))
async def cb_legacy(c: CallbackQuery):
    uid = c.from_user.id
    if not has_access(uid):
        if c.message:
            await closed_screen(c.message)
        return await c.answer()
    view, image = (sub_view(uid), "sub") if c.data == "um:sub" else ((APP_WELCOME, app_markup()), "welcome")
    await show(c.message, view, image)
    await c.answer()


@router.callback_query(F.data.startswith("ub:"))
async def cb_block_seller(c: CallbackQuery):
    uid = c.from_user.id
    if not has_access(uid) or not users.get(uid):
        if c.message:
            await closed_screen(c.message)
        return await c.answer()
    card_id = c.data[3:]
    seller, title = (users.offer_seller(card_id) if CARD_ID.fullmatch(card_id) else None) or ("", "")
    if not seller:
        return await c.answer("Не удалось определить продавца", show_alert=True)
    users.block_seller(uid, seller, title)
    name = title if len(title) <= SELLER_TITLE else title[:SELLER_TITLE - 1].rstrip() + "…"
    await c.answer(f"🚫 Продавец «{name or 'без имени'}» заблокирован — его объявления убраны и больше не придут. "
                   "Список — в приложении, во вкладке «Ещё».", show_alert=True)
    posts = users.seller_posts(uid, seller)
    message = c.message
    if message and not isinstance(message, InaccessibleMessage) and message.message_id not in {mid for _, mid in posts}:
        posts.append((card_id, message.message_id))
    if message and posts:
        await drop_posts(message.bot, uid, posts)


async def drop_posts(bot, uid: int, posts: list[tuple[str, int]]) -> None:
    for i in range(0, len(posts), DELETE_BATCH):
        batch = posts[i:i + DELETE_BATCH]
        try:
            await bot.delete_messages(uid, [mid for _, mid in batch])
        except Exception as e:
            log.warning("Не удалось убрать посты продавца у %s: %s", uid, e)
            continue
        for card_id, _ in batch:
            users.mark_deleted(card_id, uid)


@router.callback_query(F.data.startswith("un:"))
async def cb_not_that(c: CallbackQuery):
    card_id = c.data[3:]
    if not CARD_ID.fullmatch(card_id) or c.from_user.id not in users.delivered(card_id):
        return await c.answer()
    users.add_feedback(card_id, c.from_user.id)
    users.mark_deleted(card_id, c.from_user.id)
    log.info("Не то: %s от %s", card_id, c.from_user.id)
    await c.answer("Спасибо, учтём")
    if c.message and not isinstance(c.message, InaccessibleMessage):
        with suppress(TelegramBadRequest):
            await c.message.delete()


@router.callback_query(F.data == "up:")
async def cb_pause(c: CallbackQuery):
    uid = c.from_user.id
    if not has_access(uid) or not users.get(uid):
        if c.message:
            await closed_screen(c.message)
        return await c.answer()
    paused = not bool(users.get(uid)["paused"])
    users.set_paused(uid, paused)
    text = ("⏸ Рассылка на паузе. Возобновить — кнопка «Продолжить» в приложении."
            if paused else "▶️ Рассылка возобновлена.")
    await c.answer(text, show_alert=True)


def person_limits(uid: int) -> Limits:
    return limits_for(uid, admins())


def own_filters(uid: int, f: Filters, first: str | None = None) -> Filters:
    limits = person_limits(uid)
    if limits.cities is None:
        return f
    if first in CITIES and not users.city(uid):
        users.set_city(uid, first)
    city = users.city(uid)
    return replace(f, cities=city_set(limits, city, f.cities)) if city else f


def plan_terms() -> str:
    terms = [f"{title} ({audit.plural(days, ('день', 'дня', 'дней'))})" if days >= 30 else title for title, days in PLANS.values()]
    return f"{', '.join(terms[:-1])} или {terms[-1]}" if len(terms) > 1 else "".join(terms)


TERMS_TEXT = (f"Условия подписки «{PLAN_TITLE}»: срок {plan_terms()}. Новая оплата продлевает срок от даты окончания. "
              "Автоматических списаний нет. Отказ от подписки и возврат денег — по разделу 6 публичной оферты. Вопросы по оплате: /paysupport.")
SUPPORT_TEXT = "Откройте поддержку в приложении — кнопка ниже."
SUPPORT_NO_APP = "Напишите администратору бота."
SUPPORT_NOTE = "\nСлужба поддержки Telegram и поддержка ботов с покупками в этом боте не помогают."
PAYSUPPORT_ACTION = "Вопрос по оплате"
PAYSUPPORT_QUIET = timedelta(hours=1)


@router.message(Command("terms"))
async def cmd_terms(m: Message):
    text = TERMS_TEXT
    if refs := consent.links((consent.OFERTA, *consent.DOCS)):
        text += "\n\n📄 Документы:\n" + "\n".join(f'<a href="{html.escape(url)}">{html.escape(title)}</a>' for title, url in refs)
    elif settings.offer_url:
        text += f"\nПолный текст оферты: {html.escape(settings.offer_url)}"
    await say(m, text, "terms")


@router.message(Command("paysupport"))
async def cmd_paysupport(m: Message):
    uid, now = m.from_user.id, datetime.now()
    if users.consented(uid) and not audit.seen("support", PAYSUPPORT_ACTION, uid, now - PAYSUPPORT_QUIET):
        audit.record("support", PAYSUPPORT_ACTION, uid, details={"via": "chat", "command": "/paysupport"}, now=now)
    kb = go_markup("support", "💬 Открыть поддержку")
    await say(m, (SUPPORT_TEXT if kb else SUPPORT_NO_APP) + SUPPORT_NOTE, "support", kb)


@router.message(Command("myid"))
async def cmd_myid(m: Message):
    await say(m, f"Ваш Telegram ID: <code>{m.from_user.id}</code>", "help")


@router.callback_query(F.data == "trial:")
async def cb_trial(c: CallbackQuery):
    uid = c.from_user.id
    if not has_access(uid):
        return await c.answer("Доступ закрыт", show_alert=True)
    if not can_buy(uid):
        return await c.answer("Подписки скоро появятся", show_alert=True)
    enroll(uid, c.from_user.full_name, c.from_user.username or "", started=True)
    ends = billing.start_trial(uid, datetime.now())
    if not ends:
        return await c.answer("Пробный период уже использован", show_alert=True)
    log.info("Пробный период: %s до %s", uid, ends)
    await show(c.message, sub_view(uid), "sub")
    await c.answer(f"🎁 Пробный период до {when(ends)}", show_alert=True)


PAYLOAD_PLAN = "search"
PRICE_CHANGED = "Цена изменилась. Откройте приложение и выставите счёт заново."
PROMO_GONE = "Промокод больше не действует."
PROMO_BUSY = "Оплата с этим промокодом уже идёт. Если вы не стали платить, промокод снова заработает, когда счёт отменится — обычно через час."
SANDBOX_CLOSED = "Оплата временно недоступна."
TEST_MARK = "test"
TEST_PAID = "🧪 Это была тестовая оплата: деньги не списаны, подписка не включилась."
DAY_WORDS = ("день", "дня", "дней")
DAYS_OF = ("дня", "дней", "дней")
MAX_PRICE = 1_000_000
MAX_TRIAL_HOURS = 720
MAX_PROMO_USES = 100_000
MAX_PROMO_DAYS = 365


def parse_payload(payload: str) -> tuple[str, str]:
    parts = payload.split(":")
    plan = parts[1] if len(parts) > 1 else ""
    return plan, clean_promo(parts[3]) if len(parts) > 3 else ""


def payload_hold(payload: str) -> str:
    hold = payload.split(":")[5:6]
    return hold[0] if hold and hold[0].isascii() and hold[0].isalnum() and len(hold[0]) <= 16 else ""


def invoice_payload(plan: str, promo: str) -> str:
    parts = ["sub", plan, PAYLOAD_PLAN, promo]
    if sandbox() or promo:
        parts.append(TEST_MARK if sandbox() else "")
    if promo:
        parts.append(secrets.token_hex(4))
    return ":".join(parts)


def invoice_args(uid: int, plan: str, promo: str) -> dict:
    title, promo = PLANS[plan][0], clean_promo(promo)
    price = billing.final_price(plan, promo, uid, datetime.now())
    name = f"{PLAN_TITLE}: {title}"
    receipt = receipt_data(name, price)
    return {"title": name, "description": "Объявления с Авито по вашим фильтрам в личку",
            "payload": invoice_payload(plan, promo), "currency": settings.payment_currency,
            "prices": [LabeledPrice(label=title, amount=minor_units(price))],
            "provider_token": "" if settings.payment_currency == "XTR" else payment_token(),
            **({"provider_data": receipt} if receipt else {})}


async def invoice_link(bot, uid: int, plan: str, promo: str) -> str:
    return await bot.create_invoice_link(**invoice_args(uid, plan, promo))


@router.callback_query(F.data.startswith("pay:"))
async def cb_pay(c: CallbackQuery):
    uid, plan = c.from_user.id, c.data[4:]
    price = billing.price(plan) if plan in PLANS else None
    if not has_access(uid) or not can_buy(uid) or not price or not payments_on():
        return await c.answer("Оплата сейчас недоступна", show_alert=True)
    if not users.consented(uid):
        await c.answer(consent.PAY_IN_APP, show_alert=True)
        with suppress(Exception):
            await send_start_cover(c.bot, uid, consent.PAY_IN_APP, go_markup("subscription", "📱 Открыть приложение"))
        return None
    args = invoice_args(uid, plan, "")
    try:
        extra = {"provider_data": args["provider_data"]} if "provider_data" in args else {}
        sent = await c.bot.send_invoice(uid, args["title"], args["description"], args["payload"], args["currency"], args["prices"],
                                        provider_token=args["provider_token"], **extra)
    except TelegramBadRequest as e:
        owner_log.warning("Счёт не выставлен %s: %s", uid, e)
        return await c.answer("Не удалось выставить счёт, попробуйте позже", show_alert=True)
    remember(uid, sent.message_id)
    await c.answer()


def checkout_error(uid: int, payload: str, amount: int, currency: str) -> str | None:
    plan, promo = parse_payload(payload)
    now = datetime.now()
    if not has_access(uid):
        return "Доступ закрыт."
    if not users.consented(uid):
        return consent.PAY_IN_APP
    if not can_buy(uid):
        return "Подписки пока не продаются."
    if sandbox() != sandbox_payload(payload):
        return SANDBOX_CLOSED
    if plan not in PLANS:
        return PRICE_CHANGED
    if promo and billing.promo_percent(promo, uid, now) is None:
        return PROMO_GONE
    hold, held = payload_hold(payload), billing.promo_hold(promo, uid) if promo else None
    if held is not None and not (hold and held == hold):
        return PROMO_BUSY
    price = billing.final_price(plan, promo, uid, now)
    if not price or amount != minor_units(price) or currency != settings.payment_currency:
        return PRICE_CHANGED
    if promo and not billing.reserve_promo(promo, uid, now, hold):
        return PROMO_GONE
    return None


@router.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    error = checkout_error(q.from_user.id, q.invoice_payload, q.total_amount, q.currency)
    if error and users.consented(q.from_user.id):
        owner_log.warning("Оплата отклонена %s: %s (%s)", q.from_user.id, error, q.invoice_payload)
    await q.answer(ok=error is None, error_message=error)


@router.message(F.successful_payment)
async def paid(m: Message):
    uid, sp = m.from_user.id, m.successful_payment
    plan, promo = parse_payload(sp.invoice_payload)
    if plan not in PLANS:
        owner_log.error("Оплата с неизвестным тарифом: %s %s %s", uid, sp.invoice_payload, sp.telegram_payment_charge_id)
        await notify_owners(m.bot, f"⚠️ Оплата с неизвестным тарифом от <code>{uid}</code>: "
                                 f"<code>{html.escape(sp.telegram_payment_charge_id)}</code>")
        audit.record("support", "Оплата требует проверки", uid, uid, {"via": "chat", "reason": "неизвестный тариф"})
        return await confirm(m, "Оплата получена, администратор проверит её и включит подписку.", "support")
    now, test = datetime.now(), sandbox_payload(sp.invoice_payload)
    if test:
        if promo:
            billing.drop_hold(promo, uid, payload_hold(sp.invoice_payload))
        owner_log.info("Тестовая оплата от %s, подписку не трогаю: %s", uid, sp.telegram_payment_charge_id)
        await notify_owners(m.bot, f"🧪 Тестовая оплата от <code>{uid}</code>, подписку не трогаю")
        return await confirm(m, TEST_PAID, "support")
    text = await credit(m.bot, uid, plan, promo, sp.telegram_payment_charge_id, sp.provider_payment_charge_id, sp.total_amount,
                        sp.currency, now)
    if text:
        await confirm(m, text, "paid")


async def credit(bot, uid: int, plan: str, promo: str, charge_id: str, provider_charge_id: str, amount: int, currency: str,
                 now: datetime, via: str = "chat", label: str = "") -> str | None:
    percent = billing.promo_percent(promo, uid, now) if promo else None
    stale_promo = bool(promo) and percent is None
    full = billing.price(plan, now)
    ends = billing.pay(charge_id, provider_charge_id, uid, plan, amount, currency, now, promo,
                       full_amount=(full if currency == "XTR" else full * 100) if full else None, percent=percent or 0)
    friend = PLANS[plan][1] >= REFERRAL_MIN_PLAN_DAYS and not promo
    referrer = billing.reward_referral(uid, now) if friend else None
    if ends is None:
        owner_log.warning("Повтор платежа %s от %s — срок не меняю", charge_id, uid)
        if referrer:
            await tell_referrer(bot, referrer)
        return None
    if stale_promo:
        owner_log.warning("Оплата %s от %s: промокод %s уже использован", charge_id, uid, promo)
        await notify_owners(bot, f"⚠️ Проверьте оплату <code>{uid}</code>: промокод {html.escape(promo)} уже был использован")
        audit.record("support", "Оплата требует проверки", uid, uid, {"via": via, "reason": f"промокод {promo} уже использован"})
    owner_log.info("Оплата%s: %s срок %s, %s %s, промокод %s, подписка до %s", f" {label}" if label else "", uid, plan, amount,
                   currency, promo, ends)
    await notify_owners(bot, f"💰 Оплата{f' {html.escape(label)}' if label else ''}: <code>{uid}</code>, {PLANS[plan][0]}, до {when(ends)}")
    if referrer:
        ends = billing.get(uid).ends_at
        await tell_referrer(bot, referrer)
    bonus = f"\n🎁 С учётом +{audit.plural(REFERRAL_DAYS, DAYS_OF)} за приглашение." if referrer else ""
    return f"✅ Подписка до {when(ends)}.{bonus}"


async def confirm(m: Message, text: str, image: str) -> None:
    sent = await m.answer_photo(cover(image), caption=text, parse_mode=HTML)
    keep_cover(image, sent)
    remember(m.from_user.id, sent.message_id)


async def tell_referrer(bot, referrer: int) -> None:
    with suppress(Exception):
        await send_cover(bot, referrer, "sub", f"🎁 Друг оформил подписку: вам +{audit.plural(REFERRAL_DAYS, DAY_WORDS)}, "
                                               f"срок до {when(billing.get(referrer).ends_at)}.")


REMINDER_TEXT = {"3days": "через 3 дня", "day": "через сутки", "hour": "через час"}
GIFT_HINT = "Есть промокод на дни? Введите его во вкладке «Подписка»."


def renew_hint(uid: int) -> str:
    if can_buy(uid):
        return "Продлите, чтобы не пропускать объявления."
    return GIFT_HINT if settings.webapp_url else ""


async def remind(bot, uid: int, kind: str, ends: datetime) -> None:
    kb = InlineKeyboardMarkup(inline_keyboard=[[renew_button(uid)]])
    sub = billing.get(uid)
    name = "Пробный период закончится" if sub and sub.source == TRIAL else "Подписка закончится"
    try:
        await send_cover(bot, uid, "reminder", f"⏰ {name} {REMINDER_TEXT[kind]}, {when(ends)}. {renew_hint(uid)}".rstrip(),
                         kb, quiet_now(uid))
    except Exception as e:
        log.warning("Напоминание о подписке не дошло до %s: %s", uid, e)


async def close_subscription(bot, uid: int) -> None:
    ids = [*service_messages.pop(uid, []), *users.take_messages(uid, datetime.now())]
    users.drop_service(uid)
    for i in range(0, len(ids), DELETE_BATCH):
        with suppress(Exception):
            await bot.delete_messages(uid, ids[i:i + DELETE_BATCH])
    sub = billing.get(uid)
    name = "Пробный период закончился" if sub and sub.source == TRIAL else "Подписка закончилась"
    rows = [[renew_button(uid, "💳 Продлить в приложении")]] if settings.webapp_url else plan_rows(uid)
    kb = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
    hint = "" if can_buy(uid) or not settings.webapp_url else f"\n{GIFT_HINT}"
    quiet = quiet_now(uid)
    try:
        await send_cover(bot, uid, "ended", f"⏳ <b>{name}.</b>\nОбъявления больше не приходят, фильтры сохранены.{hint}", kb, quiet)
        await send_cover(bot, uid, "menu", "Настройки и подписка — в приложении.", app_markup(), quiet)
    except Exception as e:
        log.warning("Сообщение о конце подписки не дошло до %s: %s", uid, e)


def prices_text() -> str:
    lines = [f"<b>💳 {PLAN_TITLE}</b>"]
    lines += [f"{title} (<code>{plan}</code>): {price_text(p) if (p := billing.price(plan)) else 'цена не задана'}"
              for plan, (title, _) in PLANS.items()]
    lines += [f"Пробный период: {billing.trial_hours() or 'выключен'} ч",
              f"Продажи: {'открыты' if billing.sales_open() else 'закрыты'} · платёжка: "
              f"{'подключена' if payments_on() else 'нет ключа'} ({settings.payment_currency})",
              "/set_price day 49 · /set_trial 24 · /sales on|off", "/promo_add КОД 20 · /promos · /promo_off КОД · /nope"]
    return "\n".join(lines)


@admin_router.message(Command("tariffs"))
async def cmd_tariffs(m: Message):
    if await control.finance_only(m):
        await m.answer(prices_text(), parse_mode=HTML)


@admin_router.message(Command("set_price"))
async def cmd_set_price(m: Message, command: CommandObject):
    if not await control.finance_only(m):
        return
    parts = (command.args or "").split()
    price = number(parts[1], 1, MAX_PRICE) if len(parts) == 2 else None
    if price is None or parts[0] not in PLANS:
        return await m.answer(f"Формат: /set_price day 49 (срок: {', '.join(PLANS)})")
    billing.set_price(parts[0], price)
    await m.answer(prices_text(), parse_mode=HTML)


@admin_router.message(Command("set_trial"))
async def cmd_set_trial(m: Message, command: CommandObject):
    if not await control.finance_only(m):
        return
    hours = number(command.args, 0, MAX_TRIAL_HOURS)
    if hours is None:
        return await m.answer("Формат: /set_trial 24 (часы, 0 — выключить)")
    billing.set_trial_hours(hours)
    await m.answer(prices_text(), parse_mode=HTML)


@admin_router.message(Command("sales"))
async def cmd_sales(m: Message, command: CommandObject):
    if not await control.finance_only(m):
        return
    arg = (command.args or "").strip()
    if arg not in ("on", "off"):
        return await m.answer("Формат: /sales on или /sales off")
    billing.set_sales_open(arg == "on")
    await m.answer(prices_text(), parse_mode=HTML)


@admin_router.message(Command("promo_add"))
async def cmd_promo_add(m: Message, command: CommandObject):
    if not await control.finance_only(m):
        return
    parts = (command.args or "").split()
    percent = number(parts[1], 1, 90) if len(parts) > 1 else None
    uses = number(parts[2], 0, MAX_PROMO_USES) if len(parts) > 2 else 0
    days = number(parts[3], 0, MAX_PROMO_DAYS) if len(parts) > 3 else 0
    if len(parts) > 4 or None in (percent, uses, days) or not NEW_PROMO.fullmatch(parts[0]):
        return await m.answer("Формат: /promo_add КОД 20 [сколько раз] [дней]. Например /promo_add SPRING 20 100 30\n"
                              f"Код — от {PROMO_MIN} до 30 латинских букв, цифр, _ или -")
    ends = datetime.now() + timedelta(days=days) if len(parts) > 3 else None
    billing.add_promo(parts[0], percent, uses, ends)
    await m.answer(f"🎟 Промокод {parts[0].upper()}: −{percent}%")


@admin_router.message(Command("promos"))
async def cmd_promos(m: Message):
    if not await control.finance_only(m):
        return
    lines = ["<b>🎟 Промокоды</b>"]
    for code, percent, limit, uses, ends, active, days in billing.promos():
        state = "" if active else " · выключен"
        value = f"+{days} дн подписки" if days else f"−{percent}%"
        lines.append(f"<code>{html.escape(code)}</code> {value} · {uses}/{limit or '∞'}{' · до ' + ends[:10] if ends else ''}{state}")
    if len(lines) == 1:
        return await m.answer("Промокодов нет.")
    for chunk in chunk_lines(lines):
        await m.answer(chunk, parse_mode=HTML)


@admin_router.message(Command("promo_off"))
async def cmd_promo_off(m: Message, command: CommandObject):
    if not await control.finance_only(m):
        return
    done = billing.stop_promo((command.args or "").strip())
    await m.answer("Выключен." if done else "Такого промокода нет.")


@admin_router.message(Command("nope"))
async def cmd_nope(m: Message):
    lines = ["<b>👎 Последние «Не то»</b>"]
    lines += [f"{at[5:16].replace('T', ' ')} <code>{uid}</code> {html.escape(url or '?')}" for at, uid, url, _ in users.feedback()]
    await m.answer("\n".join(lines) if len(lines) > 1 else "Отметок пока нет.", parse_mode=HTML)


async def convert_testers(bot, days: int, actor: int, now: datetime) -> list[int]:
    moved = [uid for uid in users.testers() if uid not in admins() and free_access(uid)]
    for uid in moved:
        ends = billing.grant(uid, days, actor, now)
        users.set_role(uid, "guest")
        with suppress(Exception):
            await send_cover(bot, uid, "sub", f"🎁 Вам выдана подписка до {when(ends)}. Спасибо за тестирование!")
    return moved


@admin_router.message(Command("convert_testers"))
async def cmd_convert_testers(m: Message, command: CommandObject):
    if not await control.owner_only(m):
        return
    arg = (command.args or "").strip()
    if not (arg.isascii() and arg.isdigit()) or not 0 < int(arg) <= MAX_PROMO_DAYS:
        return await m.answer("Формат: /convert_testers 30 — выдать всем с доступом подписку на 30 дней вместо доступа по приглашению")
    moved = await convert_testers(m.bot, int(arg), m.from_user.id, datetime.now())
    await m.answer(f"Тестеров переведено на подписку: {len(moved)}.")


@admin_router.message(Command("add_tester", "remove_tester"))
async def cmd_tester(m: Message, command: CommandObject):
    if not await control.owner_only(m):
        return
    parts = (command.args or "").split()
    adding = command.command == "add_tester"
    uid = number(parts[0], 1) if parts else None
    days = number(parts[1], 1, MAX_ACCESS_DAYS) if len(parts) == 2 else None
    if uid is None or len(parts) > (2 if adding else 1) or (len(parts) == 2 and days is None):
        hint = "/add_tester 123456789 — навсегда, /add_tester 123456789 30 — на 30 дней" if adding else "/remove_tester 123456789"
        return await m.answer(f"Формат: {hint}")
    if not adding:
        row = users.get(uid)
        if not row or row["role"] != "tester":
            return await m.answer("Это не человек с доступом.")
        users.set_role(uid, "guest")
        return await m.answer(f"🗑 Доступ для <code>{uid}</code> закрыт.", parse_mode=HTML)
    if uid in admins():
        return await m.answer("У админа и так полный доступ")
    row = users.get(uid)
    if row and row["role"] == "blocked":
        return await m.answer(f"<code>{uid}</code> заблокирован. Сначала снимите блок: /user {uid}", parse_mode=HTML)
    until = users.grant(uid, days, datetime.now())
    lost = forever_lost(row, until)
    log.info("Админ %s: доступ для %s %s", m.from_user.id, uid, term_title(until))
    try:
        await send_cover(m.bot, uid, "welcome", access_opened(until))
    except Exception:
        return await m.answer(f"✅ Доступ для <code>{uid}</code> открыт {term_title(until)}. Человек ещё не нажимал Start "
                              f"или сообщение недоступно.{lost}", parse_mode=HTML)
    await m.answer(f"✅ Доступ для <code>{uid}</code> открыт {term_title(until)}, уведомление отправлено.{lost}", parse_mode=HTML)


@admin_router.message(Command("testers"))
async def cmd_testers(m: Message):
    lines = ["<b>👥 Люди с доступом</b>"]
    for row in users.all_users():
        if row["role"] == "tester":
            name = html.escape(row["name"] or "—")
            username = "@" + html.escape(row["username"]) if row["username"] else "без ника"
            configured = "настроен" if row["onboarded"] else "не настроен"
            paused = "пауза" if row["paused"] else "активен"
            term = term_title(row["access_until"]) if free_access(row["id"]) else "⏰ закончился"
            lines.append(f"• <code>{row['id']}</code> {name} · {username} · {term} · {configured} · {paused}")
    if len(lines) == 1:
        lines.append("Пока нет.")
    for chunk in chunk_lines(lines):
        await m.answer(chunk, parse_mode=HTML)


def users_line() -> str:
    counts = users.counts(admins()) if users is not None else {"total": 0, "paid": 0, "trial": 0, "free": 0, "paused": 0, "blocked": 0, "expired": 0}
    return (f"👥 Пользователей: всего {counts['total']}, с подпиской {counts['paid']}, на пробном {counts['trial']}, "
            f"с доступом {counts['free']}, на паузе {counts['paused']}, заблокировано {counts['blocked']}"
            + (f", доступ закончился {counts['expired']}" if counts["expired"] else ""))
