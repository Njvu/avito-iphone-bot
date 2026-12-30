import asyncio
import base64
import json
import logging
import uuid
from datetime import datetime, timedelta

import httpx
import pytest

from bot import audit, forget, userbot, yookassa
from bot.config import settings
from test_refunds_erasures import ask, covers, paid  # noqa: F401
from test_support import ADMIN, GUEST, HELPER, OTHER, OWNER, call, desk, rows  # noqa: F401
from test_webapp import api  # noqa: F401

SHOP = "123456"
LIVE = "live_" + "L1veSecretKeyAbcdEfgh" + "9876"
TEST = "test_" + "T3stSecretKeyAbcdEfgh" + "4321"
YOOKASSA_IP = "185.71.76.5"


class Kassa:
    def __init__(self):
        self.payments, self.refunds, self.calls = {}, {}, []
        self.test, self.down, self.account, self.no_sbp = False, False, SHOP, False
        self.keys = {LIVE, TEST}
        self.refund_keys, self.refuse_refunds, self.lose_answer = {}, False, False

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, request.headers.get("Idempotence-Key"), body))
        if self.down:
            raise httpx.ConnectError("down")
        shop, _, key = base64.b64decode(request.headers["Authorization"].removeprefix("Basic ")).decode().partition(":")
        if shop != SHOP or key not in self.keys:
            return httpx.Response(401, json={"type": "error", "code": "invalid_credentials", "description": "Bad key"})
        path = request.url.path.removeprefix("/v3")
        if path == "/me":
            return httpx.Response(200, json={"account_id": self.account, "test": self.test, "status": "enabled"})
        if request.method == "POST" and path == "/payments":
            kind = (body.get("payment_method_data") or {}).get("type", "")
            if kind == "sbp" and self.no_sbp:
                return httpx.Response(400, json={"type": "error", "code": "invalid_request", "description": "Payment method is not available"})
            pid = str(uuid.uuid4())
            self.payments[pid] = {"id": pid, "status": "pending", "paid": False, "amount": body["amount"], "metadata": body["metadata"],
                                  "description": body["description"], "test": self.test, "payment_method": {"type": kind or "bank_card"},
                                  "confirmation": {"type": "redirect", "confirmation_url": f"https://yoomoney.ru/checkout/payments/v2/contract?orderId={pid}"}}
            return httpx.Response(200, json=self.payments[pid])
        if request.method == "POST" and path == "/refunds":
            if self.refuse_refunds is True or body["payment_id"] == self.refuse_refunds:
                return httpx.Response(400, json={"type": "error", "code": "invalid_request", "description": "Refund amount exceeds"})
            key = request.headers["Idempotence-Key"]
            if key not in self.refund_keys:
                rid = str(uuid.uuid4())
                self.refunds[rid] = {"id": rid, "payment_id": body["payment_id"], "status": "pending", "amount": body["amount"]}
                self.refund_keys[key] = rid
                self.payments[body["payment_id"]]["refunded_amount"] = body["amount"]
            if self.lose_answer:
                self.lose_answer = False
                raise httpx.ReadTimeout("lost")
            return httpx.Response(200, json=self.refunds[self.refund_keys[key]])
        if path.startswith("/payments/"):
            found = self.payments.get(path.split("/")[-1])
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={"type": "error", "code": "not_found"})
        if path.startswith("/refunds/"):
            found = self.refunds.get(path.split("/")[-1])
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={"type": "error", "code": "not_found"})
        return httpx.Response(404, json={"type": "error", "code": "not_found"})

    def finish(self, pid: str, status: str = "succeeded", **changes) -> None:
        self.payments[pid].update({"status": status, "paid": status == "succeeded", **changes})

    def posts(self) -> list:
        return [c for c in self.calls if c[0] == "POST"]

    def gets(self, pid: str) -> int:
        return sum(1 for c in self.calls if c[0] == "GET" and c[1].endswith(pid))


@pytest.fixture
def kassa(covers, monkeypatch):
    fake = Kassa()
    monkeypatch.setattr(yookassa, "transport", httpx.MockTransport(fake.handler))
    b = userbot.billing
    b.set_sales_open(True)
    b.set_price("week", 229)
    b.set_price("month", 499)
    yield (*covers, fake)


def use_key(key: str = LIVE, test: bool = False) -> None:
    b = userbot.billing
    b.set_setting(yookassa.SHOP, SHOP)
    b.set_setting(yookassa.KEY, key)
    b.set_setting(yookassa.TEST, "1" if test else "0")


async def notify(client, pid: str, event: str = "payment.succeeded", ip: str = YOOKASSA_IP, obj: dict | None = None):
    body = {"type": "notification", "event": event, "object": obj or {"id": pid, "status": "succeeded", "paid": True,
                                                                         "amount": {"value": "1.00", "currency": "RUB"}}}
    response = await client.post(yookassa.HOOK, json=body, headers={"X-Forwarded-For": ip})
    return response.status


