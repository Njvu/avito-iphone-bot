from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace

import openpyxl
import pytest

from bot import control, userbase, userbot
from bot.config import settings
from bot.matching import Filters
from test_userbot import Callback, Message, run, store  # noqa: F401


@pytest.fixture
def base(store, monkeypatch):
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=SimpleNamespace(admin_ids=lambda owners: {99})), raising=False)
    monkeypatch.setattr(control, "is_admin", lambda uid: uid in (98, 99))
    monkeypatch.setattr(settings, "admin_ids", {99})
    store.touch(1, "Анна <Иванова>", "anna")
    store.touch(2, "Пётр", "")
    store.save_filters(1, Filters(cities=frozenset({"krasnodar"})))
    return store


def click(uid, action, actor=99):
    m = Message(actor)
    c = Callback(m, f"ua:{uid}:{action}")
    c.bot = m.bot
    run(userbase.cb_user(c))
    return m, c


def buttons(uid, viewer=99):
    kb = userbase.card_view(uid, viewer)[1]
    return [(b.text, b.callback_data) for row in kb.inline_keyboard for b in row] if kb else []


def test_search_by_id_nick_and_name_in_any_case(base):
    assert [r["id"] for r in userbase.find("1")] == [1]
    assert [r["id"] for r in userbase.find("@ANNA")] == [1]
    assert [r["id"] for r in userbase.find("пётр")] == [2]
    assert userbase.find("нет такого") == []


def test_status_codes(base):
    base.touch(99, "Админ", "")
    base.touch(3, "", "")
    base.set_role(2, "tester")
    base.set_role(3, "blocked")
    assert [userbase.status_code(base.get(uid)) for uid in (1, 2, 3, 99)] == ["guest", "member", "blocked", "admin"]
    base.set_role(99, "blocked")
    assert userbase.status_code(base.get(99)) == "blocked"


def test_card_escapes_name_and_offers_access_buttons(base):
    text, kb = userbase.card_view(1, 99)
    assert "Анна &lt;Иванова&gt;" in text and "без доступа" in text and "Платежей: 0" in text
    assert buttons(1) == [("+1 дн подписки", "ua:1:g1"), ("+7 дн подписки", "ua:1:g7"), ("+30 дн подписки", "ua:1:g30"), ("📅 Доступ на 1 месяц", "ua:1:open30"), ("♾ Доступ навсегда", "ua:1:open"),
                          ("⛔ Заблокировать", "ua:1:block")]
    assert "/add_tester 1 45" in text
    base.set_role(1, "tester")
    assert "✅ с доступом" in userbase.card_view(1, 99)[0] and "Доступ: навсегда" in userbase.card_view(1, 99)[0]
    assert buttons(1) == [("+1 дн подписки", "ua:1:g1"), ("+7 дн подписки", "ua:1:g7"), ("+30 дн подписки", "ua:1:g30"), ("📅 +1 месяц доступа", "ua:1:open30"), ("♾ Навсегда", "ua:1:open"),
                          ("🗑 Закрыть доступ", "ua:1:close"), ("⛔ Заблокировать", "ua:1:block")]
    base.set_role(1, "blocked")
    assert buttons(1) == [("✅ Снять блок", "ua:1:unblock")]
    base.touch(99, "Админ", "")
    assert not buttons(99) and "👑 админ" in userbase.card_view(99, 99)[0]


def test_open_and_close_access_with_notice(base):
    m, c = click(1, "open")
    assert base.get(1)["role"] == "tester" and userbot.has_access(1)
    assert m.bot.sent == [(1, userbot.ACCESS_OPENED)] and c.answers[-1][0] == "Доступ открыт навсегда"
    m, c = click(1, "close")
    assert base.get(1)["role"] == "guest" and not userbot.has_access(1) and not m.bot.sent
    assert c.answers[-1][0] == "Доступ закрыт"


def test_notice_that_cannot_be_delivered_does_not_break_the_card(base):
    m = Message(99)
    m.bot.fail = True
    c = Callback(m, "ua:1:open")
    c.bot = m.bot
    run(userbase.cb_user(c))
    assert base.get(1)["role"] == "tester" and c.answers[-1][0] == "Доступ открыт навсегда"


def test_block_and_unblock(base):
    click(1, "open")
    click(1, "block")
    assert base.get(1)["role"] == "blocked" and not userbot.has_access(1)
    assert [text for text, _ in buttons(1)] == ["✅ Снять блок"]
    _, c = click(1, "open")
    assert c.answers[-1][0] == "Сначала снимите блок" and base.get(1)["role"] == "blocked"
    click(1, "unblock")
    assert base.get(1)["role"] == "tester" and userbot.has_access(1)
    base.set_role(2, "guest")
    click(2, "block")
    click(2, "unblock")
    assert base.get(2)["role"] == "guest" and base.get(2)["blocked_from"] is None


