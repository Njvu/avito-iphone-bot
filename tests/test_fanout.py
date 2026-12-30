import asyncio
from types import SimpleNamespace

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendPhoto

import bot.fanout as fanout


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    async def sleep(self, seconds):
        self.now += max(seconds, 0)


class Bot:
    def __init__(self, clock, fail=None):
        self.clock, self.fail = clock, fail or {}
        self.calls = []
        self.next_id = 1

    async def _sent(self, kind, chat_id, payload, caption):
        self.calls.append((self.clock.now, kind, chat_id, payload, caption))
        error = self.fail.get(chat_id)
        if error:
            if isinstance(error, list):
                error = error.pop(0) if error else None
            if error:
                raise error
        self.next_id += 1
        photo = [SimpleNamespace(file_id="small", file_size=1), SimpleNamespace(file_id="big", file_size=9)]
        return SimpleNamespace(message_id=self.next_id, photo=photo if kind == "photo" else None)

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None, parse_mode=None, disable_notification=False):
        return await self._sent("photo", chat_id, photo if isinstance(photo, str) else "bytes", caption)

    async def send_message(self, chat_id, text, reply_markup=None, disable_web_page_preview=None, parse_mode=None,
                           disable_notification=False):
        return await self._sent("text", chat_id, None, text)

    async def edit_message_caption(self, chat_id, message_id, caption, reply_markup=None, parse_mode=None):
        self.calls.append((self.clock.now, "edit", chat_id, message_id, caption))
        if chat_id in self.fail:
            raise self.fail[chat_id]

    async def delete_message(self, chat_id, message_id):
        self.calls.append((self.clock.now, "delete", chat_id, message_id, None))

    async def edit_message_text(self, text, chat_id, message_id, reply_markup=None, parse_mode=None,
                                disable_web_page_preview=None):
        self.calls.append((self.clock.now, "edit_text", chat_id, message_id, text))


class NoPhotos(Bot):
    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None, parse_mode=None, disable_notification=False):
        if chat_id in self.fail:
            return await super().send_photo(chat_id, photo, caption, reply_markup, parse_mode, disable_notification)
        self.calls.append((self.clock.now, "photo", chat_id, photo if isinstance(photo, str) else "bytes", caption))
        raise TelegramBadRequest(METHOD, "Bad Request: IMAGE_PROCESS_FAILED")


