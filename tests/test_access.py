from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from bot import consent, control, userbase, userbot
from bot.config import settings
from bot.matching import Filters
from bot.renewals import Renewals
from test_userbot import Bot, Callback, Message, run, store  # noqa: F401

KRD = frozenset({"krasnodar"})


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {99})


class ChatBot(Bot):
    def __init__(self):
        super().__init__()
        self.next_id = 1000

    async def send_message(self, uid, text, **kwargs):
        await super().send_message(uid, text, **kwargs)
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id)

    async def send_photo(self, uid, photo, caption=None, **kwargs):
        self.sent.append((uid, caption))
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id, photo=[SimpleNamespace(file_id="menu-id")])


class PhotoBot(Bot):
    def __init__(self):
        super().__init__()
        self.images = []

    async def send_photo(self, uid, photo, caption=None, **kwargs):
        self.images.append((uid, Path(str(getattr(photo, "path", photo))).stem, kwargs.get("disable_notification", False)))
        return await super().send_photo(uid, photo, caption, **kwargs)


def customer(store, uid=1, role="tester"):
    store.touch(uid, "Имя", "nick")
    store.set_role(uid, role)
    store.save_filters(uid, Filters(cities=KRD))
    return uid


def test_guest_sees_the_closed_screen_with_their_id(store):
    store.touch(5, "Имя", "nick")
    m = Message(5)
    run(userbot.cmd_start(m))
    caption = m.photos[-1][1]
    assert "Бот в разработке" in caption and "<code>5</code>" in caption and "заявк" not in caption.lower()
    assert str(m.photos[-1][0].path).endswith("closed.png")
    assert userbot.closed_plain(5) == "🛠 Бот в разработке.\nВаш ID: 5"


def test_blocked_person_sees_a_different_closed_text(store):
    store.touch(6, "", "")
    store.set_role(6, "blocked")
    assert "Доступ к боту закрыт" in userbot.closed_text(6) and "разработке" not in userbot.closed_text(6)


def test_closed_screen_covers_every_entry_point(store):
    store.touch(5, "", "")
    m = Message(5)
    c = Callback(m, "um:filters")
    run(userbot.cb_legacy(c))
    assert "Бот в разработке" in m.photos[-1][1] and c.answers == [(None, {})]
    run(userbot.cb_legacy(Callback(m, "uw:cities:krasnodar")))
    assert len(m.photos) == 2
    run(userbot.cb_pause(Callback(m, "up:")))
    assert len(m.photos) == 3 and not store.get(5)["paused"]


def test_access_belongs_to_testers_and_admins_only(store):
    assert not userbot.has_access(404)
    for uid, role in ((1, "guest"), (2, "tester"), (3, "blocked"), (99, "guest")):
        store.touch(uid, "", "")
        store.set_role(uid, role)
    assert [userbot.has_access(uid) for uid in (1, 2, 3, 99)] == [False, True, False, True]
    store.set_role(99, "blocked")
    assert not userbot.has_access(99)


def test_admin_and_tester_receive_and_guest_does_not(store):
    tester, admin, guest = customer(store, 1), customer(store, 99, "guest"), customer(store, 2, "guest")
    assert sorted(r[0] for r in store.recipients({99})) == [tester, admin] and guest not in {r[0] for r in store.recipients({99})}


def test_blocked_user_gets_nothing_but_keeps_filters(store):
    uid = customer(store)
    store.set_role(uid, "blocked")
    assert store.recipients(set()) == [] and not userbot.has_access(uid) and store.filters(uid).cities == KRD


def test_status_line_counts_people_with_access_paused_and_blocked(store):
    for uid, role in ((1, "tester"), (2, "tester"), (3, "guest"), (4, "blocked")):
        customer(store, uid, role)
    store.set_paused(2, True)
    assert userbot.users_line() == "👥 Пользователей: всего 4, с подпиской 0, на пробном 0, с доступом 2, на паузе 1, заблокировано 1"


def test_start_ignores_invite_parameters(store, monkeypatch):
    monkeypatch.setattr(consent, "pending_referrers", {})
    m = Message(7, "/start ref_1")
    run(userbot.cmd_start(m))
    assert store.get(7) is None and not m.photos and m.bot.sent[-1] == (7, consent.START_NEW)
    store.touch(7, "Имя", "nick")
    run(userbot.cmd_start(m))
    assert store.get(7)["role"] == "guest" and "Бот в разработке" in m.photos[-1][1]


