import asyncio
import base64
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import PinChatMessage

from bot import admin_ops, adminapi, control
from bot.captcha import NEW_IMAGE
from bot.config import settings
from bot.monitor import BROWSER_PAUSE_KEY
from test_webapp import api, head  # noqa: F401

ADMIN, OTHER_ADMIN, GROUP = 99, 5, -100777
URL = "/api/admin/ops"
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
JPEG = b"\xff\xd8\xff\xe0" + b"pixels"


class FakeStore:
    def __init__(self):
        self.state = {"paused": "0"}

    def get_state(self, key, default=None):
        return self.state.get(key, default)

    def set_state(self, key, value):
        self.state[key] = str(value)

    def sent_count(self, hours):
        return 0

    def recent_sent(self, n):
        return []

    def channels(self, default=0):
        return [GROUP]

    def admin_ids(self, owners):
        return {ADMIN, OTHER_ADMIN}


class FakeAvito:
    proxy = "socks5://user:secret@mobile.proxy:1080"

    def __init__(self):
        self.kind, self.screen, self.shown, self.fail = "text", PNG, [], None

    async def page_screenshot(self):
        if self.fail:
            raise self.fail
        return self.screen

    async def captcha_image(self):
        return JPEG

    async def captcha_kind(self):
        return self.kind

    async def login_state(self):
        return True

    async def show(self, url):
        self.shown.append(url)
        if self.fail:
            raise self.fail


class FakeRemote:
    def __init__(self, urls):
        self.urls, self.port, self.expires, self.opened, self.closed = urls, 8765, time.time() + 900, 0, 0

    def open(self):
        self.opened += 1
        return self.urls

    def close(self):
        self.closed += 1

    def links(self):
        return self.urls if self.opened else []


class FakeCaptcha:
    def __init__(self):
        self.answers = []

    def answer(self, text):
        self.answers.append(text)


class FakeMonitor:
    def __init__(self):
        self.status = {"captcha_wait": False}
        self.avito, self.captcha = FakeAvito(), FakeCaptcha()
        self.remote = FakeRemote(["https://bot.example.ru/c/token"])
        self.wanted, self.rotations = None, 0
        self.extra = []

    def shown_lanes(self):
        return [SimpleNamespace(n=n, avito=avito, proxy=avito.proxy)
                for n, avito in [(1, self.avito), *((lane.n, lane.avito) for lane in self.extra)]]

    def count(self, kind):
        return 0

    def window(self):
        return 3600

    def recent_lags(self):
        return []

    def lags_by_city(self):
        return {}

    def request_rotation(self):
        self.rotations += 1
        if not self.wanted or self.wanted.done():
            self.wanted = asyncio.get_running_loop().create_future()
        return self.wanted


@pytest.fixture(autouse=True)
def owner(monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {ADMIN})


@pytest.fixture
def ops(monkeypatch, tmp_path):
    context = SimpleNamespace(store=FakeStore(), monitor=FakeMonitor(), status_text=lambda private=True: "<b>📊 Статус</b>\n🟢 Мониторинг работает")
    monkeypatch.setattr(control, "ctx", context, raising=False)
    monkeypatch.setitem(adminapi.hooks, "status", context.status_text)
    monkeypatch.setattr(control, "LOG", tmp_path / "bot.log")
    yield context
    admin_ops.rotation_chats.clear()


@pytest.fixture
def chat(api, monkeypatch):
    _, app, _ = api
    bot = app.bot
    bot.messages, bot.pins, bot.pin_error = [], [], None

    async def send_message(chat_id, text, **kw):
        bot.messages.append((chat_id, text, kw))
        return SimpleNamespace(message_id=500 + len(bot.messages))

    async def pin_chat_message(chat_id, message_id, **kw):
        if bot.pin_error:
            raise bot.pin_error
        bot.pins.append((chat_id, message_id))

    monkeypatch.setattr(bot, "send_message", send_message, raising=False)
    monkeypatch.setattr(bot, "pin_chat_message", pin_chat_message, raising=False)
    return bot


