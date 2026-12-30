import hashlib
import hmac
import json
import sqlite3
import time
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from bot import consent, erasures, forget, subject_export, userbot
from bot.config import settings
from bot.matching import Filters
from bot.users import CITY_FROM_SEARCH_KEY, Users
from test_userbot import Bot, Callback, Message, run, start_tester, store  # noqa: F401
from test_webapp import TOKEN, api, head  # noqa: F401

URL = "https://example.com/"


class PhotoBot(Bot):
    def __init__(self, broken=()):
        super().__init__()
        self.shots = []
        self.broken = set(broken)

    async def send_photo(self, uid, photo, caption=None, **kwargs):
        if uid in self.broken:
            raise RuntimeError("blocked")
        self.shots.append((uid, photo, caption, kwargs))
        self.sent.append((uid, caption))
        return SimpleNamespace(message_id=700 + len(self.sent), photo=[SimpleNamespace(file_id="sent-id", file_size=1)])


def web_button(markup):
    buttons = [b for row in markup.inline_keyboard for b in row]
    assert len(buttons) == 1 and buttons[0].web_app and buttons[0].web_app.url.startswith(URL)
    return buttons[0]


def written(store, uid):
    tables = ("users", "service_messages", "searches", "drafts")
    return {t: store.db.execute(f"SELECT COUNT(*) FROM {t} WHERE {'id' if t == 'users' else 'user_id'}=?", (uid,)).fetchone()[0]
            for t in tables}


def signed(uid, start_param=None):
    fields = {"auth_date": str(int(time.time())), "query_id": "q", "user": json.dumps({"id": uid, "first_name": "Имя"}, ensure_ascii=False)}
    if start_param:
        fields["start_param"] = start_param
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return {"Authorization": f"tma {urlencode(fields)}"}


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(userbot, "cover_ids", {})
    monkeypatch.setattr(consent, "pending_referrers", {})
    monkeypatch.setattr(settings, "webapp_url", URL)
    monkeypatch.setattr(userbot.control, "live_target", lambda: None)


@pytest.mark.asks_consent
def test_new_person_start_gets_one_photo_with_the_app_button_and_nothing_is_written(store, fresh):
    m = Message(5, "/start ref_9")
    m.bot = PhotoBot()
    run(userbot.cmd_start(m))
    (uid, photo, caption, kwargs), = m.bot.shots
    assert uid == 5 and caption == consent.START_NEW and not m.photos and not m.answers and not hasattr(m.bot, "groups")
    assert "соглас" not in caption.lower() and "документ" not in caption.lower()
    assert photo.path.name == "start.png" and userbot.ASSETS.joinpath("start.png").exists()
    assert len(caption) <= 1024 and caption.startswith("✅ Привет! Это iPhone Finder") and "Первый день" in caption
    assert web_button(kwargs["reply_markup"]).text.endswith("Открыть приложение")
    assert store.get(5) is None and set(written(store, 5).values()) == {0}
    assert store.db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0
    assert consent.pending_referrers == {5: 9}


@pytest.mark.asks_consent
def test_person_with_a_profile_but_no_consent_gets_the_usual_start_screen(store, fresh):
    store.set_role(5, "tester")
    m = Message(5, "/start")
    m.bot = PhotoBot()
    run(userbot.cmd_start(m))
    (_, _, caption, kwargs), = m.bot.shots
    assert caption == userbot.APP_WELCOME and web_button(kwargs["reply_markup"]) and not store.consented(5)
    assert store.started(5)


def test_old_consent_buttons_of_a_consented_person_do_not_fall_over(store, fresh):
    store.touch(5, "Имя", "nick")
    m = Message(5)
    c = Callback(m, "cs:pd")
    run(userbot.cb_consent(c))
    assert c.answers[-1][0] == consent.DONE_IN_APP and m.deleted == 1


