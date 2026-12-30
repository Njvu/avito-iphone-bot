import asyncio
import sqlite3
from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from bot import audit, control, features, partners, rights, userbase, userbot
from bot.billing import Billing
from bot.config import settings
from bot.partners import Partners
from test_adminapi import ops, visit  # noqa: F401
from test_userbot import Message
from test_webapp import api, head  # noqa: F401

MAIN, PARTNER, ADMIN = 99, 98, 97


@pytest.fixture(autouse=True)
def owners(monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {MAIN, PARTNER})
    monkeypatch.setattr(settings, "partner_ids", {PARTNER})


@pytest.fixture
def book():
    db = sqlite3.connect(":memory:")
    billing = Billing(db)
    yield billing, Partners(billing)
    db.close()


def pay(billing, at: str, rub: int, charge: str, uid: int = 1):
    billing.pay(charge, f"p{charge}", uid, "month", rub * 100, "RUB", datetime.fromisoformat(at))


def staff(monkeypatch):
    monkeypatch.setattr(userbot, "admins", lambda: {MAIN, PARTNER, ADMIN})


def test_levels_rights_and_the_default_second_owner(monkeypatch):
    assert (rights.level(MAIN), rights.level(PARTNER), rights.level(ADMIN), rights.level(None)) == ("main", "partner", None, None)
    assert rights.finance(MAIN) and not rights.finance(PARTNER) and not rights.finance(ADMIN)
    assert rights.can(MAIN, rights.PARTNERS) and not rights.can(PARTNER, rights.PARTNERS)
    assert rights.can(PARTNER, rights.OWN_INCOME) and not rights.can(MAIN, rights.OWN_INCOME)
    assert rights.main_owners() == [MAIN] and rights.partners() == [PARTNER]
    monkeypatch.setattr(settings, "partner_ids", {PARTNER, 12345})
    assert rights.partners() == [PARTNER] and rights.level(12345) is None
    monkeypatch.delenv("PARTNER_IDS", raising=False)
    assert type(settings)().partner_ids == {1000000002}
    monkeypatch.setenv("PARTNER_IDS", "")
    assert type(settings)().partner_ids == {1000000002}
    assert control.is_owner(PARTNER) and control.is_owner(MAIN)


def test_corrections_compound_in_the_order_they_were_added():
    entries = [{"id": 1, "kind": partners.PERCENT, "amount": -3000}, {"id": 2, "kind": partners.AMOUNT, "amount": -50000},
               {"id": 3, "kind": partners.PERCENT, "amount": 1000}]
    total, steps = partners.adjusted(1000000, entries)
    assert [(s["before"], s["after"]) for s in steps] == [(1000000, 700000), (700000, 650000), (650000, 715000)] and total == 715000
    assert partners.adjusted(10000, [{"id": 1, "kind": partners.AMOUNT, "amount": -50000}])[0] == 0
    assert partners.adjusted(333, [{"id": 1, "kind": partners.PERCENT, "amount": -5000}])[0] == 166


def test_income_is_the_net_bot_income_with_month_corrections_only(book):
    billing, p = book
    billing.set_setting("fee_pct", "10")
    billing.set_setting("tax_pct", "6")
    pay(billing, "2026-10-10T12:00:00", 1000, "a")
    pay(billing, "2026-11-02T12:00:00", 500, "b")
    pay(billing, "2026-11-03T12:00:00", 500, "c")
    p.add_entry(PARTNER, partners.PERCENT, "2026-10", -1000, "", MAIN, datetime(2026, 11, 1))
    p.add_entry(PARTNER, partners.AMOUNT, "2026-11", -10000, "", MAIN, datetime(2026, 11, 3))
    ledger = p.ledger(PARTNER, datetime(2026, 11, 5, 15, 30), datetime(2026, 11, 5, 15))
    months = {m["month"]: m for m in ledger["months"]}
    assert months["2026-10"]["net"] == 84000 and months["2026-10"]["total"] == 75600
    assert months["2026-11"]["net"] == 84000 and months["2026-11"]["total"] == 74000 and months["2026-11"]["current"]
    assert [s["after"] for s in months["2026-11"]["steps"]] == [74000]
    p.void_entry(PARTNER, p.entries(PARTNER)[1]["id"], MAIN, datetime(2026, 11, 5))
    assert {m["month"]: m["total"] for m in p.ledger(PARTNER, datetime(2026, 11, 5), datetime(2026, 11, 5))["months"]}["2026-11"] == 84000
    assert len(p.entries(PARTNER)) == 2 and [row["action"] for row in p.history(PARTNER)] == ["void", "entry", "entry"]


