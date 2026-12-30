import json
from datetime import datetime, timedelta

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import CreateInvoiceLink

from bot import audit, userbot
from bot.config import settings
from test_support import ADMIN, GUEST, HELPER, OTHER, OWNER, USER, call, desk, rows  # noqa: F401
from test_webapp import api  # noqa: F401

TOKEN = "123456789:TEST:abcdEFGH1234"


@pytest.mark.asyncio
async def test_gift_promo_gives_days_once_per_person_and_opens_access_for_a_guest(desk):
    client, _, _ = desk
    b = userbot.billing
    b.add_promo("GIFT7", 0, 2, None, 7)
    b.add_promo("SALE", 20)
    assert b.promo_percent("GIFT7", GUEST, datetime.now()) is None and b.promo_percent("SALE", GUEST, datetime.now()) == 20
    assert not userbot.has_access(GUEST)
    status, data = await call(client, "POST", "/api/promo/redeem", GUEST, {"code": " gift7 "})
    assert status == 200 and "подписка до" in data["result"] and data["me"]["access"] is True
    ends = b.get(GUEST).ends_at
    assert 6 <= (ends - datetime.now()).days <= 7 and userbot.has_access(GUEST)
    status, data = await call(client, "POST", "/api/promo/redeem", GUEST, {"code": "GIFT7"})
    assert status == 400 and b.get(GUEST).ends_at == ends
    assert (await call(client, "POST", "/api/promo/redeem", USER, {"code": "GIFT7"}))[0] == 200
    status, data = await call(client, "POST", "/api/promo/redeem", OTHER, {"code": "GIFT7"})
    assert status == 400 and b.get(OTHER) is None
    status, data = await call(client, "POST", "/api/promo/redeem", OTHER, {"code": "SALE"})
    assert status == 400 and "при оплате" in data["error"]
    assert (await call(client, "POST", "/api/promo/redeem", HELPER, {"code": "GIFT7"}))[0] == 400
    userbot.users.block(OTHER)
    assert (await call(client, "POST", "/api/promo/redeem", OTHER, {"code": "GIFT7"}))[0] == 403
    assert [p for p in b.promos() if p[0] == "GIFT7"][0][3] == 2


@pytest.mark.asyncio
async def test_expired_or_stopped_gift_promo_does_nothing_and_guessing_is_limited(desk):
    client, _, _ = desk
    b = userbot.billing
    b.add_promo("OLD", 0, 0, datetime.now() - timedelta(days=1), 5)
    b.add_promo("OFF", 0, 0, None, 5)
    b.stop_promo("OFF")
    for code in ("OLD", "OFF", "NOPE"):
        assert (await call(client, "POST", "/api/promo/redeem", GUEST, {"code": code}))[0] == 400
    assert b.get(GUEST) is None
    for _ in range(10):
        await call(client, "POST", "/api/promo/redeem", USER, {"code": "WRONG"})
    b.add_promo("LATE", 0, 0, None, 5)
    status, data = await call(client, "POST", "/api/promo/redeem", USER, {"code": "LATE"})
    assert status == 400 and "через час" in data["error"]


@pytest.mark.asyncio
async def test_owner_creates_gift_promo_in_the_app(desk):
    client, _, _ = desk
    body = {"code": "free55", "kind": "days", "gift_days": 5, "max_uses": 10, "days": 30}
    assert (await call(client, "POST", "/api/admin/promos", HELPER, body))[0] == 403
    status, data = await call(client, "POST", "/api/admin/promos", OWNER, {**body, "code": "free5"})
    assert status == 400 and data["error"] == "Код на дни подписки — минимум 6 символов"
    status, data = await call(client, "POST", "/api/admin/promos", OWNER, body)
    assert status == 200
    promo = next(p for p in data["promos"] if p["code"] == "FREE55")
    assert promo["days"] == 5 and promo["percent"] == 0 and promo["max_uses"] == 10 and promo["ends_at"]
    assert (await call(client, "POST", "/api/admin/promos", OWNER, {"code": "XXXXX1", "kind": "days", "gift_days": 0}))[0] == 400
    assert (await call(client, "POST", "/api/admin/promos", OWNER, {"code": "X2", "kind": "bonus", "percent": 5}))[0] == 400
    assert (await call(client, "POST", "/api/admin/promos", OWNER, {"code": "X3", "percent": 15}))[0] == 400
    assert (await call(client, "POST", "/api/admin/promos", OWNER, {"code": "SALE15", "percent": 15}))[0] == 200


