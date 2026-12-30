import asyncio
import logging

import bot.android as android
import bot.control as control
from tests.test_browser2 import Msg, _setup

DUMP = """Current Notification Manager state:
  Notification List:
    NotificationRecord(0x0903e51f: pkg=com.android.shell user=UserHandle{0} id=2020 tag=t importance=3 key=0|com.android.shell|2020|t|2000: Notification(channel=shell_cmd))
      key=0|com.android.shell|2020|t|2000
            extras={
                android.title=String (Тест)
            }
      mCreationTimeMs=1795227239648
    NotificationRecord(0x0a11b2c3: pkg=com.avito.android user=UserHandle{0} id=7 tag=s importance=4 key=0|com.avito.android|7|s|10123: Notification(channel=saved_search))
      key=0|com.avito.android|7|s|10123
            when=1795227240000
            extras={
                android.title=String (Новые объявления: iPhone в Краснодаре)
                android.text=String (iPhone 15 Pro, 256 ГБ — 65 000 ₽)
                android.subText=SpannableString (Сохранённый поиск)
            }
      mCreationTimeMs=1795227240100
    NotificationRecord(0x0b22c3d4: pkg=com.avito.android user=UserHandle{0} id=8 tag=null importance=2 key=0|com.avito.android|8|null|10123: Notification(channel=other))
      key=0|com.avito.android|8|null|10123
      mCreationTimeMs=1795227200000
"""


def test_notifications_keep_only_avito_records_with_their_texts():
    items = android.notifications(DUMP)
    assert [n["key"] for n in items] == ["0|com.avito.android|7|s|10123", "0|com.avito.android|8|null|10123"]
    first = items[0]
    assert first["title"] == "Новые объявления: iPhone в Краснодаре"
    assert first["text"] == "iPhone 15 Pro, 256 ГБ — 65 000 ₽"
    assert first["subText"] == "Сохранённый поиск"
    assert first["posted"] == 1795227240.1


def test_push_watch_skips_what_was_there_at_start_and_reports_new_and_updated():
    watch = android.PushWatch()
    old = android.notifications(DUMP)
    assert watch.fresh(old) == []
    assert watch.fresh(old) == []
    updated = [dict(old[0], posted=1795227300.0), old[1], {"key": "k3", "posted": 1795227301.0, "title": "Новое"}]
    assert [n["key"] for n in watch.fresh(updated)] == [old[0]["key"], "k3"]
    assert watch.fresh([updated[2]]) == [] and set(watch.seen) == {"k3"}


def test_push_report_logs_text_and_age(caplog):
    watch = android.PushWatch()
    with caplog.at_level(logging.INFO, logger="bot.android"):
        watch.report({"key": "k", "posted": 100.0, "title": "iPhone", "text": "65 000 ₽"}, now=103.5)
    assert "Пуш Авито: «iPhone» — 65 000 ₽; показан 3.5 с назад" in caplog.text and watch.count == 1


def test_screen_turns_pointer_gestures_into_adb_input(monkeypatch):
    calls = []

    async def fake(*args, timeout=android.RUN_TIMEOUT):
        calls.append(args)
        return b""

    monkeypatch.setattr(android, "adb", fake)
    clock = iter([10.0, 10.1, 20.0, 21.0, 30.0, 30.4])
    monkeypatch.setattr(android, "clock", lambda: next(clock))
    screen = android.AndroidScreen()

    async def run():
        await screen.remote_mouse("down", 100.4, 200.6)
        await screen.remote_mouse("move", 105, 205)
        await screen.remote_mouse("up", 104, 203)
        await screen.remote_mouse("down", 50, 60)
        await screen.remote_mouse("up", 52, 61)
        await screen.remote_mouse("down", 360, 1200)
        await screen.remote_mouse("up", 360, 400)
        await screen.remote_mouse("up", 1, 1)
        await screen.remote_type("ab c'd")
        await screen.remote_key("Enter")
        await screen.remote_reload()

    asyncio.run(run())
    assert calls == [("shell", "input", "tap", "104", "203"),
                     ("shell", "input", "swipe", "50", "60", "50", "60", "1000"),
                     ("shell", "input", "swipe", "360", "1200", "360", "400", "400"),
                     ("shell", "input", "text", "'ab%sc'\"'\"'d'"),
                     ("shell", "input", "keyevent", "66"),
                     ("shell", "input", "keyevent", "4")]


