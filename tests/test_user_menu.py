import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

from aiogram.types import FSInputFile

from bot import userbot
from bot.config import settings
from bot.users import Users
from test_app_consent import PhotoBot
from test_userbot import Message, run, store  # noqa: F401


def ready(store, monkeypatch):
    monkeypatch.setattr(userbot.control, "live_target", lambda: None)
    store.touch(1, "Имя", "nick")
    store.set_role(1, "tester")
    return Message(1)


def test_app_screen_cover_is_uploaded_once_then_sent_by_file_id(store, monkeypatch):
    m = ready(store, monkeypatch)
    m.bot = PhotoBot()
    run(userbot.cmd_start(m))
    assert isinstance(m.bot.shots[-1][1], FSInputFile) and m.bot.shots[-1][2] == userbot.APP_WELCOME
    run(userbot.cmd_start(m))
    assert m.bot.shots[-1][1] == "sent-id"


def test_screens_swap_cover_and_caption_in_the_same_message(store):
    m = Message(1)
    m.photo = [SimpleNamespace(file_id="banner-id")]
    run(userbot.show(m, ("Текст", None), "sub"))
    assert m.deleted == 0 and m.edits[-1][0] == "Текст" and str(m.media.path).endswith("sub.png")
    run(userbot.show(m, ("Ещё", None), "welcome"))
    assert str(m.media.path).endswith("welcome.png")
    run(userbot.show(m, ("Снова", None), "sub"))
    assert m.media == "banner-id"


def test_old_text_screen_is_replaced_by_a_cover(store):
    m = Message(1)
    m.photo = None
    run(userbot.show(m, ("Текст", None), "sub"))
    assert m.deleted == 1 and m.photos[-1][1] == "Текст"


def test_every_chat_screen_has_its_cover_file():
    names = ["welcome", "closed", "sub", "paid", "reminder", "ended", "menu", "support", "terms", "error", "help"]
    assert all((userbot.ASSETS / f"{name}.png").exists() for name in names)


def test_opening_the_start_screen_removes_only_remembered_service_messages(store, monkeypatch):
    m = ready(store, monkeypatch)
    userbot.service_messages.clear()
    userbot.remember(1, 600, 601)
    command = m.message_id
    run(userbot.cmd_start(m))
    chat, ids = m.bot.removed[-1]
    assert chat == 1 and ids == [600, 601, command]
    assert userbot.service_messages[1] == [701]


def restart(store):
    userbot.setup(store, lambda: set())


def test_service_messages_and_covers_survive_a_restart(store, monkeypatch):
    m = ready(store, monkeypatch)
    run(userbot.cmd_start(m))
    shown = list(userbot.service_messages[1])
    restart(store)
    assert userbot.service_messages[1] == shown and userbot.cover_ids
    run(userbot.cmd_start(m))
    assert m.bot.sent[-1][0] == 1
    restart(store)
    assert userbot.service_messages[1] == [702]


def test_changed_cover_file_is_uploaded_again(store, monkeypatch):
    m = ready(store, monkeypatch)
    m.bot = PhotoBot()
    run(userbot.cmd_start(m))
    run(userbot.cmd_start(m))
    assert m.bot.shots[-1][1] == "sent-id"
    monkeypatch.setattr(userbot, "cover_key", lambda image: f"{image}:new-size")
    run(userbot.cmd_start(m))
    assert isinstance(m.bot.shots[-1][1], FSInputFile)


def test_new_bot_token_does_not_reuse_old_bot_cover_ids(store, monkeypatch):
    m = ready(store, monkeypatch)
    m.bot = PhotoBot()
    monkeypatch.setattr(settings, "bot_token", "111:old", raising=False)
    run(userbot.cmd_start(m))
    run(userbot.cmd_start(m))
    assert m.bot.shots[-1][1] == "sent-id"
    monkeypatch.setattr(settings, "bot_token", "222:new", raising=False)
    run(userbot.cmd_start(m))
    assert isinstance(m.bot.shots[-1][1], FSInputFile)


def test_auto_delete_is_off_by_default(store):
    store.touch(1, "", "")
    assert list(userbot.TTL_TITLES)[0] == 0 and userbot.TTL_TITLES[0] == "Не удалять" and store.ttl(1) == 0


def sent(users, card_id, uid, hours_ago):
    users.add_delivery(card_id, uid, 100)
    moment = (datetime.now() - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    users.db.execute("UPDATE deliveries SET sent_at=? WHERE card_id=? AND user_id=?", (moment, card_id, uid))


def test_old_database_gets_new_columns():
    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined_at TEXT, seen_at TEXT,"
                     " role TEXT DEFAULT 'guest', paused INTEGER DEFAULT 0, onboarded INTEGER DEFAULT 0,"
                     " filters TEXT DEFAULT '');"
                     "CREATE TABLE deliveries (card_id TEXT, user_id INTEGER, message_id INTEGER,"
                     " PRIMARY KEY(card_id, user_id));"
                     "INSERT INTO users(id) VALUES(1); INSERT INTO deliveries VALUES('a', 1, 5);")
    users = Users(db)
    assert users.ttl(1) == 0 and users.delivered("a") == {1}
    assert users.expired(datetime.now()) == []


def test_expired_respects_each_users_period_and_telegram_limit():
    users = Users(sqlite3.connect(":memory:"))
    for uid in (1, 2, 3):
        users.touch(uid, "", "")
    users.set_ttl(1, 720)
    users.set_ttl(2, 60)
    sent(users, "fresh", 1, 1)
    sent(users, "old", 1, 13)
    sent(users, "too old", 1, 48)
    sent(users, "hour", 2, 2)
    sent(users, "never", 3, 30)
    assert sorted(users.expired(datetime.now())) == [("hour", 2, 100), ("old", 1, 100)]
    users.mark_deleted("old", 1)
    assert users.expired(datetime.now()) == [("hour", 2, 100)]
    assert users.delivered("old") == {1}


def test_counts_for_today_and_total():
    users = Users(sqlite3.connect(":memory:"))
    users.touch(1, "", "")
    sent(users, "a", 1, 0)
    sent(users, "b", 1, 72)
    assert users.counts_for(1) == {"today": 1, "total": 2}
