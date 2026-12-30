import json
import logging
import re
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Any

from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, LabeledPrice
from aiohttp import web

from bot import audit, autodelete, control, rights, userbase, userbot, yookassa
from bot.billing import PLAN_TITLE, PLANS, PROMO_MIN, RECEIPT_SNO
from bot.config import settings
from bot.export import STATUSES
from bot.matching import ALL_CITIES
from bot.monitor import BROWSER_PAUSE_KEY
from bot.users import MAX_ACCESS_DAYS

log = logging.getLogger(__name__)
owner_log = logging.getLogger(control.OWNER_LOG)
PEOPLE_SHOWN = 50
QUERY_LEN = 40
MAX_PRICE = 1_000_000
MAX_TRIAL_HOURS = 720
MAX_PROMO_USES = 100_000
MAX_PROMO_DAYS = 365
MAX_GIFT_DAYS = 365
PROMO_CODE = re.compile(r"[A-Za-z0-9_-]{2,30}")
PROVIDER_TOKEN = re.compile(r"\d{5,15}:(LIVE|TEST):[A-Za-z0-9_=+/-]{4,200}")
PEOPLE_STATUSES = tuple(STATUSES)
KASSA_NOT_YOU = "Если это были не вы — уберите ключ в «Админ → Деньги» и выпустите новый секретный ключ в кабинете ЮKassa."
PEOPLE_JOINED = ("7", "30", "90")
PEOPLE_SORTS = ("joined", "seen", "ends")
INCOME_KEYS = ("title", "month", "month_title", "amount", "as_of")


BOT: web.AppKey[Any] = web.AppKey("bot")
hooks: dict[str, Callable[..., Any]] = {}


class Rejected(Exception):
    pass


class Denied(Exception):
    pass


def is_admin(uid: int) -> bool:
    return uid in userbot.admins()


def is_owner(uid: int) -> bool:
    return control.is_owner(uid)


def require_owner(uid: int) -> None:
    if not control.is_owner(uid):
        raise Denied("Только для владельцев из .env")


def owners(handler: Callable[[web.Request], Any]) -> Callable[[web.Request], Any]:
    async def run(request: web.Request) -> web.Response:
        require_owner(uid_of(request))
        return await handler(request)
    return run


def require_finance(uid: int) -> None:
    if not rights.finance(uid):
        raise Denied(rights.MAIN_ONLY)


def finance_only(handler: Callable[[web.Request], Any]) -> Callable[[web.Request], Any]:
    async def run(request: web.Request) -> web.Response:
        require_finance(uid_of(request))
        return await handler(request)
    return run


def bot_of(request: web.Request):
    return request.app[BOT]


def uid_of(request: web.Request) -> int:
    return request["uid"]


async def read_part(part, limit: int, message: str) -> bytes:
    chunks, total = [], 0
    while chunk := await part.read_chunk(256 * 1024):
        total += len(chunk)
        if total > limit:
            raise Rejected(message)
        chunks.append(chunk)
    return b"".join(chunks)


async def read_json(request: web.Request):
    data = await request.json()
    json.dumps(data, ensure_ascii=False).encode("utf-8")
    return data


async def body(request: web.Request) -> dict:
    try:
        data = await read_json(request)
    except (ValueError, RecursionError) as e:
        raise Rejected("Неверный запрос") from e
    if not isinstance(data, dict):
        raise Rejected("Неверный запрос")
    return data


def reply(data: Any = None) -> web.Response:
    return web.json_response({"ok": True} if data is None else data)


def not_found() -> web.Response:
    raise web.HTTPNotFound(text='{"error":"Не найдено"}', content_type="application/json")


