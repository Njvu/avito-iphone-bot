import asyncio
from types import SimpleNamespace

import pytest

import bot.monitor as mon
from bot import proxies
from bot.config import proxy_url, settings
from bot.proxies import ProxyPool, mask
from test_scanner_guards import Bot, PageAvito, make_monitor

A, B, C = "http://u:p@own-a:8000", "http://u:p@own-b:8000", "http://u:p@own-c:8000"
MAIN = "http://u:p@main:9000"


@pytest.fixture
def net(monkeypatch, tmp_path):
    state = SimpleNamespace(alive=set(), checked=[], fresh=[], fetched=0)

    async def working(candidates, need=5):
        state.checked.append(list(candidates))
        return [p for p in candidates if p in state.alive][:need]

    async def fetch_free():
        state.fetched += 1
        return list(state.fresh)

    monkeypatch.setattr(proxies, "working", working)
    monkeypatch.setattr(proxies, "fetch_free", fetch_free)
    monkeypatch.setattr(proxies, "KNOWN", tmp_path / "proxies_ok.txt")
    monkeypatch.setattr(settings, "proxy_list", [])
    monkeypatch.setattr(settings, "proxy_url", "")
    monkeypatch.setattr(settings, "free_proxies", False)
    return state


def run(coro):
    return asyncio.run(coro)


def test_next_drops_the_blocked_proxy_and_never_brings_it_back(net, monkeypatch):
    monkeypatch.setattr(settings, "proxy_list", [A, B, C])
    net.alive = {A, B, C}
    pool = ProxyPool()
    assert pool.current is None
    assert run(pool.next()) == A and pool.bad == set() and pool.queue == [B, C]
    assert run(pool.next()) == B and pool.bad == {A} and pool.queue == [C]
    pool.queue = []
    assert run(pool.next()) == C and pool.bad == {A, B}
    assert net.checked == [[A, B, C], [C]]


def test_without_free_proxies_the_pool_runs_dry_and_downloads_nothing(net, monkeypatch):
    monkeypatch.setattr(settings, "proxy_list", [A, B])
    net.alive = {A, B}
    pool = ProxyPool()
    assert [run(pool.next()) for _ in range(3)] == [A, B, None]
    assert pool.bad == {A, B} and pool.current is None and pool.queue == []
    net.alive = set()
    assert run(ProxyPool().next()) is None
    assert net.fetched == 0 and not proxies.KNOWN.exists()


def test_scanner_switches_to_an_own_proxy_then_pauses_when_none_is_left(net, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "proxy_list", [A])
    monkeypatch.setattr(settings, "admin_ids", {7})
    monkeypatch.setattr(settings, "captcha_relay", False)
    monkeypatch.setattr(settings, "headless", True)
    monkeypatch.setattr(settings, "block_pause_min", 1)
    monkeypatch.setattr(settings, "block_pause_max", 1)
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(mon.asyncio, "sleep", sleep)
    net.alive = {A}
    bot, avito = Bot(), PageAvito()
    m = make_monitor(tmp_path, avito, bot)
    run(m.on_blocked(mon.Blocked("Доступ ограничен")))
    assert avito.proxies == [A] and m.status["proxy"] == "http://own-a:8000" and not bot.sent
    avito.proxy = A
    run(m.on_blocked(mon.Blocked("Доступ ограничен")))
    assert avito.proxies == [A, None] and m.status["pause_until"] is None and m.status["proxy"] is None
    assert len(slept) == 3 and "заблокировал все доступные IP" in bot.sent[-1][1]
    assert m.pool.bad == set() and m.pool.current is None


def test_reset_forgets_blocked_proxies_and_goes_back_to_the_main_one(net, monkeypatch):
    monkeypatch.setattr(settings, "proxy_url", MAIN)
    monkeypatch.setattr(settings, "proxy_list", [A, B])
    net.alive = {A, B}
    pool = ProxyPool()
    assert pool.current == MAIN
    assert run(pool.next()) == A and pool.bad == {MAIN} and pool.queue == [B]
    pool.reset()
    assert pool.bad == set() and pool.queue == [] and pool.current == MAIN
    monkeypatch.setattr(settings, "proxy_url", "")
    pool.reset()
    assert pool.current is None and run(pool.next()) == A


def test_free_proxies_reuse_known_ones_before_downloading(net, monkeypatch):
    monkeypatch.setattr(settings, "free_proxies", True)
    monkeypatch.setattr(settings, "proxy_list", [A])
    known = [f"http://known-{i}:3128" for i in range(4)]
    proxies.KNOWN.write_text("\n".join([A, *known]), encoding="utf-8")
    net.alive = {A, *known[:3]}
    pool = ProxyPool()
    assert run(pool.next()) == A and pool.queue == known[:3]
    assert net.fetched == 0 and net.checked == [[A], known]
    fresh = ["http://fresh-1:80", "http://fresh-2:80"]
    monkeypatch.setattr(settings, "proxy_list", [])
    net.alive, net.fresh, net.checked = {known[0], fresh[0]}, [known[1], *fresh], []
    saved = proxies.load_known()
    pool = ProxyPool()
    assert run(pool.next()) == known[0] and pool.queue == [fresh[0]]
    assert net.fetched == 1 and net.checked[0] == saved and sorted(net.checked[1]) == fresh
    assert proxies.load_known()[:2] == [known[0], fresh[0]]


def test_saved_list_puts_new_proxies_first_without_repeats_and_keeps_30(net):
    assert not proxies.KNOWN.exists() and proxies.load_known() == []
    old = [f"http://old-{i}:80" for i in range(30)]
    proxies.save_known(old)
    assert proxies.load_known() == old
    proxies.save_known(["http://new:80", old[5], "http://new:80"])
    saved = proxies.load_known()
    assert saved[:2] == ["http://new:80", old[5]] and len(saved) == 30 == len(set(saved)) and old[29] not in saved
    assert saved[2:] == [p for p in old if p != old[5]][:28]


def test_mask_hides_logins_and_survives_typos():
    assert mask(None) == mask("") == "напрямую"
    assert mask("http://user:secret@1.2.3.4:8000") == "http://1.2.3.4:8000"
    assert mask("socks5://mobile.proxy:1080") == "socks5://mobile.proxy:1080"
    for typo, shown in ((proxy_url("1.2.3.4:abc"), "http://1.2.3.4"), (proxy_url("host:80x"), "http://host"),
                        ("http://user:secret@host:80x", "http://host"), ("http://host:99999", "http://host"),
                        ("http://host", "http://host")):
        assert mask(typo) == shown, typo
    for broken in ("http://[bad", "garbage", "http://user:secret@"):
        assert mask(broken) == proxies.BAD_ADDRESS, broken
