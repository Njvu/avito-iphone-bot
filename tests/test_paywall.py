from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from bot import userbot
from bot.config import settings
from bot.matching import Filters
from bot.renewals import Renewals
from test_userbot import Bot, Callback, Message, run, store  # noqa: F401

KRD = frozenset({"krasnodar"})


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {99})


def test_money_commands_are_for_owners_only(store, owner):
    m = Message(98)
    for command, args in ((userbot.cmd_set_price, "day 150"), (userbot.cmd_set_trial, "24"), (userbot.cmd_sales, "on"),
                          (userbot.cmd_promo_add, "START 20"), (userbot.cmd_promo_off, "START"), (userbot.cmd_convert_testers, "30")):
        run(command(m, SimpleNamespace(args=args)))
    assert userbot.billing.price("day") == 49 and userbot.billing.trial_hours() == 0 and not userbot.billing.sales_open()
    assert userbot.billing.promos() == [] and len(m.answers) == 6 and all("владельц" in text for text, _ in m.answers)
    userbot.billing.add_promo("SECRET", 20)
    run(userbot.cmd_tariffs(m))
    run(userbot.cmd_promos(m))
    assert len(m.answers) == 8 and all("владельц" in text for text, _ in m.answers) and "SECRET" not in m.answers[-1][0]
    owner_chat = Message(99)
    run(userbot.cmd_tariffs(owner_chat))
    run(userbot.cmd_promos(owner_chat))
    assert "Поиск объявлений" in owner_chat.answers[0][0] and "SECRET" in owner_chat.answers[1][0]


def test_spaced_promo_variant_is_the_same_code(store, token):
    customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("START", 50, 1)
    payload = "sub:week:search:START" + " " * 5
    assert userbot.checkout_error(1, payload, 25000, "RUB") is None
    run(payment(Message(1), "c1", payload, 25000))
    assert userbot.billing.promos()[0][3] == 1 and userbot.billing.promo_percent("START", 1, now()) is None
    assert userbot.checkout_error(1, payload, 25000, "RUB") == "Промокод больше не действует."


class PayBot(Bot):
    def __init__(self):
        super().__init__()
        self.invoices = []
        self.next_id = 1000

    async def send_invoice(self, chat_id, title, description, payload, currency, prices, provider_token=None):
        self.invoices.append((chat_id, payload, currency, prices[0].amount, provider_token))
        return SimpleNamespace(message_id=900)

    async def send_message(self, uid, text, **kwargs):
        await super().send_message(uid, text, **kwargs)
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id)

    async def send_photo(self, uid, photo, caption=None, **kwargs):
        self.sent.append((uid, caption))
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id, photo=[SimpleNamespace(file_id="menu-id")])


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setattr(type(settings), "payment_token", "test-token", raising=False)
    monkeypatch.setattr(settings, "payment_token", "test-token", raising=False)
    monkeypatch.setattr(settings, "payment_currency", "RUB", raising=False)


def customer(store, uid=1):
    store.touch(uid, "Имя", "nick")
    store.db.execute("UPDATE users SET onboarded=1 WHERE id=?", (uid,))
    store.save_filters(uid, Filters(cities=KRD))
    return uid


def payment(m, charge="ch1", payload="sub:week", total=50000):
    m.successful_payment = SimpleNamespace(invoice_payload=payload, telegram_payment_charge_id=charge,
                                           provider_payment_charge_id=f"p-{charge}", total_amount=total, currency="RUB")
    m.bot = PayBot()
    return userbot.paid(m)


def now():
    return datetime.now()


def test_guest_stays_closed_until_sales_open(store, monkeypatch):
    monkeypatch.setattr(userbot.control, "live_target", lambda: None)
    store.touch(5, "Имя", "nick")
    m = Message(5)
    run(userbot.cmd_start(m))
    assert "Бот в разработке" in m.photos[-1][1]
    userbot.billing.set_sales_open(True)
    run(userbot.cmd_start(m))
    assert m.bot.sent[-1][1] == userbot.APP_WELCOME


