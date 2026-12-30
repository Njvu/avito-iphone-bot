import asyncio
import json
import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot.avito as av
import bot.monitor as mon
import bot.watchdog as wd
from bot.config import settings
from bot.db import Store
from bot.market import Market
from bot.matching import CITIES
from bot.models import PhoneModel, detect_phone
from bot.parser import Card

FIX = Path(__file__).parent / "fixtures"


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append((chat, text, kw))
        return SimpleNamespace(message_id=1)


def make_monitor(path, avito=None, bot=None):
    return mon.Monitor(bot or Bot(), Store(path / "t.sqlite"), avito or SimpleNamespace())


def backdate(store, table, hours):
    store.db.execute(f"UPDATE {table} SET updated_at=?", ((datetime.now() - timedelta(hours=hours)).isoformat(),))
    store.db.commit()


def test_unpriced_answer_keeps_the_previous_range_and_refreshes_the_date(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("13", 128, "Хорошее", 20000, 30000)
    store.save_city_eval("Ставрополь", "13", 128, "Хорошее", 21000, 31000)
    backdate(store, "avito_eval", 72)
    backdate(store, "avito_eval_city", 72)
    store.save_eval("13", 128, "Хорошее", 0, 0)
    store.save_city_eval("Ставрополь", "13", 128, "Хорошее", 0, 0)
    assert store.get_eval("13", 128, "Хорошее") == (20000, 30000) and store.eval_fresh("13", 128, "Хорошее")
    assert store.get_city_eval("Ставрополь", "13", 128, "Хорошее") == (21000, 31000)
    assert store.city_eval_fresh("Ставрополь", "13", 128, "Хорошее")
    store.save_eval("13", 128, "Отличное", 0, 0)
    assert store.get_eval("13", 128, "Отличное") is None and store.eval_fresh("13", 128, "Отличное")


def test_unpriced_answer_drops_a_price_not_confirmed_for_a_week(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("13", 128, "Хорошее", 20000, 30000)
    store.save_city_eval("Ставрополь", "13", 128, "Хорошее", 21000, 31000)
    store.save_eval("13", 256, "Хорошее", 25000, 35000)

    def priced(days, storage):
        store.db.execute("UPDATE avito_eval_history SET day=? WHERE storage_gb=?",
                         ((datetime.now() - timedelta(days=days)).date().isoformat(), storage))
        store.db.commit()

    priced(8, 128)
    priced(6, 256)
    store.save_eval("13", 128, "Хорошее", 0, 0)
    store.save_city_eval("Ставрополь", "13", 128, "Хорошее", 0, 0)
    store.save_eval("13", 256, "Хорошее", 0, 0)
    assert store.get_eval("13", 128, "Хорошее", hours=24 * 30) is None and store.eval_fresh("13", 128, "Хорошее")
    assert store.get_city_eval("Ставрополь", "13", 128, "Хорошее", hours=24 * 30) is None
    assert store.city_eval_fresh("Ставрополь", "13", 128, "Хорошее")
    assert store.get_eval("13", 256, "Хорошее") == (25000, 35000)
    assert store.db.execute("SELECT min, max FROM avito_eval WHERE storage_gb=128").fetchone() == (0, 0)


def test_new_price_replaces_the_old_one_and_lands_in_the_history(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("13", 128, "Хорошее", 20000, 30000)
    store.save_eval("13", 128, "Хорошее", 22000, 32000)
    store.save_city_eval("Ставрополь", "13", 128, "Хорошее", 21000, 31000)
    store.save_city_eval("Ставрополь", "13", 128, "Хорошее", 23000, 33000)
    store.save_eval("13", 128, "Хорошее", 0, 0)
    assert store.get_eval("13", 128, "Хорошее") == (22000, 32000)
    rows = store.db.execute("SELECT city, min, max FROM avito_eval_history ORDER BY city").fetchall()
    assert rows == [("", 22000, 32000), ("Ставрополь", 23000, 33000)]


def test_week_old_prices_are_used_when_fresh_ones_are_missing(tmp_path):
    m = make_monitor(tmp_path)
    phone = PhoneModel("13", 128)
    m.store.save_eval("13", 128, "Хорошее", 20000, 30000)
    backdate(m.store, "avito_eval", 72)
    assert m.store.get_eval("13", 128, "Хорошее") is None
    assert m.eval_market(phone, "Хорошее")["max"] == 30000
    m.store.save_eval("13", 128, "Отличное", 25000, 35000)
    assert m.eval_market(phone, "Хорошее")["condition"] == "Отличное"
    backdate(m.store, "avito_eval", 8 * 24)
    assert m.eval_market(phone, "Хорошее") is None


def test_app_market_falls_back_to_week_old_prices(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("13", 128, "Хорошее", 20000, 30000)
    backdate(store, "avito_eval", 72)
    market = Market(store.db, CITIES, "Краснодар")
    report = market.report("13", 128, "krasnodar", datetime.now())
    assert report["storages"] == [128] and report["avito"][0]["max"] == 30000 and report["stale"] is True
    backdate(store, "avito_eval", 8 * 24)
    market.cache.clear()
    assert market.report("13", 128, "krasnodar", datetime.now())["avito"] == []


def test_app_market_keeps_the_chosen_memory_priced_only_this_week(tmp_path):
    m = make_monitor(tmp_path)
    m.store.save_eval("13", 128, "Хорошее", 20000, 30000)
    m.store.save_eval("13", 256, "Хорошее", 25000, 35000)

    def priced_ago(hours):
        m.store.db.execute("UPDATE avito_eval SET updated_at=? WHERE storage_gb=256",
                           ((datetime.now() - timedelta(hours=hours)).isoformat(),))
        m.store.db.commit()

    priced_ago(72)
    market = Market(m.store.db, CITIES, "Краснодар")
    report = market.report("13", 256, "krasnodar", datetime.now())
    assert report["storage"] == 256 and report["storages"] == [128, 256] and report["stale"] is True
    assert report["avito"][0]["max"] == 35000 == m.eval_market(PhoneModel("13", 256), "Хорошее")["max"]
    fresh = market.report("13", 128, "krasnodar", datetime.now())
    assert fresh["stale"] is False and fresh["storages"] == [128, 256] and fresh["avito"][0]["max"] == 30000
    priced_ago(8 * 24)
    market.cache.clear()
    gone = market.report("13", 256, "krasnodar", datetime.now())
    assert gone["storages"] == [128] and gone["storage"] == 128 and gone["stale"] is False
    assert m.eval_market(PhoneModel("13", 256), "Хорошее") is None


def test_app_market_dates_a_kept_price_by_its_last_real_answer(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.save_eval("13", 128, "Хорошее", 20000, 30000)
    store.save_eval("13", 128, "Отличное", 25000, 35000)
    store.save_city_eval("Москва", "13", 128, "Хорошее", 21000, 31000)
    old = (datetime.now() - timedelta(days=3)).date().isoformat()
    store.db.execute("UPDATE avito_eval_history SET day=? WHERE condition='Хорошее'", (old,))
    store.db.commit()
    store.save_eval("13", 128, "Хорошее", 0, 0)
    store.save_city_eval("Москва", "13", 128, "Хорошее", 0, 0)
    assert store.eval_fresh("13", 128, "Хорошее") and store.get_eval("13", 128, "Хорошее") == (20000, 30000)
    market = Market(store.db, CITIES, "Краснодар")
    today = datetime.now().date().isoformat()
    home = market.report("13", 128, "krasnodar", datetime.now())
    assert [(r["condition"], r["updated"]) for r in home["avito"]] == [("Отличное", today), ("Хорошее", old)]
    assert home["updated"] == today and home["stale"] is False
    there = market.report("13", 128, "moskva", datetime.now())
    assert [(r["condition"], r["updated"], r["city"]) for r in there["avito"]] == [("Отличное", today, "Краснодар"),
                                                                                  ("Хорошее", old, "Москва")]
    assert home["others"][0]["ref"]["updated"] == old


def test_unfinished_daily_refresh_alerts_admins_once_a_day(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(settings, "admin_ids", {7})
    bot = Bot()
    m = make_monitor(tmp_path, bot=bot)

    async def refresh(force=True, since=None):
        return 3

    monkeypatch.setattr(m, "refresh_prices", refresh)
    monkeypatch.setattr(m.evaluation, "pending", lambda models: True)
    now = datetime(2026, 11, 6, 2, 0)
    with caplog.at_level(logging.ERROR, logger="bot.monitor"):
        for _ in range(mon.EVAL_DAY_ATTEMPTS):
            asyncio.run(m.daily_eval(now))
        asyncio.run(m.eval_alarm("2026-11-06", 3))
    alerts = [text for _, text, _ in bot.sent if "База цен" in text]
    assert len(alerts) == 1 and "обновлено 3" in alerts[0]
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_daily_refresh_that_breaks_on_its_last_attempt_still_alerts_admins(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(settings, "admin_ids", {7})
    now = datetime(2026, 11, 6, 2, 0)

    def run(path, last):
        bot = Bot()
        m = make_monitor(path, bot=bot)
        answers = iter([RuntimeError("калькулятор упал"), None, last])

        async def refresh(force=True, since=None):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(m, "refresh_prices", refresh)
        counts = []
        for _ in range(mon.EVAL_DAY_ATTEMPTS):
            asyncio.run(m.daily_eval(now))
            counts.append(len([text for _, text, _ in bot.sent if "База цен" in text]))
        return counts, bot.sent

    with caplog.at_level(logging.ERROR, logger="bot.monitor"):
        counts, sent = run(tmp_path / "none", None)
        assert counts == [0, 0, 1] and "обновлено 0" in sent[-1][1]
        assert run(tmp_path / "crash", RuntimeError("снова упал"))[0] == [0, 0, 1]
    assert "калькулятор упал" in caplog.text and "снова упал" in caplog.text


def test_old_price_base_alerts_even_when_the_refresh_says_done(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})

    async def refresh(force=True, since=None):
        return 0

    def run(path, hours):
        bot = Bot()
        m = make_monitor(path, bot=bot)
        m.store.save_eval("13", 128, "Хорошее", 20000, 30000)
        backdate(m.store, "avito_eval", hours)
        monkeypatch.setattr(m, "refresh_prices", refresh)
        monkeypatch.setattr(m.evaluation, "pending", lambda models: False)
        asyncio.run(m.daily_eval(datetime.now()))
        return [text for _, text, _ in bot.sent if "База цен" in text]

    assert run(tmp_path / "old", 30) and not run(tmp_path / "fresh", 2)


class HangingPage:
    url = "https://www.avito.ru/krasnodar"

    def __init__(self):
        self.mouse = SimpleNamespace(move=self._noop, wheel=self._noop)

    async def _noop(self, *a, **k):
        pass

    async def goto(self, url, **k):
        pass

    async def route(self, pattern, handler):
        pass

    async def wait_for_selector(self, *a, **k):
        pass

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        await asyncio.sleep(10)

    async def title(self):
        return "iPhone"

    async def evaluate(self, *a, **k):
        await asyncio.sleep(10)

    async def close(self):
        pass


def hanging_avito(monkeypatch):
    monkeypatch.setattr(av, "LOCK_TIMEOUT", 0.05)
    a = av.Avito()
    a.proxy = "http://u:p@127.0.0.1:1"

    async def new_page():
        return HangingPage()

    a._ctx = SimpleNamespace(pages=[HangingPage()], new_page=new_page)
    a.restarts = []

    async def restart():
        a.restarts.append(a._lock.locked())

    a._restart_locked = restart
    return a


def test_hung_search_page_restarts_the_browser_and_rotates_the_ip(monkeypatch):
    a = hanging_avito(monkeypatch)

    async def run():
        with pytest.raises(av.ProxyDown):
            await a.fetch("https://www.avito.ru/krasnodar/telefony")
        return a._lock.locked()

    assert asyncio.run(run()) is False and a.restarts == [True]


def test_hung_item_page_and_list_request_become_unavailable(monkeypatch):
    a = hanging_avito(monkeypatch)
    monkeypatch.setattr(av, "CHECK_LOCK_TIMEOUT", 0.05)

    async def run():
        with pytest.raises(av.Unavailable) as item:
            await a.fetch("https://www.avito.ru/krasnodar/x_1", aux=True)
        restarted_by_item = list(a.restarts)
        with pytest.raises(av.Unavailable) as error:
            await a.catalog("/web/1/x")
        return item.value.args, restarted_by_item, error.value.args

    assert asyncio.run(run()) == (("timeout",), [], ("timeout",)) and a.restarts == [True]
    assert a._check_page is None and not a._check_lock.locked()


def test_close_gives_up_on_a_hung_browser_but_still_stops_playwright(monkeypatch):
    monkeypatch.setattr(av, "CLOSE_TIMEOUT", 0.05)
    stopped = []

    async def hang():
        await asyncio.sleep(10)

    async def stop():
        stopped.append(1)

    a = av.Avito()
    a._ctx, a._pw = SimpleNamespace(close=hang), SimpleNamespace(stop=stop)
    with pytest.raises(TimeoutError):
        asyncio.run(a.close())
    assert stopped == [1]


def test_restart_waits_for_the_browser_lock():
    a = av.Avito()
    calls = []

    async def restart_locked():
        calls.append(a._lock.locked())

    a._restart_locked = restart_locked

    async def run():
        async with a._lock:
            task = asyncio.create_task(a.restart())
            await asyncio.sleep(0.01)
            waited = not calls
        await task
        return waited

    assert asyncio.run(run()) and calls == [True]


class Tab:
    url = "about:blank"

    def __init__(self, on_goto=None):
        self.on_goto, self.closed = on_goto, False

    async def goto(self, url, **kw):
        self.url = url
        if self.on_goto:
            self.on_goto()

    async def wait_for_selector(self, *a, **kw):
        return None

    async def content(self):
        return "<div data-marker=item></div>"

    async def title(self):
        return "Купить iPhone"

    async def close(self):
        self.closed = True


def test_recycle_waits_for_a_browser_and_drops_a_tab_of_a_restarted_one():
    a = av.Avito()
    assert asyncio.run(a.recycle("https://www.avito.ru/krasnodar/telefony")) is False
    old = Tab()
    fresh = Tab(on_goto=lambda: setattr(a, "_ctx", SimpleNamespace(pages=[old])))

    async def new_page():
        return fresh

    a._ctx, a._main = SimpleNamespace(pages=[old], new_page=new_page), old
    assert asyncio.run(a.recycle("https://www.avito.ru/krasnodar/telefony")) is False
    assert a._main is old and fresh.closed


def test_pow_solver_stops_itself_before_python_gives_up():
    seen = []

    class Page:
        url = "about:blank"

        async def evaluate(self, js, arg):
            seen.append(arg)
            return True

    assert asyncio.run(av.Avito._solve_pow(Page(), "c")) is True
    assert seen[0]["challenge"] == "c" and 0 < seen[0]["ms"] < av.POW_TIMEOUT * 1000
    assert "Date.now() > until" in av.POW_JS and "AbortSignal.timeout" in av.POW_JS


def test_captcha_wait_counts_as_stale_once_its_time_is_up(monkeypatch):
    monkeypatch.setattr(settings, "captcha_wait_min", 10)
    now = datetime.now()
    status = {"captcha_wait": True, "last_check": now - timedelta(minutes=40)}
    assert not wd.is_stale(status, now, 30)
    assert not wd.is_stale({**status, "captcha_since": now - timedelta(minutes=14)}, now, 30)
    assert wd.is_stale({**status, "captcha_since": now - timedelta(minutes=16)}, now, 30)


class Watched:
    def __init__(self, status):
        self.status, self.notes = status, []

    async def notify_admins(self, text):
        self.notes.append(text)


def test_watchdog_restarts_a_bot_stuck_for_twice_the_stale_time(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "stale_minutes", 30)
    monkeypatch.setattr(settings, "daily_restart_hour", -1)
    monkeypatch.setattr(settings, "healthcheck_url", "")
    monkeypatch.setattr(settings, "db_path", tmp_path / "t.sqlite")
    store = Store(tmp_path / "t.sqlite")
    restarts = []

    async def restart():
        restarts.append(1)

    now = datetime.now()
    monitor = Watched({"last_check": None})
    dog = wd.Watchdog(monitor, store, restart)
    dog.started = now - timedelta(minutes=40)
    asyncio.run(dog.tick(now))
    assert not restarts and len(monitor.notes) == 1
    dog.started = now - timedelta(hours=3)
    monitor.status["last_check"] = now - timedelta(minutes=45)
    asyncio.run(dog.tick(now))
    assert not restarts
    monitor.status["last_check"] = now - timedelta(minutes=61)
    store.set_state(mon.BROWSER_PAUSE_KEY, str(now.timestamp() + 600))
    asyncio.run(dog.tick(now))
    assert not restarts
    store.set_state(mon.BROWSER_PAUSE_KEY, "")
    asyncio.run(dog.tick(now + timedelta(minutes=5)))
    assert not restarts
    asyncio.run(dog.tick(now + timedelta(minutes=61)))
    assert restarts == [1] and "перезапускаюсь" in monitor.notes[-1]


def watched_dog(tmp_path, monkeypatch, monitor, store):
    monkeypatch.setattr(settings, "stale_minutes", 30)
    monkeypatch.setattr(settings, "daily_restart_hour", -1)
    monkeypatch.setattr(settings, "healthcheck_url", "")
    monkeypatch.setattr(settings, "db_path", tmp_path / "t.sqlite")
    restarts = []

    async def restart():
        restarts.append(1)

    dog = wd.Watchdog(monitor, store, restart)
    dog.started = datetime.now() - timedelta(hours=3)
    return dog, restarts


def test_watchdog_leaves_the_bot_alone_while_an_owner_scan_holds_it(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})
    bot = Bot()
    m = make_monitor(tmp_path, bot=bot)
    dog, restarts = watched_dog(tmp_path, monkeypatch, m, m.store)
    now = datetime.now()
    m.held_until = time.monotonic() + 3600
    m.status["last_check"] = now - timedelta(minutes=65)
    for minutes in (0, 30, 55):
        asyncio.run(dog.tick(now + timedelta(minutes=minutes)))
    assert not restarts and not bot.sent
    m.held_until = 0.0
    asyncio.run(dog.tick(now + timedelta(minutes=60)))
    assert not restarts
    asyncio.run(dog.tick(now + timedelta(minutes=116)))
    assert restarts == [1]


def test_watchdog_counts_the_stuck_time_from_the_end_of_a_block_pause(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "captcha_wait_min", 10)
    now = datetime.now()
    monitor = Watched({"last_check": now - timedelta(minutes=50), "pause_until": now.timestamp() + 600})
    dog, restarts = watched_dog(tmp_path, monkeypatch, monitor, Store(tmp_path / "t.sqlite"))
    asyncio.run(dog.tick(now))
    assert not restarts and not monitor.notes
    monitor.status.update(pause_until=None, captcha_wait=True, captcha_since=now + timedelta(minutes=10))
    asyncio.run(dog.tick(now + timedelta(minutes=15)))
    assert not restarts and not monitor.notes
    monitor.status["captcha_wait"] = False
    asyncio.run(dog.tick(now + timedelta(minutes=25)))
    assert not restarts and "30 мин" in monitor.notes[-1]
    asyncio.run(dog.tick(now + timedelta(minutes=76)))
    assert restarts == [1] and "перезапускаюсь" in monitor.notes[-1]


def test_shutdown_step_gives_up_and_the_hard_exit_fires(monkeypatch, caplog):
    async def hang():
        await asyncio.sleep(10)

    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="bot.watchdog"):
        asyncio.run(wd.stop_within(hang(), "браузер", 0.05))
    assert time.monotonic() - started < 2 and "браузер" in caplog.text
    exits = threading.Event()
    monkeypatch.setattr(wd.os, "_exit", lambda code: exits.set())
    assert wd.exit_after(0.01).daemon and exits.wait(2)


class PageAvito:
    proxy = None

    def __init__(self):
        self.html = ""
        self.proxies = []

    async def page_blocked(self):
        return False

    async def set_proxy(self, proxy):
        self.proxies.append(proxy)

    async def fetch(self, url, aux=False):
        return self.html


def test_empty_results_rotate_the_ip_and_alert_admins_once(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})
    monkeypatch.setattr(settings, "proxy_rotate_every", 0)
    monkeypatch.setattr(settings, "proxy_rotate_url", "")
    bot, avito = Bot(), PageAvito()
    m = make_monitor(tmp_path, avito, bot)

    def page():
        return asyncio.run(m.search_page("krasnodar", "Краснодар", 1))

    for _ in range(mon.EMPTY_BLOCK - 1):
        assert page() == []
    for _ in range(mon.EMPTY_ALARM - mon.EMPTY_BLOCK + 3):
        with pytest.raises(mon.Blocked, match="пустая выдача"):
            page()
    alerts = [text for _, text, _ in bot.sent if "пустую выдачу" in text]
    assert len(alerts) == 1 and "подождёт" in alerts[0] and "меняет IP" not in alerts[0]
    avito.html = (FIX / "search_stavropol.html").read_text(encoding="utf-8")
    assert page()
    avito.html = ""
    assert page() == [] and m.empty_pages == {"krasnodar": 1} and not m.empty_alarmed


def test_empty_results_say_the_ip_changes_only_when_it_does(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})
    monkeypatch.setattr(settings, "proxy_url", "http://u:p@1.2.3.4:8000")
    monkeypatch.setattr(settings, "proxy_rotate_every", 120)
    bot, avito = Bot(), PageAvito()
    avito.proxy = settings.proxy_url
    m = make_monitor(tmp_path, avito, bot)
    m.empty_pages["krasnodar"] = mon.EMPTY_ALARM - 1
    with pytest.raises(mon.EmptyResults):
        asyncio.run(m.note_results("krasnodar", "Краснодар", False))
    assert "меняет IP" in bot.sent[-1][1]


def test_empty_results_skip_the_captcha_relay_and_sit_out_the_pause(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})
    monkeypatch.setattr(settings, "captcha_relay", True)
    monkeypatch.setattr(settings, "proxy_url", "")
    monkeypatch.setattr(settings, "headless", False)
    monkeypatch.setattr(settings, "block_pause_min", 1)
    monkeypatch.setattr(settings, "block_pause_max", 1)
    asked, slept = [], []

    async def ask():
        asked.append(1)
        return False

    async def no_proxy():
        return None

    async def sleep(seconds):
        slept.append(seconds)

    def run(name, error):
        asked.clear()
        slept.clear()
        m = make_monitor(tmp_path / name, PageAvito())
        monkeypatch.setattr(m, "solve_by_admin", ask)
        monkeypatch.setattr(m.pool, "next", no_proxy)
        asyncio.run(m.on_blocked(error))
        return len(asked), len(slept), m.status["pause_until"]

    monkeypatch.setattr(mon.asyncio, "sleep", sleep)

    assert run("empty", mon.EmptyResults("пустая выдача")) == (0, 3, None)
    assert run("blocked", mon.Blocked("Доступ ограничен")) == (1, 1, None)


def test_price_drop_notice_does_not_hold_up_the_scan(tmp_path):
    class SlowBot(Bot):
        async def send_message(self, chat, text, **kw):
            self.sent.append((chat, text, kw))
            await asyncio.sleep(10)

    bot = SlowBot()
    m = make_monitor(tmp_path, bot=bot)
    card = Card(id="5", title="iPhone 13, 128 ГБ", price=30000, url="https://www.avito.ru/krasnodar/x_5")
    m.store.mark_sent("5", "13", 128, 35000, "x", [(-1, 9)])

    async def run():
        started = time.monotonic()
        result = await m.consider(card, "Краснодар")
        took = time.monotonic() - started
        again = await m.consider(card, "Краснодар")
        await asyncio.sleep(0.01)
        jobs = list(m.pending)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        return result, again, took, len(jobs)

    result, again, took, jobs = asyncio.run(run())
    assert result == again == "уже в группе" and took < 1 and jobs == 1 and m.store.get_sent("5")[0] == 30000
    assert bot.sent[0][1].startswith("📉") and bot.sent[0][2]["request_timeout"] == mon.PRICE_DROP_TIMEOUT


def test_broken_saved_posts_are_dropped_and_good_ones_restored(tmp_path):
    m = make_monitor(tmp_path)
    card = {"id": "1", "title": "iPhone 13, 128 ГБ", "price": 30000, "url": "https://www.avito.ru/krasnodar/x_1",
            "old_field": "из прошлой версии"}
    row = {"card": card, "region": "Краснодар", "market": {"min": 1}, "sent": [[-1, [5]]], "with_photos": False}
    m.store.save_unverified("1", json.dumps(row), 1, time.time())
    m.store.save_unverified("2", "{не json", 0, time.time())
    m.store.save_unverified("3", json.dumps({**row, "card": {"title": "iPhone 13"}}), 0, time.time())

    async def run():
        m.restore_unverified()

    asyncio.run(run())
    assert list(m.unverified) == ["1"] and m.unverified["1"][0].title == "iPhone 13, 128 ГБ"
    assert [r[0] for r in m.store.unverified_posts()] == ["1"]


def test_early_post_claims_the_card_even_without_a_seller(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "instant_below_min", True)
    monkeypatch.setattr(settings, "instant_all", True)
    m = make_monitor(tmp_path)

    async def no_post(*a):
        return [], False

    monkeypatch.setattr(m, "_post_early", no_post)
    card = Card(id="9", title="iPhone 13, 128 ГБ", price=20000, url="https://www.avito.ru/krasnodar/x_9",
                condition="Отличное")
    phone = detect_phone(card.title, "")
    market = {"min": 30000, "max": 40000, "median": 35000, "condition": "Хорошее", "wanted": "Хорошее"}
    text = "iPhone 13, 128 ГБ\nОтличное состояние, Face ID работает, iCloud чистый"

    async def run():
        first = m.post_early(card, "Краснодар", phone, market, text)
        second = m.post_early(card, "Краснодар", phone, market, text)
        await first
        return first, second

    first, second = asyncio.run(run())
    assert first is not None and second is None and m.store.was_checked("9", 20000)
    assert m.claim("", phone, 20000) and m.claim("", phone, 20000)
    assert m.claim("", phone, 20000, "10") and not m.claim("", phone, 20000, "10")


def test_failed_background_job_is_logged_as_an_error(tmp_path, caplog):
    m = make_monitor(tmp_path)

    async def boom():
        raise RuntimeError("вкладка упала")

    async def run():
        task = m.in_background(boom(), "Обновление вкладки поиска")
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR, logger="bot.monitor"):
        asyncio.run(run())
    assert "Обновление вкладки поиска" in caplog.text and "вкладка упала" in caplog.text and not m.background


