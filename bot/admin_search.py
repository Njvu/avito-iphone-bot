import asyncio
import json
import logging

from aiohttp import web

from bot import adminapi, control, userbot
from bot.catalog import MODEL_IDS
from bot.config import settings
from bot.evaluation import EVAL_CONDITIONS, SHORT, eval_price
from bot.i18n import shown, tr
from bot.matching import city_name
from bot.models import ALL_MODELS, LINES, canonical_model, line_models
from bot.parser import item_id, seller_profiles

log = logging.getLogger(__name__)
ADMIN_BLOCK = "заблокирован админом"
CHECK_SEC = 90
CATALOG_SEC = 150
LINK_LEN = 500
ID_LEN = 20
MAX_REPAIR = 500_000
SELLERS_SHOWN = 100
BAD_REQUEST = "Неверный запрос"


def bad_gateway(message: str) -> web.HTTPBadGateway:
    return web.HTTPBadGateway(text=json.dumps({"error": message}, ensure_ascii=False), content_type="application/json")


def failure(error: Exception, seconds: int) -> str:
    if isinstance(error, TimeoutError):
        return tr("нет ответа за {0} с", seconds)
    return shown(error)[:200] or type(error).__name__


def flag(value) -> bool:
    if not isinstance(value, bool):
        raise adminapi.Rejected(tr(BAD_REQUEST))
    return value


def model_of(value) -> str:
    if not isinstance(value, str) or value not in ALL_MODELS:
        raise adminapi.Rejected(tr("Выберите модель из списка"))
    return value


def storage_of(raw: str) -> int | None:
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()) or int(raw) not in userbot.STORAGES:
        raise adminapi.Rejected(tr("Память: 64, 128, 256, 512, 1 ТБ или 2 ТБ"))
    return int(raw)


