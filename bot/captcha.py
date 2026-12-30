import asyncio
import logging
from bot.i18n import tr

from aiogram import Bot
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

log = logging.getLogger(__name__)

NEW_IMAGE = "__new__"


def new_image_row() -> list[list[InlineKeyboardButton]]:
    return [[InlineKeyboardButton(text=tr("🔄 Другая картинка"), callback_data="cap:new")]]


def web_link(links: list[str] | None) -> str | None:
    return next((u for u in links or [] if u.startswith("https://")), None)


def markup(link: str | None, with_new: bool) -> InlineKeyboardMarkup | None:
    rows = ([[InlineKeyboardButton(text=tr("🧩 Решить капчу"), url=link)]] if link else []) + (new_image_row() if with_new else [])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def captcha_caption(kind: str | None, links: list[str] | None, owner: bool = True) -> str:
    lines = [tr("🧩 Авито просит капчу, поиск ждёт.")]
    if web_link(links):
        lines.append(tr("Нажмите «🧩 Решить капчу» — откроется браузер бота, решайте прямо с телефона: нажимайте и "
                        "тяните по картинке. Ссылка действует 15 минут."))
    elif links:
        lines.append(tr("Откройте и решите в браузере бота:\n") + "\n".join(links))
    elif not owner and kind != "text":
        lines.append(tr("Её решают в браузере бота — ссылку получили владельцы."))
    if kind == "text":
        lines.append((tr("Или ответьте") if links else tr("Ответьте")) + tr(" на это сообщение символами с картинки (reply)."))
    return "\n".join(lines)


class CaptchaRelay:
    def __init__(self, bot: Bot):
        self.bot = bot
        self.messages: set[tuple[int, int]] = set()
        self.answers: asyncio.Queue[str] = asyncio.Queue()

    async def ask(self, image: bytes, admins: set[int], kind: str | None, links: list[str], owners: set[int],
                  with_new: bool = True, note: str = ""):
        self.drain()
        for uid in admins:
            mine = links if uid in owners else []
            try:
                msg = await self.bot.send_photo(uid, BufferedInputFile(image, "captcha.png"),
                                                caption=note + captcha_caption(kind, mine, uid in owners),
                                                reply_markup=markup(web_link(mine), with_new))
                self.messages.add((uid, msg.message_id))
            except Exception as e:
                log.warning("Не удалось отправить капчу админу %s: %s", uid, e)

    async def notify(self, admins: set[int], text: str, image: bytes | None = None):
        for uid in admins:
            try:
                if image:
                    await self.bot.send_photo(uid, BufferedInputFile(image, "page.png"), caption=text)
                else:
                    await self.bot.send_message(uid, text)
            except Exception as e:
                log.warning("Не удалось написать админу %s: %s", uid, e)

    def is_reply(self, m: Message) -> bool:
        r = m.reply_to_message
        return bool(r and (m.chat.id, r.message_id) in self.messages)

    def answer(self, text: str):
        self.answers.put_nowait(text.strip())

    def drain(self):
        while not self.answers.empty():
            self.answers.get_nowait()

    async def wait(self, minutes: float) -> str | None:
        try:
            return await asyncio.wait_for(self.answers.get(), minutes * 60)
        except asyncio.TimeoutError:
            return None

    def close(self):
        self.messages.clear()
        self.drain()