def test_watchdog_stays_quiet_while_paused_and_reports_recovery_after_a_real_check(tmp_path, monkeypatch):
    now = datetime.now()
    store = Store(tmp_path / "t.sqlite")
    monitor = Watched({"last_check": now - timedelta(minutes=40)})
    dog, restarts = watched_dog(tmp_path, monkeypatch, monitor, store)
    asyncio.run(dog.tick(now))
    assert len(monitor.notes) == 1 and monitor.notes[0].startswith("🚨") and store.get_state(wd.ALERT_KEY)
    store.set_state(mon.BROWSER_PAUSE_KEY, str(now.timestamp() + 3600))
    asyncio.run(dog.tick(now + timedelta(minutes=5)))
    store.set_state(mon.BROWSER_PAUSE_KEY, "")
    store.set_state("paused", "1")
    asyncio.run(dog.tick(now + timedelta(minutes=10)))
    store.set_state("paused", "0")
    asyncio.run(dog.tick(now + timedelta(minutes=15)))
    assert len(monitor.notes) == 1 and not restarts
    monitor.status["last_check"] = now + timedelta(minutes=16)
    asyncio.run(dog.tick(now + timedelta(minutes=20)))
    asyncio.run(dog.tick(now + timedelta(minutes=25)))
    assert monitor.notes[1:] == ["✅ Мониторинг Авито снова работает."] and not store.get_state(wd.ALERT_KEY)


