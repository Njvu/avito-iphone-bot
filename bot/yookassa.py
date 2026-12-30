import ipaddress
import logging
import re
import secrets
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx

from bot import audit, control, userbot
from bot.billing import PLANS, clean_promo, stamp
from bot.config import settings
from bot.refunds import API_CHARGE

log = logging.getLogger(__name__)
owner_log = logging.getLogger(control.OWNER_LOG)
API = "https://api.yookassa.ru/v3"
HOOK = "/api/yookassa"
SITE = "https://example.com"
RETURN_PATH = "/paid"
TIMEOUT = 15.0
SHOP, KEY, TEST = "yookassa_shop", "yookassa_key", "yookassa_test"
SHOP_ID = re.compile(r"\d{3,12}")
SECRET = re.compile(r"(?:test|live)_[A-Za-z0-9_-]{8,200}")
OBJECT_ID = re.compile(r"[A-Za-z0-9-]{20,64}")
NETS = tuple(ipaddress.ip_network(net) for net in ("185.71.76.0/27", "185.71.77.0/27", "77.75.153.0/25", "77.75.156.11/32",
                                                   "77.75.156.35/32", "77.75.154.128/25", "2a02:5180::/32"))
SBP = "sbp"
METHODS = ("", SBP)
METHOD_TITLES = {"sbp": "СБП", "bank_card": "картой", "sberbank": "SberPay", "yoo_money": "ЮMoney", "tinkoff_bank": "T-Pay"}
PAYMENT_EVENTS = frozenset({"payment.succeeded", "payment.canceled"})
REFUND_EVENTS = frozenset({"refund.succeeded"})
PENDING, SUCCEEDED, CANCELED, TEST_DONE, REVIEW = "pending", "succeeded", "canceled", "test", "review"
REUSE = timedelta(minutes=15)
CREATE_LIMIT, CREATE_WINDOW = 10, timedelta(hours=1)
SWEEP_AFTER, SWEEP_UNTIL, SWEEP_EVERY, SWEEP_BATCH = timedelta(minutes=2), timedelta(hours=26), timedelta(minutes=5), 5
LOST_AFTER = timedelta(hours=24)
REFUND_SLOW, REPAIR_AFTER = timedelta(days=7), timedelta(minutes=10)
COLUMNS = "id, user_id, plan, promo, hold, amount, method, test, status, url, created_at"
UNAVAILABLE = "Оплата сейчас недоступна"
FAILED = "Не удалось начать оплату, попробуйте позже"
TOO_OFTEN = "Слишком много попыток оплаты, попробуйте через час"
SBP_IN_TEST = "В тестовом магазине ЮKassa СБП недоступна, оплатите картой"
REVIEW_TEXT = "Оплата получена, администратор проверит её и включит подписку."
DAY_WORDS = ("день", "дня", "дней")
CHARGE = API_CHARGE
BY_HAND = "Верните деньги в кабинете ЮKassa и нажмите «Вернула вручную — записать»"
CREATING = "Оплата уже создаётся, подождите"
REFUND_BUSY = "Возврат по этой оплате уже отправляется — подождите минуту и откройте обращение заново"
REFUND_CHECKS, REFUND_WINDOW = 30, 60.0
transport: httpx.AsyncBaseTransport | None = None
creating: set[int] = set()
refunding: set[str] = set()
refund_checks: deque = deque()


class Unreachable(Exception):
    pass


class Refused(Exception):
    def __init__(self, status: int, code: str = "", text: str = ""):
        super().__init__(f"HTTP {status} {code} {text}".strip())
        self.status, self.code, self.text = status, code, text


class Problem(Exception):
    pass


@dataclass(frozen=True)
class Payment:
    id: str
    uid: int
    plan: str
    promo: str
    hold: str
    amount: int
    method: str
    test: bool
    status: str
    url: str
    created_at: str


def db():
    return userbot.billing.db


def keys() -> tuple[str, str] | None:
    shop, key = userbot.billing.setting(SHOP) or "", userbot.billing.setting(KEY) or ""
    if key:
        audit.hide(key)
    return (shop, key) if shop and key else None


def enabled() -> bool:
    return keys() is not None


def sandbox() -> bool:
    found = keys()
    return bool(found) and (found[1].startswith("test_") or userbot.billing.setting(TEST) == "1")


def site() -> str:
    parts = urlsplit(settings.webapp_url)
    return f"https://{parts.netloc}" if parts.scheme == "https" and parts.netloc else SITE