async def admin(client):
    await client.get("/api/me", headers=head(ADMIN))
    return head(ADMIN)


def log_line(moment: datetime, level: str, text: str) -> str:
    return f"{moment:%Y-%m-%d %H:%M:%S},123 {level} bot.monitor: {text}"


@pytest.mark.asyncio
async def test_only_admins_reach_ops(api, ops):
    client, _, _ = api
    await client.get("/api/me", headers=head())
    for method, path in (("GET", "/status"), ("POST", "/restart"), ("POST", "/rotate"), ("POST", "/captcha")):
        assert (await client.request(method, URL + path, headers=head(), json={})).status == 403
        assert (await client.request(method, URL + path, json={})).status == 401
    assert all(path.startswith(f"{URL}/") for _, path, _ in admin_ops.ROUTES)


@pytest.mark.asyncio
async def test_status_shows_state_live_place_and_help(api, ops):
    client, _, _ = api
    h = await admin(client)
    ops.store.state.update({"paused": "1", control.LIVE_KEY: f"{GROUP}:5:7",
                            BROWSER_PAUSE_KEY: str(time.time() + 600)})
    ops.monitor.status["captcha_wait"] = True
    data = await (await client.get(f"{URL}/status", headers=h)).json()
    assert data["status"].startswith("<b>📊 Статус</b>") and "За последний час" in data["speed"]
    assert data["paused"] is data["captcha_wait"] is data["remote"] is True
    assert data["live"] == {"chat": GROUP, "message": 5, "thread": 7, "mine": False, "group": True}
    assert data["uid"] == ADMIN and data["debug"] == control.debug_help(True) and data["browser_until"] and data["owner"] is True
    ops.store.state.update({control.LIVE_KEY: "", BROWSER_PAUSE_KEY: str(time.time() - 5)})
    ops.monitor.remote = None
    data = await (await client.get(f"{URL}/status", headers=h)).json()
    assert data["live"] is None and data["browser_until"] is None and data["remote"] is False


@pytest.mark.asyncio
async def test_log_tail_and_errors_read_the_log(api, ops):
    client, _, _ = api
    h = await admin(client)
    assert (await (await client.get(f"{URL}/log", headers=h)).json())["lines"] == []
    now = datetime.now()
    control.LOG.write_text("\n".join([
        log_line(now - timedelta(hours=3), "WARNING", "старое предупреждение 1"),
        log_line(now - timedelta(minutes=9), "WARNING", "Авито ответил 429, пауза 30 с"),
        log_line(now - timedelta(minutes=8), "INFO", "Проверка: 50 объявлений"),
        log_line(now - timedelta(minutes=7), "WARNING", "Авито ответил 503, пауза 60 с"),
        log_line(now - timedelta(minutes=6), "ERROR", "Калькулятор упал"),
        log_line(now - timedelta(minutes=5), "INFO", "Пост: iPhone 13"),
    ]) + "\n", encoding="utf-8")
    tail = await (await client.get(f"{URL}/log?lines=2", headers=h)).json()
    assert tail["count"] == 2 and tail["lines"] == [f"{now - timedelta(minutes=6):%H:%M:%S} Калькулятор упал",
                                                     f"{now - timedelta(minutes=5):%H:%M:%S} Пост: iPhone 13"]
    assert len((await (await client.get(f"{URL}/log", headers=h)).json())["lines"]) == 6
    for bad in ("0", "201", "abc", "-1", "²", "1.5"):
        assert (await client.get(f"{URL}/log?lines={bad}", headers=h)).status == 400, bad
    found = await (await client.get(f"{URL}/errors", headers=h)).json()
    assert found["minutes"] == 60 and found["count"] == 3
    assert found["kinds"][0] == {"text": "Авито ответил #, пауза # с", "count": 2}
    assert found["lines"][-1].endswith("Калькулятор упал") and len(found["lines"]) == 3
    assert (await (await client.get(f"{URL}/errors?minutes=600", headers=h)).json())["count"] == 4
    for bad in ("0", "10081", "x"):
        assert (await client.get(f"{URL}/errors?minutes={bad}", headers=h)).status == 400, bad