def test_without_subscription_nothing_is_delivered_but_filters_stay(store):
    uid = customer(store)
    assert store.recipients(set()) == []
    userbot.billing.grant(uid, 1, 99, now())
    assert [r[0] for r in store.recipients(set())] == [uid]
    userbot.billing.revoke(uid, 99, now())
    assert store.recipients(set()) == [] and store.filters(uid).cities == KRD


def test_admin_and_tester_receive_without_payment(store):
    tester, admin = customer(store, 1), customer(store, 99)
    store.set_role(tester, "tester")
    assert sorted(r[0] for r in store.recipients({99})) == [1, 99]
    assert userbot.receives(1) and userbot.receives(99) and userbot.free_ids() == {1, 99}


def test_blocked_user_with_subscription_gets_nothing(store):
    uid = customer(store)
    userbot.billing.grant(uid, 5, 99, now())
    store.set_role(uid, "blocked")
    assert store.recipients(set()) == [] and not userbot.has_access(uid) and not userbot.receives(uid)


def test_expired_customer_keeps_menu_even_when_sales_are_closed(store):
    uid = customer(store)
    userbot.billing.grant(uid, 1, 99, now() - timedelta(days=3))
    assert userbot.has_access(uid) and not userbot.receives(uid)
    assert "Подписки нет" in userbot.sub_view(uid)[0]


def test_plan_buttons_need_price_and_token(store, token):
    uid = customer(store)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    labels = [b.text for row in userbot.sub_view(uid)[1].inline_keyboard for b in row]
    assert labels[:3] == ["1 день — 49 ₽", "1 неделя — 500 ₽", "1 месяц — 299 ₽"] and not any("2 месяца" in x for x in labels)
    settings.payment_token = ""
    assert "Оплата скоро появится" in userbot.sub_view(uid)[0]


def test_invoice_is_in_kopecks_and_needs_a_token(store, token):
    uid = customer(store)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    m = Message(uid)
    m.bot = PayBot()
    c = Callback(m, "pay:week")
    c.bot = m.bot
    run(userbot.cb_pay(c))
    assert m.bot.invoices == [(uid, "sub:week:search:", "RUB", 50000, "test-token")]
    assert 900 in userbot.service_messages[uid]
    settings.payment_token = ""
    run(userbot.cb_pay(c))
    assert len(m.bot.invoices) == 1 and "недоступна" in c.answers[-1][0]


def test_checkout_rejects_changed_price_unknown_plan_and_blocked_user(store, token):
    uid = customer(store)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    assert userbot.checkout_error(uid, "sub:week", 50000, "RUB") is None
    assert userbot.checkout_error(uid, "sub:week", 40000, "RUB")
    assert userbot.checkout_error(uid, "sub:week", 50000, "USD")
    assert userbot.checkout_error(uid, "sub:forever", 50000, "RUB")
    store.set_role(uid, "blocked")
    assert userbot.checkout_error(uid, "sub:week", 50000, "RUB") == "Доступ закрыт."


def test_pre_checkout_answers_telegram(store, token):
    uid = customer(store)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    answers = []

    class Query:
        from_user = SimpleNamespace(id=uid)
        invoice_payload, total_amount, currency = "sub:week", 50000, "RUB"

        async def answer(self, ok, error_message=None):
            answers.append((ok, error_message))

    run(userbot.pre_checkout(Query()))
    userbot.billing.set_price("week", 600)
    run(userbot.pre_checkout(Query()))
    assert answers[0] == (True, None) and answers[1][0] is False


def test_payment_repeat_does_not_extend_twice(store):
    uid = customer(store)
    m = Message(uid)
    run(payment(m))
    ends = userbot.billing.get(uid).ends_at
    assert "Подписка до" in m.photos[-1][1] and str(m.photos[-1][0].path).endswith("paid.png")
    run(payment(m))
    assert userbot.billing.get(uid).ends_at == ends and len(userbot.billing.payments()) == 1
    assert [r[0] for r in store.recipients(set())] == [uid]


def test_payment_with_unknown_plan_extends_nothing_and_tells_admins(store, owner):
    uid = customer(store)
    m = Message(uid)
    run(payment(m, payload="sub:forever"))
    assert userbot.billing.get(uid) is None and "администратор" in m.photos[-1][1]
    assert m.bot.sent[0][0] == 99


