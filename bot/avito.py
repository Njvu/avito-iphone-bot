import asyncio
import base64
import logging
import random
import re
import sys
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from urllib.parse import unquote, urlsplit

import httpx
from playwright.async_api import async_playwright

from bot.catalog import CATALOG_PATH, UNIQUE_PMAX
from bot.config import ROOT, SEARCH_PATH, settings
from bot.mobile import MOBILE_JS, MOBILE_ORIGIN, MOBILE_PAGE
from bot.parser import BASE, PHOTO_HOST, https_on, is_blocked, is_security_check, login_mark

log = logging.getLogger(__name__)


JPEG = bytes([0xFF, 0xD8, 0xFF])
PHOTO_MAX = 8 * 1024 * 1024


class Blocked(Exception):
    pass


class ProxyDown(Blocked):
    pass


class Unavailable(Exception):
    pass


class SlowPage(Exception):
    pass


def search_url(region: str, page: int = 1, private: bool = True) -> str:
    url = f"{BASE}/{region}/{SEARCH_PATH}?s=104{'&user=1' if private else ''}&pmax={random.randint(*UNIQUE_PMAX)}"
    return url + (f"&p={page}" if page > 1 else "")


CAPTCHA_DIRECT = ".geetest.com,.hcaptcha.com,hcaptcha.com"


def _pw_proxy(url: str | None) -> dict | None:
    if not url:
        return None
    u = urlsplit(url)
    d = {"server": f"{u.scheme}://{u.hostname}:{u.port}", "bypass": CAPTCHA_DIRECT}
    if u.username:
        d.update(username=unquote(u.username), password=unquote(u.password or ""))
    return d