def view() -> dict:
    found = keys()
    return {"set": bool(found), "shop": found[0] if found else "", "tail": found[1][-4:] if found else "", "test": sandbox(),
            "hook": site() + HOOK}


def trusted(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr.version == net.version and addr in net for net in NETS)


async def request(method: str, path: str, auth: tuple[str, str], body: dict | None = None, idem: str = "") -> dict:
    headers = {"Idempotence-Key": idem or uuid.uuid4().hex} if method == "POST" else {}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, transport=transport) as client:
            response = await client.request(method, API + path, auth=auth, json=body, headers=headers)
    except httpx.HTTPError as e:
        raise Unreachable(type(e).__name__) from None
    if response.status_code >= 500 or response.status_code == 429:
        raise Unreachable(f"HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code >= 400 or not isinstance(data, dict):
        found = data if isinstance(data, dict) else {}
        raise Refused(response.status_code, str(found.get("code") or "")[:40], str(found.get("description") or "")[:200])
    return data


async def check(shop: str, key: str) -> bool:
    me = await request("GET", "/me", (shop, key))
    account = str(me.get("account_id") or "")
    if account and account != shop:
        raise Refused(200, "account", "shopId не совпадает с ключом")
    return me.get("test") is True or key.startswith("test_")


def payment_of(row) -> Payment | None:
    if not row:
        return None
    pid, uid, plan, promo, hold, amount, method, test, status, url, created = row
    return Payment(pid, uid, plan or "", promo or "", hold or "", amount or 0, method or "", bool(test), status or "", url or "",
                   created or "")


def find(pid: str) -> Payment | None:
    return payment_of(db().execute(f"SELECT {COLUMNS} FROM yookassa_payments WHERE id=?", (pid,)).fetchone())


def recent(uid: int, plan: str, promo: str, method: str, amount: int, test: bool, now: datetime) -> Payment | None:
    return payment_of(db().execute(
        f"SELECT {COLUMNS} FROM yookassa_payments WHERE user_id=? AND status=? AND plan=? AND promo=? AND method=? AND amount=? "
        "AND test=? AND created_at>=? ORDER BY created_at DESC LIMIT 1",
        (uid, PENDING, plan, promo, method, amount, int(test), stamp(now - REUSE))).fetchone())


def created(uid: int, now: datetime) -> int:
    return db().execute("SELECT COUNT(*) FROM yookassa_payments WHERE user_id=? AND created_at>=?",
                        (uid, stamp(now - CREATE_WINDOW))).fetchone()[0]


def save(payment: Payment) -> None:
    with db():
        db().execute(f"INSERT INTO yookassa_payments({COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (payment.id, payment.uid, payment.plan, payment.promo, payment.hold, payment.amount, payment.method,
                      int(payment.test), payment.status, payment.url, payment.created_at))


def claim(pid: str, status: str, now: datetime) -> bool:
    with db():
        return db().execute("UPDATE yookassa_payments SET status=?, done_at=? WHERE id=? AND status=?",
                            (status, stamp(now), pid, PENDING)).rowcount == 1


def unclaim(pid: str, status: str) -> None:
    with db():
        db().execute("UPDATE yookassa_payments SET status=?, done_at=NULL WHERE id=? AND status=?", (PENDING, pid, status))


def checked(pid: str, now: datetime) -> None:
    with db():
        db().execute("UPDATE yookassa_payments SET checked_at=? WHERE id=?", (stamp(now), pid))


def payment_body(uid: int, plan: str, promo: str, hold: str, price: int, method: str) -> dict:
    body = {"amount": {"value": f"{price}.00", "currency": "RUB"}, "capture": True,
            "confirmation": {"type": "redirect", "return_url": site() + RETURN_PATH},
            "description": f"iPhone Finder — {audit.plural(PLANS[plan][1], DAY_WORDS)}"[:128],
            "metadata": {"uid": str(uid), "plan": plan, "promo": promo, "hold": hold}}
    if method:
        body["payment_method_data"] = {"type": method}
    return body


def promo_waiting(uid: int, promo: str, now: datetime) -> bool:
    return db().execute("SELECT 1 FROM yookassa_payments WHERE user_id=? AND promo=? AND status=? AND created_at>=? LIMIT 1",
                        (uid, promo, PENDING, stamp(now - SWEEP_UNTIL))).fetchone() is not None