def link_of(value, hint: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > LINK_LEN:
        raise adminapi.Rejected(hint)
    return value.strip()


def listing_url(value) -> str:
    hint = tr("Пришлите ссылку на объявление Авито: https://www.avito.ru/…")
    try:
        url = control.avito_url(link_of(value, hint))
    except ValueError as e:
        raise adminapi.Rejected(hint) from e
    if not url:
        raise adminapi.Rejected(hint)
    return url


def listing_ref(value) -> str:
    hint = tr("Пришлите ссылку на объявление Авито или его номер")
    raw = link_of(value, hint)
    if raw.isascii() and raw.isdigit() and len(raw) <= ID_LEN:
        return raw
    try:
        found = item_id(raw)
    except ValueError as e:
        raise adminapi.Rejected(hint) from e
    if not found:
        raise adminapi.Rejected(hint)
    return raw


def profiles_of(value) -> list[str]:
    hint = tr("Пришлите ссылку на профиль продавца: https://www.avito.ru/brands/… или /user/…")
    try:
        profiles = seller_profiles(link_of(value, hint))
    except ValueError as e:
        raise adminapi.Rejected(hint) from e
    if not profiles:
        raise adminapi.Rejected(hint)
    return profiles


def eval_rows(model: str, storage: int | None = None) -> list[dict]:
    by_storage: dict[int, dict[str, tuple[int, int]]] = {}
    for gb, condition, low, high in control.ctx.store.evals_for(model):
        if storage is None or gb == storage:
            by_storage.setdefault(gb, {})[condition] = (low, high)
    rows = []
    for gb, conditions in by_storage.items():
        known = [c for c in EVAL_CONDITIONS if c in conditions]
        if known:
            rows.append({"storage": gb, "conditions": [
                {"condition": c, "short": tr(SHORT[c]), "min": conditions[c][0], "max": conditions[c][1],
                 "avg": eval_price(*conditions[c], "avg")} for c in known]})
    return rows


def updated_at() -> str | None:
    updated = control.ctx.store.evals_updated()
    return updated[:19] if updated else None


def market_view() -> dict:
    store = control.ctx.store
    return {"count": store.evals_count(), "updated": updated_at(), "refreshing": bool(control.ctx.monitor.refreshing),
            "text": adminapi.hooks["market_status"](), "city": city_name(settings.avito_eval_city), "min_profit": settings.min_profit}


def repair_view() -> list[dict]:
    store = control.ctx.store
    tracked = set(store.tracked())
    items = []
    for model in ALL_MODELS:
        cost = store.get_repair(model)
        if model in tracked or cost:
            items.append({"model": model, "tracked": model in tracked,
                          "screen": cost[0] if cost else None, "back": cost[1] if cost else None})
    return items


def sellers_view() -> dict:
    rows = control.ctx.store.blocked_sellers(ADMIN_BLOCK)
    return {"count": len(rows), "items": [{"url": url, "added_at": (added or "")[:19] or None} for url, added in rows[:SELLERS_SHOWN]]}


def status_view() -> dict:
    return {"models": {"all": ALL_MODELS, "tracked": control.ctx.store.tracked()}, "market": market_view(),
            "repair": repair_view(), "sellers": sellers_view(), "storages": list(userbot.STORAGES), "lines": LINES}


async def get_status(request: web.Request) -> web.Response:
    return adminapi.reply(status_view())


async def set_models(request: web.Request) -> web.Response:
    data, store = await adminapi.body(request), control.ctx.store
    if "all" in data:
        models, tracked, title = ALL_MODELS, flag(data["all"]), tr("все")
    else:
        model = model_of(data.get("model"))
        models, tracked, title = [model], flag(data.get("tracked")), model
    change = store.add_tracked if tracked else store.remove_tracked
    for model in models:
        change(model)
    log.info("Админ %s в приложении: модели %s — %s", adminapi.uid_of(request), title, "включены" if tracked else "выключены")
    return adminapi.reply(status_view())


async def get_market(request: web.Request) -> web.Response:
    model = model_of(request.query.get("model"))
    storage = storage_of(request.query.get("storage", ""))
    available = sorted({gb for gb, *_ in control.ctx.store.evals_for(model)})
    return adminapi.reply({"model": model, "storage": storage, "storages": available, "rows": eval_rows(model, storage),
                           "updated": updated_at(), "city": city_name(settings.avito_eval_city), "min_profit": settings.min_profit})


async def get_overview(request: web.Request) -> web.Response:
    updated = updated_at()
    models = []
    if updated:
        for model in control.ctx.store.tracked():
            rows = eval_rows(model)
            if rows:
                models.append({"model": model, "rows": rows})
    return adminapi.reply({"updated": updated, "city": city_name(settings.avito_eval_city), "models": models,
                           "conditions": [{"condition": c, "short": tr(SHORT[c])} for c in EVAL_CONDITIONS]})


async def set_repair(request: web.Request) -> web.Response:
    items = (await adminapi.body(request)).get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= len(ALL_MODELS):
        raise adminapi.Rejected(tr("Проверьте цены ремонта"))
    costs = {}
    for item in items:
        if not isinstance(item, dict):
            raise adminapi.Rejected(tr("Проверьте цены ремонта"))
        model = model_of(item.get("model"))
        costs[model] = (adminapi.whole(item.get("screen"), 0, MAX_REPAIR, tr("{0}, экран, ₽", model)),
                        adminapi.whole(item.get("back"), 0, MAX_REPAIR, tr("{0}, крышка, ₽", model)))
    for model, (screen, back) in costs.items():
        control.ctx.store.set_repair(model, screen, back)
    log.info("Админ %s в приложении: ремонт %s", adminapi.uid_of(request), costs)
    return adminapi.reply(status_view())


def lines_of(raw) -> tuple[int, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > len(LINES) or not all(isinstance(n, int) and not isinstance(n, bool) and n in LINES
                                                                     for n in raw):
        raise adminapi.Rejected(tr("Проверьте линейки"))
    return tuple(sorted(set(raw)))


async def refresh_prices(request: web.Request) -> web.Response:
    uid = adminapi.uid_of(request)
    lines = lines_of((await adminapi.body(request)).get("lines"))
    busy = adminapi.hooks["refresh_prices"](adminapi.bot_of(request), uid, lines)
    scope = tr(" линеек {0}", ', '.join(map(str, lines))) if lines else ""
    if busy is None:
        log.info("Админ %s в приложении: обновление базы цен%s отклонено — уже ждёт другое", uid, scope)
        raise adminapi.Rejected(tr("Обновление базы цен уже запущено — дождитесь итога в чате с ботом, потом можно запустить "
                                   "следующее."))
    log.info("Админ %s в приложении: обновление базы цен%s%s", uid, scope, " (идёт другое)" if busy else "")
    if lines:
        message = (tr("Обновляю базу цен для линеек {0}: {1} — все города, вся память. Несколько минут.", ', '.join(map(str, lines)), ', '.join(line_models(lines))) + (tr(" Сейчас идёт другое обновление — начну сразу после него.") if busy else "")
                   + tr(" Итог придёт в чат с ботом."))
    else:
        message = (tr("База цен уже обновляется — сообщение о завершении придёт в чат с ботом.") if busy else
                   tr("Обновляю базу цен по калькулятору Авито: все модели, память и состояния. Это около 25 минут, "
                      "мониторинг идёт параллельно. Итог придёт в чат с ботом."))
    status = status_view()
    status["market"]["refreshing"] = True
    return adminapi.reply({"busy": busy, "message": message, "status": status})


async def avito_models(request: web.Request) -> web.Response:
    try:
        models = await asyncio.wait_for(control.ctx.monitor.evaluation.catalog_models(), CATALOG_SEC)
    except Exception as e:
        log.warning("Каталог Авито не ответил: %s", e)
        raise bad_gateway(tr("Каталог Авито не ответил: {0}", failure(e, CATALOG_SEC))) from e
    unknown = [(label, vid) for label, vid in models if canonical_model(label) not in MODEL_IDS]
    log.info("Модели iPhone в каталоге Авито: %s", "; ".join(f"{label}={vid}" for label, vid in models))
    return adminapi.reply({"total": len(models), "unknown": [{"label": label, "id": vid} for label, vid in unknown]})


async def check_listing(request: web.Request) -> web.Response:
    url = listing_url((await adminapi.body(request)).get("url"))
    try:
        lines = await asyncio.wait_for(control.ctx.monitor.explain(url), CHECK_SEC)
    except Exception as e:
        log.info("Проверка объявления %s из приложения: %s", url, e)
        raise bad_gateway(tr("Не удалось проверить: {0}", failure(e, CHECK_SEC))) from e
    return adminapi.reply({"url": url, "lines": lines})


async def why_listing(request: web.Request) -> web.Response:
    return adminapi.reply({"text": control.why_text(listing_ref(request.query.get("link")))})


async def block_seller(request: web.Request) -> web.Response:
    profiles = profiles_of((await adminapi.body(request)).get("url"))
    for profile in profiles:
        control.ctx.store.add_shop(profile, ADMIN_BLOCK)
    log.info("Админ %s в приложении: продавец заблокирован %s", adminapi.uid_of(request), profiles)
    return adminapi.reply({"result": tr("Продавец заблокирован, его объявления больше не публикуются ({0} ID).", len(profiles)),
                           "status": status_view()})


async def unblock_seller(request: web.Request) -> web.Response:
    profiles = profiles_of((await adminapi.body(request)).get("url"))
    removed = sum(control.ctx.store.remove_shop(profile) for profile in profiles)
    log.info("Админ %s в приложении: продавец разблокирован %s — %s", adminapi.uid_of(request), profiles, removed)
    return adminapi.reply({"removed": bool(removed), "status": status_view(),
                           "result": tr("Продавец разблокирован.") if removed else tr("Этого продавца нет в чёрном списке.")})


ROUTES = [("GET", "/api/admin/search/status", get_status),
          ("POST", "/api/admin/search/models", set_models),
          ("GET", "/api/admin/search/market", get_market),
          ("GET", "/api/admin/search/overview", get_overview),
          ("POST", "/api/admin/search/repair", set_repair),
          ("POST", "/api/admin/search/prices", refresh_prices),
          ("POST", "/api/admin/search/catalog", avito_models),
          ("POST", "/api/admin/search/check", check_listing),
          ("GET", "/api/admin/search/why", why_listing),
          ("POST", "/api/admin/search/block", block_seller),
          ("POST", "/api/admin/search/unblock", unblock_seller)]
ROUTES = [(method, path, adminapi.owners(handler)) for method, path, handler in ROUTES]