PAGE_TIMEOUT = 30000
LOCK_TIMEOUT = 90
CHECK_PAGE_TIMEOUT = 20000
SHOT_TIMEOUT = 8000
CHECK_READY_TIMEOUT = 5000
PROBE_URL = "https://connectivitycheck.gstatic.com/generate_204"
PROBE_TRIES = 2
STOP_TIMEOUT = 3
CHECK_LOCK_TIMEOUT = 40
CLOSE_TIMEOUT = 15
START_TIMEOUT = 90
PAGE_PAUSE = (2.0, 4.0)
RENDER_WAIT = (300, 800)
HEAVY = {"media"}
LIGHT_SKIP = {"image", "media", "font"}
EVAL_PAGE = f"{BASE}/evaluation/mobile-phones"
SEARCH_READY = '[data-marker="item"]'
ITEM_MARK = re.compile(r"""data-marker=["']item["']""")
SETTLE_TIMEOUT = 10000
ITEM_READY = 'h1'
BLOCK_READY = "[class*='firewall'], h1:has-text('Доступ ограничен'), h2:has-text('Доступ ограничен')"
STEALTH_ARGS = ["--disable-blink-features=AutomationControlled", "--webrtc-ip-handling-policy=disable_non_proxied_udp"]
AUTH_COOKIES = {"sessid", "auth"}
NOT_AUTH = re.compile("^(?!(?:" + "|".join(sorted(AUTH_COOKIES)) + ")$)")
LOGIN_PEEK_SEC = 60
NEXT_PAGE = '[data-marker="pagination-button/nextPage"]'
CATALOG_PAUSE = (0.3, 0.8)
CATALOG_TIMEOUT = 10
REMOTE_QUALITY = 35
JSON_GAP = (2.7, 3.0)
JSON_GAP_MIN = 2.0
JSON_COOLDOWN = 15.0
REFUSED = {403, 429}
POW_PASS_SEC = 10
SERVER_ERRORS = {500, 502, 503, 504}
PHOTO_WAIT = 4
SLIM_JS = """(body) => {
    const steps = ['UserInfoStep', 'GeoStep', 'DescriptionStep', 'AutoParamsStep', 'PriceStep', 'BadgeBarStep',
                   'DateInfoStep'];
    const area = (size) => { const [w, h] = size.split('x').map(Number); return (w * h) || 0; };
    const largest = (img) => {
        const best = Object.keys(img || {}).reduce((a, b) => (a === null || area(b) > area(a) ? b : a), null);
        return best === null ? {} : {[best]: img[best]};
    };
    return ((body.catalog && body.catalog.items) || []).map((it) => {
        const iva = {};
        for (const s of steps) if (it.iva && it.iva[s]) iva[s] = it.iva[s];
        return {id: it.id, type: it.type, urlPath: it.urlPath, title: it.title, description: it.description,
                priceDetailed: it.priceDetailed, userLogo: it.userLogo, sortTimeStamp: it.sortTimeStamp,
                images: (it.images || []).map(largest), iva};
    });
}"""
CATALOG_JS = """(path) => new Promise((resolve) => {
    const slim = """ + SLIM_JS + """;
    const x = new XMLHttpRequest();
    x.open('GET', path);
    x.setRequestHeader('accept', 'application/json');
    x.setRequestHeader('x-requested-with', 'XMLHttpRequest');
    x.setRequestHeader('x-source', 'client-browser');
    x.timeout = 25000;
    x.onload = () => {
        let body = null;
        try { body = JSON.parse(x.responseText); } catch (e) {}
        if (x.status !== 200 || !body) return resolve({status: x.status, pow: !!(body && body.pow_challenge),
                                                       challenge: (body && body.pow_challenge) || null});
        resolve({status: x.status, data: {catalog: {items: slim(body)}}});
    };
    x.onerror = () => resolve({status: 0});
    x.ontimeout = () => resolve({status: 0});
    x.send();
})"""
POW_TIMEOUT = 15
POW_BUDGET_MS = (POW_TIMEOUT - 1) * 1000
POW_JS = """async ({challenge, ms}) => {
    const until = Date.now() + ms;
    const post = async (url, data) => {
        const left = until - Date.now();
        if (left <= 0) return null;
        const r = await fetch(url, {method: 'POST', credentials: 'include', signal: AbortSignal.timeout(left),
                                    headers: {'Content-Type': 'application/json', accept: 'application/json'},
                                    body: JSON.stringify(data)});
        return r.ok ? r.json() : null;
    };
    const got = await post('/web/3/firewallPow/get', {challenge});
    const jwt = got && got.success && got.success.result && got.success.result.challenge_jwt;
    if (!jwt) return false;
    const b64 = jwt.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const task = JSON.parse(atob(b64 + '='.repeat((4 - b64.length % 4) % 4)));
    const prefix = '0'.repeat(task.compl);
    const enc = new TextEncoder();
    for (let nonce = 0; nonce < 20000000; nonce++) {
        if (Date.now() > until) return false;
        const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', enc.encode(task.id + ':' + nonce)));
        if (Array.from(digest, (b) => b.toString(16).padStart(2, '0')).join('').startsWith(prefix)) {
            const done = await post('/web/3/firewallPow/verify', {challenge: jwt, nonce});
            return !!(done && done.success && done.success.result && done.success.result.verified);
        }
    }
    return false;
}"""
SYSTEMS = {"win32":"Windows NT 10.0; Win64; x64", "darwin": "Macintosh; Intel Mac OS X 10_15_7"}
PROFILE = "browser"


def user_agent(version: str, platform: str = sys.platform) -> str:
    system = SYSTEMS.get(platform, "X11; Linux x86_64")
    return (f"Mozilla/5.0 ({system}) AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{version.split('.')[0]}.0.0.0 Safari/537.36")


async def launch_context(pw, proxy_url: str | None, headless: bool, profile: str = PROFILE):
    proxy = _pw_proxy(proxy_url)
    ua = None
    if headless:
        probe = await pw.chromium.launch(headless=True)
        ua = user_agent(probe.version)
        await probe.close()
    return await pw.chromium.launch_persistent_context(
        str(ROOT / "data" / profile), channel="chromium", headless=headless, proxy=proxy, user_agent=ua,
        args=STEALTH_ARGS + ([] if proxy else ["--no-proxy-server"]), ignore_default_args=["--enable-automation"],
        locale="ru-RU", timezone_id="Europe/Moscow", viewport={"width": 1366, "height": 900})


def goto_timeout(url: str) -> float:
    if SEARCH_PATH in url and settings.list_page_timeout_sec > 0:
        return min(PAGE_TIMEOUT, settings.list_page_timeout_sec * 1000)
    return PAGE_TIMEOUT


class Pace:
    def __init__(self, gap: float):
        self.gap, self.next_at = gap, float("-inf")

    def take(self) -> float:
        now = time.monotonic()
        at = max(now, self.next_at)
        self.next_at = at + random.uniform(self.gap * 0.9, self.gap * 1.1)
        return at - now



