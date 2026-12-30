import asyncio
import json
import logging
import random
import re
import statistics
from dataclasses import asdict, fields, replace
import time
from collections import Counter, deque
from contextlib import nullcontext, suppress
from datetime import datetime, timedelta

import httpx
from aiogram import Bot
from aiogram.exceptions import (TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError,
                                TelegramRetryAfter)
from aiogram.types import BufferedInputFile, InputMediaPhoto

from bot import autodelete, features
from bot.ai import analyze
from bot.captcha import NEW_IMAGE, CaptchaRelay
from bot.catalog import MODEL_IDS, catalog_path, parse_catalog
from bot.avito import (CATALOG_TIMEOUT, JSON_COOLDOWN, json_gap, PHOTO_WAIT, START_TIMEOUT, Avito, Blocked, Pace, ProxyDown,
                       SlowPage, Unavailable, direct_ip_info, download_photos, exit_ip, proxy_alive, search_url)
from bot.config import CITY, REGIONS, ROOT, settings
from bot.damage import BAD, DEFAULT_ALLOWED, blocked, flag_confirmed, inspect_damage
from bot.db import EVAL_FALLBACK_HOURS, EVAL_HOURS, Store
from bot.drops import PriceDrops
from bot.matching import CITIES, city_of, searches_of
from bot.mobile import MOBILE_LANE, MOBILE_SHARE_SEC, MobileProbe, mobile_path
from bot.evaluation import EVAL_CONDITIONS, LANE_OUT_SEC, LANE_STREAK, NEIGHBORS, AvitoEvaluation, eval_condition, eval_price, why
from bot.models import ALL_MODELS, detect_phone, reject_reason
from bot.parser import Card, is_closed, parse_item, parse_search
from bot.phase import SwitchClock
from bot.proxies import ProxyPool, mask, own_proxies
from bot.remote import RemoteControl
from bot.text import normalize

log = logging.getLogger(__name__)

SHOP_SELLER = "продавец-магазин"
UNCLEAR = "состояние не подтверждено"

SHOP = re.compile(
    r"(?<!в )(?<!из )(?<!с )(?<!не )магазин(?!е\b|а\b|ам\b|ами\b|ы\b|н)|наш\w* магазин|"
    r"(даем|даём|предоставля\w*|выда\w*|наша|от нас|от магазина|от продавца)\s+гаранти|"
    r"гаранти\w* (от нас|от магазина|от продавца|\d+\s*(дн|мес|год)(?![^.,!?\n]{0,20}(apple|эпл|эппл)))|"
    r"(принима\w*|принимаю|возьм\w*)\s.{0,20}(trade.?in|трейд.?ин|в зач[её]т)|"
    r"рассрочк|в кредит|кредит от|"
    r"наш\w* (салон|сервис)|ассортимент|доставка по (всей )?росси"
)


def published_text(ts: float, now: datetime | None = None) -> str:
    moment = datetime.fromtimestamp(ts)
    days = ((now or datetime.now()).date() - moment.date()).days
    day = "сегодня" if days == 0 else "вчера" if days == 1 else f"{moment:%d.%m}"
    return f"{day} в {moment:%H:%M}"