async def start(uid: int, plan: str, promo: str, method: str, now: datetime) -> str:
    if uid in creating:
        raise Problem(CREATING)
    creating.add(uid)
    try:
        return await create(uid, plan, promo, method, now)
    finally:
        creating.discard(uid)


async def create(uid: int, plan: str, promo: str, method: str, now: datetime) -> str:
    auth, b = keys(), userbot.billing
    if not auth or plan not in PLANS or method not in METHODS:
        raise Problem(UNAVAILABLE)
    promo, test = clean_promo(promo), sandbox()
    price = b.final_price(plan, promo, uid, now)
    if not price:
        raise Problem("Цена не задана")
    if found := recent(uid, plan, promo, method, price, test, now):
        return found.url
    if created(uid, now) >= CREATE_LIMIT:
        raise Problem(TOO_OFTEN)
    hold = secrets.token_hex(4) if promo else ""
    if promo:
        if b.promo_hold(promo, uid) is not None or promo_waiting(uid, promo, now):
            raise Problem(userbot.PROMO_BUSY)
        if not b.reserve_promo(promo, uid, now, hold):
            raise Problem(userbot.PROMO_GONE)
    try:
        data = await request("POST", "/payments", auth, payment_body(uid, plan, promo, hold, price, method))
    except (Unreachable, Refused) as e:
        if promo:
            b.drop_hold(promo, uid, hold)
        owner_log.warning("ЮKassa не создала платёж для %s (%s, %s): %s", uid, plan, method or "выбор способа", e)
        raise Problem(SBP_IN_TEST if test and method == SBP and isinstance(e, Refused) else FAILED) from None
    pid, url = data.get("id"), (data.get("confirmation") or {}).get("confirmation_url")
    if (not isinstance(pid, str) or not OBJECT_ID.fullmatch(pid) or data.get("status") != PENDING
            or not isinstance(url, str) or not url.startswith("https://")):
        if promo:
            b.drop_hold(promo, uid, hold)
        owner_log.error("ЮKassa вернула странный ответ на создание платежа для %s: статус %s", uid, data.get("status"))
        raise Problem(FAILED)
    test = test or data.get("test") is True
    save(Payment(pid, uid, plan, promo, hold, price, method, test, PENDING, url, stamp(now)))
    owner_log.info("ЮKassa: платёж %s для %s, %s, %s ₽, %s%s", pid, uid, plan, price, METHOD_TITLES.get(method, "выбор способа"),
                   ", тест" if test else "")
    return url


def mismatch(found: Payment, payment: dict) -> str:
    if not found.uid or userbot.users.get(found.uid) is None:
        return "человек удалил свои данные"
    if payment.get("id") != found.id:
        return "ЮKassa вернула другой платёж"
    amount = payment.get("amount") if isinstance(payment.get("amount"), dict) else {}
    try:
        value = Decimal(str(amount.get("value")))
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite() or value != Decimal(found.amount) or amount.get("currency") != "RUB":
        return f"сумма {str(amount.get('value'))[:20]} {str(amount.get('currency'))[:5]} вместо {found.amount} ₽"
    meta = payment.get("metadata") if isinstance(payment.get("metadata"), dict) else {}
    if str(meta.get("uid")) != str(found.uid):
        return "в платеже другой человек"
    if meta.get("plan") != found.plan or found.plan not in PLANS:
        return "в платеже другой срок"
    if (meta.get("promo") or "") != found.promo:
        return "в платеже другой промокод"
    return ""


async def tell(bot, uid: int, text: str, image: str) -> None:
    if not uid:
        return
    try:
        await userbot.send_cover(bot, uid, image, text)
    except Exception as e:
        log.info("ЮKassa: сообщение об оплате не дошло до %s: %s", uid, e)


def method_of(payment: dict) -> str:
    kind = (payment.get("payment_method") or {}).get("type") if isinstance(payment.get("payment_method"), dict) else ""
    return METHOD_TITLES.get(kind, str(kind or "")[:20])


