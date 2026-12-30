import asyncio
from types import SimpleNamespace

import bot.control as control
import bot.monitor as mon
from bot.config import settings
from bot.db import Store
from bot.remote import RemoteControl


class Browser:
    def __init__(self, name="b", logged=True, fail_start=False):
        self.name, self.logged, self.fail_start, self.events = name, logged, fail_start, []

    async def start(self):
        self.events.append("start")
        if self.fail_start:
            raise RuntimeError("no chromium")

    async def show(self, url):
        self.events.append(("show", url))

    async def login_state(self):
        return self.logged

    async def close(self):
        self.events.append("close")


def test_remote_page_shows_the_second_browser_until_closed():
    async def run():
        home, guest = Browser("home"), Browser("guest")
        rc = RemoteControl(home, "127.0.0.1", 18790)
        rc.open(guest, own=True)
        assert rc.avito is guest and rc.token
        rc.close()
        assert rc.avito is home and rc.token is None
        await asyncio.gather(*rc.closing)
        assert guest.events == ["close"] and home.events == []

    asyncio.run(run())


def test_opening_the_main_browser_closes_the_second_one():
    async def run():
        home, guest = Browser("home"), Browser("guest")
        rc = RemoteControl(home, "127.0.0.1", 18791)
        rc.open(guest, own=True)
        rc.open()
        assert rc.avito is home and rc.token
        await asyncio.gather(*rc.closing)
        assert guest.events == ["close"]

    asyncio.run(run())


def test_running_lane_browser_is_shown_but_never_closed():
    async def run():
        home, lane = Browser("home"), Browser("lane")
        rc = RemoteControl(home, "127.0.0.1", 18792)
        rc.open(lane)
        assert rc.avito is lane
        rc.close()
        assert rc.avito is home and not rc.closing and lane.events == []

    asyncio.run(run())


def test_close_without_a_second_browser_needs_no_event_loop():
    rc = RemoteControl(Browser(), "127.0.0.1", 18793)
    rc.open()
    rc.close()
    assert rc.token is None


def _setup(tmp_path, monkeypatch, proxies=("http://p1:1", "http://p2:2")):
    monkeypatch.setattr(settings, "admin_ids", {1})
    monkeypatch.setattr(control, "own_proxies", lambda: dict.fromkeys(proxies, ""))
    store = Store(tmp_path / "t.sqlite")
    m = mon.Monitor(None, store, Browser("home"))
    control.setup(store, m, lambda private=True: "STATUS", lambda: asyncio.sleep(0))
    opened = []

    class Remote:
        expires, port, ttl = 1_790_000_900.0, 8080, 900

        def hold(self, browser):
            pass

        def open(self, browser=None, own=False):
            opened.append((browser, own))
            return ["https://example.com/c/token"]

    m.remote = Remote()
    return store, m, opened


class Msg:
    def __init__(self, answers, chat_type="private", uid=1):
        self.chat = SimpleNamespace(type=chat_type, id=uid)
        self.from_user = SimpleNamespace(id=uid)
        self.answers = answers

    async def answer(self, text, **kw):
        self.answers.append(text)


def test_browser2_starts_the_second_browser_pauses_search_and_sends_a_link(tmp_path, monkeypatch):
    store, m, opened = _setup(tmp_path, monkeypatch)
    started = []
    m.lane_browser = lambda proxy: started.append(proxy) or Browser("second")
    answers = []
    asyncio.run(control.cmd_browser2(Msg(answers, "supergroup")))
    assert "в личке" in answers[0] and not started and store.get_state("paused") != "1"
    asyncio.run(control.cmd_browser2(Msg(answers)))
    browser, own = opened[0]
    assert started == ["http://p2:2"] and own and browser.events == ["start", ("show", "https://www.avito.ru")]
    assert store.get_state("paused") == "1" and store.get_state("browser_pause_until") == "1790000900.0"
    assert "Второй браузер" in answers[1] and "https://example.com/c/token" in answers[1] and "/resume" in answers[1]


def test_browser2_reuses_a_running_lane_browser(tmp_path, monkeypatch):
    store, m, opened = _setup(tmp_path, monkeypatch)
    lane = SimpleNamespace(started=True, avito=Browser("lane"))
    m.lanes.append(lane)
    m.lane_browser = lambda proxy: (_ for _ in ()).throw(AssertionError("no new browser"))
    asyncio.run(control.cmd_browser2(Msg([])))
    assert opened == [(lane.avito, False)] and lane.avito.events == [("show", "https://www.avito.ru")]


def test_browser2_needs_a_second_proxy_and_reports_a_failed_start(tmp_path, monkeypatch):
    store, m, opened = _setup(tmp_path, monkeypatch, proxies=("http://p1:1",))
    answers = []
    asyncio.run(control.cmd_browser2(Msg(answers)))
    assert "Второго прокси нет" in answers[0] and not opened
    store, m, opened = _setup(tmp_path, monkeypatch)
    broken = Browser("second", fail_start=True)
    m.lane_browser = lambda proxy: broken
    asyncio.run(control.cmd_browser2(Msg(answers)))
    assert "не запустился" in answers[1] and broken.events == ["start", "close"] and not opened
    assert store.get_state("paused") != "1"


def test_browser2_is_for_owners_only(tmp_path, monkeypatch):
    store, m, opened = _setup(tmp_path, monkeypatch)
    answers = []
    asyncio.run(control.cmd_browser2(Msg(answers, uid=2)))
    assert not opened and store.get_state("paused") != "1"
