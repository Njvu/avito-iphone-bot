import asyncio
import time

import aiohttp
import httpx
import pytest

import bot.remote as remote
from bot.remote import RemoteControl


class FakeAvito:
    def __init__(self):
        self.events = []

    async def remote_screenshot(self):
        return b"\xff\xd8\xff jpeg"

    async def remote_mouse(self, kind, x, y):
        self.events.append((kind, x, y))

    async def remote_type(self, text):
        self.events.append(("text", text))

    async def remote_key(self, key):
        self.events.append(("key", key))


def test_remote_session():
    async def run():
        fa = FakeAvito()
        rc = RemoteControl(fa, "127.0.0.1", 18765, "http://127.0.0.1:18765")
        await rc.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as c:
                assert (await c.get("http://127.0.0.1:18765/c/nope")).status_code == 404
                link = rc.open()[0]
                first = await c.get(link)
                assert first.status_code == 200 and "; secure" not in first.headers["set-cookie"].lower()
                assert (await c.get(link + "/shot.jpg")).content.startswith(b"\xff\xd8\xff")
                await c.post(link + "/input", json={"type": "down", "x": 10, "y": 20})
                await c.post(link + "/input", json={"type": "text", "text": "ab12"})
                await c.post(link + "/input", json={"type": "key", "key": "Delete"})
                async with httpx.AsyncClient(trust_env=False) as other:
                    assert (await other.get(link + "/shot.jpg")).status_code == 404
                    assert (await other.get(link)).status_code == 409
                    assert (await other.get(link + "/shot.jpg")).status_code == 404
                assert (await c.get(link + "/shot.jpg")).status_code == 200
                assert (await c.get(link)).status_code == 200
                rc.close()
                assert (await c.get(link)).status_code == 404
        finally:
            await rc.stop()
        assert fa.events == [("down", 10.0, 20.0), ("text", "ab12")]

    asyncio.run(run())


def test_loopback_server_links_to_loopback(monkeypatch):
    monkeypatch.setattr(remote, "local_ip", lambda: "10.0.0.5")
    assert RemoteControl(None, "127.0.0.1", 8080).urls == ["http://127.0.0.1:8080"]
    assert RemoteControl(None, "0.0.0.0", 8080).urls == ["http://10.0.0.5:8080"]


def test_cookie_secure_only_over_https():
    async def run():
        rc = RemoteControl(FakeAvito(), "127.0.0.1", 18766, "https://captcha.example.com,http://127.0.0.1:18766")
        rc.tunnel_url = "https://abc-def.trycloudflare.com"
        await rc.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as c:
                async def cookie(**headers):
                    link = rc.open()[-1]
                    r = await c.get(link, headers=headers)
                    assert r.status_code == 200
                    return "; secure" in r.headers["set-cookie"].lower()
                assert not await cookie()
                assert await cookie(Host="captcha.example.com")
                assert await cookie(Host="abc-def.trycloudflare.com")
                assert await cookie(**{"X-Forwarded-Proto": "https"})
                assert not await cookie(Host="other.example.com")
        finally:
            await rc.stop()

    asyncio.run(run())


class StreamAvito(FakeAvito):
    def __init__(self):
        super().__init__()
        self.push = None
        self.end = None
        self.stopped = 0

    async def remote_stream(self, on_frame, on_end):
        self.push, self.end = on_frame, on_end

        async def stop():
            self.stopped += 1

        return stop


async def watch(port, cookie, token="", path=None):
    session = aiohttp.ClientSession(cookies=None)
    ws = await session.ws_connect(f"http://127.0.0.1:{port}/c/{path or token}/ws", headers={"Cookie": f"{remote.COOKIE}={cookie}"})
    return session, ws


def test_stream_rejects_without_session():
    async def run():
        rc = RemoteControl(StreamAvito(), "127.0.0.1", 18767, "http://127.0.0.1:18767")
        await rc.start()
        try:
            link = rc.open()[0]
            token = link.rsplit("/", 1)[1]
            async with aiohttp.ClientSession() as s:
                for url, headers in ((f"{link}/ws", {}), (f"{link}/ws", {"Cookie": f"{remote.COOKIE}=wrong"}),
                                     (f"http://127.0.0.1:18767/c/other/ws", {})):
                    with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                        await s.ws_connect(url, headers=headers)
                    assert e.value.status == 404
            async with httpx.AsyncClient(trust_env=False) as c:
                await c.get(link)
                cookie = c.cookies[remote.COOKIE]
            session, ws = await watch(18767, cookie, token)
            first = await ws.receive(timeout=3)
            assert first.type == aiohttp.WSMsgType.BINARY and first.data.startswith(b"\xff\xd8\xff")
            await ws.close()
            await session.close()
        finally:
            await rc.stop()

    asyncio.run(run())


