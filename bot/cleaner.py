import asyncio
import logging
from datetime import datetime

log = logging.getLogger(__name__)
SWEEP_SEC = 60


class Cleaner:
    def __init__(self, users, fanout, store=None):
        self.users = users
        self.fanout = fanout
        self.store = store
        self.pruned_day = None

    async def sweep(self) -> None:
        if self.pruned_day != datetime.now().date():
            self.pruned_day = datetime.now().date()
            log.info("Старых доставок удалено из базы: %s", self.users.prune(datetime.now()))
            if self.store is not None:
                log.info("Старых объявлений удалено из базы: %s", self.store.prune(datetime.now()))
        for card_id, uid, message_id in self.users.expired(datetime.now()):
            try:
                if await self.fanout.delete(uid, message_id):
                    self.users.mark_deleted(card_id, uid)
            except Exception:
                log.exception("Не удалось удалить объявление %s для %s", card_id, uid)

    async def run(self):
        while True:
            await self.sweep()
            await asyncio.sleep(SWEEP_SEC)