def test_second_owner_page_spreads_the_month_over_days_and_hides_corrections(book):
    billing, p = book
    pay(billing, "2026-10-10T12:00:00", 1000, "a")
    pay(billing, "2026-11-02T12:00:00", 300, "b")
    pay(billing, "2026-11-03T12:00:00", 100, "c")
    pay(billing, "2026-11-05T09:00:00", 999, "today")
    p.add_entry(PARTNER, partners.PERCENT, "2026-11", -2500, "секрет", MAIN, datetime(2026, 11, 4))
    view = p.income(PARTNER, datetime(2026, 11, 5, 18))
    assert set(view) == {"title", "month", "month_title", "amount", "as_of", "days"}
    assert view["title"] == "Доход за месяц" and view["amount"] == 300.0 and view["as_of"] == "2026-11-04"
    assert view["days"] == [{"day": "2026-11-01", "amount": 0.0}, {"day": "2026-11-02", "amount": 225.0},
                            {"day": "2026-11-03", "amount": 75.0}, {"day": "2026-11-04", "amount": 0.0}]
    text = str(view)
    assert not any(word in text for word in ("секрет", "percent", "steps", "net", "gross", "-25", "kind"))
    assert p.income(PARTNER, datetime(2026, 11, 6, 1))["amount"] == 1049.25
    assert sum(day["amount"] for day in p.income(PARTNER, datetime(2026, 11, 6, 1))["days"]) == 1049.25


def test_a_plus_on_an_empty_month_is_spread_evenly():
    assert partners.spread({}, ["a", "b", "c"], 0, 1000) == [("a", 333), ("b", 333), ("c", 334)]
    assert partners.spread({"a": 1, "b": 2}, ["a", "b"], 3, 10) == [("a", 3), ("b", 7)]
    assert partners.spread({}, [], 0, 500) == []


@pytest.mark.asyncio
async def test_main_owner_corrects_any_month_silently_and_sees_hourly_numbers(api, ops, monkeypatch):
    client, app, _ = api
    staff(monkeypatch)
    sent = []

    async def send_message(uid, text, **kwargs):
        sent.append(uid)
    app.bot.send_message = send_message
    await visit(client, MAIN)
    h, url = head(MAIN), "/api/admin/partner"
    now = datetime.now()
    month = partners.month_of(now)
    userbot.billing.pay("p1", "x1", 2, "month", 100000, "RUB", now.replace(minute=0, second=0, microsecond=0) - timedelta(minutes=1))
    userbot.billing.pay("p2", "x2", 2, "month", 50000, "RUB", now.replace(minute=0, second=0, microsecond=0) + timedelta(seconds=1))
    view = await (await client.get(f"{url}/view", headers=h)).json()
    current = view["months"][0]
    assert view["partner"] == PARTNER and current["month"] == month and current["net"] == 1000.0 and current["total"] == 1000.0
    assert view["updated"].endswith(":00") and view["layout"]["hidden"] == []
    for bad in ({"kind": "x", "value": 5}, {"kind": ["amount"], "value": 5}, {"kind": "amount", "value": 0},
                {"kind": "amount", "value": "1,234"}, {"kind": "percent", "value": "-101"}, {"kind": "percent", "value": "1001"},
                {"kind": "amount", "value": True}, {"kind": "amount", "value": 5, "month": "2999-01"},
                {"kind": "amount", "value": 5, "month": partners.shift(month, -37)}, {"kind": "amount", "value": 5, "note": 7}):
        assert (await client.post(f"{url}/entry", headers=h, json=bad)).status == 400, bad
    view = await (await client.post(f"{url}/entry", headers=h, json={"kind": "percent", "value": "-30", "note": " только  мне "})).json()
    view = await (await client.post(f"{url}/entry", headers=h, json={"kind": "amount", "value": "−100,50"})).json()
    current = view["months"][0]
    assert current["total"] == 599.5 and [(s["kind"], s["value"], s["after"]) for s in current["steps"]] == [
        ("percent", -30.0, 700.0), ("amount", -100.5, 599.5)]
    assert view["entries"][1]["note"] == "только мне"
    past = partners.shift(month, -2)
    view = await (await client.post(f"{url}/entry", headers=h, json={"kind": "amount", "value": "+250", "month": past})).json()
    assert {m["month"]: m["total"] for m in view["months"]}[past] == 250.0
    entry = view["entries"][0]["id"]
    view = await (await client.post(f"{url}/entry/void", headers=h, json={"entry": entry})).json()
    assert past not in {m["month"] for m in view["months"]} and view["log"][0]["action"] == "void"
    assert (await client.post(f"{url}/entry/void", headers=h, json={"entry": entry})).status == 400
    assert view["preview"]["amount"] in (0.0, 599.5) and not sent