def test_screen_stream_sends_frames_until_stopped(monkeypatch):
    async def shot(*args, timeout=android.RUN_TIMEOUT):
        return b"\x89PNG"

    monkeypatch.setattr(android, "adb", shot)
    monkeypatch.setattr(android, "FRAME_SEC", 0.01)

    async def run():
        frames, ends = [], []
        stop = await android.AndroidScreen().remote_stream(frames.append, lambda: ends.append(1))
        await asyncio.sleep(0.05)
        await stop()
        count = len(frames)
        await asyncio.sleep(0.03)
        return frames, count, ends

    frames, count, ends = asyncio.run(run())
    assert count >= 2 and len(frames) == count and set(frames) == {b"\x89PNG"} and not ends


def test_emu_command_needs_private_chat_and_a_running_emulator(tmp_path, monkeypatch):
    store, m, opened = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(android, "available", lambda: True)
    state = {"online": False}

    async def online():
        return state["online"]

    monkeypatch.setattr(android, "online", online)
    answers = []
    asyncio.run(control.cmd_emu(Msg(answers, "supergroup")))
    asyncio.run(control.cmd_emu(Msg(answers)))
    assert "в личке" in answers[0] and "не на связи" in answers[1] and not opened
    state["online"] = True
    asyncio.run(control.cmd_emu(Msg(answers)))
    screen, own = opened[0]
    assert isinstance(screen, android.AndroidScreen) and not own
    assert "эмулятора" in answers[2] and "https://example.com/c/token" in answers[2]
    assert store.get_state("paused") != "1"


UI = ('<hierarchy rotation="0"><node index="0" text="Не удалось загрузить объявления" resource-id="" class="android.widget.TextView" '
      'package="com.avito.android" content-desc="" clickable="false" bounds="[120,880][600,980]" />'
      '<node index="1" text="ПОВТОРИТЬ" resource-id="" class="android.widget.Button" package="com.avito.android" content-desc="" '
      'clickable="true" bounds="[290,1012][430,1068]" />'
      '<node index="2" text="Повторить" resource-id="" class="android.widget.Button" package="ru.vk.store" content-desc="" '
      'clickable="true" bounds="[0,0][100,100]" /></hierarchy>')


def test_retry_spot_finds_the_avito_retry_button_center_only():
    assert android.retry_spot(UI) == (360, 1040)
    assert android.retry_spot(UI.replace("ПОВТОРИТЬ", "Сохранить")) is None
    assert android.retry_spot(UI, pkg="ru.vk.store") == (50, 50)


def test_retry_watch_taps_only_when_avito_is_in_front_and_backs_off(monkeypatch, caplog):
    state = {"now": 1000.0, "front": True, "ui": UI}
    taps = []

    async def adb(*args, timeout=android.RUN_TIMEOUT):
        if "mCurrentFocus" in args[-1]:
            return b"  mCurrentFocus=Window{1 u0 com.avito.android/com.avito.android.Launcher}\n" if state["front"] else b""
        if "uiautomator" in args[-1]:
            return state["ui"].encode()
        if args[:3] == ("shell", "input", "tap"):
            taps.append((int(args[3]), int(args[4])))
            return b""
        raise AssertionError(args)

    monkeypatch.setattr(android, "adb", adb)
    monkeypatch.setattr(android, "clock", lambda: state["now"])
    watch = android.RetryWatch()

    async def run():
        with caplog.at_level(logging.INFO, logger="bot.android"):
            assert await watch.check() and taps == [(360, 1040)] and watch.gap == android.RETRY_GAP_SEC
            state["now"] += 30
            assert not await watch.check() and len(taps) == 1
            state["now"] += 30
            assert await watch.check() and watch.gap == android.RETRY_GAP_SEC * 2
            state["now"] += android.RETRY_GAP_MAX_SEC * 4
            for _ in range(5):
                await watch.check()
                state["now"] += android.RETRY_GAP_MAX_SEC
            assert watch.gap == android.RETRY_GAP_MAX_SEC
            state["ui"] = "<hierarchy />"
            assert not await watch.check() and watch.gap == android.RETRY_GAP_SEC and not watch.stuck
            state["ui"], state["front"] = UI, False
            state["now"] += android.RETRY_GAP_SEC
            assert not await watch.check()
            state["front"] = True
            assert await watch.check() and watch.gap == android.RETRY_GAP_SEC

    asyncio.run(run())
    assert "нажала «Повторить» (1 раз)" in caplog.text and len(taps) == watch.taps
