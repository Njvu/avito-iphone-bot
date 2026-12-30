import html
import logging
from contextlib import suppress
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot import audit, control, features, rights, userbot
from bot.billing import ADMIN_GRANT_DAYS, TRIAL
from bot.export import build_workbook
from bot.matching import CITIES
from bot.text import number
from bot.users import MAX_ACCESS_DAYS, term_live

log = logging.getLogger(__name__)
HTML = "HTML"
SHOWN = 15
GRANTS = (1, 7, 30)
ACTIONS = ("open", "open30", "days", "close", "block", "unblock", "rev") + tuple(f"g{d}" for d in GRANTS)
OWNER_ACTIONS = ("open", "open30", "days", "close", "rev")
OWNERS_ONLY = "Только для владельцев"
MONTH_DAYS = 30
LINE_STATUSES = {"blocked": "⛔ блок", "admin": "👑 админ", "paid": "💳 подписка", "trial": "🎁 пробный",
                 "member": "✅ с доступом", "expired": "⏰ доступ закончился", "ended": "подписка закончилась", "guest": "без доступа"}
router = Router()
router.message.filter(control.from_admin)
audit.watch(router)


def find(query: str) -> list:
    text = query.strip().lstrip("@").lower()
    rows = userbot.users.all_users()
    uid = number(text)
    if uid is not None:
        return [r for r in rows if r["id"] == uid]
    return [r for r in rows if text in (r["name"] or "").lower() or text in (r["username"] or "").lower()]


def status_code(row, now: datetime | None = None) -> str:
    now = now or datetime.now()
    uid = row["id"]
    if row["role"] == "blocked":
        return "blocked"
    sub = userbot.billing.get(uid)
    if sub and sub.active(now):
        return "trial" if sub.source == TRIAL else "paid"
    if uid in userbot.admins():
        return "admin"
    if row["role"] == "tester":
        return "member" if term_live(row["access_until"], now) else "expired"
    return "ended" if sub else "guest"


def term_line(row) -> str:
    if row["role"] != "tester" or row["id"] in userbot.admins():
        return ""
    if term_live(row["access_until"]):
        return f"Доступ: {userbot.term_title(row['access_until'])}"
    return f"Доступ закончился {userbot.term_title(row['access_until'])[3:]}"


def search_cities(uid: int) -> set[str]:
    return {city for search in userbot.users.searches(uid) for city in search["filters"].cities}


def short_line(row) -> str:
    nick = f"@{html.escape(row['username'])}" if row["username"] else "без ника"
    status = status_code(row)
    title = LINE_STATUSES[status]
    if status in ("paid", "trial"):
        title += f" до {userbot.when(userbot.billing.get(row['id']).ends_at)}"
    return f"<code>{row['id']}</code> {html.escape(row['name'] or '—')} · {nick} · {title}"


def money_lines(uid: int) -> list[str]:
    sub = userbot.billing.get(uid)
    paid = [p for p in userbot.billing.payments(with_test=False) if p[1] == uid]
    rubles = sum(p[3] for p in paid if p[4] == "RUB") / 100
    return [f"Пробный использован: {'да' if sub and sub.trial_used else 'нет'}",
            f"Платежей: {len(paid)} на {rubles:,.0f} ₽".replace(",", " ")]


