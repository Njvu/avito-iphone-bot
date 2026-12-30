import asyncio
import ctypes
import gc
import logging
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing, suppress
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from bot.config import settings
from bot.monitor import BROWSER_PAUSE_KEY

log = logging.getLogger(__name__)
LAG_STEP_SEC = 0.5
LAG_WARN_SEC = 1.0
CAPTCHA_GRACE_MIN = 5
SHUTDOWN_STEP_SEC = 15
SHUTDOWN_HARD_SEC = 150
ALERT_KEY = "watchdog_alert"
LATE_MIN = 5
CAPTCHA_LINE = "🧩 Ждёт капчу — картинка у админов в личке, решить можно в приложении: Админ → Состояние"


def backup_db(source: sqlite3.Connection | Path, folder: Path, keep: int = 7) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"bot-{datetime.now():%Y%m%d}.sqlite3"
    with closing(sqlite3.connect(target)) as dst:
        if isinstance(source, sqlite3.Connection):
            source.backup(dst)
        else:
            with closing(sqlite3.connect(source)) as src:
                src.backup(dst)
    for old in sorted(folder.glob("bot-*.sqlite3"))[:-keep]:
        old.unlink()
    return target


def check_db(path: Path) -> str:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("PRAGMA integrity_check").fetchone()[0]


def release_memory() -> None:
    gc.collect()
    if sys.platform.startswith("linux"):
        with suppress(OSError, AttributeError):
            ctypes.CDLL("libc.so.6").malloc_trim(0)


def is_stale(status: dict, now: datetime, minutes: int) -> bool:
    if waiting(status, now):
        return False
    last = status.get("last_check")
    return last is None or now - last > timedelta(minutes=minutes)


def waiting(status: dict, now: datetime) -> bool:
    return captcha_waiting(status, now) or (status.get("pause_until") or 0) > now.timestamp()


def captcha_waiting(status: dict, now: datetime) -> bool:
    if not status.get("captcha_wait"):
        return False
    since = status.get("captcha_since")
    return since is None or now - since <= timedelta(minutes=settings.captcha_wait_min + CAPTCHA_GRACE_MIN)


def problem_text(status: dict) -> str:
    block, check = status.get("last_block"), status.get("last_check")
    if block and (check is None or block > check):
        reason = status.get("block_reason")
        return f"Последний блок Авито: {block:%H:%M}" + (f" — {reason}" if reason else "")
    return f"Последняя ошибка: {status.get('last_error') or 'нет'}"


def late_after() -> timedelta:
    return timedelta(minutes=max(LATE_MIN, 2 * settings.check_interval_max))


def health(status: dict, now: datetime, paused: bool, browser_until: float | None, held: bool,
           started: datetime) -> tuple[str, str]:
    if browser_until and browser_until > now.timestamp():
        return "browser", f"🖥 Вход через браузер до {datetime.fromtimestamp(browser_until):%H:%M}"
    if paused:
        return "paused", "⏸ На паузе"
    if captcha_waiting(status, now):
        return "captcha", CAPTCHA_LINE
    if (status.get("pause_until") or 0) > now.timestamp():
        return "blocked", f"⏳ Авито блокирует все IP, пауза до {datetime.fromtimestamp(status['pause_until']):%H:%M}"
    if held:
        return "held", "🧪 Идёт тест владельца, поиск ждёт"
    since = status.get("last_check") or started
    if now - since > late_after():
        return "late", f"⚠️ Нет проверок {int((now - since).total_seconds() // 60)} мин"
    return "ok", "🟢 Мониторинг работает"


async def stop_within(job, name: str, seconds: float = SHUTDOWN_STEP_SEC) -> None:
    try:
        await asyncio.wait_for(job, seconds)
    except TimeoutError:
        log.warning("Остановка: «%s» не завершилось за %s с", name, seconds)
    except Exception as e:
        log.warning("Остановка: «%s» — %s", name, e)


def exit_after(seconds: float) -> threading.Timer:
    def bail():
        log.warning("Остановка зависла дольше %s с — завершаю процесс", seconds)
        os._exit(0)

    timer = threading.Timer(seconds, bail)
    timer.daemon = True
    timer.start()
    return timer


