import asyncio
import ipaddress
import json
import logging
import re
import sqlite3
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from datetime import datetime, timedelta
from urllib.parse import parse_qsl

from aiogram.types import CallbackQuery
from aiohttp import web

from bot import autodelete, rights
from bot.config import settings

log = logging.getLogger(__name__)
KINDS = ("admin", "support", "security")
KEEP_DAYS = 180
CLEANUP_SEC = 24 * 3600
PAGE = 100
BURST = 20
BURST_WINDOW = 600
BURST_BUCKET = 10
ALERT_QUIET = 3600
ALERT_GAP = 600
SUMMARY_SHOWN = 10
RECORD_CAP = 60
RECORD_TOTAL = 300
RECORD_TOTAL_SEC = 60
SWEEP_KEYS = 5000
TEXT_MAX = 300
DETAILS_MAX = 4000
MAX_ID = 10 ** 15
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
SECRET = re.compile(r"token|secret|pass|hash|auth|cookie|init_?data|api_?key|session", re.I)
LOG_SECRETS = (re.compile(r"(?<!\d)\d{6,12}:[A-Za-z0-9_-]{30,}"), re.compile(r"(?<!\d)\d{5,15}:(?:LIVE|TEST):\S+"),
               re.compile(r"(?<![A-Za-z0-9_])(?:live|test)_(?=[A-Za-z0-9_-]*[A-Z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}"))