def whole(value, low: int, high: int, title: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Rejected(f"{title}: от {low} до {high}")
    return value


def stamp(moment: datetime | None) -> str | None:
    return moment.isoformat(timespec="seconds") if moment else None


def money(now: datetime) -> dict:
    rub = [(p[0], p[3]) for p in userbot.billing.payments(with_test=False) if p[4] == "RUB"]
    month = now.strftime("%Y-%m")
    return {"money": {"month": sum(a for at, a in rub if at.startswith(month)) // 100, "total": sum(a for _, a in rub) // 100,
                      "payments_month": sum(at.startswith(month) for at, _ in rub)},
            "sales_open": userbot.billing.sales_open(), "payments_on": userbot.payments_on()}


def overview(now: datetime, owner: bool = False, finance: bool = False, income: dict | None = None) -> dict:
    store, monitor = control.ctx.store, control.ctx.monitor
    last = monitor.status.get("last_check")
    return {"search": {"paused": store.get_state("paused") == "1",
                       "browser": float(store.get_state(BROWSER_PAUSE_KEY) or 0) > now.timestamp(),
                       "last_check_sec": round((now - last).total_seconds()) if last else None,
                       "posts_hour": store.sent_count(1), "posts_day": store.sent_count(24),
                       "blocks_hour": monitor.count("block"), "account": monitor.status.get("account"),
                       **({"accounts": [{"n": lane.n, "account": lane.account} for lane in monitor.lanes]}
                          if len(getattr(monitor, "lanes", ())) > 1 else {}),
                       "captcha": bool(monitor.status.get("captcha_wait"))},
            "users": userbot.users.counts(userbot.admins()), "support": {"open": userbot.tickets.counts()["open"]}, "owner": owner,
            **(money(now) if finance else {}), **({"income": {key: income[key] for key in INCOME_KEYS}} if income else {})}


def autodelete_view(uid: int) -> dict:
    return {"hours": autodelete.hours_of(uid), "choices": [{"hours": hours, "title": title} for hours, title in autodelete.CHOICES.items()]}


def set_autodelete(uid: int, hours) -> dict:
    if isinstance(hours, bool) or not isinstance(hours, int) or hours not in autodelete.CHOICES:
        raise Rejected("Проверьте срок")
    autodelete.set_hours(uid, hours)
    return {**autodelete_view(uid), "result": autodelete.result(hours)}


async def set_paused(bot, paused: bool, actor: int) -> None:
    store = control.ctx.store
    store.set_state("paused", "1" if paused else "0")
    store.set_state(BROWSER_PAUSE_KEY, "")
    log.info("Админ %s в приложении: поиск %s", actor, "на паузе" if paused else "запущен")
    if not paused:
        control.close_browser()
        await control.announce_resumed(bot, actor)


def person_status(row, now: datetime) -> tuple[str, str]:
    status = userbase.status_code(row, now)
    if status in ("trial", "paid"):
        sub = userbot.billing.get(row["id"])
        return status, f"{'Пробный' if status == 'trial' else 'Подписка'} до {userbot.when(sub.ends_at)}"
    if status == "member":
        return status, f"С доступом {userbot.term_title(row['access_until'])}"
    if status == "admin":
        return status, " · ".join(control.badges(row["id"])) or STATUSES[status]
    return status, STATUSES[status]


def person_line(row, now: datetime | None = None) -> dict:
    status, title = person_status(row, now or datetime.now())
    tester = row["role"] == "tester" and row["id"] not in userbot.admins()
    return {"id": row["id"], "name": row["name"] or "", "username": row["username"] or "", "status": status,
            "status_title": title, "access_until": row["access_until"] if tester else None,
            "joined_at": row["joined_at"], "seen_at": row["seen_at"]}


def choice(value: str, allowed, title: str) -> str:
    if value and value not in allowed:
        raise Rejected(f"Неверный фильтр: {title}")
    return value


def ending(row, code: str, active) -> datetime | None:
    if code in ("paid", "trial"):
        return active.ends_at
    if code == "member" and row["access_until"]:
        return datetime.fromisoformat(row["access_until"])
    return None


def people(query: str, now: datetime, status: str = "", city: str = "", promo: str = "",
           joined: str = "", sort: str = "", owner: bool = False) -> dict:
    if promo and not owner:
        raise Denied(f"Промокоды — {rights.MAIN_ONLY.lower()}")
    query = query.strip()[:QUERY_LEN]
    status = choice(status, PEOPLE_STATUSES, "статус")
    city = choice(city, ALL_CITIES, "город")
    days = int(choice(joined, PEOPLE_JOINED, "срок")) if joined else 0
    sort = choice(sort, PEOPLE_SORTS, "порядок") or "joined"
    if promo and not PROMO_CODE.fullmatch(promo):
        raise Rejected("Неверный фильтр: промокод")
    rows = userbase.find(query) if query else userbot.users.all_users()
    used = userbot.billing.promo_users() if promo else {}
    since = (now - timedelta(days=days)).isoformat(timespec="seconds") if days else ""
    found = []
    for row in rows:
        sub = userbot.billing.get(row["id"])
        active = sub if sub and sub.active(now) else None
        code = userbase.status_code(row, now) if status or sort == "ends" else ""
        if status and code != status:
            continue
        if (city and city not in userbase.search_cities(row["id"])) or (since and (row["joined_at"] or "") < since):
            continue
        if promo and promo.upper() not in map(str.upper, used.get(row["id"], ())):
            continue
        found.append((row, ending(row, code, active)))
    if sort == "ends":
        found.sort(key=lambda pair: (pair[1] is None, pair[1] or now))
    else:
        field = "seen_at" if sort == "seen" else "joined_at"
        found.sort(key=lambda pair: (pair[0][field] or "", pair[0]["id"]), reverse=True)
    return {"counts": userbot.users.counts(userbot.admins()), "found": len(found),
            "items": [person_line(r, now) for r, _ in found[:PEOPLE_SHOWN]]}


def person_money(uid: int) -> dict:
    sub = userbot.billing.get(uid)
    paid = [p for p in userbot.billing.payments(with_test=False) if p[1] == uid]
    return {"trial_used": bool(sub and sub.trial_used), "payments": len(paid),
            "paid_rub": sum(p[3] for p in paid if p[4] == "RUB") // 100}


def person(uid: int, now: datetime | None = None, owner: bool = False, finance: bool = False) -> dict | None:
    row = userbot.users.get(uid)
    if not row:
        return None
    now = now or datetime.now()
    sub = userbot.billing.get(uid)
    if owner and finance:
        extra = person_money(uid)
    elif owner:
        extra = {}
    else:
        left, frees = userbot.billing.admin_room(uid, now)
        extra = {"grant_left": left, "grant_frees": None if left else stamp(frees)}
    return {**person_line(row, now), "role": row["role"], "onboarded": bool(row["onboarded"]), "paused": bool(row["paused"]),
            "admin": uid in userbot.admins(), "owner": control.is_owner(uid), "ends_at": stamp(sub.ends_at) if sub else None,
            "sub_active": bool(sub and sub.active(now)), **extra,
            "finds": userbot.users.counts_for(uid)["total"], "searches": len(userbot.users.searches(uid))}


async def act(bot, uid: int, action: str, actor: int, days=None) -> str:
    if not isinstance(action, str) or action not in userbase.ACTIONS:
        raise Rejected("Неизвестное действие")
    if action in userbase.OWNER_ACTIONS:
        require_owner(actor)
    if uid in userbot.admins() and (action.startswith("g") or action in ("open", "open30", "days")):
        raise Rejected("У админа и так полный доступ")
    if action == "days":
        days = whole(days, 1, MAX_ACCESS_DAYS, "Дней доступа")
    result, notice = userbase.apply(uid, action, days, actor)
    log.info("Админ %s в приложении: %s %s — %s", actor, uid, action, result)
    if notice:
        with suppress(Exception):
            await userbot.send_cover(bot, uid, userbase.notice_image(action), notice)
    return result


def sales() -> dict:
    b = userbot.billing
    return {"open": b.sales_open(), "payments_on": userbot.payments_on() or yookassa.enabled(), "trial_hours": b.trial_hours(),
            "plans": [{"code": code, "title": title, "days": days, "price": b.price(code), "old_price": b.old_price(code)} for code, (title, days) in PLANS.items()],
            "sale_until": b.sale_label_until(),
            "plan_title": PLAN_TITLE,
            "promos": [{"code": code, "percent": percent, "days": days or 0, "max_uses": limit, "uses": uses, "ends_at": ends or None,
                        "active": bool(active)} for code, percent, limit, uses, ends, active, days in b.promos()],
            "payment": payment_view(), "yookassa": yookassa.view()}


def payment_view() -> dict:
    token = userbot.billing.payment_token()
    return {"token_set": bool(token), "token_tail": token[-4:] if token else "", "env": bool(settings.payment_token),
            "on": userbot.payments_on(), "sno": userbot.billing.receipt_sno(), "sno_options": list(RECEIPT_SNO)}


def update_sales(data: dict, actor: int) -> None:
    changes = []
    if "open" in data:
        if not isinstance(data["open"], bool):
            raise Rejected("Проверьте продажи")
        changes.append(lambda: userbot.billing.set_sales_open(data["open"]))
    if "trial_hours" in data:
        hours = whole(data["trial_hours"], 0, MAX_TRIAL_HOURS, "Пробный период, часов")
        changes.append(lambda: userbot.billing.set_trial_hours(hours))
    prices = data.get("prices", [])
    if not isinstance(prices, list) or len(prices) > len(PLANS):
        raise Rejected("Проверьте цены")
    for item in prices:
        if not isinstance(item, dict) or set(item) - {"plan", "rub"} or not isinstance(item.get("plan"), str):
            raise Rejected("Проверьте цены")
        if item["plan"] not in PLANS:
            raise Rejected("Проверьте цены")
        rub = whole(item.get("rub"), 1, MAX_PRICE, "Цена, ₽")
        changes.append(lambda plan=item["plan"], rub=rub: userbot.billing.set_price(plan, rub))
    for change in changes:
        change()
    owner_log.info("Админ %s в приложении: продажи %s", actor, {k: data[k] for k in ("open", "trial_hours", "prices") if k in data})


def add_promo(data: dict, now: datetime, actor: int) -> str:
    code = data.get("code")
    if not isinstance(code, str) or not PROMO_CODE.fullmatch(code.strip()):
        raise Rejected(f"Код: {PROMO_MIN}–30 латинских букв, цифр, _ или -")
    kind = data.get("kind", "percent")
    if kind not in ("percent", "days"):
        raise Rejected("Проверьте вид промокода")
    if len(code.strip()) < PROMO_MIN:
        raise Rejected(f"Код {'на дни подписки' if kind == 'days' else 'на скидку'} — минимум {PROMO_MIN} символов")
    percent = whole(data.get("percent"), 1, 90, "Скидка, %") if kind == "percent" else 0
    gift =whole(data.get("gift_days"), 1, MAX_GIFT_DAYS, "Дней подписки") if kind == "days" else 0
    uses = whole(data.get("max_uses", 0), 0, MAX_PROMO_USES, "Сколько раз")
    days = whole(data.get("days", 0), 0, MAX_PROMO_DAYS, "Дней")
    code = code.strip().upper()
    userbot.billing.add_promo(code, percent, uses, now + timedelta(days=days) if days else None, gift)
    owner_log.info("Админ %s в приложении: промокод %s %s, раз %s, действует дней %s", actor, code,
                   f"+{gift} дн" if gift else f"−{percent}%", uses, days)
    return code


async def set_payment(bot, data: dict, actor: int) -> dict:
    b = userbot.billing
    if data.get("remove") is True:
        b.set_setting("payment_token", "")
        owner_log.info("Админ %s в приложении: ключ оплаты убран", actor)
        return {"result": "Ключ оплаты убран", "payment": payment_view()}
    if "sno" in data:
        if data["sno"] not in ("", *RECEIPT_SNO):
            raise Rejected("Проверьте систему налогообложения")
        b.set_setting("receipt_sno", data["sno"])
    token = data.get("token")
    if token is not None:
        if not isinstance(token, str) or not PROVIDER_TOKEN.fullmatch(token.strip()):
            raise Rejected("Ключ не похож на токен оплаты: он выглядит как 123456789:LIVE:… или 123456789:TEST:…")
        token = token.strip()
        try:
            await bot.create_invoice_link(title="Проверка ключа", description="Проверка ключа оплаты", payload="check",
                                          currency=settings.payment_currency, prices=[LabeledPrice(label="Проверка", amount=10000)],
                                          provider_token=token)
        except TelegramAPIError as e:
            owner_log.warning("Админ %s: Telegram не принял ключ оплаты: %s", actor, e)
            raise Rejected("Telegram не принял ключ: проверьте, что он из бота Робокассы и выдан для этого бота") from e
        b.set_setting("payment_token", token)
        owner_log.info("Админ %s в приложении: ключ оплаты сохранён (…%s, %s)", actor, token[-4:], "тест" if ":TEST:" in token else "боевой")
    return {"result": "Сохранено", "payment": payment_view()}


async def set_yookassa(data: dict, actor: int, bot=None) -> dict:
    b = userbot.billing
    if data.get("remove") is True:
        for key in (yookassa.SHOP, yookassa.KEY, yookassa.TEST):
            b.set_setting(key, "")
        owner_log.info("Админ %s в приложении: ключ ЮKassa убран", actor)
        if bot is not None:
            await userbot.notify_owners(bot, f"🔑 Ключ ЮKassa убран в приложении (админ <code>{actor}</code>): оплата через ЮKassa выключена. "
                                             f"{KASSA_NOT_YOU}")
        return {"result": "Ключ ЮKassa убран", "yookassa": yookassa.view()}
    shop, secret = data.get("shop"), data.get("secret")
    if not isinstance(shop, str) or not yookassa.SHOP_ID.fullmatch(shop.strip()):
        raise Rejected("shopId — число из кабинета ЮKassa: «Интеграция → Ключи API»")
    if not isinstance(secret, str) or not yookassa.SECRET.fullmatch(secret.strip()):
        raise Rejected("Секретный ключ начинается с live_ или test_")
    shop, secret = shop.strip(), secret.strip()
    audit.hide(secret)
    try:
        test = await yookassa.check(shop, secret)
    except yookassa.Refused as e:
        owner_log.warning("Админ %s: ЮKassa не приняла ключ (магазин %s, …%s): %s", actor, shop, secret[-4:], e.status)
        raise Rejected("ЮKassa не приняла ключ: проверьте shopId и секретный ключ") from None
    except yookassa.Unreachable:
        raise Rejected("ЮKassa сейчас не отвечает, попробуйте позже") from None
    b.set_setting(yookassa.SHOP, shop)
    b.set_setting(yookassa.KEY, secret)
    b.set_setting(yookassa.TEST, "1" if test else "0")
    owner_log.info("Админ %s в приложении: ключ ЮKassa сохранён (магазин %s, …%s, %s)", actor, shop, secret[-4:], "тест" if test else "боевой")
    if bot is not None:
        await userbot.notify_owners(bot, f"🔑 Ключ ЮKassa сменён в приложении (админ <code>{actor}</code>): магазин <code>{shop}</code>, "
                                         f"ключ …{secret[-4:]}, {'тестовый' if test else 'боевой'}. {KASSA_NOT_YOU}")
    return {"result": "Ключ ЮKassa сохранён", "yookassa": yookassa.view()}


def stop_promo(code: str, actor: int) -> bool:
    if not PROMO_CODE.fullmatch(code):
        return False
    done = userbot.billing.stop_promo(code)
    owner_log.info("Админ %s в приложении: промокод %s выключен — %s", actor, code.upper(), done)
    return done


EXPORT_LIMIT, EXPORT_WINDOW = 10, timedelta(hours=1)
EXPORT_BUSY = "Не больше 10 выгрузок в час, подождите"
exports: dict[int, list[datetime]] = {}


def export_turn(actor: int, now: datetime) -> bool:
    recent = [at for at in exports.get(actor, []) if now - at < EXPORT_WINDOW]
    if len(recent) >= EXPORT_LIMIT:
        exports[actor] = recent
        return False
    exports[actor] = [*recent, now]
    return True


async def export_person(bot, uid: int, actor: int, now: datetime) -> str:
    from bot import subject_export

    if not export_turn(actor, now):
        raise Rejected(EXPORT_BUSY)
    finance = rights.finance(actor)
    data = subject_export.to_bytes(subject_export.build(userbot.users.db, uid, now, finance))
    await bot.send_document(actor, BufferedInputFile(data, f"data-{uid}-{now:%Y-%m-%d}.json"), caption=f"Данные человека, ID {uid}")
    log.info("Админ %s выгрузил данные человека %s", actor, uid)
    for owner in rights.main_owners():
        if owner != actor:
            with suppress(Exception):
                await bot.send_message(owner, f"📤 Выгрузка данных: ID {actor} выгрузил данные ID {uid}")
    return "Файл отправлен в личку"


async def export(bot, uid: int, now: datetime) -> None:
    name = f"users-{now:%Y-%m-%d}.xlsx"
    await bot.send_document(uid, BufferedInputFile(userbase.export_bytes(rights.finance(uid)), name), caption=userbot.users_line())
