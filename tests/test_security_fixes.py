import asyncio
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

import bot.__main__ as ui
import bot.remote as remote_mod
from bot import adminapi, control, features, userbot, webapp
from bot import monitor as mon
from bot.config import settings
from bot.db import Store
from bot.remote import RemoteControl
from test_remote import FakeAvito as ScreenAvito
from test_support import OWNER, USER, call, desk  # noqa: F401
from test_userbot import Message, run, store  # noqa: F401
from test_webapp import FILTERS, api, head  # noqa: F401

CHIEF, HELPER_ID = 1, 5
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
LINK = "https://bot.example.ru/c/token"


class CaptchaAvito:
    def __init__(self, kind):
        self.kind = kind

    async def captcha_kind(self):
        return self.kind

    async def show_media(self, on):
        return None

    async def page_screenshot(self):
        return PNG

    async def captcha_image(self):
        return PNG

    async def page_blocked(self):
        return False


class LinkRemote:
    def __init__(self):
        self.closed = 0

    def open(self):
        return ["http://127.0.0.1:8765/c/token", LINK]

    def close(self):
        self.closed += 1


class ChatBot:
    def __init__(self):
        self.photos, self.texts = {}, []

    async def send_photo(self, uid, photo, caption=None, reply_markup=None, **kw):
        rows = reply_markup.inline_keyboard if reply_markup else []
        self.photos[uid] = (caption, [button for row in rows for button in row])
        return SimpleNamespace(message_id=len(self.photos))

    async def send_message(self, uid, text, **kw):
        self.texts.append((uid, text))


class ChatMsg:
    def __init__(self, text, uid=CHIEF):
        self.text, self.from_user, self.bot, self.answers = text, SimpleNamespace(id=uid), None, []
        self.chat = SimpleNamespace(type="private", id=uid)

    async def answer(self, text, **kw):
        self.answers.append(text)


@pytest.mark.parametrize("kind", ["interactive", "text"])
def test_captcha_link_goes_to_owners_only(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(settings, "admin_ids", {CHIEF})
    monkeypatch.setattr(settings, "captcha_wait_min", 1)
    db = Store(tmp_path / "t.sqlite")
    db.add_admin(HELPER_ID, "Админ")
    bot, remote = ChatBot(), LinkRemote()
    m = mon.Monitor(bot, db, CaptchaAvito(kind), remote)

    async def wait(minutes):
        return None

    monkeypatch.setattr(m.captcha, "wait", wait)
    assert asyncio.run(m.solve_by_admin()) is True
    chief_text, chief_buttons = bot.photos[CHIEF]
    helper_text, helper_buttons = bot.photos[HELPER_ID]
    assert [b.url for b in chief_buttons if b.url] == [LINK] and "Решить капчу" in chief_text
    assert not [b for b in helper_buttons if b.url] and "/c/" not in helper_text and "Решить капчу" not in helper_text
    assert ("cap:new" in [b.callback_data for b in helper_buttons]) == (kind == "text")
    assert ("reply" in helper_text) == (kind == "text") and remote.closed == 1


def test_captcha_link_stays_with_the_first_device():
    async def go():
        rc = RemoteControl(ScreenAvito(), "127.0.0.1", 18769, "http://127.0.0.1:18769")
        await rc.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as first, httpx.AsyncClient(trust_env=False) as second:
                link = rc.open()[0]
                assert (await first.get(link)).status_code == 200
                assert (await first.get(link + "/shot.jpg")).status_code == 200
                busy = await second.get(link)
                assert busy.status_code == 409 and "другом устройстве" in busy.text and "set-cookie" not in busy.headers
                assert (await second.get(link + "/shot.jpg")).status_code == 404
                assert (await first.get(link + "/shot.jpg")).status_code == 200
                assert (await first.get(link)).status_code == 200
                assert (await first.post(link + "/input", json={"type": "key", "key": "Enter"})).status_code == 200
                rc.seen -= remote_mod.IDLE_SEC + 1
                assert (await second.get(link)).status_code == 200
                assert (await first.get(link + "/shot.jpg")).status_code == 404
                assert (await second.get(link + "/shot.jpg")).status_code == 200
        finally:
            await rc.stop()

    asyncio.run(go())


def test_resume_closes_the_browser_link_but_not_a_pending_captcha(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {CHIEF})
    db, remote = Store(tmp_path / "t.sqlite"), LinkRemote()
    monitor = SimpleNamespace(status={"captcha_wait": False}, remote=remote)
    monkeypatch.setattr(ui, "store", db, raising=False)
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=db, monitor=monitor), raising=False)
    for text in ("/resume", ui.B_RESUME):
        asyncio.run(ui.cmd_pause(ChatMsg(text)))
    assert remote.closed == 2 and db.get_state("paused") == "0"
    asyncio.run(ui.cmd_pause(ChatMsg(ui.B_PAUSE)))
    assert remote.closed == 2 and db.get_state("paused") == "1"
    asyncio.run(adminapi.set_paused(None, False, CHIEF))
    assert remote.closed == 3 and db.get_state("paused") == "0"
    monitor.status["captcha_wait"] = True
    asyncio.run(ui.cmd_pause(ChatMsg("/resume")))
    asyncio.run(adminapi.set_paused(None, False, CHIEF))
    assert remote.closed == 3


