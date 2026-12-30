import asyncio
import logging
import os
import re
import shlex
import time
from contextlib import suppress

log = logging.getLogger(__name__)

ADB = os.environ.get("ADB_PATH", "/opt/android/platform-tools/adb")
SERIAL = os.environ.get("EMU_SERIAL", "emulator-5554")
AVITO_PKG = "com.avito.android"
RUN_TIMEOUT = 15
FRAME_SEC = 0.8
TAP_PX = 12
LONG_SEC = 0.6
PUSH_SEC = 2.0
PUSH_IDLE_SEC = 60.0
KEYS = {"Enter": "66", "Backspace": "67", "Tab": "61"}
BACK = "4"
RECORD = re.compile(r"NotificationRecord\(0x[0-9a-f]+: pkg=(\S+)")
FIELD = re.compile(r"^\s*(key|mCreationTimeMs|android\.title|android\.text|android\.bigText|android\.subText)=(.*)$")
clock = time.monotonic
VALUE = re.compile(r"^\w+ \((.*)\)$", re.S)
RETRY_SEC = 30.0
RETRY_GAP_SEC, RETRY_GAP_MAX_SEC = 60.0, 600.0
RETRY_TEXTS = ("повторить",)
TAG = re.compile(r"<node\b[^>]*>")
ATTR = re.compile(r'([\w-]+)="([^"]*)"')
BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
UI_DUMP = "/sdcard/parser-ui.xml"


class AdbError(RuntimeError):
    pass


def available() -> bool:
    return os.path.isfile(ADB) and os.access(ADB, os.X_OK)