def test_admin_block_and_unblock_keeps_a_testers_term(base):
    until = base.grant(1, 30, datetime.now())
    _, c = click(1, "close", actor=98)
    assert c.answers[-1][0] == userbase.OWNERS_ONLY and base.get(1)["role"] == "tester"
    _, c = click(1, "unblock", actor=98)
    assert c.answers[-1][0] == "Блока нет" and base.get(1)["role"] == "tester"
    click(1, "block", actor=98)
    assert base.get(1)["role"] == "blocked" and not userbot.has_access(1)
    assert userbase.apply(1, "block", actor=98)[0] == "Уже заблокирован"
    _, c = click(1, "unblock", actor=98)
    row = base.get(1)
    assert c.answers[-1][0] == "Блок снят" and row["role"] == "tester" and userbot.has_access(1)
    assert row["access_until"] == until.isoformat(timespec="seconds") and row["blocked_from"] is None
    assert userbase.apply(1, "block", actor=98) == ("Заблокирован", None)
    base.set_role(1, "guest")
    assert base.get(1)["blocked_from"] is None and userbase.apply(1, "unblock", actor=98)[0] == "Блока нет"


def test_admin_cannot_be_blocked_or_lose_access_and_strangers_are_refused(base):
    base.touch(99, "Админ", "")
    for action, word in (("block", "заблокировать нельзя"), ("close", "закрыть нельзя")):
        _, c = click(99, action)
        assert base.get(99)["role"] == "guest" and userbot.has_access(99) and word in c.answers[-1][0]
    _, c = click(1, "open", actor=5)
    assert base.get(1)["role"] == "guest" and "Только для админов" in c.answers[-1][0]


def test_unknown_user_and_action(base):
    _, c = click(777, "open")
    assert "нет" in c.answers[-1][0]
    _, c = click(1, "g8")
    assert c.answers[-1][0] == "Неизвестное действие" and base.get(1)["role"] == "guest"


def test_commands_list_and_find(base):
    m = Message(99)
    run(userbase.cmd_users(m))
    assert "Пользователей: всего 2" in m.answers[-1][0] and "Пётр" in m.answers[-1][0]
    run(userbase.cmd_user(m, SimpleNamespace(args="anna")))
    assert m.answers[-1][1]["reply_markup"]
    run(userbase.cmd_user(m, SimpleNamespace(args="нет такого")))
    assert "Никого" in m.answers[-1][0]


def test_export_has_people_and_payment_sheets_with_real_rows(base):
    base.set_role(2, "tester")
    book = openpyxl.load_workbook(BytesIO(userbase.export_bytes(True)))
    assert book.sheetnames == ["Пользователи", "Подписки", "Платежи", "История", "Итоги по месяцам"]
    assert book["Пользователи"].max_row == 3


def test_export_people_columns_are_computed(base):
    base.set_role(2, "blocked")
    base.set_paused(1, True)
    people = {row[0].value: [c.value for c in row] for row in openpyxl.load_workbook(BytesIO(userbase.export_bytes(True)))["Пользователи"].iter_rows(min_row=2)}
    assert people[1][3] == "Без доступа" and people[1][5] is None and people[1][7:10] == ["Краснодар", 1, 0]
    assert people[1][12:14] == ["Да", "Да"]
    assert people[2][3] == "Заблокирован" and people[2][7] in ("", None) and people[2][13] == "Нет"


def test_subscription_grant_and_revoke_from_the_card(base):
    m, c = click(1, "g7")
    sub = userbot.billing.get(1)
    assert sub and sub.active(datetime.now()) and c.answers[-1][0].startswith("Подписка до")
    assert "💳 подписка" in userbase.card_view(1, 99)[0] and ("🗑 Забрать подписку", "ua:1:rev") in buttons(1)
    assert m.bot.sent and "продлена подписка" in m.bot.sent[-1][1]
    _, c = click(1, "rev")
    assert c.answers[-1][0] == "Подписка забрана" and not userbot.billing.get(1).active(datetime.now())
    base.set_role(1, "blocked")
    _, c = click(1, "g7")
    assert c.answers[-1][0] == "Сначала снимите блок"


def test_chat_card_and_export_leave_out_test_key_payments(base):
    now = datetime.now()
    userbot.billing.pay("t1", "p", 1, "week", 50000, "RUB", now, test=True)
    assert "Платежей: 0 на 0 ₽" in userbase.card_view(1, 99)[0]
    userbot.billing.pay("r1", "p", 1, "week", 30000, "RUB", now)
    assert userbase.money_lines(1)[1] == "Платежей: 1 на 300 ₽"
    book = openpyxl.load_workbook(BytesIO(userbase.export_bytes(True)))
    assert [row[5].value for row in book["Платежи"].iter_rows(min_row=2)] == ["r1"]
    assert [row[1].value for row in book["Итоги по месяцам"].iter_rows(min_row=2)] == [1]