@pytest.mark.asyncio
async def test_log_file_goes_to_the_admin_chat(api, ops):
    client, app, _ = api
    h = await admin(client)
    assert (await client.post(f"{URL}/logfile", headers=h, json={})).status == 400 and not app.bot.documents
    control.LOG.write_text("строка\n", encoding="utf-8")
    assert (await client.post(f"{URL}/logfile", headers=h, json={})).status == 200
    assert app.bot.documents == [(ADMIN, "bot.log")]


@pytest.mark.asyncio
async def test_ip_shows_what_avito_sees_with_a_masked_proxy(api, ops, monkeypatch):
    client, _, _ = api
    h = await admin(client)
    asked = []

    async def ip_info(proxy):
        asked.append(proxy)
        return "RU PJSC MegaFon 203.0.113.7"

    monkeypatch.setattr(control, "direct_ip_info", ip_info)
    data = await (await client.get(f"{URL}/ip", headers=h)).json()
    assert data == {"ip": "RU PJSC MegaFon 203.0.113.7", "proxy": "socks5://mobile.proxy:1080", "account": True}
    assert asked == [FakeAvito.proxy]
    second = FakeAvito()
    second.proxy = "http://user:secret@lane2.proxy:2000"

    async def lost():
        return False

    second.login_state = lost
    ops.monitor.extra.append(SimpleNamespace(n=2, avito=second))
    data = await (await client.get(f"{URL}/ip", headers=h)).json()
    assert data["account"] is True and [(lane["n"], lane["account"]) for lane in data["lanes"]] == [(1, True), (2, False)]
    assert data["lanes"][1]["proxy"] == "http://lane2.proxy:2000" and "secret" not in str(data)


@pytest.mark.asyncio
async def test_ip_panel_survives_a_typo_in_the_proxy_port(api, ops, monkeypatch):
    client, _, _ = api
    h = await admin(client)

    async def ip_info(proxy):
        return "RU"

    monkeypatch.setattr(control, "direct_ip_info", ip_info)
    ops.monitor.avito.proxy = "http://user:secret@1.2.3.4:abc"
    response = await client.get(f"{URL}/ip", headers=h)
    data = await response.json()
    assert response.status == 200 and data["proxy"] == "http://1.2.3.4" and "secret" not in str(data)


@pytest.mark.asyncio
async def test_rotate_answers_at_once_and_reports_to_the_chat(api, ops, chat, monkeypatch):
    client, _, _ = api
    h = await admin(client)
    assert await (await client.post(f"{URL}/rotate", headers=h, json={})).json() == {"started": True}
    assert await (await client.post(f"{URL}/rotate", headers=h, json={})).json() == {"started": False}
    assert ops.monitor.rotations == 1 and not chat.messages
    ops.monitor.wanted.set_result(True)
    await asyncio.gather(*admin_ops.background)
    assert [m[:2] for m in chat.messages] == [(ADMIN, "✅ IP сменён.")] and not admin_ops.rotation_chats
    await client.post(f"{URL}/rotate", headers=h, json={})
    ops.monitor.wanted.set_result(False)
    await asyncio.gather(*admin_ops.background)
    assert chat.messages[-1][1] == "⚠️ Сменить IP не удалось (или прокси без смены по ссылке)."
    monkeypatch.setattr(admin_ops, "ROTATE_WAIT_SEC", 0.01)
    await client.post(f"{URL}/rotate", headers=h, json={})
    await asyncio.gather(*admin_ops.background)
    assert chat.messages[-1][1].startswith("⏳ Смена IP ещё не выполнена") and ops.monitor.rotations == 3
    assert not ops.monitor.wanted.done()


@pytest.mark.asyncio
async def test_restart_is_scheduled_for_the_admin(api, ops, monkeypatch):
    client, _, _ = api
    h = await admin(client)
    asked = []
    monkeypatch.setattr(control, "schedule_restart", asked.append)
    assert (await client.get(f"{URL}/restart", headers=h)).status == 405
    data = await (await client.post(f"{URL}/restart", headers=h, json={})).json()
    assert asked == [ADMIN] and data["message"] == admin_ops.RESTART_TEXT