async def succeeded(bot, found: Payment, payment: dict, now: datetime) -> int:
    b, uid = userbot.billing, found.uid
    reason, how = mismatch(found, payment), method_of(payment)
    if found.test or payment.get("test") is True:
        if not claim(found.id, TEST_DONE, now):
            return 200
        if found.promo:
            b.drop_hold(found.promo, uid, found.hold)
        owner_log.info("ЮKassa: тестовая оплата %s от %s, подписку не трогаю%s", found.id, uid, f" ({reason})" if reason else "")
        await userbot.notify_owners(bot, f"🧪 Тестовая оплата через ЮKassa от <code>{uid}</code>, {found.amount} ₽, подписку не трогаю")
        await tell(bot, uid, userbot.TEST_PAID, "support")
        return 200
    if reason:
        if not claim(found.id, REVIEW, now):
            return 200
        owner_log.error("ЮKassa: оплата %s от %s требует проверки: %s", found.id, uid, reason)
        await userbot.notify_owners(bot, f"⚠️ Оплата через ЮKassa требует проверки: <code>{uid}</code>, платёж <code>{found.id}</code> — {reason}. "
                                         "Подписка не включена.")
        audit.record("support", "Оплата требует проверки", uid or None, uid, {"via": "yookassa", "reason": reason, "payment": found.id})
        await tell(bot, uid, REVIEW_TEXT, "support")
        return 200
    if not claim(found.id, SUCCEEDED, now):
        return 200
    try:
        text = await userbot.credit(bot, uid, found.plan, found.promo, f"{CHARGE}{found.id}", found.id, found.amount * 100, "RUB", now,
                                    via="yookassa", label=f"через ЮKassa{f' ({how})' if how else ''}, {found.amount} ₽")
    except Exception:
        unclaim(found.id, SUCCEEDED)
        log.exception("ЮKassa: оплата %s от %s получена, но не зачислена — повторю", found.id, uid)
        return 503
    if text:
        await tell(bot, uid, text, "paid")
    return 200


def canceled(found: Payment, payment: dict, now: datetime) -> None:
    if not claim(found.id, CANCELED, now):
        return
    if found.promo:
        userbot.billing.drop_hold(found.promo, found.uid, found.hold)
    details = payment.get("cancellation_details") if isinstance(payment.get("cancellation_details"), dict) else {}
    log.info("ЮKassa: платёж %s от %s отменён (%s)", found.id, found.uid, str(details.get("reason") or "")[:40])


async def verify(bot, found: Payment, auth: tuple[str, str], now: datetime) -> int:
    try:
        payment = await request("GET", f"/payments/{found.id}", auth)
    except Unreachable as e:
        log.warning("ЮKassa: не удалось проверить платёж %s: %s", found.id, e)
        return 503
    except Refused as e:
        checked(found.id, now)
        if e.status == 404:
            if found.test:
                if claim(found.id, CANCELED, now):
                    log.info("ЮKassa: тестовый платёж %s не найден (ключ сменился), закрываю", found.id)
            elif found.created_at <= stamp(now - LOST_AFTER) and claim(found.id, REVIEW, now):
                owner_log.warning("ЮKassa: платёж %s от %s сутки не находится по текущему ключу", found.id, found.uid)
                await userbot.notify_owners(bot, f"⚠️ Платёж ЮKassa <code>{found.id}</code> от <code>{found.uid}</code> сутки не находится "
                                                 "по текущему ключу. Если человек платил — проверьте в кабинете ЮKassa.")
            else:
                log.warning("ЮKassa: платёж %s не найден по текущему ключу, проверю позже", found.id)
            return 200
        log.warning("ЮKassa отказала в проверке платежа %s: %s", found.id, e)
        return 503
    checked(found.id, now)
    status = payment.get("status")
    if status == SUCCEEDED and payment.get("paid") is True:
        return await succeeded(bot, found, payment, now)
    if status == CANCELED:
        canceled(found, payment, now)
    return 200


REFUND_COLUMNS = "id, payment_id, amount, at, actor, ticket, status"


def remember_refund(rid: str, pid: str, rub: int, now: datetime) -> bool:
    with db():
        return db().execute(f"INSERT OR IGNORE INTO yookassa_refunds({REFUND_COLUMNS}) VALUES(?,?,?,?,?,?,?)",
                            (rid, pid, rub, stamp(now), None, None, SUCCEEDED)).rowcount == 1


def own_refund(rid: str, pid: str, rub: int, now: datetime, actor: int, ticket: int, status: str) -> None:
    with db():
        db().execute(f"INSERT INTO yookassa_refunds({REFUND_COLUMNS}) VALUES(?,?,?,?,?,?,?) "
                     "ON CONFLICT(id) DO UPDATE SET actor=excluded.actor, ticket=excluded.ticket",
                     (rid, pid, rub, stamp(now), actor, ticket, status))


