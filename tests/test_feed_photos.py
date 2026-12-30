import asyncio
import json

import bot.feed as feed
from bot.matching import Filters
from test_feed import KRD, card, due_now, make, offer, run_jobs

PHOTO = ["https://00.img.avito.st/image/1/a.jpg", "https://00.img.avito.st/image/1/b.jpg"]


def photos_then(monkeypatch, answers):
    calls = []

    async def photo(urls):
        calls.append(list(urls))
        return answers.pop(0) if answers else b"img"

    monkeypatch.setattr(feed.UserFeed, "first_photo", staticmethod(photo))
    return calls


def with_photos(cid="1"):
    c = card(cid)
    c.photos = list(PHOTO)
    return c


def test_first_photo_tries_the_next_picture_when_one_fails(monkeypatch):
    tried = []

    async def download(urls, limit):
        tried.append(urls[0])
        if urls[0].endswith("a.jpg"):
            raise TimeoutError
        return [b"jpeg-b"]

    monkeypatch.setattr(feed, "download_photos", download)
    assert asyncio.run(feed.UserFeed.first_photo(PHOTO)) == b"jpeg-b" and tried == PHOTO


def test_first_photo_gives_up_after_the_time_budget(monkeypatch):
    async def slow(urls, limit):
        await asyncio.sleep(1)
        return [b"late"]

    monkeypatch.setattr(feed, "download_photos", slow)
    monkeypatch.setattr(feed, "PHOTO_BUDGET", 0.05)
    assert asyncio.run(feed.UserFeed.first_photo(PHOTO)) is None


def test_person_who_wants_photos_waits_for_the_check_instead_of_a_text_post(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD, send_photos=False), frozenset())],
                monkeypatch)
    calls = photos_then(monkeypatch, [None, b"img"])
    offer(f, with_photos())
    run_jobs(m)
    assert f.fanout.sent[0][0] == [2] and f.fanout.photos[0] is None
    assert f.fanout.sent[1][0] == [1] and f.fanout.photos[1] == b"img" and len(calls) == 2
    assert f.users.deliveries == {("1", 2): 102, ("1", 1): 101} and not f.users.checks


def test_waiting_person_survives_page_retries(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    photos_then(monkeypatch, [None, b"img"])
    m.page_failures = 1
    offer(f, with_photos())
    run_jobs(m)
    assert f.fanout.sent == [] and json.loads(f.users.checks["1"][1])["held"] == [1]
    due_now(f)
    f.recheck()
    run_jobs(m)
    assert f.fanout.sent[0][0] == [1] and f.fanout.photos == [b"img"] and not f.users.checks


def test_waiting_person_still_gets_the_post_when_the_page_never_opens(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    photos_then(monkeypatch, [None])
    m.page_failures = 99
    offer(f, with_photos())
    run_jobs(m)
    for _ in range(len(feed.RECHECK_DELAYS)):
        due_now(f)
        f.recheck()
        run_jobs(m)
    assert f.fanout.sent == []
    due_now(f)
    f.recheck()
    run_jobs(m)
    assert f.fanout.sent[0][0] == [1] and f.fanout.photos == [b"img"] and not f.users.checks


def test_listing_without_any_pictures_is_still_posted_at_once(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    offer(f, card())
    run_jobs(m)
    assert f.fanout.sent[0][0] == [1] and f.fanout.photos == [None]


def flaky_telegram(f, down):
    send = f.fanout.broadcast

    async def broadcast(chats, photo, caption, markup=None, silent=frozenset()):
        result = await send(chats, photo, caption, markup, silent)
        return {uid: mid for uid, mid in result.items() if uid not in down}

    f.fanout.broadcast = broadcast


def test_person_whose_send_failed_gets_the_post_when_the_page_never_opens(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch)
    down = {2}
    flaky_telegram(f, down)
    m.page_failures = 99
    offer(f, card())
    run_jobs(m)
    assert f.users.deliveries == {("1", 1): 101} and json.loads(f.users.checks["1"][1])["failed"] == [2]
    for _ in range(len(feed.RECHECK_DELAYS)):
        due_now(f)
        f.recheck()
        run_jobs(m)
    down.clear()
    due_now(f)
    f.recheck()
    run_jobs(m)
    assert f.fanout.sent[-1][0] == [2] and f.users.deliveries == {("1", 1): 101, ("1", 2): 102}
    assert not f.users.checks


def test_person_whose_send_failed_gets_the_post_after_the_page_check(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset()), (2, Filters(cities=KRD), frozenset())], monkeypatch)
    down = {2}
    flaky_telegram(f, down)
    m.page_failures = 1
    offer(f, card())
    run_jobs(m)
    down.clear()
    due_now(f)
    f.recheck()
    run_jobs(m)
    assert f.fanout.sent[-1][0] == [2] and f.users.deliveries == {("1", 1): 101, ("1", 2): 102}
    assert not f.users.checks


def test_release_after_failed_send_skips_people_who_already_got_the_post(monkeypatch):
    f, m = make([(1, Filters(cities=KRD), frozenset())], monkeypatch)
    m.page_failures = 99
    offer(f, card())
    run_jobs(m)
    for _ in range(len(feed.RECHECK_DELAYS) + 1):
        due_now(f)
        f.recheck()
        run_jobs(m)
    assert len(f.fanout.sent) == 1 and f.users.deliveries == {("1", 1): 101} and not f.users.checks
