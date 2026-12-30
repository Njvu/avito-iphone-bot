import asyncio
import base64
import hashlib
import logging
import re
import secrets
import socket
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from urllib.parse import urlsplit

from aiohttp import web
from playwright.async_api import Error as BrowserError

from bot.avito import Avito
from bot.i18n import english, tr
from bot.lang_en import REMOTE_PAGE
from bot.proxies import own_proxies

log = logging.getLogger(__name__)

COOKIE = "rc_session"
LOOPBACK = {"127.0.0.1", "localhost"}
COORD_MAX = 100_000
IDLE_SEC = 45
FRAME_GAP = 1 / 15
ACK_WAIT_SEC = 5
KEEPALIVE_SEC = 10
BUSY_PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Ссылка уже открыта · iPhone Finder</title>
<style>html,body{margin:0;min-height:100%;background:#000;color:#f2f4fa;font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,system-ui,sans-serif}
.box{max-width:520px;margin:0 auto;padding:48px 20px;text-align:center}h2{margin:0 0 10px;font-size:21px}p{margin:0;color:#8f9bb8}</style>
</head><body><div class="box"><h2>Ссылка уже открыта</h2>
<p>Браузер бота сейчас открыт на другом устройстве. Закройте его там или подождите минуту и обновите страницу.</p></div></body></html>"""

PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="robots" content="noindex">
<title>Капча Авито · iPhone Finder</title>
<style>
:root{--bg:#000;--card:rgba(18,19,24,.92);--line:rgba(220,230,255,.22);--text:#f2f4fa;--muted:#8f9bb8;--silver:linear-gradient(180deg,#f4f6fb,#aab2c4)}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%;background:radial-gradient(1200px 600px at 50% -10%,#141826 0,#000 60%) fixed,#000;color:var(--text);font:15px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,system-ui,sans-serif}
.wrap{max-width:980px;margin:0 auto;padding:max(12px,env(safe-area-inset-top)) 12px calc(150px + env(safe-area-inset-bottom))}
.top{display:flex;align-items:center;gap:10px;margin:4px 2px 12px}
.logo{font-weight:800;font-size:19px;letter-spacing:.2px}
.logo span{background:var(--silver);-webkit-background-clip:text;background-clip:text;color:transparent}
.pill{margin-left:auto;display:inline-flex;align-items:center;gap:7px;padding:5px 11px;border:1px solid var(--line);border-radius:999px;font-size:12px;color:var(--muted);white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:#dfe6f5;box-shadow:0 0 10px rgba(223,230,245,.8);animation:p 1.4s ease-in-out infinite}
.pill.off .dot{animation:none;background:#5d667b;box-shadow:none}
@keyframes p{50%{opacity:.35}}
.hint{margin:0 2px 12px;color:var(--muted);font-size:13.5px}
.screen{position:relative;border:1px solid var(--line);border-radius:18px;background:var(--card);padding:6px;box-shadow:0 10px 40px rgba(0,0,0,.6)}
#s{display:block;margin:0 auto;max-width:100%;max-height:calc(100vh - 260px);min-height:120px;border-radius:12px;touch-action:none;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none;cursor:crosshair;background:#0b0c10}
.wait{position:absolute;inset:6px;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:14px;pointer-events:none}
.bar{position:fixed;left:0;right:0;bottom:0;padding:10px 12px calc(10px + env(safe-area-inset-bottom));background:rgba(0,0,0,.88);border-top:1px solid var(--line);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px)}
.bar-in{max-width:980px;margin:0 auto;display:grid;gap:8px}
.row{display:flex;gap:8px}
input{flex:1;min-width:0;height:46px;padding:0 14px;border-radius:14px;border:1px solid var(--line);background:#0d0e13;color:var(--text);font:inherit;font-size:16px;outline:none}
input:focus{border-color:rgba(235,240,255,.6)}
button{height:46px;padding:0 16px;border-radius:14px;border:1.5px solid rgba(255,255,255,.55);background:linear-gradient(180deg,rgba(40,41,48,.95),rgba(10,10,13,.95));color:#fff;font:inherit;font-weight:700;cursor:pointer;-webkit-tap-highlight-color:transparent}
button:active{transform:scale(.96)}
button.main{background:var(--silver);color:#08090c;border-color:transparent}
.keys button{flex:1}
.done{display:none;text-align:center;padding:40px 16px}
.done h2{margin:0 0 8px;font-size:22px}
.done p{margin:0;color:var(--muted)}
.note{margin:0;color:var(--muted);font-size:14px}
.note:empty{display:none}
body.closed .screen,body.closed .bar,body.closed .hint{display:none}
body.closed .done{display:block}
@media (min-width:760px){.wrap{padding-top:24px}.bar{position:sticky;bottom:12px;margin:14px auto 0;max-width:980px;border:1px solid var(--line);border-radius:18px}.wrap{padding-bottom:24px}.bar-in{grid-template-columns:1fr auto}.keys button{flex:0 0 auto}}
</style></head><body>
<div class="wrap">
  <div class="top"><div class="logo">iPhone <span>Finder</span> · капча</div><div class="pill" id="pill"><i class="dot"></i><span id="st">подключаюсь…</span></div></div>
  <p class="hint">Это экран браузера бота. Нажимайте и тяните прямо по картинке, как на сайте Авито. Текст вводите в поле снизу. Если Авито пишет «проблема с IP» — нажмите «Новый IP».</p>
  <div class="screen"><img id="s" draggable="false" alt="Экран браузера бота"><div class="wait" id="wait">Загружаю экран…</div></div>
  <div class="bar"><div class="bar-in">
    <div class="row"><input id="t" placeholder="Текст для ввода" autocomplete="off" autocapitalize="off" spellcheck="false" enterkeyhint="send"><button class="main" id="send">Ввести</button></div>
    <div class="row keys"><button id="enter">Enter</button><button id="back">Стереть</button><button id="tab">Tab</button></div>
    <div class="row keys"><button id="reload">Обновить</button><button id="newip">Новый IP</button></div>
    <p class="note" id="note"></p>
  </div></div>
  <div class="done"><h2>Готово</h2><p id="donetext">Сессия закрыта: капча решена или ссылка устарела. Окно можно закрыть.</p></div>
</div>
<script>
const path = location.pathname, base = path.endsWith("/") ? path.slice(0, -1) : path;
const img = document.getElementById("s"), st = document.getElementById("st"), pill = document.getElementById("pill"), wait = document.getElementById("wait");
let busy = false, down = false, last = 0, misses = 0;
function status(text, on) { st.textContent = text; pill.classList.toggle("off", !on); }
function finish() { over = true; clearInterval(timer); if (socket) socket.close(); document.body.classList.add("closed"); }
function refresh() {
  if (busy || live) return;
  busy = true;
  fetch(base + "/shot.jpg?" + Date.now(), {cache: "no-store", credentials: "same-origin"}).then(r => {
    if (r.ok) return r.blob().then(frame);
    if (r.status === 503) { status("браузер занят…", false); return; }
    finish();
  }).catch(() => { misses += 1; if (misses > 3) status("нет связи", false); }).finally(() => { busy = false; });
}
let timer = null, socket = null, live = false, over = false, shown = "";
function poll() { if (!timer && !over) { timer = setInterval(refresh, 700); refresh(); } }
function unpoll() { clearInterval(timer); timer = null; }
function frame(b) { const old = shown; shown = URL.createObjectURL(b); img.src = shown; if (old) URL.revokeObjectURL(old); wait.style.display = "none"; misses = 0; status("на связи", true); }
function connect() {
  if (over || typeof WebSocket === "undefined") return poll();
  let s;
  try { s = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + base + "/ws"); } catch (e) { poll(); return setTimeout(connect, 5000); }
  s.binaryType = "blob";
  socket = s;
  s.onmessage = e => { if (!live) { live = true; unpoll(); } if (e.data instanceof Blob) { frame(e.data); try { s.send("1"); } catch (err) {} } };
  s.onclose = () => { if (socket === s) { socket = null; live = false; poll(); if (!over) setTimeout(connect, 5000); } };
  s.onerror = () => { try { s.close(); } catch (e) {} };
}
poll();
connect();
function pos(e) {
  const r = img.getBoundingClientRect();
  return {x: (e.clientX - r.left) * img.naturalWidth / r.width, y: (e.clientY - r.top) * img.naturalHeight / r.height};
}
function send(body) {
  return fetch(base + "/input", {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
    .then(r => { if (r.status === 404) finish(); return r; }).catch(() => status("нет связи", false));
}
img.addEventListener("pointerdown", e => { if (!img.naturalWidth) return; e.preventDefault(); down = true; img.setPointerCapture(e.pointerId); send({type: "down", ...pos(e)}); });
img.addEventListener("pointermove", e => {
  if (!down) return;
  const now = Date.now();
  if (now - last < 40) return;
  last = now;
  send({type: "move", ...pos(e)});
});
const up = e => { if (!down) return; down = false; send({type: "up", ...pos(e)}).then(refresh); };
img.addEventListener("pointerup", up);
img.addEventListener("pointercancel", up);
img.addEventListener("contextmenu", e => e.preventDefault());
const field = document.getElementById("t");
function typeText() { const v = field.value; if (!v) return field.focus(); send({type: "text", text: v}).then(refresh); field.value = ""; }
document.getElementById("send").onclick = typeText;
field.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); typeText(); } });
document.getElementById("enter").onclick = () => send({type: "key", key: "Enter"}).then(refresh);
document.getElementById("back").onclick = () => send({type: "key", key: "Backspace"}).then(refresh);
document.getElementById("tab").onclick = () => send({type: "key", key: "Tab"}).then(refresh);
const note = document.getElementById("note"), newip = document.getElementById("newip");
document.getElementById("reload").onclick = () => send({type: "reload"}).then(refresh);
newip.onclick = () => {
  newip.disabled = true; newip.textContent = "Меняю IP…"; note.textContent = "Меняю IP, это до 30 секунд…";
  send({type: "newip"}).then(r => r && r.ok ? r.json() : null).then(d => { note.textContent = d && d.note ? d.note : "Сменить IP не удалось"; })
    .finally(() => { newip.disabled = false; newip.textContent = "Новый IP"; refresh(); });
};
</script></body></html>"""


def inline_hash(page: str, tag: str) -> str:
    body = re.search(rf"<{tag}>(.*?)</{tag}>", page, re.S).group(1)
    return f"'sha256-{base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()}'"


def in_language(page: str) -> str:
    if english():
        for source, target in REMOTE_PAGE.items():
            page = page.replace(source, target)
    return page


def policy(page: str, host: str = "") -> str:
    sockets = f" ws://{host} wss://{host}" if host else ""
    script = f"script-src {inline_hash(page, 'script')}; img-src blob:; connect-src 'self'{sockets}; " if "<script>" in page else ""
    return (f"default-src 'none'; {script}style-src {inline_hash(page, 'style')}; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'")


RENEW_EVERY_SEC = 20
UNBLOCK_TRIES = 2
NO_RENEW = "У этого браузера нет ссылки смены IP"
RENEW_BUSY = "IP уже меняется — подождите полминуты"
RENEW_FAILED = "Сменить IP не удалось — попробуйте через минуту"
RENEW_DONE = "IP сменён, страница обновлена"
UNBLOCKED = "IP был заблокирован Авито — сменила его, страница открыта."
STILL_BLOCKED = "IP заблокирован Авито, новый тоже — нажмите «Новый IP» на экране браузера."
SAFE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


def coordinate(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not -COORD_MAX <= value <= COORD_MAX:
        raise web.HTTPBadRequest()
    return float(value)


def local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


async def shut(browser: Avito) -> None:
    try:
        state = await browser.login_state()
        log.info("Второй браузер: вход в Авито — %s", {True: "есть", False: "нет"}.get(state, "проверить не удалось"))
        await browser.close()
    except Exception as e:
        log.warning("Второй браузер закрылся с ошибкой: %s", str(e).splitlines()[0][:200] if str(e) else type(e).__name__)


class RemoteControl:
    def __init__(self, avito: Avito, host: str, port: int, public_url: str = "", ttl_min: int = 15):
        self.avito, self.host, self.port, self.ttl = avito, host, port, ttl_min * 60
        self.home, self.guest = avito, None
        self.closing: set[asyncio.Task] = set()
        link_host = host if host in LOOPBACK else local_ip()
        self.urls = [u.strip().rstrip("/") for u in public_url.split(",") if u.strip()] or [f"http://{link_host}:{port}"]
        self.tunnel_url: str | None = None
        self.token: str | None = None
        self.client: str | None = None
        self.expires = 0.0
        self.seen = 0.0
        self._runner: web.AppRunner | None = None
        self.viewers: set[web.WebSocketResponse] = set()
        self.renew: Callable[[str], Awaitable[bool]] | None = None
        self.renewing = False
        self.renewed_at = float("-inf")

    async def start(self):
        app = web.Application()
        app.router.add_get("/c/{token}", self.page)
        app.router.add_get("/c/{token}/shot.jpg", self.shot)
        app.router.add_get("/c/{token}/ws", self.stream)
        app.on_shutdown.append(self.hang_up)
        app.router.add_post("/c/{token}/input", self.input)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, self.host, self.port).start()
        log.info("Страница решения капчи: %s", ", ".join(f"{u}/c/…" for u in self.urls))

    async def stop(self):
        if self._runner:
            await self._runner.cleanup()

    def drop_viewers(self) -> None:
        for ws in list(self.viewers):
            self.viewers.discard(ws)
            try:
                asyncio.get_running_loop().create_task(ws.close())
            except RuntimeError:
                pass

    async def hang_up(self, app=None) -> None:
        for ws in list(self.viewers):
            self.viewers.discard(ws)
            await ws.close()

    def bases(self) -> list[str]:
        return ([self.tunnel_url] if self.tunnel_url else []) + self.urls

    def open(self, browser: Avito | None = None, own: bool = False) -> list[str]:
        self.release()
        self.drop_viewers()
        if browser is not None:
            self.avito, self.guest = browser, browser if own else None
        self.token = secrets.token_urlsafe(18)
        self.client = None
        self.seen = 0.0
        self.expires = time.time() + self.ttl
        self.hold(self.avito)
        return [f"{u}/c/{self.token}" for u in self.bases()]

    def hold(self, browser) -> None:
        with suppress(AttributeError):
            browser.on_screen_until = time.time() + self.ttl

    async def change_ip(self, browser) -> bool:
        proxy = getattr(browser, "proxy", None)
        if self.renew is None or not proxy or not own_proxies().get(proxy):
            return False
        self.renewing, self.renewed_at = True, time.monotonic()
        try:
            return await self.renew(proxy)
        finally:
            self.renewing = False

    async def new_ip(self) -> str:
        browser = self.avito
        if self.renew is None or not own_proxies().get(getattr(browser, "proxy", None) or ""):
            return tr(NO_RENEW)
        if self.renewing or time.monotonic() - self.renewed_at < RENEW_EVERY_SEC:
            return tr(RENEW_BUSY)
        if not await self.change_ip(browser):
            return tr(RENEW_FAILED)
        await browser.remote_reload()
        return tr(RENEW_DONE)

    async def unblock(self, browser) -> str:
        for _ in range(UNBLOCK_TRIES):
            if self.renewing or not await self.change_ip(browser):
                return tr(STILL_BLOCKED)
            await browser.remote_reload()
            if not await browser.ip_blocked():
                return tr(UNBLOCKED)
        return tr(STILL_BLOCKED)

    def links(self) -> list[str]:
        if not self.token or time.time() > self.expires:
            return []
        return [f"{u}/c/{self.token}" for u in self.bases()]

    def close(self):
        self.token = None
        self.client = None
        self.drop_viewers()
        if forget := getattr(self.avito, "forget_login", None):
            forget()
        self.release()

    def release(self) -> None:
        for browser in {id(b): b for b in (self.avito, self.home)}.values():
            with suppress(AttributeError):
                browser.on_screen_until = 0.0
        guest, self.guest, self.avito = self.guest, None, self.home
        if guest is None:
            return
        task = asyncio.get_running_loop().create_task(shut(guest))
        self.closing.add(task)
        task.add_done_callback(self.closing.discard)

    def _check(self, request: web.Request, first: bool = False) -> str | None:
        token = request.match_info["token"]
        if not self.token or time.time() > self.expires or not secrets.compare_digest(token.encode(), self.token.encode()):
            raise web.HTTPNotFound()
        now = time.monotonic()
        if self.client and secrets.compare_digest(request.cookies.get(COOKIE, "").encode(), self.client.encode()):
            self.seen = now
            return None
        if not first:
            raise web.HTTPNotFound()
        if self.client and now - self.seen < IDLE_SEC:
            log.warning("Страница капчи: ссылку открыли на втором устройстве, пока первое на связи — отказ")
            busy = in_language(BUSY_PAGE)
            headers = {**SAFE_HEADERS, "Content-Security-Policy": policy(busy)}
            raise web.HTTPConflict(text=busy, content_type="text/html", headers=headers)
        if self.client:
            log.info("Страница капчи: первое устройство молчит %s с, ссылку забрало новое", round(now - self.seen))
        self.client, self.seen = secrets.token_urlsafe(18), now
        return self.client

    def secure(self, request: web.Request) -> bool:
        proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        if request.secure or proto == "https":
            return True
        host = request.host.lower()
        return {p.scheme for p in map(urlsplit, self.bases()) if p.netloc.lower() == host} == {"https"}

    async def page(self, request: web.Request):
        session = self._check(request, first=True)
        text = in_language(PAGE)
        headers = {**SAFE_HEADERS, "Content-Security-Policy": policy(text, request.host)}
        resp = web.Response(text=text, content_type="text/html", headers=headers)
        if session:
            resp.set_cookie(COOKIE, session, path=f"/c/{request.match_info['token']}", httponly=True, samesite="Strict",
                            secure=self.secure(request))
        return resp

    async def shot(self, request: web.Request):
        self._check(request)
        try:
            body = await self.avito.remote_screenshot()
        except Exception:
            return web.Response(status=503, headers=SAFE_HEADERS)
        return web.Response(body=body, content_type="image/jpeg", headers=SAFE_HEADERS)

    async def stream(self, request: web.Request):
        self._check(request)
        token, avito = self.token, self.avito
        if not token:
            raise web.HTTPNotFound()
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=4096)
        olds = list(self.viewers)
        self.viewers.clear()
        self.viewers.add(ws)
        await ws.prepare(request)
        for old in olds:
            await old.close()
        latest: list[bytes] = []
        wake, over = asyncio.Event(), asyncio.Event()
        ended = []

        def push(data: bytes) -> None:
            latest[:] = [data]
            wake.set()

        def end() -> None:
            ended.append(True)
            wake.set()
            over.set()

        stop = None
        try:
            stop = await avito.remote_stream(push, end)
            if not latest:
                with suppress(Exception):
                    push(await avito.remote_screenshot())
            reader = asyncio.ensure_future(ws.receive())
            sent, acked = 0.0, True
            while not ended and not ws.closed and self.token is not None and self.token == token and time.time() <= self.expires and ws in self.viewers:
                if acked and latest:
                    gap = sent + FRAME_GAP - time.monotonic()
                    if gap > 0:
                        await asyncio.sleep(gap)
                    data, latest[:] = latest[-1], []
                    await ws.send_bytes(data)
                    sent = self.seen = time.monotonic()
                    acked = False
                    continue
                wake.clear()
                waker = asyncio.ensure_future((wake if acked else over).wait())
                done, _ = await asyncio.wait({waker, reader},
                                             timeout=KEEPALIVE_SEC if acked else ACK_WAIT_SEC, return_when=asyncio.FIRST_COMPLETED)
                waker.cancel()
                if reader in done:
                    if reader.result().type != web.WSMsgType.TEXT:
                        break
                    acked = True
                    reader = asyncio.ensure_future(ws.receive())
                elif not done:
                    self.seen = time.monotonic()
                    acked = True
            reader.cancel()
        except Exception as e:
            log.info("Страница капчи: поток кадров остановлен: %s", type(e).__name__)
        finally:
            self.viewers.discard(ws)
            if stop:
                await stop()
            await ws.close()
        return ws

    async def input(self, request: web.Request):
        self._check(request)
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        kind = data.get("type")
        point = (coordinate(data.get("x")), coordinate(data.get("y"))) if kind in ("down", "move", "up") else None
        try:
            if point:
                await self.avito.remote_mouse(kind, *point)
            elif kind == "text":
                await self.avito.remote_type(str(data.get("text", ""))[:100])
            elif kind == "key" and data.get("key") in ("Enter", "Backspace", "Tab"):
                await self.avito.remote_key(data["key"])
            elif kind == "reload":
                await self.avito.remote_reload()
            elif kind == "newip":
                return web.json_response({"ok": True, "note": await self.new_ip()})
        except Exception as e:
            log.warning("Страница капчи: браузер не принял действие %s: %s: %s", kind, type(e).__name__, e,
                        exc_info=not isinstance(e, (BrowserError, TimeoutError)))
            return web.json_response({"ok": False}, status=503)
        return web.json_response({"ok": True})