@pytest.mark.asyncio
async def test_hidden_parts_vanish_for_the_second_owner_without_a_word(api, ops, monkeypatch):
    client, _, _ = api
    staff(monkeypatch)
    for uid in (MAIN, PARTNER):
        await visit(client, uid)
    h, url = head(MAIN), "/api/admin/partner"
    before = await (await client.get("/api/me", headers=head(PARTNER))).json()
    assert before["layout"] == {"tabs": list(features.TABS), "admin": list(features.ADMIN)}
    assert "layout" not in await (await client.get("/api/me", headers=head(MAIN))).json()
    assert (await client.post(f"{url}/layout", headers=h, json={"hidden": ["nope"]})).status == 400
    assert (await client.post(f"{url}/layout", headers=h, json={"hidden": "people"})).status == 400
    hide = ["people", "stock", "ops", "export", "pause", "searches"]
    view = await (await client.post(f"{url}/layout", headers=h, json={"hidden": hide})).json()
    assert view["layout"]["hidden"] == ["searches", "stock", "people", "export", "pause", "ops"]
    me = await (await client.get("/api/me", headers=head(PARTNER))).json()
    assert "stock" not in me["layout"]["tabs"] and "people" not in me["layout"]["admin"] and "income" not in str(me["layout"])
    for method, path in (("get", "/api/stock"), ("get", "/api/deals"), ("get", "/api/searches"), ("get", "/api/admin/people"),
                         ("get", "/api/admin/people/2"), ("post", "/api/admin/export"), ("post", "/api/admin/pause"),
                         ("get", "/api/admin/ops/status")):
        response = await getattr(client, method)(path, headers=head(PARTNER), json={"paused": True})
        answer = await response.json()
        assert response.status == 404 and answer == {"error": "Не найдено"}, path
    overview = await (await client.get("/api/admin/overview", headers=head(PARTNER))).json()
    assert "users" not in overview and overview["income"]["title"] == "Доход за месяц"
    assert (await client.get("/api/admin/income/view", headers=head(PARTNER))).status == 200
    assert (await client.get("/api/market?model=15%20Pro", headers=head(PARTNER))).status != 404
    assert (await client.get("/api/admin/overview", headers=head(MAIN))).status == 200
    assert (await client.get("/api/stock", headers=head(MAIN))).status == 200
    assert features.closed_command(PARTNER, "users") and features.closed_command(PARTNER, "restart") and not features.closed_command(PARTNER, "say")
    assert features.closed_callback(PARTNER, "ua:5:g1") and features.closed_callback(PARTNER, "rs:yes") and not features.closed_callback(PARTNER, "mk:15 Pro")
    assert features.closed_callback(PARTNER, "st") and features.closed_callback(PARTNER, "cap:new") and not features.closed_callback(PARTNER, "stats")
    assert not features.closed_command(MAIN, "users") and not features.closed_callback(MAIN, "ua:5:g1")
    def chat(uid):
        return SimpleNamespace(from_user=SimpleNamespace(id=uid), sender_chat=None, chat=SimpleNamespace(type="private"), text="/users", caption=None)
    assert await control.from_admin(chat(PARTNER)) is False and await control.from_admin(chat(MAIN)) is True
    await client.post(f"{url}/layout", headers=h, json={"hidden": []})
    assert (await client.get("/api/stock", headers=head(PARTNER))).status == 200


