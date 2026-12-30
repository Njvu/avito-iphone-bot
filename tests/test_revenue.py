import sqlite3
from datetime import datetime, timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook

from bot import revenue, userbot
from bot.billing import Billing
from bot.config import settings
from test_webapp import api, head  # noqa: F401

NOW = datetime(2026, 11, 20, 12, 0)


def row(paid_at, amount, full=None, promo="", percent=0, fee="", tax="", currency="RUB", plan="month", uid=1):
    return {"paid_at": paid_at, "user_id": uid, "plan": plan, "promo": promo, "amount": amount, "currency": currency,
            "full_amount": full, "percent": percent, "seller": "ИП Тест", "fee_pct": fee, "tax_pct": tax, "charge_id": "c",
            "provider_charge_id": "p"}


def test_money_is_counted_in_kopecks_with_rates_of_the_payment_day():
    rows = [row("2026-11-20T10:00:00", 99900, 124900, "START", 20, "3.9", "6"),
            row("2026-11-19T10:00:00", 54900),
            row("2026-10-05T10:00:00", 54900, fee="3", tax="4"),
            row("2026-11-20T11:00:00", 500, currency="XTR")]
    data = revenue.summary(rows, [(2, 1, "2026-11-01T10:00:00", 1), (3, 1, "2026-11-02T10:00:00", 0)], "4", "6", NOW, {1: {"name": "Аня"}}, 6)
    today = data["totals"]["today"]
    assert today == {"count": 1, "gross": 999.0, "discount": 250.0, "fee": 38.96, "tax": 59.94, "net": 900.1}
    month = data["totals"]["month"]
    assert month["count"] == 2 and month["gross"] == 1548.0 and month["fee"] == round(38.96 + 21.96, 2)
    assert data["totals"]["all"]["count"] == 3 and data["other_currency"] == 1 and data["estimated"] is True
    october = next(m for m in data["months"] if m["month"] == "2026-10")
    assert october["title"] == "октябрь 2026" and october["fee"] == 16.47 and october["tax"] == 21.96
    assert len(data["days"]) == 30 and data["days"][-1]["day"] == "2026-11-20" and data["days"][-1]["gross"] == 999.0
    assert data["promos"] == [{"code": "START", "count": 1, "gross": 999.0, "discount": 250.0, "fee": 38.96, "tax": 59.94, "net": 900.1}]
    assert data["referrals"] == {"invited": 2, "rewarded": 1, "bonus_days": 6}
    assert data["recent"][0]["name"] == "Аня" and data["recent"][0]["percent"] == 20


def test_rates_are_validated():
    assert revenue.parse_rate("3,9") == revenue.Decimal("3.9") and revenue.parse_rate("") is None
    for bad in ("abc", "31", "-1", "nan", "inf"):
        assert revenue.parse_rate(bad) is None


def test_payment_remembers_price_discount_seller_and_rates():
    db = sqlite3.connect(":memory:")
    b = Billing(db)
    b.set_setting("seller", "ИП Петров")
    b.set_setting("fee_pct", "3.9")
    b.pay("ch", "p", 1, "month", 79900, "RUB", NOW, promo="start ", full_amount=99900, percent=20)
    saved = b.revenue_rows()[0]
    assert (saved["full_amount"], saved["percent"], saved["seller"], saved["fee_pct"], saved["tax_pct"], saved["promo"]) == \
        (99900, 20, "ИП Петров", "3.9", "", "START")


def test_workbook_has_filters_dates_money_and_no_formulas():
    rows = [row("2026-11-20T10:00:00", 99900, 124900, "START", 20, "3.9", "6"), row("2026-11-19T10:00:00", 54900, uid=2)]
    data = revenue.workbook(rows, [(2, 1, "2026-11-01T10:00:00", 1)], "", "", NOW, {1: {"name": "=1+1", "username": "anya"}}, "ИП Тест")
    book = load_workbook(BytesIO(data))
    assert book.sheetnames == ["Платежи", "По дням", "По месяцам", "По срокам", "Промокоды", "Приведи друга"]
    for sheet in book:
        assert sheet.freeze_panes == "A2" and sheet.auto_filter.ref
        assert not any(cell.data_type == "f" for line in sheet.iter_rows() for cell in line)
    payments = book["Платежи"]
    latest = [cell.value for cell in payments[3]]
    assert isinstance(latest[0], datetime) and latest[2] == "=1+1" and latest[3] == "@anya" and latest[9] == 999.0
    assert payments["J3"].number_format == revenue.MONEY_FORMAT and payments["A3"].number_format == revenue.DATE_FORMAT


@pytest.mark.asyncio
async def test_revenue_section_is_owner_only_and_validates_rates(api, monkeypatch):
    client, app, _ = api
    await client.get("/api/me", headers=head(99))
    monkeypatch.setattr(settings, "admin_ids", {7})
    assert (await client.get("/api/admin/revenue/summary", headers=head(99))).status == 403
    monkeypatch.setattr(settings, "admin_ids", {99})
    h = head(99)
    view = await (await client.get("/api/admin/revenue/summary", headers=h)).json()
    assert view["totals"]["all"]["count"] == 0 and view["settings"] == {"fee_pct": "", "tax_pct": "", "seller": ""}
    for bad in ({"fee_pct": "abc"}, {"fee_pct": 31}, {"tax_pct": "1.234"}, {"tax_pct": True}, {"seller": 5}, {}):
        assert (await client.post("/api/admin/revenue/settings", headers=h, json=bad)).status == 400, bad
    saved = await (await client.post("/api/admin/revenue/settings", headers=h,
                                     json={"fee_pct": "3,90", "tax_pct": 6, "seller": "  ИП   Петров  "})).json()
    assert saved["settings"] == {"fee_pct": "3.9", "tax_pct": "6", "seller": "ИП Петров"}
    userbot.billing.pay("c1", "p1", 1, "week", 54900, "RUB", datetime.now() - timedelta(minutes=1))
    view = await (await client.get("/api/admin/revenue/summary", headers=h)).json()
    assert view["totals"]["today"]["gross"] == 549.0 and view["totals"]["today"]["net"] == 494.65
    assert (await client.post("/api/admin/revenue/export", headers=h, json={})).status == 200
    assert app.bot.documents[-1][0] == 99 and app.bot.documents[-1][1].startswith("revenue-")
