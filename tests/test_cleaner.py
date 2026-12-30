from bot.cleaner import Cleaner
import asyncio
from datetime import datetime

import bot.cleaner as cleaner


class Users:
    def __init__(self, rows):
        self.rows, self.marked = rows, []

    def prune(self, now):
        return 0

    def expired(self, now):
        assert isinstance(now, datetime)
        return self.rows

    def mark_deleted(self, card_id, uid):
        self.marked.append((card_id, uid))


class Fanout:
    def __init__(self, fail=()):
        self.deleted, self.fail = [], fail

    async def delete(self, chat_id, message_id):
        if chat_id in self.fail:
            raise RuntimeError("сбой")
        self.deleted.append((chat_id, message_id))
        return True


def test_sweep_deletes_expired_and_survives_one_failure():
    users = Users([("a", 1, 10), ("b", 2, 20), ("c", 3, 30)])
    fanout = Fanout(fail={2})
    asyncio.run(cleaner.Cleaner(users, fanout).sweep())
    assert fanout.deleted == [(1, 10), (3, 30)]
    assert users.marked == [("a", 1), ("c", 3)]


def test_old_deliveries_are_pruned_once_a_day():
    import asyncio
    calls = []

    class Users:
        def prune(self, now):
            calls.append(now)
            return 0

        def expired(self, now):
            return []

    cleaner = Cleaner(Users(), None)
    asyncio.run(cleaner.sweep())
    asyncio.run(cleaner.sweep())
    assert len(calls) == 1


def test_failed_delete_is_retried_on_the_next_sweep():
    class Flaky(Fanout):
        async def delete(self, chat_id, message_id):
            return chat_id != 2

    users = Users([("a", 1, 10), ("b", 2, 20)])
    asyncio.run(cleaner.Cleaner(users, Flaky()).sweep())
    assert users.marked == [("a", 1)]


def test_old_listings_are_pruned_once_a_day():
    calls = []

    class Store:
        def prune(self, now):
            calls.append(now)
            return 3

    sweeper = Cleaner(Users([]), Fanout(), Store())
    asyncio.run(sweeper.sweep())
    asyncio.run(sweeper.sweep())
    assert len(calls) == 1 and isinstance(calls[0], datetime)
