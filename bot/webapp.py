import asyncio
import json
import logging
import math
import re
import time
from collections import deque
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from html import escape
from itertools import islice
from pathlib import Path
from urllib.parse import parse_qsl, quote

from aiogram.utils.web_app import check_webapp_signature, safe_parse_webapp_init_data
from aiohttp import web

from bot import (admin_access, admin_audit, admin_erasures, admin_groups, admin_income, admin_ops, admin_partner, admin_revenue, admin_search, admin_support, adminapi,
                 audit, consent, control, erasures, features, forget, forget_requests, rights, support, userbase, userbot, yookassa)
from bot.billing import PLAN_TITLE, PLANS, REFERRAL_DAYS, TRIAL, clean_promo
from bot.clean import visible
from bot.config import settings
from bot.export import STATUSES as STATUS_TITLES
from bot.limits import PLAN, PLAN_LIMITS, limit_note, scope, too_many
from bot.market import Market
from bot.matching import CITIES, DROP_DEPTHS, MAX_WORDS, TOO_MANY_WORDS, Filters, clean_words
from bot.models import ALL_MODELS
from bot.stock import GRADES, PERIODS, SIMS, STATUSES, Stock

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent / "webapp"
AUTH_MAX_AGE = timedelta(hours=24)
ADMIN_WRITE_MAX_AGE = timedelta(hours=6)
AUTH_FUTURE = timedelta(seconds=60)
INDEX_CHECK = 5.0
index_cache = {"checked": float("-inf"), "mark": "", "text": ""}
HOST, PORT = "127.0.0.1", 8090
MAX_MONEY = 10_000_000
NAME_LEN = 40
SEARCH_NEEDS_SUB = "Поиск объявлений доступен по подписке"
TEXT_LEN = 200
MAX_STOCK = 1000
OPEN_PATHS = {"/api/me", "/api/options", "/api/consent", "/api/promo/redeem", "/api/forget-me"}
CONSENT_ACTIONS = frozenset({("POST", "/api/invoice"), ("POST", "/api/payment"), ("POST", "/api/stock")})
READ_POSTS = {"/api/searches/preview"}
NO_PROFILE_POSTS = READ_POSTS | {"/api/forget-me"}
CHANGES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
BAD_LOGIN, NOT_ADMIN, OWNER_AREA = "Вход в приложение отклонён", "Не админ открыл админку", "Админ открыл раздел владельца"
TOO_MANY = "Слишком много запросов"
TOO_MANY_TEXT = "Слишком много запросов, подождите минуту"
IP_LIMIT, IP_WINDOW, IP_KEYS = 600, 60.0, 10_000
DEFAULTS = Filters()
PROMO_LOCKED = "Слишком много неверных промокодов, попробуйте через час"
PROMO_BUSY = "Промокоды сейчас недоступны, попробуйте позже"
PROMO_WRONG_ALL, PROMO_PAUSE = 200, 900.0
GIFT_IN_DISCOUNT = "Это промокод на дни подписки: активируйте его в карточке «Промокод на дни подписки»"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org")
PAGE_HEADERS = {"Cache-Control": "no-store", "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer"}
ADMIN_SECTIONS = (admin_ops, admin_search, admin_access, admin_groups, admin_revenue, admin_partner, admin_income, admin_audit, admin_support, admin_erasures)
SECTION_SCRIPTS = tuple(f"admin-{m.__name__.rsplit('_', 1)[1]}.js" for m in ADMIN_SECTIONS)
PUBLIC_FILES = {"/": "index.html", "/app.js": "app.js", "/telegram-web-app.js": "telegram-web-app.js", "/app.css": "app.css", "/logo.webp": "logo.webp", "/space.jpg": "space.jpg",
                "/info.css": "info.css", "/info.js": "info.js", **{f"/{name}": name for name in SECTION_SCRIPTS}}
PAGES = {"/info": "info.html", yookassa.RETURN_PATH: "paid.html"}
PAGE_BLOCK, PAGE_VALUE = re.compile(r"\{\{#(\w+)\}\}(.*?)\{\{/\1\}\}", re.S), re.compile(r"\{\{(\w+)\}\}")


def version() -> str:
    return str(int(max(f.stat().st_mtime for f in ROOT.iterdir() if f.is_file())))


def render_index(mark: str) -> str:
    text = (ROOT / "index.html").read_text(encoding="utf-8")
    for name in ("app.css", "app.js", "telegram-web-app.js", "logo.webp", *SECTION_SCRIPTS):
        text = text.replace(f'"{name}"', f'"{name}?v={mark}"')
    return text


def index_html() -> str:
    moment = time.monotonic()
    if moment - index_cache["checked"] >= INDEX_CHECK:
        mark = version()
        if mark != index_cache["mark"]:
            index_cache["text"], index_cache["mark"] = render_index(mark), mark
        index_cache["checked"] = moment
    return index_cache["text"]


MONTHS_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря")


def sale_text(iso: str | None) -> str:
    if not iso:
        return ""
    until = datetime.fromisoformat(iso)
    return f"Акция до {until.day} {MONTHS_GEN[until.month - 1]}"


def page_html(name: str) -> str:
    values = {"seller_name": settings.seller_name, "seller_inn": settings.seller_inn, "seller_phone": settings.seller_phone,
              "contact_email": settings.contact_email, "seller_city": settings.seller_city,
              "plan_title": PLAN_TITLE, "plan_scope": scope(PLAN_LIMITS[PLAN]),
              **{f"price_{code}": userbot.billing.price(code) for code in PLANS},
              **{f"old_{code}": userbot.billing.old_price(code) for code in PLANS},
              "sale_text": sale_text(userbot.billing.sale_label_until())}
    text = (ROOT / name).read_text(encoding="utf-8")
    text = PAGE_BLOCK.sub(lambda m: m[2] if values.get(m[1]) else "", text)
    return PAGE_VALUE.sub(lambda m: escape(str(values.get(m[1]) or "")) or "—", text)


