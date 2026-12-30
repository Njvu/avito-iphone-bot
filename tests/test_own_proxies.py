import asyncio
import logging
import time
from types import SimpleNamespace

import httpx
import pytest

import bot.monitor as mon
from bot.config import Settings, settings
from bot.db import Store
from bot.proxies import own_proxies

P1, P2 = "http://u1:secret1@lte.example:9001", "http://u2:secret2@lte.example:9002"
L1, L2 = "https://lte.example/changeip?key=key1", "https://lte.example/changeip?key=key2"
POOL = "http://u:p@pool.example:3128"
REAL_SLEEP = asyncio.sleep


async def spin():
    for _ in range(10):
        await REAL_SLEEP(0)


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append(text)
        return SimpleNamespace(message_id=1)


class Avito:
    def __init__(self, proxy):
        self.proxy, self.switches, self.sessions, self.restarts = proxy, [], 0, 0

    async def set_proxy(self, proxy):
        self.proxy = proxy
        self.switches.append(proxy)

    async def new_session(self):
        self.sessions += 1

    async def restart(self):
        self.restarts += 1

    async def page_blocked(self):
        return False

    async def captcha_kind(self):
        return None


class Links:
    def __init__(self):
        self.calls, self.fail, self.gate = [], set(), None

    def __call__(self, *a, **k):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url):
        self.calls.append(url)
        if self.gate:
            await self.gate.wait()
        if url in self.fail:
            raise httpx.ConnectError(f"connection failed: {url}")
        return httpx.Response(200, json={"status": "ok", "new_ip": "9.9.9.9"})


@pytest.fixture
def own(monkeypatch, tmp_path):
    state = SimpleNamespace(clock=1000.0, slept=[], later=asyncio.Event(), links=Links())

    async def sleep(sec):
        state.slept.append(sec)
        if sec == mon.OWN_RETRY_SEC:
            await state.later.wait()
        await REAL_SLEEP(0)

    monkeypatch.setattr(mon, "time", SimpleNamespace(monotonic=lambda: state.clock, time=time.time))
    monkeypatch.setattr(mon.asyncio, "sleep", sleep)
    monkeypatch.setattr(mon.httpx, "AsyncClient", state.links)
    for name, value in (("proxy_url", P1), ("proxy_rotate_url", L1), ("proxy_url_2", P2), ("proxy_rotate_url_2", L2),
                        ("proxy_rotate_wait", 15), ("proxy_rotate_every", 0), ("proxy_list", []),
                        ("free_proxies", False), ("captcha_relay", False)):
        monkeypatch.setattr(settings, name, value)
    state.avito = Avito(P1)
    state.m = mon.Monitor(Bot(), Store(tmp_path / "t.sqlite"), state.avito)
    return state


def blocked():
    return mon.Blocked("Доступ ограничен")


def down():
    return mon.ProxyDown("прокси не отвечает: net::ERR_TUNNEL_CONNECTION_FAILED")


def test_second_proxy_is_read_from_env_in_host_port_login_password_form(monkeypatch):
    monkeypatch.setenv("PROXY_URL_2", "5.6.7.8:9002:user2:pass2")
    monkeypatch.setenv("PROXY_ROTATE_URL_2", " https://lte.example/changeip?key=k2 ")
    s = Settings()
    assert s.proxy_url_2 == "http://user2:pass2@5.6.7.8:9002"
    assert s.proxy_rotate_url_2 == "https://lte.example/changeip?key=k2"
    monkeypatch.delenv("PROXY_URL_2")
    monkeypatch.delenv("PROXY_ROTATE_URL_2")
    assert (Settings().proxy_url_2, Settings().proxy_rotate_url_2) == ("", "")


def test_own_proxies_skip_an_empty_or_repeated_second_one(own, monkeypatch):
    assert own_proxies() == {P1: L1, P2: L2}
    monkeypatch.setattr(settings, "proxy_url_2", P1)
    assert own_proxies() == {P1: L1}
    monkeypatch.setattr(settings, "proxy_url_2", "")
    assert own_proxies() == {P1: L1}


