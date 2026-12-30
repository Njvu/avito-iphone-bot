import asyncio
import logging
from datetime import datetime

from bot import userbot, yookassa

log = logging.getLogger(__name__)
SWEEP_SEC = 60


class Renewals:
    def __init__(self, bot):
        self.bot = bot

    async def sweep(self) -> None:
        now, free = datetime.now(), userbot.free_ids()
        userbot.billing.release_promos(now)
        try:
            await yookassa.sweep(self.bot, now)
        except Exception:
            log.exception("Проверка платежей ЮKassa не удалась")
        for uid, kind, ends in userbot.billing.due_reminders(now, free):
            await userbot.remind(self.bot, uid, kind, ends)
        ending = {uid for uid, _ in userbot.users.access_expired(datetime.now())}
        for uid in userbot.billing.take_expired(now, free | ending):
            try:
                await userbot.close_subscription(self.bot, uid)
            except Exception:
                log.exception("Не удалось закрыть подписку %s", uid)

    async def run(self):
        while True:
            await self.sweep()
            await asyncio.sleep(SWEEP_SEC)