def refund_state(rid: str) -> str | None:
    row = db().execute("SELECT status FROM yookassa_refunds WHERE id=?", (rid,)).fetchone()
    return (row[0] or SUCCEEDED) if row else None


def mark_refund(rid: str, status: str, now: datetime) -> bool:
    with db():
        return db().execute("UPDATE yookassa_refunds SET status=?, checked_at=? WHERE id=? AND status=?",
                            (status, stamp(now), rid, PENDING)).rowcount == 1


def refunded_for(pid: str, ticket: int) -> bool:
    return db().execute("SELECT 1 FROM yookassa_refunds WHERE payment_id=? AND ticket=? AND status<>?",
                        (pid, ticket, CANCELED)).fetchone() is not None


def refunded_elsewhere(pid: str, ticket: int) -> bool:
    return db().execute("SELECT 1 FROM yookassa_refunds WHERE payment_id=? AND COALESCE(ticket, -1)<>? AND status<>?",
                        (pid, ticket, CANCELED)).fetchone() is not None


def money_of(value) -> Decimal | None:
    found = value if isinstance(value, dict) else {}
    try:
        amount = Decimal(str(found.get("value")))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def stopped(sent: int, text: str) -> Problem:
    done = f"Через ЮKassa уже вернулось {sent} ₽, ушедшее повторно не отправится. " if sent else ""
    return Problem(f"{done}{text}")


async def refund_one(part, pid: str, ticket: int, actor: int, auth: tuple[str, str], now: datetime, sent: int) -> None:
    if refunded_elsewhere(pid, ticket):
        raise stopped(sent, f"По оплате {part.paid} ₽ уже был возврат в ЮKassa. Проверьте кабинет ЮKassa. {BY_HAND}")
    try:
        payment = await request("GET", f"/payments/{pid}", auth)
    except Unreachable:
        raise stopped(sent, "ЮKassa не ответила. Нажмите ещё раз через минуту") from None
    except Refused as e:
        owner_log.warning("ЮKassa не отдала платёж %s для возврата (обращение №%s): %s", pid, ticket, e)
        raise stopped(sent, f"ЮKassa не нашла оплату {part.paid} ₽. {BY_HAND}") from None
    raw = payment.get("refunded_amount")
    already = money_of(raw)
    if raw is not None and (already is None or already > 0):
        raise stopped(sent, f"По оплате {part.paid} ₽ в ЮKassa уже есть возврат. Проверьте кабинет ЮKassa. {BY_HAND}")
    body = {"payment_id": pid, "amount": {"value": f"{part.amount}.00", "currency": "RUB"}, "description": f"Возврат по обращению №{ticket}"}
    try:
        data = await request("POST", "/refunds", auth, body, idem=f"refund-{ticket}-{pid}")
    except Unreachable as e:
        owner_log.warning("ЮKassa не ответила на возврат по платежу %s (обращение №%s): %s", pid, ticket, e)
        raise stopped(sent, "ЮKassa не ответила на возврат. Через минуту проверьте кабинет ЮKassa: если возврат есть — нажмите "
                            "«Вернула вручную — записать», если нет — «Вернуть через ЮKassa» ещё раз") from None
    except Refused as e:
        owner_log.warning("ЮKassa не приняла возврат по платежу %s (обращение №%s): %s", pid, ticket, e)
        raise stopped(sent, f"ЮKassa не приняла возврат {part.amount} ₽. {BY_HAND}") from None
    rid = data.get("id")
    if not isinstance(rid, str) or not OBJECT_ID.fullmatch(rid) or data.get("status") not in (PENDING, SUCCEEDED):
        owner_log.warning("ЮKassa: возврат по платежу %s (обращение №%s) в статусе %s", pid, ticket, data.get("status"))
        raise stopped(sent, f"ЮKassa не провела возврат {part.amount} ₽. {BY_HAND}")
    own_refund(rid, pid, part.amount, now, actor, ticket, data["status"])
    audit.record("support", f"Возврат через ЮKassa по обращению №{ticket}", actor, str(ticket),
                 {"ticket": ticket, "amount": part.amount, "payment": pid, "refund": rid, "status": data.get("status")})
    owner_log.info("ЮKassa: возврат %s ₽ по платежу %s, обращение №%s, %s", part.amount, pid, ticket, data.get("status"))


