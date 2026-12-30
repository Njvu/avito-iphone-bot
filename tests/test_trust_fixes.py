import asyncio
import base64
import hashlib
import logging
import re
from pathlib import Path

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

import bot.avito as avito
import bot.monitor as mon
import bot.remote as remote
from bot import audit, userbot, webapp
from bot.catalog import parse_catalog
from bot.config import settings
from bot.db import Store
from bot.parser import parse_search
from bot.remote import RemoteControl
from test_monitor import FakeAvito, FakeBot
from test_remote import FakeAvito as ScreenAvito
from test_support import desk  # noqa: F401
from test_webapp import api, head  # noqa: F401

ROOT = Path(__file__).parent.parent
NET = "2001:db8:1:2::/64"


def test_ipv6_neighbours_share_one_key_and_ipv4_stays_exact():
    assert audit.ip_key("2001:db8:1:2:aaaa::1") == audit.ip_key("2001:DB8:1:2:ffff:ffff:ffff:ffff") == NET
    assert audit.ip_key("2001:db8:1:3::1") == "2001:db8:1:3::/64"
    assert audit.ip_key("203.0.113.7") == "203.0.113.7" and audit.ip_key("::ffff:203.0.113.7") == "203.0.113.7"
    assert audit.ip_key("") == "" and audit.ip_key("не адрес") == "не адрес"


def test_ip_gate_counts_a_whole_ipv6_64_as_one_address():
    gate = webapp.IpGate(3, 60.0)
    assert [gate.wait(f"2001:db8:1:2::{i:x}", 100.0) for i in range(1, 5)][:3] == [0, 0, 0]
    assert gate.wait("2001:db8:1:2:dead:beef::1", 100.0) > 0
    assert gate.wait("2001:db8:1:3::1", 100.0) == 0
    assert [gate.wait(f"203.0.113.{i}", 100.0) for i in range(1, 6)] == [0] * 5


@pytest.mark.asyncio
async def test_promo_guessing_from_one_ipv6_64_is_limited_as_one_address(desk):
    client, _, _ = desk
    b = userbot.billing
    b.set_sales_open(True)
    b.add_promo("REALGIFT", 0, 0, None, 3)
    n = 0
    for uid in (11, 12, 13):
        for _ in range(10):
            n += 1
            r = await client.post("/api/promo/redeem", headers={**head(uid), "X-Forwarded-For": f"2001:db8:1:2::{n:x}"},
                                  json={"code": "WRONG"})
            assert r.status == 400
    same = await client.post("/api/promo/redeem", headers={**head(14), "X-Forwarded-For": "2001:db8:1:2:ffff::1"},
                             json={"code": "REALGIFT"})
    assert same.status == 400 and "через час" in (await same.json())["error"] and b.get(14) is None
    other = await client.post("/api/promo/redeem", headers={**head(15), "X-Forwarded-For": "2001:db8:1:3::1"},
                              json={"code": "REALGIFT"})
    assert other.status == 200 and b.get(15)


def test_security_throttle_counts_an_ipv6_64_together(monkeypatch):
    monkeypatch.setattr(audit, "bursts", audit.Bursts())
    monkeypatch.setattr(audit, "db", None)

    async def go():
        for i in range(1, 6):
            await audit.security(None, "Вход в приложение отклонён", None, f"2001:db8:1:2::{i:x}", "GET /api/me", "401", {})
        await audit.security(None, "Вход в приложение отклонён", None, "203.0.113.7", "GET /api/me", "401", {})

    asyncio.run(go())
    assert audit.bursts.count(("ip", NET)) == 5 and audit.bursts.count(("ip", "203.0.113.7")) == 1
    assert not any(key[1].startswith("2001:db8:1:2::") and key[1] != NET for key in audit.bursts.hits)


def inline_hash(tag, page):
    body = re.search(rf"<{tag}>(.*?)</{tag}>", page, re.S).group(1)
    return f"'sha256-{base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()}'"