async def start(client, uid=GUEST, plan="week", method="sbp", promo=None):
    status, data = await call(client, "POST", "/api/payment", uid, {"plan": plan, "offer": True, "method": method, "promo": promo})
    assert status == 200, data
    return data["url"].rsplit("=", 1)[-1]


@pytest.mark.asyncio
async def test_owner_saves_checks_masks_and_removes_the_key(kassa, caplog):
    client, _, tg, fake = kassa
    caplog.set_level(logging.DEBUG)
    assert (await call(client, "POST", "/api/admin/yookassa", HELPER, {"shop": SHOP, "secret": LIVE}))[0] == 403
    status, data = await call(client, "POST", "/api/admin/yookassa", OWNER, {"shop": "shop", "secret": LIVE})
    assert status == 400 and "shopId" in data["error"]
    assert (await call(client, "POST", "/api/admin/yookassa", OWNER, {"shop": SHOP, "secret": "secret"}))[0] == 400
    status, data = await call(client, "POST", "/api/admin/yookassa", OWNER, {"shop": SHOP, "secret": "live_wrongKeyWrongKey0000"})
    assert status == 400 and "не приняла" in data["error"] and not yookassa.enabled()
    fake.account = "654321"
    assert (await call(client, "POST", "/api/admin/yookassa", OWNER, {"shop": SHOP, "secret": LIVE}))[0] == 400
    fake.account, fake.down = SHOP, True
    status, data = await call(client, "POST", "/api/admin/yookassa", OWNER, {"shop": SHOP, "secret": LIVE})
    assert status == 400 and "не отвечает" in data["error"] and not yookassa.enabled()
    assert not [t for t in tg.to(OWNER) if "Ключ ЮKassa" in t]
    fake.down = False
    status, data = await call(client, "POST", "/api/admin/yookassa", OWNER, {"shop": f" {SHOP} ", "secret": f" {LIVE} "})
    assert status == 200 and data["yookassa"] == {"set": True, "shop": SHOP, "tail": "9876", "test": False,
                                                  "hook": "https://example.com/api/yookassa"}
    assert yookassa.keys() == (SHOP, LIVE) and not yookassa.sandbox()
    assert [c[1] for c in fake.calls if c[0] == "GET"][-1] == "/v3/me"
    sales = (await call(client, "GET", "/api/admin/sales", OWNER))[1]
    assert sales["yookassa"]["tail"] == "9876" and sales["payments_on"] is True
    me = (await call(client, "GET", "/api/me", GUEST))[1]
    assert me["kassa"] == {"on": True, "test": False}
    status, data = await call(client, "POST", "/api/admin/yookassa", OWNER, {"shop": SHOP, "secret": TEST})
    assert status == 200 and data["yookassa"]["test"] is True and yookassa.sandbox()
    logged = [e for e in rows("admin") if e["action"] == "Ключ ЮKassa"]
    assert logged and logged[0]["details"]["data"]["key_tail"] in ("…9876", "…4321")
    everything = json.dumps(rows(""), ensure_ascii=False) + json.dumps(sales, ensure_ascii=False) + json.dumps(me, ensure_ascii=False)
    assert LIVE not in everything and TEST not in everything
    assert LIVE not in caplog.text and TEST not in caplog.text
    status, data = await call(client, "POST", "/api/admin/yookassa", OWNER, {"remove": True})
    assert status == 200 and data["yookassa"]["set"] is False and not yookassa.enabled()
    assert (await call(client, "GET", "/api/me", GUEST))[1]["kassa"] == {"on": False, "test": False}
    told = [t for t in tg.to(OWNER) if "Ключ ЮKassa" in t]
    assert len(told) == 3 and "сменён" in told[0] and "…9876, боевой" in told[0] and f"<code>{OWNER}</code>" in told[0]
    assert "…4321, тестовый" in told[1] and "убран" in told[2] and "выпустите новый секретный ключ" in told[2]
    assert not [t for t in tg.messages if LIVE in str(t) or TEST in str(t)]


def test_secret_keys_are_hidden_in_logs():
    name = "test_log_lines_never_carry_bot_or_payment_tokens"
    text = audit.redact(f"key {LIVE} and {TEST} but not test_payments or {name}")
    assert LIVE not in text and TEST not in text and "test_payments" in text and name in text
    assert LIVE not in audit.clip(f"secret={LIVE}") and LIVE not in audit.clip(f"ключ {LIVE}")


