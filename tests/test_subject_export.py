import json
from datetime import datetime

import pytest

from bot import forget, subject_export, userbot
from bot.config import settings
from test_support import HELPER, OTHER, OWNER, USER, call, desk, rows  # noqa: F401
from test_webapp import api  # noqa: F401

PATH = "/api/admin/people/{}/export"
PARTNER = 97


def dummy(db, table, column, uid, n):
    values = []
    for _, name, kind, *_ in db.execute(f"PRAGMA table_info({table})").fetchall():
        values.append(uid if name == column else 1000 + n if "INT" in kind.upper() else f"x{n}")
    db.execute(f"INSERT INTO {table} VALUES({','.join('?' * len(values))})", values)


def filled(db, uid):
    db.execute("CREATE TABLE IF NOT EXISTS access_requests (user_id INTEGER PRIMARY KEY, requested_at TEXT, status TEXT)")
    userbot.users.touch(uid, "Анна", "anna")
    for n, (table, column) in enumerate(forget.BY_USER):
        dummy(db, table, column, uid, n)


def test_every_table_the_deletion_wipes_has_a_title_in_the_export():
    assert set(forget.BY_USER) <= set(subject_export.TITLES)
    assert len(set(subject_export.TITLES.values())) == len(subject_export.TITLES)


def test_export_covers_every_table_of_the_deletion_map(api, monkeypatch):
    _, _, db = api
    monkeypatch.setattr(settings, "seller_name", "ИП Тест")
    monkeypatch.setattr(settings, "seller_inn", "123456789012")
    filled(db, 7)
    data = subject_export.build(db, 7, datetime(2026, 11, 16, 10, 0), True)
    assert data["Оператор"] == {"Наименование": "ИП Тест", "ИНН": "123456789012"}
    assert data["Дата выгрузки"] == "2026-11-16T10:00:00" and data["Telegram ID"] == 7
    for pair in forget.BY_USER:
        assert data["Данные"][subject_export.TITLES[pair]], pair
    assert data["Данные"][subject_export.USERS][0]["имя"] == "Анна"


def test_export_has_other_people_data_out_and_own_payments_stock_and_support_in(api):
    _, _, db = api
    for uid in (7, 8):
        userbot.users.touch(uid, f"Имя{uid}", "")
        db.execute("INSERT INTO payments(charge_id, user_id, plan, amount, currency) VALUES(?,?,?,?,?)", (f"c{uid}", uid, "month", 100, "RUB"))
        db.execute("INSERT INTO stock_items(user_id, title) VALUES(?, 'iPhone')", (uid,))
    db.execute("INSERT INTO support_tickets(id, user_id, status, created_at) VALUES(1, 7, 'open', 'a')")
    db.execute("INSERT INTO support_tickets(id, user_id, status, created_at) VALUES(2, 8, 'open', 'a')")
    db.execute("INSERT INTO support_messages(id, ticket_id, author_id, role, text, photo_file_id, created_at) "
               "VALUES(1, 1, 7, 'user', 'не приходят', 'FILEID', 'a')")
    db.execute("INSERT INTO support_messages(id, ticket_id, author_id, role, text, photo_file_id, created_at) "
               "VALUES(2, 2, 8, 'user', 'чужое', NULL, 'a')")
    sections = subject_export.build(db, 7, finance=True)["Данные"]
    assert [r["charge_id"] for r in sections["Платежи"]] == ["c7"]
    assert [r["название"] for r in sections[subject_export.STOCK]] == ["iPhone"]
    assert [r["текст"] for r in sections[subject_export.SUPPORT]] == ["не приходят"]
    assert sections[subject_export.SUPPORT][0]["есть фото"] is True
    assert "FILEID" not in json.dumps(sections, ensure_ascii=False)


