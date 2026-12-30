import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import bot.control as control
import bot.monitor as mon
from bot import features
from bot.config import settings
from bot.db import Store
from bot.parser import parse_item

FIX = Path(__file__).parent / "fixtures"


def _setup(tmp_path, monkeypatch, avito=None):
    monkeypatch.setattr(settings, "admin_ids", {1})
    store = Store(tmp_path / "t.sqlite")
    m = mon.Monitor(None, store, avito)
    control.setup(store, m, lambda private=True: "STATUS" if private else "GROUP", lambda: asyncio.sleep(0))
    return store, m


def test_admins_added_by_owner_only(tmp_path, monkeypatch):
    store, _ = _setup(tmp_path, monkeypatch)
    assert control.is_admin(1) and not control.is_admin(2) and control.is_owner(1)
    assert store.add_admin(2, "Вася: тест;") and not store.add_admin(2, "Вася")
    assert control.is_admin(2) and not control.is_owner(2)
    assert store.admins() == {2: "Вася"} and store.admin_ids({1}) == {1, 2}
    assert store.remove_admin(2) and not store.remove_admin(2) and not control.is_admin(2)


def test_target_user_from_reply_forward_or_id_rejects_service_accounts():
    user = SimpleNamespace(id=7, full_name="Петя", is_bot=False)
    reply = SimpleNamespace(reply_to_message=SimpleNamespace(from_user=user, forward_origin=None, sender_chat=None))
    assert control.target_user(reply, None) == (7, "Петя")
    fwd = SimpleNamespace(reply_to_message=SimpleNamespace(from_user=SimpleNamespace(id=1, full_name="Я", is_bot=False),
                                                           forward_origin=SimpleNamespace(sender_user=user),
                                                           sender_chat=None))
    assert control.target_user(fwd, None) == (7, "Петя")
    anon = SimpleNamespace(id=1087968824, full_name="Group", is_bot=True)
    for msg in (SimpleNamespace(from_user=anon, forward_origin=None, sender_chat=None),
                SimpleNamespace(from_user=user, forward_origin=None, sender_chat=SimpleNamespace(id=-100)),
                SimpleNamespace(from_user=user, forward_origin=SimpleNamespace(sender_chat=1), sender_chat=None)):
        assert control.target_user(SimpleNamespace(reply_to_message=msg), None) == (None, "")
    plain = SimpleNamespace(reply_to_message=None)
    assert control.target_user(plain, "12345") == (12345, "") and control.target_user(plain, "abc") == (None, "")
    assert control.target_user(plain, "777000") == (None, "") and control.target_user(plain, "-5") == (None, "")


def test_check_accepts_only_https_avito_links():
    assert control.avito_url("https://www.avito.ru/krasnodar/telefony/x_1?utm=1") == \
        "https://www.avito.ru/krasnodar/telefony/x_1"
    for bad in ("file:///C:/avito.ru/x", "http://www.avito.ru/x", "https://evil.com/avito.ru/x",
                "https://avito.ru.evil.com/x", "https://user@evil.com/?q=avito.ru/", "data:text/html,avito.ru/"):
        assert control.avito_url(bad) is None, bad


def test_speed_and_live_text_show_hour_counters(tmp_path, monkeypatch):
    store, m = _setup(tmp_path, monkeypatch)
    for kind in ("check", "check", "block", "post"):
        m.note(kind)
    assert "новых объявлений пока не было" in control.speed_text()
    assert "🏙 По городам: Краснодар — новых пока нет" in control.speed_text()
    for lag, city in ((60, "Краснодар"), (120, "Москва"), (180, "Краснодар")):
        m.note_lag(lag, city)
    m.lags.appendleft((m.lags[0][0] - 4000, 5, "Москва"))
    m.started -= 100
    store.save_listing("9", "https://www.avito.ru/krasnodar/x_9", "13", 128, 30000, "Краснодар", True)
    store.mark_sent("9", "13", 128, 30000, "s", [(-5, 1)])
    text = control.speed_text()
    assert "Проверок: 2" in text and "Блоков: 1" in text and "Постов: 1" in text
    assert "медиана 120 с, лучшая 60 с (по 3 новым)" in text and "iPhone 13 128 ГБ — 30 000 ₽" in text
    assert "🏙 По городам: Краснодар — медиана 120 с, лучшая 60 с (по 2) · Москва — медиана 120 с, лучшая 120 с (по 1)" in text
    m.lags = type(m.lags)(item for item in m.lags if item[2] != "Москва")
    m.scan_cities = lambda: ["krasnodar", "moskva"]
    assert "🏙 По городам: Краснодар — медиана 120 с, лучшая 60 с (по 2) · Москва — новых пока нет" in control.speed_text()
    assert "x_9" in text and "раз в ~5" in text
    assert control.live_text(1).startswith("STATUS") and "каждые 1 с" in control.live_text(1)
    assert control.live_interval(42) == 2 and control.live_interval(-100123) == 10