@pytest.mark.asyncio
async def test_browser_pauses_search_and_gives_the_link(api, ops):
    client, _, _ = api
    h = await admin(client)
    remote, state = ops.monitor.remote, ops.store.state
    data = await (await client.post(f"{URL}/browser", headers=h, json={})).json()
    assert state["paused"] == "1" and state[BROWSER_PAUSE_KEY] == str(remote.expires) and remote.opened == 1
    assert ops.monitor.avito.shown and ops.monitor.avito.shown[0].startswith("https://www.avito.ru/")
    assert data["browser"] == {"urls": remote.urls, "hint": ""} and data["browser_until"] and data["paused"] is True
    remote.urls = ["http://127.0.0.1:8765/c/token"]
    ops.monitor.avito.fail = TimeoutError()
    tunnel = await (await client.post(f"{URL}/browser", headers=h, json={})).json()
    assert tunnel["browser"]["hint"] == control.browser_hint(remote.urls, remote.port) and "ssh" in tunnel["browser"]["hint"]
    assert remote.closed == 0
    adminapi.set_paused(False, ADMIN)
    resumed = await (await client.get(f"{URL}/status", headers=h)).json()
    assert state["paused"] == "0" and state[BROWSER_PAUSE_KEY] == "" and resumed["browser_until"] is None and remote.closed == 1
    ops.monitor.remote = None
    refused = await client.post(f"{URL}/browser", headers=h, json={})
    assert refused.status == 400 and "REMOTE_ENABLED" in (await refused.json())["error"] and state["paused"] == "0"


@pytest.mark.asyncio
async def test_captcha_can_be_answered_from_the_app(api, ops):
    client, _, _ = api
    h = await admin(client)
    answers, avito = ops.monitor.captcha.answers, ops.monitor.avito
    assert await (await client.get(f"{URL}/captcha", headers=h)).json() == {"waiting": False}
    assert (await client.post(f"{URL}/captcha", headers=h, json={"text": "ab12"})).status == 400
    assert (await client.post(f"{URL}/captcha/new", headers=h, json={})).status == 400
    ops.monitor.status["captcha_wait"] = True
    shown = await (await client.get(f"{URL}/captcha", headers=h)).json()
    assert shown == {"waiting": True, "kind": "text", "image": "data:image/jpeg;base64," + base64.b64encode(JPEG).decode(), "links": []}
    for bad in ({"text": ""}, {"text": "a b"}, {"text": NEW_IMAGE}, {"text": 5}, {"text": "x" * 21}, {}):
        assert (await client.post(f"{URL}/captcha", headers=h, json=bad)).status == 400, bad
    assert not answers
    sent = await (await client.post(f"{URL}/captcha", headers=h, json={"text": " ab12 "})).json()
    assert answers == ["ab12"] and "Итог придёт в чат" in sent["message"]
    assert (await client.post(f"{URL}/captcha/new", headers=h, json={})).status == 200 and answers[-1] == NEW_IMAGE
    avito.kind = "interactive"
    page = await (await client.get(f"{URL}/captcha", headers=h)).json()
    assert page["kind"] == "interactive" and page["image"].startswith("data:image/png;base64,") and page["links"] == []
    ops.monitor.remote.open()
    assert (await (await client.get(f"{URL}/captcha", headers=h)).json())["links"] == ["https://bot.example.ru/c/token"]
    refused = await client.post(f"{URL}/captcha", headers=h, json={"text": "ab12"})
    assert refused.status == 400 and "браузере бота" in (await refused.json())["error"] and len(answers) == 2
    assert (await client.post(f"{URL}/captcha/new", headers=h, json={})).status == 400 and len(answers) == 2