def setup(monkeypatch, fail=None, **kw):
    clock = Clock()
    monkeypatch.setattr(fanout.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(fanout.asyncio, "sleep", clock.sleep)
    bot = Bot(clock, fail)
    kw.setdefault("order", list)
    return fanout.Fanout(bot, **kw), bot


def test_each_broadcast_goes_out_in_its_own_order(monkeypatch):
    assert fanout.Fanout(object()).rate == 28.0 and fanout.Fanout(object()).order is fanout.fair_order
    fanout.random.seed(7)
    orders = {tuple(fanout.fair_order(list(range(20)))) for _ in range(5)}
    assert len(orders) == 5 and all(sorted(o) == list(range(20)) for o in orders)
    f, bot = setup(monkeypatch, rate=0, per_chat=0, order=lambda chats: chats[::-1])
    sent = asyncio.run(f.broadcast([1, 2, 3, 4], b"jpg", "Подпись"))
    assert set(sent) == {1, 2, 3, 4} and [c[2] for c in bot.calls] == [4, 3, 2, 1]


METHOD = SendPhoto(chat_id=1, photo="x")


def test_broadcast_uploads_once_then_reuses_file_id_within_rate(monkeypatch):
    f, bot = setup(monkeypatch, rate=10)
    sent = asyncio.run(f.broadcast([1, 2, 3, 4], b"jpg", "Подпись"))
    assert set(sent) == {1, 2, 3, 4}
    payloads = [c[3] for c in bot.calls]
    assert payloads[0] == "bytes" and payloads[1:] == ["big"] * 3
    times = [c[0] for c in bot.calls]
    assert all(b - a >= 0.1 - 1e-9 for a, b in zip(times, times[1:]))


def test_first_failed_upload_moves_to_next_chat(monkeypatch):
    f, bot = setup(monkeypatch, fail={1: TelegramBadRequest(METHOD, "chat not found")})
    sent = asyncio.run(f.broadcast([1, 2, 3], b"jpg", "Подпись"))
    assert set(sent) == {2, 3} and [c[3] for c in bot.calls] == ["bytes", "bytes", "big"]


def test_one_message_per_second_per_chat(monkeypatch):
    f, bot = setup(monkeypatch, rate=100, per_chat=1.0)

    async def three():
        await f.send(5, None, "a")
        await f.edit_caption(5, 2, "b")
        await f.delete(5, 2)

    asyncio.run(three())
    times = [c[0] for c in bot.calls]
    assert times[1] - times[0] >= 1.0 and times[2] - times[1] >= 1.0


def test_retry_after_is_respected_and_forbidden_reported(monkeypatch):
    blocked = []
    f, bot = setup(monkeypatch, fail={1: [TelegramRetryAfter(METHOD, "flood", 7)],
                                      2: TelegramForbiddenError(METHOD, "bot was blocked")},
                   on_forbidden=blocked.append)
    first = asyncio.run(f.send(1, None, "a"))
    assert first[0] is not None and bot.calls[1][0] - bot.calls[0][0] >= 7
    assert asyncio.run(f.send(2, None, "a")) == (None, None) and blocked == [2]


def test_long_caption_is_cut_on_a_line_and_not_modified_is_success(monkeypatch):
    f, bot = setup(monkeypatch, fail={9: TelegramBadRequest(METHOD, "message is not modified")})
    caption = "\n".join(f"строка {i} " + "х" * 40 for i in range(40))
    asyncio.run(f.send(1, "file", caption))
    cut = bot.calls[-1][4]
    assert len(cut) <= 1024 and caption.startswith(cut) and caption[len(cut)] == "\n"
    assert asyncio.run(f.edit_caption(9, 1, "a"))


def test_text_post_is_completed_when_it_has_no_caption():
    import asyncio
    from types import SimpleNamespace
    from aiogram.exceptions import TelegramBadRequest
    from bot.fanout import Fanout
    edits = []

    class TextOnly:
        async def edit_message_caption(self, **kwargs):
            raise TelegramBadRequest(SimpleNamespace(), "Bad Request: there is no caption in the message to edit")

        async def edit_message_text(self, **kwargs):
            edits.append(kwargs)

    assert asyncio.run(Fanout(TextOnly(), rate=0, per_chat=0).edit_caption(1, 2, "новый текст"))
    assert edits[0]["text"] == "новый текст" and edits[0]["message_id"] == 2


def test_one_busy_chat_does_not_hold_up_the_others():
    import asyncio
    import time
    from bot.fanout import Fanout
    f = Fanout(object(), rate=1000, per_chat=0.3)

    async def run():
        order = []

        async def go(chat):
            await f._limit(chat)
            order.append((chat, time.monotonic()))

        started = time.monotonic()
        await asyncio.gather(go(1), go(1), go(2))
        return order, started

    order, started = asyncio.run(run())
    assert [c for c, _ in order] == [1, 2, 1]
    assert order[1][1] - started < 0.1 and order[2][1] - started >= 0.29


def test_delete_counts_gone_and_blocked_messages_as_done(monkeypatch):
    from aiogram.exceptions import TelegramNetworkError
    blocked = []
    f, bot = setup(monkeypatch, on_forbidden=blocked.append)
    errors = {1: TelegramBadRequest(METHOD, "Bad Request: message to delete not found"),
              2: TelegramBadRequest(METHOD, "Bad Request: message can't be deleted for everyone"),
              3: TelegramForbiddenError(METHOD, "Forbidden: bot was blocked by the user"),
              4: TelegramNetworkError(METHOD, "timeout"),
              5: TelegramBadRequest(METHOD, "Bad Request: chat not found")}

    async def delete_message(chat_id, message_id):
        raise errors[chat_id]

    bot.delete_message = delete_message
    results = {chat: asyncio.run(f.delete(chat, 1)) for chat in errors}
    assert results == {1: True, 2: True, 3: True, 4: False, 5: False} and blocked == [3]


def no_photos(monkeypatch, fail=None):
    clock = Clock()
    monkeypatch.setattr(fanout.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(fanout.asyncio, "sleep", clock.sleep)
    bot = NoPhotos(clock, fail)
    return fanout.Fanout(bot, order=list), bot


def test_rejected_photo_goes_out_as_text_to_everyone(monkeypatch):
    f, bot = no_photos(monkeypatch)
    caption = "\n".join(f"строка {i} " + "х" * 40 for i in range(40))
    sent = asyncio.run(f.broadcast([1, 2, 3], b"jpg", caption))
    assert set(sent) == {1, 2, 3}
    assert [(kind, chat) for _, kind, chat, _, _ in bot.calls] == [("photo", 1), ("text", 1), ("text", 2), ("text", 3)]
    assert all(text == caption for _, kind, _, _, text in bot.calls if kind == "text")


def test_rejected_photo_after_a_missing_chat_skips_only_that_chat(monkeypatch):
    f, bot = no_photos(monkeypatch, fail={1: TelegramBadRequest(METHOD, "Bad Request: chat not found")})
    sent = asyncio.run(f.broadcast([1, 2, 3], b"jpg", "Подпись"))
    assert set(sent) == {2, 3}
    assert [(kind, chat) for _, kind, chat, _, _ in bot.calls] == [("photo", 1), ("photo", 2), ("text", 2), ("text", 3)]


def test_rejected_file_id_falls_back_to_text_and_other_errors_do_not(monkeypatch):
    f, bot = no_photos(monkeypatch)
    assert asyncio.run(f.send(4, "file", "Подпись"))[0] is not None and bot.calls[-1][1] == "text"
    f, bot = setup(monkeypatch, fail={5: TelegramBadRequest(METHOD, "Bad Request: can't parse entities")})
    assert asyncio.run(f.send(5, b"jpg", "Подпись")) == (None, None) and [c[1] for c in bot.calls] == ["photo"]


def test_text_edit_waits_for_the_chat_slot(monkeypatch):
    f, bot = setup(monkeypatch, rate=100, per_chat=1.0)

    async def both():
        await f.send(5, None, "a")
        await f.edit_text(5, 2, "b")

    asyncio.run(both())
    assert [c[1] for c in bot.calls] == ["text", "edit_text"] and bot.calls[1][0] - bot.calls[0][0] >= 1.0


def test_long_flood_ban_stops_sends_and_edits_to_that_chat_until_it_ends(monkeypatch):
    f, bot = setup(monkeypatch, fail={1: [TelegramRetryAfter(METHOD, "flood", 53698)]})
    assert asyncio.run(f.send(1, None, "a")) == (None, None)
    calls = len(bot.calls)
    assert asyncio.run(f.send(1, None, "b")) == (None, None)
    assert asyncio.run(f.edit_caption(1, 5, "c")) is False
    assert len(bot.calls) == calls
    assert asyncio.run(f.send(2, None, "d"))[0] is not None
    bot.clock.now += 53699
    assert asyncio.run(f.send(1, None, "e"))[0] is not None
