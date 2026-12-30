import asyncio
import json
import logging
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiohttp import web

from bot import admin_ops, admin_search, adminapi, control, i18n, userbot
from bot.clean import visible
from bot.config import settings
from bot.i18n import shown, tr
from bot.market import Market
from bot.matching import CITIES, DROP_DEPTHS, MAX_WORDS, TOO_MANY_WORDS, Filters, city_name, clean_words
from bot.models import ALL_MODELS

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
MAX_SEARCHES = 50
LOCAL_NAMES, LOCAL_ADDRESSES = {"127.0.0.1", "localhost"}, {"127.0.0.1", "::1"}
NO_OWNER = "Впишите свой Telegram ID в строку ADMIN_IDS файла .env и перезапустите бота. ID пришлёт сам бот в ответ на любое сообщение."
READ_POSTS = {"/api/searches/preview"}
TOO_MANY_TEXT = "Слишком много запросов, подождите минуту"
DEFAULTS = Filters()
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org")
PAGE_HEADERS = {"Cache-Control": "no-store", "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer"}
ADMIN_SECTIONS = (admin_ops, admin_search)
SECTION_SCRIPTS = tuple(f"admin-{m.__name__.rsplit('_', 1)[1]}.js" for m in ADMIN_SECTIONS)
PUBLIC_FILES = {"/": "index.html", **{f"/{name}": name for name in
                ("app.js", "i18n.js", "telegram-web-app.js", "app.css", "logo.webp", "space.jpg", *SECTION_SCRIPTS)}}


PAGE_TEXT = re.compile(r'(>|aria-label=")([^<>"]*[а-яё][^<>"]*)(<|")', re.I)


def version() -> str:
    return str(int(max(f.stat().st_mtime for f in ROOT.iterdir() if f.is_file())))


def render_index(mark: str) -> str:
    text = (ROOT / "index.html").read_text(encoding="utf-8")
    for name in ("app.css", "app.js", "i18n.js", "telegram-web-app.js", "logo.webp", *SECTION_SCRIPTS):
        text = text.replace(f'"{name}"', f'"{name}?v={mark}"')
    text = text.replace('<html lang="ru">', f'<html lang="{i18n.current}">')
    return PAGE_TEXT.sub(lambda m: m[1] + tr(m[2]) + m[3], text)


def index_html() -> str:
    moment = time.monotonic()
    if moment - index_cache["checked"] >= INDEX_CHECK:
        mark = f"{version()}{i18n.current}"
        if mark != index_cache["mark"]:
            index_cache["text"], index_cache["mark"] = render_index(mark), mark
        index_cache["checked"] = moment
    return index_cache["text"]


class Invalid(Exception):
    pass


def money_value(value, allow_none: bool = True, title: str = "") -> int | None:
    if value in (None, "") and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_MONEY:
        raise Invalid(tr("Проверьте {0}: целое число до 10 000 000 ₽", title) if title else tr("Проверьте сумму"))
    return value


def text_value(value, limit: int) -> str:
    if not isinstance(value, str):
        raise Invalid(tr("Проверьте текст"))
    return visible(value).strip()[:limit].strip()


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


def subset(values, allowed, title: str) -> frozenset:
    if not isinstance(values, list) or not all(map(plain, values)) or not set(values) <= set(allowed):
        raise Invalid(tr("Проверьте: {0}", title))
    return frozenset(values)


FLAGS = ("esim_only_ok", "compare_market", "mark_suspicious", "skip_suspicious", "send_photos", "send_description", "show_seller",
         "price_drops", "drops_only", "fresh_only")


def words_value(raw) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, list) and len(raw) > MAX_WORDS:
        raise Invalid(shown(TOO_MANY_WORDS))
    if not isinstance(raw, (str, list)):
        raise Invalid(tr("Неверное значение"))
    try:
        return clean_words(raw)
    except ValueError as e:
        raise Invalid(shown(e)) from None