def test_log_tail_filters_noise_and_time(tmp_path, monkeypatch):
    log = tmp_path / "bot.log"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log.write_text(f"2020-01-01 00:00:00,000 WARNING bot.monitor: старое\n"
                   f"{now},000 INFO aiogram.event: Update id=1 is handled\n"
                   f"{now},000 WARNING bot.monitor: Блокировка Авито\n", encoding="utf-8")
    monkeypatch.setattr(control, "LOG", log)
    assert [control.short(x) for x in control.tail_lines(10)] == [
        "00:00:00 старое", f"{now[11:]} Блокировка Авито"]
    assert len(control.tail_lines(10, control.since(60))) == 1


def test_posted_lag_and_item_price():
    seen = datetime(2026, 10, 18, 12, 3, 30)
    assert mon.posted_lag("сегодня в 12:01", seen) == 150
    assert mon.posted_lag("вчера в 12:01", seen) is None and mon.posted_lag("сегодня в 13:00", seen) is None
    html = '<h1>iPhone</h1><span data-marker="item-view/item-price">10&nbsp;000₽</span>'
    assert parse_item(html).price == 10000 and parse_item("<h1>x</h1>").price is None


def test_explain_reports_verdict_without_side_effects(tmp_path, monkeypatch):
    class Avito:
        async def fetch(self, url, aux=False):
            return (FIX / "item_14pro.html").read_text(encoding="utf-8")

    store, m = _setup(tmp_path, monkeypatch, Avito())
    lines = asyncio.run(m.explain("https://www.avito.ru/krasnodar/x_1"))
    assert lines[-1].startswith(("✅", "❌")) and any("iPhone" in x for x in lines)
    assert not store.was_checked("1", 0) and store.db.execute("SELECT COUNT(*) FROM shop_sellers").fetchone()[0] == 0


def test_rotation_request_is_served_by_monitor(tmp_path, monkeypatch):
    store, m = _setup(tmp_path, monkeypatch)

    async def rotate_ip(link_lost=False):
        return True

    monkeypatch.setattr(m, "rotate_ip", rotate_ip)

    async def run():
        wanted = m.request_rotation()
        assert m.request_rotation() is wanted
        await m.serve_rotation()
        return await wanted

    assert asyncio.run(run()) is True and m.count("rotation") == 1


def test_admin_filters_run_in_event_loop_not_in_thread():
    import inspect
    assert inspect.iscoroutinefunction(control.from_admin) and inspect.iscoroutinefunction(control.callback_from_admin)


def test_status_here_sends_pins_and_remembers_message(tmp_path, monkeypatch):
    store, _ = _setup(tmp_path, monkeypatch)
    calls = []

    class Bot:
        async def pin_chat_message(self, chat, message, disable_notification=False):
            calls.append(("pin", chat, message))

    class Msg:
        chat = SimpleNamespace(id=-100, type="supergroup")
        message_thread_id = 5
        bot = Bot()

        async def answer(self, text, **kw):
            assert "message_thread_id" not in kw
            calls.append(("send", text.split("\n", 1)[0]))
            return SimpleNamespace(message_id=42)

    asyncio.run(control.cmd_status_here(Msg()))
    assert calls == [("send", "GROUP"), ("pin", -100, 42)] and control.live_target() == (-100, 42, 5)
    Msg.chat = SimpleNamespace(id=7, type="private")
    asyncio.run(control.cmd_status_here(Msg()))
    assert calls[2] == ("send", "STATUS")