@pytest.mark.asyncio
async def test_payment_is_created_once_with_sbp_receipt_free_body_and_reused(kassa):
    client, _, _, fake = kassa
    assert (await call(client, "POST", "/api/payment", GUEST, {"plan": "week", "offer": True, "method": "sbp"}))[0] == 400
    use_key()
    pid = await start(client)
    method, path, key, body = fake.posts()[0]
    assert path == "/v3/payments" and key and len(key) <= 64
    assert body["amount"] == {"value": "229.00", "currency": "RUB"} and body["capture"] is True
    assert body["confirmation"] == {"type": "redirect", "return_url": "https://example.com/paid"}
    assert body["payment_method_data"] == {"type": "sbp"} and body["description"] == "iPhone Finder — 7 дней"
    assert body["metadata"] == {"uid": str(GUEST), "plan": "week", "promo": "", "hold": ""}
    assert await start(client) == pid and len(fake.posts()) == 1
    other = await start(client, method="")
    assert other != pid and "payment_method_data" not in fake.posts()[-1][3]
    for payload in ({"plan": "week", "method": "sbp"}, {"plan": "week", "offer": True, "method": "crypto"},
                    {"plan": "year", "offer": True, "method": "sbp"}, {"plan": "week", "offer": True, "method": ["sbp"]}):
        assert (await call(client, "POST", "/api/payment", GUEST, payload))[0] == 400, payload
    userbot.billing.set_sales_open(False)
    status, data = await call(client, "POST", "/api/payment", OTHER, {"plan": "week", "offer": True, "method": "sbp"})
    assert status == 400 and data["error"] == yookassa.UNAVAILABLE
    assert userbot.billing.get(GUEST) is None and userbot.billing.payments() == []


@pytest.mark.asyncio
async def test_payment_attempts_are_limited(kassa, monkeypatch):
    client, _, _, fake = kassa
    use_key()
    monkeypatch.setattr(yookassa, "CREATE_LIMIT", 2)
    await start(client, plan="week")
    await start(client, plan="month")
    status, data = await call(client, "POST", "/api/payment", GUEST, {"plan": "week", "offer": True, "method": ""})
    assert status == 400 and data["error"] == yookassa.TOO_OFTEN and len(fake.posts()) == 2


@pytest.mark.asyncio
async def test_notification_needs_yookassa_address_and_no_login(kassa):
    client, _, tg, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid)
    assert await notify(client, pid, ip="8.8.8.8") == 403
    assert await notify(client, pid, ip="185.71.76.99") == 403
    assert fake.gets(pid) == 0 and userbot.billing.get(GUEST) is None
    assert (await client.get(yookassa.HOOK)).status == 405
    assert (await client.post(yookassa.HOOK, data=b"not json", headers={"X-Forwarded-For": YOOKASSA_IP})).status == 400
    assert (await client.post(yookassa.HOOK, json={"event": "payment.succeeded"}, headers={"X-Forwarded-For": YOOKASSA_IP})).status == 400
    assert await notify(client, pid, obj={"id": "../../me"}) == 400
    assert await notify(client, pid, event="payment.waiting_for_capture") == 200 and fake.gets(pid) == 0
    assert await notify(client, pid) == 200 and userbot.billing.get(GUEST).active(datetime.now())
    assert yookassa.trusted("77.75.153.10") and yookassa.trusted("2a02:5180::1") and yookassa.trusted("::ffff:185.71.77.3")
    assert not yookassa.trusted("77.75.153.200") and not yookassa.trusted("") and not yookassa.trusted("2a02:5181::1")


@pytest.mark.asyncio
async def test_forged_notification_does_nothing_until_the_api_confirms_and_repeat_is_ignored(kassa):
    client, _, tg, fake = kassa
    use_key()
    pid = await start(client)
    assert await notify(client, pid) == 200
    assert fake.gets(pid) == 1 and userbot.billing.get(GUEST) is None and yookassa.find(pid).status == "pending"
    fake.finish(pid, payment_method={"type": "sbp"})
    assert await notify(client, pid) == 200
    sub = userbot.billing.get(GUEST)
    assert sub.active(datetime.now()) and 6 <= (sub.ends_at - datetime.now()).days <= 7
    payments = userbot.billing.payments()
    assert len(payments) == 1 and payments[0][1:7] == (GUEST, "week", 22900, "RUB", f"yk:{pid}", pid)
    assert yookassa.find(pid).status == "succeeded"
    paid = [caption for chat, caption, _ in tg.photos if chat == GUEST and caption.startswith("✅ Подписка до")]
    assert len(paid) == 1
    assert any("💰 Оплата через ЮKassa (СБП), 229 ₽" in text for text in tg.to(OWNER))
    ends = sub.ends_at
    await asyncio.gather(*(notify(client, pid) for _ in range(3)))
    assert await notify(client, pid) == 200
    assert userbot.billing.get(GUEST).ends_at == ends and len(userbot.billing.payments()) == 1
    assert len([c for chat, c, _ in tg.photos if chat == GUEST and c.startswith("✅")]) == 1


@pytest.mark.asyncio
async def test_parallel_notifications_extend_only_once(kassa):
    client, _, tg, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid)
    assert await asyncio.gather(*(notify(client, pid) for _ in range(5))) == [200] * 5
    assert len(userbot.billing.payments()) == 1
    assert len([c for chat, c, _ in tg.photos if chat == GUEST and c.startswith("✅")]) == 1


