import json
import sqlite3
from datetime import datetime

import pytest

from bot import consent, userbot
from bot.config import settings
from bot.matching import Filters
from bot.users import Users
from test_userbot import Message, run, store  # noqa: F401
from test_webapp import api, head  # noqa: F401

PD = consent.KINDS["pd"]
CLOSED = {"error": consent.NEEDED, "consent": True}
GATED = (("POST", "/api/stock"), ("POST", "/api/invoice"), ("POST", "/api/payment"))
OPEN = ("/api/stock", "/api/deals", "/api/support")
FREE = ("/api/me", "/api/options", "/api/searches", "/api/blocked", "/api/market?model=13")


@pytest.mark.asks_consent
def test_consent_time_is_kept_from_the_first_press(store):
    store.touch(1, "Имя", "nick")
    first, later = datetime(2026, 11, 16, 20, 0), datetime(2026, 11, 17, 9, 0)
    assert store.accept_consent(1, "pd", first) and not store.accept_consent(1, "pd", later)
    assert store.consents(1) == {"pd": "2026-11-16T20:00:00"} and store.consented(1)
    assert store.consents(404) == {"pd": None} and not store.consented(404)
    for kind in ("mail", "ads"):
        with pytest.raises(ValueError):
            store.accept_consent(1, kind, first)
    assert set(consent.KINDS) == {"pd"} and PD == "Принимаю согласие с политикой обработки персональных данных"


@pytest.mark.asks_consent
def test_finds_go_to_people_with_and_without_consent(store):
    for uid in (1, 2, 3):
        store.touch(uid, "Имя", "nick")
        store.db.execute("UPDATE users SET onboarded=1 WHERE id=?", (uid,))
        store.save_filters(uid, Filters(cities=frozenset({"krasnodar"})))
    store.accept_consent(1, "pd", datetime(2026, 11, 16, 20, 0))
    assert sorted(uid for uid, _, _ in store.recipients({1, 2, 3})) == [1, 2, 3]


@pytest.mark.asks_consent
def test_accepting_stores_the_current_version(store):
    store.touch(1, "Имя", "nick")
    store.accept_consent(1, "pd", datetime(2026, 11, 16, 20, 0))
    assert store.db.execute("SELECT consent_version FROM users WHERE id=1").fetchone()[0] == consent.VERSION == "2026-11-19"
    assert store.consented(1)


@pytest.mark.asks_consent
def test_old_records_with_both_consents_are_stamped_with_the_first_edition(tmp_path):
    db = sqlite3.connect(tmp_path / "old.db")
    first = Users(db)
    for uid in (1, 2, 3):
        first.touch(uid, "Имя", "nick")
    db.execute("UPDATE users SET consent_pd_at='2026-11-10T10:00:00', consent_mail_at='2026-11-10T10:00:01', consent_version=NULL WHERE id=1")
    db.execute("UPDATE users SET consent_pd_at='2026-11-10T10:00:00', consent_version=NULL WHERE id=2")
    db.commit()
    again = Users(db)
    assert again.db.execute("SELECT id, consent_version FROM users ORDER BY id").fetchall() == [(1, "2026-11-09"), (2, None), (3, None)]
    assert again.consented(1) and again.consented(2) and not again.consented(3)
    moment = datetime(2026, 11, 19, 12, 0)
    assert not again.accept_consent(1, "pd", moment) and not again.accept_consent(2, "pd", moment) and again.accept_consent(3, "pd", moment)
    assert again.db.execute("SELECT id, consent_pd_at, consent_version FROM users ORDER BY id").fetchall() == [
        (1, "2026-11-10T10:00:00", "2026-11-09"), (2, "2026-11-10T10:00:00", None), (3, "2026-11-19T12:00:00", consent.VERSION)]
    db.close()


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_people_who_accepted_an_old_edition_pass_without_the_window(api):
    client, _, db = api
    db.execute("UPDATE users SET consent_pd_at='2026-11-10T10:00:00', consent_mail_at='2026-11-10T10:00:01', consent_version='2026-11-09' WHERE id=1")
    db.commit()
    me = await (await client.get("/api/me", headers=head(1))).json()
    assert me["consent"] == {"pd": True} and "consent_updated" not in me
    for path in ("/api/stock", "/api/deals", "/api/support"):
        assert (await client.get(path, headers=head(1))).status == 200, path
    done = await client.post("/api/consent", headers=head(1), json={"kinds": ["pd"]})
    assert done.status == 200 and (await done.json())["me"]["consent"] == {"pd": True}
    assert db.execute("SELECT consent_pd_at, consent_version FROM users WHERE id=1").fetchone() == ("2026-11-10T10:00:00", "2026-11-09")


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_app_opens_without_a_profile_and_asks_consent_only_for_adding_stock_and_payment(api):
    client, _, db = api
    userbot.billing.set_sales_open(True)
    for path in FREE + OPEN:
        assert (await client.get(path, headers=head(3))).status == 200, path
    for method, path in GATED:
        answer = await client.request(method, path, headers=head(3), json={})
        assert answer.status == 403 and await answer.json() == CLOSED, (method, path)
    me = await (await client.get("/api/me", headers=head(3))).json()
    assert me["consent"] == {"pd": False} and me["access"] is True and me["name"] == "Имя" and me["support"] is True
    assert userbot.users.get(3) is None
    done = await client.post("/api/consent", headers=head(3), json={"kinds": ["pd"], "adult": True})
    assert done.status == 200 and (await done.json())["me"]["consent"] == {"pd": True}
    row = db.execute("SELECT consent_pd_at, consent_version, adult_at, started FROM users WHERE id=3").fetchone()
    assert row[0] and row[1] == consent.VERSION and row[2] is None and row[3] == 0
    for path in ("/api/stock", "/api/deals", "/api/support"):
        assert (await client.get(path, headers=head(3))).status == 200, path
    assert (await client.post("/api/invoice", headers=head(3), json={"plan": "week", "offer": True})).status == 400


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_consent_needs_exactly_the_pd_mark(api):
    client, _, _ = api
    userbot.users.touch(4, "Имя", "nick")
    for bad in ({}, {"kinds": []}, {"kinds": "pd"}, {"kinds": ["mail"]}, {"kinds": ["pd", "mail"]}, {"kinds": ["ads"]}, {"kinds": [[1]]}, {"adult": True}):
        assert (await client.post("/api/consent", headers=head(4), json=bad)).status == 400, bad
    assert not userbot.users.consented(4)
    assert (await client.get("/api/stock", headers=head(4))).status == 403