def test_chat_commands_open_and_close_access(store, owner):
    m = Message(99)
    run(userbot.cmd_tester(m, SimpleNamespace(args="7", command="add_tester")))
    assert store.get(7)["role"] == "tester" and userbot.has_access(7)
    assert m.bot.sent == [(7, userbot.ACCESS_OPENED)] and "Доступ" in m.answers[-1][0]
    run(userbot.cmd_tester(m, SimpleNamespace(args="7", command="remove_tester")))
    assert store.get(7)["role"] == "guest" and not userbot.has_access(7)
    run(userbot.cmd_tester(m, SimpleNamespace(args="x", command="add_tester")))
    assert "Формат" in m.answers[-1][0]


def test_every_client_message_type_has_its_own_cover_file():
    from pathlib import Path
    assets = Path(userbot.__file__).parent / "assets"
    for name in ("menu", "welcome", "closed", "error", "sub", "paid"):
        assert (assets / f"{name}.png").exists(), name


def test_client_code_sends_no_plain_messages():
    import ast
    from pathlib import Path
    tree = ast.parse((Path(userbot.__file__)).read_text(encoding="utf-8"))
    plain = []
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef | ast.FunctionDef):
            is_admin = any("admin_router" in ast.dump(d) for d in fn.decorator_list) or fn.name in ("notify_admins", "notify_owners")
            for call in ast.walk(fn):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and not is_admin:
                    owner = ast.dump(call.func.value)
                    if call.func.attr == "send_message" or call.func.attr == "answer" and "id='c'" not in owner and "id='q'" not in owner:
                        plain.append((fn.name, call.lineno))
    assert plain == []


def test_not_that_button_removes_the_post_and_records_it(store):
    uid = customer(store)
    store.add_delivery("c1", uid, 11)
    store.remember_offer("c1", "s", "t", "https://www.avito.ru/x")
    m = Message(uid)
    run(userbot.cb_not_that(Callback(m, "un:c1")))
    assert m.deleted == 1 and store.live_deliveries("c1") == {} and store.feedback()[0][1:3] == (uid, "https://www.avito.ru/x")


def test_app_entry_replaces_the_chat_menu_when_enabled(store, monkeypatch):
    monkeypatch.setattr(settings, "webapp_url", "https://app.test/", raising=False)
    monkeypatch.setattr(control, "live_target", lambda: None)
    store.touch(1, "", "")
    store.set_role(1, "tester")
    m = Message(1)
    m.bot = ChatBot()
    run(userbot.cmd_start(m))
    assert len(m.bot.sent) == 1 and "приложении" in m.bot.sent[0][1] and "подписк" not in m.bot.sent[0][1] and not m.photos


def test_access_for_a_term_ends_extends_and_notifies(store, owner):
    from datetime import datetime, timedelta
    uid, now = customer(store, 5, role="guest"), datetime(2026, 11, 6, 12, 0)
    until = store.grant(uid, 30, now)
    assert until == now + timedelta(days=30) and store.get(uid)["role"] == "tester"
    assert store.grant(uid, 10, now) == now + timedelta(days=40)
    assert store.grant(uid, 5, now + timedelta(days=50)) == now + timedelta(days=55)
    assert store.grant(uid, None, now) is None and store.get(uid)["access_until"] is None
    store.grant(uid, 1, datetime.now() - timedelta(days=2))
    assert not userbot.has_access(uid) and uid not in [r[0] for r in store.recipients(set())]
    assert store.counts(set())["expired"] == 1 and store.counts(set())["access"] == 0
    bot = Bot()
    ended = run(userbot.expire_access(bot, datetime.now()))
    assert ended == [uid] and run(userbot.expire_access(bot, datetime.now())) == []
    texts = [text for _, text in bot.sent]
    assert any("Срок доступа закончился" in (t or "") for t in texts) and any("/add_tester 5 30" in (t or "") for t in texts)
    store.grant(uid, 30, datetime.now())
    assert userbot.has_access(uid) and store.access_expired(datetime.now()) == []
    store.set_role(uid, "guest")
    assert store.get(uid)["access_until"] is None