@pytest.mark.asyncio
async def test_wrong_amount_is_not_granted_and_goes_to_review(kassa):
    client, _, tg, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid, amount={"value": "1.00", "currency": "RUB"})
    assert await notify(client, pid) == 200
    assert userbot.billing.get(GUEST) is None and userbot.billing.payments() == [] and yookassa.find(pid).status == "review"
    assert any("требует проверки" in text and "сумма 1.00 RUB вместо 229 ₽" in text for text in tg.to(OWNER))
    assert [e for e in rows("support") if e["action"] == "Оплата требует проверки"]
    assert any(chat == GUEST and caption == yookassa.REVIEW_TEXT for chat, caption, _ in tg.photos)
    assert await notify(client, pid) == 200 and userbot.billing.get(GUEST) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"amount": {"value": "229.00", "currency": "USD"}},
                                    {"amount": {"value": "NaN", "currency": "RUB"}},
                                    {"amount": "229"},
                                    {"metadata": {"uid": str(OTHER), "plan": "week", "promo": ""}},
                                    {"metadata": {"uid": str(GUEST), "plan": "month", "promo": ""}},
                                    {"metadata": {"uid": str(GUEST), "plan": "week", "promo": "FREE"}},
                                    {"metadata": "x"}])
async def test_payment_that_does_not_match_the_order_is_not_granted(kassa, change):
    client, _, _, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid, **change)
    assert await notify(client, pid) == 200
    assert userbot.billing.get(GUEST) is None and userbot.billing.get(OTHER) is None
    assert userbot.billing.payments() == [] and yookassa.find(pid).status == "review"


@pytest.mark.asyncio
async def test_test_payments_never_grant_a_subscription(kassa):
    client, _, tg, fake = kassa
    fake.test = True
    use_key(TEST, test=True)
    me = (await call(client, "GET", "/api/me", GUEST))[1]
    assert me["kassa"] == {"on": True, "test": True}
    pid = await start(client, method="")
    assert yookassa.find(pid).test
    fake.finish(pid)
    assert await notify(client, pid) == 200
    assert userbot.billing.get(GUEST) is None and userbot.billing.payments() == [] and yookassa.find(pid).status == "test"
    assert any(chat == GUEST and caption == userbot.TEST_PAID for chat, caption, _ in tg.photos)
    assert any("🧪 Тестовая оплата через ЮKassa" in text for text in tg.to(OWNER))
    fake.test = False
    use_key()
    other = await start(client, plan="month", method="")
    fake.finish(other, test=True)
    assert await notify(client, other) == 200
    assert userbot.billing.get(GUEST) is None and yookassa.find(other).status == "test"


@pytest.mark.asyncio
async def test_sbp_in_test_shop_says_to_pay_by_card(kassa):
    client, _, _, fake = kassa
    fake.test, fake.no_sbp = True, True
    use_key(TEST, test=True)
    userbot.billing.add_promo("SALE20", 20)
    status, data = await call(client, "POST", "/api/payment", GUEST, {"plan": "week", "offer": True, "method": "sbp", "promo": "sale20"})
    assert status == 400 and data["error"] == yookassa.SBP_IN_TEST
    assert userbot.billing.promo_hold("SALE20", GUEST) is None
    assert [p for p in userbot.billing.promos() if p[0] == "SALE20"][0][3] == 0


@pytest.mark.asyncio
async def test_promo_is_held_during_payment_spent_on_success_and_released_on_cancel(kassa):
    client, _, _, fake = kassa
    use_key()
    b = userbot.billing
    b.add_promo("SALE20", 20)
    pid = await start(client, promo="sale20")
    body = fake.posts()[-1][3]
    assert body["amount"]["value"] == "183.00" and body["metadata"]["promo"] == "SALE20" and body["metadata"]["hold"]
    month = await start(client, plan="month", method="")
    assert fake.posts()[-1][3]["description"] == "iPhone Finder — 30 дней" and month
    fake.finish(month, "canceled")
    assert await notify(client, month, event="payment.canceled") == 200
    assert b.promo_hold("SALE20", GUEST) == body["metadata"]["hold"]
    status, data = await call(client, "POST", "/api/payment", GUEST, {"plan": "month", "offer": True, "method": "sbp", "promo": "SALE20"})
    assert status == 400 and data["error"] == userbot.PROMO_BUSY
    fake.finish(pid, "canceled", cancellation_details={"party": "yoo_money", "reason": "expired_on_confirmation"})
    assert await notify(client, pid, event="payment.canceled") == 200
    assert yookassa.find(pid).status == "canceled" and b.promo_hold("SALE20", GUEST) is None and b.get(GUEST) is None
    assert [p for p in b.promos() if p[0] == "SALE20"][0][3] == 0
    again = await start(client, promo="SALE20")
    fake.finish(again)
    assert await notify(client, again) == 200
    assert b.get(GUEST).active(datetime.now()) and b.payments()[0][3] == 18300 and b.payments()[0][9] == "SALE20"
    assert b.promo_percent("SALE20", GUEST, datetime.now()) is None and [p for p in b.promos() if p[0] == "SALE20"][0][3] == 1


