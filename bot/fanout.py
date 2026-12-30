import asyncio
import logging
import random
import time
from collections.abc import Callable

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import BufferedInputFile

log = logging.getLogger(__name__)
GONE = ("message to delete not found", "message can't be deleted", "message_id_invalid", "message not found")
EDIT_GONE = ("message to edit not found", "message_id_invalid", "message not found")
GONE_KEEP = 20_000
PHOTO_ERRORS = ("image_process_failed", "photo_invalid", "photo_save_file_invalid", "photo_ext_invalid", "file identifier",
                "wrong type of the web page content", "failed to get http url content", "file is too big")


def photo_rejected(error: Exception) -> bool:
    return any(word in str(error).lower() for word in PHOTO_ERRORS)


def fair_order(chats: list[int]) -> list[int]:
    return random.sample(chats, len(chats))


FLOOD_WAIT_MAX_SEC = 30


class Fanout:
    def __init__(self, bot, rate: float = 28.0, per_chat: float = 1.0, quiet: bool = False,
                 on_forbidden: Callable[[int], None] | None = None, parse_mode: str | None = "HTML",
                 order: Callable[[list[int]], list[int]] = fair_order):
        self.bot = bot
        self.quiet = quiet
        self.order = order
        self.parse_mode = parse_mode
        self.rate = rate
        self.per_chat = per_chat
        self.on_forbidden = on_forbidden
        self.lock = asyncio.Lock()
        self.last_global = float("-inf")
        self.last_chat: dict[int, float] = {}
        self.gone: dict[tuple[int, int], None] = {}
        self.flood: dict[int, float] = {}

    def flooded(self, chat_id: int) -> bool:
        until = self.flood.get(chat_id)
        if until is None:
            return False
        if time.monotonic() >= until:
            del self.flood[chat_id]
            return False
        return True

    def note_flood(self, chat_id: int, error: TelegramRetryAfter) -> None:
        self.flood[chat_id] = time.monotonic() + error.retry_after
        log.warning("Telegram ограничил чат %s на %s с — до конца ограничения сообщения в него не шлю и не правлю",
                    self.who(chat_id), error.retry_after)

    def who(self, chat_id: int) -> str:
        return "получатель" if self.quiet else str(chat_id)

    async def _limit(self, chat_id: int) -> None:
        async with self.lock:
            now = time.monotonic()
            shared = max(now, self.last_global + 1 / self.rate) if self.rate > 0 else now
            slot = max(shared, self.last_chat.get(chat_id, float("-inf")) + self.per_chat) if self.per_chat > 0 else shared
            self.last_global = shared
            self.last_chat[chat_id] = slot
        if slot > now:
            await asyncio.sleep(slot - now)

    @staticmethod
    def _caption(text: str) -> str:
        if len(text) <= 1024:
            return text
        cut = text[:1024]
        line = cut.rfind("\n")
        return cut[:line] if line > 0 else cut

    @staticmethod
    def _text(text: str) -> str:
        return text[:4096]

    def _forbidden(self, chat_id: int) -> None:
        if self.on_forbidden:
            try:
                self.on_forbidden(chat_id)
            except Exception:
                log.exception("Ошибка обработки недоступного чата %s", chat_id)

    async def send(self, chat_id: int, photo: bytes | str | None, caption: str, markup=None,
                   silent: bool = False) -> tuple[int | None, str | None]:
        text = self._caption(caption) if photo is not None else self._text(caption)
        for attempt in range(3):
            if self.flooded(chat_id):
                return None, None
            try:
                await self._limit(chat_id)
                if isinstance(photo, bytes):
                    message = await self.bot.send_photo(chat_id, BufferedInputFile(photo, "photo.jpg"), caption=text,
                                                        reply_markup=markup, parse_mode=self.parse_mode,
                                                        disable_notification=silent)
                elif isinstance(photo, str):
                    message = await self.bot.send_photo(chat_id, photo, caption=text, reply_markup=markup,
                                                        parse_mode=self.parse_mode, disable_notification=silent)
                else:
                    message = await self.bot.send_message(chat_id, text, reply_markup=markup, disable_notification=silent,
                                                          disable_web_page_preview=True, parse_mode=self.parse_mode)
                photos = getattr(message, "photo", None) or []
                largest = max(photos, key=lambda item: item.file_size or 0, default=None)
                return message.message_id, largest.file_id if largest else None
            except TelegramRetryAfter as e:
                if e.retry_after > FLOOD_WAIT_MAX_SEC:
                    self.note_flood(chat_id, e)
                    return None, None
                if attempt == 2:
                    log.warning("Не удалось отправить сообщение в %s: %s", self.who(chat_id), e)
                    return None, None
                await asyncio.sleep(e.retry_after)
            except TelegramForbiddenError as e:
                self._forbidden(chat_id)
                log.warning("Чат %s недоступен: %s", self.who(chat_id), e)
                return None, None
            except TelegramBadRequest as e:
                if photo is not None and photo_rejected(e):
                    log.warning("Telegram не принял фото для %s (%s), отправляю текстом", self.who(chat_id), e)
                    return await self.send(chat_id, None, caption, markup, silent)
                log.warning("Не удалось отправить сообщение в %s: %s", self.who(chat_id), e)
                return None, None
            except Exception as e:
                log.warning("Не удалось отправить сообщение в %s: %s", self.who(chat_id), e)
                return None, None
        return None, None

    async def broadcast(self, chats: list[int], photo: bytes | None, caption: str, markup=None,
                        silent: set[int] | frozenset[int] = frozenset()) -> dict[int, int]:
        sent: dict[int, int] = {}
        if not chats:
            return sent
        chats = self.order(list(chats))
        if not isinstance(photo, bytes):
            results = await asyncio.gather(*(self.send(chat, None, caption, markup, chat in silent) for chat in chats))
            return {chat: message_id for chat, (message_id, _) in zip(chats, results) if message_id is not None}
        rest = chats
        file_id = None
        rejected = False
        while rest and file_id is None and not rejected:
            chat, *rest = rest
            message_id, file_id = await self.send(chat, photo, caption, markup, chat in silent)
            if message_id is not None:
                sent[chat] = message_id
                rejected = file_id is None
        if not rest:
            return sent
        results = await asyncio.gather(*(self.send(chat, file_id, caption, markup, chat in silent) for chat in rest))
        sent.update({chat: message_id for chat, (message_id, _) in zip(rest, results) if message_id is not None})
        return sent

    def removed(self, chat_id: int, message_id: int, error: Exception) -> bool:
        if not any(word in str(error).lower() for word in EDIT_GONE):
            return False
        if len(self.gone) >= GONE_KEEP:
            self.gone.pop(next(iter(self.gone)))
        self.gone[(chat_id, message_id)] = None
        log.info("Пост %s в %s удалён в чате — больше его не обновляю", message_id, chat_id)
        return True

    async def edit_caption(self, chat_id: int, message_id: int, caption: str, markup=None) -> bool:
        if (chat_id, message_id) in self.gone or self.flooded(chat_id):
            return False
        try:
            await self._limit(chat_id)
            await self.bot.edit_message_caption(chat_id=chat_id, message_id=message_id,
                                                caption=self._caption(caption), reply_markup=markup,
                                                parse_mode=self.parse_mode)
            return True
        except TelegramRetryAfter as e:
            self.note_flood(chat_id, e)
        except TelegramForbiddenError as e:
            self._forbidden(chat_id)
            log.warning("Чат %s недоступен: %s", self.who(chat_id), e)
        except TelegramBadRequest as e:
            if "not modified" in str(e).lower():
                return True
            if "no caption" in str(e).lower():
                return await self.edit_text(chat_id, message_id, caption, markup)
            if self.removed(chat_id, message_id, e):
                return False
            log.warning("Не удалось обновить пост в %s: %s", chat_id, e)
        except Exception as e:
            log.warning("Не удалось обновить пост в %s: %s", chat_id, e)
        return False

    async def edit_text(self, chat_id: int, message_id: int, text: str, markup=None) -> bool:
        if (chat_id, message_id) in self.gone:
            return False
        try:
            await self._limit(chat_id)
            await self.bot.edit_message_text(text=self._text(text), chat_id=chat_id, message_id=message_id, reply_markup=markup,
                                             parse_mode=self.parse_mode, disable_web_page_preview=True)
            return True
        except TelegramBadRequest as e:
            if "not modified" in str(e).lower():
                return True
            if self.removed(chat_id, message_id, e):
                return False
            log.warning("Не удалось обновить текст поста в %s: %s", chat_id, e)
        except Exception as e:
            log.warning("Не удалось обновить текст поста в %s: %s", chat_id, e)
        return False

    async def delete(self, chat_id: int, message_id: int) -> bool:
        try:
            await self._limit(chat_id)
            await self.bot.delete_message(chat_id=chat_id, message_id=message_id)
            return True
        except TelegramForbiddenError as e:
            self._forbidden(chat_id)
            log.warning("Чат %s недоступен: %s", self.who(chat_id), e)
            return True
        except TelegramBadRequest as e:
            if any(word in str(e).lower() for word in GONE):
                log.info("Пост в %s уже удалён или его нельзя удалить: %s", chat_id, e)
                return True
            log.warning("Не удалось удалить пост в %s: %s", chat_id, e)
        except Exception as e:
            log.warning("Не удалось удалить пост в %s: %s", chat_id, e)
        return False
