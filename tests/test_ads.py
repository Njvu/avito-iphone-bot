import asyncio
from datetime import datetime

import pytest

from bot import admin_groups, userbot
from test_admin_groups import ADMIN, bench, call, visit  # noqa: F401
from test_webapp import api, head  # noqa: F401

URL = "/api/admin/groups/say"


async def finish():
    await asyncio.gather(*admin_groups.mailing)


def accept(*uids):
    for uid in uids:
        userbot.users.touch(uid, "", "")
        userbot.users.accept_consent(uid, "pd", datetime(2026, 11, 16))


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_mailing_to_people_is_service_only_and_reaches_everyone_with_or_without_consent(bench, monkeypatch):
    monkeypatch.setattr("bot.admin_groups.MAIL_RATE", 10_000)
    await visit(bench.client, ADMIN)
    accept(11, 12)
    userbot.users.touch(13, "", "")
    userbot.users.db.execute("UPDATE users SET ads_off_at='2026-11-17T10:00:00' WHERE id=12")
    people = {11, 12, 13}

    def got():
        return {chat for chat, _, _ in bench.telegram.sent} & people

    status, data = await call(bench.client, "POST", URL, json={"to": "users", "text": "Работы"})
    await finish()
    assert status == 200 and got() == people and data["mail"] == "service" and "skipped" not in data
    bench.telegram.sent.clear()
    status, data = await call(bench.client, "POST", URL, json={"to": "users", "text": "Скидки", "mail": "ads"})
    assert status == 400 and data["error"] == "Выберите вид рассылки" and not got()
    status, view = await call(bench.client, "GET", "/api/admin/groups/status")
    assert "ads" not in view and view["users"] >= 3
    assert admin_groups.MAIL_KINDS == ("service",)


def test_admin_page_has_no_ads_choice():
    script = (userbot.Path(__file__).parent.parent / "webapp" / "admin-groups.js").read_text(encoding="utf-8")
    assert "groups-say-mail" not in script and "Реклама и акции" not in script and "skipped" not in script
    assert "Рекламу не рассылаем" in script