def test_chat_has_no_city_choice_or_settings_menus(store, fresh):
    store.set_role(5, "tester")
    assert not any(hasattr(userbot, name) for name in ("cmd_city", "cb_city", "city_view", "menu_view", "filters_view", "step_view",
                                                      "cb_menu", "cb_wizard", "needs_city", "ttl_view"))
    store.touch(5, "Имя", "nick")
    m = Message(5, "/start")
    m.bot = PhotoBot()
    run(userbot.cmd_start(m))
    (_, _, caption, kwargs), = m.bot.shots
    assert caption == userbot.APP_WELCOME and web_button(kwargs["reply_markup"]) and store.city(5) is None
    for data in ("city:krasnodar", "um:city", "um:filters", "uw:cities:krasnodar", "um:ttl:30", "um:home"):
        screen = Message(5)
        screen.photo = [SimpleNamespace(file_id="x")]
        c = Callback(screen, data)
        run(userbot.cb_legacy(c))
        text, kwargs = screen.edits[-1]
        assert text == userbot.APP_WELCOME and web_button(kwargs["reply_markup"]), data
    assert store.city(5) is None


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_reading_creates_nothing_and_the_first_change_creates_the_profile(api, fresh):
    client, _, db = api
    userbot.billing.set_sales_open(True)
    for path in ("/api/me", "/api/options", "/api/searches", "/api/blocked", "/api/market?model=13"):
        assert (await client.get(path, headers=head(20))).status == 200, path
    assert (await client.post("/api/searches/preview", headers=head(20), json={"filters": {"cities": ["krasnodar"], "models": ["13"]}})).status == 200
    nothing = await client.post("/api/forget-me", headers=head(20), json={})
    assert nothing.status == 200 and (await nothing.json()) == {"result": erasures.NOTHING, "created": False}
    assert (await client.post("/api/nowhere", headers=head(20), json={})).status in (404, 405)
    assert (await client.get("/api/stock", headers=head(20))).status == 200
    assert (await client.post("/api/stock", headers=head(20), json={})).status == 403
    assert userbot.users.get(20) is None and erasures.open_of(20) is None
    assert db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0
    assert (await client.post("/api/quiet", headers=head(20), json={"from": None, "to": None})).status == 200
    row = userbot.users.get(20)
    assert row and row["name"] == "Имя" and row["username"] == "nick" and not row["started"] and not row["consent_pd_at"] and row["quiet_from"] is None


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_start_param_from_signed_login_is_saved_with_the_new_profile_but_one_from_the_body_is_not(api, fresh):
    client, _, _ = api
    userbot.billing.set_sales_open(True)
    body = {"city": "krasnodar"}
    assert (await client.get("/api/me", headers=signed(7, "ref_1"))).status == 200
    assert userbot.users.get(7) is None and 7 not in userbot.billing.referrers()
    ok = await client.post("/api/city", headers=signed(7, "ref_1"), json=body)
    assert ok.status == 200 and userbot.billing.referrers().get(7) == 1 and userbot.users.city(7) == "krasnodar"
    forged = await client.post("/api/city", headers=signed(8), json={**body, "start_param": "ref_1", "referrer": 1, "ref": 1})
    assert forged.status == 200 and userbot.users.get(8) and 8 not in userbot.billing.referrers()
    for uid, param in ((9, "ref_x1"), (10, "ref_10"), (11, "ref_424242")):
        answer = await client.post("/api/city", headers=signed(uid, param), json=body)
        assert answer.status == 200 and uid not in userbot.billing.referrers(), param


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_referral_from_the_bot_link_is_written_when_the_profile_is_created(api, fresh):
    client, _, _ = api
    userbot.billing.set_sales_open(True)
    m = Message(9, "/start ref_1")
    m.bot = PhotoBot()
    await userbot.cmd_start(m)
    assert userbot.users.get(9) is None and consent.pending_referrers == {9: 1}
    assert (await client.get("/api/searches", headers=head(9))).status == 200 and consent.pending_referrers == {9: 1}
    done = await client.post("/api/consent", headers=head(9), json={"kinds": ["pd"]})
    assert done.status == 200 and userbot.billing.referrers().get(9) == 1 and not consent.pending_referrers
    again = Message(9, "/start ref_2")
    again.bot = PhotoBot()
    await userbot.cmd_start(again)
    assert userbot.billing.referrers().get(9) == 1 and not consent.pending_referrers


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_trial_in_the_chat_creates_the_profile_with_the_referral_and_needs_no_consent(api, fresh):
    userbot.billing.set_sales_open(True)
    userbot.billing.set_trial_hours(24)
    m = Message(12, "/start ref_1")
    m.bot = PhotoBot()
    await userbot.cmd_start(m)
    screen = Message(12)
    c = Callback(screen, "trial:")
    await userbot.cb_trial(c)
    assert "Пробный период до" in c.answers[-1][0] and userbot.billing.get(12)
    row = userbot.users.get(12)
    assert row and row["started"] and not row["consent_pd_at"] and userbot.billing.referrers().get(12) == 1


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_person_without_a_profile_reaches_no_admin_and_no_foreign_data(api, fresh):
    client, _, db = api
    userbot.billing.set_sales_open(True)
    own = userbot.users.add_search(1, "Чужой", Filters(cities=frozenset({"krasnodar"})))
    for method, path in (("GET", "/api/admin/overview"), ("GET", "/api/admin/people"), ("GET", "/api/admin/people/1"),
                         ("POST", "/api/admin/pause"), ("GET", "/api/admin/support/")):
        assert (await client.request(method, path, headers=head(30), json={})).status in (403, 404), path
    assert (await (await client.get("/api/searches", headers=head(30))).json())["items"] == []
    assert (await client.delete(f"/api/searches/{own}", headers=head(30))).status == 404
    assert [s["id"] for s in userbot.users.searches(1)] == [own]
    me = await (await client.get("/api/me", headers=head(31))).json()
    assert me["admin"] is False and "owner" not in me and me["id"] == 31


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_no_adult_mark_anywhere(api, fresh):
    client, _, db = api
    done = await client.post("/api/consent", headers=head(7), json={"kinds": ["pd"], "adult": True})
    assert done.status == 200 and (await done.json())["me"]["consent"] == {"pd": True}
    assert db.execute("SELECT adult_at FROM users WHERE id=7").fetchone()[0] is None
    script = (userbot.Path(__file__).parent.parent / "webapp" / "app.js").read_text(encoding="utf-8")
    assert "18 лет" not in script and "adult" not in script
    for name in ("webapp.py", "userbot.py", "consent.py"):
        source = (userbot.Path(__file__).parent.parent / "bot" / name).read_text(encoding="utf-8")
        assert "adult" not in source and "18 лет" not in source, name


