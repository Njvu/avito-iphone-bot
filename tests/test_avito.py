import asyncio
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

import bot.avito as av


class FakePage:
    url = "https://www.avito.ru/krasnodar"

    def __init__(self):
        self.mouse = SimpleNamespace(move=self._noop, wheel=self._noop)
        self.gotos = []

    async def _noop(self, *a, **k):
        pass

    async def goto(self, url, **k):
        self.gotos.append(url)

    async def wait_for_selector(self, *a, **k):
        pass

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        return "<html><body><div data-marker='item'></div></body></html>"

    async def title(self):
        return "iPhone"


def test_fetch_returns_at_once_and_pauses_before_next_request(monkeypatch):
    slept = []

    async def fake_sleep(sec):
        slept.append(sec)

    monkeypatch.setattr(av.asyncio, "sleep", fake_sleep)
    page = FakePage()
    a = av.Avito()
    a._ctx = SimpleNamespace(pages=[page])
    asyncio.run(a.fetch("https://www.avito.ru/krasnodar/x_1"))
    assert slept == [0.0] and a._next_request > time.monotonic() + 1
    asyncio.run(a.fetch("https://www.avito.ru/krasnodar/x_2"))
    assert slept[1] > 1 and page.gotos == ["https://www.avito.ru/krasnodar/x_1", "https://www.avito.ru/krasnodar/x_2"]


def test_fetch_restarts_missing_browser(monkeypatch):
    page = FakePage()
    a = av.Avito()
    restarts = []

    async def restart():
        restarts.append(1)
        a._ctx = SimpleNamespace(pages=[page])

    monkeypatch.setattr(a, "_restart_locked", restart)
    asyncio.run(a.fetch("https://www.avito.ru/krasnodar/x_1"))
    assert restarts == [1] and page.gotos


def test_fetch_restarts_after_page_crash():
    crashed, page = FakePage(), FakePage()

    async def crash(url, **k):
        raise Exception("Page.goto: Page crashed")

    crashed.goto = crash
    a = av.Avito()
    a.proxy = "http://u:p@127.0.0.1:1"
    a._ctx = SimpleNamespace(pages=[crashed])
    a._next_request = 0.0
    restarts = []

    async def restart():
        restarts.append(1)
        a._ctx = SimpleNamespace(pages=[page])

    a._restart_locked = restart
    html = asyncio.run(a.fetch("https://www.avito.ru/krasnodar/x_1"))
    assert restarts == [1] and page.gotos == ["https://www.avito.ru/krasnodar/x_1"] and "item" in html


def test_network_error_after_a_browser_restart_is_proxy_down_not_a_crash():
    closed, dead = FakePage(), FakePage()

    async def close(url, **k):
        raise Exception("Page.goto: Target page, context or browser has been closed")

    async def tunnel(url, **k):
        raise Exception(f"Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at {url}\nCall log:\n  - navigating")

    closed.goto, dead.goto = close, tunnel
    a = av.Avito()
    a.proxy = "http://u:p@127.0.0.1:1"
    a._ctx = SimpleNamespace(pages=[closed])
    a._next_request = 0.0
    restarts = []

    async def restart():
        restarts.append(1)
        a._ctx = SimpleNamespace(pages=[dead])

    a._restart_locked = restart
    with pytest.raises(av.ProxyDown) as error:
        asyncio.run(a.fetch("https://www.avito.ru/stavropol/x_1"))
    assert restarts == [1] and error.value.args == ("прокси не отвечает: Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED",)


def test_new_session_clears_local_storage_after_browser_restart():
    calls = []

    class Cdp:
        async def send(self, method, params):
            calls.append((method, params))

        async def detach(self):
            calls.append("detach")

    async def clear_cookies(name=None):
        calls.append("cookies")

    async def new_cdp_session(page):
        return Cdp()

    async def cookies(url=None):
        return []

    a = av.Avito()
    a._ctx = SimpleNamespace(pages=[SimpleNamespace(url="about:blank")], clear_cookies=clear_cookies,
                             new_cdp_session=new_cdp_session, cookies=cookies)
    asyncio.run(a.new_session())
    assert calls == ["cookies", ("Storage.clearDataForOrigin", {"origin": av.BASE, "storageTypes": "local_storage"}),
                     "detach"]