@pytest.mark.asyncio
async def test_payment_token_is_checked_saved_masked_and_used_with_a_receipt(desk, monkeypatch):
    client, app, _ = desk
    monkeypatch.setattr(settings, "payment_token", "")
    monkeypatch.setattr(settings, "payment_currency", "RUB")
    links = []

    async def create_invoice_link(**kwargs):
        if kwargs["provider_token"].endswith("bad0"):
            raise TelegramBadRequest(CreateInvoiceLink(**kwargs), "PAYMENT_PROVIDER_INVALID")
        links.append(kwargs)
        return "https://t.me/$invoice"

    monkeypatch.setattr(app.bot, "create_invoice_link", create_invoice_link, raising=False)
    assert not userbot.payments_on()
    assert (await call(client, "POST", "/api/admin/payment", HELPER, {"token": TOKEN}))[0] == 403
    status, data = await call(client, "POST", "/api/admin/payment", OWNER, {"token": "not a token"})
    assert status == 400 and not userbot.payments_on()
    status, data = await call(client, "POST", "/api/admin/payment", OWNER, {"token": "123456789:LIVE:bad0"})
    assert status == 400 and "не принял" in data["error"] and not userbot.payments_on()
    status, data = await call(client, "POST", "/api/admin/payment", OWNER, {"token": TOKEN, "sno": "usn_income"})
    assert status == 200 and data["payment"] == {"token_set": True, "token_tail": "1234", "env": False, "on": True, "sno": "usn_income",
                                                 "sno_options": ["usn_income", "usn_income_outcome", "esn", "patent"]}
    assert links[-1]["provider_token"] == TOKEN and userbot.payment_token() == TOKEN and userbot.payments_on()
    sales = (await call(client, "GET", "/api/admin/sales", OWNER))[1]
    assert TOKEN not in json.dumps(sales, ensure_ascii=False)
    logged = [e for e in rows("admin") if e["action"] == "Ключ оплаты и чеки"]
    assert logged and all(TOKEN not in json.dumps(e, ensure_ascii=False) for e in rows(""))
    assert logged[0]["details"]["data"]["key_tail"] == "…1234"
    assert (await call(client, "POST", "/api/admin/payment", OWNER, {"sno": "vat"}))[0] == 400
    assert (await call(client, "POST", "/api/admin/payment", OWNER, {"sno": "osn"}))[0] == 400

    userbot.billing.set_price("month", 990)
    args = userbot.invoice_args(USER, "month", "")
    receipt = json.loads(args["provider_data"])
    assert args["provider_token"] == TOKEN and args["prices"][0].amount == 99000
    assert receipt["Receipt"] == {"sno": "usn_income", "items": [{"name": args["title"], "quantity": 1, "sum": 990,
                                                                  "payment_method": "full_payment", "payment_object": "service", "tax": "none"}]}
    assert json.loads(userbot.invoice_args(USER, "month", "")["provider_data"])["InvoiceId"] == receipt["InvoiceId"] + 1
    await call(client, "POST", "/api/admin/payment", OWNER, {"sno": ""})
    assert "provider_data" not in userbot.invoice_args(USER, "month", "")
    status, data = await call(client, "POST", "/api/admin/payment", OWNER, {"remove": True})
    assert status == 200 and not userbot.payments_on() and data["payment"]["token_set"] is False


@pytest.mark.asyncio
async def test_only_owners_delete_support_tickets(desk):
    client, _, tg = desk
    assert (await call(client, "POST", "/api/support", USER, {"text": "Помогите"}))[0] == 200
    number = userbot.tickets.mine(USER, 5)[0]["id"]
    assert (await call(client, "DELETE", f"{ADMIN}/{number}", HELPER))[0] == 403
    assert userbot.tickets.ticket(number) is not None
    status, data = await call(client, "DELETE", f"{ADMIN}/{number}", OWNER)
    assert status == 200 and data["result"] == "Обращение удалено"
    assert userbot.tickets.ticket(number) is None and userbot.tickets.messages(number) == []
    assert (await call(client, "DELETE", f"{ADMIN}/{number}", OWNER))[0] == 404
    assert any(e["action"] == "Удалить обращение" and e["actor"] == OWNER for e in audit.entries("admin", limit=20)[0])


@pytest.mark.asyncio
async def test_invite_bonus_is_three_days(desk):
    client, _, _ = desk
    me = (await call(client, "GET", "/api/me", USER))[1]
    assert me["referral"]["days"] == 3 and me["referral"]["link"].endswith(f"ref_{USER}")
