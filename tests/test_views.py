import bot.__main__ as ui
from bot.db import Store


def test_market_views_show_ranges(tmp_path):
    ui.store = Store(tmp_path / "t.sqlite")
    ui.store.save_eval("13", 128, "Хорошее", 40000, 45000)
    ui.store.save_eval("13", 128, "Отличное", 42500, 47000)
    assert ui.eval_lines("13") == ["• 128 ГБ: отл 42,5–47 · хор 40–45"]
    full = ui.eval_lines("13", full=True)
    assert "  Хорошее: <b>40 000–45 000 ₽</b> (ср. 42 500 ₽)" in full


def test_status_shows_live_rhythm_and_refresh_progress(tmp_path, monkeypatch):
    import time
    from datetime import datetime, timedelta
    import bot.monitor as mon
    from bot.config import settings
    monkeypatch.setattr(settings, "fast_json", True)
    monkeypatch.setattr(settings, "fast_json_sec", 15)
    monkeypatch.setattr(settings, "block_slowdown_min", 10)
    monkeypatch.setattr(settings, "block_slowdown_factor", 2.0)
    monkeypatch.setattr(settings, "model_sweep", 1)
    monkeypatch.setattr(mon, "is_night", lambda: False)
    ui.store = Store(tmp_path / "t.sqlite")
    ui.store.save_eval("13", 128, "Хорошее", 40000, 45000)
    from types import SimpleNamespace
    m = mon.Monitor(None, ui.store, SimpleNamespace(proxy=None))
    m.next_deep = time.monotonic() + 300
    m.last_block = time.monotonic() - 60
    m.status["last_check"] = datetime.now() - timedelta(seconds=5)
    m.refreshing = True
    m.evaluation.refresh_since = datetime.now() - timedelta(minutes=1)
    monkeypatch.setattr(ui, "monitor", m, raising=False)
    monkeypatch.setattr(ui, "channels", lambda: [1], raising=False)
    text = ui.status_text()
    assert "1-я стр. раз в ~15 с (JSON), после блока ×2 ещё 9 мин" in text
    assert "полный проход 5 стр." in text and "(через 5 мин)" in text and "с назад)" in text
    assert "Идёт обновление цен с" in text and "обновлено 1 из ~1" in text


def test_market_button_text_still_works_next_to_status(tmp_path):
    ui.store = Store(tmp_path / "t.sqlite")
    ui.store.save_eval("13", 128, "Хорошее", 40000, 45000)
    assert "40 000–45 000" in ui.market_text("13") and callable(ui.market_status)


def status_setup(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace
    import bot.monitor as mon
    monkeypatch.setattr(mon, "is_night", lambda: False)
    store = Store(tmp_path / "t.sqlite")
    m = mon.Monitor(None, store, SimpleNamespace(proxy=None))
    m.started = time.monotonic() - 3600
    monkeypatch.setattr(ui, "store", store, raising=False)
    monkeypatch.setattr(ui, "monitor", m, raising=False)
    monkeypatch.setattr(ui, "channels", lambda: [1], raising=False)
    return store, m


def test_status_says_when_checks_stopped_instead_of_working(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    store, m = status_setup(tmp_path, monkeypatch)
    m.status["last_check"] = datetime.now() - timedelta(minutes=20)
    text = ui.status_text(False)
    assert "⚠️ Нет проверок 20 мин" in text and "Мониторинг работает" not in text
    m.status["last_check"] = datetime.now()
    assert "🟢 Мониторинг работает" in ui.status_text(False)
    store.set_state("paused", "1")
    assert "⏸ На паузе" in ui.status_text(False) and "Мониторинг работает" not in ui.status_text(False)


def test_status_captcha_and_block_pause_use_one_honest_line(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    _, m = status_setup(tmp_path, monkeypatch)
    m.status.update(last_check=datetime.now() - timedelta(minutes=3), captcha_wait=True, captcha_since=datetime.now())
    text = ui.status_text(False)
    assert "🧩 Ждёт капчу — картинка у админов в личке" in text and "от владельца" not in text and text.count("🧩") == 1
    assert "Мониторинг работает" not in text
    until = datetime.now() + timedelta(minutes=12)
    m.status.update(captcha_wait=False, pause_until=until.timestamp())
    text = ui.status_text(False)
    assert f"⏳ Авито блокирует все IP, пауза до {until:%H:%M}" in text and text.count("⏳") == 1


def test_status_shows_each_city_and_the_account_state(tmp_path, monkeypatch):
    import re
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from bot.matching import Filters
    _, m = status_setup(tmp_path, monkeypatch)
    assert "🏙 Краснодар: ещё не было · Москва: нет поисков" in ui.status_text(False)
    m.feed = SimpleNamespace(recipients=lambda: [(1, Filters(cities=frozenset({"moskva"})), frozenset())])
    m.scanned_at = float("-inf")
    text = ui.status_text(False)
    assert "🏙 Краснодар: ещё не было · Москва: ещё не было" in text and "👤 Аккаунт Авито: ещё не проверен" in text
    m.status["cities"].update(krasnodar=datetime.now() - timedelta(seconds=4), moskva=datetime.now() - timedelta(minutes=9))
    m.status["account"] = None
    text = ui.status_text(False)
    assert re.search(r"🏙 Краснодар: [45] с назад · Москва: 9 мин назад", text)
    assert "👤 Аккаунт Авито: не определён" in text
    m.status["cities"]["moskva"] = datetime.now() - timedelta(hours=5)
    m.status["account"] = False
    text = ui.status_text(False)
    assert "Москва: 5 ч назад" in text and "👤 Аккаунт Авито: без входа" in text


def test_bot_profile_names_both_cities():
    assert ui.short_description() == "Выгодные iPhone с Авито: Краснодар и Москва"
    assert ui.description().startswith("🔎 Слежу за Авито в Краснодаре и Москве и сразу присылаю")
    assert len(ui.short_description()) <= 120 and len(ui.description()) <= 512


def test_market_status_flags_an_old_base_and_an_incomplete_night_refresh(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    import bot.monitor as mon
    store, _ = status_setup(tmp_path, monkeypatch)
    store.save_eval("13", 128, "Хорошее", 40000, 45000)
    assert "старше суток" not in ui.market_status() and "не до конца" not in ui.market_status()
    store.db.execute("UPDATE avito_eval SET updated_at=?", ((datetime.now() - timedelta(hours=30)).isoformat(),))
    store.db.commit()
    assert "⚠️ база старше суток" in ui.market_status()
    store.set_state(mon.EVAL_ALARM_KEY, (datetime.now() - timedelta(days=1)).date().isoformat())
    assert "не до конца" not in ui.market_status()
    store.set_state(mon.EVAL_ALARM_KEY, datetime.now().date().isoformat())
    assert "⚠️ Ночное обновление цен прошло не до конца" in ui.market_status()
    assert "Ночное обновление цен прошло не до конца" in ui.status_text(False)


def test_noisy_libraries_log_only_warnings():
    import logging
    loggers = [logging.getLogger(name) for name in ("httpx", "aiogram.event")]
    levels = [logger.level for logger in loggers]
    try:
        ui.quiet_loggers()
        assert all(logger.level == logging.WARNING for logger in loggers)
    finally:
        for logger, level in zip(loggers, levels):
            logger.setLevel(level)