def test_api_pauses_outside_lock_and_hung_fetch_releases_lock(monkeypatch):
    a = av.Avito()
    locked = []
    real_sleep = asyncio.sleep

    async def fake_sleep(sec):
        locked.append(a._lock.locked())
        await real_sleep(0)

    page = FakePage()

    async def hang(*args, **kwargs):
        await real_sleep(60)

    page.evaluate = hang
    a._ctx = SimpleNamespace(pages=[page])
    monkeypatch.setattr(av.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(av, "PAGE_TIMEOUT", 50)

    async def run():
        try:
            await a.api("/web/1/x", {})
        except TimeoutError:
            return not a._lock.locked()

    assert asyncio.run(run()) is True and locked == [False]


def test_new_session_keeps_only_login_cookies():
    import asyncio
    from bot.avito import BASE, Avito

    class Page:
        url = BASE + "/krasnodar"

        async def evaluate(self, js):
            self.storage_cleared = True

    class Ctx:
        def __init__(self, names):
            self.names, self.pages = list(names), [Page()]

        async def cookies(self, url=None):
            return [{"name": n, "value": "1", "domain": ".avito.ru", "path": "/"} for n in self.names]

        async def clear_cookies(self, name=None):
            self.names = [n for n in self.names if not name.search(n)]

        async def add_cookies(self, cookies):
            raise AssertionError("login cookies must never be removed and re-added")

    a = Avito()
    a._ctx = Ctx(["u", "ft", "sessid", "auth", "_avisc", "sessid_x", "my_auth"])
    asyncio.run(a.new_session())
    assert sorted(a._ctx.names) == ["auth", "sessid"] and a._ctx.pages[0].storage_cleared and a.cleared_at is not None


def test_item_pages_open_in_a_fresh_tab_and_search_stays_in_the_first():
    class Tab:
        def __init__(self, url):
            self.url = url

        async def close(self):
            Ctx.pages.remove(self)

    search = Tab("https://www.avito.ru/krasnodar/telefony/mobilnye_telefony/apple")

    class Ctx:
        pages = [search]

        async def new_page(self):
            tab = Tab("about:blank")
            Ctx.pages.append(tab)
            return tab

    avito = av.Avito()
    avito._ctx = Ctx()

    async def run():
        return [await avito._tab(False), await avito._tab(True), await avito._tab(True)]

    first, item, again = asyncio.run(run())
    assert first == (search, search.url) and item[1] == search.url and again[0] is not item[0]
    assert Ctx.pages == [search, again[0]]


def test_recycled_search_tab_replaces_the_old_one():
    class Tab:
        def __init__(self, url):
            self.url = url

        async def goto(self, url, **kw):
            self.url = url

        async def wait_for_selector(self, *a, **kw):
            return None

        async def content(self):
            return "<div data-marker=item></div>"

        async def title(self):
            return "Купить iPhone"

        async def close(self):
            Ctx.pages.remove(self)

    old = Tab("https://www.avito.ru/krasnodar/telefony")

    class Ctx:
        pages = [old]

        async def new_page(self):
            tab = Tab("about:blank")
            Ctx.pages.append(tab)
            return tab

    avito = av.Avito()
    avito._ctx = Ctx()

    async def run():
        first = await avito._page()
        ok = await avito.recycle("https://www.avito.ru/krasnodar/telefony/mobilnye_telefony/apple")
        return first, ok, await avito._page()

    first, ok, now = asyncio.run(run())
    assert first is old and ok and now is not old and Ctx.pages == [now]


def test_search_url_is_unique_to_skip_the_list_cache():
    urls = {av.search_url("krasnodar", 2) for _ in range(5)}
    assert len(urls) > 1
    for url in urls:
        query = parse_qs(urlsplit(url).query)
        assert query["s"] == ["104"] and query["user"] == ["1"] and query["p"] == ["2"]
        assert 900_000 <= int(query["pmax"][0]) <= 999_999


def test_login_state_is_unknown_without_a_browser_or_when_cookies_fail():
    import asyncio
    from bot.avito import Avito

    class Ctx:
        def __init__(self, names=(), error=None):
            self.names, self.error = names, error

        async def cookies(self, url=None):
            if self.error:
                raise self.error
            return [{"name": n} for n in self.names]

    a = Avito()
    a._ctx = None
    assert asyncio.run(a.login_state()) is None
    a._ctx = Ctx(error=RuntimeError("Target page, context or browser has been closed"))
    assert asyncio.run(a.login_state()) is None and asyncio.run(a.cookie_names()) == set()
    a._ctx = Ctx(error=TimeoutError())
    assert asyncio.run(a.login_state()) is None
    a._ctx = Ctx(["u", "sessid"])
    assert asyncio.run(a.login_state()) is None
    a.note_login('<a data-marker="header/login-button" href="/#login?authsrc=h">Вход и регистрация</a>')
    assert asyncio.run(a.login_state()) is False
    a._ctx = Ctx(["u"])
    assert asyncio.run(a.login_state()) is False and a.login_why == "нет куки входа"