class Invalid(Exception):
    pass


def money_value(value, allow_none: bool = True, title: str = "") -> int | None:
    if value in (None, "") and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_MONEY:
        raise Invalid(f"Проверьте {title}: целое число до 10 000 000 ₽" if title else "Проверьте сумму")
    return value


def text_value(value, limit: int) -> str:
    if not isinstance(value, str):
        raise Invalid("Проверьте текст")
    return visible(value).strip()[:limit].strip()


def luhn_ok(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def promo_value(value) -> str:
    if value is not None and not isinstance(value, str):
        raise Invalid("Промокод не подходит")
    return clean_promo(value)


class Throttle:
    def __init__(self, limit: int, window: float, keys: int = 5000):
        self.limit, self.window, self.keys, self.hits = limit, window, keys, {}

    def busy(self, key, now: float) -> bool:
        hits = self.hits.get(key)
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if hits is not None and not hits:
            del self.hits[key]
        return len(hits or ()) >= self.limit

    def seen(self, key, now: float) -> bool:
        self.busy(key, now)
        return bool(self.hits.get(key))

    def hit(self, key, now: float) -> bool:
        if self.busy(key, now):
            return False
        if key not in self.hits and len(self.hits) >= self.keys:
            del self.hits[next(iter(self.hits))]
        self.hits.setdefault(key, deque()).append(now)
        return True


def plain(value) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


class IpGate:
    def __init__(self, limit: int, window: float, keys: int = IP_KEYS):
        self.limit, self.window, self.keys, self.seen, self.pruned = limit, window, keys, {}, float("-inf")

    def wait(self, ip: str, now: float) -> int:
        ip = audit.ip_key(ip)
        if now - self.pruned >= self.window or len(self.seen) >= self.keys:
            self.prune(now)
        start, before, count = self.seen.get(ip, (now, 0, 0))
        if now - start >= self.window:
            steps = (now - start) // self.window
            start, before, count = start + steps * self.window, count if steps == 1 else 0, 0
        passed = now - start
        if before * (self.window - passed) / self.window + count >= self.limit:
            self.seen[ip] = (start, before, count)
            return max(1, math.ceil(self.window - passed))
        self.seen[ip] = (start, before, count + 1)
        return 0

    def prune(self, now: float) -> None:
        self.pruned = now
        self.seen = {ip: entry for ip, entry in self.seen.items() if now - entry[0] < 2 * self.window}
        if len(self.seen) >= self.keys:
            self.seen = dict(islice(self.seen.items(), len(self.seen) - self.keys // 2, None))


def subset(values, allowed, title: str) -> frozenset:
    if not isinstance(values, list) or not all(map(plain, values)) or not set(values) <= set(allowed):
        raise Invalid(f"Проверьте: {title}")
    return frozenset(values)


FLAGS = ("esim_only_ok", "compare_market", "mark_suspicious", "skip_suspicious", "send_photos", "send_description", "show_seller",
         "price_drops", "drops_only", "fresh_only")


def words_value(raw) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, list) and len(raw) > MAX_WORDS:
        raise Invalid(TOO_MANY_WORDS)
    if not isinstance(raw, (str, list)):
        raise Invalid("Неверное значение")
    try:
        return clean_words(raw)
    except ValueError as e:
        raise Invalid(str(e)) from None


def filters_value(data) -> Filters:
    if not isinstance(data, dict):
        raise Invalid("Нет настроек поиска")
    cities = subset(data.get("cities", []), CITIES, "города")
    if not cities:
        raise Invalid("Выберите хотя бы один город")
    low, high = money_value(data.get("price_min"), title="цену от"), money_value(data.get("price_max"), title="цену до")
    if low is not None and high is not None and low > high:
        raise Invalid("Цена «от» больше цены «до»")
    percent = data.get("profit_pct")
    if percent is not None and (not isinstance(percent, int) or not 1 <= percent <= 90):
        raise Invalid("Выгода: целый процент от 1 до 90")
    flags = {key: data.get(key, getattr(DEFAULTS, key)) for key in FLAGS}
    if any(not isinstance(value, bool) for value in flags.values()):
        raise Invalid("Неверное значение")
    depth = data.get("drop_depth", DEFAULTS.drop_depth)
    if not isinstance(depth, int) or isinstance(depth, bool) or depth not in DROP_DEPTHS:
        raise Invalid("Неверное значение")
    flags["drops_only"] = flags["drops_only"] and flags["price_drops"]
    return Filters(cities=cities, models=subset(data.get("models", []), ALL_MODELS, "модели"),
                   storages=subset(data.get("storages", []), userbot.STORAGES, "память"), price_min=low, price_max=high,
                   profit_rub=money_value(data.get("profit_rub"), title="выгоду в ₽"), profit_pct=percent,
                   exclude_words=words_value(data.get("exclude_words")), drop_depth=depth, **flags)


def filters_json(f: Filters) -> dict:
    return json.loads(f.to_json())


def search_limit(uid: int) -> int | None:
    return userbot.person_limits(uid).searches


def limits_view(uid: int) -> dict:
    limits = userbot.person_limits(uid)
    return {"searches": limits.searches, "cities": limits.cities, "note": limit_note(limits)}


def search_filters(uid: int, data: dict) -> Filters:
    f = filters_value(data.get("filters"))
    return userbot.own_filters(uid, f, data["filters"]["cities"][0])


def time_left(ends: datetime | None, now: datetime) -> dict:
    seconds = (ends - now).total_seconds() if ends and ends > now else 0
    return {"ends_at": ends.isoformat() if seconds else None, "days_left": max(0, math.ceil(seconds / 86400)),
            "hours_left": max(0, math.ceil(seconds / 3600))}


def sub_info(uid: int) -> dict:
    sub, now = userbot.billing.get(uid), datetime.now()
    active = bool(sub and sub.active(now))
    if userbot.free_access(uid):
        row = userbot.users.get(uid) or userbot.users.blank(uid)
        role = "tester" if row["role"] == "tester" else "admin"
        until = datetime.fromisoformat(row["access_until"]) if role == "tester" and row["access_until"] else None
        return {"status": role, **time_left(until, now)}
    info = {"status": sub.source if active else "none", **time_left(sub.ends_at if active else None, now)}
    if sub and not active:
        info |= {"ended_at": sub.ends_at.isoformat(), "ended_trial": sub.source == TRIAL}
    return info


def needs_consent(method: str, path: str) -> bool:
    return (method, path) in CONSENT_ACTIONS


def me_view(uid: int, name: str = "") -> dict:
    row, b = userbot.users.get(uid) or userbot.users.blank(uid, name), userbot.billing
    access = userbot.has_access(uid)
    admin = access and adminapi.is_admin(uid)
    counts = userbot.users.counts_for(uid)
    invited, paid = b.referral_counts(uid)
    quiet = {"from": row["quiet_from"], "to": row["quiet_to"]} if row["quiet_from"] is not None else None
    return {"id": uid, "name": row["name"], "access": access, "closed_text": "" if access else re.sub(r"^\W+", "", userbot.closed_plain(uid)),
            "receives": userbot.receives(uid), "paused": bool(row["paused"]), "ttl": userbot.users.ttl(uid), "quiet": quiet,
            "today": counts["today"], "total": counts["total"], "sub": sub_info(uid), "limits": limits_view(uid),
            "trial": {"available": b.trial_available(uid) and userbot.can_buy(uid), "hours": b.trial_hours()}, "sales_open": userbot.can_buy(uid),
            "sub_soon": not userbot.can_buy(uid),
            "payments_on": userbot.payments_on(), "test_payments": userbot.payments_on() and userbot.sandbox(), "offer_url": settings.offer_url,
            "kassa": {"on": yookassa.enabled(), "test": yookassa.sandbox()},
            "consent": {kind: bool(at) for kind, at in userbot.users.consents(uid).items()},
            "plans": [{"code": code, "title": title, "days": days, "price": b.price(code), "old_price": b.old_price(code)} for code, (title, days) in PLANS.items()],
            "sale_until": b.sale_label_until(),
            "plan_title": PLAN_TITLE, "plan_scope": scope(PLAN_LIMITS[PLAN]), "city": userbot.users.city(uid),
            "referral": {"link": userbot.invite_link(uid), "invited": invited, "paid": paid, "days": REFERRAL_DAYS},
            "admin": admin, **({"owner": adminapi.is_owner(uid), "finance": rights.finance(uid), "partner": rights.partner(uid),
                                "badges": control.badges(uid), "developer": rights.developer(uid), **({"layout": features.layout(uid)} if rights.partner(uid) else {})} if admin else {}),
            "role_title": STATUS_TITLES[userbase.status_code(row)], "support": row["role"] != "blocked", "blocked": row["role"] == "blocked",
            "support_unread": userbot.tickets.unread(uid) if row["role"] != "blocked" else 0}


def options_view() -> dict:
    return {"cities": [{"key": k, "title": v} for k, v in CITIES.items()], "models": ALL_MODELS, "storages": list(userbot.STORAGES),
            "ttl": [{"minutes": k, "title": v} for k, v in userbot.TTL_TITLES.items()],
            "sims": [{"key": k, "title": v} for k, v in SIMS.items()],
            "grades": [{"key": k, "title": v} for k, v in GRADES.items()]}


def searches_view(uid: int) -> dict:
    items = [{"id": s["id"], "name": s["name"], "active": s["active"], "filters": filters_json(s["filters"])}
             for s in userbot.users.searches(uid)]
    return {"items": items, "limit": search_limit(uid)}


def item_fields(data: dict, keep_imei: str = "") -> dict:
    status = data.get("status", "stock")
    if not isinstance(status, str) or status not in STATUSES or status == "sold":
        raise Invalid("Проверьте статус")
    title = text_value(data.get("title", ""), NAME_LEN * 2)
    if not title:
        raise Invalid("Укажите название")
    if data.get("buy_price") in (None, ""):
        raise Invalid("Укажите цену покупки")
    model, storage = data.get("model") or "", data.get("storage_gb") or 0
    if model and model not in ALL_MODELS or storage not in (0, *userbot.STORAGES):
        raise Invalid("Проверьте модель и память")
    sim = data.get("sim") or ""
    if not isinstance(sim, str) or sim and sim not in SIMS:
        raise Invalid("Проверьте SIM")
    grade = data.get("grade") or ""
    if not isinstance(grade, str) or grade and grade not in GRADES:
        raise Invalid("Проверьте состояние")
    imei = data.get("imei") or ""
    if not isinstance(imei, str) or len(imei) > 40:
        raise Invalid("IMEI — 15 цифр")
    imei = re.sub(r"[\s-]", "", imei)
    if imei and not (imei.isascii() and imei.isdigit() and len(imei) == 15):
        raise Invalid("IMEI — 15 цифр, пробелы и дефисы можно")
    if imei and imei != keep_imei and not luhn_ok(imei):
        raise Invalid("IMEI не сходится: проверьте цифры")
    return {"title": title, "model": model, "storage_gb": storage, "sim": sim, "grade": grade, "imei": imei, "status": status,
            "buy_price": money_value(data.get("buy_price"), False), "note": text_value(data.get("note") or "", TEXT_LEN)}


class WebApp:
    def __init__(self, bot, market: Market, stock: Stock):
        self.bot, self.market, self.stock = bot, market, stock
        self.calls, self.writes, self.promo_fails = Throttle(300, 60), Throttle(60, 60), Throttle(10, 3600)
        self.ip_fails, self.all_fails, self.promo_alarm = Throttle(30, 3600), Throttle(PROMO_WRONG_ALL + 1, 3600), float("-inf")
        self.ips, self.ips_noted = IpGate(IP_LIMIT, IP_WINDOW), float("-inf")
        self.app = web.Application(middlewares=[self.guard], client_max_size=64 * 1024)
        self.app[adminapi.BOT] = bot
        get, post, put, delete = self.app.router.add_get, self.app.router.add_post, self.app.router.add_put, self.app.router.add_delete
        for path in PUBLIC_FILES:
            get(path, self.file)
        for path in PAGES:
            get(path, self.page)
        for path in consent.PAGES:
            get(path, self.legal)
        get("/api/me", self.me)
        post("/api/consent", self.consent)
        post("/api/forget-me", erasures.forget_me)
        get("/api/options", self.options)
        get("/api/searches", self.searches)
        post("/api/searches", self.search_add)
        post("/api/searches/preview", self.search_preview)
        put("/api/searches/{id:\\d{1,9}}", self.search_edit)
        post("/api/searches/{id:\\d{1,9}}/active", self.search_active)
        delete("/api/searches/{id:\\d{1,9}}", self.search_delete)
        post("/api/pause", self.pause)
        post("/api/ttl", self.ttl)
        post("/api/city", self.city)
        post("/api/quiet", self.quiet)
        get("/api/blocked", self.blocked)
        delete("/api/blocked/{index:\\d{1,5}}", self.unblock)
        post("/api/trial", self.trial)
        post("/api/promo", self.promo)
        post("/api/promo/redeem", self.redeem)
        post("/api/invoice", self.invoice)
        post("/api/payment", self.kassa_pay)
        post(yookassa.HOOK, self.kassa_hook)
        get("/api/market", self.market_report)
        get("/api/stock", self.stock_list)
        post("/api/stock", self.stock_add)
        put("/api/stock/{id:\\d{1,9}}", self.stock_edit)
        delete("/api/stock/{id:\\d{1,9}}", self.stock_delete)
        post("/api/stock/{id:\\d{1,9}}/sell", self.stock_sell)
        post("/api/stock/{id:\\d{1,9}}/unsell", self.stock_unsell)
        post("/api/stock/{id:\\d{1,9}}/repairs", self.repair_add)
        delete("/api/stock/{id:\\d{1,9}}/repairs/{rid:\\d{1,9}}", self.repair_delete)
        get("/api/deals", self.deals)
        get("/api/support", support.my_tickets)
        post("/api/support", support.send)
        post("/api/support/{id:\\d{1,9}}/close", support.close_mine)
        post("/api/support/{id:\\d{1,9}}/seen", support.seen_mine)
        get("/api/support/photo/{id:\\d{1,9}}", support.my_photo)
        get("/api/admin/overview", self.admin_overview)
        post("/api/admin/pause", self.admin_pause)
        get("/api/admin/people", self.admin_people)
        get("/api/admin/people/{id:\\d{1,15}}", self.admin_person)
        post("/api/admin/people/{id:\\d{1,15}}", self.admin_act)
        post("/api/admin/people/{id:\\d{1,15}}/forget", self.admin_forget)
        post("/api/admin/people/{id:\\d{1,15}}/forget-request", self.admin_forget_request)
        post("/api/admin/people/{id:\\d{1,15}}/export", self.admin_person_export)
        get("/api/admin/sales", self.admin_sales)
        post("/api/admin/sales", self.admin_sales_update)
        post("/api/admin/promos", self.admin_promo_add)
        post("/api/admin/payment", self.admin_payment)
        post("/api/admin/yookassa", self.admin_kassa)
        delete("/api/admin/promos/{code}", self.admin_promo_stop)
        post("/api/admin/export", self.admin_export)
        get("/api/admin/autodelete", self.admin_autodelete)
        post("/api/admin/autodelete", self.admin_autodelete_set)
        for section in ADMIN_SECTIONS:
            for method, path, handler in section.ROUTES:
                if not path.startswith("/api/admin/"):
                    raise ValueError(f"Маршрут админки вне /api/admin/: {path}")
                self.app.router.add_route(method, path, handler)

    def login_problem(self, raw: str) -> str:
        if not raw:
            return "нет данных входа"
        if "hash" not in dict(parse_qsl(raw)):
            return "нет подписи"
        with suppress(Exception):
            if check_webapp_signature(self.bot.token, raw):
                return "подпись верна, но данные входа повреждены"
        return "подпись не сходится: данные подделаны или от другого бота"

    def limit_problem(self, request: web.Request, uid: int, moment: float) -> str:
        if not self.calls.hit(uid, moment):
            return f"больше {self.calls.limit} запросов за {self.calls.window:.0f} с"
        if request.method != "GET" and request.path not in READ_POSTS and not self.writes.hit(uid, moment):
            return f"больше {self.writes.limit} изменений за {self.writes.window:.0f} с"
        return ""

    async def refuse(self, request: web.Request, ip: str, status: int, message: str, action: str, uid: int | None, reason: str,
                     quiet: bool = False, **extra) -> web.Response:
        if quiet:
            return web.json_response({"error": message}, status=status)
        await audit.security(self.bot, action, uid, ip, audit.place(request), str(status),
                             {"via": "app", "path": audit.raw_place(request), "status": status, "reason": reason, **extra})
        return web.json_response({"error": message}, status=status)

    @web.middleware
    async def guard(self, request: web.Request, handler):
        if not request.path.startswith("/api/"):
            return await handler(request)
        ip, moment = audit.client_ip(request), time.monotonic()
        if wait := self.ips.wait(ip, moment):
            if moment - self.ips_noted >= IP_WINDOW:
                self.ips_noted = moment
                log.warning("Слишком много запросов к приложению с адреса %s — отвечаю 429 до проверки входа", ip)
            return web.json_response({"error": TOO_MANY_TEXT}, status=429, headers={"Retry-After": str(wait)})
        if request.path == yookassa.HOOK:
            return await handler(request)
        raw = request.headers.get("Authorization", "").removeprefix("tma ")
        try:
            data = safe_parse_webapp_init_data(self.bot.token, raw)
        except Exception:
            claimed = audit.claimed(raw)
            return await self.refuse(request, ip, 401, "Откройте приложение из Telegram", BAD_LOGIN, None, self.login_problem(raw),
                                     **({"claimed": claimed} if claimed else {}))
        if not data.user:
            return await self.refuse(request, ip, 401, "Откройте приложение заново", BAD_LOGIN, None, "в данных входа нет пользователя")
        age, uid, admin_path = datetime.now(timezone.utc) - data.auth_date, data.user.id, request.path.startswith("/api/admin/")
        known = userbot.users.get(uid) is not None
        quiet = not known and not admin_path
        if age > AUTH_MAX_AGE:
            return await self.refuse(request, ip, 401, "Откройте приложение заново", BAD_LOGIN, uid,
                                     "вход устарел: приложение открыто больше суток назад", quiet=quiet)
        if age < -AUTH_FUTURE:
            return await self.refuse(request, ip, 401, "Откройте приложение заново", BAD_LOGIN, uid,
                                     "время входа в будущем: больше чем на минуту вперёд", quiet=quiet)
        if admin_path and request.method in CHANGES and age > ADMIN_WRITE_MAX_AGE:
            return await self.refuse(request, ip, 401, "Откройте приложение заново", BAD_LOGIN, uid,
                                     "изменение в админке по входу старше 6 часов", quiet=quiet)
        if problem := self.limit_problem(request, uid, time.monotonic()):
            return await self.refuse(request, ip, 429, TOO_MANY_TEXT, TOO_MANY, uid, problem, quiet=quiet)
        profile = " ".join(x for x in (data.user.first_name, data.user.last_name) if x), data.user.username or ""
        if known:
            userbot.users.touch(uid, *profile, False)
        if needs_consent(request.method, request.path) and not userbot.users.consented(uid):
            return web.json_response({"error": consent.NEEDED, "consent": True}, status=403)
        if request.path not in OPEN_PATHS and not userbot.has_access(uid):
            if admin_path:
                return await self.refuse(request, ip, 403, "Доступ закрыт", NOT_ADMIN, uid, "нет доступа к боту")
            if not (support.user_path(request.path) and support.allowed(uid)):
                return web.json_response({"error": "Доступ закрыт"}, status=403)
        if admin_path and not adminapi.is_admin(uid):
            return await self.refuse(request, ip, 403, "Только для админов", NOT_ADMIN, uid, "не админ")
        if features.closed_path(uid, request.path):
            return web.json_response({"error": "Не найдено"}, status=404)
        if not known and request.method in CHANGES and request.path not in NO_PROFILE_POSTS and request.match_info.http_exception is None:
            userbot.enroll(uid, *profile, data.start_param)
        request["uid"], request["profile"] = uid, profile
        token = audit.current.set({})
        try:
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            if admin_path and request.method in CHANGES and 200 <= response.status < 300:
                await audit.app_action(request, response, uid, ip)
            return response
        except (Invalid, adminapi.Rejected) as e:
            return web.json_response({"error": str(e)}, status=400)
        except adminapi.Denied as e:
            return await self.refuse(request, ip, 403, str(e), OWNER_AREA, uid, "раздел только для владельцев")
        except web.HTTPException:
            raise
        except (RecursionError, UnicodeError):
            return web.json_response({"error": "Неверный запрос"}, status=400)
        except Exception:
            log.exception("Ошибка приложения: %s", audit.raw_place(request))
            return web.json_response({"error": "Что-то пошло не так, попробуйте ещё раз"}, status=500)
        finally:
            audit.current.reset(token)

    async def legal(self, request: web.Request) -> web.StreamResponse:
        doc = consent.PAGES[request.path]
        response = web.FileResponse(doc.location)
        response.content_type = "application/pdf"
        response.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(doc.filename)}"
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    async def page(self, request: web.Request) -> web.Response:
        return web.Response(text=page_html(PAGES[request.path]), content_type="text/html", headers=PAGE_HEADERS)

    async def file(self, request: web.Request) -> web.StreamResponse:
        if request.path == "/":
            if "v" not in request.query:
                return web.Response(text=page_html("info.html"), content_type="text/html", headers=PAGE_HEADERS)
            return web.Response(text=index_html(), content_type="text/html", headers=PAGE_HEADERS)
        response = web.FileResponse(ROOT / PUBLIC_FILES[request.path])
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.query.get("v") else "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @staticmethod
    async def body(request: web.Request) -> dict:
        try:
            data = await adminapi.read_json(request)
        except (ValueError, RecursionError) as e:
            raise Invalid("Неверный запрос") from e
        if not isinstance(data, dict):
            raise Invalid("Неверный запрос")
        return data

    @staticmethod
    def done(ok: bool = True) -> web.Response:
        if not ok:
            raise web.HTTPNotFound(text='{"error":"Не найдено"}', content_type="application/json")
        return web.json_response({"ok": True})

    async def me(self, request):
        if userbot.visits and not adminapi.is_admin(request["uid"]):
            userbot.visits.note("app", request["uid"])
        return web.json_response(me_view(request["uid"], request["profile"][0]))

    async def consent(self, request):
        uid, kinds = request["uid"], (await self.body(request)).get("kinds")
        if not isinstance(kinds, list) or any(not isinstance(kind, str) or kind not in consent.KINDS for kind in kinds):
            raise Invalid("Неверный запрос")
        if set(kinds) != set(consent.KINDS):
            raise Invalid(consent.NEEDED)
        if userbot.users.accept_consent(uid, "pd", datetime.now()):
            log.info("Согласие принято в приложении: %s", uid)
        return web.json_response({"me": me_view(uid)})

    async def options(self, request):
        return web.json_response(options_view())

    async def searches(self, request):
        return web.json_response(searches_view(request["uid"]))

    async def search_add(self, request):
        uid, data = request["uid"], await self.body(request)
        if not userbot.receives(uid):
            raise Invalid(SEARCH_NEEDS_SUB)
        limit = search_limit(uid)
        if limit is not None and len(userbot.users.searches(uid)) >= limit:
            raise Invalid(too_many(userbot.person_limits(uid)))
        f = search_filters(uid, data)
        name = text_value(data.get("name", ""), NAME_LEN) or f"Поиск {len(userbot.users.searches(uid)) + 1}"
        return web.json_response({"id": userbot.users.add_search(uid, name, f)})

    async def search_preview(self, request):
        f = filters_value((await self.body(request)).get("filters"))
        return web.json_response({"week": self.market.week_matches(f, datetime.now())})

    async def search_edit(self, request):
        uid, data = request["uid"], await self.body(request)
        if not userbot.receives(uid):
            raise Invalid(SEARCH_NEEDS_SUB)
        search_id = int(request.match_info["id"])
        if not any(s["id"] == search_id for s in userbot.users.searches(uid)):
            return self.done(False)
        f = search_filters(uid, data)
        name = text_value(data.get("name", ""), NAME_LEN) or "Поиск"
        return self.done(userbot.users.update_search(uid, search_id, name, f))

    async def search_active(self, request):
        data = await self.body(request)
        return self.done(userbot.users.set_search_active(request["uid"], int(request.match_info["id"]), bool(data.get("active"))))

    async def search_delete(self, request):
        return self.done(userbot.users.delete_search(request["uid"], int(request.match_info["id"])))

    async def pause(self, request):
        userbot.users.set_paused(request["uid"], bool((await self.body(request)).get("paused")))
        return self.done()

    async def city(self, request):
        key = (await self.body(request)).get("city")
        if not isinstance(key, str) or key not in CITIES:
            raise Invalid("Проверьте город")
        userbot.users.set_city(request["uid"], key)
        return self.done()

    async def ttl(self, request):
        minutes = (await self.body(request)).get("minutes")
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes not in userbot.TTL_TITLES:
            raise Invalid("Проверьте срок")
        userbot.users.set_ttl(request["uid"], minutes)
        return self.done()

    async def quiet(self, request):
        data = await self.body(request)
        start, end = data.get("from"), data.get("to")
        if start is None and end is None:
            userbot.users.set_quiet(request["uid"], None, None)
            return self.done()
        if not all(isinstance(x, int) and 0 <= x <= 23 for x in (start, end)) or start == end:
            raise Invalid("Проверьте часы")
        userbot.users.set_quiet(request["uid"], start, end)
        return self.done()

    async def blocked(self, request):
        items = userbot.users.blocked_sellers(request["uid"])
        return web.json_response({"items": [{"index": i, "title": title or "Без имени"} for i, (_, title) in enumerate(items)]})

    async def unblock(self, request):
        items, index = userbot.users.blocked_sellers(request["uid"]), int(request.match_info["index"])
        if index >= len(items):
            return self.done(False)
        return self.done(userbot.users.unblock_seller(request["uid"], items[index][0]))

    async def trial(self, request):
        if not userbot.can_buy(request["uid"]):
            raise Invalid("Оплата скоро появится")
        ends = userbot.billing.start_trial(request["uid"], datetime.now())
        if not ends:
            raise Invalid("Пробный период уже использован")
        log.info("Пробный период: %s до %s", request["uid"], ends)
        return web.json_response({"ends_at": ends.isoformat()})

    def promo_locked(self, uid: int, ip: str, moment: float) -> str:
        ip = audit.ip_key(ip)
        if moment < self.promo_alarm and (self.promo_fails.seen(uid, moment) or self.ip_fails.seen(ip, moment)):
            return PROMO_BUSY
        return PROMO_LOCKED if self.promo_fails.busy(uid, moment) or self.ip_fails.busy(ip, moment) else ""

    def promo_missed(self, uid: int, ip: str, moment: float) -> None:
        self.promo_fails.hit(uid, moment)
        self.ip_fails.hit(audit.ip_key(ip), moment)
        self.all_fails.hit("all", moment)
        adminapi.owner_log.info("Неверный промокод от %s", uid)
        if self.all_fails.busy("all", moment) and moment >= self.promo_alarm:
            self.promo_alarm = moment + PROMO_PAUSE
            adminapi.owner_log.warning("Промокоды: больше %s неверных попыток за час со всех адресов — похоже на подбор, проверки закрыты на %s минут",
                                       PROMO_WRONG_ALL, int(PROMO_PAUSE // 60))

    def check_promo(self, code: str, uid: int, ip: str) -> int:
        moment, now = time.monotonic(), datetime.now()
        if problem := self.promo_locked(uid, ip, moment):
            raise Invalid(problem)
        percent = userbot.billing.promo_percent(code, uid, now) if code else None
        if percent is None:
            if code and userbot.billing.gift_days(code, uid, now):
                raise Invalid(GIFT_IN_DISCOUNT)
            self.promo_missed(uid, ip, moment)
            raise Invalid("Промокод не подходит")
        return percent

    async def promo(self, request):
        if not userbot.can_buy(request["uid"]):
            raise Invalid("Оплата скоро появится")
        code = promo_value((await self.body(request)).get("code"))
        return web.json_response({"percent": self.check_promo(code, request["uid"], audit.client_ip(request))})

    async def redeem(self, request):
        uid = request["uid"]
        row = userbot.users.get(uid)
        if not row or row["role"] == "blocked":
            return web.json_response({"error": "Доступ закрыт"}, status=403)
        if adminapi.is_admin(uid):
            raise Invalid("У админа и так полный доступ")
        code, moment, now = promo_value((await self.body(request)).get("code")), time.monotonic(), datetime.now()
        ip = audit.client_ip(request)
        if problem := self.promo_locked(uid, ip, moment):
            raise Invalid(problem)
        ends = userbot.billing.redeem(code, uid, now) if code else None
        if ends is None:
            if code and userbot.billing.promo_percent(code, uid, now) is not None:
                raise Invalid("Это промокод на скидку: введите его при оплате подписки")
            self.promo_missed(uid, ip, moment)
            raise Invalid("Промокод не подходит или уже использован")
        adminapi.owner_log.info("Промокод %s активирован: %s, подписка до %s", code, uid, ends)
        return web.json_response({"result": f"Промокод активирован: подписка до {userbot.when(ends)}", "me": me_view(uid)})

    async def invoice(self, request):
        uid, data = request["uid"], await self.body(request)
        plan, code = data.get("plan"), promo_value(data.get("promo") or "")
        if not isinstance(plan, str) or plan not in PLANS:
            raise Invalid("Проверьте срок")
        if not userbot.payments_on() or not userbot.can_buy(uid):
            raise Invalid("Оплата сейчас недоступна")
        if data.get("offer") is not True:
            raise Invalid("Примите условия оферты")
        if code:
            self.check_promo(code, uid, audit.client_ip(request))
        if not userbot.billing.final_price(plan, code, uid, datetime.now()):
            raise Invalid("Цена не задана")
        link = await userbot.invoice_link(self.bot, uid, plan, code)
        userbot.users.accept_offer(uid, datetime.now())
        return web.json_response({"link": link})

    async def kassa_pay(self, request):
        uid, data = request["uid"], await self.body(request)
        plan, code, method = data.get("plan"), promo_value(data.get("promo") or ""), data.get("method", "")
        if not isinstance(plan, str) or plan not in PLANS:
            raise Invalid("Проверьте срок")
        if not isinstance(method, str) or method not in yookassa.METHODS:
            raise Invalid("Проверьте способ оплаты")
        if not yookassa.enabled() or not userbot.can_buy(uid):
            raise Invalid(yookassa.UNAVAILABLE)
        if data.get("offer") is not True:
            raise Invalid("Примите условия оферты")
        if code:
            self.check_promo(code, uid, audit.client_ip(request))
        try:
            url = await yookassa.start(uid, plan, code, method, datetime.now())
        except yookassa.Problem as e:
            raise Invalid(str(e)) from None
        userbot.users.accept_offer(uid, datetime.now())
        return web.json_response({"url": url})

    async def kassa_hook(self, request):
        ip = audit.client_ip(request)
        if not yookassa.trusted(ip):
            await audit.security(self.bot, "Уведомление ЮKassa с чужого адреса", None, ip, yookassa.HOOK, "403",
                                 {"via": "yookassa", "path": audit.raw_place(request)})
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            body = await request.json()
        except (ValueError, UnicodeError):
            return web.json_response({"error": "bad json"}, status=400)
        try:
            status = await yookassa.notification(self.bot, body)
        except Exception:
            log.exception("ЮKassa: уведомление не обработано")
            status = 500
        return web.json_response({"ok": status == 200}, status=status)

    async def market_report(self, request):
        model, raw = request.query.get("model", ""), request.query.get("storage", "0")
        city = request.query.get("city") or next(iter(CITIES))
        if model not in ALL_MODELS or not (raw.isascii() and raw.isdigit()) or int(raw) not in (0, *userbot.STORAGES) or city not in CITIES:
            raise Invalid("Проверьте модель, память и город")
        return web.json_response(self.market.report(model, int(raw), city, datetime.now()))

    def item_market(self, item: dict) -> int | None:
        if not item["model"] or not item["storage_gb"]:
            return None
        return self.market.value(item["model"], item["storage_gb"], item.get("grade") or "")

    async def stock_list(self, request):
        uid = request["uid"]
        return web.json_response({"items": self.stock.items(uid), "summary": self.stock.summary(uid, datetime.now(), self.item_market)})

    def imei_warning(self, uid: int, imei: str, except_id: int = 0) -> dict:
        title = self.stock.holder(uid, imei, except_id)
        return {"warning": f"Такой IMEI уже на складе: «{title}»"} if title else {}

    async def stock_add(self, request):
        uid = request["uid"]
        fields = item_fields(await self.body(request))
        if len(self.stock.items(uid)) >= MAX_STOCK:
            raise Invalid(f"На складе уже {MAX_STOCK} товаров, удалите старые")
        warning = self.imei_warning(uid, fields["imei"])
        return web.json_response({"id": self.stock.add(uid, now=datetime.now(), **fields), **warning})

    async def stock_edit(self, request):
        uid, item_id = request["uid"], int(request.match_info["id"])
        data, current = await self.body(request), self.stock.get(uid, item_id)
        fields = item_fields(data, (current["imei"] or "") if current else "")
        sold_price = money_value(data.get("sold_price"))
        if sold_price is not None:
            fields["sold_price"] = sold_price
        if not self.stock.update(uid, item_id, **fields):
            return self.done(False)
        warning = self.imei_warning(uid, fields["imei"], item_id) if current["status"] != "sold" else {}
        return web.json_response({"ok": True, **warning})

    async def stock_delete(self, request):
        return self.done(self.stock.delete(request["uid"], int(request.match_info["id"])))

    async def stock_sell(self, request):
        price = money_value((await self.body(request)).get("price"), False)
        return self.done(self.stock.sell(request["uid"], int(request.match_info["id"]), price, datetime.now()))

    async def stock_unsell(self, request):
        return self.done(self.stock.unsell(request["uid"], int(request.match_info["id"])))

    async def repair_add(self, request):
        data = await self.body(request)
        amount = money_value(data.get("amount"), False)
        if not amount:
            raise Invalid("Сумма ремонта больше нуля")
        comment = text_value(data.get("comment") or "", NAME_LEN * 2)
        try:
            return self.done(self.stock.add_repair(request["uid"], int(request.match_info["id"]), amount, comment, datetime.now()))
        except ValueError as e:
            raise Invalid(str(e)) from e

    async def repair_delete(self, request):
        return self.done(self.stock.delete_repair(request["uid"], int(request.match_info["id"]), int(request.match_info["rid"])))

    async def deals(self, request):
        period = request.query.get("period", "month")
        if period not in PERIODS:
            raise Invalid("Проверьте период")
        return web.json_response(self.stock.deals(request["uid"], period, datetime.now()))

    def overview_of(self, uid: int) -> dict:
        now = datetime.now()
        income = userbot.partners.income(uid, now) if rights.partner(uid) else None
        data = adminapi.overview(now, adminapi.is_owner(uid), rights.finance(uid), income)
        if "people" in features.hidden(uid):
            data.pop("users", None)
        return {**data, "erasures": {"open": erasures.open_count()}, "autodelete": adminapi.autodelete_view(uid)}

    async def admin_overview(self, request):
        return web.json_response(self.overview_of(request["uid"]))

    async def admin_autodelete(self, request):
        return web.json_response(adminapi.autodelete_view(request["uid"]))

    async def admin_autodelete_set(self, request):
        return web.json_response(adminapi.set_autodelete(request["uid"], (await self.body(request)).get("hours")))

    async def admin_pause(self, request):
        paused = (await self.body(request)).get("paused")
        if not isinstance(paused, bool):
            raise Invalid("Неверный запрос")
        await adminapi.set_paused(self.bot, paused, request["uid"])
        return web.json_response(self.overview_of(request["uid"]))

    async def admin_people(self, request):
        query = request.query
        filters = {key: query.get(key, "") for key in ("status", "city", "promo", "joined", "sort")}
        return web.json_response(adminapi.people(query.get("q", ""), datetime.now(), **filters, owner=rights.finance(request["uid"])))

    async def admin_person(self, request):
        card = adminapi.person(int(request.match_info["id"]), datetime.now(), adminapi.is_owner(request["uid"]), rights.finance(request["uid"]))
        if not card:
            return self.done(False)
        return web.json_response(card)

    async def admin_act(self, request):
        uid, data = int(request.match_info["id"]), await self.body(request)
        if not userbot.users.get(uid):
            return self.done(False)
        result = await adminapi.act(self.bot, uid, data.get("action"), request["uid"], data.get("days"))
        return web.json_response({"result": result, "person": adminapi.person(uid, owner=adminapi.is_owner(request["uid"]),
                                                                               finance=rights.finance(request["uid"]))})

    async def admin_person_export(self, request):
        uid = int(request.match_info["id"])
        if not userbot.users.get(uid):
            return self.done(False)
        if (adminapi.is_admin(uid) or adminapi.is_owner(uid)) and not rights.finance(request["uid"]):
            raise adminapi.Denied("Данные админов и владельцев выгружает только главный владелец")
        return web.json_response({"result": await adminapi.export_person(self.bot, uid, request["uid"], datetime.now())})

    async def admin_forget(self, request):
        actor, uid = request["uid"], int(request.match_info["id"])
        adminapi.require_owner(actor)
        if uid in userbot.admins():
            raise adminapi.Rejected(forget_requests.ADMIN_TARGET)
        if not userbot.users.get(uid):
            return self.done(False)
        done = await forget.forget(self.bot, uid, actor)
        await forget_requests.deleted(self.bot, uid, actor)
        return web.json_response({"result": f"Данные удалены. Сообщений в чате убрано: {done['messages']}"})

    async def admin_forget_request(self, request):
        actor, uid = request["uid"], int(request.match_info["id"])
        if adminapi.is_owner(actor):
            raise adminapi.Rejected("Владелец удаляет данные сам: кнопка «Удалить все данные»")
        if uid in userbot.admins():
            raise adminapi.Rejected("Это админ: его данные удалить нельзя")
        if not userbot.users.get(uid):
            return self.done(False)
        result = await forget_requests.ask(self.bot, uid, actor)
        if result != forget_requests.SENT:
            raise adminapi.Rejected(result)
        return web.json_response({"result": result})

    async def admin_sales(self, request):
        adminapi.require_finance(request["uid"])
        return web.json_response(adminapi.sales())

    async def admin_sales_update(self, request):
        adminapi.require_finance(request["uid"])
        adminapi.update_sales(await self.body(request), request["uid"])
        return web.json_response(adminapi.sales())

    async def admin_promo_add(self, request):
        adminapi.require_finance(request["uid"])
        adminapi.add_promo(await self.body(request), datetime.now(), request["uid"])
        return web.json_response(adminapi.sales())

    async def admin_payment(self, request):
        adminapi.require_finance(request["uid"])
        data = await self.body(request)
        holder = audit.current.get()
        if holder is not None:
            token = data.get("token") if isinstance(data.get("token"), str) else ""
            holder["details"] = {k: v for k, v in {"sno": data.get("sno"), "remove": data.get("remove"),
                                                   "key_tail": f"…{token.strip()[-4:]}" if token else None}.items() if v is not None}
        return web.json_response(await adminapi.set_payment(self.bot, data, request["uid"]))

    async def admin_kassa(self, request):
        adminapi.require_finance(request["uid"])
        data = await self.body(request)
        holder = audit.current.get()
        if holder is not None:
            secret = data.get("secret").strip() if isinstance(data.get("secret"), str) else ""
            shop = data.get("shop").strip()[:20] if isinstance(data.get("shop"), str) else None
            holder["details"] = {k: v for k, v in {"shop": shop, "remove": data.get("remove"),
                                                   "key_tail": f"…{secret[-4:]}" if secret else None}.items() if v is not None}
        return web.json_response(await adminapi.set_yookassa(data, request["uid"], self.bot))

    async def admin_promo_stop(self, request):
        adminapi.require_finance(request["uid"])
        if not adminapi.stop_promo(request.match_info["code"], request["uid"]):
            return self.done(False)
        return web.json_response(adminapi.sales())

    async def admin_export(self, request):
        adminapi.require_owner(request["uid"])
        await adminapi.export(self.bot, request["uid"], datetime.now())
        return self.done()

    async def run(self):
        runner = web.AppRunner(self.app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, HOST, PORT).start()
        log.info("Приложение слушает %s:%s", HOST, PORT)
        try:
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()