def test_stream_delivers_latest_frames_at_most_15_per_second():
    async def run():
        fa = StreamAvito()
        rc = RemoteControl(fa, "127.0.0.1", 18768, "http://127.0.0.1:18768")
        await rc.start()
        try:
            link = rc.open()[0]
            async with httpx.AsyncClient(trust_env=False) as c:
                await c.get(link)
                cookie = c.cookies[remote.COOKIE]
            session, ws = await watch(18768, cookie, link.rsplit("/", 1)[1])
            await ws.receive(timeout=3)
            got = []
            start = time.monotonic()
            for n in range(100):
                fa.push(b"frame-%d" % n)
                await asyncio.sleep(0.01)
            fa.push(b"last")
            await ws.send_str("1")
            while True:
                m = await ws.receive(timeout=1)
                got.append(m.data)
                await ws.send_str("1")
                if m.data == b"last":
                    break
            spent = time.monotonic() - start
            assert got[-1] == b"last"
            assert len(got) <= spent * 15 + 2
            assert len(got) < 60
            assert got == sorted(got, key=lambda d: (d == b"last", int(d.split(b"-")[1]) if d != b"last" else 0))
            await ws.close()
            await session.close()
            for _ in range(50):
                if fa.stopped:
                    break
                await asyncio.sleep(0.05)
            assert fa.stopped == 1
        finally:
            await rc.stop()

    asyncio.run(run())


def test_closing_remote_control_stops_the_stream():
    async def run():
        fa = StreamAvito()
        rc = RemoteControl(fa, "127.0.0.1", 18769, "http://127.0.0.1:18769")
        await rc.start()
        try:
            link = rc.open()[0]
            async with httpx.AsyncClient(trust_env=False) as c:
                await c.get(link)
                cookie = c.cookies[remote.COOKIE]
            session, ws = await watch(18769, cookie, link.rsplit("/", 1)[1])
            await ws.receive(timeout=3)
            rc.close()
            while True:
                m = await ws.receive(timeout=3)
                if m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
                    break
            for _ in range(50):
                if fa.stopped:
                    break
                await asyncio.sleep(0.05)
            assert fa.stopped == 1
            await session.close()
        finally:
            await rc.stop()

    asyncio.run(run())


def test_stream_stops_when_the_page_goes_away():
    async def run():
        fa = StreamAvito()
        rc = RemoteControl(fa, "127.0.0.1", 18770, "http://127.0.0.1:18770")
        await rc.start()
        try:
            link = rc.open()[0]
            async with httpx.AsyncClient(trust_env=False) as c:
                await c.get(link)
                cookie = c.cookies[remote.COOKIE]
            session, ws = await watch(18770, cookie, link.rsplit("/", 1)[1])
            await ws.receive(timeout=3)
            fa.end()
            while (await ws.receive(timeout=3)).type == aiohttp.WSMsgType.BINARY:
                pass
            await session.close()
            for _ in range(50):
                if fa.stopped:
                    break
                await asyncio.sleep(0.05)
            assert fa.stopped == 1
        finally:
            await rc.stop()

    asyncio.run(run())


def test_page_policy_allows_its_own_socket_and_script_uses_it():
    assert "connect-src 'self' ws://a.b wss://a.b;" in remote.policy(remote.PAGE, "a.b")
    assert "new WebSocket(" in remote.PAGE and '"/ws"' in remote.PAGE
    assert "setTimeout(connect, 5000)" in remote.PAGE and "if (busy || live) return;" in remote.PAGE
    assert "URL.revokeObjectURL" in remote.PAGE


class Cdp:
    def __init__(self):
        self.handlers, self.sent, self.detached = {}, [], False

    def on(self, name, fn):
        self.handlers[name] = fn

    async def send(self, name, params=None):
        self.sent.append((name, params))

    async def detach(self):
        self.detached = True


class StreamPage:
    viewport_size = {"width": 1366, "height": 900}

    def __init__(self):
        self.handlers = {}

    def on(self, name, fn):
        self.handlers[name] = fn

    def remove_listener(self, name, fn):
        self.handlers.pop(name, None)