def eval_window(now: datetime) -> bool:
    start, end = settings.avito_eval_hour, settings.avito_eval_end_hour
    return not 0 <= start < end <= 24 or start <= now.hour < end


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def raised_age(card: Card) -> str:
    age = card.age_hours
    if not card.published or age is None or age < RAISED_MIN_HOURS or time.time() - card.published > 3600:
        return ""
    if age < 24:
        hours = int(age)
        return f"{hours} {plural(hours, 'час', 'часа', 'часов')}"
    days = int(age // 24)
    return f"{days} {plural(days, 'день', 'дня', 'дней')}"


def money(n: int | float | None) -> str:
    return f"{int(n):,} ₽".replace(",", " ") if n is not None else "—"


def fmt_storage(gb: int) -> str:
    if not gb:
        return "память ?"
    return f"{gb // 1024} ТБ" if gb >= 1024 else f"{gb} ГБ"


def is_night(now: datetime | None = None) -> bool:
    lo, hi = settings.night_hours
    return lo <= (now or datetime.now()).hour < hi


def json_paused(avito) -> bool:
    paused = getattr(avito, "json_paused", None)
    return bool(paused and paused())


def off_site(avito) -> bool:
    on_site = getattr(avito, "on_site", None)
    return settings.fast_return and on_site is not None and not on_site()


POSTED_TODAY = re.compile(r"сегодня в (\d{1,2}):(\d{2})", re.I)


def posted_lag(posted: str, seen: datetime) -> float | None:
    m = POSTED_TODAY.search(posted or "")
    if not m:
        return None
    published = seen.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    lag = (seen - published).total_seconds()
    return lag if 0 <= lag < 3 * 3600 else None


ALLOWED_DAMAGE = re.compile(r"экран|стекл|крышк|корпус|задн|разбит|трещин|скол|царап")


def ai_rejects(ai: dict, text: str = "") -> bool:
    if ai.get("faceid") == "broken" and flag_confirmed("face id", text):
        return True
    if ai.get("icloud") == "locked" and flag_confirmed("icloud", text):
        return True
    return bool(ai_confirmed_flags(ai, text))


def ai_confirmed_flags(ai: dict, text: str) -> list[str]:
    damage = [str(x) for x in ai.get("damage") or [] if not ALLOWED_DAMAGE.search(normalize(str(x)))]
    flags = [str(x) for x in ai.get("red_flags") or []]
    items = [x for x in damage + flags if normalize(x).strip() not in ("", "нет", "none", "-")]
    return [x for x in items if not _allowed_only(x) and flag_confirmed(x, text)]


def _allowed_only(item: str) -> bool:
    s = normalize(item)
    return bool(ALLOWED_DAMAGE.search(s)) and not any(r != "__icloud__" and re.search(p, s) for p, r in BAD)


REFRESH_IDLE_TRIES, REFRESH_RETRY_SEC = 15, 120
EVAL_DAY_KEY = "eval_day"
EVAL_DAY_ATTEMPTS = 3
EVAL_ALARM_KEY = "eval_alarm_day"
EVAL_STALE_HOURS = 26
ROTATE_TIMEOUT_SEC, ROTATE_RETRY_SEC = 60, 30
STATUS_WORD = re.compile(r"[A-Za-z_-]{1,20}")
OWN_DOWN_SEC, OWN_RETRY_SEC, OWN_TRIES = 180, 600, 6
ERROR_RETRY_SEC = 30
SWEEP_PAUSE_SEC = 300
LOCATION_RETRY_SEC = 600
SCAN_CITIES_SEC = 60
SERVER_ERROR_RETRY_SEC = 1.5
RECYCLE_SEC = 600
RECYCLE_CLEAR_SEC = 60
LIST_FAILURES_BEFORE_HTML = 3
LIST_BACKOFF_MAX_SEC = 8
POST_TIMEOUT = 90
OLD_POST_SEC = 900
PHASE_KEY = "phase_samples"
ITEM_PAGE_TTL_SEC = 120
CHECK_POLL_WAIT_SEC = 10
POLL_STEP_SEC = 0.1
RAISED_MIN_HOURS = 2
RECHECK_DELAYS = (30, 60, 120, 300, 600)
STATES_LIMIT = 50_000
QUEUED = "ждёт проверки"
REPEATED_OUTCOMES = {"проверено ранее", "уже в группе", "только пользователям", QUEUED}
PRICE_CHECK_KEY = "price_check_day"
PRICE_CHECK_LINES = 15
EXCELLENT_GAP = 0.10
BROWSER_PAUSE_KEY = "browser_pause_until"
ACCOUNT_KEY = "avito_account"
NO_LOGIN_TEXT = ("⚠️ Нет входа в аккаунт Авито — новые объявления могут приходить позже. "
                 "Войти: приложение → Админ → Состояние → «Войти в Авито».")
LANE_NO_LOGIN_TEXT = ("⚠️ Нет входа в аккаунт Авито у линии {n} — её блокируют чаще, новые объявления могут приходить позже. "
                      "Войти: {how}.")
LANE_LOGIN_HOW = {1: "/browser в личке с ботом или приложение → Админ → Состояние → «Войти в Авито»"}
LOGIN_BACK_TEXT = "✅ Вход в аккаунт Авито восстановлен."
LANE_LOGIN_BACK_TEXT = "✅ Вход в аккаунт Авито у линии {n} восстановлен."
NETWORK_RETRY_SEC = 2
PROXY_DOWN_PAUSE = (30, 300)
EMPTY_BLOCK, EMPTY_ALARM = 5, 20
PRICE_DROP_TIMEOUT = 15
LANE_PROFILE = "browser2"
LANE_STEP_SEC = 0.5
LANE_IDLE_SEC = 1
LANE_RESTART_SEC = (30, 600)
LANE_DOWN_SEC = 15
LANE_DOWN_MAX_SEC = 30
COVER_GRACE_SEC = 3
LEAD_PAUSE_SEC = 0.2
CACHE_VARIANTS = ("pmax",)
PACE_WINDOW_SEC, PACE_STEP_SEC, PACE_MIN_SAMPLES = 300, 60, 20
PACE_MAX, PACE_UP, PACE_DOWN, PACE_HIGH, PACE_LOW = 2.0, 1.25, 1.15, 0.10, 0.04
LEAD_SWAP_SEC, LEAD_CHECK_SEC, LEAD_BAD_SHARE, LEAD_GOOD_SHARE, LEAD_MIN_ANSWERS = 300, 30, 0.50, 0.15, 8
LEAD_RESET_GRACE_SEC = 300
REFUSED_RESET_SHARE, REFUSED_RESET_ANSWERS, REFUSED_RESET_GAP_SEC = 0.3, 10, 600
REFUSED_IP_SHARE, REFUSED_IP_ANSWERS, REFUSED_IP_GAP_SEC = 0.4, 10, 600
PAGE_CALM_SEC = 60
LISTS_KEEP_SEC = 600
TROUBLES = ("slow", "drop", "refused", "block")
LEAD_LOST_TEXT = " Линия {n} была ведущей: {what}. Вернуть вход — {cmd}."
NEVER = (float("-inf"), 0)


def freshness(card: Card) -> float:
    age = card.age_hours
    return 0.0 if age is None else age


GENERIC_SELLERS = {"", "пользователь", "частное лицо"}
CARD_FIELDS = frozenset(f.name for f in fields(Card))


class EmptyResults(Blocked):
    pass


class Lane:
    def __init__(self, n: int, avito):
        self.n, self.avito = n, avito
        self.cities: list[str] = []
        self.turn = self.list_failures = self.crashes = self.downs = self.refusals = 0
        self.marks: dict[str, deque] = {kind: deque() for kind in TROUBLES}
        self.last_block = self.polled = float("-inf")
        self.recycled = self.delay = 0.0
        self.empty: dict[str, int] = {}
        self.tried: dict[str, tuple[float, int]] = {}
        self.cover: set[str] = set()
        self.checked: datetime | None = None
        self.away = self.down = self.broken = self.started = self.fresh = self.probing = False
        self.account: bool | None = None
        self.account_seen: bool | None = None
        self.account_checked = False
        self.role = ""
        self.variant = "pmax"
        self.reset_at = self.ip_at = float("-inf")
        self.lost_lead = False
        self.brake_until = float("-inf")
        self.lists: deque = deque()
        self.task: asyncio.Task | None = None

    @property
    def proxy(self) -> str | None:
        return getattr(self.avito, "proxy", None)


def lane_field(name: str) -> property:
    return property(lambda self: getattr(self.lanes[0], name), lambda self, value: setattr(self.lanes[0], name, value))


def report_crash(task: asyncio.Task) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        log.error("Фоновая задача «%s» упала: %r", task.get_name(), error, exc_info=error)


def seller_key(url: str, name: str) -> str:
    if url:
        return url
    name = (name or "").strip()
    return "" if name.lower() in GENERIC_SELLERS else name


def is_shop_text(text: str) -> bool:
    return bool(SHOP.search(normalize(text)))


def market_exclusion(card: Card) -> str:
    text = f"{card.title}\n{card.snippet}"
    reject = reject_reason(card.title, card.snippet)
    if reject:
        return reject
    shop = SHOP.search(normalize(text))
    if shop:
        return f"магазин «{shop.group(0).strip()}»"
    if any("выше рыночн" in b.lower() for b in card.badges):
        return "выше рыночной (Авито)"
    return ""


def price_anomalies(rows) -> list[str]:
    mids = {(city, model, storage, cond): eval_price(low, high, "avg")
            for city, model, storage, cond, low, high in rows if low > 0 and high > 0}
    found = []
    for (city, model, storage, cond), best in sorted(mids.items()):
        if cond != "Отличное":
            continue
        where = f"{city}, iPhone {model} {fmt_storage(storage)}"
        good = mids.get((city, model, storage, "Хорошее"))
        if good and best > good * (1 + EXCELLENT_GAP):
            found.append(f"{where}: «Отличное» {money(best)} дороже «Хорошего» {money(good)} "
                         f"на {round((best - good) * 100 / good)}%")
        if good and good > best:
            found.append(f"{where}: «Хорошее» {money(good)} дороже «Отличного» {money(best)}")
        top = mids.get((city, f"{model} Max", storage, "Отличное")) if model.endswith(" Pro") else None
        if top and best > top:
            found.append(f"{where}: «Отличное» {money(best)} дороже iPhone {model} Max той же памяти ({money(top)})")
    return found


def status_word(status) -> str:
    if status is None:
        return "нет"
    return status if isinstance(status, str) and STATUS_WORD.fullmatch(status) else "непонятный"


class Monitor:
    avito = lane_field("avito")
    city_turn = lane_field("turn")
    list_failures = lane_field("list_failures")
    refusals = lane_field("refusals")
    last_block = lane_field("last_block")
    empty_pages = lane_field("empty")

    def __init__(self, bot: Bot, store: Store, avito: Avito, remote: RemoteControl | None = None):
        self.lanes = [Lane(1, avito)]
        self.pace = Pace(settings.account_gap_sec)
        self.bot, self.store, self.remote = bot, store, remote
        self.remember_login(self.main)
        self.evaluation = AvitoEvaluation(avito, store, settings.avito_eval_city)
        store.keep_evals(EVAL_CONDITIONS)
        self.pending: set[asyncio.Task] = set()
        self.refreshing = False
        self.eval_out: dict[int, float] = {}
        self.rotations: list[float] = []
        self.proxy_ips: dict[str, str | None] = {}
        self.ready_at: dict[str, float] = {}
        self.renewing: dict[str, asyncio.Task] = {}
        self.claimed: dict[tuple, float] = {}
        self.background: set[asyncio.Task] = set()
        self.eval_task: asyncio.Task | None = None
        self.eval_attempts: dict[str, int] = {}
        self.ai_slots = asyncio.Semaphore(2)
        self.pool = ProxyPool()
        self.captcha = CaptchaRelay(bot)
        self.next_deep = float("-inf")
        self.sweep = 0
        self.sweep_paused_until = 0.0
        self.held_until = 0.0
        self.location: int | None = None
        self.location_retry_at = 0.0
        self.city_ids: dict[str, int] = {}
        self.city_retry_at: dict[str, float] = {}
        self.scanned = [CITY] if CITY in CITIES else []
        self.scanned_at = float("-inf")
        self.probe = (MobileProbe(settings.mobile_probe_min, settings.mobile_probe_sec)
                      if settings.mobile_probe_min > 0 else None)
        self.switch = SwitchClock()
        self.load_switch()
        self.listed: dict[str, tuple[float, int]] = {}
        self.gaps: dict[str, float] = {}
        self.list_gap: dict[str, float] = {}
        self.list_variant: dict[str, str] = {}
        self.variant_turn = 0
        self.lead_pick = 0
        self.pace_factor, self.pace_tuned = 1.0, float("-inf")
        self.lead_swapped = self.lead_checked = float("-inf")
        self.empty_alarmed: set[str] = set()
        self.unverified: dict[str, tuple] = {}
        self.states: dict[str, str] = {}
        self.item_pages: dict[str, tuple[float, asyncio.Future]] = {}
        self.polls = 0
        self.checked_poll: int | None = None
        self.item_gate: tuple | None = None
        self.checks: deque = deque()
        self.queued: set[str] = set()
        self.checker: asyncio.Task | None = None
        self.feed = None
        self.drops: asyncio.Task | None = None
        self.unblocking = False
        self.events: dict[str, deque] = {k: deque() for k in ("check", "block", "post", "rotation", "removed", "html", "late",
                                                              "old_found", "cover")}
        self.lags: deque = deque(maxlen=2000)
        self.rotation_wanted: asyncio.Future | None = None
        self.proxy_down = 0
        self.second_page_at = 0.0
        self.started = time.monotonic()
        self.recycled = self.started - RECYCLE_SEC / 2
        self.status = {"last_check": None, "last_error": None, "blocks": 0, "last_block": None,
                       "found": 0, "pause_until": None, "ai_fail": 0, "proxy": None, "cities": {}}

    def eval_due(self, now: datetime) -> bool:
        day = now.date().isoformat()
        if now.hour == settings.avito_eval_hour == settings.daily_restart_hour and self.store.get_state("daily_restart") != day:
            return False
        return (now.hour >= settings.avito_eval_hour and eval_window(now) and not self.refreshing and self.store.get_state(EVAL_DAY_KEY) != day
                and self.eval_attempts.get(day, 0) < EVAL_DAY_ATTEMPTS and not (self.eval_task and not self.eval_task.done()))

    def end_eval(self, now: datetime) -> bool:
        if not self.eval_task or self.eval_task.done() or eval_window(now):
            return False
        self.eval_task.cancel()
        log.info("Калькулятор Авито: ночное окно %s:00–%s:00 закончилось — останавливаю до следующей ночи",
                 settings.avito_eval_hour, settings.avito_eval_end_hour)
        return True

    async def daily_eval(self, now: datetime) -> None:
        day = now.date().isoformat()
        self.eval_attempts[day] = self.eval_attempts.get(day, 0) + 1
        since = now.replace(hour=settings.avito_eval_hour, minute=0, second=0, microsecond=0)
        log.info("Калькулятор Авито: ежедневное обновление базы цен (попытка %s): все %s моделей, %s и %s",
                 self.eval_attempts[day], len(ALL_MODELS), settings.avito_eval_city, ", ".join(self.evaluation.priced_cities()) or "—")
        try:
            total = await self.refresh_prices(since=since)
        except Exception:
            log.exception("Калькулятор Авито: ежедневное обновление упало (попытка %s)", self.eval_attempts[day])
            total = None
        if total is None:
            if self.eval_attempts[day] >= EVAL_DAY_ATTEMPTS:
                await self.eval_alarm(day, 0)
            return
        unfinished = self.evaluation.pending(list(ALL_MODELS))
        if unfinished and self.eval_attempts[day] < EVAL_DAY_ATTEMPTS:
            log.warning("Калькулятор Авито: ежедневное обновление не завершено (обновлено %s), повторю позже", total)
            return
        self.store.set_state(EVAL_DAY_KEY, day)
        if unfinished or self.evals_stale(datetime.now()):
            await self.eval_alarm(day, total)
            return
        log.info("Калькулятор Авито: ежедневное обновление завершено, обновлено %s, всего в базе %s", total, self.store.evals_count())
        await self.check_price_base(day)

    def price_rows(self) -> list[tuple]:
        since = (datetime.now() - timedelta(hours=EVAL_FALLBACK_HOURS)).isoformat()
        rows = self.store.db.execute(
            "SELECT ?, model, storage_gb, condition, min, max FROM avito_eval WHERE min>0 AND updated_at>=? UNION ALL "
            "SELECT city, model, storage_gb, condition, min, max FROM avito_eval_city WHERE min>0 AND updated_at>=?",
            (settings.avito_eval_city, since, since))
        return [tuple(r) for r in rows]

    async def check_price_base(self, day: str) -> list[str]:
        found = price_anomalies(self.price_rows())
        if found:
            log.warning("База цен: у Авито %s странных оценок, например: %s", len(found), "; ".join(found[:3]))
        if not found or self.store.get_state(PRICE_CHECK_KEY) == day:
            return found
        self.store.set_state(PRICE_CHECK_KEY, day)
        lines = found[:PRICE_CHECK_LINES]
        if len(found) > PRICE_CHECK_LINES:
            lines.append(f"…и ещё {len(found) - PRICE_CHECK_LINES}")
        await self.notify_owners(f"⚠️ Проверка базы цен Авито: подозрительные оценки после обновления ({len(found)}):\n"
                                 + "\n".join(lines))
        return found

    async def notify_owners(self, text: str):
        for uid in sorted(settings.admin_ids):
            try:
                await autodelete.send(self.bot, uid, text)
            except Exception as e:
                log.warning("Не удалось написать владельцу %s: %s", uid, e)

    def evals_stale(self, now: datetime) -> bool:
        updated = self.store.evals_updated()
        return bool(updated) and now - datetime.fromisoformat(updated) > timedelta(hours=EVAL_STALE_HOURS)

    async def eval_alarm(self, day: str, total: int) -> None:
        updated = self.store.evals_updated()
        when = f"{datetime.fromisoformat(updated):%d.%m %H:%M}" if updated else "—"
        log.error("Калькулятор Авито: база цен обновилась не до конца (попыток %s, обновлено %s, последнее обновление %s)",
                  self.eval_attempts.get(day, 0), total, when)
        if self.store.get_state(EVAL_ALARM_KEY) == day:
            return
        self.store.set_state(EVAL_ALARM_KEY, day)
        await self.notify_admins(f"⚠️ База цен Авито сегодня не обновилась до конца: обновлено {total}, "
                                 f"последнее обновление {when}. Пока беру прошлые цены (до 7 дней). "
                                 "Обновить вручную: /prices")

    async def refresh_prices(self, force: bool = True, since: datetime | None = None,
                             models: list[str] | None = None) -> int | None:
        if self.refreshing:
            return None
        self.refreshing = True
        self.evaluation.refresh_since = since or (datetime.now() if force else None)
        models = list(models or ALL_MODELS)
        total = 0
        idle = 0
        shared = len(self.lanes) > 1 and settings.avito_eval_lanes > 1
        workers: dict[int, AvitoEvaluation] = {}
        done_by: dict[int, int] = {}
        try:
            while idle < REFRESH_IDLE_TRIES:
                if shared:
                    n = await self.eval_round(models, workers, done_by)
                else:
                    n = await self.evaluation.step(models, settings.avito_eval_per_step, patient=True)
                total += n
                if n:
                    idle = 0
                    continue
                if not self.evaluation.pending(models):
                    break
                idle += 1
                await asyncio.sleep(REFRESH_RETRY_SEC)
            else:
                log.warning("Калькулятор Авито: нет прогресса %s мин, обновление остановлено",
                            REFRESH_IDLE_TRIES * REFRESH_RETRY_SEC // 60)
            return total
        finally:
            self.evaluation.refresh_since = None
            self.refreshing = False
            if workers:
                log.info("Калькулятор Авито: по линиям обновлено %s; отказов 429/439: %s",
                         ", ".join(f"линия {n} — {done_by.get(n, 0)}" for n in sorted(workers)),
                         ", ".join(f"линия {n} — {w.rejected}" for n, w in sorted(workers.items())))

    def eval_ready(self, lane: Lane) -> bool:
        return (self.healthy(lane) and not lane.avito.on_screen()
                and self.eval_out.get(lane.n, 0.0) <= time.monotonic())

    async def eval_round(self, models: list[str], workers: dict[int, AvitoEvaluation], done_by: dict[int, int]) -> int:
        lanes = [lane for lane in self.lanes[:max(1, settings.avito_eval_lanes)] if self.eval_ready(lane)]
        if not lanes:
            return 0
        queue = deque(model for model in models if self.evaluation.pending([model]))
        for lane in lanes:
            if lane.n not in workers:
                workers[lane.n] = self.evaluation.worker(lane.avito)
            workers[lane.n].avito = lane.avito
        tasks = [asyncio.create_task(self.eval_lane(lane, workers[lane.n], queue)) for lane in lanes]
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        total = 0
        for lane, result in zip(lanes, results):
            if isinstance(result, BaseException):
                log.warning("Калькулятор Авито: линия %s: %s", lane.n, why(result))
                self.eval_out[lane.n] = time.monotonic() + LANE_OUT_SEC
                continue
            total += result
            done_by[lane.n] = done_by.get(lane.n, 0) + result
        return total

    async def eval_lane(self, lane: Lane, ev: AvitoEvaluation, queue: deque) -> int:
        done = 0
        while queue and self.eval_ready(lane):
            model = queue.popleft()
            try:
                n = await ev.step([model], settings.avito_eval_per_step, patient=True)
            except Exception:
                queue.appendleft(model)
                raise
            done += n
            if ev.streak >= LANE_STREAK:
                self.eval_out[lane.n] = time.monotonic() + LANE_OUT_SEC
                ev.streak = 0
                log.warning("Калькулятор Авито: линия %s получила отказ Авито %s раза подряд, выхожу на %s мин",
                            lane.n, LANE_STREAK, LANE_OUT_SEC // 60)
                if self.evaluation.pending([model]):
                    queue.appendleft(model)
                break
            if n and self.evaluation.pending([model]):
                queue.append(model)
        return done

    def note(self, kind: str):
        now = time.monotonic()
        events = self.events[kind]
        events.append(now)
        while events and now - events[0] > 3600:
            events.popleft()

    @staticmethod
    def note_lane(lane: Lane, kind: str) -> None:
        now = time.monotonic()
        events = lane.marks[kind]
        events.append(now)
        while events and now - events[0] > 3600:
            events.popleft()

    @staticmethod
    def lane_count(lane: Lane, kind: str, seconds: float = 300) -> int:
        now = time.monotonic()
        return sum(1 for t in lane.marks[kind] if now - t <= seconds)

    def json_note(self) -> str:
        now, parts = time.monotonic(), []
        for lane in self.shown_lanes():
            times = [(took, status) for at, took, status in getattr(lane.avito, "json_times", ()) if now - at <= 300]
            if not times:
                continue
            ok = sorted(took for took, status in times if status == 200)
            cut = sum(status == "timeout" for _, status in times)
            spread = f"{statistics.median(ok):.1f}/{ok[int(len(ok) * 0.9)]:.1f} с" if ok else "-"
            parts.append(f"линия {lane.n} — {spread}, обрывов по {CATALOG_TIMEOUT} с {cut}")
        return f"ответ JSON медиана/p90: {', '.join(parts)}; " if parts else ""

    def slow_note(self) -> str:
        counts = ", ".join(f"линия {lane.n} — {self.lane_count(lane, 'slow')}/{self.lane_count(lane, 'drop')}"
                           for lane in self.shown_lanes())
        return f"медленных страниц без смены IP / настоящих обрывов: {counts}; "

    def keep_json(self, lane: Lane) -> bool:
        self.note_lane(lane, "refused")
        limit = settings.json_refusals_for_page
        if limit <= 1 or not getattr(lane.avito, "login", None):
            lane.refusals = 0
            return False
        lane.refusals += 1
        if lane.refusals < limit:
            return True
        lane.refusals = 0
        return False

    def count(self, kind: str, seconds: float = 3600) -> int:
        now = time.monotonic()
        return sum(1 for t in self.events[kind] if now - t <= seconds)

    def window(self, seconds: float = 3600) -> float:
        return min(seconds, time.monotonic() - self.started)

    def note_lag(self, lag: float, region: str = "") -> None:
        self.lags.append((time.monotonic(), lag, region))

    def recent_lags(self, seconds: float = 3600, region: str | None = None) -> list[float]:
        now = time.monotonic()
        return [lag for t, lag, *where in self.lags if now - t <= seconds and (region is None or where[:1] == [region])]

    def lags_by_city(self, seconds: float = 3600) -> dict[str, list[float]]:
        found = {name: self.recent_lags(seconds, name) for name in CITIES.values()}
        return {name: lags for name, lags in found.items() if lags}

    def post_delay(self, card: Card, coarse: bool = True) -> float:
        now = time.time()
        seen = self.store.seen_at(card.id)
        delays = [now - datetime.fromisoformat(seen).timestamp()] if seen else []
        if card.published:
            delays.append(now - card.published)
        if card.age_hours is not None and (coarse or not delays):
            delays.append(card.age_hours * 3600)
        return max(delays, default=0.0)

    @property
    def main(self) -> Lane:
        return self.lanes[0]

    @property
    def proxy_ip(self) -> str | None:
        return self.proxy_ips.get(self.avito.proxy or "")

    def request_rotation(self) -> asyncio.Future:
        if not self.rotation_wanted or self.rotation_wanted.done():
            self.rotation_wanted = asyncio.get_running_loop().create_future()
        return self.rotation_wanted

    async def serve_rotation(self):
        wanted = self.rotation_wanted
        if not wanted or wanted.done():
            return
        try:
            rotated = await self.rotate_ip()
            if rotated:
                self.note("rotation")
            wanted.set_result(rotated)
        except Exception as e:
            wanted.set_exception(e)

    async def notify_admins(self, text: str):
        for uid in self.store.admin_ids(settings.admin_ids):
            try:
                await autodelete.send(self.bot, uid, text)
            except Exception as e:
                log.warning("Не удалось написать админу %s: %s", uid, e)

    def mark(self, card_id: str, state: str) -> None:
        if state in REPEATED_OUTCOMES or self.states.get(card_id) == state:
            return
        if len(self.states) > STATES_LIMIT:
            self.states.clear()
        self.states[card_id] = state
        self.store.note_listing(card_id, state)

    def restore_unverified(self) -> None:
        for card_id, raw, attempt, due_at in self.store.unverified_posts():
            try:
                self.restore_one(card_id, raw, attempt, due_at)
            except Exception as e:
                log.warning("Мгновенный пост %s не восстановлен (%s) — убираю из перепроверки", card_id, e)
                self.store.drop_unverified(card_id)
        if self.unverified:
            log.info("Вернул на перепроверку мгновенных постов: %s", len(self.unverified))

    def restore_one(self, card_id: str, raw: str, attempt: int, due_at: float) -> None:
        data = json.loads(raw)
        card = Card(**{k: v for k, v in data["card"].items() if k in CARD_FIELDS})
        phone = detect_phone(card.title, card.snippet)
        if not phone:
            self.store.drop_unverified(card_id)
            return
        early = asyncio.get_running_loop().create_future()
        early.set_result((data["sent"], data["with_photos"]))
        self.unverified[card_id] = (card, data["region"], phone, data["market"], early, int(attempt),
                                    time.monotonic() + max(0.0, float(due_at) - time.time()))

    def keep_unverified(self, card_id: str) -> None:
        entry = self.unverified.get(card_id)
        if not entry or entry[4].cancelled() or entry[4].exception():
            return
        card, region, _, market, early, attempt, due = entry
        sent, with_photos = early.result()
        self.store.save_unverified(card_id, json.dumps({"card": asdict(card), "region": region, "market": market, "sent": sent,
                                                        "with_photos": with_photos}, ensure_ascii=False),
                                   attempt, time.time() + max(0.0, due - time.monotonic()))

    async def run(self):
        self.restore_unverified()
        await asyncio.sleep(3)
        ip = await direct_ip_info(self.avito.proxy)
        log.info("Авито видит IP: %s", ip)
        own = list(own_proxies())
        self.proxy_ips.update(zip(own, await asyncio.gather(*map(exit_ip, own))))
        if len(own) > 1:
            log.info("Свои прокси: %s", ", ".join(f"{mask(p)} ({self.proxy_ips[p] or '?'})" for p in own))
        now = datetime.now()
        if self.store.get_state(EVAL_DAY_KEY) is None and now.hour >= settings.avito_eval_hour:
            self.store.set_state(EVAL_DAY_KEY, now.date().isoformat())
        refresh = self.store.get_state("eval_refresh", "0")
        if refresh in ("1", "fill"):
            self.store.set_state("eval_refresh", "0")
            self.in_background(self.refresh_prices(force=refresh == "1"), "Полное обновление цен")
            log.info("Полное обновление цен калькулятора запущено в фоне")
        if ip.startswith("?"):
            log.warning("Страну IP узнать не удалось: %s", ip)
        elif not ip.startswith("RU"):
            await self.notify_admins(f"⚠️ Авито видит IP не из России: {ip}. Возможна блокировка. "
                                     "Проверьте, что VPN не работает в режиме TUN / exit node.")
        if self.feed and (self.drops is None or self.drops.done()):
            self.drops = self.in_background(PriceDrops(self, self.feed).run(), "Снижения цен")
        if self.probe and not self.probe.done:
            self.in_background(self.run_mobile(), "Мобильный опыт")
        while True:
            if self.store.get_state("paused") == "1":
                self.forget_lists()
                await self.end_browser_pause()
                await asyncio.sleep(30)
                continue
            if self.held():
                self.forget_lists()
                await asyncio.sleep(5)
                continue
            self.start_lanes()
            await self.check_accounts()
            try:
                if self.main.away:
                    await self.main_back()
                    continue
                await self.serve_rotation()
                if time.monotonic() >= self.next_deep:
                    self.next_deep = time.monotonic() + self.interval() * 60
                    await self.cycle(light=settings.fast_json)
                    self.status["last_error"] = None
                await self.wait_next()
            except Blocked as e:
                self.unblocking = True
                try:
                    await self.on_blocked(e)
                except Exception:
                    log.exception("Ошибка обработки блокировки")
                    await asyncio.sleep(60)
                finally:
                    self.unblocking = False
            except Exception as e:
                log.exception("Ошибка цикла")
                self.status["last_error"] = f"{datetime.now():%H:%M} {e!r}"[:300]
                await asyncio.sleep(ERROR_RETRY_SEC)

    def shown_lanes(self) -> list[Lane]:
        return [lane for lane in self.lanes if lane is self.main or lane.started]

    async def check_accounts(self) -> None:
        await asyncio.gather(*(self.check_account(lane) for lane in self.shown_lanes()))

    def lane_tag(self, lane: Lane) -> str:
        return f"линия {lane.n}: " if len(self.lanes) > 1 else ""

    @staticmethod
    def account_key(lane: Lane) -> str:
        return ACCOUNT_KEY if lane.n == 1 else f"{ACCOUNT_KEY}_{lane.n}"

    def no_login_text(self, lane: Lane) -> str:
        if len(self.lanes) < 2:
            return NO_LOGIN_TEXT
        text = LANE_NO_LOGIN_TEXT.format(n=lane.n, how=LANE_LOGIN_HOW.get(lane.n, f"/browser{lane.n} в личке с ботом"))
        if not lane.lost_lead:
            return text
        left = self.leaders()
        what = (f"города остаются у ведущей линии {left[0].n}" if left
                else "бот перешёл на деление городов поровну между линиями")
        return text + LEAD_LOST_TEXT.format(n=lane.n, what=what, cmd="/browser" if lane.n == 1 else f"/browser{lane.n}")

    def login_back_text(self, lane: Lane) -> str:
        return LOGIN_BACK_TEXT if len(self.lanes) < 2 else LANE_LOGIN_BACK_TEXT.format(n=lane.n)

    @staticmethod
    def cleared_note(avito) -> str:
        at = getattr(avito, "cleared_at", None)
        return "" if at is None else f"; куки сбрасывались {(time.monotonic() - at) / 60:.0f} мин назад"

    async def check_account(self, lane: Lane | None = None) -> None:
        lane = lane or self.main
        logged = await lane.avito.login_state()
        unknown = logged is None and (lane.account is not None or not lane.account_checked)
        lane.account, lane.account_checked = logged, True
        if lane is self.main:
            self.status["account"] = logged
        if logged is None:
            if unknown:
                log.info("Авито: %sвход в аккаунт пока не определён", self.lane_tag(lane))
            return
        if logged != lane.account_seen:
            was = lane in self.leaders()
            lane.account_seen = logged
            if logged:
                lane.lost_lead = False
            elif was:
                lane.lost_lead = True
                self.brake(lane)
            self.sync_gap(lane)
            log.info("Авито: %sвход в аккаунт — %s (%s)%s", self.lane_tag(lane), "есть" if logged else "нет",
                     getattr(lane.avito, "login_why", "") or "по куки", self.cleared_note(lane.avito))
            return
        key = self.account_key(lane)
        value, before = "1" if logged else "0", self.store.get_state(key)
        if value == before:
            return
        self.store.set_state(key, value)
        if not logged:
            await self.notify_admins(self.no_login_text(lane))
        elif before == "0":
            await self.notify_admins(self.login_back_text(lane))

    def remember_login(self, lane: Lane) -> None:
        if self.store.get_state(self.account_key(lane)) == "1":
            lane.account_seen = True
            log.info("Авито: %sвход в аккаунт был при прошлой проверке — считаю, что есть, пока страница не покажет иное",
                     self.lane_tag(lane))

    def held(self) -> bool:
        return time.monotonic() < self.held_until

    def in_background(self, job, name: str) -> asyncio.Task:
        task = asyncio.create_task(job, name=name)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        task.add_done_callback(report_crash)
        return task

    async def end_browser_pause(self) -> None:
        until = float(self.store.get_state(BROWSER_PAUSE_KEY) or 0)
        if not until or time.time() < until:
            return
        self.store.set_state(BROWSER_PAUSE_KEY, "")
        self.store.set_state("paused", "0")
        if self.remote:
            self.remote.close()
        log.info("Ссылка на браузер истекла без /resume — снимаю паузу")
        await self.notify_admins("▶️ Ссылка на браузер бота истекла, а /resume не пришёл — поиск снова запущен.")

    def recycle_tab(self):
        now = time.monotonic()
        if (now - self.recycled < RECYCLE_SEC or self.next_deep - now < RECYCLE_CLEAR_SEC
                or now < self.slowed_until()):
            return
        self.recycled = now
        self.in_background(self.avito.recycle(search_url(next(iter(REGIONS)))), "Обновление вкладки поиска")

    async def wait_next(self):
        if self.next_deep <= time.monotonic():
            self.next_deep = time.monotonic() + self.interval() * 60
        while (left := self.next_deep - time.monotonic()) > 0:
            if self.store.get_state("paused") == "1" or self.held():
                return
            fast = self.phase_delay(self.main, self.fast_delay())
            if not fast or left < fast:
                await asyncio.sleep(left)
                return
            await asyncio.sleep(fast)
            await self.serve_rotation()
            self.recycle_tab()
            if self.backing(self.main) and not self.has_cover(self.main):
                self.note_checked()
                continue
            if self.stand_by(self.main):
                continue
            pages = [1]
            if settings.second_page_sec and time.monotonic() >= self.second_page_at and not self.phase_hot():
                self.second_page_at = time.monotonic() + settings.second_page_sec
                pages = [1, 2]
            await self.cycle(pages=pages, light=True)
            if self.swap_refused(self.main):
                return

    def fast_base(self, lane: Lane | None = None) -> float:
        base = settings.fast_json_sec if settings.fast_json and settings.fast_json_sec else settings.fast_interval_sec
        calm = time.monotonic() - max((lane or self.main).last_block, self.started)
        if settings.fast_turbo_sec and calm >= settings.turbo_after_min * 60:
            base = min(base, settings.fast_turbo_sec)
        return base

    def slowed_until(self, lane: Lane | None = None) -> float:
        return (lane or self.main).last_block + settings.block_slowdown_min * 60

    def fast_delay(self, lane: Lane | None = None) -> float:
        lane = lane or self.main
        if not settings.fast_interval_sec:
            return 0
        if is_night() and settings.night_fast_sec:
            return settings.night_fast_sec
        if self.sync_gap(lane):
            return max(LEAD_PAUSE_SEC, min(LIST_BACKOFF_MAX_SEC, 2.0 * lane.list_failures))
        base = self.fast_base(lane)
        jitter = min(settings.fast_jitter_sec, base * 0.25)
        delay = random.uniform(base - jitter, base + jitter)
        if time.monotonic() < self.slowed_until(lane):
            delay *= settings.block_slowdown_factor
        return max(delay, min(LIST_BACKOFF_MAX_SEC, 2.0 * lane.list_failures))

    def rhythm(self) -> str:
        if not settings.fast_interval_sec:
            return f"полный проход раз в {settings.check_interval_min}–{settings.check_interval_max} мин"
        if is_night() and settings.night_fast_sec:
            fast = f"ночь: 1-я стр. раз в {settings.night_fast_sec} с"
        else:
            base = max(self.fast_base(), json_gap()[0]) if settings.fast_json else self.fast_base()
            how = "JSON" if settings.fast_json else "страница"
            fast = f"1-я стр. раз в ~{base:.0f} с ({how})"
            left = self.slowed_until() - time.monotonic()
            if left > 0:
                fast += f", после блока ×{settings.block_slowdown_factor:g} ещё {left / 60:.0f} мин"
        models = len(self.store.tracked())
        if settings.fast_json and settings.model_sweep > 0 and models:
            fast += f" + по 1 модели (круг ~{models / settings.model_sweep * self.fast_base() / 60:.0f} мин)"
        deep = max(0.0, self.next_deep - time.monotonic())
        return f"{fast}; полный проход 5 стр. раз в {settings.check_interval_min} мин (через {deep / 60:.0f} мин)"

    def interval(self) -> float:
        lo = settings.check_interval_min
        return random.uniform(lo, max(lo, settings.check_interval_max))

    async def on_blocked(self, e: Exception):
        self.status["blocks"] += 1
        self.note("block")
        self.status["last_block"] = datetime.now()
        self.status["block_reason"] = str(e)[:150]
        down = isinstance(e, ProxyDown)
        self.proxy_down = self.proxy_down + 1 if down else 0
        if down:
            self.note_lane(self.main, "drop")
        if not down:
            self.note_lane(self.main, "block")
            self.last_block = time.monotonic()
            self.brake(self.main)
        log.warning("%s (%s) через %s", "Сбой прокси" if down else "Блокировка Авито", e, mask(self.avito.proxy))
        if self.hand_over(self.main, down) or await self.switch_proxy(down):
            return
        if self.proxy_down > 1:
            pause = min(PROXY_DOWN_PAUSE[1], PROXY_DOWN_PAUSE[0] * 2 ** (self.proxy_down - 2))
            log.info("Прокси не отвечает %s раз подряд — пауза %s с и смена IP", self.proxy_down, pause)
            await asyncio.sleep(pause)
        link_lost = self.proxy_down == 1
        if await self.rotate_ip(link_lost):
            return
        if self._rotating():
            log.info("Смена IP не удалась, повтор через %s с", ROTATE_RETRY_SEC)
            await asyncio.sleep(ROTATE_RETRY_SEC)
            if await self.rotate_ip(link_lost):
                return
        empty = isinstance(e, EmptyResults) and not await self.avito.page_blocked()
        if not empty and await self._ask_admin() and await self.solve_by_admin():
            return
        if self._rotating():
            log.info("Смена IP не удалась, повтор через %s с", ROTATE_RETRY_SEC)
            await asyncio.sleep(ROTATE_RETRY_SEC)
            return
        proxy = await self.pool.next()
        if proxy:
            log.info("Переключаюсь на прокси %s", mask(proxy))
            self.status["proxy"] = mask(proxy)
            await self.avito.set_proxy(proxy)
            return
        mins = random.randint(settings.block_pause_min, max(settings.block_pause_min, settings.block_pause_max))
        self.status["pause_until"] = datetime.now().timestamp() + mins * 60
        log.warning("Все прокси заблокированы, пауза %s мин", mins)
        await self.notify_admins(f"⛔ Авито заблокировал все доступные IP ({e}).\n"
                                 f"Бот подождёт {mins} мин и попробует снова. "
                                 "Свои прокси можно добавить в PROXY_LIST (.env).")
        for _ in range(mins * 3):
            await asyncio.sleep(20)
            if self.helpers(self.main) or not empty and not settings.headless and not await self.avito.page_blocked():
                break
        self.status["pause_until"] = None
        self.status["proxy"] = None
        self.pool.reset()
        await self.avito.set_proxy(self.pool.current)

    async def rotate_ip(self, link_lost: bool = False) -> bool:
        if self.store.get_state("paused") == "1":
            log.info("Поиск на паузе — IP и куки не трогаю")
            return True
        proxy = self.avito.proxy
        if not self.rotates(proxy):
            return False
        now = time.monotonic()
        self.rotations = [t for t in self.rotations if now - t < 600] + [now]
        if own_proxies()[proxy]:
            rotated = link_lost or await self._rotate_by_link(proxy)
            if rotated:
                await self._reconnect()
        else:
            rotated = await self._wait_rotation(proxy, link_lost)
        if rotated and not link_lost:
            await self._new_session()
        return rotated

    async def _new_session(self):
        try:
            await self.avito.new_session()
        except Exception as e:
            log.warning("Не удалось сбросить сессию Авито: %s", e)

    @staticmethod
    def rotates(proxy: str | None) -> bool:
        own = own_proxies()
        if not proxy or proxy not in own:
            return False
        return bool(own[proxy]) or proxy == settings.proxy_url and settings.proxy_rotate_every > 0

    def _rotating(self) -> bool:
        return self.rotates(self.avito.proxy)

    def spare(self, proxy: str | None) -> str | None:
        own = own_proxies()
        if not proxy or proxy not in own or len(self.lanes) > 1:
            return None
        now = time.monotonic()
        return next((p for p in own if p != proxy and self.ready_at.get(p, 0.0) <= now), None)

    async def switch_proxy(self, down: bool) -> bool:
        old = self.avito.proxy
        new = self.spare(old)
        if not new or self.store.get_state("paused") == "1":
            return False
        log.info("Прокси %s %s — сразу перехожу на %s", mask(old), "не отвечает" if down else "заблокирован", mask(new))
        self.retire(old, down)
        await self.avito.set_proxy(new)
        if not down:
            await self._new_session()
        return True

    def retire(self, proxy: str, down: bool, rest: float | None = None) -> None:
        now = time.monotonic()
        floor = now + (OWN_DOWN_SEC if rest is None else rest) if down else 0.0
        retry = 0.0 if down and rest is not None else OWN_RETRY_SEC
        if not own_proxies()[proxy]:
            wait = settings.proxy_rotate_every if self.rotates(proxy) else retry
            self.ready_at[proxy] = max(floor, now + wait)
            return
        self.ready_at[proxy] = max(floor, now + ROTATE_TIMEOUT_SEC + settings.proxy_rotate_wait)
        job = self.renewing.get(proxy)
        if job and not job.done():
            job.cancel()
        self.renewing[proxy] = self.in_background(self.renew(proxy, floor, retry), f"Смена IP прокси {mask(proxy)}")

    async def renew(self, proxy: str, floor: float, retry: float = OWN_RETRY_SEC) -> None:
        for attempt in range(OWN_TRIES):
            if attempt:
                await asyncio.sleep(OWN_RETRY_SEC)
                if self.in_use(proxy):
                    return
                self.ready_at[proxy] = max(floor, time.monotonic() + ROTATE_TIMEOUT_SEC + settings.proxy_rotate_wait)
            if await self._call_link(proxy):
                self.ready_at[proxy] = max(floor, time.monotonic() + settings.proxy_rotate_wait)
                return
            self.ready_at[proxy] = max(floor, time.monotonic() + retry)
            if retry:
                log.warning("Прокси %s без новой IP — не беру его %s мин", mask(proxy), OWN_RETRY_SEC // 60)
            else:
                log.warning("Прокси %s без новой IP — линия вернётся на прежнюю IP", mask(proxy))

    def in_use(self, proxy: str) -> bool:
        return any(lane.proxy == proxy and not lane.away for lane in self.lanes)

    @staticmethod
    def parallel() -> bool:
        return settings.parallel_scan and bool(settings.fast_interval_sec) and len(own_proxies()) > 1

    @staticmethod
    def lane_browser(proxy: str) -> Avito:
        return Avito(proxy, LANE_PROFILE)

    def start_lanes(self) -> None:
        if not self.parallel():
            return
        if len(self.lanes) < 2:
            proxy = list(own_proxies())[1]
            self.lanes.append(Lane(2, self.lane_browser(proxy)))
            self.remember_login(self.lanes[-1])
            log.info("Параллельный поиск: линия 1 — %s, линия 2 — %s", mask(self.avito.proxy), mask(proxy))
        for lane in self.lanes[1:]:
            if lane.task is None or lane.task.done():
                lane.task = self.in_background(self.keep_lane(lane), f"Линия {lane.n}")

    def relief(self, lane: Lane) -> Lane | None:
        return next((other for other in self.lanes if other is not lane and self.healthy(other) and not other.fresh
                     and not json_paused(other.avito) and not off_site(other.avito)), None)

    def stand_by(self, lane: Lane) -> bool:
        return json_paused(lane.avito) and self.relief(lane) is not None

    @staticmethod
    def cover_at_once(lane: Lane, other: Lane, own: list[str]) -> bool:
        if settings.separate_accounts:
            return True
        return bool(own) and not (lane.account_seen is True and other.account_seen is True)

    @staticmethod
    def release(lane: Lane, region: str) -> None:
        lane.tried.pop(region, None)

    async def json_stuck(self, lane: Lane, rname: str, failures: int) -> bool:
        other = self.relief(lane)
        if not other or not settings.slow_page_probe:
            return False
        proxy = getattr(lane.avito, "proxy", None)
        if proxy and not await proxy_alive(proxy, settings.slow_page_probe_sec):
            raise ProxyDown(f"прокси не отвечает: {failures} сбоя JSON подряд, проба не прошла")
        log.info("%s%s стр.1 — %s сбоя JSON подряд, прокси отвечает — город берёт линия %s, страницу не загружаю",
                 self.lane_tag(lane).capitalize(), rname, failures, other.n)
        return True

    def healthy(self, lane: Lane) -> bool:
        if lane.away or lane.broken:
            return False
        return not self.unblocking if lane is self.main else lane.started

    def leaders(self) -> list[Lane]:
        if not settings.lead_lane or len(self.lanes) < 2:
            return []
        found = [lane for lane in self.lanes if lane.account_seen is True and self.healthy(lane)]
        if not settings.lead_single or not found:
            return found
        if preferred := next((lane for lane in found if lane.n == settings.lead_prefer), None):
            self.lead_pick = preferred.n
            return [preferred]
        keep = next((lane for lane in found if lane.n == self.lead_pick), None)
        if keep is not None and len(found) > 1:
            keep = self.lead_swap(keep, found)
        if keep is None:
            keep = min(found, key=self.lead_rank)
            self.lead_pick = keep.n
        return [keep]

    def lead_swap(self, keep: Lane, found: list[Lane]) -> Lane:
        now = time.monotonic()
        if now - self.lead_checked < LEAD_CHECK_SEC or now - self.lead_swapped < LEAD_SWAP_SEC:
            return keep
        self.lead_checked = now
        share, answers = self.refusal_share(keep)
        if answers < LEAD_MIN_ANSWERS or share < LEAD_BAD_SHARE:
            return keep
        if not LEAD_RESET_GRACE_SEC <= now - keep.reset_at <= REFUSED_RESET_GAP_SEC:
            return keep
        better = [lane for lane in found if lane is not keep and self.refusal_share(lane)[0] < LEAD_GOOD_SHARE]
        if not better:
            return keep
        log.info("Линия %s: отказов JSON за 5 мин %.0f%% (%s ответов) и после сброса кук — ведущей становится линия %s",
                 keep.n, share * 100, answers, better[0].n)
        self.lead_pick, self.lead_swapped = better[0].n, now
        return better[0]

    @staticmethod
    def refusal_share(lane: Lane, seconds: float = PACE_WINDOW_SEC) -> tuple[float, int]:
        now = time.monotonic()
        seen = [status for at, _, status in getattr(lane.avito, "json_times", ())
                if now - at <= seconds and status in (200, 403, 429)]
        return (sum(status != 200 for status in seen) / len(seen) if seen else 0.0), len(seen)

    @classmethod
    def lead_rank(cls, lane: Lane) -> tuple[float, float, int]:
        now = time.monotonic()
        ok = [took for at, took, status in getattr(lane.avito, "json_times", ()) if now - at <= 600 and status == 200]
        return (round(cls.refusal_share(lane)[0], 1), statistics.median(ok) if ok else 99.0, -lane.n)

    @staticmethod
    def shared(leaders: list[Lane]) -> bool:
        return settings.account_gap_sec > 0 and len(leaders) > 1

    def calm(self, lane: Lane) -> bool:
        if settings.partner_calm_min <= 0 or not self.healthy(lane) or lane.probing or lane.downs:
            return False
        return time.monotonic() - max(lane.last_block, self.started) >= settings.partner_calm_min * 60

    def partners(self, leaders: list[Lane]) -> list[Lane]:
        if not leaders:
            return []
        return [lane for lane in self.lanes if lane not in leaders and self.calm(lane)
                and not (settings.lead_single and lane.account_seen is True)]

    def backing(self, lane: Lane) -> bool:
        leaders = self.leaders()
        return bool(leaders) and lane not in leaders and lane not in self.partners(leaders)

    def brake(self, lane: Lane) -> None:
        lane.brake_until = time.monotonic() + settings.lead_brake_min * 60
        self.sync_gap(lane)

    def refresh_refused(self) -> None:
        if not settings.refused_reset:
            return
        now = time.monotonic()
        for lane in self.lanes:
            if lane.away or lane.broken or not getattr(lane.avito, "new_session", None):
                continue
            share, answers = self.refusal_share(lane)
            if answers < REFUSED_RESET_ANSWERS or share < REFUSED_RESET_SHARE or now - lane.reset_at < REFUSED_RESET_GAP_SEC:
                continue
            lane.reset_at = now
            log.info("Линия %s: отказов JSON за 5 мин %.0f%% (%s ответов) — сбрасываю куки, кроме входа (новая сессия)",
                     lane.n, share * 100, answers)
            self.in_background(self.renew_session(lane), f"Новая сессия линии {lane.n}")

    async def renew_session(self, lane: Lane) -> None:
        try:
            await lane.avito.new_session()
        except Exception as e:
            log.warning("Линия %s: куки не сброшены: %s", lane.n, e)

    def tune_pace(self) -> None:
        now = time.monotonic()
        if not settings.pace_adapt or now - self.pace_tuned < PACE_STEP_SEC:
            return
        self.pace_tuned = now
        self.refresh_refused()
        pool = self.leaders() or self.lanes
        seen = [status for lane in pool for at, _, status in getattr(lane.avito, "json_times", ())
                if now - at <= PACE_WINDOW_SEC and status in (200, 403, 429)]
        if len(seen) < PACE_MIN_SAMPLES:
            return
        refused = sum(status != 200 for status in seen)
        share = refused / len(seen)
        factor = self.pace_factor
        if share > PACE_HIGH:
            factor = min(PACE_MAX, factor * PACE_UP)
        elif share < PACE_LOW:
            factor = max(1.0, factor / PACE_DOWN)
        if abs(factor - self.pace_factor) > 1e-9:
            self.pace_factor = factor
            log.info("Темп аккаунта: отказов JSON за 5 мин %.0f%% (%s из %s) — шаг ведущей %.1f с",
                     share * 100, refused, len(seen), settings.lead_gap_sec * factor)

    def sync_gap(self, lane: Lane) -> float | None:
        self.tune_pace()
        gap = None
        leaders = self.leaders()
        if settings.lead_gap_sec > 0 and time.monotonic() >= lane.brake_until and lane in leaders:
            gap = settings.lead_gap_sec * self.pace_factor
        self.pace.gap = settings.account_gap_sec * self.pace_factor
        if lane.avito is not None:
            lane.avito.lead_gap = gap
            lane.avito.pace = self.pace if lane in leaders and self.shared(leaders) else None
        return gap

    def note_role(self, lane: Lane, leaders: list[Lane], partners: list[Lane] = ()) -> None:
        role = ("lead" if lane in leaders else "partner" if lane in partners else "backup") if leaders else ""
        if role == lane.role:
            return
        lane.role = role
        what = {"lead": "ведущая (вход в аккаунт есть), берёт все города",
                "partner": f"напарница: без входа, но {settings.partner_calm_min:g} мин без блоков — делит города с ведущей",
                "backup": f"запасная, опрашивает только города без списка дольше {settings.cover_sec:g} с",
                "": "ведущей линии нет, города делятся поровну"}[role]
        log.info("Линия %s: %s", lane.n, what)
        self.sync_gap(lane)

    def pages_ready(self) -> bool:
        if not settings.lead_lane:
            return True
        lane = self.main
        if lane.away or lane.broken or self.unblocking:
            return False
        return time.monotonic() - lane.last_block >= PAGE_CALM_SEC

    def count_list(self, lane: Lane) -> None:
        now = time.monotonic()
        lane.lists.append(now)
        while lane.lists and now - lane.lists[0] > LISTS_KEEP_SEC:
            lane.lists.popleft()

    def lists_count(self, lane: Lane, seconds: float = 300) -> int:
        now = time.monotonic()
        return sum(1 for at in lane.lists if now - at <= seconds)

    def lead_note(self) -> str:
        if len(self.lanes) < 2:
            return ""
        leaders = self.leaders()
        who = ("ведущая: линия " + ", ".join(str(lane.n) for lane in leaders)) if leaders else "ведущей нет, города поровну"
        if self.shared(leaders):
            who += f" (общий шаг аккаунта {settings.account_gap_sec * self.pace_factor:g} с)"
        if self.pace_factor > 1.0:
            who += f" (темп снижен ×{self.pace_factor:.2f} из-за отказов)"
        counts = ", ".join(f"линия {lane.n} — {self.lists_count(lane)}" for lane in self.shown_lanes())
        troubles = ", ".join(f"линия {lane.n} — {self.lane_count(lane, 'refused')}/{self.lane_count(lane, 'block')}"
                             for lane in self.shown_lanes())
        return f"{who}, запросов списка: {counts}; отказов JSON / блоков: {troubles}; "

    def helpers(self, lane: Lane) -> list[Lane]:
        return [other for other in self.lanes if other is not lane and self.healthy(other)]

    def mobile_busy(self, lane: Lane) -> bool:
        return (self.probe is not None and lane.n == MOBILE_LANE and self.probe.interval < MOBILE_SHARE_SEC
                and self.probe.active(time.monotonic()))

    async def run_mobile(self) -> None:
        probe = self.probe
        while not probe.done:
            if probe.expired(time.monotonic()):
                probe.finish()
                break
            lane = next((other for other in self.lanes if other.n == MOBILE_LANE), None)
            if lane and lane.avito and self.healthy(lane) and self.store.get_state("paused") != "1" and not self.held():
                location = await self.city_id(CITY)
                if location:
                    probe.note_poll(await lane.avito.mobile(mobile_path(location)), time.time(), time.monotonic())
            await asyncio.sleep(probe.wait(time.monotonic()))

    def lane_cities(self, lane: Lane) -> list[str]:
        cities = self.scan_cities()
        if len(self.lanes) < 2:
            return cities
        up = [other for other in self.lanes if self.healthy(other)]
        leaders = self.leaders()
        partners = self.partners(leaders)
        pool = leaders + partners or up
        if (free := [other for other in pool if not self.mobile_busy(other)]) and len(free) < len(pool):
            pool = free
        sure = [other for other in pool if not other.probing] or pool or [self.main]
        team = pool if lane.probing and lane in pool else sure
        self.note_role(lane, leaders, partners)
        if self.shared(leaders):
            mine = cities if lane in leaders else []
        else:
            mine = [] if lane not in team else cities if len(cities) < len(team) else cities[team.index(lane)::len(team)]
        if mine != lane.cities:
            log.info("Линия %s: %s", lane.n, ", ".join(CITIES[key] for key in mine) if mine else "без городов")
            lane.cities = mine
        return mine

    def leave(self, lane: Lane, down: bool) -> None:
        lane.away, lane.down = True, down
        lane.downs = lane.downs + 1 if down else 0
        self.retire(lane.proxy, down, min(LANE_DOWN_MAX_SEC, LANE_DOWN_SEC * 2 ** max(0, lane.downs - 1)))

    def swap_refused(self, lane: Lane) -> bool:
        if not settings.refused_ip or lane.away or lane.account_seen is True or not own_proxies().get(lane.proxy):
            return False
        now = time.monotonic()
        if now - max(lane.ip_at, lane.last_block, self.started) < REFUSED_IP_GAP_SEC:
            return False
        share, answers = self.refusal_share(lane)
        if answers < REFUSED_IP_ANSWERS or share < REFUSED_IP_SHARE:
            return False
        log.info("Линия %s: отказов JSON за 5 мин %.0f%% (%s ответов), входа нет — меняю IP", lane.n, share * 100, answers)
        if not self.hand_over(lane, False):
            return False
        lane.ip_at = now
        return True

    def hand_over(self, lane: Lane, down: bool) -> bool:
        others = self.helpers(lane)
        if not others or lane.proxy not in own_proxies() or self.store.get_state("paused") == "1":
            return False
        self.leave(lane, down)
        log.info("Линия %s: пока прокси меняет IP, её города у линии %s", lane.n, others[0].n)
        return True

    def lane_blocked(self, lane: Lane, e: Exception) -> None:
        down = isinstance(e, ProxyDown)
        if down:
            self.note_lane(lane, "drop")
        self.status["blocks"] += 1
        self.note("block")
        self.status["last_block"] = datetime.now()
        self.status["block_reason"] = str(e)[:150]
        if not down:
            self.note_lane(lane, "block")
            lane.last_block = time.monotonic()
            self.brake(lane)
        log.warning("Линия %s: %s (%s) через %s — меняю IP в фоне, её города у других линий",
                    lane.n, "сбой прокси" if down else "блокировка Авито", e, mask(lane.proxy))
        self.leave(lane, down)

    async def rejoin(self, lane: Lane) -> None:
        early = self.ready_at.get(lane.proxy, 0.0) > time.monotonic()
        job = self.renewing.get(lane.proxy)
        if early and job and not job.done():
            job.cancel()
        lane.away, lane.probing, lane.refusals = False, True, 0
        log.info("Линия %s: прокси %s %s", lane.n, mask(lane.proxy),
                 "ещё без новой IP, но других рабочих линий нет — забираю свои города" if early
                 else "снова готов — свои города заберу после первого списка")
        try:
            await lane.avito.restart()
            if not lane.down:
                await lane.avito.new_session()
        except Exception as e:
            log.warning("Линия %s: браузер не перезапустился после смены IP: %s", lane.n, e)
        lane.fresh = lane is not self.main

    async def main_back(self) -> None:
        lane = self.main
        while lane.away and self.store.get_state("paused") != "1" and not self.held():
            if self.ready_at.get(lane.proxy, 0.0) <= time.monotonic() or not self.helpers(lane):
                await self.rejoin(lane)
                return
            await asyncio.sleep(LANE_IDLE_SEC)

    def lane_due(self, lane: Lane) -> float:
        main = self.main
        if main.polled > lane.polled and set(self.lane_cities(main)) & set(self.lane_cities(lane)):
            return self.phase_due(lane, main.polled + lane.delay / 2)
        return self.phase_due(lane, lane.polled + lane.delay)

    async def lane_pause(self, lane: Lane) -> None:
        while (left := self.lane_due(lane) - time.monotonic()) > 0:
            await asyncio.sleep(min(left, LANE_STEP_SEC))

    def recycle_lane(self, lane: Lane) -> None:
        now = time.monotonic()
        if now - lane.recycled < RECYCLE_SEC or now < self.slowed_until(lane) or not lane.cities:
            return
        lane.recycled = now
        self.in_background(lane.avito.recycle(search_url(lane.cities[0])), f"Обновление вкладки линии {lane.n}")

    async def run_lane(self, lane: Lane) -> None:
        while True:
            if self.store.get_state("paused") == "1" or self.held():
                await asyncio.sleep(LANE_IDLE_SEC)
                continue
            if not lane.started:
                await asyncio.wait_for(lane.avito.start(), START_TIMEOUT)
                lane.started = lane.fresh = True
                lane.recycled = time.monotonic()
                log.info("Линия %s: браузер запущен, прокси %s", lane.n, mask(lane.proxy))
            if lane.away:
                if self.ready_at.get(lane.proxy, 0.0) > time.monotonic():
                    await asyncio.sleep(LANE_IDLE_SEC)
                    continue
                await self.rejoin(lane)
            if not self.lane_cities(lane) and not (self.backing(lane) and self.has_cover(lane)):
                await asyncio.sleep(LANE_IDLE_SEC)
                continue
            if self.stand_by(lane):
                await asyncio.sleep(LANE_IDLE_SEC)
                continue
            await self.lane_pause(lane)
            try:
                await self.cycle(pages=[1], light=True, lane=lane)
            except Blocked as e:
                self.lane_blocked(lane, e)
            else:
                if lane.crashes:
                    log.info("Линия %s снова работает", lane.n)
                    lane.crashes = 0
                self.recycle_lane(lane)
                self.swap_refused(lane)
            lane.delay = self.fast_delay(lane)

    async def keep_lane(self, lane: Lane) -> None:
        while True:
            try:
                await self.run_lane(lane)
            except Exception as e:
                lane.crashes += 1
                lane.broken = True
                pause = min(LANE_RESTART_SEC[1], LANE_RESTART_SEC[0] * 2 ** (lane.crashes - 1))
                if lane.crashes == 1:
                    log.error("Линия %s остановилась (%r) — её города у линии 1, перезапуск через %s с", lane.n, e, pause,
                              exc_info=e)
                await self.stop_lane(lane)
                await asyncio.sleep(pause)
                lane.broken = False

    @staticmethod
    async def stop_lane(lane: Lane) -> None:
        lane.started = False
        with suppress(Exception):
            await lane.avito.close()

    async def close_lanes(self) -> None:
        for lane in self.lanes[1:]:
            await self.stop_lane(lane)

    def lane_state(self, lane: Lane) -> str:
        if lane.broken:
            return "сбой, перезапуск"
        if lane.away:
            left = self.ready_at.get(lane.proxy, 0.0) - time.monotonic()
            return (("прокси не отвечает" if lane.down else "блок") + ", меняет IP"
                    + (f" (ещё ~{left:.0f} с)" if left > 0 else ""))
        if lane is self.main and self.unblocking:
            return "блок, разбирается"
        if lane.probing:
            return "проверяет связь после смены IP"
        if lane is not self.main and not lane.started:
            return "запускается"
        if lane in self.leaders():
            left = lane.brake_until - time.monotonic()
            return "ведущая (вход)" + (f", прежний темп ещё ~{left / 60:.0f} мин" if left > 0 else "")
        if lane in self.partners(self.leaders()):
            return "напарница (без входа, без блоков)"
        return "запасная" if self.backing(lane) else "работает"

    def lanes_view(self) -> list[dict]:
        return [{"n": lane.n, "proxy": mask(lane.proxy), "cities": [CITIES[key] for key in self.lane_cities(lane)],
                 "checked": lane.checked, "state": self.lane_state(lane)} for lane in self.lanes]

    def _captcha_muted(self) -> bool:
        return time.time() < float(self.store.get_state("captcha_muted_until", "0"))

    async def _ask_admin(self) -> bool:
        if not settings.captcha_relay or self._captcha_muted():
            return False
        return not self._rotating() or await self._captcha_shown()

    async def _captcha_shown(self) -> bool:
        try:
            return await self.avito.captcha_kind() is not None
        except Exception:
            return False

    async def _reconnect(self):
        try:
            await self.avito.restart()
        except Exception as e:
            log.warning("Не удалось перезапустить браузер после смены IP: %s", e)

    async def _rotate_by_link(self, proxy: str) -> bool:
        if not await self._call_link(proxy):
            return False
        await asyncio.sleep(settings.proxy_rotate_wait)
        return True

    async def _call_link(self, proxy: str) -> bool:
        link = own_proxies().get(proxy, "")
        try:
            async with httpx.AsyncClient(timeout=ROTATE_TIMEOUT_SEC, trust_env=False) as c:
                r = await c.get(link)
        except Exception as err:
            log.warning("Смена IP прокси %s не удалась: %s", mask(proxy),
                        str(err).replace(link, mask(link)) or type(err).__name__)
            return False
        try:
            data = r.json()
        except ValueError:
            data = None
        status = data.get("status") if isinstance(data, dict) else None
        if r.status_code != 200 or status not in (None, "ok"):
            log.warning("Смена IP прокси %s не удалась: HTTP %s, статус %s", mask(proxy), r.status_code, status_word(status))
            return False
        log.info("Смена IP прокси %s: HTTP %s", mask(proxy), r.status_code)
        return True

    async def _wait_rotation(self, proxy: str, link_lost: bool) -> bool:
        old, known = await exit_ip(proxy), self.proxy_ips.get(proxy)
        if link_lost and old and known and old != known:
            log.info("IP мобильного прокси уже сменился: %s → %s", known, old)
            self.proxy_ips[proxy] = old
            return True
        log.info("Жду смену IP мобильного прокси (раз в %s с), сейчас %s", settings.proxy_rotate_every, old or "?")
        deadline = time.monotonic() + settings.proxy_rotate_every + 30
        while time.monotonic() < deadline:
            await asyncio.sleep(10)
            new = await exit_ip(proxy)
            if new and new != old:
                log.info("IP мобильного прокси сменился: %s → %s", old or "?", new)
                self.proxy_ips[proxy] = new
                return True
        log.warning("IP мобильного прокси не сменился за %s с", settings.proxy_rotate_every + 30)
        return False

    async def solve_by_admin(self) -> bool:
        try:
            kind = await self.avito.captcha_kind()
        except Exception as e:
            log.warning("Не удалось определить капчу: %s", e)
            kind = None
        link = self.remote.open() if self.remote else []
        if not link and kind != "text":
            return False
        self.status["captcha_wait"] = True
        self.status["captcha_since"] = datetime.now()
        await self.avito.show_media(True)
        log.info("Жду решения капчи админом (до %s мин), тип: %s", settings.captcha_wait_min, kind or "страница")
        admins = self.store.admin_ids(settings.admin_ids)
        owners = {uid for uid in admins if uid in settings.admin_ids and not features.closed_command(uid, "browser")}
        try:
            image = await self.avito.captcha_image() if kind == "text" else await self.avito.page_screenshot()
            await self.captcha.ask(image, admins, kind, link, owners, with_new=kind == "text")
            deadline = time.monotonic() + settings.captcha_wait_min * 60
            while time.monotonic() < deadline:
                text = await self.captcha.wait(3 / 60)
                if text == NEW_IMAGE:
                    await self.avito.refresh_captcha()
                    await self.captcha.ask(await self.avito.captcha_image(), admins, kind, link, owners)
                elif text:
                    if await self.avito.submit_captcha(text):
                        log.info("Капча принята")
                        await self.captcha.notify(admins, "✅ Капча принята, продолжаю мониторинг.")
                        return True
                    await self.captcha.ask(await self.avito.captcha_image(), admins, kind, link, owners, note="❌ Не подошло.\n")
                elif not await self.avito.page_blocked():
                    log.info("Капча решена, доступ к Авито восстановлен")
                    await self.captcha.notify(admins, "✅ Капча решена, продолжаю мониторинг.")
                    return True
            self.store.set_state("captcha_muted_until", time.time() + settings.captcha_cooldown_min * 60)
            log.info("Капчу не решили за %s мин — следующая не раньше чем через %s мин, жду новые IP",
                     settings.captcha_wait_min, settings.captcha_cooldown_min)
            await self.captcha.notify(admins, f"⌛ Капчу не решили — продолжаю менять IP, "
                                              f"новую капчу пришлю не раньше чем через {settings.captcha_cooldown_min} мин.")
            return False
        except Exception as e:
            log.warning("Ошибка при решении капчи админом: %s", e)
            self.store.set_state("captcha_muted_until", time.time() + settings.captcha_cooldown_min * 60)
            return False
        finally:
            self.status["captcha_wait"] = False
            await self.avito.show_media(False)
            self.captcha.close()
            if self.remote:
                self.remote.close()

    async def cycle(self, pages: list[int] | None = None, light: bool = False, lane: Lane | None = None):
        bootstrap = self.store.get_state("bootstrapped") != "1" and pages is None
        quick = pages is not None
        if pages is None:
            pages = range(1, max(1, settings.bootstrap_pages if bootstrap else 1 + settings.deep_pages) + 1)
        max_age = settings.max_age_hours
        reasons: Counter[str] = Counter()
        marks: Counter[str] = Counter()
        outcome: Counter[str] = Counter()
        seen: set[str] = set()
        try:
            for region, rname in self.search_cities(light, lane, deep=not quick):
                sources = [(p, None) for p in pages] + [(1, m) for m in self.sweep_models(region, light and not lane)]
                for p, model in sources:
                    if model:
                        cards = await self.model_cards(region, rname, model, quick)
                    elif lane:
                        cards = await self.lane_cards(lane, region, rname)
                    else:
                        cards = await self.page_cards(region, rname, p, light, quick)
                    if cards:
                        self.status["cities"][region] = datetime.now()
                        current = lane or self.main
                        current.downs, current.probing = 0, False
                        if p == 1 and not model:
                            self.note_list(region, current)
                            if self.probe and not self.probe.done:
                                self.probe.observe("web", [(c.id, c.published) for c in cards], time.time())
                    if not cards and not model:
                        break
                    fresh_on_page = 0
                    candidates = []
                    for card in cards:
                        fresh = self.fresh_enough(card, p, max_age)
                        fresh_on_page += fresh
                        if (city := city_of(card.url)) not in CITIES:
                            continue
                        reasons[self.record(card, CITIES[city], fresh)] += 1
                        marks[card.avito_mark or "нет"] += 1
                        if fresh and card.id not in seen:
                            seen.add(card.id)
                            candidates.append(card)
                    candidates.sort(key=freshness)
                    deferred = []
                    for card in candidates:
                        city = city_of(card.url)
                        result = await self.consider(card, CITIES[city], deferred, group=city == CITY)
                        outcome[result] += 1
                        self.mark(card.id, result)
                    self.check_deferred(deferred)
                    if not fresh_on_page and not bootstrap and not model:
                        break
        finally:
            level = logging.DEBUG if quick else logging.INFO
            log.log(level, "Метки Авито за цикл: %s", ", ".join(f"{k} {v}" for k, v in marks.most_common()))
            log.log(level, "Рынок за цикл: %s", ", ".join(f"{k} {v}" for k, v in reasons.most_common(10)))
            if outcome or not quick:
                log.info("Кандидаты за цикл: %s", ", ".join(f"{k} {v}" for k, v in outcome.most_common()) or "нет")
        if not lane:
            self.proxy_down = 0
        if self.feed:
            try:
                self.feed.recheck()
            except Exception:
                log.exception("Ошибка перепроверки рассылки")
        self.recheck()
        if bootstrap:
            self.store.set_state("bootstrapped", "1")
        now = datetime.now()
        if settings.avito_eval and self.eval_due(now):
            self.eval_task = self.in_background(self.daily_eval(now), "Ежедневное обновление цен")
        self.end_eval(now)
        self.note_checked(lane)
        self.note("check")

    def note_checked(self, lane: "Lane | None" = None) -> None:
        now, current = datetime.now(), lane or self.main
        current.checked = now
        if current is self.main or self.main.away:
            self.status["last_check"] = now

    def sweep_models(self, region: str, light: bool) -> list[str]:
        if not (light and settings.fast_json and settings.model_sweep > 0):
            return []
        if time.monotonic() < self.sweep_paused_until:
            return []
        models = [m for m in self.store.tracked() if m in MODEL_IDS]
        if not models:
            return []
        picked = [models[(self.sweep + i) % len(models)] for i in range(min(settings.model_sweep, len(models)))]
        self.sweep = (self.sweep + len(picked)) % len(models)
        return picked

    async def location_id(self) -> int | None:
        if self.location is None and time.monotonic() >= self.location_retry_at:
            try:
                self.location = await self.evaluation.location_id()
                log.info("ID города %s на Авито: %s", settings.avito_eval_city, self.location)
            except Exception as e:
                self.location_retry_at = time.monotonic() + LOCATION_RETRY_SEC
                log.warning("Не удалось узнать ID города %s (%s) — пока обычные страницы, повтор через %s мин",
                            settings.avito_eval_city, e, LOCATION_RETRY_SEC // 60)
        return self.location

    def searched_cities(self) -> set[str]:
        if not self.feed:
            return set()
        return {city for _, f, _ in self.feed.recipients() for search in searches_of(f) for city in search.cities}

    def scan_cities(self) -> list[str]:
        now = time.monotonic()
        if now - self.scanned_at < SCAN_CITIES_SEC:
            return self.scanned
        self.scanned_at = now
        try:
            wanted = {CITY} | self.searched_cities()
        except Exception:
            log.exception("Не удалось узнать города поисков — ищу по прежним: %s", ", ".join(CITIES[c] for c in self.scanned))
            return self.scanned
        cities = [key for key in CITIES if key in wanted]
        for key in cities:
            if key not in self.scanned:
                log.info("Поиск по городу %s: начинаю — есть активные поиски", CITIES[key])
        for key in self.scanned:
            if key not in cities:
                log.info("Поиск по городу %s: останавливаю — активных поисков нет", CITIES[key])
        self.scanned = cities
        return cities

    def search_cities(self, light: bool, lane: Lane | None = None, deep: bool = False) -> list[tuple[str, str]]:
        lane = lane or self.main
        keys = self.scan_cities() if deep or not light else self.lane_cities(lane)
        cities = [(key, CITIES[key]) for key in keys]
        if not light or not (cities or not deep and self.backing(lane)):
            return cities
        lane.turn += 1
        if deep or settings.cover_sec <= 0:
            return [cities[(lane.turn - 1) % len(cities)]] if cities else []
        try:
            key = self.next_city(lane, keys)
        except Exception:
            log.exception("Выбор города по давности списка не сработал — беру по очереди")
            return [cities[(lane.turn - 1) % len(cities)]] if cities else []
        return [(key, CITIES[key])] if key else []

    def has_cover(self, lane: Lane) -> bool:
        if settings.cover_sec <= 0:
            return False
        try:
            return bool(self.cover_pool(lane, []))
        except Exception:
            log.exception("Поиск брошенных городов не сработал")
            return False

    def cover_pool(self, lane: Lane, own: list[str]) -> list[str]:
        now = time.monotonic()
        pool = list(own)
        scan = self.scan_cities()
        for key in set(self.listed) - set(scan):
            del self.listed[key]
            self.list_gap.pop(key, None)
        for key in scan:
            at = self.listed.setdefault(key, (now, 0))[0]
            if key in own:
                continue
            idle = any(key in other.cities and self.stand_by(other) and self.cover_at_once(lane, other, own)
                       for other in self.lanes if other is not lane)
            if not idle and now - max(at, lane.tried.get(key, NEVER)[0]) <= settings.cover_sec:
                continue
            if idle or all(now - other.tried.get(key, NEVER)[0] > COVER_GRACE_SEC for other in self.lanes if other is not lane):
                pool.append(key)
        return pool

    def next_city(self, lane: Lane, own: list[str]) -> str:
        pool = self.cover_pool(lane, own)
        if not pool:
            return ""
        now = time.monotonic()
        key = min(pool, key=lambda k: (max(self.listed.get(k, NEVER)[0], *(other.tried.get(k, NEVER)[0] for other in self.lanes)),
                                       lane.tried.get(k, NEVER)[1]))
        if key not in own and key not in lane.cover:
            lane.cover.add(key)
            self.note("cover")
            log.debug("Линия %s: подхватила %s — список не обновлялся %.0f с", lane.n, CITIES[key],
                      now - self.listed[key][0])
        lane.tried[key] = (now, lane.turn)
        return key

    def note_list(self, region: str, lane: Lane) -> None:
        now = time.monotonic()
        if region in self.listed:
            self.list_gap[region] = now - self.listed[region][0]
            self.gaps[region] = max(self.gaps.get(region, 0.0), self.list_gap[region])
        self.listed[region] = (now, lane.n)
        self.list_variant[region] = lane.variant
        for other in self.lanes:
            if other is not lane:
                other.cover.discard(region)

    def forget_lists(self) -> None:
        self.listed.clear()
        self.list_gap.clear()
        self.list_variant.clear()
        for lane in self.lanes:
            lane.cover.clear()

    def load_switch(self) -> None:
        try:
            count = self.switch.load(json.loads(self.store.get_state(PHASE_KEY) or "[]"), time.time())
        except Exception:
            log.exception("Окно смены выдачи: сохранённые замеры не прочитаны — учусь заново")
            self.switch = SwitchClock()
            return
        if count:
            log.info("Окно смены выдачи: загружено сохранённых замеров %s", count)

    def note_switch(self, region: str) -> None:
        key = next((k for k, name in CITIES.items() if name == region), None)
        try:
            if key in self.list_gap:
                before = list(self.switch.samples)
                self.switch.observe(time.time(), self.list_gap[key])
                if list(self.switch.samples) != before:
                    self.store.set_state(PHASE_KEY, json.dumps(self.switch.dump()))
        except Exception:
            log.exception("Окно смены выдачи: замер не учтён")

    def phase_note(self) -> str:
        note = self.switch.note()
        lanes = f" (линии {', '.join(map(str, sorted(settings.phase_lanes)))})" if settings.phase_lanes else ""
        return note and f"окно смены выдачи: {note}, опрос по окну {'включён' + lanes if settings.phase_poll else 'выключен'}; "

    @staticmethod
    def phase_lane(lane: Lane) -> bool:
        return settings.phase_poll and (not settings.phase_lanes or lane.n in settings.phase_lanes)

    def phase_due(self, lane: Lane, due: float) -> float:
        if not self.phase_lane(lane):
            return due
        now = time.monotonic()
        shift = time.time() - now
        last = lane.polled + shift if lane.polled > float("-inf") else None
        offset = settings.phase_stagger_sec * self.lanes.index(lane) if lane in self.lanes else 0.0
        try:
            at = self.switch.due(max(due, now) + shift, last, offset, settings.phase_idle_sec, settings.phase_span_sec)
        except Exception:
            log.exception("Окно смены выдачи: время опроса не посчитано — опрашиваю как обычно")
            return due
        return at - shift

    def phase_delay(self, lane: Lane, delay: float) -> float:
        if not delay or not self.phase_lane(lane):
            return delay
        now = time.monotonic()
        return max(delay, self.phase_due(lane, now + delay) - now)

    def phase_hot(self) -> bool:
        return (self.phase_lane(self.main) and settings.phase_idle_sec > 0
                and self.switch.hot(time.time(), settings.phase_span_sec))

    def list_note(self, region: str) -> str:
        key = next((k for k, name in CITIES.items() if name == region), None)
        if key not in self.list_gap or key not in self.listed:
            return ""
        return (f", список города {self.list_gap[key]:.0f} с назад, линия {self.listed[key][1]}, "
                f"запрос {self.list_variant.get(key, 'pmax')}")

    def next_variant(self, lane: Lane) -> str:
        self.variant_turn += 1
        lane.variant = CACHE_VARIANTS[self.variant_turn % len(CACHE_VARIANTS)]
        return lane.variant

    def gaps_note(self) -> str:
        now = time.monotonic()
        worst = {key: max(self.gaps.get(key, 0.0), now - self.listed[key][0]) for key in self.scanned if key in self.listed}
        self.gaps.clear()
        if not worst:
            return ""
        return (f"подхватов {self.count('cover', 300)}, без списка до: "
                + ", ".join(f"{CITIES[key]} {gap:.0f} с" for key, gap in worst.items()) + "; ")

    async def city_id(self, region: str) -> int | None:
        if region == CITY:
            return await self.location_id()
        if region not in self.city_ids and time.monotonic() >= self.city_retry_at.get(region, 0.0):
            try:
                self.city_ids[region] = await self.evaluation.city_id(CITIES[region])
                log.info("ID города %s на Авито: %s", CITIES[region], self.city_ids[region])
            except Exception as e:
                self.city_retry_at[region] = time.monotonic() + LOCATION_RETRY_SEC
                log.warning("Не удалось узнать ID города %s (%s) — пока обычные страницы", CITIES[region], e)
        return self.city_ids.get(region)

    def note_poll(self) -> None:
        self.polls += 1
        self.main.polled = time.monotonic()
        self.count_list(self.main)

    async def model_cards(self, region: str, rname: str, model: str, quiet: bool = False) -> list[Card]:
        try:
            return await self.model_list(region, rname, model, quiet)
        finally:
            self.note_poll()

    async def model_list(self, region: str, rname: str, model: str, quiet: bool = False) -> list[Card]:
        location = await self.city_id(region)
        if not location or json_paused(self.avito):
            return []
        try:
            data = await self.avito.catalog(catalog_path(location, 1, model, private=False))
        except Unavailable:
            return []
        if data is None:
            self.sweep_paused_until = time.monotonic() + SWEEP_PAUSE_SEC
            log.info("Перебор по моделям: Авито не отдаёт список iPhone %s — пауза %s мин", model, SWEEP_PAUSE_SEC // 60)
            return []
        cards = parse_catalog(data)
        log.log(logging.DEBUG if quiet else logging.INFO, "%s iPhone %s (JSON): %s объявлений", rname, model, len(cards))
        return cards

    async def catalog_retrying(self, path: str) -> dict | None:
        try:
            return await self.avito.catalog(path)
        except Unavailable as e:
            if e.args and e.args[0] == "timeout":
                raise
            await asyncio.sleep(SERVER_ERROR_RETRY_SEC)
            return await self.avito.catalog(path)

    async def page_cards(self, region: str, rname: str, page: int, light: bool, quiet: bool = False) -> list[Card]:
        try:
            return await self.list_cards(region, rname, page, light, quiet)
        finally:
            self.note_poll()

    async def list_cards(self, region: str, rname: str, page: int, light: bool, quiet: bool = False) -> list[Card]:
        if light and settings.fast_json and (location := await self.city_id(region)):
            cards = await self.json_cards(location, region, rname, page, quiet)
            if cards is not None:
                return cards
            if page > 1 and json_paused(self.avito):
                return []
        if light:
            self.note("html")
        return await self.search_page(region, rname, page)

    async def json_cards(self, location: int, region: str, rname: str, page: int, quiet: bool) -> list[Card] | None:
        if (json_paused(self.avito) and not (page == 1 and self.refusals)) or off_site(self.avito):
            return None
        cut = False
        try:
            data = await self.catalog_retrying(catalog_path(location, page, private=False,
                                                            variant=self.next_variant(self.main)))
            cards = parse_catalog(data or {})
            problem = "Авито не отдал список" if data is None else "0 объявлений"
        except Unavailable as e:
            cards, problem, cut = [], f"Авито ответил HTTP {e}", True
        if cards:
            self.list_failures = self.refusals = 0
            log.log(logging.DEBUG if quiet else logging.INFO, "%s стр.%s (JSON): %s объявлений", rname, page, len(cards))
            await self.note_results(region, rname, True)
            return cards
        if json_paused(self.avito):
            self.list_failures = 0
            if page == 1:
                self.release(self.main, region)
            if page == 1 and self.keep_json(self.main):
                log.info("%s стр.1: Авито отказал в JSON (%s из %s подряд) — повторю JSON в следующей проверке, "
                         "страницу не загружаю", rname, self.refusals, settings.json_refusals_for_page)
                return []
            if page == 1 and (other := self.relief(self.main)):
                log.info("%s стр.1: Авито отказал в JSON — пауза JSON %.0f с, город берёт линия %s, страницу не загружаю",
                         rname, JSON_COOLDOWN, other.n)
                return []
            log.info("%s стр.%s: Авито отказал в JSON — пауза JSON %.0f с, %s", rname, page, JSON_COOLDOWN,
                     "пока загружаю страницу целиком" if page == 1 else "эту страницу пропускаю")
            return None
        self.refusals = 0
        self.list_failures += 1
        if page == 1:
            self.release(self.main, region)
        if self.list_failures < LIST_FAILURES_BEFORE_HTML:
            log.info("%s стр.%s: %s — повторю JSON в следующей проверке", rname, page, problem)
            return []
        if page == 1 and cut and await self.json_stuck(self.main, rname, self.list_failures):
            self.list_failures = 0
            return []
        log.info("%s стр.%s: %s (%s сбоя JSON подряд) — загружаю страницу целиком", rname, page, problem,
                 self.list_failures)
        self.list_failures = 0
        return None

    async def search_page(self, region: str, rname: str, page: int) -> list[Card]:
        try:
            return await self.search_page_cards(region, rname, page)
        except SlowPage as e:
            self.note_lane(self.main, "slow")
            log.info("%s стр.%s: %s — IP не меняю, следующая проверка пойдёт как обычно", rname, page, e)
            return []

    async def search_page_cards(self, region: str, rname: str, page: int) -> list[Card]:
        html = await self.avito.fetch(search_url(region, page, private=False))
        cards = parse_search(html)
        if not cards:
            if html:
                with suppress(OSError):
                    (ROOT / "data" / f"empty_{region}_p{page}.html").write_text(html, encoding="utf-8")
            log.info("%s стр.%s пустая, повторяю", rname, page)
            cards = parse_search(await self.avito.fetch(search_url(region, page, private=False)))
        log.info("%s стр.%s: %s объявлений", rname, page, len(cards))
        await self.note_results(region, rname, bool(cards))
        return cards

    async def lane_cards(self, lane: Lane, region: str, rname: str) -> list[Card]:
        try:
            return await self.lane_list(lane, region, rname)
        finally:
            lane.polled = time.monotonic()
            self.count_list(lane)

    async def lane_list(self, lane: Lane, region: str, rname: str) -> list[Card]:
        location = None if lane.fresh or off_site(lane.avito) else await self.city_id(region)
        if location and (not json_paused(lane.avito) or lane.refusals):
            cut = False
            try:
                data = await lane.avito.catalog(catalog_path(location, 1, private=False, variant=self.next_variant(lane)))
            except Unavailable:
                data, cut = None, True
            cards = parse_catalog(data or {})
            if cards:
                lane.list_failures = lane.refusals = 0
                log.debug("Линия %s: %s стр.1 (JSON): %s объявлений", lane.n, rname, len(cards))
                await self.note_results(region, rname, True, lane)
                return cards
            if json_paused(lane.avito):
                lane.list_failures = 0
                self.release(lane, region)
                if self.keep_json(lane):
                    log.info("Линия %s: %s стр.1 — Авито отказал в JSON (%s из %s подряд), повторю JSON в следующей "
                             "проверке, страницу не загружаю", lane.n, rname, lane.refusals, settings.json_refusals_for_page)
                    return []
                if other := self.relief(lane):
                    log.info("Линия %s: %s стр.1 — Авито отказал в JSON, пауза JSON %.0f с, город берёт линия %s, "
                             "страницу не загружаю", lane.n, rname, JSON_COOLDOWN, other.n)
                    return []
                log.info("Линия %s: %s стр.1 — Авито отказал в JSON, пауза JSON %.0f с, пока загружаю страницу целиком",
                         lane.n, rname, JSON_COOLDOWN)
            else:
                lane.refusals = 0
                lane.list_failures += 1
                self.release(lane, region)
                if lane.list_failures < LIST_FAILURES_BEFORE_HTML:
                    return []
                if cut and await self.json_stuck(lane, rname, lane.list_failures):
                    lane.list_failures = 0
                    return []
                log.info("Линия %s: %s стр.1 — %s сбоя JSON подряд, загружаю страницу целиком", lane.n, rname,
                         lane.list_failures)
                lane.list_failures = 0
        self.note("html")
        self.release(lane, region)
        try:
            cards = parse_search(await lane.avito.fetch(search_url(region, 1, private=False)))
        except SlowPage as e:
            self.note_lane(lane, "slow")
            on_site = lane.fresh and not off_site(lane.avito)
            if on_site:
                lane.fresh = False
            log.info("Линия %s: %s стр.1: %s — линия остаётся, IP не меняю, %s", lane.n, rname, e,
                     "вкладка уже на Авито, следующая проверка через JSON" if on_site else "следующая проверка пойдёт как обычно")
            return []
        lane.fresh = False
        log.info("Линия %s: %s стр.1: %s объявлений", lane.n, rname, len(cards))
        await self.note_results(region, rname, bool(cards), lane)
        return cards

    async def note_results(self, region: str, rname: str, found: bool, lane: Lane | None = None) -> None:
        lane = lane or self.main
        if found:
            lane.empty.pop(region, None)
            self.empty_alarmed.discard(region)
            return
        empty = lane.empty[region] = lane.empty.get(region, 0) + 1
        if empty >= EMPTY_ALARM and region not in self.empty_alarmed:
            self.empty_alarmed.add(region)
            log.error("%s: Авито %s раз подряд отдал пустую выдачу", rname, empty)
            changes = (self._rotating() or self.spare(self.avito.proxy)) if lane is self.main else self.rotates(lane.proxy)
            plan = "Бот меняет IP и пробует дальше" if changes else "Бот сменит прокси или подождёт и попробует снова"
            await self.notify_admins(f"⚠️ Авито {empty} раз подряд отдаёт пустую выдачу ({rname}). "
                                     f"{plan} — если не пройдёт, загляните в браузер бота.")
        if empty >= EMPTY_BLOCK:
            raise EmptyResults("пустая выдача")

    @staticmethod
    def fresh_enough(card: Card, page: int, max_age_hours: float) -> bool:
        age = card.age_hours
        return page == 1 if age is None else age <= max_age_hours

    def record(self, card: Card, region: str, fresh: bool = True, quiet: bool = False) -> str:
        phone = detect_phone(card.title, card.snippet)
        if not phone:
            return "не iPhone/модель"
        if not phone.storage_gb or not card.price:
            return "нет памяти/цены"
        shop_id = card.seller_url
        reason = market_exclusion(card)
        if shop_id and reason.startswith("магазин"):
            self.store.add_shop(shop_id, reason)
        if not reason and self.store.is_shop(shop_id):
            reason = SHOP_SELLER
        reason = reason or ("" if fresh else "старше суток")
        first = not quiet and bool(card.published) and not self.store.seen_at(card.id)
        self.store.save_listing(card.id, card.url, phone.model, phone.storage_gb, card.price, region,
                                not reason, card.seller, card.avito_mark)
        if first:
            lag = time.time() - card.published
            if lag > OLD_POST_SEC:
                self.note("old_found")
            elif lag >= 0:
                self.note_lag(lag, region)
                self.note_switch(region)
            log.info("Новое в выдаче (%s, %s) через %.0f с после публикации (%s)%s: %s", region, money(card.price), lag,
                     card.date or "?", self.list_note(region), card.id)
        return reason or "в рынок"

    async def consider(self, card: Card, region: str, deferred: list | None = None, group: bool = True) -> str:
        phone = detect_phone(card.title, card.snippet)
        if not phone or not card.price:
            return "не iPhone/без цены"
        if self.feed:
            try:
                self.feed.offer(card, region, phone)
            except Exception:
                log.exception("Ошибка рассылки пользователям: %s", card.url)
        if not group:
            return "только пользователям"
        sent = self.store.get_sent(card.id)
        if sent:
            if card.price < sent[0]:
                self.store.update_sent_price(card.id, card.price)
                self.spawn(self.report_price_drop(card, *sent), slot=False)
            return "уже в группе"
        if phone.model not in self.store.tracked():
            return "модель не отслеживается"
        if self.store.is_shop(card.seller_url):
            return SHOP_SELLER
        if self.store.was_checked(card.id, card.price):
            return "проверено ранее"
        if card.id in self.queued:
            return QUEUED
        quick = f"{card.title}\n{card.snippet}"
        allowed = DEFAULT_ALLOWED
        quick_dmg = inspect_damage(quick, card.condition, "warn", allowed)
        if (blocked(reject_reason(card.title, card.snippet), allowed) or is_shop_text(quick)
                or not quick_dmg.accepted and quick_dmg.reason != "состояние не подтверждено"):
            self.store.mark_checked(card.id, card.price)
            return "отсев по тексту"
        market = self.reference(phone, region, eval_condition(card.condition))
        if card.avito_mark == "above":
            return "выше рыночной (Авито)"
        if not market or self.market_limit(market) is None:
            return "нет цены рынка"
        if card.price > self.market_limit(market) - settings.min_profit:
            return "нет выгоды"
        delay = self.post_delay(card)
        if settings.max_post_delay_sec and delay > settings.max_post_delay_sec:
            self.store.mark_checked(card.id, card.price)
            self.note("late")
            log.info("Поздно: выгодное объявление опубликовано %.1f мин назад — не публикую %s", delay / 60, card.url)
            return "поздно"
        early = self.post_early(card, region, phone, market, quick)
        if deferred is None:
            await self.deep_check(card, region, phone, market, early)
        else:
            deferred.append((card, region, phone, market, early))
        return "мгновенно" if early else "открыто"

    async def explain(self, url: str) -> list[str]:
        html = await self.avito.fetch(url, aux=True)
        if is_closed(html):
            return ["❌ Объявление снято с публикации"]
        item = parse_item(html)
        params_text = "\n".join(f"{k}: {v}" for k, v in item.params.items())
        full = f"{item.title}\n{item.description}\n{params_text}"
        condition = item.params.get("Состояние", "")
        lines = [f"📄 {item.title or '?'}", f"💰 {money(item.price)} · состояние «{condition or 'не указано'}»",
                 f"🕒 {item.posted or '?'} · 👤 {item.seller or '?'} ({item.seller_label or 'метка не видна'})"]
        problems = []
        phone = detect_phone(item.title, full)
        if not phone:
            problems.append("модель не распознана или это не iPhone X–18")
        else:
            lines.append(f"📱 iPhone {phone.model}, {fmt_storage(phone.storage_gb)}")
            if phone.model not in self.store.tracked():
                problems.append(f"модель {phone.model} выключена в /list")
        seller_url = item.seller_url
        if item.seller_label and "частн" not in item.seller_label.lower():
            problems.append(f"продавец не частное лицо («{item.seller_label}»)")
        if seller_url and self.store.is_shop(seller_url):
            problems.append("продавец в чёрном списке магазинов (/unblock ссылка)")
        if is_shop_text(full):
            problems.append("текст похож на магазин")
        reject = reject_reason(item.title, full)
        if blocked(reject, DEFAULT_ALLOWED):
            problems.append(f"отсев: {reject}")
        dmg, _ = self.assess(full, condition)
        if not dmg.accepted:
            problems.append(f"состояние/поломка: {dmg.reason}")
        elif dmg.warnings:
            lines.append("⚠️ " + "; ".join(dmg.warnings))
        if phone:
            market = self.eval_market(phone, eval_condition(condition))
            if not market:
                problems.append("нет вилки калькулятора для этой модели/памяти")
            elif item.price:
                need = settings.min_profit_broken if dmg.damage else settings.min_profit
                limit = market["max"] - need
                lines.append(f"📊 вилка «{market['condition']}»: {market['min']:,}–{market['max']:,} ₽, порог {limit:,} ₽"
                             .replace(",", " "))
                if item.price > limit:
                    problems.append(f"дороже порога на {money(item.price - limit)}")
                else:
                    lines.append("🔥 НИЖЕ РЫНКА" if item.price < market["min"] else "✅ В РЫНКЕ")
        lines.append("❌ Не прошло бы: " + "; ".join(problems) if problems else "✅ Прошло бы — бот опубликует")
        return lines

    def eval_market(self, phone, condition: str, region: str | None = None) -> dict | None:
        for hours in (EVAL_HOURS, EVAL_FALLBACK_HOURS):
            market = self.market_within(phone, condition, region, hours)
            if market:
                return market
        return None

    def market_within(self, phone, condition: str, region: str | None, hours: float) -> dict | None:
        storages = [phone.storage_gb] if phone.storage_gb else self.store.storages_seen(phone.model)
        city = region if region in self.evaluation.extra_cities else None
        for used in (condition, *NEIGHBORS.get(condition, ())):
            for storage in storages:
                ev = (city and self.store.get_city_eval(city, phone.model, storage, used, hours)) or \
                    self.store.get_eval(phone.model, storage, used, hours)
                if ev:
                    avg = eval_price(*ev, "avg")
                    return {"median": avg, "min": ev[0], "max": ev[1], "condition": used, "wanted": condition}
        return None

    @staticmethod
    def market_limit(market: dict) -> int:
        return market["max"]

    def reference(self, phone, region: str, condition: str = "Хорошее") -> dict | None:
        return self.eval_market(phone, condition, region)

    async def report_price_drop(self, card: Card, old_price: int, posts: list[tuple[int, int]]):
        if card.price >= old_price:
            return
        text = f"📉 Цена снижена: {money(old_price)} → {money(card.price)}"
        for chat_id, mid in posts:
            try:
                await self.bot.send_message(chat_id, text, reply_to_message_id=mid, request_timeout=PRICE_DROP_TIMEOUT)
            except Exception as e:
                log.warning("Не удалось сообщить о снижении цены в %s: %s", chat_id, e)
        self.store.update_sent_price(card.id, card.price)

    def post_early(self, card, region, phone, market, text):
        if not (settings.instant_below_min and settings.ai_provider.lower() == "none"
                and (settings.instant_all or card.price < market["min"])):
            return None
        dmg, _ = self.assess(text, card.condition)
        key = seller_key(card.seller_url, card.seller)
        if not dmg.accepted:
            return None
        need = settings.min_profit_broken if dmg.damage else settings.min_profit
        if card.price > self.market_limit(market) - need:
            return None
        if not self.claim(key, phone, card.price, card.id):
            return None
        self.store.mark_checked(card.id, card.price)
        caption = self.caption(card, region, phone, market, dmg, None, card.seller, card.snippet)
        task = asyncio.create_task(self._post_early(card, phone, caption, key or card.seller))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)
        log.info("Мгновенный пост: %s", card.url)
        return task

    async def _post_early(self, card, phone, caption, seller):
        started = time.monotonic()
        try:
            photos = await asyncio.wait_for(download_photos(card.photos, settings.max_photos), PHOTO_WAIT)
        except asyncio.TimeoutError:
            photos = []
        loaded = time.monotonic()
        sent = await self.publish(card, phone, photos, caption, seller)
        log.info("Мгновенный пост отправлен за %.1f с (фото %s шт. за %.1f с): %s", time.monotonic() - started,
                 len(photos), loaded - started, card.url)
        return sent, bool(photos) and any(len(ids) == len(photos) for _, ids in sent)

    async def deep_check(self, card, region, phone, market, early=None, attempt=0):
        try:
            checked = await self.verify(card, region, phone, market, claimed=early is not None)
        except Exception as e:
            self.mark(card.id, f"страница не открылась: {type(e).__name__}")
            if early:
                self.postpone(card, region, phone, market, early, attempt + 1)
                log.warning("Мгновенный пост не перепроверен (%s), повторю позже: %s", type(e).__name__, card.url)
            else:
                log.warning("Объявление не проверено (%s): %s", type(e).__name__, card.url)
            if isinstance(e, Unavailable):
                return
            raise
        if early:
            self.spawn(self.settle(early, card, region, checked))
        elif checked:
            self.spawn(self.finish(card, region, *checked))

    def check_deferred(self, deferred: list) -> None:
        for card, region, phone, market, early in deferred:
            self.queue_check(card, region, phone, market, early)

    def queue_check(self, card, region, phone, market, early, attempt: int = 0, recheck: bool = False) -> None:
        self.queued.add(card.id)
        self.checks.append((card, region, phone, market, early, attempt, recheck))
        if self.checker is None or self.checker.done():
            self.checker = asyncio.create_task(self.run_checks(), name="Проверка объявлений для группы")
            self.pending.add(self.checker)
            self.checker.add_done_callback(self.pending.discard)
            self.checker.add_done_callback(report_crash)

    async def run_checks(self) -> None:
        try:
            while self.checks:
                await self.run_check(*self.checks.popleft())
        except asyncio.CancelledError:
            while self.checks:
                self.shelve(*self.checks.popleft())
            raise

    async def run_check(self, card, region, phone, market, early, attempt: int, recheck: bool) -> None:
        if recheck:
            log.info("Перепроверяю мгновенный пост (попытка %s): %s", attempt + 1, card.url)
        try:
            await self.deep_check(card, region, phone, market, early, attempt)
        except asyncio.CancelledError:
            self.shelve(card, region, phone, market, early, attempt, recheck)
            raise
        except Blocked as e:
            log.warning("Проверка для группы: Авито не открыл страницу (%s), IP сменит основной цикл — %s", e, card.url)
        except Exception:
            log.exception("Ошибка проверки объявления для группы: %s", card.url)
        finally:
            self.queued.discard(card.id)
            if recheck and card.id not in self.unverified:
                self.store.drop_unverified(card.id)

    def shelve(self, card, region, phone, market, early, attempt: int, recheck: bool) -> None:
        self.queued.discard(card.id)
        if recheck:
            self.unverified.setdefault(card.id, (card, region, phone, market, early, attempt, time.monotonic()))
        elif early:
            self.postpone(card, region, phone, market, early, 0)

    def postpone(self, card, region, phone, market, early, attempt: int) -> None:
        if attempt > len(RECHECK_DELAYS):
            log.warning("Мгновенный пост так и не перепроверен после %s попыток — оставляю как есть: %s",
                        attempt - 1, card.url)
            return
        delay = RECHECK_DELAYS[attempt - 1] if attempt else 0
        self.unverified[card.id] = (card, region, phone, market, early, attempt, time.monotonic() + delay)
        if isinstance(early, asyncio.Future):
            early.add_done_callback(lambda _: self.keep_unverified(card.id))

    def recheck(self) -> None:
        now = time.monotonic()
        if not self.pages_ready():
            return
        due = next((key for key, entry in self.unverified.items() if entry[6] <= now and key not in self.queued), None)
        if due is None:
            return
        card, region, phone, market, early, attempt, _ = self.unverified.pop(due)
        self.queue_check(card, region, phone, market, early, attempt, recheck=True)

    async def settle(self, early, card, region, checked):
        sent, with_photos = await early
        if not checked:
            await self._delete(card, sent)
            self.store.unmark_sent(card.id)
            self.status["found"] -= 1
            self.note("removed")
            self.mark(card.id, "пост снят после проверки")
            log.info("Мгновенный пост снят после проверки: %s", card.url)
            return
        phone, market, dmg, item, _, _, key = checked
        seller = item.seller or card.seller
        caption = self.caption(card, region, phone, market, dmg, None, seller, item.description or card.snippet,
                               item.posted)
        photos = await download_photos(item.photos, settings.max_photos) if item.photos else []
        if photos and not with_photos:
            if not sent and not self.store.channels(settings.group_chat_id):
                return
            replaced = await self.publish(card, phone, photos, caption, key or seller)
            self.status["found"] -= 1
            if not replaced:
                self.store.mark_sent(card.id, phone.model, phone.storage_gb, card.price, key or seller,
                                     [(chat, ids[0]) for chat, ids in sent])
                log.warning("Пост с фото не ушёл — оставляю мгновенный пост: %s", card.url)
                return
            await self._delete(card, sent)
            log.info("Мгновенный пост без фото заменён постом с фото: %s", card.url)
            return
        for chat, ids in sent:
            if photos and with_photos:
                await self._edit_album(chat, ids, photos, caption)
            else:
                await self._edit_caption(chat, ids[0], caption)

    async def _edit_album(self, chat: int, ids: list[int], photos: list[bytes], caption: str):
        for i, (message_id, photo) in enumerate(zip(ids, photos)):
            media = InputMediaPhoto(media=BufferedInputFile(photo, f"{i}.jpg"), caption=caption if i == 0 else None)
            try:
                await self.bot.edit_message_media(media=media, chat_id=chat, message_id=message_id)
            except Exception as e:
                log.warning("Не удалось заменить фото поста в %s: %s", chat, e)
                if i == 0:
                    await self._edit_caption(chat, message_id, caption)
                return

    async def _delete(self, card, sent):
        for chat, ids in sent:
            try:
                await self.bot.delete_messages(chat, ids)
            except Exception as e:
                log.warning("Не удалось удалить пост %s в %s: %s", card.url, chat, e)

    async def _edit_caption(self, chat: int, message_id: int, caption: str):
        try:
            await self.bot.edit_message_caption(chat_id=chat, message_id=message_id, caption=caption)
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
            try:
                await self.bot.edit_message_text(caption, chat_id=chat, message_id=message_id)
            except TelegramBadRequest as e2:
                if "not modified" not in str(e2):
                    log.warning("Не удалось обновить пост в %s: %s", chat, e2)
        except Exception as e:
            log.warning("Не удалось обновить пост в %s: %s", chat, e)

    def assess(self, text: str, condition: str):
        allowed = DEFAULT_ALLOWED
        dmg = inspect_damage(text, condition, settings.unclear_mode, allowed)
        ai_on = settings.ai_provider.lower() != "none"
        unclear = not dmg.accepted and dmg.reason == UNCLEAR and "unclear" in allowed
        if unclear:
            note = "проверено ИИ" if ai_on else "уточнить у продавца"
            dmg = replace(dmg, accepted=True, warnings=[f"состояние в объявлении не описано — {note}",
                                                        "уточнить у продавца: Face ID, iCloud"])
        return dmg, unclear and ai_on

    def claim(self, key: str, phone, price: int, card_id: str = "") -> bool:
        owner = key or (f"#{card_id}" if card_id else "")
        dup = (owner, phone.model, phone.storage_gb, price)
        now = time.monotonic()
        self.claimed = {k: t for k, t in self.claimed.items() if now - t < 86400}
        if owner and (dup in self.claimed or key and self.store.find_duplicate(key, *dup[1:], hours=24)):
            return False
        if owner:
            self.claimed[dup] = now
        return True

    async def item_html(self, url: str) -> str:
        return (await self.item_page(url))[0]

    async def fetch_item(self, url: str) -> tuple[str, float]:
        return await self.avito.fetch(url, aux=True), time.time()

    async def item_page(self, url: str) -> tuple[str, float]:
        now = time.monotonic()
        for key in [k for k, (at, _) in self.item_pages.items() if now - at > ITEM_PAGE_TTL_SEC]:
            del self.item_pages[key]
        if url not in self.item_pages:
            task = asyncio.ensure_future(self.load_item(url))

            def forget_failed(t: asyncio.Future):
                if t.cancelled() or t.exception() is not None:
                    self.item_pages.pop(url, None)

            task.add_done_callback(forget_failed)
            self.item_pages[url] = (now, task)
        return await asyncio.shield(self.item_pages[url][1])

    def item_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self.item_gate is None or self.item_gate[0] is not loop:
            self.item_gate = (loop, asyncio.Lock())
        return self.item_gate[1]

    async def load_item(self, url: str) -> tuple[str, float]:
        async with self.item_lock():
            try:
                await self.wait_poll()
                return await self.fetch_item(url)
            finally:
                self.checked_poll = self.polls

    async def wait_poll(self) -> None:
        mark = self.checked_poll
        if mark is None:
            return
        deadline = time.monotonic() + CHECK_POLL_WAIT_SEC
        while self.polls <= mark and time.monotonic() < deadline:
            await asyncio.sleep(POLL_STEP_SEC)

    async def verify(self, card, region, phone, market, claimed=False):
        html = await self.item_html(card.url)
        self.store.mark_checked(card.id, card.price)
        if is_closed(html):
            self.mark(card.id, "отсев: снято с публикации")
            log.info("Снято с публикации: %s", card.url)
            return None
        item = parse_item(html)
        seen = self.store.seen_at(card.id)
        seen_at = datetime.fromisoformat(seen) if seen else None
        lag = posted_lag(item.posted, seen_at) if seen_at and not card.published else None
        if lag is not None and lag >= 0:
            self.note_lag(lag, region)
        exact = f" ({datetime.fromtimestamp(card.published):%H:%M:%S})" if card.published else ""
        log.info("Свежесть: опубликовано «%s»%s, бот увидел %s, проверено %s — %s", item.posted or "?", exact,
                 seen[11:19] if seen else "?", f"{datetime.now():%H:%M:%S}", card.url)
        params_text = "\n".join(f"{k}: {v}" for k, v in item.params.items())
        full = f"{card.title}\n{item.description or card.snippet}\n{params_text}"
        key = seller_key(item.seller_url or card.seller_url, item.seller or card.seller)
        if item.seller_label and "частн" not in item.seller_label.lower():
            self.store.add_shop(item.seller_url or card.seller_url, f"метка продавца «{item.seller_label}»")
            self.mark(card.id, f"отсев: продавец «{item.seller_label}»")
            log.info("Отсев %s: продавец «%s»", card.url, item.seller_label)
            return None
        if is_shop_text(full):
            self.store.add_shop(item.seller_url or card.seller_url, "магазин по тексту объявления")
            self.mark(card.id, "отсев: магазин по тексту")
            log.info("Отсев %s: магазин по тексту", card.url)
            return None
        reject = reject_reason(card.title, full)
        if blocked(reject, DEFAULT_ALLOWED):
            self.mark(card.id, f"отсев: {reject}")
            log.info("Отсев %s: %s", card.url, reject)
            return None
        if not phone.storage_gb:
            phone = detect_phone(card.title, full) or phone
        condition = item.params.get("Состояние", card.condition)
        dmg, unclear = self.assess(full, condition)
        if not dmg.accepted:
            self.mark(card.id, f"отсев: {dmg.reason}")
            log.info("Отсев %s: %s", card.url, dmg.reason)
            return None
        market = self.eval_market(phone, eval_condition(condition))
        if not market:
            self.mark(card.id, f"отсев: нет оценки калькулятора для «{condition}»")
            log.info("Отсев %s: нет оценки калькулятора для «%s»", card.url, condition)
            return None
        need = settings.min_profit_broken if dmg.damage else settings.min_profit
        limit = self.market_limit(market)
        if limit is None or card.price > limit - need:
            self.mark(card.id, "отсев: мала выгода после проверки")
            log.info("Мала выгода %s: %s при пороге %s", card.url, card.price, self.market_limit(market))
            return None
        if not claimed and not self.claim(key, phone, card.price, card.id):
            self.mark(card.id, "отсев: дубль продавца")
            log.info("Дубль продавца %s: %s", key, card.url)
            return None
        return phone, market, dmg, item, full, unclear, key

    def spawn(self, job, slot: bool = True):
        task = asyncio.create_task(self._limited(job, slot))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def _limited(self, job, slot: bool = True):
        async with self.ai_slots if slot else nullcontext():
            try:
                await job
            except Exception:
                log.exception("Ошибка проверки объявления")

    async def drain(self):
        while self.pending:
            await asyncio.gather(*list(self.pending))

    async def finish(self, card, region, phone, market, dmg, item, full, need_ai_ok=False, key=""):
        photos = await download_photos(item.photos or card.photos, max(settings.max_photos, settings.ai_max_photos))
        ai = None
        if settings.ai_provider.lower() != "none":
            ai = await analyze(full, photos[:settings.ai_max_photos])
            if ai is None:
                self.status["ai_fail"] += 1
            elif ai_rejects(ai, full):
                self.mark(card.id, "отсев: ИИ")
                log.info("ИИ отсеял %s: %s", card.url, ai_confirmed_flags(ai, full) or ai)
                return
        if need_ai_ok and not (ai and ai.get("suitable") is True):
            self.mark(card.id, "отсев: ИИ не подтвердил")
            log.info("Отсев %s: %s, ИИ не подтвердил", card.url, UNCLEAR)
            return
        seller = item.seller or card.seller
        caption = self.caption(card, region, phone, market, dmg, ai, seller, item.description or card.snippet,
                               item.posted)
        await self.publish(card, phone, photos[:settings.max_photos], caption, key or seller)

    def caption(self, card, region, phone, market, dmg, ai, seller, description="", posted="", company=False):
        header = ""
        price_line = f"💰 {money(card.price)}"
        if market:
            header = "🔥 НИЖЕ РЫНКА" if card.price < market["min"] else "✅ В РЫНКЕ"
            used = f", по «{market['condition']}»" if market["condition"] != market["wanted"] else ""
            low = f"{market['min']:,}".replace(",", " ")
            price_line = (f"💰 {money(card.price)} (рынок Авито {low}–{money(market['max'])}, "
                          f"средняя {money(market['median'])}{used})")
        when = published_text(card.published) if card.published else posted or card.date
        if self.post_delay(card, coarse=False) > OLD_POST_SEC:
            lines = [f"🕰 СТАРОЕ ОБЪЯВЛЕНИЕ — опубликовано {when or 'давно'}"]
        elif raised_age(card):
            lines = [f"🕰 ПОДНЯТО — объявлению {raised_age(card)}"]
        else:
            lines = []
        lines += [header] if header else []
        lines += [f"📱 iPhone {phone.model}, {fmt_storage(phone.storage_gb)}", price_line]
        for w in dmg.warnings:
            lines.append(f"⚠️ {w}")
        known = [x for x, ok in (("Face ID", dmg.faceid_ok), ("iCloud чистый", dmg.icloud_ok)) if ok]
        if known:
            lines.append("✅ " + ", ".join(known))
        if dmg.battery:
            lines.append(f"🔋 АКБ {dmg.battery}%")
        if ai:
            if ai.get("suitable") is True and ai.get("verdict"):
                lines.append(f"🤖 {ai['verdict']}"[:300])
            else:
                lines.append("🤖 ИИ: других поломок не найдено")
        elif settings.ai_provider.lower() != "none":
            lines.append("🤖 ИИ недоступен — проверено по ключевым словам")
        quote = " ".join(description.split())
        if quote:
            lines.append("📝 «" + (quote[:220] + "…" if len(quote) > 220 else quote) + "»")
        if when:
            lines.append(f"🕒 {when}")
        place = region if not card.location or region.lower() in card.location.lower() else f"{region}, {card.location}"
        lines.append(f"📍 {place} · {'компания' if company else 'частное лицо'}" + (f" ({seller})" if seller else ""))
        lines.append(f"🔗 {card.url}")
        return "\n".join(lines)[:1024]

    async def publish(self, card, phone, photos, caption, seller):
        chats = self.store.channels(settings.group_chat_id)
        results = await asyncio.gather(*(self._post(chat, photos, caption) for chat in chats))
        sent = [(chat, ids) for chat, (ids, _) in zip(chats, results) if ids]
        posts = [(chat, ids[0]) for chat, ids in sent]
        errors = [f"{chat}: {error}" for chat, (ids, error) in zip(chats, results) if not ids]
        for error in errors:
            log.warning("Не удалось отправить в группу %s", error)
        self.store.mark_sent(card.id, phone.model, phone.storage_gb, card.price, seller, posts)
        self.mark(card.id, "опубликовано в группе" if posts else "найдено")
        self.status["found"] += 1
        self.note("post")
        return sent

    async def _post(self, chat: int, photos: list[bytes], caption: str) -> tuple[list[int], Exception | None]:
        error = None
        attempt = 0
        while attempt < 3:
            wait = 10
            try:
                if photos and attempt < 2:
                    media = [InputMediaPhoto(media=BufferedInputFile(p, f"{i}.jpg"), caption=caption if i == 0 else None)
                             for i, p in enumerate(photos)]
                    sent = await self.bot.send_media_group(chat, media, request_timeout=POST_TIMEOUT)
                    return [m.message_id for m in sent], None
                return [(await self.bot.send_message(chat, caption, request_timeout=POST_TIMEOUT)).message_id], None
            except TelegramForbiddenError as e:
                return [], e
            except TelegramRetryAfter as e:
                error, wait = e, e.retry_after
                log.warning("Пост в %s: Telegram просит подождать %s с", chat, wait)
            except TelegramNetworkError as e:
                error, wait = e, NETWORK_RETRY_SEC
                log.warning("Пост в %s не ушёл (попытка %s): %s", chat, attempt + 1, e)
            except TelegramBadRequest as e:
                if not photos or attempt >= 2:
                    return [], e
                error, wait, attempt = e, 0, 1
            except Exception as e:
                error = e
            attempt += 1
            if attempt < 3 and wait:
                await asyncio.sleep(wait)
        return [], error