def test_export_includes_audit_about_the_person_only(api):
    _, _, db = api
    from bot import audit
    db.executescript(audit.SCHEMA)
    userbot.users.touch(7, "Имя", "anna")
    db.execute("INSERT INTO audit_log(at, kind, actor, role, action, target, details, ip) VALUES('a','admin',99,'owner','Блок','7','{}',NULL)")
    db.execute("INSERT INTO audit_log(at, kind, actor, role, action, target, details, ip) VALUES('a','admin',99,'owner','Блок','8','{}',NULL)")
    db.execute("INSERT INTO audit_log(at, kind, actor, role, action, target, details, ip) VALUES('a','admin',7,'user','Вход','','{}','1.2.3.4')")
    entries = subject_export.build(db, 7, finance=True)["Данные"][subject_export.AUDIT]
    assert [e["действие"] for e in entries] == ["Блок", "Вход"]


def test_export_bytes_are_utf8_json_without_escapes(api):
    _, _, db = api
    userbot.users.touch(7, "Анна", "")
    raw = subject_export.to_bytes(subject_export.build(db, 7))
    assert "Анна" in raw.decode("utf-8") and "\\u04" not in raw.decode("utf-8") and json.loads(raw)["Telegram ID"] == 7


@pytest.fixture
def sent(desk, monkeypatch):
    client, app, tg = desk
    monkeypatch.setattr(settings, "admin_ids", {OWNER, PARTNER})
    monkeypatch.setattr(settings, "partner_ids", {PARTNER})
    userbot.users.touch(USER, "Анна", "anna")
    files = []

    async def send_document(chat_id, document, caption=None, **kwargs):
        files.append((chat_id, document.filename, document.data, caption))

    monkeypatch.setattr(app.bot, "send_document", send_document, raising=False)
    return client, files


@pytest.mark.asyncio
async def test_owners_of_both_levels_and_admins_get_the_file_in_their_chat_and_it_is_logged(sent):
    client, files = sent
    for actor in (OWNER, PARTNER, HELPER):
        status, data = await call(client, "POST", PATH.format(USER), actor, {})
        assert (status, data) == (200, {"result": "Файл отправлен в личку"})
    assert [f[0] for f in files] == [OWNER, PARTNER, HELPER]
    chat, name, raw, caption = files[0]
    assert name.startswith(f"data-{USER}-") and name.endswith(".json") and "ID 1" in caption
    assert json.loads(raw)["Telegram ID"] == USER
    entry = rows("admin")[0]
    assert entry["action"] == "Выгрузка данных человека" and entry["actor"] == HELPER and entry["target"] == str(USER)
    assert entry["details"]["result"] == "Файл отправлен в личку"


@pytest.mark.asyncio
async def test_regular_user_and_unknown_person_get_nothing(sent):
    client, files = sent
    assert (await call(client, "POST", PATH.format(USER), OTHER, {}))[0] == 403
    assert (await call(client, "POST", PATH.format(123456), OWNER, {}))[0] == 404
    assert files == []


@pytest.mark.asyncio
async def test_only_the_main_owner_exports_admins_and_owners(sent):
    client, files = sent
    for uid in (PARTNER, HELPER):
        userbot.users.touch(uid, "Имя", "")
    assert (await call(client, "POST", PATH.format(PARTNER), HELPER, {}))[0] == 403
    assert (await call(client, "POST", PATH.format(HELPER), PARTNER, {}))[0] == 403
    assert (await call(client, "POST", PATH.format(HELPER), OWNER, {}))[0] == 200
    assert [f[0] for f in files] == [OWNER]


def test_export_keeps_other_people_ids_and_ips_out(api):
    _, _, db = api
    from bot import audit
    db.executescript(audit.SCHEMA)
    userbot.users.touch(7, "Имя", "anna")
    db.execute("INSERT INTO audit_log(at, kind, actor, role, action, target, details, ip) VALUES('a','admin',99,'owner','Блок','7','{}','9.9.9.9')")
    db.execute("INSERT INTO audit_log(at, kind, actor, role, action, target, details, ip) VALUES('a','admin',7,'admin','Выдал','8','{}','1.1.1.1')")
    if "referrals" in forget.tables(db):
        db.execute("INSERT INTO referrals VALUES(555, 7, 'a', 0)")
    data = subject_export.build(db, 7, finance=True)["Данные"]
    text = json.dumps(data, ensure_ascii=False)
    assert "9.9.9.9" not in text and "Выдал" not in text and "555" not in text
    assert [e["действие"] for e in data[subject_export.AUDIT]] == ["Блок"]