def test_browser_pauses_search_and_sends_a_link(tmp_path, monkeypatch):
    store, m = _setup(tmp_path, monkeypatch)
    answers = []

    class Msg:
        def __init__(self, chat_type="private"):
            self.chat = SimpleNamespace(type=chat_type)
            self.from_user = SimpleNamespace(id=1)

        async def answer(self, text, **kw):
            answers.append(text)

    def remote(url):
        return SimpleNamespace(open=lambda: [url], expires=1_790_000_900.0, port=8080, ttl=900, hold=lambda browser: None)

    monkeypatch.setattr(control, "local_ip", lambda: "203.0.113.10")
    m.remote = remote("http://1.2.3.4:8080/c/token")
    asyncio.run(control.cmd_browser(Msg("supergroup")))
    assert "в личке" in answers[0] and store.get_state("paused") != "1"
    asyncio.run(control.cmd_browser(Msg()))
    assert store.get_state("paused") == "1" and "http://1.2.3.4:8080/c/token" in answers[1]
    assert "без шифрования" in answers[1] and "ssh" not in answers[1]
    assert store.get_state("browser_pause_until") == "1790000900.0"
    m.remote = remote("https://x.trycloudflare.com/c/token")
    asyncio.run(control.cmd_browser(Msg()))
    assert "без шифрования" not in answers[2] and "ssh" not in answers[2]
    m.remote = remote("http://127.0.0.1:8080/c/token")
    asyncio.run(control.cmd_browser(Msg()))
    assert "<code>ssh -i $HOME" in answers[3] and "-N -L 8080:127.0.0.1:8080 root@203.0.113.10</code>" in answers[3]
    m.remote = None
    asyncio.run(control.cmd_browser(Msg()))
    assert "выключена" in answers[4]