def test_trial_button_works_once(store):
    uid = customer(store)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_trial_hours(24)
    m = Message(uid)
    m.photo = [SimpleNamespace(file_id="x")]
    first, second = Callback(m, "trial:"), Callback(m, "trial:")
    run(userbot.cb_trial(first))
    assert "Пробный период до" in first.answers[-1][0] and userbot.receives(uid)
    run(userbot.cb_trial(second))
    assert "уже использован" in second.answers[-1][0]
    assert "Пробный период до" in userbot.sub_view(uid)[0]
    assert store.counts(set()) == {"total": 1, "access": 1, "paid": 0, "trial": 1, "free": 0, "paused": 0, "blocked": 0, "expired": 0}


def test_status_line_counts_subscribers_trials_and_paused(store):
    a, b, c = customer(store, 1), customer(store, 2), customer(store, 3)
    userbot.billing.grant(a, 5, 99, now())
    userbot.billing.grant(b, 5, 99, now())
    userbot.billing.set_trial_hours(5)
    userbot.billing.start_trial(c, now())
    store.set_paused(b, True)
    assert userbot.users_line() == "👥 Пользователей: всего 3, с подпиской 2, на пробном 1, с доступом 0, на паузе 1, заблокировано 0"


def test_end_of_subscription_clears_chat_and_leaves_notice_and_menu(store, token):
    uid = customer(store)
    userbot.billing.set_price("day", 100)
    userbot.billing.grant(uid, 1, 99, now() - timedelta(days=2))
    store.add_delivery("fresh", uid, 11)
    store.add_delivery("old", uid, 12)
    store.db.execute("UPDATE deliveries SET sent_at=? WHERE card_id='old'", ((now() - timedelta(hours=50)).isoformat(),))
    userbot.remember(uid, 21, 22)
    bot = PayBot()
    run(Renewals(bot).sweep())
    assert bot.removed == [(uid, [21, 22, 11])]
    assert len(bot.sent) == 2 and "Подписка закончилась" in bot.sent[0][1] and "в приложении" in bot.sent[1][1]
    assert userbot.service_messages[uid] == [1001, 1002] and store.live_deliveries("fresh") == {}
    run(Renewals(bot).sweep())
    assert len(bot.sent) == 2 and store.filters(uid).cities == KRD


def test_reminder_has_a_renew_button_and_tester_gets_none(store):
    uid, tester = customer(store, 1), customer(store, 2)
    store.set_role(tester, "tester")
    userbot.billing.grant(uid, 30, 99, now() - timedelta(days=29, hours=23, minutes=30))
    userbot.billing.grant(tester, 30, 99, now() - timedelta(days=29, hours=23, minutes=30))
    bot = PayBot()
    run(Renewals(bot).sweep())
    assert [x[0] for x in bot.sent] == [uid] and "через час" in bot.sent[0][1]


def test_convert_testers_keeps_everyone_on_access(store, owner):
    tester = customer(store, 1)
    store.set_role(tester, "tester")
    m = Message(99)
    m.bot = PayBot()
    run(userbot.cmd_convert_testers(m, SimpleNamespace(args="30")))
    assert store.get(tester)["role"] == "guest" and userbot.receives(tester)
    assert [r[0] for r in store.recipients(set())] == [tester]
    assert "Спасибо" in m.bot.sent[0][1]
    assert not userbot.billing.trial_available(tester)


def test_admin_price_commands_validate_input(store, owner):
    m = Message(99)
    run(userbot.cmd_set_price(m, SimpleNamespace(args="day 0")))
    run(userbot.cmd_set_price(m, SimpleNamespace(args="year 100")))
    assert userbot.billing.price("day") == 49
    run(userbot.cmd_set_price(m, SimpleNamespace(args="day 150")))
    run(userbot.cmd_set_trial(m, SimpleNamespace(args="24")))
    run(userbot.cmd_sales(m, SimpleNamespace(args="on")))
    assert userbot.billing.price("day") == 150 and userbot.billing.trial_hours() == 24 and userbot.billing.sales_open()
    assert "150 ₽" in m.answers[-1][0] and "открыты" in m.answers[-1][0]