def test_watchdog_does_not_call_a_captcha_wait_or_block_pause_a_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "captcha_wait_min", 10)
    now = datetime.now()
    monitor = Watched({"last_check": now - timedelta(minutes=40)})
    dog, restarts = watched_dog(tmp_path, monkeypatch, monitor, Store(tmp_path / "t.sqlite"))
    asyncio.run(dog.tick(now))
    monitor.status.update(captcha_wait=True, captcha_since=now + timedelta(minutes=1))
    asyncio.run(dog.tick(now + timedelta(minutes=5)))
    monitor.status.update(captcha_wait=False, pause_until=(now + timedelta(minutes=30)).timestamp())
    asyncio.run(dog.tick(now + timedelta(minutes=10)))
    assert len(monitor.notes) == 1 and not any("снова работает" in note for note in monitor.notes) and not restarts


def test_watchdog_reports_recovery_after_its_own_restart(tmp_path, monkeypatch):
    now = datetime.now()
    store = Store(tmp_path / "t.sqlite")
    first = Watched({"last_check": None})
    dog, restarts = watched_dog(tmp_path, monkeypatch, first, store)
    dog.started = now - timedelta(minutes=90)
    asyncio.run(dog.tick(now))
    assert restarts == [1] and "перезапускаюсь" in first.notes[-1] and store.get_state(wd.ALERT_KEY)
    second = Watched({"last_check": None})
    after, _ = watched_dog(tmp_path, monkeypatch, second, store)
    after.started = now + timedelta(minutes=1)
    asyncio.run(after.tick(now + timedelta(minutes=3)))
    assert not second.notes
    second.status["last_check"] = now + timedelta(minutes=4)
    asyncio.run(after.tick(now + timedelta(minutes=5)))
    asyncio.run(after.tick(now + timedelta(minutes=10)))
    assert second.notes == ["✅ После перезапуска мониторинг Авито снова работает."] and not store.get_state(wd.ALERT_KEY)