def test_avito_stream_acks_frames_and_stops():
    import base64
    from bot.avito import Avito

    async def run():
        cdp, page = Cdp(), StreamPage()
        a = Avito()

        class Ctx:
            pages = [page]

            async def new_cdp_session(self, p):
                return cdp

        a._ctx = Ctx()
        frames, ends = [], []
        stop = await a.remote_stream(frames.append, lambda: ends.append(1))
        start = cdp.sent[0]
        assert start[0] == "Page.startScreencast" and start[1]["format"] == "jpeg" and start[1]["maxWidth"] == 1366
        cdp.handlers["Page.screencastFrame"]({"data": base64.b64encode(b"jpeg").decode(), "sessionId": 7})
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert frames == [b"jpeg"] and ("Page.screencastFrameAck", {"sessionId": 7}) in cdp.sent
        await stop()
        assert ("Page.stopScreencast", None) in cdp.sent and cdp.detached and not page.handlers.get("close")
        cdp.handlers["Page.screencastFrame"]({"data": "", "sessionId": 8})
        assert frames == [b"jpeg"]

    asyncio.run(run())


def test_avito_stream_reports_closed_page():
    from bot.avito import Avito

    async def run():
        cdp, page = Cdp(), StreamPage()
        a = Avito()

        class Ctx:
            pages = [page]

            async def new_cdp_session(self, p):
                return cdp

        a._ctx = Ctx()
        ends = []
        await a.remote_stream(lambda b: None, lambda: ends.append(1))
        page.handlers["close"](page)
        page.handlers["close"](page)
        assert ends == [1]

    asyncio.run(run())


class IpAvito(FakeAvito):
    def __init__(self, blocked=()):
        super().__init__()
        self.proxy = "http://p1.example:1"
        self.blocked = list(blocked)

    async def remote_reload(self):
        self.events.append(("reload",))

    async def ip_blocked(self):
        return self.blocked.pop(0) if self.blocked else False


def renewer(answers):
    calls = []

    async def renew(proxy):
        calls.append(proxy)
        return answers.pop(0) if answers else True

    return renew, calls


def test_new_ip_button_changes_the_shown_browser_ip_reloads_and_is_not_pressed_twice(monkeypatch):
    async def run():
        fa = IpAvito()
        monkeypatch.setattr(remote, "own_proxies", lambda: {fa.proxy: "link"})
        rc = RemoteControl(fa, "127.0.0.1", 18766, "http://127.0.0.1:18766")
        rc.renew, calls = renewer([True])
        await rc.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as c:
                link = rc.open()[0]
                page = await c.get(link)
                assert 'id="newip"' in page.text and 'id="reload"' in page.text
                first = (await c.post(link + "/input", json={"type": "newip"})).json()
                again = (await c.post(link + "/input", json={"type": "newip"})).json()
                await c.post(link + "/input", json={"type": "reload"})
        finally:
            await rc.stop()
        assert first == {"ok": True, "note": remote.RENEW_DONE} and again == {"ok": True, "note": remote.RENEW_BUSY}
        assert calls == [fa.proxy] and fa.events == [("reload",), ("reload",)]

    asyncio.run(run())


def test_new_ip_is_refused_for_a_browser_without_a_change_link(monkeypatch):
    fa = IpAvito()
    monkeypatch.setattr(remote, "own_proxies", lambda: {fa.proxy: ""})
    rc = RemoteControl(fa, "127.0.0.1", 18767)
    rc.renew, calls = renewer([])
    assert asyncio.run(rc.new_ip()) == remote.NO_RENEW and calls == [] and fa.events == []
    rc.renew = None
    monkeypatch.setattr(remote, "own_proxies", lambda: {fa.proxy: "link"})
    assert asyncio.run(rc.new_ip()) == remote.NO_RENEW


def test_failed_change_keeps_the_page_and_says_so(monkeypatch):
    fa = IpAvito()
    monkeypatch.setattr(remote, "own_proxies", lambda: {fa.proxy: "link"})
    rc = RemoteControl(fa, "127.0.0.1", 18768)
    rc.renew, calls = renewer([False])
    assert asyncio.run(rc.new_ip()) == remote.RENEW_FAILED and calls == [fa.proxy] and fa.events == []
    assert not rc.renewing


def test_blocked_browser_gets_a_new_ip_until_the_page_opens(monkeypatch):
    fa = IpAvito(blocked=[True])
    monkeypatch.setattr(remote, "own_proxies", lambda: {fa.proxy: "link"})
    rc = RemoteControl(fa, "127.0.0.1", 18769)
    rc.renew, calls = renewer([True, True])
    assert asyncio.run(rc.unblock(fa)) == remote.UNBLOCKED
    assert calls == [fa.proxy, fa.proxy] and fa.events == [("reload",), ("reload",)]


