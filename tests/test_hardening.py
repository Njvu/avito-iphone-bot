import asyncio
import logging
import sys

import httpx
from playwright.async_api import TimeoutError as BrowserTimeout

from bot.text import redact
from bot.remote import RemoteControl
from test_remote import FakeAvito

BOT_TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawQ"


def test_captcha_page_input_rejects_bad_payloads_with_400():
    class Broken(FakeAvito):
        async def remote_key(self, key):
            raise RuntimeError("Target page, context or browser has been closed")

    async def run():
        fa = Broken()
        rc = RemoteControl(fa, "127.0.0.1", 18767, "http://127.0.0.1:18767")
        await rc.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as c:
                link = rc.open()[0]
                assert (await c.get(link)).status_code == 200
                raw = {"Content-Type": "application/json"}
                for body in (b"[1, 2]", b"\"down\"", b"null", b"{bad json", b"\xff\xfe",
                             b'{"type": "down", "x": NaN, "y": 1}', b'{"type": "move", "x": 1, "y": Infinity}',
                             b'{"type": "up", "x": "10", "y": 1}', b'{"type": "down", "x": true, "y": 1}',
                             b'{"type": "down", "y": 1}', b'{"type": "down", "x": 1e300, "y": 1}'):
                    assert (await c.post(link + "/input", content=body, headers=raw)).status_code == 400, body
                assert (await c.post(link + "/input", json={"type": "move", "x": 1.5, "y": 2})).status_code == 200
                assert (await c.post(link + "/input", json={"type": "key", "key": "Enter"})).status_code == 503
        finally:
            await rc.stop()
        assert fa.events == [("move", 1.5, 2.0)]

    asyncio.run(run())


def test_captcha_page_logs_browser_failures_with_the_error_text(caplog):
    class Broken(FakeAvito):
        async def remote_key(self, key):
            raise AttributeError("'NoneType' object has no attribute 'keyboard'")

        async def remote_type(self, text):
            raise BrowserTimeout("Timeout 30000ms exceeded")

    async def run():
        rc = RemoteControl(Broken(), "127.0.0.1", 18768, "http://127.0.0.1:18768")
        await rc.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as c:
                link = rc.open()[0]
                assert (await c.get(link)).status_code == 200
                assert (await c.post(link + "/input", json={"type": "key", "key": "Enter"})).status_code == 503
                assert (await c.post(link + "/input", json={"type": "text", "text": "abc"})).status_code == 503
        finally:
            await rc.stop()

    with caplog.at_level(logging.INFO, logger="bot.remote"):
        asyncio.run(run())
    failed = [r for r in caplog.records if r.name == "bot.remote" and "не принял" in r.getMessage()]
    assert [r.levelno for r in failed] == [logging.WARNING, logging.WARNING]
    bug, slow = failed
    assert "key: AttributeError: 'NoneType' object has no attribute 'keyboard'" in bug.getMessage() and bug.exc_info
    assert "text: TimeoutError: Timeout 30000ms exceeded" in slow.getMessage() and not slow.exc_info


def test_log_lines_never_carry_the_bot_token():
    from bot.__main__ import OneLineFormatter
    try:
        raise RuntimeError(f"GET https://api.telegram.org/file/bot{BOT_TOKEN}/photos/x.jpg 404")
    except RuntimeError:
        info = sys.exc_info()
    record = logging.LogRecord("bot", logging.WARNING, __file__, 1, "Адрес %s", (f"bot{BOT_TOKEN}/getMe",), info)
    text = OneLineFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s").format(record)
    assert "Traceback" in text and "RuntimeError" in text and "AAHdqTcvCH1vGWJx" not in text
    assert text.count("[скрыто]") == 2 and "bot[скрыто]/photos/x.jpg" in text
    assert redact("Цена 12:30, заказ 1234567:abc") == "Цена 12:30, заказ 1234567:abc"
