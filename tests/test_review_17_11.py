import asyncio
import logging


from bot import control
from bot.fanout import Fanout


def stamp(moment):
    return moment.isoformat(timespec="seconds")


def test_quiet_fanout_keeps_ids_out_of_the_log(caplog):
    class Broken:
        async def send_message(self, *args, **kwargs):
            raise RuntimeError("нет")

    with caplog.at_level(logging.WARNING):
        asyncio.run(Fanout(Broken(), rate=0, per_chat=0, quiet=True).send(555777, None, "текст"))
        asyncio.run(Fanout(Broken(), rate=0, per_chat=0).send(555888, None, "текст"))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "555777" not in text and "получатель" in text and "555888" in text


class Saying:
    def __init__(self):
        self.said = 0

    async def answer(self, text, **kwargs):
        self.said += 1
        raise RuntimeError("telegram недоступен")


class Blocked:
    proxy = "http://p.example:1"

    async def ip_blocked(self):
        return True


class Remote:
    async def unblock(self, browser):
        return "IP сменён"


def test_browser_unblock_survives_a_failed_message():
    chat = Saying()
    assert asyncio.run(control.unblock_screen(chat, Remote(), Blocked())) == "IP сменён\n" and chat.said == 1
