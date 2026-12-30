import asyncio
import csv
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from bot import admin_groups, control, userbot
from bot.config import CITY_NAME, REGIONS, settings
from bot.db import Store
from bot.evaluation import city_gap
from test_webapp import api, head  # noqa: F401

ADMIN, OTHER_ADMIN = 99, 55
DEAD = 57
HTML_OPTIONS = {"parse_mode": "HTML", "disable_web_page_preview": True}
ROWS = [("13", 128, "Хорошее", 20000, 30000, 20100, 30100), ("14", 256, "Отличное", 30000, 40000, 30000, 40000)]


class Telegram:
    def __init__(self):
        self.sent, self.dead = [], {DEAD}

    async def send_message(self, chat_id, text, **options):
        if chat_id in self.dead:
            raise RuntimeError("bot was kicked")
        self.sent.append((chat_id, text, options))


class Experiment:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.id, self.minutes = "1234567890", 20
        self.gate, self.error = asyncio.Event(), None

    async def run(self):
        await self.gate.wait()
        if self.error:
            raise self.error
        return "итог <ok> & готово"

    def summary(self):
        return "сводка <1>"


class Evaluation:
    def __init__(self):
        self.cities, self.gate = [], asyncio.Event()

    async def compare_cities(self, city):
        self.cities.append(city)
        await self.gate.wait()
        return ROWS