@pytest.mark.asyncio
async def test_unknown_payment_is_ignored_without_asking_the_api(kassa):
    client, _, _, fake = kassa
    use_key()
    stranger = str(uuid.uuid4())
    assert await notify(client, stranger) == 200 and fake.gets(stranger) == 0
    assert userbot.billing.payments() == []


@pytest.mark.asyncio
async def test_api_outage_asks_yookassa_to_retry_and_sweep_catches_missed_notifications(kassa):
    client, app, tg, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid)
    fake.down = True
    assert await notify(client, pid) == 503 and userbot.billing.get(GUEST) is None
    userbot.billing.set_setting(yookassa.KEY, "")
    assert await notify(client, pid) == 503
    use_key()
    fake.down = False
    await yookassa.sweep(app.bot, datetime.now())
    assert userbot.billing.get(GUEST) is None
    await yookassa.sweep(app.bot, datetime.now() + timedelta(minutes=3))
    assert userbot.billing.get(GUEST).active(datetime.now()) and len(userbot.billing.payments()) == 1
    assert await notify(client, pid) == 200 and len(userbot.billing.payments()) == 1


@pytest.mark.asyncio
async def test_payment_missing_under_the_current_key_waits_a_day_then_goes_to_review(kassa):
    client, app, tg, fake = kassa
    use_key()
    pid = await start(client)
    kept = fake.payments.pop(pid)
    assert await notify(client, pid) == 200 and yookassa.find(pid).status == "pending"
    fake.payments[pid] = {**kept, "status": "succeeded", "paid": True}
    await yookassa.sweep(app.bot, datetime.now() + timedelta(minutes=30))
    assert userbot.billing.get(GUEST).active(datetime.now())
    other = await start(client, plan="month")
    fake.payments.pop(other)
    await yookassa.sweep(app.bot, datetime.now() + timedelta(hours=25))
    assert yookassa.find(other).status == "review" and any("сутки не находится" in t for t in tg.to(OWNER))


@pytest.mark.asyncio
async def test_payment_of_a_person_who_erased_data_is_not_granted(kassa):
    client, _, tg, fake = kassa
    use_key()
    pid = await start(client)
    forget.forget_rows(GUEST)
    assert yookassa.find(pid).uid == 0
    fake.finish(pid)
    assert await notify(client, pid) == 200
    assert yookassa.find(pid).status == "review" and userbot.billing.payments() == []
    assert any("удалил свои данные" in text for text in tg.to(OWNER))


@pytest.mark.asyncio
async def test_refund_notification_is_checked_and_reported_once(kassa):
    client, _, tg, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid)
    await notify(client, pid)
    rid = str(uuid.uuid4())
    fake.refunds[rid] = {"id": rid, "payment_id": pid, "status": "succeeded", "amount": {"value": "100.00", "currency": "RUB"}}
    assert await notify(client, rid, event="refund.succeeded") == 200
    assert await notify(client, rid, event="refund.succeeded") == 200
    assert len([t for t in tg.to(OWNER) if "ЮKassa вернула 100 ₽" in t]) == 1
    foreign = str(uuid.uuid4())
    fake.refunds[foreign] = {"id": foreign, "payment_id": str(uuid.uuid4()), "status": "succeeded", "amount": {"value": "5.00", "currency": "RUB"}}
    assert await notify(client, foreign, event="refund.succeeded") == 200
    assert await notify(client, str(uuid.uuid4()), event="refund.succeeded") == 200
    assert len([t for t in tg.to(OWNER) if "ЮKassa вернула" in t]) == 1
    assert userbot.billing.get(GUEST).active(datetime.now())


async def refund_ticket(kassa, monkeypatch, with_telegram=False):
    client, app, tg, fake = kassa
    monkeypatch.setattr(settings, "developer_ids", {HELPER})
    use_key()
    if with_telegram:
        paid(userbot.billing, "tg-1", GUEST, datetime.now() - timedelta(days=1), plan="week", amount=22900)
    pid = await start(client, plan="month")
    fake.finish(pid)
    assert await notify(client, pid) == 200
    assert (await ask(client, GUEST, "Хочу вернуть деньги", "refund"))[0] == 200
    return client, tg, fake, pid


@pytest.mark.asyncio
async def test_refund_button_returns_money_through_the_api_once(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch)
    view = (await call(client, "GET", f"{ADMIN}/1", HELPER))[1]["refund"]
    assert view["can"] and view["items"][0]["api"] is True and view["total"] == 499
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 200 and "Через ЮKassa отправлено 499 ₽" in data["result"] and "Вручную" not in data["result"]
    posts = [c for c in fake.posts() if c[1] == "/v3/refunds"]
    assert len(posts) == 1 and posts[0][2] == f"refund-1-{pid}"
    assert posts[0][3]["payment_id"] == pid and posts[0][3]["amount"] == {"value": "499.00", "currency": "RUB"}
    assert not userbot.billing.get(GUEST).active(datetime.now())
    assert userbot.users.db.execute("SELECT amount, charge_ids FROM refunds").fetchall() == [(499, f"yk:{pid}")]
    rid = next(iter(fake.refunds))
    fake.refunds[rid]["status"] = "succeeded"
    assert await notify(client, rid, event="refund.succeeded") == 200
    assert not [t for t in tg.to(OWNER) if "ЮKassa вернула" in t]
    assert (await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True}))[0] == 400
    assert len([c for c in fake.posts() if c[1] == "/v3/refunds"]) == 1
    assert [e for e in rows("support") if e["action"] == "Возврат через ЮKassa по обращению №1"]