@pytest.mark.asyncio
async def test_finance_api_is_main_owner_only(api, ops, monkeypatch):
    client, app, _ = api
    staff(monkeypatch)
    for uid in (MAIN, PARTNER, ADMIN):
        await visit(client, uid)
    monkeypatch.setattr(userbot, "payments_on", lambda: True)
    monkeypatch.setattr(userbot, "sandbox", lambda: True)
    main = await (await client.get("/api/me", headers=head(MAIN))).json()
    second = await (await client.get("/api/me", headers=head(PARTNER))).json()
    assert main["payments_on"] is True and second["payments_on"] is True
    assert main["test_payments"] is True and second["test_payments"] is True
    assert (main["owner"], main["finance"], main["partner"]) == (True, True, False)
    assert (second["owner"], second["finance"], second["partner"]) == (True, False, True)
    closed = (("get", "/api/admin/revenue/summary"), ("post", "/api/admin/revenue/settings"), ("post", "/api/admin/revenue/export"),
              ("get", "/api/admin/sales"), ("post", "/api/admin/sales"), ("post", "/api/admin/promos"), ("post", "/api/admin/payment"),
              ("delete", "/api/admin/promos/START"), ("get", "/api/admin/audit/list"), ("post", "/api/admin/ops/logfile"),
              ("get", "/api/admin/people?promo=START"), ("get", "/api/admin/partner/view"), ("post", "/api/admin/partner/entry"),
              ("post", "/api/admin/partner/entry/void"), ("post", "/api/admin/partner/layout"), ("post", "/api/admin/yookassa"))
    for uid in (PARTNER, ADMIN):
        for method, path in closed:
            response = await getattr(client, method)(path, headers=head(uid), json={"open": True, "fee_pct": "5", "token": "1:TEST:abcd"})
            assert response.status == 403, (uid, path)
    for method, path in closed[:3] + closed[11:12]:
        assert (await getattr(client, method)(path, headers=head(MAIN), json={})).status in (200, 400), path
    assert not app.bot.documents[1:] and userbot.billing.setting("fee_pct") is None
    assert (await client.get("/api/admin/income/view", headers=head(MAIN))).status == 403
    assert (await client.get("/api/admin/income/view", headers=head(ADMIN))).status == 403
    assert (await client.get("/api/admin/income/view")).status == 401
    page = await (await client.get("/api/admin/income/view", headers=head(PARTNER))).json()
    assert page == {"title": "Доход за месяц", "month": partners.month_of(datetime.now()), "month_title": page["month_title"],
                    "amount": 0.0, "as_of": page["as_of"], "days": page["days"]}
    assert (await client.post("/api/admin/people/2/forget", headers=head(ADMIN), json={})).status == 403
    assert userbot.users.get(2) is not None
    assert (await client.post("/api/admin/people/2/forget", headers=head(PARTNER), json={})).status == 200
    assert userbot.users.get(2) is None


@pytest.mark.asyncio
async def test_second_owner_sees_no_money_in_overview_people_and_cards(api, ops, monkeypatch):
    client, _, _ = api
    staff(monkeypatch)
    for uid in (MAIN, PARTNER, 2):
        await visit(client, uid)
    userbot.billing.pay("c1", "p1", 2, "week", 25000, "RUB", datetime.now())
    main = await (await client.get("/api/admin/overview", headers=head(MAIN))).json()
    second = await (await client.get("/api/admin/overview", headers=head(PARTNER))).json()
    assert main["money"]["total"] == 250 and "money" not in second and second["owner"] is True
    paused = await (await client.post("/api/admin/pause", headers=head(PARTNER), json={"paused": False})).json()
    assert "money" not in paused
    card = await (await client.get("/api/admin/people/2", headers=head(PARTNER))).json()
    assert not {"payments", "paid_rub", "trial_used", "grant_left"} & set(card) and card["sub_active"] is True
    full = await (await client.get("/api/admin/people/2", headers=head(MAIN))).json()
    assert full["payments"] == 1 and full["paid_rub"] == 250
    done = await (await client.post("/api/admin/people/2", headers=head(PARTNER), json={"action": "open30"})).json()
    assert "payments" not in done["person"] and done["person"]["role"] == "tester"


@pytest.mark.asyncio
async def test_admin_screen_shows_the_second_owner_only_his_own_income(api, ops, monkeypatch):
    client, _, _ = api
    staff(monkeypatch)
    for uid in (MAIN, PARTNER, ADMIN):
        await visit(client, uid)
    second = await (await client.get("/api/admin/overview", headers=head(PARTNER))).json()
    assert set(second["income"]) == {"title", "month", "month_title", "amount", "as_of"} and second["income"]["title"] == "Доход за месяц"
    assert "income" not in await (await client.get("/api/admin/overview", headers=head(MAIN))).json()
    assert "income" not in await (await client.get("/api/admin/overview", headers=head(ADMIN))).json()
    paused = await (await client.post("/api/admin/pause", headers=head(PARTNER), json={"paused": False})).json()
    assert paused["income"]["amount"] == 0.0 and "money" not in paused