def via_api(charge_id: str) -> bool:
    return str(charge_id or "").startswith(CHARGE)


async def refund_parts(parts: list, ticket: int, actor: int, now: datetime) -> int:
    mine = [part for part in parts if via_api(part.charge_id)]
    if not mine:
        return 0
    auth = keys()
    if not auth:
        raise Problem(f"Ключа ЮKassa нет. {BY_HAND}")
    pids = {part.charge_id.removeprefix(CHARGE) for part in mine}
    if pids & refunding:
        raise Problem(REFUND_BUSY)
    refunding.update(pids)
    try:
        sent = 0
        for part in mine:
            pid = part.charge_id.removeprefix(CHARGE)
            if not refunded_for(pid, ticket):
                await refund_one(part, pid, ticket, actor, auth, now, sent)
            sent += part.amount
        return sent
    finally:
        refunding.difference_update(pids)


def refund_turn(moment: float) -> bool:
    while refund_checks and moment - refund_checks[0] > REFUND_WINDOW:
        refund_checks.popleft()
    if len(refund_checks) >= REFUND_CHECKS:
        return False
    refund_checks.append(moment)
    return True


async def refund_event(bot, rid: str, auth: tuple[str, str], now: datetime) -> int:
    if refund_state(rid) not in (None, PENDING):
        return 200
    if not refund_turn(time.monotonic()):
        log.warning("ЮKassa: слишком много уведомлений о возвратах, проверю позже")
        return 503
    try:
        refund = await request("GET", f"/refunds/{rid}", auth)
    except Unreachable as e:
        log.warning("ЮKassa: не удалось проверить возврат %s: %s", rid, e)
        return 503
    except Refused as e:
        log.warning("ЮKassa отказала в проверке возврата %s: %s", rid, e)
        return 200 if e.status == 404 else 503
    pid = refund.get("payment_id")
    found = find(pid) if isinstance(pid, str) and OBJECT_ID.fullmatch(pid) else None
    if not found or refund.get("id") != rid or refund.get("status") != SUCCEEDED:
        log.info("ЮKassa: возврат %s не по платежу из приложения или ещё не прошёл", rid)
        return 200
    if refund_state(rid) == PENDING:
        mark_refund(rid, SUCCEEDED, now)
        return 200
    if found.id in refunding:
        return 503
    amount = refund.get("amount") if isinstance(refund.get("amount"), dict) else {}
    try:
        rub = int(Decimal(str(amount.get("value"))))
    except (InvalidOperation, ValueError, OverflowError):
        rub = 0
    if not remember_refund(rid, found.id, rub, now):
        return 200
    owner_log.info("ЮKassa: возврат %s ₽ по платежу %s от %s", rub, found.id, found.uid)
    await userbot.notify_owners(bot, f"↩️ ЮKassa вернула {rub} ₽ по оплате <code>{found.uid}</code>. Если возврат делали в кабинете ЮKassa, "
                                     "нажмите «Вернула вручную — записать» в обращении человека — так закроется подписка.")
    return 200


async def notification(bot, body, now: datetime | None = None) -> int:
    now = now or datetime.now()
    if not isinstance(body, dict) or body.get("type") != "notification" or not isinstance(body.get("event"), str):
        return 400
    event, obj = body["event"], body.get("object")
    if event not in PAYMENT_EVENTS | REFUND_EVENTS:
        return 200
    if not isinstance(obj, dict) or not isinstance(obj.get("id"), str) or not OBJECT_ID.fullmatch(obj["id"]):
        return 400
    auth = keys()
    if not auth:
        log.warning("ЮKassa: уведомление %s, а ключа нет — проверить нечем", event)
        return 503
    if event in REFUND_EVENTS:
        return await refund_event(bot, obj["id"], auth, now)
    found = find(obj["id"])
    if not found:
        log.info("ЮKassa: уведомление о платеже %s не из приложения, пропускаю", obj["id"])
        return 200
    if found.status != PENDING:
        return 200
    return await verify(bot, found, auth, now)


async def sweep(bot, now: datetime) -> None:
    repair(now)
    auth = keys()
    await give_up(bot, now, auth)
    if not auth:
        return
    rows = db().execute(f"SELECT {COLUMNS} FROM yookassa_payments WHERE status=? AND created_at<=? AND created_at>=? "
                        "AND (checked_at IS NULL OR checked_at<=?) ORDER BY COALESCE(checked_at, ''), created_at LIMIT ?",
                        (PENDING, stamp(now - SWEEP_AFTER), stamp(now - SWEEP_UNTIL), stamp(now - SWEEP_EVERY), SWEEP_BATCH)).fetchall()
    for row in rows:
        if await verify(bot, payment_of(row), auth, now) == 503:
            return
    await refund_sweep(bot, auth, now)