@pytest.mark.asyncio
async def test_refused_refund_changes_nothing_and_can_be_recorded_by_hand(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch, with_telegram=True)
    fake.refuse_refunds = True
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 400 and "кабинете ЮKassa" in data["error"] and "вручную" in data["error"]
    assert userbot.billing.get(GUEST).active(datetime.now()) and userbot.tickets.ticket(1)["status"] != "closed"
    assert userbot.users.db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 0
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {})
    assert status == 200 and "ЮKassa" not in data["result"]
    assert len([c for c in fake.posts() if c[1] == "/v3/refunds"]) == 1 and fake.refunds == {}
    assert not userbot.billing.get(GUEST).active(datetime.now())


@pytest.mark.asyncio
async def test_lost_refund_answer_is_never_sent_twice_and_telegram_part_stays_manual(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch, with_telegram=True)
    fake.lose_answer = True
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 400 and "не ответила" in data["error"] and userbot.billing.get(GUEST).active(datetime.now())
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 400 and "уже есть возврат" in data["error"]
    assert [c[2] for c in fake.posts() if c[1] == "/v3/refunds"] == [f"refund-1-{pid}"] and len(fake.refunds) == 1
    assert (await call(client, "POST", f"{ADMIN}/1/refund", OWNER, {}))[0] == 403
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {})
    assert status == 200 and not userbot.billing.get(GUEST).active(datetime.now()) and len(fake.refunds) == 1


@pytest.mark.asyncio
async def test_refund_made_in_the_cabinet_blocks_the_api_button(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch)
    rid = str(uuid.uuid4())
    fake.refunds[rid] = {"id": rid, "payment_id": pid, "status": "succeeded", "amount": {"value": "499.00", "currency": "RUB"}}
    assert await notify(client, rid, event="refund.succeeded") == 200
    assert any("Вернула вручную — записать" in t for t in tg.to(OWNER))
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 400 and "уже был возврат" in data["error"]
    assert not [c for c in fake.posts() if c[1] == "/v3/refunds"] and userbot.billing.get(GUEST).active(datetime.now())


@pytest.mark.asyncio
async def test_partial_api_refund_says_what_already_went_and_continues_later(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch)
    second = await start(client, plan="week")
    fake.finish(second)
    assert await notify(client, second) == 200
    fake.refuse_refunds = second
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 400 and "уже вернулось 499 ₽" in data["error"] and "не приняла возврат" in data["error"]
    assert userbot.users.db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 0
    fake.refuse_refunds = False
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 200 and "Через ЮKassa отправлено" in data["result"]
    sent = [c[3]["payment_id"] for c in fake.posts() if c[1] == "/v3/refunds"]
    assert sent == [pid, second, second] and len(fake.refunds) == 2


@pytest.mark.asyncio
async def test_failed_crediting_is_retried_not_lost(kassa, monkeypatch):
    client, _, _, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid)
    real = userbot.credit

    async def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(userbot, "credit", broken)
    assert await notify(client, pid) == 503 and yookassa.find(pid).status == "pending"
    monkeypatch.setattr(userbot, "credit", real)
    assert await notify(client, pid) == 200 and userbot.billing.get(GUEST).active(datetime.now())


@pytest.mark.asyncio
async def test_parallel_payment_requests_create_one_payment(kassa):
    client, _, _, fake = kassa
    use_key()
    payload = {"plan": "week", "offer": True, "method": "sbp"}
    results = await asyncio.gather(*(call(client, "POST", "/api/payment", GUEST, payload) for _ in range(6)))
    assert {status for status, _ in results} <= {200, 400} and len(fake.posts()) == 1


@pytest.mark.asyncio
async def test_promo_stays_busy_while_its_payment_may_still_be_paid(kassa):
    client, _, _, fake = kassa
    use_key()
    b = userbot.billing
    b.add_promo("ONCE50", 50, 1)
    pid = await start(client, promo="ONCE50")
    b.release_promos(datetime.now() + timedelta(minutes=31))
    assert b.promo_hold("ONCE50", GUEST) is not None
    status, data = await call(client, "POST", "/api/payment", GUEST, {"plan": "month", "offer": True, "method": "sbp", "promo": "ONCE50"})
    assert status == 400 and data["error"] == userbot.PROMO_BUSY and len(fake.posts()) == 1
    status, data = await call(client, "POST", "/api/payment", OTHER, {"plan": "week", "offer": True, "method": "sbp", "promo": "ONCE50"})
    assert status == 400 and len(fake.posts()) == 1
    fake.finish(pid, "canceled")
    assert await notify(client, pid, event="payment.canceled") == 200
    assert b.promo_hold("ONCE50", GUEST) is None
    await start(client, uid=OTHER, promo="ONCE50")
    assert fake.posts()[-1][3]["amount"]["value"] == "114.00"