@pytest.fixture
def bench(api, tmp_path, monkeypatch):
    client, app, _ = api
    store = Store(tmp_path / "t.sqlite")
    monitor = SimpleNamespace(avito="avito", evaluation=Evaluation())
    context = SimpleNamespace(store=store, monitor=monitor, race=None, probe=None, scan=None, compare=None)
    telegram, made = Telegram(), []

    def build(*args, **kwargs):
        made.append(Experiment(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(control, "ctx", context, raising=False)
    monkeypatch.setattr(settings, "admin_ids", {ADMIN})
    monkeypatch.setattr(control, "compare_file", lambda city: tmp_path / f"compare_{city}.csv")
    monkeypatch.setattr(admin_groups, "runs", {})
    monkeypatch.setattr(admin_groups, "search_url", lambda region: f"search:{region}")
    for name in ("PageRace", "ListingProbe", "RussiaScan"):
        monkeypatch.setattr(admin_groups, name, build)
    monkeypatch.setattr(app.bot, "send_message", telegram.send_message, raising=False)
    return SimpleNamespace(client=client, context=context, store=store, telegram=telegram, made=made, tmp=tmp_path)


async def visit(client, *uids):
    for uid in uids:
        await client.get("/api/me", headers=head(uid))
        userbot.users.touch(uid, "Имя", "nick", False)


async def call(client, method, path, uid=ADMIN, **kwargs):
    response = await client.request(method, path, headers=head(uid), **kwargs)
    return response.status, await response.json()


def experiment(data, key):
    return next(item for item in data["experiments"] if item["key"] == key)


@pytest.mark.asyncio
async def test_mailing_status_counts_recipients_without_group_chats(bench):
    await visit(bench.client, 1, ADMIN)
    bench.store.add_admin(OTHER_ADMIN, "Второй")
    status, data = await call(bench.client, "GET", "/api/admin/groups/status")
    assert status == 200 and data["owner"] is True and data["admins"] == 1
    assert set(data) == {"owner", "admins", "users"}
    assert (await call(bench.client, "GET", "/api/admin/groups/status", uid=1))[0] == 403


@pytest.mark.asyncio
async def test_group_chat_routes_are_gone(bench):
    await visit(bench.client, ADMIN)
    for method, path in (("POST", "/api/admin/groups/chats"), ("DELETE", f"/api/admin/groups/chats/{-1005550001}"),
                         ("POST", "/api/admin/groups/live")):
        response = await bench.client.request(method, path, headers=head(ADMIN), json={"chat": "-1001234567890"})
        assert response.status in (404, 405), path
    status, data = await call(bench.client, "POST", "/api/admin/groups/say", json={"to": "groups", "text": "Привет"})
    assert status == 400 and not bench.telegram.sent


@pytest.mark.asyncio
async def test_lab_is_for_owners_only_but_mailing_status_stays_for_admins(bench, monkeypatch):
    await visit(bench.client, ADMIN)
    monkeypatch.setattr(settings, "admin_ids", {7})
    for method, path, body in (("GET", "/api/admin/lab/status", None), ("POST", "/api/admin/lab/race", {"minutes": 10}),
                               ("POST", "/api/admin/lab/probe", {"url": "https://www.avito.ru/krasnodar/telefony/x_1234567890"}),
                               ("POST", "/api/admin/lab/scan", {"minutes": 10}), ("POST", "/api/admin/lab/compare", {})):
        status, data = await call(bench.client, method, path, json=body)
        assert status == 403 and "владельцев" in data["error"], path
        assert (await bench.client.request(method, path, json=body)).status == 401, path
    assert not bench.made and not bench.context.monitor.evaluation.cities
    assert bench.context.race is bench.context.scan is bench.context.probe is bench.context.compare is None
    status, data = await call(bench.client, "GET", "/api/admin/groups/status")
    assert status == 200 and data["owner"] is False


@pytest.mark.asyncio
async def test_say_is_for_owners_and_reports_what_was_delivered(bench, monkeypatch):
    await visit(bench.client, 1, ADMIN)
    bench.store.add_admin(OTHER_ADMIN, "Второй")
    bench.store.add_admin(DEAD, "Недоступный")
    url = "/api/admin/groups/say"
    status, data = await call(bench.client, "POST", url, json={"to": "admins", "text": "  Собрание в 18:00  "})
    assert status == 200 and data == {"to": "admins", "delivered": 1, "total": 2, "failed": [DEAD], "kind": "text"}
    assert bench.telegram.sent == [(OTHER_ADMIN, "Собрание в 18:00", {})]
    for bad in ({"to": "all", "text": "x"}, {"to": "admins", "text": ""}, {"to": "admins", "text": "   "}, {"text": "x"},
                {"to": "admins", "text": 123}, {"to": ["admins"], "text": "x"}, {"to": "admins", "text": "я" * 4097}):
        assert (await call(bench.client, "POST", url, json=bad))[0] == 400, bad
    bench.store.remove_admin(OTHER_ADMIN)
    bench.store.remove_admin(DEAD)
    status, data = await call(bench.client, "POST", url, json={"to": "admins", "text": "x"})
    assert status == 400 and "Некому отправить" in data["error"]
    assert len(bench.telegram.sent) == 1
    monkeypatch.setattr(settings, "admin_ids", {7})
    assert (await call(bench.client, "POST", url, json={"to": "admins", "text": "Привет"}))[0] == 403
    assert (await call(bench.client, "GET", "/api/admin/groups/status"))[1]["owner"] is False
    assert (await call(bench.client, "POST", url, uid=1, json={"to": "admins", "text": "Привет"}))[0] == 403
    assert len(bench.telegram.sent) == 1


@pytest.mark.asyncio
async def test_race_runs_once_and_reports_to_the_admin_chat(bench):
    await visit(bench.client, ADMIN)
    status, data = await call(bench.client, "GET", "/api/admin/lab/status")
    assert status == 200 and not any(item["running"] for item in data["experiments"]) and data["city"] == CITY_NAME
    for bad in (4, 121, "30", True, 7.5):
        assert (await call(bench.client, "POST", "/api/admin/lab/race", json={"minutes": bad}))[0] == 400, bad
    assert not bench.made
    status, data = await call(bench.client, "POST", "/api/admin/lab/race", json={"minutes": 10})
    race = experiment(data, "race")
    assert status == 200 and "10 мин" in data["notice"] and race["running"] and race["source"] == "app" and race["mine"]
    started, ends = datetime.fromisoformat(race["started_at"]), datetime.fromisoformat(race["ends_at"])
    assert ends - started == timedelta(minutes=10) and race["detail"] == "10 мин"
    assert bench.made[0].args == ("avito", bench.store, f"search:{next(iter(REGIONS))}", 10)
    status, data = await call(bench.client, "POST", "/api/admin/lab/race", json={"minutes": 10})
    assert status == 400 and "уже идёт" in data["error"] and len(bench.made) == 1
    bench.made[0].gate.set()
    await bench.context.race
    assert bench.telegram.sent == [(ADMIN, "итог &lt;ok&gt; &amp; готово", HTML_OPTIONS)]
    assert not experiment((await call(bench.client, "GET", "/api/admin/lab/status"))[1], "race")["running"]
    assert (await call(bench.client, "POST", "/api/admin/lab/race", json={}))[0] == 200 and bench.made[1].args[3] == 30
    bench.made[1].gate.set()
    await bench.context.race


@pytest.mark.asyncio
async def test_probe_checks_the_link_and_sends_the_summary_when_it_breaks(bench):
    await visit(bench.client, ADMIN)
    url = "/api/admin/lab/probe"
    for bad in ("http://www.avito.ru/krasnodar/telefony/iphone_1234567890", "https://evil.ru/x_1234567890",
                "https://www.avito.ru/krasnodar/telefony/iphone", 5, None, "https://www.avito.ru/" + "a" * 600 + "_1234567890"):
        assert (await call(bench.client, "POST", url, json={"url": bad}))[0] == 400, bad
    status, data = await call(bench.client, "POST", url, json={"url": " https://www.avito.ru/krasnodar/telefony/iphone_13_1234567890?context=x "})
    probe = experiment(data, "probe")
    assert status == 200 and probe["detail"] == "объявление 1234567890" and "1234567890" in data["notice"]
    assert datetime.fromisoformat(probe["ends_at"]) - datetime.fromisoformat(probe["started_at"]) == timedelta(minutes=20)
    assert bench.made[0].args == ("avito", bench.store, "https://www.avito.ru/krasnodar/telefony/iphone_13_1234567890")
    assert (await call(bench.client, "POST", url, json={"url": "https://www.avito.ru/x_1234567891"}))[0] == 400
    bench.made[0].error = RuntimeError("вкладка <закрылась>")
    bench.made[0].gate.set()
    await bench.context.probe
    (chat, text, options), = bench.telegram.sent
    assert chat == ADMIN and options == HTML_OPTIONS
    assert text == "⚠️ Проверка прервалась: вкладка &lt;закрылась&gt;\n\nсводка &lt;1&gt;"


@pytest.mark.asyncio
async def test_scan_refuses_while_search_is_paused_and_passes_the_sellers(bench):
    await visit(bench.client, ADMIN)
    url = "/api/admin/lab/scan"
    bench.store.set_state("paused", "1")
    status, data = await call(bench.client, "POST", url, json={"minutes": 15})
    assert status == 400 and "на паузе" in data["error"] and not bench.made
    assert (await call(bench.client, "GET", "/api/admin/lab/status"))[1]["paused"] is True
    bench.store.set_state("paused", "0")
    assert (await call(bench.client, "POST", url, json={"minutes": 15, "all": "yes"}))[0] == 400
    status, data = await call(bench.client, "POST", url, json={"minutes": 15, "all": True})
    assert status == 200 and experiment(data, "scan")["detail"] == "15 мин, частников и компаний"
    assert bench.made[0].args == (bench.context.monitor, 15) and bench.made[0].kwargs == {"private": False}
    assert (await call(bench.client, "POST", url, json={}))[0] == 400
    bench.made[0].gate.set()
    await bench.context.scan
    assert bench.telegram.sent[-1][1] == "итог &lt;ok&gt; &amp; готово"
    assert (await call(bench.client, "POST", url, json={}))[0] == 200
    assert bench.made[1].args == (bench.context.monitor, 30) and bench.made[1].kwargs == {"private": True}
    bench.made[1].gate.set()
    await bench.context.scan


@pytest.mark.asyncio
async def test_compare_city_writes_the_table_and_sends_the_verdict(bench):
    await visit(bench.client, ADMIN)
    url, evaluation = "/api/admin/lab/compare", bench.context.monitor.evaluation
    for bad in ("123", "а" * 41, 5, "<b>Сочи</b>", ["Сочи"]):
        assert (await call(bench.client, "POST", url, json={"city": bad}))[0] == 400, bad
    status, data = await call(bench.client, "POST", url, json={"city": "  "})
    compare = experiment(data, "compare")
    assert status == 200 and compare["detail"] == f"{CITY_NAME} ↔ Москва" and compare["ends_at"] is None
    assert (await call(bench.client, "POST", url, json={"city": "Сочи"}))[0] == 400
    await asyncio.sleep(0)
    assert evaluation.cities == ["Москва"]
    evaluation.gate.set()
    await bench.context.compare
    assert bench.telegram.sent == [(ADMIN, control.compare_text("Москва", ROWS, city_gap(ROWS)), HTML_OPTIONS)]
    with (bench.tmp / "compare_Москва.csv").open(encoding="utf-8") as f:
        table = list(csv.reader(f))
    assert table[0][-1] == "Москва max" and table[1] == ["13", "128", "Хорошее", "20000", "30000", "20100", "30100"]
    assert (await call(bench.client, "POST", url, json={"city": " Ростов-на-Дону "}))[0] == 200
    await bench.context.compare
    assert evaluation.cities[-1] == "Ростов-на-Дону"


@pytest.mark.asyncio
async def test_lab_shows_experiments_started_from_the_chat(bench):
    await visit(bench.client, ADMIN)
    bench.context.compare = asyncio.create_task(asyncio.Event().wait())
    try:
        status, data = await call(bench.client, "GET", "/api/admin/lab/status")
        compare = experiment(data, "compare")
        assert status == 200 and compare["running"] and compare["source"] == "chat" and not compare["mine"]
        assert compare["started_at"] is None and compare["detail"] == ""
        status, data = await call(bench.client, "POST", "/api/admin/lab/compare", json={})
        assert status == 400 and "уже идёт" in data["error"]
    finally:
        bench.context.compare.cancel()


class Uploads:
    def __init__(self):
        self.sent = []

    def reply(self, kind, chat, payload, caption):
        name = getattr(payload, "filename", payload)
        self.sent.append((kind, chat, name, caption))
        file = SimpleNamespace(file_id=f"{kind}-id")
        return SimpleNamespace(photo=[file], video=file, document=file)

    async def send_photo(self, chat, payload, caption=None, **kwargs):
        return self.reply("photo", chat, payload, caption)

    async def send_video(self, chat, payload, caption=None, **kwargs):
        return self.reply("video", chat, payload, caption)

    async def send_document(self, chat, payload, caption=None, **kwargs):
        return self.reply("document", chat, payload, caption)


@pytest.mark.asyncio
async def test_say_sends_photo_video_or_file_uploading_once(bench, monkeypatch):
    from aiohttp import FormData
    uploads = Uploads()
    for name in ("send_photo", "send_video", "send_document"):
        monkeypatch.setattr(bench.client.app[admin_groups.adminapi.BOT], name, getattr(uploads, name), raising=False)
    await visit(bench.client, ADMIN)
    bench.store.add_admin(OTHER_ADMIN, "Второй")
    bench.store.add_admin(56, "Третий")

    def form(name, kind, data, text="Новинка"):
        body = FormData()
        body.add_field("to", "admins")
        body.add_field("text", text)
        body.add_field("file", data, filename=name, content_type=kind)
        return body

    status, data = await call(bench.client, "POST", "/api/admin/groups/say", data=form("../x/фото.jpg", "image/jpeg", b"\xff\xd8\xff" + b"0" * 100))
    assert status == 200 and data["kind"] == "photo" and data["delivered"] == 2
    assert uploads.sent == [("photo", OTHER_ADMIN, "фото.jpg", "Новинка"), ("photo", 56, "photo-id", "Новинка")]
    status, data = await call(bench.client, "POST", "/api/admin/groups/say", data=form("clip.mp4", "video/mp4", b"v" * 50, ""))
    assert data["kind"] == "video" and uploads.sent[-1] == ("video", 56, "video-id", None)
    status, data = await call(bench.client, "POST", "/api/admin/groups/say", data=form("price.xlsx", "application/vnd.ms-excel", b"x" * 10))
    assert data["kind"] == "document"
    status, data = await call(bench.client, "POST", "/api/admin/groups/say", data=form("a.jpg", "image/jpeg", b"1", "x" * 1100))
    assert status == 400 and "1024" in data["error"]
    monkeypatch.setattr(admin_groups, "UPLOAD_MAX", 1000)
    status, data = await call(bench.client, "POST", "/api/admin/groups/say", data=form("big.zip", "application/zip", b"z" * 2000))
    assert status == 400 and "20 МБ" in data["error"]
    assert (await call(bench.client, "POST", "/api/admin/groups/say", uid=OTHER_ADMIN, data=form("a.jpg", "image/jpeg", b"1")))[0] in (401, 403)
