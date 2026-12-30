import json
from datetime import datetime, timedelta

from aiohttp import web

from bot import audit, control, forget, userbot
from bot.adminapi import Rejected, finance_only, reply

BASE = "/api/admin/audit"
PERIODS = {"today": 0, "7": 7, "30": 30}
KIND_TITLES = {"admin": "действие", "support": "поддержка", "security": "безопасность"}
ROLE_TITLES = {"owner": "владелец", "admin": "админ", "user": "пользователь", "system": "система"}
VIA = {"chat": "в чате", "app": "в приложении"}
NOTES = (("reason", ""), ("result", "итог: "), ("attempt", "хотел: "), ("claimed", "назвался ID "),
         ("sent", "отправлено владельцам: "), ("message", ""))
MAX_ID = 10 ** 15
SUMMARY_LEN = 400
VALUE_LEN = 80


def since(period: str, now: datetime) -> str | None:
    if not period:
        return None
    if period not in PERIODS:
        raise Rejected("Неверный фильтр: период")
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) if period == "today" else now - timedelta(days=PERIODS[period])
    return audit.stamp(start)


def number(raw: str, title: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()) or not 0 < int(raw) < MAX_ID:
        raise Rejected(f"Неверный фильтр: {title}")
    return int(raw)


def person(uid: int | None, names: dict) -> dict | None:
    if uid is None:
        return None
    if uid not in names:
        row = userbot.users.get(uid)
        name = (row["name"] if row else "") or (forget.GONE if forget.is_forgotten(uid) else "")
        names[uid] = {"id": uid, "name": name, "username": (row["username"] if row else "") or ""}
    return names[uid]


def target_view(target: str, names: dict) -> str:
    if target.isascii() and target.isdigit() and 0 < int(target) < MAX_ID:
        p = person(int(target), names)
        label = " ".join(x for x in (p["name"], f"@{p['username']}" if p["username"] else "") if x)
        return f"{label} · ID {target}" if label else f"ID {target}"
    if target.startswith("-") and target[1:].isascii() and target[1:].isdigit():
        return f"чат {target}"
    return target


def value_text(value) -> str:
    return audit.clip(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), VALUE_LEN)


def summary(details: dict) -> str:
    parts = []
    if details.get("command"):
        parts.append(" ".join(x for x in (details["command"], details.get("args", "")) if x))
    if details.get("button"):
        parts.append(f"кнопка {details['button']}")
    if details.get("text"):
        parts.append(f"«{details['text']}»")
    if isinstance(details.get("data"), dict) and details["data"]:
        parts.append(", ".join(f"{k}: {value_text(v)}" for k, v in details["data"].items()))
    parts += [f"{title}{details[key]}" for key, title in NOTES if details.get(key) not in (None, "")]
    return audit.clip(" · ".join(map(str, parts)), SUMMARY_LEN)


def item(entry: dict, names: dict) -> dict:
    details = entry["details"]
    return {"id": entry["id"], "at": entry["at"], "kind": entry["kind"], "kind_title": KIND_TITLES.get(entry["kind"], entry["kind"]),
            "role": entry["role"], "role_title": ROLE_TITLES.get(entry["role"], entry["role"] or ""),
            "badges": control.badges(entry["actor"]) if entry["actor"] is not None else [],
            "actor": person(entry["actor"], names), "action": entry["action"], "target": target_view(entry["target"], names),
            "details": summary(details), "via": VIA.get(details.get("via"), ""), "ip": entry["ip"]}


async def log_list(request: web.Request) -> web.Response:
    query, now = request.query, datetime.now()
    kind = query.get("kind", "")
    if kind and kind not in audit.KINDS:
        raise Rejected("Неверный фильтр: вид")
    rows, more = audit.entries(kind, number(query.get("actor", ""), "ID"), since(query.get("period", ""), now),
                               number(query.get("before", ""), "страница"))
    names: dict = {}
    return reply({"items": [item(row, names) for row in rows], "more": more, "page": audit.PAGE})


ROUTES = [("GET", f"{BASE}/list", finance_only(log_list))]