def test_hidden_sections_close_their_reply_buttons(monkeypatch):
    main, partner = 99, 98
    monkeypatch.setattr(settings, "admin_ids", {main, partner})
    monkeypatch.setattr(settings, "partner_ids", {partner})
    monkeypatch.setattr(control, "is_admin", lambda uid: uid in (main, partner))
    hidden = {partner: ["pause", "ops", "search"]}
    monkeypatch.setattr(userbot, "partners", SimpleNamespace(hidden=lambda uid: hidden.get(uid, [])), raising=False)

    def allowed(uid, text):
        m = SimpleNamespace(from_user=SimpleNamespace(id=uid), sender_chat=None, chat=SimpleNamespace(type="private"), text=text, caption=None)
        return asyncio.run(control.from_admin(m))

    buttons = (ui.B_PAUSE, ui.B_RESUME, ui.B_STATUS, control.B_RESTART, ui.B_PRICES, ui.B_MODELS, ui.B_MARKET, ui.B_REPAIR, ui.B_STATS)
    for text in buttons:
        assert not allowed(partner, text) and allowed(main, text), text
    assert allowed(partner, ui.B_HELP) and allowed(partner, "/users")
    hidden[partner] = ["pause"]
    assert [text for text in buttons if not allowed(partner, text)] == [ui.B_PAUSE, ui.B_RESUME]
    hidden[partner] = ["people"]
    assert all(allowed(partner, text) for text in buttons)
    assert set(buttons) <= {text for texts in features.BUTTONS.values() for text in texts}
    assert set(features.BUTTONS) <= set(features.COMMANDS)


@pytest.mark.asyncio
async def test_odd_json_types_get_a_400_not_a_500(api):
    client, _, _ = api
    h = head()
    for change in ({"cities": [["krasnodar"]]}, {"models": [{"x": 1}]}, {"storages": [[128]]}, {"storages": [128.0]},
                   {"models": [["13 Pro"], "13 Pro"]}):
        r = await client.post("/api/searches/preview", headers=h, json={"filters": {**FILTERS, **change}})
        assert r.status == 400 and (await r.json())["error"].startswith("Проверьте"), change
    for minutes in ([30], {"a": 1}, True, False, "30", 30.0):
        r = await client.post("/api/ttl", headers=h, json={"minutes": minutes})
        assert r.status == 400 and (await r.json())["error"] == "Проверьте срок", minutes
    for status in (["stock"], {"a": 1}, 5):
        r = await client.post("/api/stock", headers=h, json={"title": "iPhone", "buy_price": 1000, "status": status})
        assert r.status == 400 and (await r.json())["error"] == "Проверьте статус", status
    assert (await client.post("/api/searches/preview", headers=h, json={"filters": FILTERS})).status == 200
    assert (await client.post("/api/ttl", headers=h, json={"minutes": 30})).status == 200
    assert (await client.post("/api/stock", headers=h, json={"title": "iPhone", "buy_price": 1000})).status == 200


@pytest.mark.asyncio
async def test_one_address_is_slowed_down_before_the_login_is_checked(api, monkeypatch):
    client, app, _ = api
    checked = []
    real = webapp.safe_parse_webapp_init_data

    def counting(token, raw):
        checked.append(raw)
        return real(token, raw)

    monkeypatch.setattr(webapp, "safe_parse_webapp_init_data", counting)
    assert webapp.IP_LIMIT >= 120 and app.ips.limit == webapp.IP_LIMIT
    app.ips = webapp.IpGate(3, 60)
    noisy, calm = {"X-Forwarded-For": "203.0.113.5"}, {"X-Forwarded-For": "203.0.113.6"}
    assert [(await client.get("/api/me", headers=noisy)).status for _ in range(3)] == [401, 401, 401] and len(checked) == 3
    refused = await client.get("/api/me", headers={**noisy, **head()})
    assert refused.status == 429 and 1 <= int(refused.headers["Retry-After"]) <= 60 and len(checked) == 3
    assert (await refused.json())["error"] == "Слишком много запросов, подождите минуту"
    assert (await client.get("/api/me", headers={**calm, **head()})).status == 200
    assert (await client.get("/app.js", headers=noisy)).status == 200


def test_address_gate_slides_and_forgets_old_addresses():
    gate = webapp.IpGate(2, 60, keys=4)
    assert [gate.wait("a", 0), gate.wait("a", 1)] == [0, 0] and gate.wait("a", 2) == 58
    assert gate.wait("a", 59) == 1 and gate.wait("a", 200) == 0
    for n in range(50):
        gate.wait(f"10.0.0.{n}", 300 + n / 100)
        assert len(gate.seen) <= 4
    assert gate.wait("b", 1000) == 0 and list(gate.seen) == ["b"]


@pytest.mark.asyncio
async def test_new_promo_codes_in_the_app_need_six_characters(desk):
    client, _, _ = desk
    b = userbot.billing
    for body, title in (({"code": "SALE5", "percent": 10}, "на скидку"), ({"code": "AB", "percent": 10}, "на скидку"),
                        ({"code": "GIFT5", "kind": "days", "gift_days": 3}, "на дни подписки")):
        status, data = await call(client, "POST", "/api/admin/promos", OWNER, body)
        assert status == 400 and data["error"] == f"Код {title} — минимум 6 символов", body
    assert b.promos() == []
    assert (await call(client, "POST", "/api/admin/promos", OWNER, {"code": "SALE10", "percent": 10}))[0] == 200
    b.add_promo("OLD", 15)
    assert b.promo_percent("old", USER, datetime.now()) == 15
    assert (await call(client, "DELETE", "/api/admin/promos/OLD", OWNER, None))[0] == 200
    assert b.promo_percent("OLD", USER, datetime.now()) is None


def test_new_promo_codes_in_the_chat_need_six_characters(store, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {99})
    m = Message(99)
    run(userbot.cmd_promo_add(m, SimpleNamespace(args="SALE5 20")))
    assert userbot.billing.promos() == [] and "от 6" in m.answers[-1][0]
    run(userbot.cmd_promo_add(m, SimpleNamespace(args="sale20 20")))
    assert userbot.billing.promos()[0][:2] == ("SALE20", 20)