def test_admin_card_hides_money_access_and_revoke(base):
    text, _ = userbase.card_view(1, 98)
    assert "Платежей" not in text and "Пробный использован" not in text and "/add_tester" not in text
    assert "ещё на 30 дн." in text
    assert buttons(1, 98) == [("+1 дн подписки", "ua:1:g1"), ("+7 дн подписки", "ua:1:g7"), ("+30 дн подписки", "ua:1:g30"),
                              ("⛔ Заблокировать", "ua:1:block")]
    base.set_role(1, "tester")
    click(1, "g7", actor=98)
    assert ("🗑 Закрыть доступ", "ua:1:close") not in buttons(1, 98) and ("🗑 Забрать подписку", "ua:1:rev") not in buttons(1, 98)
    assert "ещё на 23 дн." in userbase.card_view(1, 98)[0]
    base.set_role(1, "blocked")
    assert buttons(1, 98) == [("✅ Снять блок", "ua:1:unblock")]


def test_admin_cannot_open_close_access_or_revoke_in_chat(base):
    base.set_role(2, "tester")
    userbot.billing.grant(2, 5, 99, datetime.now())
    for uid, action in ((1, "open"), (1, "open30"), (2, "close"), (2, "rev")):
        m, c = click(uid, action, actor=98)
        assert c.answers[-1] == ("Только для владельцев", {"show_alert": True}) and not m.bot.sent, action
    assert base.get(1)["role"] == "guest" and base.get(2)["role"] == "tester" and userbot.billing.get(2).active(datetime.now())
    for action in ("open", "open30", "days", "close", "rev"):
        assert userbase.apply(2, action, 5, actor=98) == ("Только для владельцев", None)
    _, c = click(1, "block", actor=98)
    assert base.get(1)["role"] == "blocked"
    _, c = click(1, "unblock", actor=98)
    assert base.get(1)["role"] == "guest"


def test_admin_grants_up_to_thirty_days_a_month_and_owners_are_not_limited(base):
    for action in ("g7", "g7", "g7"):
        assert click(1, action, actor=98)[1].answers[-1][0].startswith("Подписка до")
    assert click(1, "g30", actor=98)[1].answers[-1][0] == "Можно выдать ещё 9 дн."
    assert click(2, "g30", actor=98)[1].answers[-1][0].startswith("Подписка до")
    for _ in range(9):
        click(1, "g1", actor=98)
    answer = click(1, "g1", actor=98)[1].answers[-1][0]
    assert answer.startswith("Лимит 30 дней за месяц исчерпан до ")
    assert click(1, "g30")[1].answers[-1][0].startswith("Подписка до")
    now = datetime.now()
    assert userbot.billing.admin_room(1, now)[0] == 0 and userbot.billing.admin_room(1, now + timedelta(days=31)) == (30, None)
    left, frees = userbot.billing.admin_room(1, now)
    assert answer.endswith(f"{frees:%d.%m}") and timedelta(days=29) < frees - now <= timedelta(days=30)
    assert userbot.billing.admin_grant(1, 1, 98, now + timedelta(days=31)) is not None


def test_admin_limit_counts_grants_of_all_admins_together(base):
    now = datetime.now().replace(microsecond=0)
    assert userbot.billing.admin_grant(1, 20, 98, now - timedelta(days=10))
    assert userbot.billing.admin_grant(1, 10, 97, now - timedelta(days=5))
    assert userbot.billing.admin_grant(1, 1, 98, now) is None and userbot.billing.admin_room(1, now) == (0, now + timedelta(days=20))
    assert userbot.billing.admin_room(1, now + timedelta(days=21))[0] == 20
    assert userbot.billing.admin_room(2, now) == (30, None)


def test_admin_target_has_no_actions_and_cannot_receive_access_or_subscription(base, monkeypatch):
    monkeypatch.setattr(userbot, "admins", lambda: {98, 99})
    for uid in (98, 99):
        base.touch(uid, "Админ", "")
        userbot.billing.grant(uid, 5, 99, datetime.now())
        for viewer in (98, 99):
            text, kb = userbase.card_view(uid, viewer)
            assert kb is None and "У админа полный доступ: подписку и доступ выдавать не нужно" in text
            assert "Подписку вы можете выдать" not in text
        before = userbot.billing.get(uid).ends_at
        for action in ("g1", "g7", "g30", "open", "open30", "days"):
            assert userbase.apply(uid, action, 5, actor=99) == ("У админа и так полный доступ", None)
        assert userbot.billing.get(uid).ends_at == before and base.get(uid)["role"] == "guest"


def test_chat_access_commands_skip_administrators(base, monkeypatch):
    monkeypatch.setattr(userbot, "admins", lambda: {98, 99})
    for uid in (98, 99):
        base.touch(uid, "Админ", "")
        message = Message(99)
        run(userbot.cmd_tester(message, SimpleNamespace(args=str(uid), command="add_tester")))
        assert message.answers[-1][0] == "У админа и так полный доступ"
        assert base.get(uid)["role"] == "guest" and not message.bot.sent
        base.set_role(uid, "tester")
    base.set_role(1, "tester")
    message = Message(99)
    run(userbot.cmd_convert_testers(message, SimpleNamespace(args="30")))
    assert message.answers[-1][0] == "Тестеров переведено на подписку: 1."
    assert [uid for uid, _ in message.bot.sent] == [1]
    for uid in (98, 99):
        assert base.get(uid)["role"] == "tester" and userbot.billing.get(uid) is None