def test_saved_key_is_hidden_in_logs_even_without_digits(kassa):
    plain = "live_" + "onlylowercaselettershere"
    use_key(plain)
    assert yookassa.keys()[1] == plain
    assert plain not in audit.redact(f"x {plain} y") and plain not in audit.clip(f"x {plain} y")


@pytest.mark.asyncio
async def test_paid_page_is_public(kassa):
    client, _, _, _ = kassa
    response = await client.get("/paid")
    assert response.status == 200 and "Вернуться в Telegram" in await response.text()


class Slow(httpx.AsyncBaseTransport):
    def __init__(self, handler):
        self.handler = handler

    async def handle_async_request(self, request):
        await request.aread()
        await asyncio.sleep(0.05)
        response = self.handler(request)
        await asyncio.sleep(0.05)
        return response


class Early(httpx.AsyncBaseTransport):
    def __init__(self, fake, client):
        self.fake, self.client, self.hook, self.rid = fake, client, None, None

    async def handle_async_request(self, request):
        await request.aread()
        try:
            response, lost = self.fake.handler(request), None
        except httpx.ReadTimeout as e:
            response, lost = None, e
        if request.method == "POST" and request.url.path.endswith("/refunds"):
            self.rid = list(self.fake.refunds)[-1]
            self.fake.refunds[self.rid]["status"] = "succeeded"
            real, yookassa.transport = yookassa.transport, httpx.MockTransport(self.fake.handler)
            try:
                self.hook = await notify(self.client, self.rid, event="refund.succeeded")
            finally:
                yookassa.transport = real
        if lost:
            raise lost
        return response


@pytest.mark.asyncio
async def test_two_refund_tickets_pressed_at_once_send_money_once(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch)
    second = (await ask(client, GUEST, "Верните деньги ещё раз", "refund"))[1]["ticket_id"]
    assert second != 1
    monkeypatch.setattr(yookassa, "transport", Slow(fake.handler))
    results = await asyncio.gather(call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True}),
                                   call(client, "POST", f"{ADMIN}/{second}/refund", HELPER, {"api": True}))
    assert sorted(status for status, _ in results) == [200, 400]
    assert [data["error"] for status, data in results if status == 400] == [yookassa.REFUND_BUSY]
    assert len([c for c in fake.posts() if c[1] == "/v3/refunds"]) == 1 and not yookassa.refunding
    assert userbot.users.db.execute("SELECT amount FROM refunds").fetchall() == [(499,)]


@pytest.mark.asyncio
async def test_refund_notification_before_the_api_answer_keeps_the_ticket_and_stays_quiet(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch)
    early = Early(fake, client)
    monkeypatch.setattr(yookassa, "transport", early)
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 200 and early.hook == 503 and "Через ЮKassa отправлено 499 ₽" in data["result"]
    assert userbot.users.db.execute("SELECT amount, actor, ticket, status FROM yookassa_refunds").fetchall() == [(499, HELPER, 1, "pending")]
    assert await notify(client, early.rid, event="refund.succeeded") == 200
    assert yookassa.refund_state(early.rid) == "succeeded" and not [t for t in tg.to(OWNER) if "ЮKassa вернула" in t]


@pytest.mark.asyncio
async def test_lost_refund_answer_with_early_notification_still_tells_the_owners(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch)
    early = Early(fake, client)
    monkeypatch.setattr(yookassa, "transport", early)
    fake.lose_answer = True
    status, data = await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True})
    assert status == 400 and "не ответила" in data["error"] and early.hook == 503
    assert yookassa.refund_state(early.rid) is None and userbot.billing.get(GUEST).active(datetime.now())
    assert await notify(client, early.rid, event="refund.succeeded") == 200
    assert len([t for t in tg.to(OWNER) if "ЮKassa вернула 499 ₽" in t]) == 1