async def adb(*args: str, timeout: float = RUN_TIMEOUT) -> bytes:
    proc = await asyncio.create_subprocess_exec(ADB, "-s", SERIAL, *args, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise AdbError(f"adb {args[0]}: нет ответа за {timeout:.0f} с") from None
    if proc.returncode:
        raise AdbError(f"adb {args[0]}: {(err or out).decode(errors='replace').strip()[:200]}")
    return out


async def online() -> bool:
    try:
        return (await adb("get-state", timeout=5)).strip() == b"device"
    except (AdbError, OSError):
        return False


def text_arg(text: str) -> str:
    return shlex.quote(text.replace(" ", "%s"))


class AndroidScreen:
    proxy = None

    def __init__(self):
        self.on_screen_until = 0.0
        self.start: tuple[float, float, float] | None = None

    async def remote_screenshot(self) -> bytes:
        return await adb("exec-out", "screencap", "-p")

    async def remote_stream(self, on_frame, on_end):
        async def loop():
            while True:
                try:
                    on_frame(await self.remote_screenshot())
                except (AdbError, OSError):
                    on_end()
                    return
                await asyncio.sleep(FRAME_SEC)

        task = asyncio.ensure_future(loop())

        async def stop():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task

        return stop

    async def remote_mouse(self, kind: str, x: float, y: float):
        if kind == "down":
            self.start = (x, y, clock())
            return
        if kind != "up" or self.start is None:
            return
        x0, y0, t0 = self.start
        self.start = None
        held = clock() - t0
        if abs(x - x0) <= TAP_PX and abs(y - y0) <= TAP_PX:
            if held < LONG_SEC:
                await adb("shell", "input", "tap", str(round(x)), str(round(y)))
                return
            x, y = x0, y0
        ms = str(max(100, min(2000, round(held * 1000))))
        await adb("shell", "input", "swipe", str(round(x0)), str(round(y0)), str(round(x)), str(round(y)), ms)

    async def remote_type(self, text: str):
        if text:
            await adb("shell", "input", "text", text_arg(text))

    async def remote_key(self, key: str):
        await adb("shell", "input", "keyevent", KEYS[key])

    async def remote_reload(self):
        await adb("shell", "input", "keyevent", BACK)

    async def ip_blocked(self) -> bool:
        return False


def value(raw: str) -> str:
    raw = raw.strip()
    m = VALUE.match(raw)
    return m.group(1) if m else raw


def notifications(dump: str, pkg: str = AVITO_PKG) -> list[dict]:
    found, cur = [], None
    for line in dump.splitlines():
        if m := RECORD.search(line):
            cur = {"pkg": m.group(1)} if m.group(1) == pkg else None
            if cur is not None:
                found.append(cur)
            continue
        if cur is None:
            continue
        if f := FIELD.match(line):
            name, raw = f.groups()
            if name == "key":
                cur.setdefault("key", raw.strip())
            elif name == "mCreationTimeMs":
                with suppress(ValueError):
                    cur.setdefault("posted", int(raw.strip()) / 1000)
            else:
                cur.setdefault(name.split(".", 1)[1], value(raw))
    return [n for n in found if n.get("key")]


class PushWatch:
    def __init__(self, pkg: str = AVITO_PKG, every: float = PUSH_SEC):
        self.pkg, self.every = pkg, every
        self.seen: dict[str, float] = {}
        self.primed = False
        self.count = 0

    def fresh(self, items: list[dict]) -> list[dict]:
        new = []
        for n in items:
            stamp = n.get("posted", 0.0)
            if self.seen.get(n["key"]) == stamp:
                continue
            self.seen[n["key"]] = stamp
            if self.primed:
                new.append(n)
        keys = {n["key"] for n in items}
        for key in [k for k in self.seen if k not in keys]:
            del self.seen[key]
        self.primed = True
        return new

    def report(self, n: dict, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.count += 1
        lag = now - n["posted"] if n.get("posted") else None
        log.info("Пуш Авито: «%s» — %s%s%s", n.get("title", ""), n.get("bigText") or n.get("text", ""),
                 f" ({n['subText']})" if n.get("subText") else "",
                 f"; показан {lag:.1f} с назад" if lag is not None else "")

    async def run(self):
        if not available():
            log.info("Пуши Авито: adb не найден (%s) — чтение пушей выключено", ADB)
            await asyncio.Event().wait()
        down = False
        while True:
            if not await online():
                if not down:
                    log.warning("Пуши Авито: эмулятор %s не на связи — проверяю раз в %.0f с", SERIAL, PUSH_IDLE_SEC)
                down, self.primed = True, False
                await asyncio.sleep(PUSH_IDLE_SEC)
                continue
            if down:
                log.info("Пуши Авито: эмулятор %s снова на связи", SERIAL)
                down = False
            try:
                dump = (await adb("shell", "dumpsys", "notification", "--noredact")).decode(errors="replace")
            except (AdbError, OSError) as e:
                log.info("Пуши Авито: не прочитала уведомления: %s", e)
                await asyncio.sleep(PUSH_IDLE_SEC)
                continue
            for n in self.fresh(notifications(dump, self.pkg)):
                if n.get("title") or n.get("text"):
                    self.report(n)
            await asyncio.sleep(self.every)


def retry_spot(xml: str, pkg: str = AVITO_PKG) -> tuple[int, int] | None:
    for tag in TAG.findall(xml):
        attrs = dict(ATTR.findall(tag))
        if attrs.get("package") != pkg or attrs.get("text", "").strip().lower() not in RETRY_TEXTS:
            continue
        if box := BOUNDS.fullmatch(attrs.get("bounds", "")):
            x1, y1, x2, y2 = map(int, box.groups())
            return (x1 + x2) // 2, (y1 + y2) // 2
    return None


class RetryWatch:
    def __init__(self, pkg: str = AVITO_PKG, every: float = RETRY_SEC):
        self.pkg, self.every = pkg, every
        self.gap, self.next_at, self.taps, self.stuck = RETRY_GAP_SEC, 0.0, 0, False

    async def front(self) -> bool:
        out = await adb("shell", "dumpsys window | grep mCurrentFocus; true")
        return f" {self.pkg}/".encode() in out

    async def spot(self) -> tuple[int, int] | None:
        xml = await adb("shell", f"rm -f {UI_DUMP}; uiautomator dump {UI_DUMP} >/dev/null && cat {UI_DUMP}")
        return retry_spot(xml.decode(errors="replace"), self.pkg)

    async def check(self) -> bool:
        now = clock()
        if now < self.next_at or not await self.front():
            return False
        spot = await self.spot()
        if spot is None:
            self.gap, self.stuck = RETRY_GAP_SEC, False
            return False
        if self.stuck:
            self.gap = min(RETRY_GAP_MAX_SEC, self.gap * 2)
        await adb("shell", "input", "tap", str(spot[0]), str(spot[1]))
        self.taps, self.stuck, self.next_at = self.taps + 1, True, now + self.gap
        log.info("Авито на эмуляторе: нажала «Повторить» (%s раз); следующая попытка не раньше чем через %.0f с",
                 self.taps, self.gap)
        return True

    async def run(self):
        if not available():
            await asyncio.Event().wait()
        while True:
            with suppress(AdbError, OSError):
                if await online():
                    await self.check()
            await asyncio.sleep(self.every)