@pytest.mark.asyncio
async def test_live_status_off_and_moved_to_the_admin_chat(api, ops, chat):
    client, _, _ = api
    h = await admin(client)
    state = ops.store.state
    state[control.LIVE_KEY] = f"{GROUP}:5:"
    off = await (await client.post(f"{URL}/live/off", headers=h, json={})).json()
    assert state[control.LIVE_KEY] == "" and off["live"] is None
    here = await (await client.post(f"{URL}/live/here", headers=h, json={})).json()
    target, text, kw = chat.messages[-1]
    assert target == ADMIN and text.startswith("<b>📊 Статус</b>") and kw["parse_mode"] == "HTML"
    assert state[control.LIVE_KEY] == f"{ADMIN}:501:" and chat.pins == [(ADMIN, 501)]
    assert here["live"] == {"chat": ADMIN, "message": 501, "thread": None, "mine": True, "group": False}
    chat.pin_error = TelegramBadRequest(PinChatMessage(chat_id=ADMIN, message_id=502), "not enough rights")
    unpinned = await (await client.post(f"{URL}/live/here", headers=h, json={})).json()
    assert state[control.LIVE_KEY] == f"{ADMIN}:502:" and "закрепите вручную" in unpinned["message"]


class ChatMessage:
    def __init__(self, uid):
        self.from_user = SimpleNamespace(id=uid)
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)


@pytest.mark.asyncio
async def test_status_carries_the_health_state_for_the_pill(api, ops, monkeypatch):
    client, _, _ = api
    h = await admin(client)
    monkeypatch.delitem(adminapi.hooks, "health", raising=False)
    assert (await (await client.get(f"{URL}/status", headers=h)).json())["health"] is None
    monkeypatch.setitem(adminapi.hooks, "health", lambda: ("late", "⚠️ Нет проверок 20 мин"))
    data = await (await client.get(f"{URL}/status", headers=h)).json()
    assert data["health"] == {"key": "late", "title": "⚠️ Нет проверок 20 мин"}


def aged(path, moment: datetime) -> None:
    import os
    os.utime(path, (moment.timestamp(), moment.timestamp()))


@pytest.mark.asyncio
async def test_errors_read_rotated_logs_and_say_what_time_they_cover(api, ops):
    client, _, _ = api
    h = await admin(client)
    now = datetime.now()
    first = now - timedelta(hours=7)
    older = control.LOG.with_name("bot.log.2")
    older.write_text(log_line(now - timedelta(hours=1), "WARNING", "не должно читаться") + "\n", encoding="utf-8")
    aged(older, now - timedelta(hours=30))
    rotated = control.LOG.with_name("bot.log.1")
    rotated.write_text("\n".join([log_line(first, "INFO", "старт"),
                                  log_line(now - timedelta(hours=5), "WARNING", "Авито ответил 429, пауза 30 с")]) + "\n", encoding="utf-8")
    aged(rotated, now - timedelta(hours=5))
    control.LOG.write_text(log_line(now - timedelta(minutes=3), "ERROR", "Калькулятор упал") + "\n", encoding="utf-8")
    assert control.log_files() == [older, rotated, control.LOG]
    found = await (await client.get(f"{URL}/errors?minutes=1440", headers=h)).json()
    assert found["count"] == 2 and found["partial"] is False
    assert datetime.fromisoformat(found["from"]) < now - timedelta(hours=24)
    assert [line.split(" ", 1)[1] for line in found["lines"]] == ["Авито ответил 429, пауза 30 с", "Калькулятор упал"]
    older.unlink()
    found = await (await client.get(f"{URL}/errors?minutes=1440", headers=h)).json()
    assert found["count"] == 2 and found["partial"] is True and found["from"] == adminapi.stamp(first.replace(microsecond=0))
    rotated.unlink()
    control.LOG.write_text("\n".join([log_line(now - timedelta(hours=2), "INFO", "старт"),
                                      log_line(now - timedelta(minutes=3), "ERROR", "Калькулятор упал")]) + "\n", encoding="utf-8")
    found = await (await client.get(f"{URL}/errors?minutes=1440", headers=h)).json()
    assert found["count"] == 1 and found["partial"] is True
    assert datetime.fromisoformat(found["from"]) > now - timedelta(minutes=1440)
    found = await (await client.get(f"{URL}/errors?minutes=60", headers=h)).json()
    assert found["count"] == 1 and found["partial"] is False