def card_view(uid: int, viewer: int | None = None) -> tuple[str, InlineKeyboardMarkup | None]:
    owner, finance = control.is_owner(viewer), rights.finance(viewer)
    row = userbot.users.get(uid)
    counts = userbot.users.counts_for(uid)
    sub = userbot.billing.get(uid)
    lines = [f"<b>👤 {html.escape(row['name'] or '—')}</b>", short_line(row),
             f"Пришёл: {(row['joined_at'] or '?')[:16].replace('T', ' ')} · был: {(row['seen_at'] or '?')[:16].replace('T', ' ')}",
             f"Настроен: {'да' if row['onboarded'] else 'нет'} · рассылка: {'на паузе' if row['paused'] else 'включена'}",
             *(money_lines(uid) if finance else []), f"Находок: {counts['total']}"]
    status = status_code(row)
    if uid in userbot.admins():
        lines.append("У админа полный доступ: подписку и доступ выдавать не нужно")
        return "\n".join(lines), None
    if term := term_line(row):
        lines.append(term)
    member = row["role"] == "tester" and term_live(row["access_until"])
    if owner and status != "blocked" and uid not in userbot.admins():
        lines.append(f"Своё число дней доступа: <code>/add_tester {uid} 45</code>")
    if not owner and status != "blocked":
        lines.append(f"Подписку вы можете выдать ещё на {userbot.billing.admin_room(uid, datetime.now())[0]} дн. "
                     f"(не больше {ADMIN_GRANT_DAYS} за 30 дней)")
    if status == "blocked":
        rows = [[("✅ Снять блок", "unblock")]]
    else:
        rows = [[(f"+{d} дн подписки", f"g{d}") for d in GRANTS]]
        if owner and sub and sub.active(datetime.now()):
            rows.append([("🗑 Забрать подписку", "rev")])
        if uid not in userbot.admins():
            if owner and member:
                rows += [[("📅 +1 месяц доступа", "open30"), ("♾ Навсегда", "open")], [("🗑 Закрыть доступ", "close")]]
            elif owner:
                rows.append([("📅 Доступ на 1 месяц", "open30"), ("♾ Доступ навсегда", "open")])
            rows.append([("⛔ Заблокировать", "block")])
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=f"ua:{uid}:{action}")
                                                    for text, action in line] for line in rows])
    return "\n".join(lines), markup


@router.message(Command("users"))
async def cmd_users(m: Message):
    rows = userbot.users.all_users()
    lines = [userbot.users_line(), "", "<b>Последние пришедшие</b>"]
    lines += [short_line(r) for r in rows[-SHOWN:][::-1]] or ["Пока никого."]
    lines += ["", "Поиск: /user ID, @ник или имя · Выгрузка: /export"]
    await m.answer("\n".join(lines), parse_mode=HTML)


@router.message(Command("user"))
async def cmd_user(m: Message, command: CommandObject):
    query = (command.args or "").strip()
    if not query:
        return await m.answer("Формат: /user 123456789, /user @ник или /user имя")
    found = find(query)
    if not found:
        return await m.answer("Никого не нашёл.")
    if len(found) == 1:
        text, kb = card_view(found[0]["id"], m.from_user.id)
        return await m.answer(text, parse_mode=HTML, reply_markup=kb)
    lines = [f"Нашёл: {len(found)}", *[short_line(r) for r in found[:SHOWN]]]
    await m.answer("\n".join(lines), parse_mode=HTML)


def notice_image(action: str) -> str:
    return "sub" if action == "rev" or action.startswith("g") else "welcome"


def grant_refusal(uid: int, now: datetime) -> str:
    left, frees = userbot.billing.admin_room(uid, now)
    if left:
        return f"Можно выдать ещё {left} дн."
    return f"Лимит {ADMIN_GRANT_DAYS} дней за месяц исчерпан до {frees:%d.%m}"