def test_stale_alert_names_the_last_block_instead_of_no_error(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})
    bot = Bot()
    m = make_monitor(tmp_path, avito=SimpleNamespace(proxy=None), bot=bot)

    async def rotate_ip(link_lost=False):
        return True

    monkeypatch.setattr(m, "rotate_ip", rotate_ip)
    now = datetime.now()
    m.status["last_check"] = now - timedelta(minutes=40)
    asyncio.run(m.on_blocked(av.ProxyDown("прокси не отвечает: net::ERR_X")))
    assert m.status["block_reason"] == "прокси не отвечает: net::ERR_X"
    dog, _ = watched_dog(tmp_path, monkeypatch, m, m.store)
    asyncio.run(dog.tick(now + timedelta(minutes=1)))
    alert = bot.sent[-1][1]
    assert alert.startswith("🚨") and f"Последний блок Авито: {m.status['last_block']:%H:%M} — прокси не отвечает: net::ERR_X" in alert
    assert "Последняя ошибка" not in alert
    assert wd.problem_text({"last_block": now - timedelta(minutes=5), "last_check": now, "last_error": None}) == "Последняя ошибка: нет"
    assert wd.problem_text({"last_block": now, "last_check": None}) == f"Последний блок Авито: {now:%H:%M}"


def test_health_names_what_the_bot_is_really_doing(monkeypatch):
    monkeypatch.setattr(settings, "check_interval_max", 5)
    monkeypatch.setattr(settings, "captcha_wait_min", 10)
    now = datetime.now()
    fresh = {"last_check": now - timedelta(seconds=5)}

    def state(status, paused=False, browser=None, held=False, started=now - timedelta(hours=1)):
        return wd.health(status, now, paused, browser, held, started)

    assert state(fresh) == ("ok", "🟢 Мониторинг работает")
    assert state(fresh, paused=True) == ("paused", "⏸ На паузе")
    until = now + timedelta(minutes=10)
    assert state(fresh, paused=True, browser=until.timestamp()) == ("browser", f"🖥 Вход через браузер до {until:%H:%M}")
    assert state(fresh, browser=(now - timedelta(minutes=1)).timestamp())[0] == "ok"
    assert state({**fresh, "captcha_wait": True, "captcha_since": now}) == ("captcha", wd.CAPTCHA_LINE)
    assert "у админов в личке" in wd.CAPTCHA_LINE and "Админ → Состояние" in wd.CAPTCHA_LINE and "владельц" not in wd.CAPTCHA_LINE
    pause = now + timedelta(minutes=12)
    assert state({**fresh, "pause_until": pause.timestamp()}) == ("blocked", f"⏳ Авито блокирует все IP, пауза до {pause:%H:%M}")
    assert state({**fresh, "pause_until": (now - timedelta(minutes=1)).timestamp()})[0] == "ok"
    assert state(fresh, held=True) == ("held", "🧪 Идёт тест владельца, поиск ждёт")
    assert state({"last_check": now - timedelta(minutes=20)}) == ("late", "⚠️ Нет проверок 20 мин")
    assert state({"last_check": now - timedelta(minutes=9)})[0] == "ok"
    expired = {"last_check": now - timedelta(minutes=20), "captcha_wait": True, "captcha_since": now - timedelta(minutes=20)}
    assert state(expired)[0] == "late"
    assert state({"last_check": None}, started=now - timedelta(minutes=3)) == ("ok", "🟢 Мониторинг работает")
    assert state({"last_check": None}, started=now - timedelta(minutes=15)) == ("late", "⚠️ Нет проверок 15 мин")
    monkeypatch.setattr(settings, "check_interval_max", 1)
    assert state({"last_check": now - timedelta(minutes=4)})[0] == "ok"
    assert state({"last_check": now - timedelta(minutes=6)})[0] == "late"


def test_heartbeat_counts_checks_blocks_and_posts(tmp_path, caplog):
    m = make_monitor(tmp_path)
    for kind in ("check", "check", "block", "post"):
        m.note(kind)
    dog = wd.Watchdog(m, m.store)
    with caplog.at_level(logging.INFO, logger="bot.watchdog"):
        dog.report_lag()
    assert "За 5 мин: проверок 2, блоков 1, постов 1, медленных страниц без смены IP / настоящих обрывов: линия 1 — 0/0; задержка цикла событий 0.000 с" in caplog.text