@pytest.mark.asks_consent
@pytest.mark.asyncio
async def test_refusal_and_ads_addresses_are_gone(api):
    client, _, _ = api
    userbot.billing.set_sales_open(True)
    for path in ("/api/consent/refuse", "/api/ads"):
        answer = await client.post(path, headers=head(7), json={"on": False})
        assert answer.status in (404, 405), path
    assert userbot.users.get(7) is None
    assert "ads" not in await (await client.get("/api/me", headers=head(1))).json()


def test_old_consent_machinery_is_gone():
    for name in ("ConsentGate", "Docs", "NOTICE", "UPDATED", "ADULT_NEEDED", "NEED_APP", "ALERT", "REFUSED", "refusal_basis"):
        assert not hasattr(consent, name), name
    for name in ("ask_consent", "consent_docs", "refuse_consent", "cmd_consent_notice", "notice_tasks", "ADULT_IN_APP"):
        assert not hasattr(userbot, name), name
    for name in ("adult", "accept_adult", "consent_outdated", "unconsented", "set_ads", "ads_on", "ads_audience"):
        assert not hasattr(Users, name), name
    main = (userbot.Path(__file__).parent.parent / "bot" / "__main__.py").read_text(encoding="utf-8")
    assert "ConsentGate" not in main and "consent_notice" not in main


def test_deletion_act_text(monkeypatch):
    monkeypatch.setattr(settings, "seller_name", "ИП Тестов Т. Т.")
    monkeypatch.setattr(settings, "seller_inn", "1234567890")
    act = consent.deletion_act(datetime(2026, 11, 17, 12, 0), "заявка человека 17.11.2026")
    assert act.splitlines()[0] == "Акт об уничтожении персональных данных"
    assert "Дата: 17.11.2026" in act and "Оператор: ИП Тестов Т. Т., ИНН 1234567890" in act
    assert "Основание: заявка человека 17.11.2026" in act


@pytest.mark.asyncio
async def test_documents_open_as_pdf_on_the_site_without_login(api):
    client, _, _ = api
    for doc in consent.PAGES.values():
        answer = await client.get(doc.path)
        body = await answer.read()
        assert answer.status == 200 and answer.content_type == "application/pdf", doc.path
        assert answer.headers["Content-Disposition"].startswith("inline; filename*=UTF-8''"), doc.path
        assert body.startswith(b"%PDF") and body == doc.location.read_bytes(), doc.path
    assert (await client.get("/consent-mailing")).status == 404


def test_terms_link_the_three_documents(store, monkeypatch):
    monkeypatch.setattr(settings, "webapp_url", "https://example.com/")
    m = Message(5, "/terms")
    run(userbot.cmd_terms(m))
    text = m.photos[-1][1]
    for path in ("/oferta", "/privacy", "/consent"):
        assert f'href="https://example.com{path}"' in text, path
    assert "Публичная оферта" in text and "/consent-mailing" not in text and "рассылк" not in text


def test_more_tab_lists_the_documents():
    script = (userbot.Path(__file__).parent.parent / "webapp" / "app.js").read_text(encoding="utf-8")
    more = script[script.index("<h3>Как это работает</h3>"):]
    assert "<h3>Документы</h3>" in more and "['Публичная оферта', '/oferta'], ...CONSENT_DOCS" in more


def test_bot_command_menu_and_docs_stay_in_step():
    assert set(consent.PAGES) == {"/privacy", "/consent", "/oferta"}
    assert all(doc.location.stat().st_size > 10_000 for doc in consent.DOCS)
    assert consent.links() == [] or all(url.startswith("http") for _, url in consent.links())
    site = (userbot.Path(__file__).parent.parent / "webapp" / "info.html").read_text(encoding="utf-8")
    assert "/consent-mailing" not in site and "согласие на рассылку" not in site
    assert json.dumps(consent.KINDS, ensure_ascii=False).count("рассылк") == 0