def test_blocked_browser_gives_up_after_two_new_ips_or_a_failed_change(monkeypatch):
    fa = IpAvito(blocked=[True, True, True])
    monkeypatch.setattr(remote, "own_proxies", lambda: {fa.proxy: "link"})
    rc = RemoteControl(fa, "127.0.0.1", 18770)
    rc.renew, calls = renewer([True, True])
    assert asyncio.run(rc.unblock(fa)) == remote.STILL_BLOCKED and len(calls) == remote.UNBLOCK_TRIES
    rc.renew, calls = renewer([False])
    assert asyncio.run(rc.unblock(fa)) == remote.STILL_BLOCKED and calls == [fa.proxy]


class Chat:
    def __init__(self):
        self.said = []

    async def answer(self, text, **kwargs):
        self.said.append(text)


def test_browser_command_changes_a_blocked_ip_before_sending_the_link(monkeypatch):
    from bot import control
    fa = IpAvito(blocked=[True])
    monkeypatch.setattr(remote, "own_proxies", lambda: {fa.proxy: "link"})
    rc = RemoteControl(fa, "127.0.0.1", 18771)
    rc.renew, calls = renewer([True])
    chat = Chat()
    assert asyncio.run(control.unblock_screen(chat, rc, fa)) == remote.UNBLOCKED + "\n"
    assert len(chat.said) == 1 and "меняю IP" in chat.said[0] and calls == [fa.proxy]
    calm, quiet = IpAvito(), Chat()
    assert asyncio.run(control.unblock_screen(quiet, rc, calm)) == "" and quiet.said == []


def test_stream_sends_the_next_frame_only_after_the_viewer_got_the_last_one(monkeypatch):
    monkeypatch.setattr(remote, "ACK_WAIT_SEC", 0.6)

    async def run():
        fa = StreamAvito()
        rc = RemoteControl(fa, "127.0.0.1", 18772, "http://127.0.0.1:18772")
        await rc.start()
        try:
            link = rc.open()[0]
            async with httpx.AsyncClient(trust_env=False) as c:
                await c.get(link)
                cookie = c.cookies[remote.COOKIE]
            session, ws = await watch(18772, cookie, link.rsplit("/", 1)[1])
            await ws.receive(timeout=3)
            fa.push(b"one")
            await asyncio.sleep(0.2)
            fa.push(b"two")
            with pytest.raises(asyncio.TimeoutError):
                await ws.receive(timeout=0.3)
            await ws.send_str("1")
            assert (await ws.receive(timeout=1)).data == b"two"
            fa.push(b"three")
            started = time.monotonic()
            assert (await ws.receive(timeout=2)).data == b"three" and time.monotonic() - started >= 0.4
            await ws.close()
            await session.close()
        finally:
            await rc.stop()

    asyncio.run(run())


def test_screen_and_reload_do_not_hang_on_a_stuck_page():
    from bot import avito as av

    class Page:
        url = av.search_url("krasnodar", private=False)

        def __init__(self):
            self.calls = []

        async def screenshot(self, **kwargs):
            self.calls.append(("shot", kwargs["timeout"]))
            return b"jpeg"

        async def goto(self, url, **kwargs):
            self.calls.append(("goto", kwargs["timeout"]))

    page = Page()
    browser = av.Avito.__new__(av.Avito)
    browser._lock = asyncio.Lock()

    async def current():
        return page

    browser._page = current
    asyncio.run(browser.remote_screenshot())
    asyncio.run(browser.remote_reload())
    assert page.calls == [("shot", av.SHOT_TIMEOUT), ("goto", av.goto_timeout(page.url))] and av.SHOT_TIMEOUT <= 8000


def test_calculator_leaves_the_browser_alone_while_it_is_on_screen():
    from bot import avito as av

    browser = av.Avito.__new__(av.Avito)
    browser.on_screen_until = 0.0
    other = FakeAvito()
    rc = RemoteControl(browser, "127.0.0.1", 18773)
    rc.open()
    assert browser.on_screen() and asyncio.run(browser.api("/web/1/evaluation")) is None
    rc.close()
    assert not browser.on_screen()
    rc.open(other)
    assert other.on_screen_until > time.time() and not browser.on_screen()
    rc.close()
    assert other.on_screen_until == 0.0


def test_captcha_files_load_directly_while_avito_goes_through_the_proxy():
    from bot import avito as av

    proxy = av._pw_proxy("http://user:pass@p1.example:1000")
    assert proxy["server"] == "http://p1.example:1000" and proxy["username"] == "user"
    assert set(proxy["bypass"].split(",")) == {".geetest.com", ".hcaptcha.com", "hcaptcha.com"}
    assert "avito" not in proxy["bypass"] and av._pw_proxy(None) is None