async def give_up(bot, now: datetime, auth: tuple[str, str] | None) -> None:
    rows = db().execute(f"SELECT {COLUMNS} FROM yookassa_payments WHERE status=? AND created_at<? "
                        "AND (checked_at IS NULL OR checked_at<=?) ORDER BY COALESCE(checked_at, ''), created_at LIMIT ?",
                        (PENDING, stamp(now - SWEEP_UNTIL), stamp(now - SWEEP_EVERY), SWEEP_BATCH)).fetchall()
    for found in map(payment_of, rows):
        if auth and await verify(bot, found, auth, now) == 200:
            continue
        if found.test:
            canceled(found, {}, now)
            continue
        if not claim(found.id, REVIEW, now):
            continue
        owner_log.warning("ЮKassa: платёж %s от %s больше суток не удалось проверить или зачислить", found.id, found.uid)
        await userbot.notify_owners(bot, f"⚠️ Платёж ЮKassa <code>{found.id}</code> от <code>{found.uid}</code> на {found.amount} ₽ "
                                         "больше суток не удалось проверить или зачислить. Подписка не включена — "
                                         "если человек платил, проверьте в кабинете ЮKassa.")


def repair(now: datetime) -> None:
    rows = db().execute("SELECT id, user_id FROM yookassa_payments y WHERE status=? AND done_at<=? "
                        "AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.charge_id=?||y.id)",
                        (SUCCEEDED, stamp(now - REPAIR_AFTER), CHARGE)).fetchall()
    for pid, uid in rows:
        unclaim(pid, SUCCEEDED)
        owner_log.warning("ЮKassa: оплата %s от %s отмечена, но не зачислена — проверю ещё раз", pid, uid)


async def refund_sweep(bot, auth: tuple[str, str], now: datetime) -> None:
    rows = db().execute("SELECT r.id, r.amount, r.at, r.ticket, p.user_id FROM yookassa_refunds r "
                        "LEFT JOIN yookassa_payments p ON p.id=r.payment_id WHERE r.status=? AND r.at<=? "
                        "AND (r.checked_at IS NULL OR r.checked_at<=?) ORDER BY COALESCE(r.checked_at, ''), r.at LIMIT ?",
                        (PENDING, stamp(now - SWEEP_AFTER), stamp(now - SWEEP_EVERY), SWEEP_BATCH)).fetchall()
    for rid, rub, at, ticket, uid in rows:
        try:
            refund = await request("GET", f"/refunds/{rid}", auth)
        except Unreachable as e:
            log.warning("ЮKassa: не удалось проверить возврат %s: %s", rid, e)
            return
        except Refused as e:
            log.warning("ЮKassa отказала в проверке возврата %s: %s", rid, e)
            refund = {}
        status = refund.get("status") if refund.get("id") == rid else None
        where = f" по обращению №{ticket}" if ticket else ""
        if status == SUCCEEDED:
            mark_refund(rid, SUCCEEDED, now)
        elif status == CANCELED:
            if not mark_refund(rid, CANCELED, now):
                continue
            closed = ", а подписка уже закрыта" if ticket and userbot.billing.refund_for_ticket(ticket) else ""
            owner_log.error("ЮKassa отменила возврат %s (%s ₽, %s)%s", rid, rub, uid, where)
            await userbot.notify_owners(bot, f"⚠️ ЮKassa отменила возврат {rub} ₽{where}, человек <code>{uid}</code>: деньги не ушли{closed}. "
                                             "Верните вручную в кабинете ЮKassa.")
        elif at <= stamp(now - REFUND_SLOW):
            if not mark_refund(rid, REVIEW, now):
                continue
            owner_log.warning("ЮKassa: возврат %s (%s ₽, %s)%s неделю в обработке", rid, rub, uid, where)
            await userbot.notify_owners(bot, f"⚠️ Возврат ЮKassa {rub} ₽{where}, человек <code>{uid}</code>, неделю в обработке. "
                                             "Проверьте его в кабинете ЮKassa.")
        else:
            mark_refund(rid, PENDING, now)
