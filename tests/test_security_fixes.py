import asyncio
from types import SimpleNamespace

import httpx
import pytest

import bot.__main__ as ui
import bot.remote as remote_mod
from bot import adminapi, control
from bot import monitor as mon
from bot.config import settings
from bot.db import Store
from bot.remote import RemoteControl
from test_remote import FakeAvito as ScreenAvito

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
    adminapi.set_paused(False, CHIEF)
    assert remote.closed == 3 and db.get_state("paused") == "0"
    monitor.status["captcha_wait"] = True
    asyncio.run(ui.cmd_pause(ChatMsg("/resume")))
    adminapi.set_paused(False, CHIEF)
    assert remote.closed == 3