def test_chat_command_gives_access_for_days(store, owner):
    m = Message(99)
    run(userbot.cmd_tester(m, SimpleNamespace(args="7 45", command="add_tester")))
    until = store.get(7)["access_until"]
    assert until and userbot.has_access(7) and "до " in m.answers[-1][0]
    assert "до " in m.bot.sent[-1][1]
    for bad in ("7 0", "7 99999", "7 x", "7 30 1"):
        run(userbot.cmd_tester(m, SimpleNamespace(args=bad, command="add_tester")))
        assert "Формат" in m.answers[-1][0], bad
    assert store.get(7)["access_until"] == until
    store.set_role(8, "blocked")
    run(userbot.cmd_tester(m, SimpleNamespace(args="8 30", command="add_tester")))
    assert store.get(8)["role"] == "blocked" and "заблокирован" in m.answers[-1][0]


def test_admin_who_is_not_an_owner_cannot_open_or_close_access_in_chat(store, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})
    store.touch(5, "", "")
    store.set_role(5, "tester")
    m = Message(99)
    run(userbot.cmd_tester(m, SimpleNamespace(args="6 30", command="add_tester")))
    run(userbot.cmd_tester(m, SimpleNamespace(args="5", command="remove_tester")))
    assert store.get(6) is None and store.get(5)["role"] == "tester" and not m.bot.sent
    assert all("владельцев" in text for text, _ in m.answers) and len(m.answers) == 2
    run(userbot.cmd_testers(m))
    assert "<code>5</code>" in m.answers[-1][0]


def test_expired_access_notice_offers_the_extend_command_only_to_owners(store, monkeypatch):
    from datetime import datetime, timedelta
    monkeypatch.setattr(settings, "admin_ids", {7})
    monkeypatch.setattr(userbot, "admins", lambda: {7, 99})
    customer(store, 5, role="guest")
    store.grant(5, 1, datetime.now() - timedelta(days=2))
    bot = Bot()
    run(userbot.expire_access(bot, datetime.now()))
    notes = {uid: text for uid, text in bot.sent if uid in (7, 99)}
    assert "/add_tester 5 30" in notes[7] and "Доступ закончился" in notes[99] and "/add_tester" not in notes[99]


def texts_to(bot, uid):
    return [text or "" for chat, text in bot.sent if chat == uid]


def test_access_end_under_a_live_subscription_is_a_quiet_note(store, owner):
    uid = customer(store, 5, role="guest")
    store.grant(uid, 1, datetime.now() - timedelta(days=2))
    ends = userbot.billing.grant(uid, 30, 99, datetime.now())
    bot = PhotoBot()
    assert run(userbot.expire_access(bot, datetime.now())) == [uid]
    mine = texts_to(bot, uid)
    assert len(mine) == 1 and "Срок доступа закончился" not in mine[0] and f"Подписка действует до {userbot.when(ends)}" in mine[0]
    assert bot.images == [(uid, "sub", True)]
    assert userbot.receives(uid) and uid in [r[0] for r in store.recipients(set())]
    note = texts_to(bot, 99)
    assert len(note) == 1 and "Доступ закончился" in note[0] and f"подписка до {userbot.when(ends)}" in note[0]
    assert "/add_tester" not in note[0]
    assert run(userbot.expire_access(bot, datetime.now())) == [] and len(bot.sent) == 2
    trial = customer(store, 6, role="guest")
    userbot.billing.set_trial_hours(24)
    userbot.billing.start_trial(trial, datetime.now())
    store.grant(trial, 1, datetime.now() - timedelta(days=2))
    assert run(userbot.expire_access(bot, datetime.now())) == [trial]
    assert "Пробный период действует до " in texts_to(bot, trial)[0] and userbot.receives(trial)


def test_subscription_that_ran_out_under_live_access_ends_with_one_notice(store, owner):
    for uid, renewals_first in ((5, True), (6, False)):
        customer(store, uid, role="guest")
        userbot.billing.grant(uid, 1, 99, datetime.now() - timedelta(days=2))
        store.grant(uid, 2, datetime.now() - timedelta(days=2, minutes=1))
        bot = Bot()
        if renewals_first:
            run(Renewals(bot).sweep())
            assert texts_to(bot, uid) == []
        assert run(userbot.expire_access(bot, datetime.now())) == [uid]
        run(Renewals(bot).sweep())
        run(userbot.expire_access(bot, datetime.now()))
        mine = texts_to(bot, uid)
        assert sum("Подписка закончилась" in text for text in mine) == 1, mine
        assert not any("Срок доступа закончился" in text for text in mine), mine
        assert any("/add_tester" in text for text in texts_to(bot, 99))