def filters_value(data) -> Filters:
    if not isinstance(data, dict):
        raise Invalid(tr("Нет настроек поиска"))
    cities = subset(data.get("cities", []), CITIES, tr("города"))
    if not cities:
        raise Invalid(tr("Выберите хотя бы один город"))
    low, high = money_value(data.get("price_min"), title=tr("цену от")), money_value(data.get("price_max"), title=tr("цену до"))
    if low is not None and high is not None and low > high:
        raise Invalid(tr("Цена «от» больше цены «до»"))
    percent = data.get("profit_pct")
    if percent is not None and (not isinstance(percent, int) or not 1 <= percent <= 90):
        raise Invalid(tr("Выгода: целый процент от 1 до 90"))
    flags = {key: data.get(key, getattr(DEFAULTS, key)) for key in FLAGS}
    if any(not isinstance(value, bool) for value in flags.values()):
        raise Invalid(tr("Неверное значение"))
    depth = data.get("drop_depth", DEFAULTS.drop_depth)
    if not isinstance(depth, int) or isinstance(depth, bool) or depth not in DROP_DEPTHS:
        raise Invalid(tr("Неверное значение"))
    flags["drops_only"] = flags["drops_only"] and flags["price_drops"]
    return Filters(cities=cities, models=subset(data.get("models", []), ALL_MODELS, tr("модели")),
                   storages=subset(data.get("storages", []), userbot.STORAGES, tr("память")), price_min=low, price_max=high,
                   profit_rub=money_value(data.get("profit_rub"), title=tr("выгоду в ₽")), profit_pct=percent,
                   exclude_words=words_value(data.get("exclude_words")), drop_depth=depth, **flags)


def filters_json(f: Filters) -> dict:
    return json.loads(f.to_json())


def local_request(request: web.Request) -> bool:
    if settings.webapp_url or request.headers.get("X-Local") != "1" or request.remote not in LOCAL_ADDRESSES:
        return False
    if any(name in request.headers for name in ("Forwarded", "X-Forwarded-For", "X-Real-IP")):
        return False
    return request.host.rsplit(":", 1)[0].lower() in LOCAL_NAMES


def me_view(uid: int, name: str = "", local: bool = False) -> dict:
    row, access = userbot.users.get(uid) or userbot.users.blank(uid, name), userbot.has_access(uid)
    counts = userbot.users.counts_for(uid)
    quiet = {"from": row["quiet_from"], "to": row["quiet_to"]} if row["quiet_from"] is not None else None
    return {"id": uid, "name": row["name"], "access": access,
            "closed_text": "" if access else tr(NO_OWNER) if local else re.sub(r"<[^>]+>", "", userbot.closed_text(uid)),
            "paused": bool(row["paused"]), "ttl": row["ttl"], "quiet": quiet, "today": counts["today"], "total": counts["total"],
            "admin": access, "owner": control.is_owner(uid), "local": local}


def options_view() -> dict:
    return {"cities": [{"key": k, "title": city_name(v)} for k, v in CITIES.items()], "models": ALL_MODELS, "storages": list(userbot.STORAGES),
            "ttl": [{"minutes": k, "title": tr(v)} for k, v in userbot.TTL_TITLES.items()]}


def searches_view(uid: int) -> dict:
    return {"items": [{"id": s["id"], "name": s["name"], "active": s["active"], "filters": filters_json(s["filters"])}
                      for s in userbot.users.searches(uid)]}