def test_block_switches_to_the_other_proxy_at_once_and_renews_the_blocked_one_in_background(own):
    m, avito, links = own.m, own.avito, own.links

    async def run():
        links.gate = asyncio.Event()
        await asyncio.wait_for(m.on_blocked(blocked()), 2)
        assert avito.proxy == P2 and avito.switches == [P2] and avito.sessions == 1
        await spin()
        assert links.calls == [L1] and not m.renewing[P1].done()
        assert m.spare(P2) is None
        links.gate.set()
        await spin()
        assert m.renewing[P1].done()

    asyncio.run(run())
    assert m.ready_at[P1] == own.clock + settings.proxy_rotate_wait
    assert own.slept == [] and avito.restarts == 0 and m.proxy_down == 0


def test_no_switch_back_before_the_blocked_proxy_has_a_new_ip(own):
    m, avito, links = own.m, own.avito, own.links

    async def run():
        await m.on_blocked(blocked())
        await spin()
        assert m.ready_at[P1] == own.clock + 15
        own.clock += 14
        await m.on_blocked(blocked())
        assert avito.proxy == P2 and avito.switches == [P2] and links.calls == [L1, L2]
        assert own.slept == [15] and avito.restarts == 1
        own.clock += 1
        await m.on_blocked(blocked())
        await spin()

    asyncio.run(run())
    assert avito.proxy == P1 and avito.switches == [P2, P1] and links.calls == [L1, L2, L2]
    assert m.ready_at[P2] == own.clock + 15 and own.slept == [15]


def test_failed_link_keeps_the_proxy_out_for_ten_minutes_and_retries_later(own):
    m, avito, links = own.m, own.avito, own.links
    links.fail = {L1}

    async def run():
        await m.on_blocked(blocked())
        await spin()
        assert links.calls == [L1] and m.ready_at[P1] == own.clock + mon.OWN_RETRY_SEC
        assert own.slept == [mon.OWN_RETRY_SEC]
        own.clock += mon.OWN_RETRY_SEC - 1
        await m.on_blocked(blocked())
        assert avito.proxy == P2 and avito.switches == [P2] and links.calls == [L1, L2]
        links.fail.clear()
        own.clock += 1
        own.later.set()
        await spin()

    asyncio.run(run())
    assert links.calls == [L1, L2, L1] and m.ready_at[P1] == own.clock + 15 and m.renewing[P1].done()


def test_retry_stops_when_the_proxy_is_back_in_use(own):
    m, avito, links = own.m, own.avito, own.links
    links.fail = {L1}

    async def run():
        await m.on_blocked(blocked())
        await spin()
        avito.proxy = P1
        own.later.set()
        await spin()

    asyncio.run(run())
    assert links.calls == [L1] and m.renewing[P1].done()


def test_proxy_down_fails_over_and_keeps_the_dead_one_out_for_a_few_minutes(own):
    m, avito, links = own.m, own.avito, own.links

    async def run():
        await m.on_blocked(down())
        await spin()
        assert avito.proxy == P2 and avito.sessions == 0 and own.slept == [] and m.proxy_down == 1
        assert links.calls == [L1] and m.ready_at[P1] == own.clock + mon.OWN_DOWN_SEC
        own.clock += 60
        await m.on_blocked(down())

    asyncio.run(run())
    assert avito.proxy == P2 and avito.switches == [P2] and m.proxy_down == 2
    assert own.slept == [mon.PROXY_DOWN_PAUSE[0], 15] and links.calls == [L1, L2] and m.last_block == float("-inf")