SECRET_VALUES = (*LOG_SECRETS, re.compile(r"(?i)\b(token|secret|key|pass\w*|hash|sig\w*)=[^&\s]+"))
HIDDEN = "[скрыто]"
known_secrets: set[str] = set()
TARGET_FIELDS = ("id", "chat", "code", "url", "model", "key", "city")
RESULT_FIELDS = ("result", "message", "notice")
SPECIAL = {"*all": "все", "*none": "ни одной"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY, at TEXT, kind TEXT, actor INTEGER, role TEXT, action TEXT, target TEXT, details TEXT, ip TEXT);
CREATE INDEX IF NOT EXISTS ix_audit_at ON audit_log(at);
CREATE INDEX IF NOT EXISTS ix_audit_kind ON audit_log(kind, id);
CREATE INDEX IF NOT EXISTS ix_audit_actor ON audit_log(actor, id);
"""
LABELS = {"401": "неверный вход", "403": "нет прав", "429": "лимит запросов", "chat": "команды владельца в чате"}
PERSON_TITLES = {"open": "Открыть доступ навсегда", "open30": "Открыть доступ на 30 дней", "days": "Открыть доступ на срок",
                 "close": "Закрыть доступ", "block": "Заблокировать", "unblock": "Снять блок", "rev": "Забрать подписку",
                 "g1": "Выдать подписку на 1 день", "g7": "Выдать подписку на 7 дней", "g30": "Выдать подписку на 30 дней"}
COMMAND_TITLES = {
    "status_here": "Живой статус в этот чат", "status_off": "Выключить живой статус", "logfile": "Файл лога", "rotate": "Сменить IP",
    "say": "Сообщение от бота в группы", "say_admins": "Сообщение от бота админам", "race": "Гонка вкладок",
    "avito_models": "Каталог моделей Авито", "compare_city": "Сравнить с другим городом", "scan": "Поиск по всей России",
    "probe": "Тест объявления", "browser": "Вход в Авито через браузер", "restart": "Перезапуск бота",
    "add_admin": "Добавить админа", "remove_admin": "Убрать админа", "export": "Выгрузка людей в Excel",
    "set_price": "Цена тарифа", "set_trial": "Пробный период", "sales": "Продажи: открыть или закрыть",
    "promo_add": "Добавить промокод", "promo_off": "Выключить промокод", "convert_testers": "Перевести всех с доступом на подписку",
    "add_tester": "Открыть доступ", "remove_tester": "Закрыть доступ", "add_here": "Публиковать находки в эту группу",
    "remove_here": "Убрать группу из рассылки", "remove_chat": "Убрать чат из рассылки", "block": "Заблокировать продавца",
    "unblock": "Разблокировать продавца", "add": "Добавить модель в поиск", "remove": "Убрать модель из поиска",
    "repair": "Цены ремонта", "prices": "Обновить цены Авито", "pause": "Пауза поиска", "resume": "Запуск поиска"}
READ_COMMANDS = frozenset({"start", "menu", "help", "id", "channels", "list", "market", "stats", "status", "speed", "log", "errors",
                           "ip", "screen", "why", "check", "admins", "debug", "users", "user", "tariffs", "promos",
                           "testers", "nope", "autodelete"})
FIRST_ARG_TARGET = frozenset({"add_tester", "remove_tester", "add_admin", "remove_admin", "remove_chat", "promo_add", "promo_off",
                              "block", "unblock", "set_price"})
TEXT_TITLES = {"captcha_answer": "Ответ на капчу", "add_forwarded_channel": "Добавить канал для находок",
               "cmd_prices": "Обновить цены Авито", "cmd_pause": "Пауза поиска"}
CALLBACKS = (("ap:do:pause", "Пауза или запуск поиска"), ("ap:do:refresh", "Обновить цены Авито"),
             ("ap:do:export", "Выгрузка людей в Excel"), ("ap:do:rotate", "Сменить IP"), ("ap:do:browser", "Вход в Авито через браузер"),
             ("ap:do:", None), ("ap:wipe", "Очистить свой чат"), ("ap:ttl:", "Автоудаление у себя"),
             ("ap:sales:toggle", "Продажи: открыть или закрыть"), ("ap:", None), ("rs:yes", "Перезапуск бота"), ("rs:", None),
             ("tg:", "Модели в поиске"), ("mt:-1", None), ("mt:who:", None), ("mt:", "Сообщить о технических работах"),
             ("cap:new", "Другая картинка капчи"), ("mk:", None), ("st", None), ("ad:", "Автоудаление служебных сообщений"), ("fq:", None))


def person_title(data: dict) -> str:
    action, days = data.get("action"), data.get("days")
    if action == "days" and isinstance(days, int) and not isinstance(days, bool):
        return f"Открыть доступ на {days} дн."
    return PERSON_TITLES.get(action, "Действие с человеком") if isinstance(action, str) else "Действие с человеком"


APP_TITLES: dict[str, str | Callable[[dict], str]] = {
    "POST /api/admin/pause": lambda d: "Запуск поиска" if d.get("paused") is False else "Пауза поиска",
    "POST /api/admin/people/{id}": person_title, "POST /api/admin/people/{id}/forget": "Данные удалены по требованию",
    "POST /api/admin/people/{id}/forget-request": "Запрос владельцам на удаление данных",
    "POST /api/admin/people/{id}/export": "Выгрузка данных человека",
    "DELETE /api/admin/support/{id}": "Удалить обращение", "POST /api/admin/payment": "Ключ оплаты и чеки", "POST /api/admin/yookassa": "Ключ ЮKassa",
    "POST /api/admin/sales": "Продажи и цены", "POST /api/admin/promos": "Добавить промокод",
    "DELETE /api/admin/promos/{code}": "Выключить промокод", "POST /api/admin/export": "Выгрузка людей в Excel",
    "POST /api/admin/access/admins": "Добавить админа", "DELETE /api/admin/access/admins/{id}": "Убрать админа",
    "POST /api/admin/access/testers": "Открыть доступ", "DELETE /api/admin/access/testers/{id}": "Закрыть доступ",
    "POST /api/admin/access/testers/convert": "Перевести всех с доступом на подписку", "POST /api/admin/access/ttl": "Автоудаление у себя",
    "POST /api/admin/access/wipe": "Очистить свой чат", "POST /api/admin/access/client": "Экран клиента себе в чат",
    "POST /api/admin/ops/logfile": "Файл лога", "POST /api/admin/ops/rotate": "Сменить IP", "POST /api/admin/ops/restart": "Перезапуск бота",
    "POST /api/admin/ops/pause": "Пауза поиска", "POST /api/admin/ops/resume": "Запуск поиска",
    "POST /api/admin/ops/browser": "Вход в Авито через браузер", "POST /api/admin/ops/captcha": "Ответ на капчу",
    "POST /api/admin/ops/captcha/new": "Другая картинка капчи", "POST /api/admin/ops/live/off": "Выключить живой статус",
    "POST /api/admin/ops/live/here": "Живой статус себе в чат", "POST /api/admin/search/models": "Модели в поиске",
    "POST /api/admin/search/repair": "Цены ремонта",
    "POST /api/admin/search/prices": "Обновить цены Авито", "POST /api/admin/search/catalog": "Каталог моделей Авито",
    "POST /api/admin/search/check": "Проверить объявление", "POST /api/admin/search/block": "Заблокировать продавца",
    "POST /api/admin/search/unblock": "Разблокировать продавца", "POST /api/admin/groups/chats": "Добавить группу",
    "DELETE /api/admin/groups/chats/{id}": "Убрать группу", "POST /api/admin/groups/live": "Живой статус в группе",
    "POST /api/admin/groups/say": "Сообщение от бота", "POST /api/admin/lab/race": "Гонка вкладок",
    "POST /api/admin/lab/probe": "Тест объявления", "POST /api/admin/lab/scan": "Поиск по всей России",
    "POST /api/admin/lab/compare": "Сравнить с другим городом", "POST /api/admin/revenue/settings": "Доходы: продавец и ставки",
    "POST /api/admin/revenue/export": "Выгрузка доходов в Excel", "POST /api/admin/support/{id}/reply": "Ответ в поддержке",
    "POST /api/admin/support/{id}/close": "Закрыть обращение",
    "POST /api/admin/support/{id}/refund": "Возврат оформлен", "POST /api/admin/erasures/{id}/delete": "Удаление данных по заявке человека", "POST /api/admin/autodelete": "Автоудаление служебных сообщений"}


class Bursts:
    def __init__(self):
        self.hits: OrderedDict[tuple, deque] = OrderedDict()
        self.alerted: OrderedDict[tuple, float] = OrderedDict()
        self.last_alert: float | None = None
        self.held: dict[tuple, None] = {}
        self.flusher: asyncio.Task | None = None
        self.period: float | None = None
        self.written = 0
        self.dropped = 0

    def trim(self, now: float) -> None:
        while len(self.hits) > SWEEP_KEYS:
            self.hits.popitem(last=False)
        while self.alerted and (len(self.alerted) > SWEEP_KEYS or now - next(iter(self.alerted.values())) >= ALERT_QUIET):
            self.alerted.popitem(last=False)

    def add(self, keys: list[tuple], label: str, now: float) -> list[tuple]:
        due, bucket = [], now - now % BURST_BUCKET
        for key in keys:
            hits = self.hits.setdefault(key, deque())
            self.hits.move_to_end(key)
            while hits and hits[0][0] <= now - BURST_WINDOW:
                hits.popleft()
            if not hits or hits[-1][0] != bucket:
                hits.append((bucket, Counter()))
            hits[-1][1][label] += 1
            if self.count(key) >= BURST and (key not in self.alerted or now - self.alerted[key] >= ALERT_QUIET):
                due.append(key)
        self.trim(now)
        return due

    def mark(self, keys: list[tuple], now: float) -> None:
        for key in keys:
            self.alerted.pop(key, None)
            self.alerted[key] = now

    def room(self, now: float) -> int:
        period = now - now % RECORD_TOTAL_SEC
        if period != self.period:
            self.period, self.written = period, 0
        self.written += 1
        return self.written

    def take_dropped(self) -> int:
        dropped, self.dropped = self.dropped, 0
        return dropped

    def labels(self, key: tuple) -> Counter:
        return sum((labels for _, labels in self.hits.get(key, ())), Counter())

    def count(self, key: tuple) -> int:
        return sum(labels.total() for _, labels in self.hits.get(key, ()))


db: sqlite3.Connection | None = None
admins: Callable[[], set[int]] = lambda: set()
clock: Callable[[], float] = time.monotonic
current: ContextVar[dict | None] = ContextVar("audit", default=None)
bursts = Bursts()


def setup(connection: sqlite3.Connection, admin_ids: Callable[[], set[int]]) -> None:
    global db, admins, bursts
    if bursts.flusher is not None:
        with suppress(Exception):
            bursts.flusher.cancel()
    db, admins, bursts = connection, admin_ids, Bursts()
    db.executescript(SCHEMA)
    db.commit()


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def hide(value: str) -> None:
    if len(value) >= 8:
        known_secrets.add(value)


def without_known(text: str) -> str:
    for value in known_secrets:
        text = text.replace(value, HIDDEN)
    return text


def clip(text: str, limit: int = TEXT_MAX) -> str:
    for pattern in SECRET_VALUES:
        text = pattern.sub(lambda m: f"{m.group(1)}={HIDDEN}" if m.groups() else HIDDEN, text)
    text = without_known(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def redact(text: str) -> str:
    for pattern in LOG_SECRETS:
        text = pattern.sub(HIDDEN, text)
    return without_known(text)


def clean(value, depth: int = 0):
    if isinstance(value, dict):
        return "…" if depth > 2 else {str(k)[:40]: clean(v, depth + 1) for k, v in list(value.items())[:30] if not SECRET.search(str(k))}
    if isinstance(value, list):
        return "…" if depth > 2 else [clean(v, depth + 1) for v in value[:20]] + ([f"… ещё {len(value) - 20}"] if len(value) > 20 else [])
    if isinstance(value, str):
        return "[файл]" if value.startswith("data:") else clip(value)
    return value if value is None or isinstance(value, (bool, int, float)) else clip(str(value))


def role_of(uid: int | None) -> str:
    if uid is None:
        return "user"
    if uid in settings.admin_ids:
        return "owner"
    return "admin" if uid in admins() else "user"


def staff(uid: int) -> bool:
    try:
        return uid in settings.admin_ids or uid in admins()
    except Exception:
        return False


def record(kind: str, action: str, actor: int | None = None, target="", details: dict | None = None, ip: str = "",
           role: str | None = None, now: datetime | None = None) -> None:
    if db is None:
        return
    try:
        text = json.dumps(details or {}, ensure_ascii=False, default=str)
        if len(text) > DETAILS_MAX:
            text = json.dumps({k: v for k, v in (details or {}).items() if not isinstance(v, (dict, list))} | {"cut": True},
                              ensure_ascii=False, default=str)
        with db:
            db.execute("INSERT INTO audit_log(at, kind, actor, role, action, target, details, ip) VALUES(?,?,?,?,?,?,?,?)",
                       (stamp(now or datetime.now()), kind, actor, role or role_of(actor), clip(action, 200),
                        clip(str(target if target is not None else ""), 200), text, ip or None))
    except Exception:
        log.exception("Журнал: запись «%s» не сохранилась", action)


def seen(kind: str, action: str, actor: int, since: datetime) -> bool:
    if db is None:
        return False
    return db.execute("SELECT 1 FROM audit_log WHERE actor=? AND kind=? AND action=? AND at>=? LIMIT 1",
                      (actor, kind, action, stamp(since))).fetchone() is not None


def loads(raw: str | None) -> dict:
    with suppress(ValueError, TypeError):
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    return {}


def entries(kind: str = "", actor: int | None = None, since: str | None = None, before: int | None = None,
            limit: int = PAGE) -> tuple[list[dict], bool]:
    where, args = [], []
    for sql, value in (("kind=?", kind), ("actor=?", actor), ("at>=?", since), ("id<?", before)):
        if value not in (None, ""):
            where.append(sql)
            args.append(value)
    rows = db.execute("SELECT id, at, kind, actor, role, action, target, details, ip FROM audit_log"
                      + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?", (*args, limit + 1)).fetchall()
    return [{"id": r[0], "at": r[1], "kind": r[2], "actor": r[3], "role": r[4], "action": r[5], "target": r[6] or "",
             "details": loads(r[7]), "ip": r[8] or ""} for r in rows[:limit]], len(rows) > limit


def cleanup(now: datetime | None = None) -> int:
    if db is None:
        return 0
    with db:
        return db.execute("DELETE FROM audit_log WHERE at<?", (stamp((now or datetime.now()) - timedelta(days=KEEP_DAYS)),)).rowcount


async def retention_loop() -> None:
    while True:
        removed = cleanup()
        if removed:
            log.info("Журнал: удалено записей старше %s дней: %s", KEEP_DAYS, removed)
        await asyncio.sleep(CLEANUP_SEC)


def note(**fields) -> None:
    holder = current.get()
    if holder is not None:
        holder.update(fields)


def denied() -> None:
    note(denied=True)


def client_ip(request: web.Request) -> str:
    remote = request.remote or ""
    if remote == "127.0.0.1":
        with suppress(ValueError):
            return str(ipaddress.ip_address(request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()))
    return remote


def ip_key(ip: str) -> str:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 4:
        return ip
    if addr.ipv4_mapped:
        return str(addr.ipv4_mapped)
    return str(ipaddress.IPv6Network((int(addr) >> 64 << 64, 64)))


def place(request: web.Request) -> str:
    resource = request.match_info.route.resource
    return f"{clip(request.method, 16)} {resource.canonical if resource is not None else 'неизвестный адрес'}"


def raw_place(request: web.Request) -> str:
    return clip(CONTROL.sub("?", f"{request.method} {request.rel_url.raw_path}"), 120)


def claimed(raw: str) -> int | None:
    try:
        uid = json.loads(dict(parse_qsl(raw)).get("user", "")).get("id")
    except (ValueError, AttributeError):
        return None
    return uid if isinstance(uid, int) and not isinstance(uid, bool) and 0 < uid < MAX_ID else None


def who(uid: int) -> str:
    row = None
    with suppress(Exception):
        row = db.execute("SELECT name, username FROM users WHERE id=?", (uid,)).fetchone()
    name, username = row or ("", "")
    label = " ".join(x for x in (name or "", f"@{username}" if username else "") if x)
    return f"{label} (ID {uid})" if label else f"ID {uid}"


def plural(n: int, forms: tuple[str, str, str] = ("отказ", "отказа", "отказов")) -> str:
    last, tail = n % 10, n % 100
    return f"{n} {forms[2] if 11 <= tail <= 14 else forms[0] if last == 1 else forms[1] if 2 <= last <= 4 else forms[2]}"


def source(key: tuple) -> str:
    kind, value = key
    return f"IP {value}" if kind == "ip" else f"Пользователь {who(value)}"


def alert_text(keys: list[tuple], uid: int | None, target: str) -> str:
    lines = ["🚨 Подозрительная активность: много отказов"]
    for key in keys:
        counts = ", ".join(f"{LABELS.get(label, label)} — {n}" for label, n in bursts.labels(key).most_common())
        lines.append(f"{source(key)}: {plural(bursts.count(key))} за 10 минут ({counts}).")
    lines.append(f"Последний: {target}" + (f", {who(uid)}" if uid and ("uid", uid) not in keys else ""))
    lines.append("Следующее такое сообщение по этому адресу или человеку — не раньше чем через час. Подробности: Админ → Журнал.")
    return "\n".join(lines)


def summary_text(keys: list[tuple]) -> str:
    lines = [f"🚨 Подозрительная активность продолжается: ещё {plural(len(keys), ('источник', 'источника', 'источников'))} "
             "с частыми отказами."]
    for key in keys[:SUMMARY_SHOWN]:
        count = bursts.count(key)
        lines.append(f"{source(key)}" + (f": {plural(count)} за 10 минут." if count else "."))
    if len(keys) > SUMMARY_SHOWN:
        lines.append(f"…и ещё {len(keys) - SUMMARY_SHOWN}.")
    lines.append("Тревоги приходят не чаще раза в 10 минут. Подробности: Админ → Журнал.")
    return "\n".join(lines)


async def deliver(bot, keys: list[tuple], text: str) -> None:
    sent = 0
    for owner in rights.main_owners():
        try:
            await autodelete.send(bot, owner, text)
            sent += 1
        except Exception as e:
            log.warning("Тревога не ушла владельцу %s: %s", owner, e)
    log.warning("Тревога владельцам: %s", text.replace("\n", " | "))
    record("security", "Тревога владельцам", None, ", ".join(f"{'IP' if k == 'ip' else 'ID'} {v}" for k, v in keys[:SUMMARY_SHOWN]),
           {"via": "system", "message": text, "sent": sent}, role="system")


async def flush(bot, state: Bursts) -> None:
    keys = list(state.held)
    state.held.clear()
    if keys:
        state.last_alert = clock()
        await deliver(bot, keys, summary_text(keys))


async def flush_later(bot, state: Bursts, delay: float) -> None:
    await asyncio.sleep(max(delay, 0))
    await flush(bot, state)


async def alert(bot, keys: list[tuple], uid: int | None, target: str) -> None:
    now, state = clock(), bursts
    state.mark(keys, now)
    if state.last_alert is not None and now - state.last_alert < ALERT_GAP:
        state.held.update(dict.fromkeys(keys))
        if state.flusher is None or state.flusher.done():
            state.flusher = asyncio.create_task(flush_later(bot, state, ALERT_GAP - (now - state.last_alert)))
        return
    if state.held:
        state.held.update(dict.fromkeys(keys))
        return await flush(bot, state)
    state.last_alert = now
    await deliver(bot, keys, alert_text(keys, uid, target))


def keep(action: str, uid: int | None, ip: str, target: str, details: dict, count: int, now: float) -> None:
    if count == RECORD_CAP + 1:
        log.warning("Безопасность: больше %s отказов за 10 мин (IP %s, ID %s), дальше в журнал не пишу, пока не стихнет",
                    RECORD_CAP, ip or "—", uid or "—")
    if count > RECORD_CAP:
        return
    written = bursts.room(now)
    if written == 1 and (dropped := bursts.take_dropped()):
        record("security", f"Пропущено отказов за минуту: {dropped}", None, "", {"reason": "слишком много отказов со всех адресов"})
    if written == RECORD_TOTAL + 1:
        log.warning("Безопасность: больше %s отказов в минуту со всех адресов, до конца минуты в журнал пишу только отказы админам", RECORD_TOTAL)
    if written > RECORD_TOTAL and not (uid is not None and staff(uid)):
        bursts.dropped += 1
        return
    log.warning("Безопасность: %s, %s, IP %s, ID %s%s", action, target, ip or "—", uid or "—",
                f" — {details['reason']}" if details.get("reason") else "")
    record("security", action, uid, target, details, ip)


async def security(bot, action: str, uid: int | None, ip: str, target: str, label: str, details: dict) -> None:
    keys, now = [key for key in (("ip", ip_key(ip)), ("uid", uid)) if key[1]], clock()
    due = bursts.add(keys, label, now)
    keep(action, uid, ip, target, details, max((bursts.count(key) for key in keys), default=0), now)
    if due and bot is not None:
        await alert(bot, due, uid, target)


def app_title(method: str, pattern: str, data: dict) -> str:
    title = APP_TITLES.get(f"{method} {pattern}")
    return title(data) if callable(title) else title or f"Действие в приложении: {method} {pattern}"


async def body_of(request: web.Request):
    if request.content_type != "application/json" or not request.body_exists:
        return {}
    try:
        return json.loads(await request.read())
    except Exception:
        return {}


def result_of(response: web.StreamResponse) -> str:
    text = getattr(response, "text", None) if response.content_type == "application/json" else None
    with suppress(ValueError, TypeError):
        data = json.loads(text)
        if isinstance(data, dict):
            return next((clip(data[k]) for k in RESULT_FIELDS if isinstance(data.get(k), str) and data[k]), "")
    return ""


async def app_action(request: web.Request, response: web.StreamResponse, uid: int, ip: str) -> None:
    holder = current.get() or {}
    data = clean(holder["details"] if "details" in holder else await body_of(request))
    fields = data if isinstance(data, dict) else {}
    resource = request.match_info.route.resource
    pattern = resource.canonical if resource is not None else request.path
    target = (holder.get("target") or next((request.match_info[k] for k in ("id", "code") if k in request.match_info), "")
              or next((str(fields[k]) for k in TARGET_FIELDS if fields.get(k) not in (None, "", [], {})), ""))
    details = {"via": "app", "path": f"{request.method} {request.path}", **({"data": data} if data else {})}
    if result := result_of(response):
        details["result"] = result
    kind = holder.get("kind") if holder.get("kind") in KINDS else "admin"
    record(kind, holder.get("action") or app_title(request.method, pattern, fields), uid, target, details, ip)


def callback_title(raw: str) -> str | None:
    if raw.startswith("ua:"):
        return person_title({"action": raw.rsplit(":", 1)[-1]})
    return next((title for key, title in CALLBACKS if (raw.startswith(key) if key.endswith(":") else raw == key)), f"Кнопка {raw}")


def callback_target(raw: str) -> str:
    if raw.startswith("ua:"):
        return raw.split(":")[1]
    return SPECIAL.get(raw[3:], raw[3:]) if raw.startswith("tg:") else ""


def chat_entry(event, data: dict, holder: dict) -> tuple[str | None, str, dict, str]:
    chat = data.get("event_chat")
    extra = {"chat": chat.id} if chat is not None and chat.type != "private" else {}
    if "result" in holder:
        extra["result"] = clip(str(holder["result"]))
    if isinstance(event, CallbackQuery):
        raw = clip(event.data or "", 64)
        return (holder.get("action") or callback_title(raw), str(holder.get("target") or callback_target(raw)),
                {"via": "chat", "button": raw, **extra}, raw)
    text = event.text or event.caption or ""
    if text.startswith("/"):
        head, *rest = text.split(maxsplit=1)
        name, args = head[1:].split("@", 1)[0].lower(), rest[0].strip() if rest else ""
        title = None if name in READ_COMMANDS else COMMAND_TITLES.get(name, f"Команда /{name}")
        target = holder.get("target") or (args.split()[0] if name in FIRST_ARG_TARGET and args else "") or extra.get("chat", "")
        return (holder.get("action") or title, clip(str(target), 64),
                {"via": "chat", "command": f"/{name}", **({"args": clip(args)} if args else {}), **extra}, f"/{name}")
    handler = getattr(data.get("handler"), "callback", None)
    origin = getattr(getattr(event, "forward_origin", None), "chat", None)
    return (holder.get("action") or TEXT_TITLES.get(getattr(handler, "__name__", "")),
            str(holder.get("target") or (origin.id if origin else "")), {"via": "chat", "text": clip(text, 100), **extra}, clip(text, 60))


async def chat_record(bot, uid: int, entry: tuple[str | None, str, dict, str], holder: dict) -> None:
    title, target, details, attempt = entry
    if holder.get("denied"):
        await security(bot, "Админ вызвал команду владельца", uid, "", attempt, "chat", {**details, "attempt": title or attempt})
    elif title:
        record("admin", title, uid, target, details)


async def chat_scope(handler, event, data):
    user = data.get("event_from_user")
    if user is None or not staff(user.id):
        return await handler(event, data)
    holder: dict = {}
    token = current.set(holder)
    try:
        result = await handler(event, data)
    finally:
        current.reset(token)
    await chat_record(data.get("bot"), user.id, chat_entry(event, data, holder), holder)
    return result


def watch(router) -> None:
    router.message.middleware(chat_scope)
    router.callback_query.middleware(chat_scope)