@pytest.mark.asks_consent
def test_erasure_drops_the_old_adult_mark(store):
    store.touch(5, "Имя", "nick")
    store.db.execute("UPDATE users SET adult_at='2026-11-17T12:00:00' WHERE id=5")
    assert subject_export.user_section(store.db, 5)[0]["подтверждение возраста 18+"] == "2026-11-17T12:00:00"
    forget.forget_rows(5)
    assert store.db.execute("SELECT COUNT(*) FROM users WHERE id=5 AND adult_at IS NOT NULL").fetchone()[0] == 0


def test_old_person_without_a_city_gets_the_city_of_the_first_active_search(tmp_path):
    db = sqlite3.connect(tmp_path / "old.db")
    first = Users(db)
    for uid in (1, 2, 3, 4):
        first.touch(uid, "Имя", "nick")
    first.set_city(4, "moskva")
    krasnodar, moskva = Filters(cities=frozenset({"krasnodar"})), Filters(cities=frozenset({"moskva"}))
    first.add_search(1, "Поиск 1", moskva)
    first.add_search(1, "Поиск 2", krasnodar)
    first.set_search_active(1, 1, False)
    first.add_search(4, "Поиск 1", krasnodar)
    db.execute("UPDATE users SET city=NULL WHERE id IN (1, 2, 3)")
    db.execute("DELETE FROM state WHERE key=?", (CITY_FROM_SEARCH_KEY,))
    db.commit()
    Users(db)
    assert dict(db.execute("SELECT id, city FROM users ORDER BY id").fetchall()) == {1: "krasnodar", 2: None, 3: None, 4: "moskva"}
    db.execute("UPDATE users SET city=NULL WHERE id=1")
    db.commit()
    Users(db)
    assert db.execute("SELECT city FROM users WHERE id=1").fetchone()[0] is None
    db.close()


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_known_person_accepting_in_the_app_is_not_recorded_as_invited(api, fresh):
    client, _, _ = api
    userbot.users.touch(5, "Старый", "old")
    done = await client.post("/api/consent", headers=signed(5, "ref_1"), json={"kinds": ["pd"]})
    assert done.status == 200 and 5 not in userbot.billing.referrers() and userbot.users.consented(5)