def captcha_request(rc, token, cookie=""):
    headers = {"Host": "127.0.0.1:1", **({"Cookie": f"{remote.COOKIE}={cookie}"} if cookie else {})}
    return make_mocked_request("GET", f"/c/{token}", headers=headers, match_info={"token": token})


def test_captcha_page_is_served_with_strict_headers():
    rc = RemoteControl(ScreenAvito(), "127.0.0.1", 1, "http://127.0.0.1:1")
    token = rc.open()[0].rsplit("/", 1)[1]
    page = asyncio.run(rc.page(captcha_request(rc, token)))
    h = page.headers
    assert h["Referrer-Policy"] == "no-referrer" and h["X-Content-Type-Options"] == "nosniff" and h["Cache-Control"] == "no-store"
    csp = [part.strip() for part in h["Content-Security-Policy"].split(";")]
    assert csp == ["default-src 'none'", f"script-src {inline_hash('script', remote.PAGE)}", "img-src blob:", "connect-src 'self' ws://127.0.0.1:1 wss://127.0.0.1:1",
                   f"style-src {inline_hash('style', remote.PAGE)}", "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'"]
    assert "style=" not in remote.PAGE and remote.PAGE.count("<script") == 1 and remote.PAGE.count("<style") == 1
    with pytest.raises(web.HTTPConflict) as busy:
        asyncio.run(rc.page(captcha_request(rc, token)))
    h = busy.value.headers
    assert "frame-ancestors 'none'" in h["Content-Security-Policy"] and inline_hash("style", remote.BUSY_PAGE) in h["Content-Security-Policy"]
    assert "script-src" not in h["Content-Security-Policy"] and h["Referrer-Policy"] == "no-referrer"
    assert h["X-Content-Type-Options"] == "nosniff" and h["Cache-Control"] == "no-store"
    shot = asyncio.run(rc.shot(captcha_request(rc, token, rc.client)))
    assert shot.headers["X-Content-Type-Options"] == "nosniff" and shot.headers["Cache-Control"] == "no-store"


def test_unit_file_points_to_the_domain_and_limits_memory():
    text = (ROOT / "deploy" / "avito-bot.service").read_bytes().decode()
    assert "\r" not in text and "sslip.io" not in text and "176-124" not in text
    service = text.split("[Service]", 1)[1].split("\n[", 1)[0].splitlines()
    assert "Environment=PUBLIC_URL=https://example.com" in service
    assert "MemoryMax=6G" in service and "MemoryHigh=5G" in service


ITEM = ('<div data-marker="item" data-item-id="{cid}"><a data-marker="item-title" href="{href}">iPhone 15 Pro 128</a>'
        '<meta itemprop="price" content="50000"></div>')


def test_search_and_catalog_keep_only_https_avito_links():
    good = ("/krasnodar/telefony/iphone_15_pro_1", "https://www.avito.ru/krasnodar/telefony/iphone_15_pro_2",
            "https://m.avito.ru/krasnodar/telefony/iphone_15_pro_3")
    bad = ("https://evil.com/krasnodar/telefony/x_4", "//evil.com/krasnodar/telefony/x_5", "http://www.avito.ru/krasnodar/telefony/x_6",
           "https://www.avito.ru.evil.com/krasnodar/telefony/x_7", "https://u@www.avito.ru/krasnodar/telefony/x_8",
           "https://www.avito.ru:8443/krasnodar/telefony/x_9", "https://evilavito.ru/krasnodar/telefony/x_10")
    html = "".join(ITEM.format(cid=i, href=href) for i, href in enumerate((*good, *bad)))
    cards = parse_search(html)
    assert [c.id for c in cards] == ["0", "1", "2"]
    assert all(re.fullmatch(r"https://(www|m)\.avito\.ru/krasnodar/telefony/iphone_15_pro_\d", c.url) for c in cards)
    items = [{"type": "item", "id": i, "urlPath": path} for i, path in
             enumerate(("/krasnodar/telefony/a_1", "@evil.com/x_2", ".evil.com/x_3", "evil/x_4", 5, None), 1)]
    assert [(c.id, c.url) for c in parse_catalog({"catalog": {"items": items}})] == [("1", "https://www.avito.ru/krasnodar/telefony/a_1")]


