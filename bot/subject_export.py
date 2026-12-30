import json
import sqlite3
from datetime import datetime

from bot import forget
from bot.config import settings

TITLES = {
    ("searches", "user_id"): "Поиски",
    ("drafts", "user_id"): "Черновик поиска",
    ("deliveries", "user_id"): "Присланные объявления",
    ("blocked_sellers", "user_id"): "Скрытые продавцы",
    ("feedback", "user_id"): "Отметки «не то»",
    ("service_messages", "user_id"): "Служебные сообщения бота",
    ("subscriptions", "user_id"): "Подписка",
    ("subscription_notices", "user_id"): "Уведомления о подписке",
    ("admin_grants", "user_id"): "Подписки, выданные админами",
    ("referrals", "user_id"): "Рефералы: кто пригласил",
    ("referrals", "referrer_id"): "Рефералы: кого пригласил",
    ("support_notices", "chat_id"): "Уведомления поддержки",
    ("price_drop_sent", "user_id"): "Уведомления о снижении цены",
    ("access_requests", "user_id"): "Заявки на доступ",
    ("promo_holds", "user_id"): "Промокоды в ожидании оплаты",
}
EXTRA = {
    ("autodelete", "user_id"): "Автоудаление сообщений",
    ("autodelete_messages", "user_id"): "Сообщения под автоудаление",
    ("forgotten", "user_id"): "Удаление данных",
    ("forget_requests", "user_id"): "Запросы на удаление данных",
}
MONEY = {
    ("payments", "user_id"): "Платежи",
    ("subscription_log", "user_id"): "История подписки",
    ("promo_uses", "user_id"): "Использованные промокоды",
    ("refunds", "user_id"): "Возвраты",
    ("yookassa_payments", "user_id"): "Платежи через ЮKassa",
    ("partner_rules", "partner_id"): "Партнёр: правила",
    ("partner_pauses", "partner_id"): "Партнёр: паузы",
    ("partner_months", "partner_id"): "Партнёр: месяцы",
    ("partner_entries", "partner_id"): "Партнёр: записи",
    ("partner_settings", "partner_id"): "Партнёр: настройки",
    ("partner_log", "partner_id"): "Партнёр: журнал",
}
USERS = "Профиль и согласия"
TICKETS = "Обращения в поддержку"
SUPPORT = "Сообщения в обращениях"
STOCK = "Склад: аппараты"
REPAIRS = "Склад: ремонты"
AUDIT = "Журнал действий"
COLUMNS = {
    "id": "id", "user_id": "ID человека", "name": "имя", "username": "логин", "joined_at": "зарегистрирован", "seen_at": "последний вход",
    "role": "роль", "paused": "пауза", "onboarded": "прошёл настройку", "filters": "условия поиска", "consent_pd_at": "согласие на обработку данных",
    "consent_mail_at": "согласие на рассылку", "adult_at": "подтверждение возраста 18+", "created_at": "создано", "updated_at": "обновлено", "closed_at": "закрыто", "status": "статус",
    "text": "текст", "author_id": "автор", "ends_at": "доступ до", "started_at": "начало", "source": "источник", "amount": "сумма",
    "currency": "валюта", "paid_at": "оплачено", "plan": "тариф", "sent_at": "отправлено", "message_id": "id сообщения", "card_id": "id объявления",
    "at": "когда", "actor": "кто сделал", "action": "действие", "target": "над кем", "details": "подробности", "kind": "вид", "ip": "IP",
    "title": "название", "buy_price": "цена покупки", "sold_price": "цена продажи", "note": "заметка", "photo": "есть фото",
    "referrer_id": "кто пригласил", "code": "код",
}


def titled(row: dict) -> dict:
    return {COLUMNS.get(key, key): value for key, value in row.items()}


def fetch(db: sqlite3.Connection, sql: str, *args) -> list[dict]:
    cursor = db.execute(sql, args)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def user_section(db: sqlite3.Connection, uid: int) -> list[dict]:
    return [titled(row) for row in fetch(db, "SELECT * FROM users WHERE id=?", uid)]


def ticket_sections(db: sqlite3.Connection, have: set[str], uid: int) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if "support_tickets" in have:
        out[TICKETS] = [titled(r) for r in fetch(db, "SELECT * FROM support_tickets WHERE user_id=? ORDER BY id", uid)]
    if {"support_messages", "support_tickets"} <= have:
        rows = fetch(db, "SELECT m.* FROM support_messages m JOIN support_tickets t ON t.id=m.ticket_id WHERE t.user_id=? ORDER BY m.id", uid)
        for row in rows:
            row["photo"] = row.pop("photo_file_id", None) is not None
        out[SUPPORT] = [titled(r) for r in rows]
    return out


def stock_sections(db: sqlite3.Connection, have: set[str], uid: int) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if "stock_items" in have:
        out[STOCK] = [titled(r) for r in fetch(db, "SELECT * FROM stock_items WHERE user_id=? ORDER BY id", uid)]
    if {"stock_repairs", "stock_items"} <= have:
        out[REPAIRS] = [titled(r) for r in fetch(
            db, "SELECT * FROM stock_repairs WHERE user_id=? OR item_id IN (SELECT id FROM stock_items WHERE user_id=?) ORDER BY id", uid, uid)]
    return out


def audit_section(db: sqlite3.Connection, uid: int, username: str) -> list[dict]:
    targets = [str(uid), *([f"@{username}"] if username else [])]
    marks, named = ",".join("?" * len(targets)), f"%ID {uid}%"
    found = fetch(db, f"SELECT id, at, kind, actor, role, action, target, details, ip FROM audit_log WHERE actor=? OR target IN ({marks}) "
                      "OR target LIKE ? OR details LIKE ? OR details LIKE ? ORDER BY id", uid, *targets, named, named, f'%"claimed": {uid}%')
    mine = [r for r in found if forget.mentions(uid, targets, (r["id"], r["actor"], r["target"], r["details"]))
            and (r["actor"] != uid or str(r["target"] or "") in ("", *targets))]
    return [titled(own(r, uid) | {"details": forget.loads(r["details"])}) for r in mine]


def own(row: dict, uid: int) -> dict:
    return row if row.get("actor") == uid else {k: v for k, v in row.items() if k not in ("actor", "ip")}


def private(rows: list[dict], column: str) -> list[dict]:
    return [{k: v for k, v in r.items() if k != column} for r in rows]


def build(db: sqlite3.Connection, uid: int, now: datetime | None = None, finance: bool = False) -> dict:
    now = now or datetime.now()
    have = forget.tables(db)
    row = db.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone() if "users" in have else None
    username = (row[0] or "") if row else ""
    sections: dict[str, list[dict]] = {}
    if "users" in have:
        sections[USERS] = user_section(db, uid)
    for (table, column), title in {**TITLES, **EXTRA, **(MONEY if finance else {})}.items():
        if table in have:
            rows = fetch(db, f"SELECT * FROM {table} WHERE {column}=?", uid)
            if (table, column) == ("referrals", "referrer_id"):
                rows = private(rows, "user_id")
            sections[title] = [titled(r) for r in rows]
    sections.update(ticket_sections(db, have, uid))
    sections.update(stock_sections(db, have, uid))
    if finance and "audit_log" in have:
        sections[AUDIT] = audit_section(db, uid, username)
    return {"Оператор": {"Наименование": settings.seller_name, "ИНН": settings.seller_inn},
            "Дата выгрузки": now.isoformat(timespec="seconds"), "Telegram ID": uid, "Данные": sections}


def to_bytes(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str).encode("utf-8")