@pytest.mark.asyncio
async def test_status_and_search_sections_are_for_owners_only(api, ops, monkeypatch):
    from bot import admin_ops, admin_search
    client, _, _ = api
    staff(monkeypatch)
    await visit(client, ADMIN)
    for method, path, _ in admin_ops.ROUTES + admin_search.ROUTES:
        response = await client.request(method, path, headers=head(ADMIN), json={})
        assert response.status == 403 and "владельц" in (await response.json())["error"], path


@pytest.mark.asyncio
@pytest.mark.asyncio
def test_users_export_for_the_second_owner_has_no_payments(monkeypatch):
    db = sqlite3.connect(":memory:")
    from bot.users import Users
    users = Users(db)
    userbot.setup(users, lambda: {MAIN, PARTNER})
    try:
        users.touch(5, "Аня", "anya")
        userbot.billing.add_promo("START", 20)
        userbot.billing.pay("c1", "p1", 5, "week", 25000, "RUB", datetime.now(), promo="START")
        full = load_workbook(BytesIO(userbase.export_bytes(True)))
        lite = load_workbook(BytesIO(userbase.export_bytes(False)))
        assert "Платежи" in full.sheetnames and "Промокоды" in [c.value for c in full["Пользователи"][1]]
        assert lite.sheetnames == ["Пользователи"]
        headers = [c.value for c in lite["Пользователи"][1]]
        assert "Промокоды" not in headers and "Пригласил (ID)" not in headers
        cells = " ".join(str(c.value) for row in lite["Пользователи"].iter_rows() for c in row)
        assert "START" not in cells and "Аня" in cells
    finally:
        userbot.users = None
        userbot.admins = lambda: set()
        db.close()


@pytest.mark.asyncio
async def test_excel_from_the_app_follows_the_owner_level(api, ops, monkeypatch):
    client, app, _ = api
    staff(monkeypatch)
    calls = []
    monkeypatch.setattr(userbase, "export_bytes", lambda full=True: calls.append(full) or b"x")
    for uid in (MAIN, PARTNER):
        await visit(client, uid)
        assert (await client.post("/api/admin/export", headers=head(uid), json={})).status == 200
    assert calls == [True, False] and [d[0] for d in app.bot.documents] == [MAIN, PARTNER]
    assert (await client.post("/api/admin/export", headers=head(ADMIN), json={})).status == 403


def chat(uid: int, text: str = "/x") -> Message:
    return Message(uid, text)


def test_money_commands_logs_and_cards_in_chat_follow_the_owner_level(monkeypatch, tmp_path):
    db = sqlite3.connect(":memory:")
    from bot.users import Users
    users = Users(db)
    userbot.setup(users, lambda: {MAIN, PARTNER})
    try:
        users.touch(5, "Аня", "anya")
        userbot.billing.pay("c1", "p1", 5, "week", 25000, "RUB", datetime.now())
        m = chat(PARTNER)
        for command, args in ((userbot.cmd_set_price, "day 150"), (userbot.cmd_set_trial, "24"), (userbot.cmd_sales, "on"),
                              (userbot.cmd_promo_add, "START 20"), (userbot.cmd_promo_off, "START")):
            asyncio.run(command(m, SimpleNamespace(args=args)))
        asyncio.run(userbot.cmd_tariffs(m))
        asyncio.run(userbot.cmd_promos(m))
        assert userbot.billing.price("day") == 49 and not userbot.billing.sales_open() and userbot.billing.promos() == []
        assert len(m.answers) == 7 and all(rights.MAIN_ONLY in text for text, _ in m.answers)
        main = chat(MAIN)
        asyncio.run(userbot.cmd_tariffs(main))
        assert rights.MAIN_ONLY not in main.answers[0][0]
        assert "Платежей" in userbase.card_view(5, MAIN)[0] and "Платежей" not in userbase.card_view(5, PARTNER)[0]
        assert "Своё число дней доступа" in userbase.card_view(5, PARTNER)[0]
        log = tmp_path / "bot.log"
        log.write_text("2026-11-14 10:00:00,000 INFO bot.owner: Оплата: 5\n2026-11-14 10:00:01,000 INFO bot.admin_partner: доход\n"
                       "2026-11-14 10:00:02,000 INFO bot.monitor: поиск\n", encoding="utf-8")
        monkeypatch.setattr(control, "LOG", log)
        lines = control.tail_lines(10, owner=rights.finance(PARTNER))
        assert lines == ["2026-11-14 10:00:02,000 INFO bot.monitor: поиск"]
        assert len(control.tail_lines(10, owner=rights.finance(MAIN))) == 3
        files = chat(PARTNER)
        files.answer_document = lambda *a, **kw: pytest.fail("лог ушёл второму владельцу")
        asyncio.run(control.cmd_logfile(files))
        assert rights.MAIN_ONLY in files.answers[0][0]
        helps = {uid: chat(uid) for uid in (MAIN, PARTNER)}
        for uid, message in helps.items():
            asyncio.run(control.cmd_debug(message))
        assert "/logfile" in helps[MAIN].answers[0][0] and "/logfile" not in helps[PARTNER].answers[0][0]
        assert "/restart" in helps[PARTNER].answers[0][0] and control.debug_help(True) == helps[MAIN].answers[0][0]
    finally:
        userbot.users = None
        userbot.admins = lambda: set()
        db.close()