def test_terms_and_paysupport_answer_anyone(store, monkeypatch):
    monkeypatch.setattr(settings, "webapp_url", "")
    m = Message(5)
    run(userbot.cmd_terms(m))
    assert "по разделу 6 публичной оферты" in m.photos[-1][1] and "не возвращаются" not in m.photos[-1][1]
    run(userbot.cmd_paysupport(m))
    assert "администратору" in m.photos[-1][1] and m.photos[-1][2]["reply_markup"] is None
    monkeypatch.setattr(settings, "webapp_url", "https://app.example")
    run(userbot.cmd_paysupport(m))
    button = m.photos[-1][2]["reply_markup"].inline_keyboard[0][0]
    assert "кнопка ниже" in m.photos[-1][1] and "Ещё →" not in m.photos[-1][1]
    assert button.text == "💬 Открыть поддержку" and button.web_app.url.startswith("https://app.example?v=") and button.web_app.url.endswith("&go=support")


def test_payment_notices_reach_owners_but_not_other_admins(store, token, monkeypatch):
    monkeypatch.setattr(settings, "admin_ids", {7})
    monkeypatch.setattr(userbot, "admins", lambda: {7, 98})
    customer(store, 1)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 500)
    userbot.billing.add_promo("ONCE", 50, 1)
    m = Message(1)
    run(payment(m, "c1", "sub:week:search:ONCE", 25000))
    assert [uid for uid, _ in m.bot.sent] == [7] and "💰 Оплата" in m.bot.sent[0][1]
    m = Message(1)
    run(payment(m, "c2", "sub:week:search:ONCE", 25000))
    assert [uid for uid, _ in m.bot.sent] == [7, 7] and "промокод ONCE" in m.bot.sent[0][1]
    m = Message(1)
    run(payment(m, "c3", "sub:forever"))
    assert [uid for uid, _ in m.bot.sent] == [7] and "неизвестным тарифом" in m.bot.sent[0][1]


def test_stars_need_no_token_and_are_not_multiplied(store, monkeypatch):
    monkeypatch.setattr(settings, "payment_token", "", raising=False)
    monkeypatch.setattr(settings, "payment_currency", "XTR", raising=False)
    uid = customer(store)
    userbot.billing.set_sales_open(True)
    userbot.billing.set_price("week", 300)
    m = Message(uid)
    m.bot = PayBot()
    c = Callback(m, "pay:week")
    c.bot = m.bot
    run(userbot.cb_pay(c))
    assert m.bot.invoices == [(uid, "sub:week:search:", "XTR", 300, "")]
    assert userbot.checkout_error(uid, "sub:week", 300, "XTR") is None
    assert "300 ⭐" in [b.text for row in userbot.sub_view(uid)[1].inline_keyboard for b in row][1]


def test_one_broken_close_does_not_stop_the_rest(store, monkeypatch):
    a, b = customer(store, 1), customer(store, 2)
    userbot.billing.grant(a, 1, 99, now() - timedelta(days=3))
    userbot.billing.grant(b, 1, 99, now() - timedelta(days=3))
    closed = []

    async def close(bot, uid):
        closed.append(uid)
        if uid == a:
            raise RuntimeError("сбой")

    monkeypatch.setattr(userbot, "close_subscription", close)
    run(Renewals(PayBot()).sweep())
    assert sorted(closed) == [a, b]


def test_every_client_message_type_has_its_own_cover_file():
    from pathlib import Path
    assets = Path(userbot.__file__).parent / "assets"
    for name in ("menu", "welcome", "closed", "sub", "reminder", "ended", "paid", "terms", "support", "error"):
        assert (assets / f"{name}.png").exists(), name


def test_client_code_sends_no_plain_messages():
    import ast
    from pathlib import Path
    tree = ast.parse((Path(userbot.__file__)).read_text(encoding="utf-8"))
    admin_only = {"notify_admins", "notify_owners"}
    plain = []
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef | ast.FunctionDef):
            is_admin = fn.name in admin_only or any("admin_router" in ast.dump(d) for d in fn.decorator_list)
            for call in ast.walk(fn):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and not is_admin:
                    owner = ast.dump(call.func.value)
                    if call.func.attr == "send_message" or call.func.attr == "answer" and "id='c'" not in owner and "id='q'" not in owner:
                        plain.append((fn.name, call.lineno))
    assert plain == []


