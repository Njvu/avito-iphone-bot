import logging
import re
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, FSInputFile, InaccessibleMessage, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from bot import autodelete, control
from bot.config import settings
from bot.i18n import tr
from bot.users import SERVICE_KEEP, Users

log = logging.getLogger(__name__)
HTML = "HTML"
CARD_ID = re.compile(r"[\w-]{1,40}", re.ASCII)
STORAGES = (64, 128, 256, 512, 1024, 2048)
TTL_TITLES = {0: "Не удалять", 30: "30 мин", 60: "1 ч", 480: "8 ч", 720: "12 ч", 1440: "24 ч"}
ASSETS = Path(__file__).parent / "assets"
DELETE_BATCH = 100
SELLER_TITLE = 60
APP_LOCAL = "http://127.0.0.1:8090"
WELCOME = "Города, модели и цены настраиваются в приложении.\nНаходки будут приходить сюда, в чат."
WELCOME_LOCAL = "\n\nПриложение открывается на том компьютере, где запущен бот: <code>{0}</code>"
CLOSED = ("Это личный бот, доступа к нему у вас нет.\nВаш ID: <code>{uid}</code>\n\n"
          "Если бот ваш, впишите этот ID в строку ADMIN_IDS файла .env и перезапустите бота.")


users: Users | None = None
admins: Callable[[], set[int]] = lambda: set()
service_messages: dict[int, list[int]] = {}
cover_ids: dict[str, str] = {}
router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")


def setup(users_store: Users, admin_ids: Callable[[], set[int]]) -> None:
    global users, admins
    users, admins = users_store, admin_ids
    autodelete.setup(users_store.db, lambda: admins())
    service_messages.clear()
    cover_ids.clear()
    service_messages.update(users.service_ids(admins()))
    cover_ids.update(users.covers())


def has_access(uid: int) -> bool:
    return uid in admins()


def closed_text(uid: int) -> str:
    return tr(CLOSED).format(uid=uid)


def app_url() -> str:
    newest = max(f.stat().st_mtime for f in (Path(__file__).parent.parent / "webapp").iterdir() if f.is_file())
    return f"{settings.webapp_url}?v={int(newest)}"


def app_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text=tr("📱 Открыть приложение"), web_app=WebAppInfo(url=app_url()))


def app_markup() -> InlineKeyboardMarkup | None:
    return InlineKeyboardMarkup(inline_keyboard=[[app_button()]]) if settings.webapp_url else None


def welcome_text() -> str:
    return tr(WELCOME) if settings.webapp_url else tr(WELCOME) + tr(WELCOME_LOCAL, APP_LOCAL)


def post_markup(card_id: str, url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=tr("🔗 Открыть на Авито"), url=url)],
        [InlineKeyboardButton(text=tr("🚫 Продавец"), callback_data=f"ub:{card_id}"),
         InlineKeyboardButton(text=tr("👎 Не то"), callback_data=f"un:{card_id}"),
         InlineKeyboardButton(text=tr("⏸ Пауза"), callback_data="up:")],
    ])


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


async def send_cover(bot, uid: int, image: str, text: str, kb=None):
    sent = await bot.send_photo(uid, cover(image), caption=text, parse_mode=HTML, reply_markup=kb)
    keep_cover(image, sent)
    remember(uid, sent.message_id)
    return sent


async def stranger(m: Message) -> bool:
    return not has_access(m.from_user.id)


@router.message(stranger)
async def cmd_closed(m: Message):
    await m.answer(closed_text(m.from_user.id), parse_mode=HTML)


@router.callback_query(F.data.startswith("ub:"))
async def cb_block_seller(c: CallbackQuery):
    uid = c.from_user.id
    if not has_access(uid):
        return await c.answer(tr("Нет доступа"), show_alert=True)
    card_id = c.data[3:]
    seller, title = (users.offer_seller(card_id) if CARD_ID.fullmatch(card_id) else None) or ("", "")
    if not seller:
        return await c.answer(tr("Не удалось определить продавца"), show_alert=True)
    users.block_seller(uid, seller, title)
    name = title if len(title) <= SELLER_TITLE else title[:SELLER_TITLE - 1].rstrip() + "…"
    await c.answer(tr("🚫 Продавец «{0}» заблокирован, его объявления убраны и больше не придут. Список в приложении, "
                      "во вкладке «Ещё».",
                      name or tr("без имени")), show_alert=True)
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
            users.mark_retracted(card_id, uid)


@router.callback_query(F.data.startswith("un:"))
async def cb_not_that(c: CallbackQuery):
    card_id = c.data[3:]
    if not CARD_ID.fullmatch(card_id) or c.from_user.id not in users.delivered(card_id):
        return await c.answer()
    users.mark_retracted(card_id, c.from_user.id)
    await c.answer(tr("Убрал"))
    if c.message and not isinstance(c.message, InaccessibleMessage):
        with suppress(TelegramBadRequest):
            await c.message.delete()


@router.callback_query(F.data == "up:")
async def cb_pause(c: CallbackQuery):
    uid = c.from_user.id
    row = users.get(uid)
    if not has_access(uid) or not row:
        return await c.answer(tr("Нет доступа"), show_alert=True)
    paused = not bool(row["paused"])
    users.set_paused(uid, paused)
    await c.answer(tr("⏸ Рассылка на паузе. Продолжить можно в приложении или этой же кнопкой.") if paused
                   else tr("▶️ Рассылка снова идёт."), show_alert=True)


def users_line() -> str:
    getting = len(users.recipients(admins()))
    return tr("👥 Находки в личку получают: {0}", getting)