@pytest.mark.asyncio
async def test_pending_refund_is_followed_until_it_ends(kassa, monkeypatch):
    client, tg, fake, pid = await refund_ticket(kassa, monkeypatch)
    app = kassa[1]
    assert (await call(client, "POST", f"{ADMIN}/1/refund", HELPER, {"api": True}))[0] == 200
    rid = next(iter(fake.refunds))
    assert yookassa.refund_state(rid) == "pending"
    now = datetime.now()
    await yookassa.sweep(app.bot, now + timedelta(minutes=3))
    assert yookassa.refund_state(rid) == "pending" and not [t for t in tg.to(OWNER) if "отменила возврат" in t]
    fake.refunds[rid]["status"] = "canceled"
    await yookassa.sweep(app.bot, now + timedelta(minutes=5))
    assert yookassa.refund_state(rid) == "pending"
    await yookassa.sweep(app.bot, now + timedelta(minutes=9))
    await yookassa.sweep(app.bot, now + timedelta(minutes=20))
    told = [t for t in tg.to(OWNER) if "отменила возврат" in t]
    assert yookassa.refund_state(rid) == "canceled" and len(told) == 1 and "499 ₽ по обращению №1" in told[0]
    assert "подписка уже закрыта" in told[0] and not yookassa.refunded_for(pid, 1) and not yookassa.refunded_elsewhere(pid, 2)
    slow = str(uuid.uuid4())
    fake.refunds[slow] = {"id": slow, "payment_id": pid, "status": "pending", "amount": {"value": "1.00", "currency": "RUB"}}
    yookassa.own_refund(slow, pid, 1, now - timedelta(days=8), HELPER, 1, "pending")
    await yookassa.sweep(app.bot, now)
    await yookassa.sweep(app.bot, now + timedelta(minutes=10))
    assert yookassa.refund_state(slow) == "review" and len([t for t in tg.to(OWNER) if "неделю в обработке" in t]) == 1
    done = str(uuid.uuid4())
    fake.refunds[done] = {"id": done, "payment_id": pid, "status": "succeeded", "amount": {"value": "2.00", "currency": "RUB"}}
    yookassa.own_refund(done, pid, 2, now, HELPER, 1, "pending")
    assert await notify(client, done, event="refund.succeeded") == 200
    assert yookassa.refund_state(done) == "succeeded" and not [t for t in tg.to(OWNER) if "ЮKassa вернула" in t]


@pytest.mark.asyncio
async def test_payment_that_cannot_be_checked_for_a_day_goes_to_review(kassa):
    client, app, tg, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid)
    fake.down = True
    later = datetime.now() + timedelta(hours=27)
    await yookassa.sweep(app.bot, later)
    told = [t for t in tg.to(OWNER) if "больше суток не удалось проверить или зачислить" in t]
    assert yookassa.find(pid).status == "review" and len(told) == 1 and pid in told[0] and "229 ₽" in told[0]
    userbot.billing.set_setting(yookassa.KEY, "")
    use_key(TEST, test=True)
    fake.down = False
    sandbox = await start(client, uid=OTHER, method="")
    userbot.billing.set_setting(yookassa.KEY, "")
    await yookassa.sweep(app.bot, later)
    assert yookassa.find(sandbox).status == "canceled" and len([t for t in tg.to(OWNER) if "не удалось проверить" in t]) == 1
    assert userbot.billing.get(GUEST) is None


@pytest.mark.asyncio
async def test_payment_marked_paid_but_not_credited_is_credited_by_the_sweep(kassa):
    client, app, tg, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid)
    now = datetime.now()
    assert yookassa.claim(pid, "succeeded", now)
    await yookassa.sweep(app.bot, now + timedelta(minutes=5))
    assert yookassa.find(pid).status == "succeeded" and userbot.billing.get(GUEST) is None
    await yookassa.sweep(app.bot, now + timedelta(minutes=11))
    assert yookassa.find(pid).status == "succeeded" and userbot.billing.get(GUEST).active(datetime.now())
    await yookassa.sweep(app.bot, now + timedelta(minutes=30))
    assert len(userbot.billing.payments()) == 1


@pytest.mark.asyncio
async def test_sweep_reaches_a_new_payment_behind_many_old_ones(kassa):
    client, app, tg, fake = kassa
    use_key()
    now = datetime.now()
    for n in range(30):
        old = str(uuid.uuid4())
        yookassa.save(yookassa.Payment(old, 1000 + n, "week", "", "", 229, "sbp", False, "pending", "", yookassa.stamp(now - timedelta(minutes=40))))
        yookassa.checked(old, now - timedelta(minutes=6))
    pid = await start(client)
    fake.finish(pid)
    await yookassa.sweep(app.bot, now + timedelta(minutes=3))
    assert userbot.billing.get(GUEST).active(datetime.now())


@pytest.mark.asyncio
async def test_old_payment_is_checked_before_it_goes_to_review(kassa):
    client, app, tg, fake = kassa
    use_key()
    pid = await start(client)
    fake.finish(pid)
    waiting = await start(client, uid=OTHER)
    later = datetime.now() + timedelta(hours=27)
    await yookassa.sweep(app.bot, later)
    assert yookassa.find(pid).status == "succeeded" and userbot.billing.get(GUEST).active(datetime.now())
    assert yookassa.find(waiting).status == "pending" and not [t for t in tg.to(OWNER) if "не удалось проверить" in t]
    await yookassa.sweep(app.bot, later + timedelta(minutes=1))
    assert fake.gets(waiting) == 1
    assert yookassa.claim(pid, "succeeded", later) is False
    userbot.billing.db.execute("DELETE FROM payments")
    userbot.billing.db.commit()
    await yookassa.sweep(app.bot, later + timedelta(hours=1))
    assert len(userbot.billing.payments()) == 1 and yookassa.find(pid).status == "succeeded"
