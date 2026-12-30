import logging
from datetime import datetime

from aiogram.types import BufferedInputFile
from aiohttp import web

from bot import revenue, userbot
from bot.adminapi import Rejected, body, bot_of, reply, require_finance, uid_of

log = logging.getLogger(__name__)
BASE = "/api/admin/revenue"
SELLER_LEN = 200


def names() -> dict[int, dict]:
    return {row["id"]: {"name": row["name"] or "", "username": row["username"] or ""} for row in userbot.users.all_users()}


def settings_view() -> dict:
    b = userbot.billing
    return {"fee_pct": b.setting("fee_pct") or "", "tax_pct": b.setting("tax_pct") or "", "seller": b.setting("seller") or ""}


def view(now: datetime) -> dict:
    b, current = userbot.billing, settings_view()
    data = revenue.summary(b.revenue_rows(), b.referral_rows(), current["fee_pct"], current["tax_pct"], now, names(), b.referral_bonus_days())
    return {**data, "settings": current, "sales_open": b.sales_open(), "payments_on": userbot.payments_on()}


def rate_value(raw, title: str) -> str:
    if raw in (None, ""):
        return ""
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise Rejected(f"{title}: число от 0 до 30")
    rate = revenue.parse_rate(raw)
    if rate is None or rate != rate.quantize(revenue.Decimal("0.01")):
        raise Rejected(f"{title}: число от 0 до 30, не больше двух знаков после запятой")
    return f"{rate.normalize():f}"


async def summary(request: web.Request) -> web.Response:
    require_finance(uid_of(request))
    return reply(view(datetime.now()))


async def save_settings(request: web.Request) -> web.Response:
    actor = uid_of(request)
    require_finance(actor)
    data, b = await body(request), userbot.billing
    changes = {}
    if "fee_pct" in data:
        changes["fee_pct"] = rate_value(data["fee_pct"], "Комиссия, %")
    if "tax_pct" in data:
        changes["tax_pct"] = rate_value(data["tax_pct"], "Налог, %")
    if "seller" in data:
        if not isinstance(data["seller"], str):
            raise Rejected("Проверьте продавца")
        changes["seller"] = " ".join(data["seller"].split())[:SELLER_LEN]
    if not changes:
        raise Rejected("Нечего сохранять")
    for key, value in changes.items():
        b.set_setting(key, value)
    log.info("Админ %s в приложении: доходы, настройки %s", actor, changes)
    return reply(view(datetime.now()))


async def export(request: web.Request) -> web.Response:
    actor, now = uid_of(request), datetime.now()
    require_finance(actor)
    b, current = userbot.billing, settings_view()
    data = revenue.workbook(b.revenue_rows(), b.referral_rows(), current["fee_pct"], current["tax_pct"], now, names(), current["seller"])
    await bot_of(request).send_document(actor, BufferedInputFile(data, f"revenue-{now:%Y-%m-%d}.xlsx"), caption="💰 Доходы бота")
    log.info("Админ %s в приложении: выгрузка доходов", actor)
    return reply({"result": "Файл с доходами отправлен в чат"})


ROUTES = [("GET", f"{BASE}/summary", summary),
          ("POST", f"{BASE}/settings", save_settings),
          ("POST", f"{BASE}/export", export)]
