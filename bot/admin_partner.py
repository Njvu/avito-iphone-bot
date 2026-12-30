import logging
import re
from datetime import datetime
from decimal import Decimal

from aiohttp import web

from bot import features, partners, revenue, rights, userbot
from bot.adminapi import Denied, Rejected, body, reply, uid_of

log = logging.getLogger(__name__)
BASE = "/api/admin/partner"
MAX_KOPECKS = 10_000_000_000
NOTE_LEN = 200
MONTHS_BACK = 36
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
NUMBER = re.compile(r"[+-]?\d{1,9}([.,]\d{1,2})?")
ACTIONS = {"entry": "корректировка", "void": "корректировка отменена", "layout": "изменён интерфейс второго владельца"}


def store() -> partners.Partners:
    return userbot.partners


def require_manager(uid: int) -> None:
    if not rights.can(uid, rights.PARTNERS):
        raise Denied(rights.MAIN_ONLY)


def partner_of(raw) -> int:
    found = rights.partners()
    if not found:
        raise Rejected("Второй владелец не задан")
    if raw in (None, ""):
        return found[0]
    if isinstance(raw, bool) or not isinstance(raw, (int, str)) or not str(raw).isdigit() or len(str(raw)) > 15:
        raise Rejected("Проверьте владельца")
    pid = int(raw)
    if pid not in found:
        raise Rejected("Проверьте владельца")
    return pid


def signed_value(raw, title: str) -> Decimal:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise Rejected(f"{title}: число со знаком, до двух знаков после запятой")
    text = str(raw).replace(" ", "").replace(" ", "").replace("−", "-")
    if not NUMBER.fullmatch(text):
        raise Rejected(f"{title}: число со знаком, до двух знаков после запятой")
    value = Decimal(text.replace(",", "."))
    if not value:
        raise Rejected(f"{title}: не может быть нулём")
    return value


def entry_value(kind, raw) -> int:
    if kind == partners.PERCENT:
        value = signed_value(raw, "Процент")
        if not -100 <= value <= 1000:
            raise Rejected("Процент: от −100 до +1000")
        return int(value * 100)
    value = int(signed_value(raw, "Сумма") * 100)
    if abs(value) > MAX_KOPECKS:
        raise Rejected(f"Сумма: не больше {MAX_KOPECKS // 100:,} ₽".replace(",", " "))
    return value


def month_value(raw, now: datetime) -> str:
    current = partners.month_of(now)
    if not isinstance(raw, str) or not MONTH.fullmatch(raw) or raw > current or raw < partners.shift(current, -MONTHS_BACK):
        raise Rejected("Проверьте месяц")
    return raw


def names() -> dict[int, str]:
    result = {}
    for uid in {*rights.partners(), *rights.main_owners()}:
        row = userbot.users.get(uid)
        result[uid] = (row["name"] or (f"@{row['username']}" if row["username"] else "")) if row else ""
    return result


def shown_value(entry: dict) -> float:
    return entry["amount"] / 100


def step_view(item: dict) -> dict:
    return {"id": item["id"], "kind": item["kind"], "value": shown_value(item), "note": item["note"], "created_at": item["created_at"],
            "actor": item["actor"], "before": revenue.rub(item["before"]), "after": revenue.rub(item["after"])}


def view(pid: int, now: datetime) -> dict:
    s, hour = store(), now.replace(minute=0, second=0, microsecond=0)
    data = s.ledger(pid, now, hour)
    months = [{"month": m["month"], "title": m["title"], "current": m["current"], "net": revenue.rub(m["net"]), "gross": revenue.rub(m["gross"]),
               "count": m["count"], "total": revenue.rub(m["total"]), "steps": [step_view(item) for item in m["steps"]]}
              for m in data["months"]]
    entries = [{**e, "value": shown_value(e), "month_title": revenue.month_title(e["month"])} for e in reversed(s.entries(pid))]
    log_rows = [{**row, "title": ACTIONS.get(row["action"], row["action"])} for row in s.history(pid)]
    who = names()
    off = s.hidden(pid)
    return {"partners": [{"id": uid, "name": who.get(uid, "")} for uid in rights.partners()], "partner": pid,
            "names": {str(k): v for k, v in who.items()}, "current": data["current"], "updated": hour.isoformat(timespec="minutes"),
            "months": months, "entries": entries, "log": log_rows, "kinds": partners.KINDS, "months_back": MONTHS_BACK,
            "layout": {"tabs": [{"key": key, "title": title} for key, title in features.TABS.items()],
                       "admin": [{"key": key, "title": title} for key, title in features.ADMIN.items()], "hidden": off},
            "preview": s.income(pid, now)}


async def manager(request: web.Request) -> int:
    actor = uid_of(request)
    require_manager(actor)
    return actor


async def summary(request: web.Request) -> web.Response:
    await manager(request)
    return reply(view(partner_of(request.query.get("id")), datetime.now()))


async def add_entry(request: web.Request) -> web.Response:
    actor, now = await manager(request), datetime.now()
    data = await body(request)
    pid, kind = partner_of(data.get("id")), data.get("kind")
    if not isinstance(kind, str) or kind not in partners.KINDS:
        raise Rejected("Проверьте вид корректировки")
    month = month_value(data.get("month") or partners.month_of(now), now)
    value = entry_value(kind, data.get("value"))
    note = data.get("note") or ""
    if not isinstance(note, str):
        raise Rejected("Проверьте комментарий")
    note = " ".join(note.split())[:NOTE_LEN]
    store().add_entry(pid, kind, month, value, note, actor, now)
    log.info("Главный владелец %s: корректировка второго владельца %s — %s %s %s", actor, pid, month, kind, value / 100)
    return reply(view(pid, now))


async def void_entry(request: web.Request) -> web.Response:
    actor, now = await manager(request), datetime.now()
    data = await body(request)
    pid, entry = partner_of(data.get("id")), data.get("entry")
    if isinstance(entry, bool) or not isinstance(entry, int) or not 0 < entry < 2 ** 63:
        raise Rejected("Проверьте корректировку")
    if not store().void_entry(pid, entry, actor, now):
        raise Rejected("Корректировка не найдена или уже отменена")
    log.info("Главный владелец %s: корректировка %s второго владельца %s отменена", actor, entry, pid)
    return reply(view(pid, now))


async def save_layout(request: web.Request) -> web.Response:
    actor, now = await manager(request), datetime.now()
    data = await body(request)
    pid, hidden = partner_of(data.get("id")), data.get("hidden")
    if not isinstance(hidden, list) or any(not isinstance(key, str) or key not in features.FEATURES for key in hidden):
        raise Rejected("Проверьте разделы")
    keys = [key for key in features.FEATURES if key in hidden]
    store().set_hidden(pid, keys, actor, now)
    log.info("Главный владелец %s: интерфейс второго владельца %s — скрыто %s", actor, pid, keys)
    return reply(view(pid, now))


ROUTES = [("GET", f"{BASE}/view", summary),
          ("POST", f"{BASE}/entry", add_entry),
          ("POST", f"{BASE}/entry/void", void_entry),
          ("POST", f"{BASE}/layout", save_layout)]