def json_gap() -> tuple[float, float]:
    top = max(JSON_GAP_MIN, settings.json_gap_sec)
    return top * 0.9, top


class Avito:
    def __init__(self, proxy: str | None = None, profile: str = PROFILE):
        self._pw = self._browser = self._ctx = None
        self._main = None
        self._kept: set = set()
        self._lock = asyncio.Lock()
        self._check_lock = asyncio.Lock()
        self._check_page = None
        self._mobile_tab = None
        self.profile = profile
        self.proxy: str | None = proxy or settings.proxy_url or None
        self.light = settings.light_pages
        self._next_request = 0.0
        self._next_check = 0.0
        self._next_json = 0.0
        self._json_paused_until = 0.0
        self.json_times: deque = deque(maxlen=400)
        self.login: bool | None = None
        self.login_why = ""
        self.cleared_at: float | None = None
        self._login_peek_at = 0.0
        self._login_puzzled = False
        self.lead_gap: float | None = None
        self.pace: Pace | None = None
        self.on_screen_until = 0.0

    def json_wait(self) -> float:
        now = time.monotonic()
        return max(0.0, self._next_json - now, self._json_paused_until - now)

    def json_paused(self) -> bool:
        return self._json_paused_until > time.monotonic()

    def on_site(self) -> bool:
        if not self._ctx:
            return False
        pages = self._ctx.pages
        page = self._main if self._main in pages else next((p for p in pages if p not in self._kept), None)
        return page is not None and page.url.startswith(BASE)

    async def start(self):
        self._pw = await async_playwright().start()
        self._ctx = await launch_context(self._pw, self.proxy, settings.headless, self.profile)
        self._main = self._check_page = self._mobile_tab = None
        self._kept: set = set()
        if settings.light_pages:
            await self._ctx.route("**/*", self._route)

    async def _route(self, route):
        if self.light and route.request.resource_type in HEAVY:
            await route.abort()
        else:
            await route.continue_()

    @asynccontextmanager
    async def _locked(self, error: type[Exception] = Unavailable, reason: str = "timeout"):
        async with self._lock:
            limit = asyncio.timeout(LOCK_TIMEOUT)
            try:
                async with limit:
                    yield
            except TimeoutError:
                if not limit.expired():
                    raise
                log.warning("Браузер не ответил за %s с — перезапускаю его", LOCK_TIMEOUT)
                await self._recover()
                raise error(reason) from None

    async def _recover(self):
        try:
            await self._restart_locked()
        except Exception as e:
            log.warning("Браузер не перезапустился: %s", str(e).split("\n")[0][:200])

    async def show_media(self, on: bool):
        was_light = self.light
        self.light = settings.light_pages and not on
        if on and was_light:
            with suppress(Unavailable):
                async with self._locked():
                    with suppress(Exception):
                        await (await self._page()).reload(wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)

    def on_screen(self) -> bool:
        return time.time() < self.on_screen_until

    async def api(self, path: str, body: dict | None = None):
        if self.on_screen():
            return None
        await asyncio.sleep(random.uniform(1.0, 2.5))
        async with self._locked():
            if not self._ctx or self.on_screen():
                return None
            page = await self._page()
            if not page.url.startswith(BASE):
                try:
                    await page.goto(EVAL_PAGE, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                except Exception:
                    return None
            return await asyncio.wait_for(page.evaluate("""async ({path, body}) => {
                const opts = body ? {method: 'POST', headers: {'content-type': 'application/json'},
                                     body: JSON.stringify(body)} : {};
                const r = await fetch(path, opts);
                if (!r.ok) return {__status: r.status};
                try { return await r.json(); } catch (e) { return {__status: 'not json'}; }
            }""", {"path": path, "body": body}), PAGE_TIMEOUT / 1000)

    async def catalog(self, path: str) -> dict | None:
        await asyncio.sleep(self.json_wait())
        if self.pace is not None:
            await asyncio.sleep(self.pace.take())
        async with self._locked():
            if not self._ctx:
                return None
            await asyncio.sleep(max(0.0, self._next_request - time.monotonic(), self.json_wait()))
            gap = (self.lead_gap * 0.9, self.lead_gap) if self.lead_gap else json_gap()
            self._next_json = time.monotonic() + random.uniform(*gap)
            try:
                page = await self._page()
                if not page.url.startswith(BASE):
                    return None
                started = time.monotonic()
                try:
                    res = await self._catalog_json(page, path)
                except asyncio.TimeoutError:
                    self.json_times.append((time.monotonic(), time.monotonic() - started, "timeout"))
                    raise
                self.json_times.append((time.monotonic(), time.monotonic() - started, res.get("status")))
                if res.get("pow") and await self._solve_pow(page, res.get("challenge")):
                    res = await self._catalog_json(page, path)
            except asyncio.TimeoutError:
                raise Unavailable("timeout") from None
            except Exception as e:
                log.info("JSON-запрос списка не удался: %s", str(e).split("\n")[0][:200])
                return None
            finally:
                self._next_request = time.monotonic() + random.uniform(*CATALOG_PAUSE)
        if res.get("status") in REFUSED:
            self._json_paused_until = time.monotonic() + JSON_COOLDOWN
        if res.get("status") in SERVER_ERRORS:
            raise Unavailable(res["status"])
        if res.get("status") != 200:
            log.info("JSON-запрос списка: HTTP %s%s", res.get("status"), " (PoW)" if res.get("pow") else "")
            return None
        return res.get("data")

    async def mobile(self, path: str) -> dict:
        await asyncio.sleep(self.json_wait())
        async with self._locked():
            if not self._ctx:
                return {"status": None, "items": [], "head": "нет браузера"}
            await asyncio.sleep(max(0.0, self._next_request - time.monotonic(), self.json_wait()))
            self._next_json = time.monotonic() + random.uniform(*json_gap())
            try:
                page = self._mobile_tab
                if page is None or page not in self._ctx.pages or not page.url.startswith((MOBILE_ORIGIN, BASE)):
                    if page is not None:
                        await self.close_tab(page)
                    page = self._mobile_tab = await self.open_tab(light=True)
                    await page.goto(MOBILE_PAGE, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                    if not page.url.startswith((MOBILE_ORIGIN, BASE)):
                        return {"status": "redirect", "items": [], "head": page.url[:120]}
                res = await asyncio.wait_for(page.evaluate(MOBILE_JS, path), CATALOG_TIMEOUT)
                res["head"] = f"{'m' if page.url.startswith(MOBILE_ORIGIN) else 'www'}: {res.get('head', '')}"
                return res
            except Exception as e:
                return {"status": "error", "items": [], "head": str(e).split("\n")[0][:120]}
            finally:
                self._next_request = time.monotonic() + random.uniform(*CATALOG_PAUSE)

    @staticmethod
    async def _catalog_json(page, path: str) -> dict:
        return await asyncio.wait_for(page.evaluate(CATALOG_JS, path), CATALOG_TIMEOUT)

    @staticmethod
    async def _solve_pow(page, challenge: str | None = None) -> bool:
        if challenge:
            try:
                if await asyncio.wait_for(page.evaluate(POW_JS, {"challenge": challenge, "ms": POW_BUDGET_MS}), POW_TIMEOUT):
                    log.info("PoW решён напрямую")
                    return True
            except Exception as e:
                log.info("PoW напрямую не решился: %s", type(e).__name__)
        if SEARCH_PATH not in page.url:
            return False
        button = page.locator(NEXT_PAGE).first
        if not await button.count():
            return False
        try:
            async with page.expect_response(lambda r: CATALOG_PATH in r.url and r.ok, timeout=20000) as info:
                await button.scroll_into_view_if_needed(timeout=5000)
                await page.mouse.move(random.randint(400, 900), random.randint(300, 700), steps=random.randint(3, 8))
                await button.click(timeout=5000)
            return (await info.value).ok
        except Exception:
            return False

    async def close(self):
        self._check_page = None
        try:
            if self._ctx:
                await asyncio.wait_for(self._ctx.close(), CLOSE_TIMEOUT)
        finally:
            if self._pw:
                await asyncio.wait_for(self._pw.stop(), CLOSE_TIMEOUT)

    async def page_blocked(self) -> bool:
        if not self._ctx or not self._ctx.pages:
            return True
        try:
            async with asyncio.timeout(PAGE_TIMEOUT / 1000):
                page = await self._page()
                return is_blocked(await page.title(), await page.content())
        except Exception:
            return True

    async def _page(self):
        pages = self._ctx.pages
        if self._main is None or self._main not in pages:
            free = [p for p in pages if p not in self._kept] if self._kept else pages
            self._main = free[0] if free else await self._new_page()
        return self._main

    async def _new_page(self):
        return await asyncio.wait_for(self._ctx.new_page(), PAGE_TIMEOUT / 1000)

    async def _tab(self, aux: bool):
        main = await self._page()
        if not aux:
            return main, main.url if main.url.startswith(BASE) else None
        for stray in [p for p in self._ctx.pages if p is not main and p not in self._kept]:
            with suppress(Exception):
                await asyncio.wait_for(stray.close(), CLOSE_TIMEOUT)
        return await self._new_page(), main.url if main.url.startswith(BASE) else None

    @staticmethod
    async def _skip_heavy(route):
        if route.request.resource_type in LIGHT_SKIP:
            await route.abort()
        else:
            await route.continue_()

    async def open_tab(self, light: bool = True):
        page = await self._new_page()
        self._kept.add(page)
        if light:
            await page.route("**/*", self._skip_heavy)
        return page

    async def close_tab(self, page) -> None:
        self._kept.discard(page)
        with suppress(Exception):
            await asyncio.wait_for(page.close(), CLOSE_TIMEOUT)

    async def recycle(self, url: str) -> bool:
        async with self._lock:
            ctx = self._ctx
            if not ctx:
                return False
            try:
                fresh = await self._new_page()
            except Exception as e:
                log.info("Вкладка поиска не обновлена: %s", str(e).split("\n")[0][:200])
                return False
            self._kept.add(fresh)
        try:
            async with asyncio.timeout(LOCK_TIMEOUT):
                await fresh.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                await self._wait_ready(fresh, url)
                html, title = await self._pass_check(fresh, url, *await self._snapshot(fresh))
            if is_blocked(title, html):
                raise Blocked(title)
        except Exception as e:
            log.info("Вкладка поиска не обновлена: %s", str(e).split("\n")[0][:200] or type(e).__name__)
            await self.close_tab(fresh)
            return False
        async with self._lock:
            if self._ctx is not ctx:
                await self.close_tab(fresh)
                return False
            old, self._main = self._main, fresh
            self._kept.discard(fresh)
        if old is not None and old is not fresh:
            with suppress(Exception):
                await asyncio.wait_for(old.close(), CLOSE_TIMEOUT)
        self.note_login(html)
        log.info("Вкладка поиска обновлена (освобождена память страницы)")
        return True

    async def captcha_kind(self) -> str | None:
        async with self._locked():
            page = await self._page()
            if await page.locator(".js-form-captcha-image").first.is_visible():
                return "text"
            if await page.locator("iframe[src*='hcaptcha'], .geetest_captcha, [class*='geetest']").count():
                return "interactive"
            return None

    async def captcha_image(self) -> bytes:
        async with self._locked():
            page = await self._page()
            img = page.locator(".js-form-captcha-image").first
            if await img.is_visible():
                return await img.screenshot()
            return await page.screenshot()

    async def show(self, url: str):
        async with self._locked():
            await (await self._page()).goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)

    async def page_screenshot(self) -> bytes:
        async with self._locked():
            return await (await self._page()).screenshot()

    async def refresh_captcha(self):
        async with self._locked():
            page = await self._page()
            await page.locator(".js-form-captcha-refresh").first.click()
            await page.wait_for_timeout(1500)

    async def submit_captcha(self, text: str) -> bool:
        async with self._locked():
            page = await self._page()
            await page.locator(".js-captcha-input").first.fill(text)
            await page.locator("form.js-firewall-form button[type=submit]").first.click()
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass
            await page.wait_for_timeout(3000)
            return not is_blocked(await page.title(), await page.content())

    async def remote_screenshot(self) -> bytes:
        page = await self._page()
        return await page.screenshot(type="jpeg", quality=REMOTE_QUALITY, scale="css", timeout=SHOT_TIMEOUT)

    async def remote_stream(self, on_frame, on_end):
        page = await self._page()
        cdp = await self._ctx.new_cdp_session(page)
        state = {"live": True}
        pending: set[asyncio.Task] = set()

        async def ack(session_id):
            with suppress(Exception):
                await cdp.send("Page.screencastFrameAck", {"sessionId": session_id})

        def frame(params):
            if not state["live"]:
                return
            task = asyncio.ensure_future(ack(params["sessionId"]))
            pending.add(task)
            task.add_done_callback(pending.discard)
            with suppress(Exception):
                on_frame(base64.b64decode(params["data"]))

        async def stop():
            if not state["live"]:
                return
            state["live"] = False
            with suppress(Exception):
                page.remove_listener("close", ended)
            with suppress(Exception):
                await asyncio.wait_for(cdp.send("Page.stopScreencast"), CLOSE_TIMEOUT)
            with suppress(Exception):
                await asyncio.wait_for(cdp.detach(), CLOSE_TIMEOUT)

        def ended(*_):
            if state["live"]:
                state["live"] = False
                with suppress(Exception):
                    on_end()

        cdp.on("Page.screencastFrame", frame)
        page.on("close", ended)
        options = {"format": "jpeg", "quality": REMOTE_QUALITY, "everyNthFrame": 1}
        if size := page.viewport_size:
            options.update(maxWidth=size["width"], maxHeight=size["height"])
        try:
            await cdp.send("Page.startScreencast", options)
        except Exception:
            await stop()
            raise
        return stop

    async def remote_mouse(self, kind: str, x: float, y: float):
        page = await self._page()
        await page.mouse.move(x, y, steps=1 if kind == "move" else 3)
        if kind == "down":
            await page.mouse.down()
        elif kind == "up":
            await page.mouse.up()

    async def remote_type(self, text: str):
        await (await self._page()).keyboard.type(text, delay=60)

    async def remote_key(self, key: str):
        await (await self._page()).keyboard.press(key)

    async def remote_reload(self):
        async with self._locked():
            page = await self._page()
            url = page.url if page.url.startswith(BASE) else BASE
            await page.goto(url, wait_until="domcontentloaded", timeout=goto_timeout(url))

    async def ip_blocked(self) -> bool:
        async with self._locked():
            page = await self._page()
            return is_blocked(await page.title(), await page.content())

    async def read_cookie_names(self) -> set[str] | None:
        if not self._ctx:
            return None
        try:
            return {c["name"] for c in await asyncio.wait_for(self._ctx.cookies(BASE), CLOSE_TIMEOUT)}
        except Exception:
            return None

    async def cookie_names(self) -> set[str]:
        return await self.read_cookie_names() or set()

    async def login_state(self) -> bool | None:
        names = await self.read_cookie_names()
        if names is None:
            return None
        if not names & AUTH_COOKIES:
            self.login_why = "нет куки входа"
            return False
        if self.login is None and time.monotonic() >= self._login_peek_at:
            self._login_peek_at = time.monotonic() + LOGIN_PEEK_SEC
            await self.page_login()
        return self.login

    def note_login(self, html: str) -> bool | None:
        state, why = login_mark(html)
        if state is not None:
            self.login, self.login_why = state, why
        elif not self._login_puzzled and "data-marker=" in (html or ""):
            self._login_puzzled = True
            log.info("Вход в Авито по странице не определить (профиль %s): %s", self.profile, why)
        return state

    async def page_login(self) -> bool | None:
        if not self._ctx:
            return None
        try:
            page = await self._page()
            if not page.url.startswith(BASE):
                return None
            html = await asyncio.wait_for(page.content(), CLOSE_TIMEOUT)
        except Exception:
            return None
        return self.note_login(html)

    def forget_login(self) -> None:
        self.login, self._login_peek_at, self._login_puzzled = None, 0.0, False

    async def new_session(self):
        async with self._locked():
            self.cleared_at = time.monotonic()
            await self._ctx.clear_cookies(name=NOT_AUTH)
            page = await self._page()
            if page.url.startswith(BASE):
                await page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
            else:
                cdp = await self._ctx.new_cdp_session(page)
                await cdp.send("Storage.clearDataForOrigin", {"origin": BASE, "storageTypes": "local_storage"})
                await cdp.detach()

    async def set_proxy(self, proxy: str | None):
        self.proxy = proxy
        await self.restart()

    async def restart(self):
        async with self._lock:
            await self._restart_locked()

    async def _restart_locked(self):
        self._check_page = None
        with suppress(Exception):
            await self.close()
        self._ctx = self._pw = None
        await asyncio.wait_for(self.start(), START_TIMEOUT)

    async def _proxy_down(self, e: Exception, url: str = "", page=None) -> None:
        if self.proxy and ("net::" in str(e) or "Timeout" in str(e)):
            if page is not None and await self._still_alive(e, url, page):
                raise SlowPage(f"страница не успела, прокси отвечает: {str(e).split(' at ')[0]}") from e
            raise ProxyDown(f"прокси не отвечает: {str(e).split(' at ')[0]}") from e

    async def _still_alive(self, e: Exception, url: str, page) -> bool:
        if not settings.slow_page_probe or SEARCH_PATH not in url:
            return False
        text = str(e)
        if "ERR_TIMED_OUT" not in text and "Timeout" not in text:
            return False
        if not await proxy_alive(self.proxy, settings.slow_page_probe_sec):
            return False
        with suppress(Exception):
            await asyncio.wait_for(page.evaluate("() => window.stop()"), STOP_TIMEOUT)
        return True

    async def fetch(self, url: str, aux: bool = False) -> str:
        if aux:
            return await self._check(url)
        down = bool(self.proxy)
        async with self._locked(ProxyDown if down else Unavailable,
                                f"прокси не отвечает: браузер завис на {LOCK_TIMEOUT} с" if down else "timeout"):
            if not self._ctx:
                await self._restart_locked()
            await asyncio.sleep(max(0.0, self._next_request - time.monotonic()))
            page = None
            try:
                page, referer = await self._tab(False)
                await page.goto(url, wait_until="domcontentloaded", timeout=goto_timeout(url), referer=referer)
            except Exception as e:
                await self._proxy_down(e, url, page)
                if not any(w in str(e).lower() for w in ("closed", "target", "crash")):
                    raise
                await self._restart_locked()
                page, _ = await self._tab(False)
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=goto_timeout(url))
                except Exception as again:
                    await self._proxy_down(again, url, page)
                    raise
            await self._wait_ready(page, url)
            await self._browse(page)
            await page.wait_for_timeout(random.randint(*RENDER_WAIT))
            html, title = await self._pass_check(page, url, *await self._snapshot(page))
            if settings.fast_return:
                html, title = await self._settle(page, url, html, title)
            self._next_request = time.monotonic() + random.uniform(*PAGE_PAUSE)
        if is_blocked(title, html):
            raise Blocked(title)
        self.note_login(html)
        return html

    @classmethod
    async def _settle(cls, page, url: str, html: str, title: str) -> tuple[str, str]:
        if SEARCH_PATH not in url or ITEM_MARK.search(html) or is_blocked(title, html):
            return html, title
        started = time.monotonic()
        await cls._wait_ready(page, url, SETTLE_TIMEOUT)
        html, title = await cls._pass_check(page, url, *await cls._snapshot(page))
        log.info("Страница списка пришла без объявлений — ждал её %.1f с, не загружая заново: %s",
                 time.monotonic() - started, "объявления появились" if ITEM_MARK.search(html) else "объявлений так и нет")
        return html, title

    async def _check(self, url: str) -> str:
        async with self._check_lock:
            if not self._ctx:
                raise Unavailable("браузер перезапускается")
            ctx, page = self._ctx, None
            limit = asyncio.timeout(CHECK_LOCK_TIMEOUT)
            try:
                async with limit:
                    await asyncio.sleep(max(0.0, self._next_check - time.monotonic()))
                    page, referer = await self._check_tab()
                    await page.goto(url, wait_until="domcontentloaded", timeout=CHECK_PAGE_TIMEOUT, referer=referer)
                    await self._wait_ready(page, url, CHECK_READY_TIMEOUT)
                    await self._browse(page)
                    await page.wait_for_timeout(random.randint(*RENDER_WAIT))
                    html, title = await self._pass_check(page, url, *await self._snapshot(page))
            except Exception as e:
                if self._ctx is not ctx:
                    reason = "браузер перезапускается"
                elif isinstance(e, TimeoutError) and limit.expired():
                    reason = "timeout"
                else:
                    reason = str(e).split("\n")[0].split(" at ")[0][:200] or type(e).__name__
                log.info("Страница объявления не загрузилась (%s) — закрываю вкладку проверок", reason)
                await self._drop_check_page(page)
                raise Unavailable(reason) from e
            finally:
                self._next_check = time.monotonic() + random.uniform(*PAGE_PAUSE)
        if is_blocked(title, html):
            raise Blocked(title)
        self.note_login(html)
        return html

    async def _check_tab(self):
        if not self._ctx:
            raise Unavailable("браузер перезапускается")
        page = self._check_page
        if page is None or page not in self._ctx.pages:
            self._kept.discard(page)
            page, referer = await self._tab(True)
            self._kept.add(page)
            self._check_page = page
            await page.route("**/*", self._skip_heavy)
            return page, referer
        main = await self._page()
        return page, main.url if main.url.startswith(BASE) else None

    async def _drop_check_page(self, page) -> None:
        page = page or self._check_page
        if page is None:
            return
        if page is self._check_page:
            self._check_page = None
        self._kept.discard(page)
        with suppress(Exception):
            await asyncio.wait_for(page.close(), CLOSE_TIMEOUT)

    @staticmethod
    async def _browse(page):
        try:
            await page.mouse.move(random.randint(200, 1100), random.randint(150, 700), steps=random.randint(3, 8))
            await page.mouse.wheel(0, random.randint(300, 900))
        except Exception:
            pass

    @staticmethod
    async def _wait_ready(page, url: str, timeout: int = 15000):
        ready = SEARCH_READY if SEARCH_PATH in url else ITEM_READY
        try:
            await page.wait_for_selector(f"{ready}, {BLOCK_READY}", timeout=timeout)
        except Exception:
            pass

    @classmethod
    async def _pass_check(cls, page, url: str, html: str, title: str) -> tuple[str, str]:
        if not is_security_check(title):
            return html, title
        log.info("Авито показал «проверку безопасности» — жду, пока страница пройдёт её сама")
        for _ in range(POW_PASS_SEC * 2):
            await asyncio.sleep(0.5)
            with suppress(Exception):
                if not is_security_check(await page.title()):
                    break
        await cls._wait_ready(page, url, CHECK_READY_TIMEOUT)
        html, title = await cls._snapshot(page)
        log.info("Проверка безопасности Авито %s", "не пройдена" if is_blocked(title, html) else "пройдена")
        return html, title

    @staticmethod
    async def _snapshot(page) -> tuple[str, str]:
        for _ in range(3):
            try:
                return await page.content(), await page.title()
            except Exception as e:
                if "navigating" not in str(e):
                    raise
                await page.wait_for_load_state("domcontentloaded", timeout=30000)
        return await page.content(), await page.title()