def test_restart_button_asks_and_restarts_only_on_confirm(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    stopped, markups, edits = [], [], []

    async def stop():
        stopped.append(1)

    async def noop(*a, **kw):
        return None

    control.ctx.stop = stop

    class Msg:
        from_user = SimpleNamespace(id=1)

        async def answer(self, text, reply_markup=None, **kw):
            markups.append(reply_markup)

        async def edit_text(self, text, **kw):
            edits.append(text)

    async def run():
        await control.cmd_restart_button(Msg())
        for data in ("rs:no", "rs:yes"):
            await control.cb_restart(SimpleNamespace(data=data, message=Msg(), from_user=SimpleNamespace(id=1), answer=noop))
        await asyncio.sleep(1.3)

    asyncio.run(run())
    assert markups[0].inline_keyboard[0][0].callback_data == "rs:yes"
    assert edits[0] == "Перезапуск отменён." and edits[1].startswith("♻️") and stopped == [1]


def test_only_owners_write_to_admins_as_the_bot(tmp_path, monkeypatch):
    store, _ = _setup(tmp_path, monkeypatch)
    store.add_admin(2, "Вася")
    store.add_admin(3, "Петя")
    sent, answers = [], []

    class FakeBot:
        async def send_message(self, chat, text):
            if chat == 3:
                raise RuntimeError("chat not found")
            sent.append(("text", chat, text))

        async def copy_message(self, chat, from_chat, message_id):
            sent.append(("copy", chat, message_id))

    class Msg:
        def __init__(self, uid, chat_type="private", reply=None):
            self.from_user = SimpleNamespace(id=uid)
            self.chat = SimpleNamespace(type=chat_type, id=uid)
            self.reply_to_message = reply
            self.bot = FakeBot()

        async def answer(self, text, **kw):
            answers.append(text)

    def cmd(args, name="say_admins"):
        return SimpleNamespace(args=args, command=name)

    async def run():
        await control.cmd_say_admins(Msg(2), cmd("привет"))
        await control.cmd_say_admins(Msg(1, "supergroup"), cmd("привет"))
        await control.cmd_say_admins(Msg(1), cmd(""))
        await control.cmd_say_admins(Msg(1), cmd("Собрание в 18:00"))
        await control.cmd_say_admins(Msg(1, reply=SimpleNamespace(message_id=55)), cmd(None))

    asyncio.run(run())
    assert "только владельцы" in answers[0] and "только в личке" in answers[1] and "/say_admins текст" in answers[2]
    assert sent == [("text", 2, "Собрание в 18:00"), ("copy", 2, 55), ("copy", 3, 55)]
    assert "1 из 2" in answers[3] and "3" in answers[3] and "2 из 2" in answers[4]
    assert not hasattr(control, "cmd_say")


def test_avito_models_lists_only_models_the_bot_does_not_know(tmp_path, monkeypatch):
    store, m = _setup(tmp_path, monkeypatch)
    answers = []

    class Msg:
        async def answer(self, text, **kw):
            answers.append(text)

    async def catalog_models():
        return [("iPhone 17 Pro", 22446491), ("iPhone 19 Pro", 99000001), ("iPhone Fold", 99000002)]

    m.evaluation = SimpleNamespace(catalog_models=catalog_models)
    asyncio.run(control.cmd_avito_models(Msg()))
    assert "новых для бота: 2" in answers[0] and "99000001" in answers[0] and "22446491" not in answers[0]


def test_old_listings_found_for_the_first_time_do_not_spoil_freshness(tmp_path, monkeypatch):
    import time
    from bot.parser import Card
    store, m = _setup(tmp_path, monkeypatch)

    def card(cid, age):
        return Card(id=cid, title="iPhone 13, 128 ГБ", price=30000, url=f"https://www.avito.ru/stavropol/x_{cid}",
                    published=time.time() - age)

    m.record(card("1", 70), "Ставрополь")
    m.record(card("2", 80), "Ставрополь")
    m.record(card("3", 170000), "Ставрополь")
    assert [round(x, -1) for x in m.recent_lags()] == [70, 80] and m.count("old_found") == 1
    text = control.speed_text()
    assert "медиана 75 с" in text and "не считаем: 1" in text


def test_why_shows_listing_history_and_explains_unknown(tmp_path):
    from types import SimpleNamespace
    from bot.db import Store
    store = Store(tmp_path / "b.sqlite3")
    store.save_listing("1234567890", "https://www.avito.ru/krasnodar/x_1234567890", "13", 128, 30000, "Краснодар", True, "Ира")
    store.note_listing("1234567890", "отсев: <магазин>")
    control.ctx = SimpleNamespace(store=store)
    text = control.why_text("https://www.avito.ru/krasnodar/telefony/iphone_13_1234567890?context=6367c4456789")
    assert "1234567890" in text and "Ира" in text and "отсев: &lt;магазин&gt;" in text
    assert "бот его не видел" in control.why_text("9999999999")
    assert "больше 90 дней" in control.why_text("9999999999")
    assert "Укажите" in control.why_text("")


def test_admin_commands_follow_the_admin_list(monkeypatch):
    from aiogram.types import BotCommand
    calls = []

    class Bot:
        async def set_my_commands(self, commands, scope):
            calls.append(("set", scope.chat_id, [c.command for c in commands]))

        async def delete_my_commands(self, scope):
            calls.append(("delete", scope.chat_id))

    monkeypatch.setattr(settings, "admin_ids", {1})
    asyncio.run(control.sync_commands(Bot(), 5, True))
    asyncio.run(control.sync_commands(Bot(), 1, True))
    asyncio.run(control.sync_commands(Bot(), 5, False))
    assert calls == [("set", 5, ["start", "myid"]), ("set", 1, ["start", "myid"]), ("delete", 5)]


def test_admin_commands_answer_in_private_and_only_group_commands_in_groups(tmp_path, monkeypatch):
    store, _ = _setup(tmp_path, monkeypatch)
    store.add_admin(2, "Вася")

    def msg(text, chat="private", uid=2, sender_chat=None):
        return SimpleNamespace(text=text, caption=None, chat=SimpleNamespace(type=chat), sender_chat=sender_chat,
                               from_user=SimpleNamespace(id=uid))

    def allowed(m):
        return asyncio.run(control.from_admin(m))

    for text in ("/users", "/rotate", "привет", "📊 Статус"):
        assert allowed(msg(text)), text
        assert not allowed(msg(text, "supergroup")), text
        assert not allowed(msg(text, "group", uid=1)), text
    for text in ("/id", "/status", "/status_here@parser_bot", "/status_off", "/speed 5"):
        assert allowed(msg(text, "supergroup")), text
    for text in ("/add_here", "/remove_here", "/channels", "/remove_chat", "/say"):
        assert not allowed(msg(text, "supergroup")), text
    assert not allowed(msg("/status", "supergroup", uid=5))
    assert not allowed(msg("/status", "supergroup", sender_chat=SimpleNamespace(id=-100)))
    assert not allowed(msg("/users", uid=5))


def test_admin_command_typed_in_a_group_is_silently_ignored(tmp_path, monkeypatch):
    from aiogram import Bot, Dispatcher, Router
    from aiogram.filters import Command
    from aiogram.types import Chat, Message, Update, User
    store, _ = _setup(tmp_path, monkeypatch)
    seen = []
    router = Router()
    router.message.filter(control.from_admin)

    @router.message(Command("users", "status_here"))
    async def handler(m: Message):
        seen.append((m.chat.type, m.text))

    dp = Dispatcher()
    dp.include_router(router)
    bot = Bot("1:test")

    def update(n, text, chat_type, chat_id):
        return Update(update_id=n, message=Message(message_id=n, date=datetime.now(), text=text, chat=Chat(id=chat_id, type=chat_type),
                                                   from_user=User(id=1, is_bot=False, first_name="Владелец"),
                                                   entities=[{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]))

    async def run():
        await dp.feed_update(bot, update(1, "/users", "supergroup", -100))
        await dp.feed_update(bot, update(2, "/users", "private", 1))
        await dp.feed_update(bot, update(3, "/status_here", "supergroup", -100))
        await bot.session.close()

    asyncio.run(run())
    assert seen == [("private", "/users"), ("supergroup", "/status_here")]


def test_server_commands_are_for_owners_only(tmp_path, monkeypatch):
    store, m = _setup(tmp_path, monkeypatch)
    store.add_admin(2, "Вася")
    answers, stopped = [], []
    m.remote = SimpleNamespace(open=lambda: ["https://x/c/token"], expires=1.0, port=1, ttl=900, hold=lambda browser: None)

    async def stop():
        stopped.append(1)

    control.ctx.stop = stop

    class Msg:
        def __init__(self, uid):
            self.from_user = SimpleNamespace(id=uid)
            self.chat = SimpleNamespace(type="private", id=uid)

        async def answer(self, text, **kw):
            answers.append(text)

        async def answer_document(self, *a, **kw):
            answers.append("file")

        async def answer_photo(self, *a, **kw):
            answers.append("photo")

    async def noop(*a, **kw):
        return None

    log = tmp_path / "bot.log"
    log.write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(control, "LOG", log)
    args = SimpleNamespace(args="5", command="x")

    async def run():
        for command in (control.cmd_rotate, control.cmd_screen, control.cmd_browser, control.cmd_restart, control.cmd_restart_button,
                        control.cmd_logfile):
            await command(Msg(2))
        for command in (control.cmd_race, control.cmd_probe, control.cmd_scan, control.cmd_compare_city):
            await command(Msg(2), args)
        await control.cb_restart(SimpleNamespace(data="rs:yes", message=None, from_user=SimpleNamespace(id=2),
                                                 answer=lambda *a, **kw: noop()))
        await asyncio.sleep(1.2)

    asyncio.run(run())
    assert len(answers) == 10 and all("владельц" in text for text in answers)
    assert store.get_state("paused") != "1" and not stopped and not control.ctx.race and not control.ctx.scan
    answers.clear()
    asyncio.run(control.cmd_logfile(Msg(1)))
    assert answers == ["file"]


def test_debug_help_and_admin_list_show_only_what_the_viewer_may_use(tmp_path, monkeypatch):
    store, _ = _setup(tmp_path, monkeypatch)
    store.add_admin(2, "Вася")
    owner, admin = control.debug_help(True), control.debug_help(False)
    for command in ("/rotate", "/browser", "/restart", "/logfile", "/race", "/probe", "/scan", "/compare_city", "/say",
                    "/add_tester", "/add_admin"):
        assert command in owner and command not in admin, command
    for command in ("/status_here", "/speed", "/log 50", "/errors", "/ip", "/check", "/why", "/admins", "/testers", "/myid"):
        assert command in owner and command in admin, command
    for command in ("/add_here", "/remove_here", "/channels", "/remove_chat", "/say "):
        assert command not in owner and command not in admin, command
    assert "/say_admins" in owner and "в группу" not in owner and "в группе" not in owner
    assert not {"add_here", "remove_here", "channels", "remove_chat", "say"} & {
        name for names in features.COMMANDS.values() for name in names}
    answers = []

    class Msg:
        def __init__(self, uid):
            self.from_user = SimpleNamespace(id=uid)

        async def answer(self, text, **kw):
            answers.append(text)

    asyncio.run(control.cmd_debug(Msg(2)))
    asyncio.run(control.cmd_admins(Msg(2)))
    asyncio.run(control.cmd_admins(Msg(1)))
    assert answers[0] == admin and "Вася" in answers[1] and "/add_admin" not in answers[1] and "/add_admin" in answers[2]


def test_avito_url_rejects_tricks_that_leave_avito():
    from bot.control import avito_url
    assert avito_url("https://www.avito.ru/krasnodar/telefony/x_1234567890?f=1") == "https://www.avito.ru/krasnodar/telefony/x_1234567890"
    for bad in ("https://evil.com\.avito.ru/k/x_1234567890", "https://[x/_1234567890", "https://u@www.avito.ru/x_1",
                "https://www.avito.ru:444/x_1", "http://www.avito.ru/x_1", "https://evilavito.ru/x_1", "https://www.avito.ru.evil.com/x_1",
                "https://www.avito.ru/x 1", "https://www.avito.ru/x\t1"):
        assert avito_url(bad) is None, bad


def test_log_tail_continues_into_the_rotated_file(tmp_path, monkeypatch):
    log = tmp_path / "bot.log"
    monkeypatch.setattr(control, "LOG", log)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log.with_name("bot.log.1").write_text("".join(f"{stamp},000 INFO bot.monitor: старая {i}\n" for i in range(3)), encoding="utf-8")
    log.write_text(f"{stamp},000 INFO bot.monitor: новая\n", encoding="utf-8")
    assert [control.short(x).split(" ", 1)[1] for x in control.tail_lines(3)] == ["старая 1", "старая 2", "новая"]
    assert len(control.tail_lines(1, border=datetime.now() - timedelta(hours=1))) == 1


def test_errors_command_says_when_the_log_starts_later_than_asked(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    log = tmp_path / "bot.log"
    monkeypatch.setattr(control, "LOG", log)
    start = datetime.now() - timedelta(hours=2)
    fresh = datetime.now() - timedelta(minutes=10)
    log.write_text(f"{start:%Y-%m-%d %H:%M:%S},000 WARNING bot.monitor: Авито ответил 429\n"
                   f"{fresh:%Y-%m-%d %H:%M:%S},000 WARNING bot.monitor: Авито ответил 503\n", encoding="utf-8")

    class Msg:
        from_user = SimpleNamespace(id=1)

        def __init__(self):
            self.answers = []

        async def answer(self, text, **kw):
            self.answers.append(text)

    wide, narrow = Msg(), Msg()
    asyncio.run(control.cmd_errors(wide, SimpleNamespace(args="1440")))
    asyncio.run(control.cmd_errors(narrow, SimpleNamespace(args="60")))
    assert f"В логе есть записи только с {start:%d.%m %H:%M}" in wide.answers[0] and ": 2</b>" in wide.answers[0]
    assert "В логе есть записи только с" not in narrow.answers[0] and ": 1</b>" in narrow.answers[0]