class WebApp:
    def __init__(self, bot, market: Market):
        self.bot, self.market = bot, market
        self.calls, self.writes = Throttle(300, 60), Throttle(60, 60)
        self.app = web.Application(middlewares=[self.guard], client_max_size=64 * 1024)
        self.app[adminapi.BOT] = bot
        get, post, put, delete = self.app.router.add_get, self.app.router.add_post, self.app.router.add_put, self.app.router.add_delete
        for path in PUBLIC_FILES:
            get(path, self.file)
        get("/api/me", self.me)
        get("/api/options", self.options)
        get("/api/finds", self.finds)
        get("/api/searches", self.searches)
        post("/api/searches", self.search_add)
        post("/api/searches/preview", self.search_preview)
        put("/api/searches/{id:\\d{1,9}}", self.search_edit)
        post("/api/searches/{id:\\d{1,9}}/active", self.search_active)
        delete("/api/searches/{id:\\d{1,9}}", self.search_delete)
        post("/api/pause", self.pause)
        post("/api/ttl", self.ttl)
        post("/api/quiet", self.quiet)
        get("/api/blocked", self.blocked)
        delete("/api/blocked/{index:\\d{1,5}}", self.unblock)
        get("/api/market", self.market_report)
        get("/api/admin/overview", self.admin_overview)
        post("/api/admin/pause", self.admin_pause)
        post("/api/admin/language", self.admin_language)
        get("/api/admin/autodelete", self.admin_autodelete)
        post("/api/admin/autodelete", self.admin_autodelete_set)
        for section in ADMIN_SECTIONS:
            for method, path, handler in section.ROUTES:
                self.app.router.add_route(method, path, handler)

    def person(self, request: web.Request) -> tuple[int, str, str] | None:
        if local_request(request):
            uid = min(settings.admin_ids, default=0)
            row = userbot.users.get(uid)
            return uid, row["name"] if row else tr("Владелец"), row["username"] if row else ""
        try:
            data = safe_parse_webapp_init_data(self.bot.token, request.headers.get("Authorization", "").removeprefix("tma "))
        except Exception:
            return None
        age = datetime.now(timezone.utc) - data.auth_date
        if not data.user or not -AUTH_FUTURE <= age <= AUTH_MAX_AGE:
            return None
        if request.path.startswith("/api/admin/") and request.method != "GET" and age > ADMIN_WRITE_MAX_AGE:
            return None
        return data.user.id, " ".join(x for x in (data.user.first_name, data.user.last_name) if x), data.user.username or ""

    def crowded(self, request: web.Request, uid: int) -> bool:
        moment = time.monotonic()
        change = request.method != "GET" and request.path not in READ_POSTS
        return not self.calls.hit(uid, moment) or change and not self.writes.hit(uid, moment)

    @web.middleware
    async def guard(self, request: web.Request, handler):
        if not request.path.startswith("/api/"):
            return await handler(request)
        person = self.person(request)
        if person is None:
            return web.json_response({"error": tr("Откройте приложение заново из Telegram")}, status=401)
        uid, name, username = person
        if self.crowded(request, uid):
            return web.json_response({"error": tr(TOO_MANY_TEXT)}, status=429)
        if userbot.has_access(uid):
            userbot.users.touch(uid, name, username)
        elif request.path != "/api/me":
            return web.json_response({"error": tr("Доступ закрыт")}, status=403)
        request["uid"], request["name"] = uid, name
        try:
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        except (Invalid, adminapi.Rejected) as e:
            return web.json_response({"error": str(e)}, status=400)
        except adminapi.Denied as e:
            return web.json_response({"error": str(e)}, status=403)
        except web.HTTPException:
            raise
        except (RecursionError, UnicodeError):
            return web.json_response({"error": tr("Неверный запрос")}, status=400)
        except Exception:
            log.exception("Ошибка приложения: %s %s", request.method, request.path)
            return web.json_response({"error": tr("Что-то пошло не так, попробуйте ещё раз")}, status=500)

    async def file(self, request: web.Request) -> web.StreamResponse:
        if request.path == "/":
            return web.Response(text=index_html(), content_type="text/html", headers=PAGE_HEADERS)
        response = web.FileResponse(ROOT / PUBLIC_FILES[request.path])
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.query.get("v") else "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    async def me(self, request):
        return web.json_response(me_view(request["uid"], request["name"], local_request(request)))

    async def finds(self, request):
        return web.json_response({"items": userbot.users.finds(request["uid"])})

    async def search_add(self, request):
        uid, data = request["uid"], await self.body(request)
        f = filters_value(data.get("filters"))
        found = userbot.users.searches(uid)
        if len(found) >= MAX_SEARCHES:
            raise Invalid(tr("Поисков может быть не больше {0}", MAX_SEARCHES))
        name = text_value(data.get("name", ""), NAME_LEN) or tr("Поиск {0}", len(found) + 1)
        return web.json_response({"id": userbot.users.add_search(uid, name, f)})

    async def search_edit(self, request):
        data = await self.body(request)
        f = filters_value(data.get("filters"))
        name = text_value(data.get("name", ""), NAME_LEN) or tr("Поиск")
        return self.done(userbot.users.update_search(request["uid"], int(request.match_info["id"]), name, f))

    async def admin_overview(self, request):
        return web.json_response(adminapi.overview(request["uid"], datetime.now()))

    async def admin_pause(self, request):
        paused = (await self.body(request)).get("paused")
        if not isinstance(paused, bool):
            raise Invalid(tr("Неверный запрос"))
        adminapi.set_paused(paused, request["uid"])
        return web.json_response(adminapi.overview(request["uid"], datetime.now()))

    async def admin_language(self, request):
        code = (await self.body(request)).get("language")
        if not control.is_owner(request["uid"]):
            raise adminapi.Denied(tr("Только для владельцев из ADMIN_IDS"))
        if not isinstance(code, str) or code not in i18n.LANGS:
            raise Invalid(tr("Неверное значение"))
        control.set_language(code)
        index_cache["checked"] = float("-inf")
        return self.done()

    @staticmethod
    async def body(request: web.Request) -> dict:
        try:
            data = await adminapi.read_json(request)
        except (ValueError, RecursionError) as e:
            raise Invalid(tr("Неверный запрос")) from e
        if not isinstance(data, dict):
            raise Invalid(tr("Неверный запрос"))
        return data

    @staticmethod
    def done(ok: bool = True) -> web.Response:
        if not ok:
            raise web.HTTPNotFound(text=json.dumps({"error": tr("Не найдено")}, ensure_ascii=False), content_type="application/json")
        return web.json_response({"ok": True})

    async def options(self, request):
        return web.json_response(options_view())

    async def searches(self, request):
        return web.json_response(searches_view(request["uid"]))

    async def search_preview(self, request):
        f = filters_value((await self.body(request)).get("filters"))
        return web.json_response({"week": self.market.week_matches(f, datetime.now())})

    async def search_active(self, request):
        data = await self.body(request)
        return self.done(userbot.users.set_search_active(request["uid"], int(request.match_info["id"]), bool(data.get("active"))))

    async def search_delete(self, request):
        return self.done(userbot.users.delete_search(request["uid"], int(request.match_info["id"])))

    async def pause(self, request):
        userbot.users.set_paused(request["uid"], bool((await self.body(request)).get("paused")))
        return self.done()

    async def ttl(self, request):
        minutes = (await self.body(request)).get("minutes")
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes not in userbot.TTL_TITLES:
            raise Invalid(tr("Проверьте срок"))
        userbot.users.set_ttl(request["uid"], minutes)
        return self.done()

    async def quiet(self, request):
        data = await self.body(request)
        start, end = data.get("from"), data.get("to")
        if start is None and end is None:
            userbot.users.set_quiet(request["uid"], None, None)
            return self.done()
        if not all(isinstance(x, int) and 0 <= x <= 23 for x in (start, end)) or start == end:
            raise Invalid(tr("Проверьте часы"))
        userbot.users.set_quiet(request["uid"], start, end)
        return self.done()

    async def blocked(self, request):
        items = userbot.users.blocked_sellers(request["uid"])
        return web.json_response({"items": [{"index": i, "title": title or tr("Без имени")} for i, (_, title) in enumerate(items)]})

    async def unblock(self, request):
        items, index = userbot.users.blocked_sellers(request["uid"]), int(request.match_info["index"])
        if index >= len(items):
            return self.done(False)
        return self.done(userbot.users.unblock_seller(request["uid"], items[index][0]))

    async def market_report(self, request):
        model, raw = request.query.get("model", ""), request.query.get("storage", "0")
        city = request.query.get("city") or next(iter(CITIES))
        if model not in ALL_MODELS or not (raw.isascii() and raw.isdigit()) or int(raw) not in (0, *userbot.STORAGES) or city not in CITIES:
            raise Invalid(tr("Проверьте модель, память и город"))
        return web.json_response(self.market.report(model, int(raw), city, datetime.now()))

    async def admin_autodelete(self, request):
        return web.json_response(adminapi.autodelete_view(request["uid"]))

    async def admin_autodelete_set(self, request):
        return web.json_response(adminapi.set_autodelete(request["uid"], (await self.body(request)).get("hours")))

    async def run(self):
        runner = web.AppRunner(self.app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, HOST, PORT).start()
        log.info("Приложение открыто на http://%s:%s", HOST, PORT)
        try:
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()