def test_referral_rewards_both_once_after_a_real_payment(store):
    friend, inviter = customer(store, 1), customer(store, 2)
    assert userbot.billing.set_referrer(friend, inviter, now()) and not userbot.billing.set_referrer(friend, 3, now())
    assert not userbot.billing.set_referrer(inviter, inviter, now())
    m = Message(friend)
    run(payment(m))
    assert (userbot.billing.get(friend).ends_at - now()).days == 9 and userbot.receives(inviter)
    assert (userbot.billing.get(inviter).ends_at - now()).days == 2
    assert userbot.billing.referral_counts(inviter) == (1, 1) and "+3 дня" in m.bot.sent[-1][1]
    ends = userbot.billing.get(inviter).ends_at
    run(payment(m, charge="ch2"))
    assert userbot.billing.get(inviter).ends_at == ends


def test_not_that_button_removes_the_post_and_records_it(store):
    uid = customer(store)
    store.add_delivery("c1", uid, 11)
    store.remember_offer("c1", "s", "t", "https://www.avito.ru/x")
    m = Message(uid)
    run(userbot.cb_not_that(Callback(m, "un:c1")))
    assert m.deleted == 1 and store.live_deliveries("c1") == {} and store.feedback()[0][1:3] == (uid, "https://www.avito.ru/x")


def test_promo_admin_commands(store, owner):
    m = Message(99)
    run(userbot.cmd_promo_add(m, SimpleNamespace(args="bad code 20")))
    run(userbot.cmd_promo_add(m, SimpleNamespace(args="START 95")))
    assert userbot.billing.promos() == []
    run(userbot.cmd_promo_add(m, SimpleNamespace(args="spring 20 10 5")))
    assert userbot.billing.promos()[0][:4] == ("SPRING", 20, 10, 0)
    run(userbot.cmd_promos(m))
    assert "SPRING" in m.answers[-1][0]
    run(userbot.cmd_promo_off(m, SimpleNamespace(args="spring")))
    assert userbot.billing.promo_percent("SPRING", 1, now()) is None


def test_app_entry_replaces_the_chat_menu_when_enabled(store, monkeypatch):
    monkeypatch.setattr(settings, "webapp_url", "https://app.test/", raising=False)
    monkeypatch.setattr(userbot.control, "live_target", lambda: None)
    store.set_role(1, "tester")
    m = Message(1)
    m.bot = PayBot()
    run(userbot.cmd_start(m))
    assert len(m.bot.sent) == 1 and "приложении" in m.bot.sent[0][1] and not m.photos


def test_one_day_payment_gives_no_referral_bonus(store):
    friend, inviter = customer(store, 1), customer(store, 2)
    userbot.billing.set_referrer(friend, inviter, now())
    run(payment(Message(friend), payload="sub:day"))
    assert userbot.billing.get(inviter) is None and userbot.billing.referral_counts(inviter) == (1, 0)


def test_while_sales_are_closed_people_and_testers_see_soon_and_cannot_pay(store, token):
    tester = customer(store, 1)
    store.set_role(tester, "tester")
    admin = customer(store, 2)
    userbot.admins = lambda: {admin}
    userbot.billing.set_price("week", 500)
    userbot.billing.set_trial_hours(24)
    assert not userbot.billing.sales_open()
    text, kb = userbot.sub_view(tester)
    assert "Подписки скоро" in text and [b.callback_data for row in kb.inline_keyboard for b in row] == []
    assert any(b.callback_data == "pay:week" for row in userbot.sub_view(admin)[1].inline_keyboard for b in row)
    m = Message(tester)
    m.photo = [SimpleNamespace(file_id="x")]
    trial, pay = Callback(m, "trial:"), Callback(m, "pay:week")
    run(userbot.cb_trial(trial))
    run(userbot.cb_pay(pay))
    assert "скоро" in trial.answers[-1][0] and "недоступна" in pay.answers[-1][0]
    assert userbot.billing.get(tester) is None
    assert userbot.checkout_error(tester, "sub:week", 50000, "RUB") == "Подписки пока не продаются."
    userbot.billing.set_sales_open(True)
    assert "Подписки скоро" not in userbot.sub_view(tester)[0]