JPEG = b"\xff\xd8\xff" + b"0" * 100


def photo_server(monkeypatch):
    real, asked, pulled = httpx.AsyncClient, [], []

    async def endless():
        for _ in range(12):
            pulled.append(1)
            yield b"\xff\xd8\xff" + b"0" * (1024 * 1024)

    def handle(request):
        asked.append(str(request.url))
        if request.url.path == "/declared.jpg":
            return httpx.Response(200, content=b"\xff\xd8\xff" + b"0" * (avito.PHOTO_MAX + 1))
        if request.url.path == "/stream.jpg":
            return httpx.Response(200, content=endless())
        return httpx.Response(200, content=JPEG)

    monkeypatch.setattr(avito.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    return asked, pulled


def test_photos_come_only_from_avito_image_hosts(monkeypatch):
    asked, _ = photo_server(monkeypatch)
    bad = ["http://10.img.avito.st/a.jpg", "https://evil.com/a.jpg", "https://10.img.avito.st.evil.com/a.jpg",
           "https://u@10.img.avito.st/a.jpg", "https://10.img.avito.st:8443/a.jpg", "https://127.0.0.1/a.jpg",
           "https://[::1]/a.jpg", "file:///etc/passwd", None, 7]
    good = ["https://10.img.avito.st/image/1/a.jpg", "https://c60.img.avito.st/image/1/b.jpg", "https://www.avito.ru/c.jpg"]
    photos = asyncio.run(avito.download_photos([*bad, *good], 3))
    assert photos == [JPEG] * 3 and sorted(asked) == sorted(good)


def test_photo_over_eight_megabytes_is_skipped_without_reading_it_all(monkeypatch):
    asked, pulled = photo_server(monkeypatch)
    urls = ["https://10.img.avito.st/declared.jpg", "https://10.img.avito.st/stream.jpg", "https://10.img.avito.st/ok.jpg"]
    assert asyncio.run(avito.download_photos(urls, 3)) == [JPEG] and len(asked) == 3
    assert avito.PHOTO_MAX == 8 * 1024 * 1024 and len(pulled) <= 9


def test_fixture_photos_still_pass_the_host_check():
    html = (ROOT / "tests" / "fixtures" / "search_stavropol.html").read_text(encoding="utf-8")
    photos = [p for c in parse_search(html) for p in c.photos]
    assert photos and all(avito.https_on(p, avito.PHOTO_HOST) for p in photos)


class Link:
    response = None

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url):
        return Link.response


@pytest.mark.parametrize("response, word", [
    (httpx.Response(500, text="<html>key=SECRET-TOKEN-123 internal trace</html>"), "статус нет"),
    (httpx.Response(200, json={"status": "error", "message": "key SECRET-TOKEN-123 is busy"}), "статус error"),
    (httpx.Response(200, json={"status": "SECRET-TOKEN-123 <b>x</b>"}), "статус непонятный"),
    (httpx.Response(429, json=["SECRET-TOKEN-123"]), "статус нет"),
], ids=["html", "error", "odd-status", "list"])
def test_change_ip_failure_logs_only_status_never_the_body(tmp_path, monkeypatch, caplog, response, word):
    Link.response = response
    monkeypatch.setattr(mon.httpx, "AsyncClient", Link)
    monkeypatch.setattr(settings, "proxy_url", "http://u:p@1.2.3.4:8000")
    monkeypatch.setattr(settings, "proxy_rotate_url", "https://proxy.example/rotate?key=1")
    m = mon.Monitor(FakeBot(), Store(tmp_path / "t.sqlite"), FakeAvito())
    with caplog.at_level(logging.INFO, logger="bot.monitor"):
        caplog.clear()
        assert not asyncio.run(m._call_link(settings.proxy_url))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert f"HTTP {response.status_code}, {word}" in text and "SECRET" not in text and "<" not in text