def test_manual_rotate_changes_the_ip_of_the_proxy_in_use(own):
    m, avito, links = own.m, own.avito, own.links

    async def rotate():
        wanted = m.request_rotation()
        await m.serve_rotation()
        return wanted.result()

    avito.proxy = P2
    assert asyncio.run(rotate()) is True
    assert links.calls == [L2] and avito.switches == [] and avito.restarts == 1 and avito.sessions == 1
    avito.proxy = P1
    assert asyncio.run(rotate()) is True
    assert links.calls == [L2, L1] and m.count("rotation") == 2
    avito.proxy = POOL
    assert asyncio.run(rotate()) is False and links.calls == [L2, L1]


def test_single_proxy_setup_behaves_as_before(own, monkeypatch):
    m, avito, links = own.m, own.avito, own.links
    monkeypatch.setattr(settings, "proxy_url_2", "")
    monkeypatch.setattr(settings, "proxy_rotate_url_2", "")
    assert m.spare(P1) is None
    asyncio.run(m.on_blocked(blocked()))
    assert avito.proxy == P1 and not avito.switches and links.calls == [L1] and own.slept == [15]
    assert avito.restarts == 1 and avito.sessions == 1 and not m.renewing and not m.ready_at
    asyncio.run(m.on_blocked(down()))
    assert avito.proxy == P1 and not avito.switches and links.calls == [L1] and avito.restarts == 2
    assert avito.sessions == 1 and own.slept == [15]


def test_pool_is_the_last_resort_after_both_own_proxies(own, monkeypatch):
    m, avito, links = own.m, own.avito, own.links
    monkeypatch.setattr(settings, "proxy_rotate_url_2", "")

    async def pool_next():
        return POOL

    monkeypatch.setattr(m.pool, "next", pool_next)

    async def run():
        await m.on_blocked(blocked())
        await spin()
        await m.on_blocked(blocked())

    asyncio.run(run())
    assert avito.switches == [P2, POOL] and links.calls == [L1] and m.status["proxy"] == "http://pool.example:3128"


def test_a_second_proxy_without_a_link_waits_ten_minutes(own, monkeypatch):
    m, avito, links = own.m, own.avito, own.links
    monkeypatch.setattr(settings, "proxy_rotate_url_2", "")
    avito.proxy = P2
    asyncio.run(m.on_blocked(blocked()))
    assert avito.proxy == P1 and not links.calls and not m.renewing
    assert m.ready_at[P2] == own.clock + mon.OWN_RETRY_SEC


def test_startup_records_the_exit_ip_of_each_own_proxy(own, monkeypatch):
    class Stop(Exception):
        pass

    async def sleep(sec):
        if sec != 3:
            raise Stop

    async def ip_info(proxy=None):
        return "RU MegaFon 1.1.1.1"

    async def exit_ip(proxy=None):
        return {P1: "1.1.1.1", P2: "2.2.2.2"}[proxy]

    monkeypatch.setattr(mon.asyncio, "sleep", sleep)
    monkeypatch.setattr(mon, "direct_ip_info", ip_info)
    monkeypatch.setattr(mon, "exit_ip", exit_ip)
    own.m.store.set_state("paused", "1")
    with pytest.raises(Stop):
        asyncio.run(own.m.run())
    assert own.m.proxy_ips == {P1: "1.1.1.1", P2: "2.2.2.2"} and own.avito.proxy == P1 and own.m.proxy_ip == "1.1.1.1"


def test_proxy_passwords_and_link_keys_never_reach_the_log(own, caplog):
    m, avito, links = own.m, own.avito, own.links
    caplog.set_level(logging.DEBUG)
    links.fail = {L1, L2}

    async def run():
        await m.on_blocked(blocked())
        await spin()
        await m.on_blocked(down())
        await m.on_blocked(blocked())

    asyncio.run(run())
    assert links.calls[:2] == [L1, L2] and "lte.example:9001" in caplog.text and "lte.example:9002" in caplog.text
    for secret in ("secret1", "secret2", "key1", "key2", "u1:", "u2:", "changeip"):
        assert secret not in caplog.text, secret
