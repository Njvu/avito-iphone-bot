import asyncio
import logging
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramNetworkError, TelegramServerError, TelegramUnauthorizedError

import bot.__main__ as ui
from bot.config import settings


@pytest.mark.parametrize("token, message", [("", ui.NO_TOKEN), ("123456:your-token-from-BotFather", ui.NO_TOKEN),
                                            ("abc", ui.BAD_TOKEN)])
def test_bad_or_missing_token_gives_clear_bilingual_message(monkeypatch, token, message):
    monkeypatch.setattr(settings, "bot_token", token)
    with pytest.raises(SystemExit) as e:
        ui.make_bot()
    assert str(e.value) == message and "BOT_TOKEN" in message and "@BotFather" in message


def test_own_bot_api_server_is_used_directly_without_the_proxy(monkeypatch):
    monkeypatch.setattr(settings, "tg_proxy", "socks5://10.77.0.1:1080")
    monkeypatch.setattr(settings, "tg_api_url", "http://127.0.0.1:8081")
    session = ui.telegram_session()
    assert session.api.base == "http://127.0.0.1:8081/bot{token}/{method}" and session.proxy is None
    monkeypatch.setattr(settings, "tg_api_url", "")
    session = ui.telegram_session()
    assert session.api.base.startswith("https://api.telegram.org/") and session.proxy == "socks5://10.77.0.1:1080"


class FlakyBot:
    def __init__(self, *errors):
        self.errors, self.calls = list(errors), 0

    async def me(self):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return SimpleNamespace(username="YourIphoneBot")


def test_wrong_token_still_stops_with_a_clear_message():
    with pytest.raises(SystemExit) as e:
        asyncio.run(ui.wait_telegram(FlakyBot(TelegramUnauthorizedError(None, "Unauthorized")), asyncio.Event()))
    assert "Неверный BOT_TOKEN" in str(e.value)


def test_without_telegram_the_bot_keeps_waiting_and_connects_when_it_answers(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(ui, "TG_RETRY_SEC", 0)
    bot = FlakyBot(TelegramNetworkError(None, "timeout"), TelegramServerError(None, "Bad Gateway"), asyncio.TimeoutError())
    assert asyncio.run(ui.wait_telegram(bot, asyncio.Event())) is True
    assert bot.calls == 4
    assert caplog.text.count("Нет связи с Telegram") == 1 and "TG_PROXY" in caplog.text
    assert "Telegram снова отвечает после 3 неудачных попыток: бот @YourIphoneBot" in caplog.text


def test_stop_while_waiting_for_telegram_ends_the_wait(monkeypatch):
    monkeypatch.setattr(ui, "TG_RETRY_SEC", 60)

    async def run():
        stop = asyncio.Event()
        bot = FlakyBot(*[TelegramNetworkError(None, "timeout")] * 5)
        asyncio.get_running_loop().call_later(0.05, stop.set)
        return await ui.wait_telegram(bot, stop), bot.calls

    assert asyncio.run(run()) == (False, 1)


def test_busy_port_disables_only_the_captcha_page(monkeypatch):
    async def busy(self):
        raise OSError(10048, "address in use")

    monkeypatch.setattr(settings, "remote_enabled", True)
    monkeypatch.setattr(ui.RemoteControl, "start", busy)
    assert asyncio.run(ui.start_remote(object())) is None