def test_test_key_payments_are_open_to_everyone(monkeypatch):
    db = sqlite3.connect(":memory:")
    from bot.users import Users
    users = Users(db)
    userbot.setup(users, lambda: {MAIN, PARTNER})
    try:
        for uid in (MAIN, PARTNER):
            users.touch(uid, "", "")
        monkeypatch.setattr(userbot, "payment_token", lambda: "123:TEST:abcd")
        monkeypatch.setattr(settings, "payment_currency", "RUB")
        assert userbot.sandbox()
        assert userbot.checkout_error(PARTNER, "sub:month:search:", 44900, "RUB") == userbot.SANDBOX_CLOSED
        assert userbot.checkout_error(MAIN, "sub:month:search:", 44900, "RUB") == userbot.SANDBOX_CLOSED
        assert userbot.checkout_error(PARTNER, "sub:month:search::test", 44900, "RUB") != userbot.SANDBOX_CLOSED
        assert userbot.checkout_error(MAIN, "sub:month:search::test", 44900, "RUB") != userbot.SANDBOX_CLOSED
    finally:
        userbot.users = None
        userbot.admins = lambda: set()
        db.close()


@pytest.mark.asyncio
async def test_second_owner_gets_a_test_invoice_in_the_app(api, ops, monkeypatch):
    client, _, _ = api
    staff(monkeypatch)
    monkeypatch.setattr(userbot, "payments_on", lambda: True)
    monkeypatch.setattr(userbot, "sandbox", lambda: True)
    await visit(client, PARTNER)
    response = await client.post("/api/invoice", headers=head(PARTNER), json={"plan": "month", "offer": True})
    assert "недоступна" not in ((await response.json()).get("error") or "")


@pytest.mark.asyncio
async def test_odd_owner_and_correction_ids_are_clean_refusals(api, ops, monkeypatch):
    client, _, _ = api
    staff(monkeypatch)
    await visit(client, MAIN)
    h, url = head(MAIN), "/api/admin/partner"
    for raw in ('{"id": Infinity}', '{"id": 98.9}', '{"id": "98a"}', '{"id": [98]}', '{"id": "' + "9" * 30 + '"}'):
        response = await client.post(f"{url}/layout", headers={**h, "Content-Type": "application/json"}, data=raw)
        assert response.status == 400, raw
    assert (await client.post(f"{url}/layout", headers=h, json={"id": str(PARTNER), "hidden": []})).status == 200
    for entry in (2 ** 63, 0, -1, 1.5, "1"):
        assert (await client.post(f"{url}/entry/void", headers=h, json={"entry": entry})).status == 400, entry


def test_payment_and_security_notices_go_to_the_main_owner_only(monkeypatch):
    sent = []

    class Bot:
        async def send_message(self, uid, text, **kwargs):
            sent.append(uid)

    asyncio.run(userbot.notify_owners(Bot(), "💰 Оплата"))
    assert sent == [MAIN]
    sent.clear()
    monkeypatch.setattr(audit, "record", lambda *a, **kw: None)
    asyncio.run(audit.deliver(Bot(), [("ip", "1.2.3.4")], "🚨 тревога"))
    assert sent == [MAIN]