class Watchdog:
    def __init__(self, monitor, store, restart=None):
        self.monitor, self.store, self.restart = monitor, store, restart
        self.started = datetime.now()
        self.alerted_at: datetime | None = None
        self.restored: bool | None = None
        self.quiet_at: datetime | None = None
        self.backup_day = None
        self.worst_lag = 0.0
        self.lag_task: asyncio.Task | None = None

    def daily_restart_due(self, now: datetime) -> bool:
        return (self.restart is not None and settings.daily_restart_hour >= 0
                and now.hour == settings.daily_restart_hour and now - self.started > timedelta(minutes=10)
                and self.store.get_state("daily_restart") != now.date().isoformat())

    async def measure_lag(self):
        while True:
            started = time.monotonic()
            await asyncio.sleep(LAG_STEP_SEC)
            self.worst_lag = max(self.worst_lag, time.monotonic() - started - LAG_STEP_SEC)

    def report_lag(self) -> None:
        count = getattr(self.monitor, "count", None)
        done = (f"проверок {count('check', 300)}, блоков {count('block', 300)}, постов {count('post', 300)}, "
                if callable(count) else "")
        gaps = getattr(self.monitor, "gaps_note", None)
        try:
            done += gaps() if callable(gaps) else ""
        except Exception:
            log.exception("Сторож: сводка по спискам городов не посчитана")
        lead = getattr(self.monitor, "lead_note", None)
        try:
            done += lead() if callable(lead) else ""
        except Exception:
            log.exception("Сторож: сводка по ведущей линии не посчитана")
        timing = getattr(self.monitor, "json_note", None)
        try:
            done += timing() if callable(timing) else ""
        except Exception:
            log.exception("Сторож: сводка по времени ответа JSON не посчитана")
        slow = getattr(self.monitor, "slow_note", None)
        try:
            done += slow() if callable(slow) else ""
        except Exception:
            log.exception("Сторож: сводка по медленным страницам не посчитана")
        phase = getattr(self.monitor, "phase_note", None)
        try:
            done += phase() if callable(phase) else ""
        except Exception:
            log.exception("Сторож: сводка по окну смены выдачи не посчитана")
        log.log(logging.WARNING if self.worst_lag >= LAG_WARN_SEC else logging.INFO,
                "За 5 мин: %sзадержка цикла событий %.3f с", done, self.worst_lag)
        self.worst_lag = 0.0

    def load_alert(self) -> None:
        if self.restored is not None:
            return
        raw = self.store.get_state(ALERT_KEY)
        try:
            self.alerted_at = datetime.fromisoformat(raw) if raw else None
        except ValueError:
            self.alerted_at = None
        self.restored = self.alerted_at is not None

    def mark_alert(self, now: datetime) -> None:
        self.alerted_at, self.restored = now, False
        self.store.set_state(ALERT_KEY, now.isoformat())

    async def recover(self, status: dict) -> None:
        last = status.get("last_check")
        if not self.alerted_at or not last or last <= self.alerted_at:
            return
        restored = self.restored
        self.alerted_at, self.restored = None, False
        self.store.set_state(ALERT_KEY, "")
        await self.monitor.notify_admins("✅ После перезапуска мониторинг Авито снова работает." if restored
                                         else "✅ Мониторинг Авито снова работает.")

    async def run(self):
        self.lag_task = asyncio.create_task(self.measure_lag())
        while True:
            await asyncio.sleep(300)
            try:
                await self.tick(datetime.now())
            except Exception as e:
                log.warning("Сторож: %s", e)

    async def tick(self, now: datetime):
        release_memory()
        self.report_lag()
        if self.daily_restart_due(now):
            self.store.set_state("daily_restart", now.date().isoformat())
            log.info("Ежедневный перезапуск бота в %s:00 — освобождаю память", settings.daily_restart_hour)
            await self.restart()
            return
        status = self.monitor.status
        self.load_alert()
        held = getattr(self.monitor, "held", None)
        paused = (self.store.get_state("paused") == "1"
                  or float(self.store.get_state(BROWSER_PAUSE_KEY) or 0) > now.timestamp()
                  or bool(held and held()))
        if paused or waiting(status, now):
            self.quiet_at = now
        warm = now - self.started > timedelta(minutes=settings.stale_minutes)
        stale = not paused and warm and is_stale(status, now, settings.stale_minutes)
        since = max(status.get("last_check") or self.started, self.quiet_at or self.started)
        stuck = stale and now - since > timedelta(minutes=2 * settings.stale_minutes)
        if stuck and self.restart is not None:
            log.error("Бот не проверял Авито больше %s мин — перезапускаю", 2 * settings.stale_minutes)
            self.mark_alert(now)
            await self.monitor.notify_admins(f"🚨 Бот не проверял Авито больше {2 * settings.stale_minutes} мин — "
                                             f"перезапускаюсь.\n{problem_text(status)}")
            await self.restart()
            return
        if stale and not self.alerted_at:
            self.mark_alert(now)
            await self.monitor.notify_admins(
                f"🚨 Бот не проверял Авито больше {settings.stale_minutes} мин.\n{problem_text(status)}")
        else:
            await self.recover(status)
        if settings.healthcheck_url and not stale:
            try:
                async with httpx.AsyncClient(timeout=15, trust_env=False) as c:
                    await c.get(settings.healthcheck_url)
            except httpx.HTTPError as e:
                log.warning("Сторож: пинг мониторинга не прошёл: %s", e)
        if self.backup_day != now.date():
            self.backup_day = now.date()
            target = await asyncio.to_thread(backup_db, self.store.path, settings.db_path.parent / "backup")
            state = await asyncio.to_thread(check_db, target)
            log.info("Копия базы: %s, проверка: %s", target, state)
            if state != "ok":
                await self.monitor.notify_admins(f"🚨 База повреждена: {state[:200]}. Последние копии — data/backup.")