def test_access_given_after_the_subscription_notice_still_gets_its_own_notice(store, owner):
    uid = customer(store, 7, role="guest")
    userbot.billing.grant(uid, 1, 99, datetime.now() - timedelta(days=3))
    bot = Bot()
    run(Renewals(bot).sweep())
    store.grant(uid, 1, datetime.now() - timedelta(days=1, minutes=1))
    run(userbot.expire_access(bot, datetime.now()))
    run(Renewals(bot).sweep())
    mine = texts_to(bot, uid)
    assert sum("Подписка закончилась" in text for text in mine) == 1
    assert sum("Срок доступа закончился" in text for text in mine) == 1


def test_dated_access_over_forever_access_warns_the_owner_in_chat(store, owner):
    m = Message(99)
    run(userbot.cmd_tester(m, SimpleNamespace(args="7", command="add_tester")))
    assert store.get(7)["access_until"] is None and "навсегда" in m.answers[-1][0] and "Раньше" not in m.answers[-1][0]
    run(userbot.cmd_tester(m, SimpleNamespace(args="7 30", command="add_tester")))
    until = store.get(7)["access_until"]
    assert until and m.answers[-1][0].endswith(f"Раньше был доступ навсегда — теперь {userbot.term_title(until)}.")
    customer(store, 9, role="guest")
    for uid in (8, 9):
        run(userbot.cmd_tester(m, SimpleNamespace(args=f"{uid} 10", command="add_tester")))
        assert "Раньше" not in m.answers[-1][0]
    first = datetime.fromisoformat(store.get(8)["access_until"])
    run(userbot.cmd_tester(m, SimpleNamespace(args="8 30", command="add_tester")))
    second = datetime.fromisoformat(store.get(8)["access_until"])
    assert "Раньше" not in m.answers[-1][0] and second - first == timedelta(days=30)
    assert timedelta(days=39, hours=23) < second - datetime.now() <= timedelta(days=40)


def test_person_card_month_over_forever_access_warns_the_owner(store, owner):
    uid = customer(store, 7)
    result, notice = userbase.apply(uid, "open30", actor=99)
    until = store.get(uid)["access_until"]
    assert until and result == f"Доступ открыт {userbot.term_title(until)}. Раньше был доступ навсегда — теперь {userbot.term_title(until)}."
    assert notice == userbot.access_opened(datetime.fromisoformat(until))
    result, _ = userbase.apply(uid, "days", 5, actor=99)
    assert result == f"Доступ открыт {userbot.term_title(store.get(uid)['access_until'])}"
    assert userbase.apply(uid, "open", actor=99)[0] == "Доступ открыт навсегда"


def test_chat_convert_moves_live_testers_only_and_only_once(store, owner, monkeypatch):
    monkeypatch.setattr(userbot, "admins", lambda: {98, 99})
    live, admin_tester, expired, blocked = customer(store, 1), customer(store, 98), customer(store, 2), customer(store, 3, role="blocked")
    store.grant(expired, 1, datetime.now() - timedelta(days=3))
    helper = Message(98)
    run(userbot.cmd_convert_testers(helper, SimpleNamespace(args="30")))
    assert "владельцев" in helper.answers[-1][0]
    m = Message(99)
    for bad in ("", "0", "366", "x", "30 1", "-5", "٣٠"):
        run(userbot.cmd_convert_testers(m, SimpleNamespace(args=bad)))
        assert m.answers[-1][0].startswith("Формат: /convert_testers 30"), bad
    assert all(userbot.billing.get(uid) is None for uid in (live, admin_tester, expired, blocked))
    assert not m.bot.sent and not helper.bot.sent and store.get(live)["role"] == "tester"
    run(userbot.cmd_convert_testers(m, SimpleNamespace(args="30")))
    assert m.answers[-1][0] == "Тестеров переведено на подписку: 1."
    assert [uid for uid, _ in m.bot.sent] == [live] and "Спасибо за тестирование" in m.bot.sent[0][1]
    assert store.get(live)["role"] == "guest" and userbot.receives(live)
    assert timedelta(days=29) < userbot.billing.get(live).ends_at - datetime.now() <= timedelta(days=30)
    for uid, role in ((admin_tester, "tester"), (expired, "tester"), (blocked, "blocked")):
        assert store.get(uid)["role"] == role and userbot.billing.get(uid) is None
    run(userbot.cmd_convert_testers(m, SimpleNamespace(args="30")))
    assert m.answers[-1][0] == "Тестеров переведено на подписку: 0." and len(m.bot.sent) == 1