async def download_photos(urls: list[str], limit: int) -> list[bytes]:
    async with httpx.AsyncClient(timeout=20, trust_env=False,
                                 headers={"User-Agent": "Mozilla/5.0", "Accept": "image/jpeg"}) as c:
        async def one(u: str) -> bytes | None:
            body = bytearray()
            try:
                async with c.stream("GET", u) as r:
                    size = r.headers.get("Content-Length", "")
                    if r.status_code != 200 or size.isdigit() and int(size) > PHOTO_MAX:
                        return None
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > PHOTO_MAX:
                            return None
            except (httpx.HTTPError, httpx.InvalidURL):
                return None
            return bytes(body) if body.startswith(JPEG) else None

        results = await asyncio.gather(*(one(u) for u in [u for u in urls if https_on(u, PHOTO_HOST)][:limit]))
    return [r for r in results if r]


async def _ipinfo(proxy: str | None) -> dict:
    async with httpx.AsyncClient(timeout=15, trust_env=False, proxy=proxy) as c:
        return (await c.get("https://ipinfo.io/json")).json()


async def direct_ip_info(proxy: str | None = None) -> str:
    try:
        d = await _ipinfo(proxy)
        return f"{d.get('country', '?')} {d.get('org', '')} {d.get('ip', '')}".strip()
    except Exception as e:
        return f"? ({type(e).__name__})"


async def proxy_alive(proxy: str | None, timeout: float) -> bool:
    async def once() -> bool:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False, proxy=proxy) as c:
            await c.get(PROBE_URL)
        return True

    for _ in range(PROBE_TRIES):
        try:
            return await asyncio.wait_for(once(), timeout + 1)
        except Exception:
            continue
    return False


async def exit_ip(proxy: str | None = None) -> str | None:
    try:
        return (await _ipinfo(proxy)).get("ip")
    except Exception:
        return None