def apply(uid: int, action: str, days: int | None = None, actor: int = 0) -> tuple[str, str | None]:
    now = datetime.now()
    owner = control.is_owner(actor)
    if uid in userbot.admins() and (action.startswith("g") or action in ("open", "open30", "days")):
        return "У админа и так полный доступ", None
    if action in OWNER_ACTIONS and not owner:
        return OWNERS_ONLY, None
    row = userbot.users.get(uid)
    status = status_code(row, now)
    admin = uid in userbot.admins()
    if action.startswith("g") and number(action[1:]) in GRANTS:
        if status == "blocked":
            return "Сначала снимите блок", None
        give = userbot.billing.grant if owner else userbot.billing.admin_grant
        ends = give(uid, number(action[1:]), actor, now)
        if ends is None:
            return grant_refusal(uid, now), None
        return f"Подписка до {userbot.when(ends)}", f"🎁 Вам продлена подписка до {userbot.when(ends)}."
    if action == "rev":
        done = userbot.billing.revoke(uid, actor, now)
        return ("Подписка забрана", "Ваша подписка отключена администратором.") if done else ("Активной подписки нет", None)
    if admin and action in ("close", "block"):
        return ("Админа заблокировать нельзя" if action == "block" else "У админа доступ закрыть нельзя"), None
    if status == "blocked" and action in ("open", "open30", "days", "close"):
        return "Сначала снимите блок", None
    if action in ("open", "open30", "days"):
        term = {"open": None, "open30": MONTH_DAYS}.get(action, days)
        if action == "days" and (isinstance(term, bool) or not isinstance(term, int) or not 0 < term <= MAX_ACCESS_DAYS):
            return f"Дней: от 1 до {MAX_ACCESS_DAYS}", None
        until = userbot.users.grant(uid, term, now)
        lost = userbot.forever_lost(row, until)
        return f"Доступ открыт {userbot.term_title(until)}{'.' + lost if lost else ''}", userbot.access_opened(until)
    if action == "close":
        userbot.users.set_role(uid, "guest")
        return "Доступ закрыт", None
    if action == "block":
        return ("Заблокирован" if userbot.users.block(uid) else "Уже заблокирован"), None
    if action == "unblock":
        return ("Блок снят" if userbot.users.unblock(uid) else "Блока нет"), None
    return "Неизвестное действие", None


@router.callback_query(F.data.startswith("ua:"))
async def cb_user(c: CallbackQuery):
    if not control.is_admin(c.from_user.id):
        return await c.answer("Только для админов", show_alert=True)
    if features.closed_callback(c.from_user.id, c.data):
        return await c.answer()
    _, raw, action = (c.data.split(":", 2) + ["", ""])[:3]
    if action in OWNER_ACTIONS and not control.is_owner(c.from_user.id):
        audit.denied()
        return await c.answer(OWNERS_ONLY, show_alert=True)
    uid = number(raw, 1)
    if uid is None or not userbot.users.get(uid):
        return await c.answer("Такого пользователя нет", show_alert=True)
    result, notice = apply(uid, action, actor=c.from_user.id)
    audit.note(result=result)
    log.info("Админ %s: %s %s — %s", c.from_user.id, uid, action, result)
    if notice:
        with suppress(Exception):
            await userbot.send_cover(c.bot, uid, notice_image(action), notice)
    text, kb = card_view(uid, c.from_user.id)
    with suppress(TelegramBadRequest):
        await c.message.edit_text(text, parse_mode=HTML, reply_markup=kb)
    await c.answer(result, show_alert=True)


def export_bytes(full: bool = False) -> bytes:
    subscriptions = userbot.billing.subscriptions()
    subs = {s[0]: s for s in subscriptions}
    promos = userbot.billing.promo_users()
    referrers = userbot.billing.referrers()
    now = datetime.now()
    people = [{**dict(r), "ends_at": subs[r["id"]][3] if r["id"] in subs else "",
               "promos": promos.get(r["id"], []),
               "status": status_code(r, now),
               "cities": sorted(CITIES.get(c, c) for c in search_cities(r["id"])),
               "searches": len(userbot.users.searches(r["id"])), "found": userbot.users.counts_for(r["id"])["total"],
               "referrer": referrers.get(r["id"])}
              for r in userbot.users.all_users()]
    if not full:
        return build_workbook([{**person, "promos": ()} for person in people], [], [], [], money=False)
    return build_workbook(people, subscriptions, userbot.billing.payments(with_test=False), userbot.billing.log_rows())


@router.message(Command("export"))
async def cmd_export(m: Message):
    if not await control.owner_only(m):
        return
    name = f"users-{datetime.now():%Y-%m-%d}.xlsx"
    await m.answer_document(BufferedInputFile(export_bytes(rights.finance(m.from_user.id)), name), caption=userbot.users_line())
