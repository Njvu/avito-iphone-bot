import asyncio
import html
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import asdict, fields, replace
from datetime import datetime

from bot.avito import download_photos
from bot.config import settings
from bot.damage import ASK_SELLER, PROBLEMS, DamageResult, confirmed, inspect_damage
from bot.evaluation import eval_condition
from bot.i18n import shown, tr
from bot.matching import SUSPICIOUS_RATIO, Filters, Offer, chosen, city_of, storage_text, view_of, wants, why_not
from bot.models import detect_phone
from bot.monitor import OLD_POST_SEC, RECHECK_DELAYS, fmt_storage, is_shop_text, place_of, published_text, raised_age, seller_key
from bot.parser import MAX_USER_AGE_HOURS, Card, age_at, earliest, is_closed, listing_born, parse_age, parse_item, too_old
from bot.userbot import post_markup

log = logging.getLogger(__name__)
CARD_FIELDS = frozenset(f.name for f in fields(Card))
PHOTO_TRIES = 3
PHOTO_BUDGET = 10.0

RECIPIENTS_TTL_SEC = 5.0
HANDLED_LIMIT = 50_000
QUOTE_LEN = 200
DROP_MIN_RUB = 500
NAMED_BRAND = re.compile(r"/brands/(?![0-9a-f]{32}$)(?!i\d+$)[^/]+$")
SUSPICIOUS_NOTE = "⚠️ Подозрительно дёшево — часто это обман, iCloud или брак"
CLOSED = "объявление снято с публикации"
DEFAULT_VIEW = Filters()


def named_brand(url: str) -> bool:
    return bool(NAMED_BRAND.search(url or ""))


def rub(n: int | float) -> str:
    return f"{int(n):,}".replace(",", " ")


def market_line(price: int, median: int) -> str:
    gap = (price - median) * 100 / median
    verdict = tr("На уровне") if abs(gap) < 1 else tr("На {0}% {1}", round(abs(gap)), tr("ниже") if gap < 0 else tr("выше"))
    return tr("📊 {0} средней цены рынка ({1} ₽)", verdict, rub(median))


def caption_damage(text: str, condition: str) -> DamageResult:
    dmg = inspect_damage(text, condition, "warn", PROBLEMS)
    if dmg.accepted:
        return dmg
    faceid, icloud = confirmed(text)
    return replace(dmg, faceid_ok=faceid, icloud_ok=icloud)


def removal_details(offer: Offer, market: dict | None) -> str:
    parts = [" ".join(["iPhone " + offer.model] + ([storage_text(offer.storage_gb)] if offer.storage_gb else [])),
             f"цена {rub(offer.price)} ₽"]
    if market:
        parts.append(f"рынок {rub(market['min'])}–{rub(market['max'])} ₽")
    if offer.market is not None:
        parts.append(f"порог {rub(offer.market)} ₽")
    if offer.condition:
        parts.append(f"состояние «{offer.condition}»")
    return ", ".join(parts)


def by_view(make: Callable[[Filters, int | None], str]) -> Callable[..., str]:
    made: dict[tuple, str] = {}

    def caption(view: Filters, old: int | None = None) -> str:
        key = (view_of(view), old)
        if key not in made:
            made[key] = make(view, old)
        return made[key]
    return caption


def drop_line(old: int, price: int) -> str:
    return tr("📉 Цена снижена с {0} до {1} ₽ (−{2} ₽)", rub(old), rub(price), rub(old - price))


def user_caption(monitor, card, region: str, phone, market: dict | None, dmg, condition: str, seller: str,
                 description: str = "", posted: str = "", company: bool = False, esim: bool = False,
                 view: Filters = DEFAULT_VIEW, dropped_from: int | None = None, was: int | None = None) -> str:
    e = html.escape
    lines = []
    when = published_text(card.published) if card.published else posted or card.date
    if dropped_from and dropped_from > card.price:
        lines.append(drop_line(dropped_from, card.price))
        lines.append(tr("🕰 <b>Старое объявление</b> — опубликовано {0}", e(shown(when) or tr("давно"))))
    elif was and was > card.price:
        lines.append(drop_line(was, card.price))
    elif monitor.post_delay(card, coarse=False) > OLD_POST_SEC:
        lines.append(tr("🕰 <b>Старое объявление</b> — опубликовано {0}", e(shown(when) or tr("давно"))))
    elif raised := raised_age(card):
        lines.append(tr("🕰 <b>Поднято</b> — объявлению {0}", raised))
    if market:
        lines.append(tr("🔥 <b>НИЖЕ РЫНКА</b>") if card.price < market["min"] else tr("✅ <b>В РЫНКЕ</b>"))
    lines.append(f"📱 <b>iPhone {e(phone.model)} · {fmt_storage(phone.storage_gb)}</b>" + (tr(" · только eSIM") if esim else ""))
    lines.append(f"💰 <b>{rub(card.price)} ₽</b>")
    median = market.get("median") if market else None
    if view.compare_market and median:
        lines.append(market_line(card.price, median))
    if market:
        used = tr(", по «{0}»", e(shown(market['condition']))) if market.get("condition") != market.get("wanted") else ""
        lines.append(tr("🧮 Оценка Авито: {0} – {1} ₽{2}", rub(market['min']), rub(market['max']), used))
    state = [f"✨ {e(shown(condition))}"] if condition else []
    if dmg.battery:
        state.append(f"🔋 {dmg.battery}%")
    known = [x for x, ok in (("Face ID", dmg.faceid_ok), (tr("iCloud чистый"), dmg.icloud_ok)) if ok]
    if known:
        state.append("✅ " + ", ".join(known))
    lines.append("")
    if state:
        lines.append(" · ".join(state))
    lines += [f"⚠️ {e(shown(w))}" for w in dmg.warnings if not w.startswith(ASK_SELLER)]
    unknown = [x for x, ok in (("Face ID", dmg.faceid_ok), ("iCloud", dmg.icloud_ok)) if not ok]
    if unknown:
        lines.append(tr("❔ Не указано: {0} — уточните у продавца", ', '.join(unknown)))
    quote = " ".join(description.split()) if view.send_description else ""
    if quote:
        lines.append("📝 <i>«" + e(quote[:QUOTE_LEN] + "…" if len(quote) > QUOTE_LEN else quote) + "»</i>")
    who = tr("компания") if company else tr("частное лицо")
    lines += ["", f"📍 {e(place_of(card, region))} · {who}" + (f" ({e(seller)})" if seller and view.show_seller else "")]
    if when:
        lines.append(f"🕒 {e(shown(when))}")
    if view.mark_suspicious and median and card.price * SUSPICIOUS_RATIO <= median:
        lines.append(tr(SUSPICIOUS_NOTE))
    if card.url.startswith("https://"):
        lines.append(tr('🔗 <a href="{0}">Объявление на Авито</a>', e(card.url)))
    return "\n".join(line for i, line in enumerate(lines) if line or (i and lines[i - 1]))


class UserFeed:
    def __init__(self, monitor, users, fanout, admins: Callable[[], set[int]]):
        self.monitor, self.users, self.fanout, self.admins = monitor, users, fanout, admins
        self.handled: dict[str, int | None] = {}
        self.born: dict[str, float | None] = {}
        self.checking: set[str] = set()
        self._recipients: tuple[float, list] = (float("-inf"), [])

    def recipients(self) -> list:
        at, cached = self._recipients
        if time.monotonic() - at > RECIPIENTS_TTL_SEC:
            cached = self.users.recipients(self.admins())
            self._recipients = (time.monotonic(), cached)
        return cached

    def people(self, uids) -> dict[int, tuple]:
        known = {uid: (f, blocked) for uid, f, blocked in self.recipients()}
        known.update({uid: self.users.profile(uid) for uid in uids if uid not in known})
        return known

    def offer(self, card, region: str, phone, scan: bool = False) -> int | None:
        if card.id in self.checking:
            return None
        if len(self.handled) > HANDLED_LIMIT:
            self.handled.clear()
            self.born.clear()
        if card.id not in self.handled:
            self.handled[card.id] = self.users.feed_price(card.id)
        before = self.handled[card.id]
        if before == card.price:
            return None
        self.handled[card.id] = card.price
        self.users.note_feed_price(card.id, card.price)
        was = before if before is not None and card.price < before else None
        dropped_from = was if was is not None and card.price <= was - DROP_MIN_RUB else None
        if scan and dropped_from is None:
            return None
        recipients = self.recipients()
        already = self.users.delivered(card.id) if recipients and not scan else set()
        fresh = [] if scan else [(uid, f, blocked) for uid, f, blocked in recipients if uid not in already]
        if not fresh and dropped_from is None:
            return None
        market = self.monitor.reference(phone, region, eval_condition(card.condition))
        text = f"{card.title}\n{card.snippet}"
        key = seller_key(card.seller_url, card.seller)
        early = self.make_offer(card, phone, market, text, card.condition, self.card_company(card, text, key), key)
        early.dropped_from, early.was = dropped_from, was
        age = self.user_age(card)
        early.age_sec = None if age is None else age * 3600
        drops = [] if dropped_from is None else self.drop_targets(card, early, recipients)
        targets = [uid for uid, f, blocked in fresh if uid not in drops and wants(f, early, blocked, early=True)]
        if targets or drops:
            self.dispatch(card, region, phone, market, early, targets, drops, not scan and self.for_ordinary(card))
        return None if dropped_from is None else len(drops)

    def drop_targets(self, card, early: Offer, recipients) -> list[int]:
        got = self.users.drop_receivers(card.id, card.price)
        return [uid for uid, f, blocked in recipients if uid not in got and wants(f, early, blocked, early=True, drop=True)]

    def dispatch(self, card, region, phone, market, early: Offer, targets: list[int], drops: list[int], ordinary: bool):
        if not ordinary:
            targets = []
        if not targets and not drops:
            return
        if targets and self.raise_only(card):
            log.info("Пользователям: в выдаче только время подъёма, мгновенный пост жду до даты со страницы — %s", card.url)
            targets = []
        self.checking.add(card.id)
        self.start(self.deliver(card, region, phone, market, early, targets, drops, ordinary))

    def saved_born(self, card_id: str) -> float | None:
        if card_id not in self.born:
            self.born[card_id] = self.users.feed_born(card_id)
        return self.born[card_id]

    def remember_born(self, card_id: str, born: float) -> None:
        self.born[card_id] = earliest(born, self.saved_born(card_id))
        self.users.note_feed_born(card_id, born)

    def user_age(self, card) -> float | None:
        born = earliest(listing_born(card), self.saved_born(card.id))
        return None if born is None else age_at(born, time.time())

    def too_late(self, card) -> bool:
        return bool(settings.max_post_delay_sec) and self.monitor.post_delay(card) > settings.max_post_delay_sec

    def young(self, card) -> bool:
        return not self.too_late(card) and not too_old(self.user_age(card))

    def for_ordinary(self, card) -> bool:
        return not self.too_late(card) and self.fresh_for_users(card)

    def fresh_for_users(self, card) -> bool:
        age = self.user_age(card)
        if age is None:
            log.info("Пользователям: возраст объявления по выдаче неизвестен, присылаю как обычно — %s", card.url)
            return True
        if too_old(age):
            log.info("Пользователям: объявлению %.1f ч, старше %s ч — не присылаю %s", age, MAX_USER_AGE_HOURS, card.url)
        return not too_old(age)

    def raise_only(self, card) -> bool:
        return bool(card.published) and parse_age(card.date, strict=True) is None and self.saved_born(card.id) is None

    def card_company(self, card, text: str, key: str) -> bool:
        return (self.monitor.store.is_shop(card.seller_url) or is_shop_text(text) or named_brand(card.seller_url)
                or self.users.seller_is_company(key))

    def start(self, job) -> None:
        task = asyncio.create_task(self._guarded(job))
        self.monitor.pending.add(task)
        task.add_done_callback(self.monitor.pending.discard)

    @staticmethod
    async def _guarded(job) -> None:
        try:
            await job
        except Exception:
            log.exception("Ошибка рассылки пользователям")

    def make_offer(self, card, phone, market, text, condition, company, seller) -> Offer:
        limit = self.monitor.market_limit(market) if market else None
        average = market.get("median") if market else None
        return Offer(city=city_of(card.url), model=phone.model, storage_gb=phone.storage_gb or 0, price=card.price,
                     market=limit, text=text, condition=condition, company=company, seller=seller, average=average)

    @staticmethod
    async def first_photo(urls: list[str]) -> bytes | None:
        until = time.monotonic() + PHOTO_BUDGET
        for url in (urls or [])[:PHOTO_TRIES]:
            left = until - time.monotonic()
            if left <= 0:
                break
            try:
                photos = await asyncio.wait_for(download_photos([url], 1), left)
            except Exception as e:
                log.info("Пользователям: фото не загрузилось (%s), пробую следующее", type(e).__name__)
                continue
            if photos:
                return photos[0]
        return None

    async def send_groups(self, card, uids: list[int], people: dict[int, tuple], offer: Offer,
                          caption: Callable[..., str], photos: list[str], olds: dict[int, int] | None = None,
                          held: set[int] | None = None) -> dict[int, int]:
        olds = olds or {}
        groups: dict[tuple, tuple[Filters, int | None, list[int]]] = {}
        for uid in uids:
            f, blocked = people[uid]
            old = olds.get(uid)
            view = chosen(f, offer, blocked, drop=old is not None)
            groups.setdefault((view_of(view), old), (view, old, []))[2].append(uid)
        photo = await self.first_photo(photos) if any(view.send_photos for view, _, _ in groups.values()) else None
        quiet = self.users.quiet_ids(datetime.now().hour)
        markup = post_markup(card.id, card.url)
        sent: dict[int, int] = {}
        jobs = []
        for view, old, members in groups.values():
            if held is not None and view.send_photos and photo is None and photos and old is None:
                held.update(members)
                continue
            jobs.append(self.fanout.broadcast(members, photo if view.send_photos else None, caption(view, old), markup, quiet))
        for part in await asyncio.gather(*jobs):
            sent.update(part)
        for uid, message_id in sent.items():
            self.users.add_delivery(card.id, uid, message_id)
            if uid in olds:
                self.users.note_drop_sent(card.id, uid, card.price, olds[uid])
        return sent

    async def deliver(self, card, region, phone, market, early: Offer, targets: list[int], drops: list[int] = (),
                      ordinary: bool = True):
        self.checking.add(card.id)
        try:
            await self.deliver_now(card, region, phone, market, early, targets, drops, ordinary)
        finally:
            self.checking.discard(card.id)

    async def deliver_now(self, card, region, phone, market, early: Offer, targets: list[int], drops: list[int] = (),
                          ordinary: bool = True):
        m = self.monitor
        read_at = time.time()
        pending = self.users.check_pending(card.id)
        self.users.remember_offer(card.id, early.seller, card.seller or "", card.url, card.title)
        event = {"read_at": read_at, "dropped_from": early.dropped_from, "was": early.was, "ordinary": ordinary}
        self.users.save_check(card.id, region, json.dumps(asdict(card) | event, ensure_ascii=False), 0,
                              read_at + RECHECK_DELAYS[0])
        sent: dict[int, int] = {}
        held: set[int] = set()
        uids = [*targets, *drops]
        if uids:
            dmg = caption_damage(early.text, card.condition)
            caption = by_view(lambda view, old: user_caption(m, card, region, phone, market, dmg, card.condition,
                                                             card.seller, card.snippet, company=early.company,
                                                             esim=early.esim_only, view=view, dropped_from=old,
                                                             was=early.was))
            olds = {uid: early.dropped_from for uid in drops}
            sent = await self.send_groups(card, uids, self.people(uids), early, caption, card.photos, olds, held)
            failed = sorted(set(targets) - set(sent) - held)
            if held or failed:
                event |= {"held": sorted(held), "failed": failed, "company": early.company}
                self.users.save_check(card.id, region, json.dumps(asdict(card) | event, ensure_ascii=False), 0,
                                      read_at + RECHECK_DELAYS[0])
            if held:
                log.info("Пользователям: фото не загрузилось — пришлю %s с фото после проверки страницы — %s",
                         len(held), card.url)
            if failed:
                log.info("Пользователям: Telegram не принял пост для %s — пришлю после проверки страницы — %s",
                         len(failed), card.url)
            if targets:
                age = f", через {time.time() - card.published:.0f} с после публикации" if card.published else ""
                cut = f", снижена с {rub(early.was)} ₽" if early.was else ""
                log.info("Пользователям: мгновенный пост %s из %s (iPhone %s, %s, %s ₽%s%s) — %s",
                         sum(uid not in olds for uid in sent), len(targets), phone.model, fmt_storage(phone.storage_gb),
                         rub(card.price), cut, age, card.url)
            if drops:
                log.info("Пользователям: снижение цены %s → %s ₽, пост %s из %s (iPhone %s, %s) — %s",
                         rub(early.dropped_from), rub(card.price), sum(uid in olds for uid in sent), len(drops),
                         phone.model, fmt_storage(phone.storage_gb), card.url)
        known = self.users.live_deliveries(card.id) if pending else sent
        await self.check(card, region, phone, market, {**dict.fromkeys(held), **known}, read_at, early.dropped_from, ordinary,
                         early.was)

    def pages_open(self) -> bool:
        ready = getattr(self.monitor, "pages_ready", None)
        return not callable(ready) or ready() is not False

    def recheck(self) -> None:
        for card_id, region, raw, attempt in self.users.due_checks(time.time()):
            if card_id in self.checking:
                continue
            last = attempt >= len(RECHECK_DELAYS)
            if not last and not self.pages_open():
                continue
            if last:
                self.users.drop_check(card_id)
                log.warning("Пользователям: страница так и не проверена после %s попыток, посты оставляю — %s", attempt, card_id)
            else:
                delay = RECHECK_DELAYS[min(attempt + 1, len(RECHECK_DELAYS) - 1)]
                self.users.save_check(card_id, region, raw, attempt + 1, time.time() + delay)
            try:
                data = json.loads(raw)
                card = Card(**{k: v for k, v in data.items() if k in CARD_FIELDS})
            except (ValueError, TypeError, AttributeError) as e:
                self.users.drop_check(card_id)
                log.warning("Пользователям: сохранённая проверка %s повреждена и удалена: %s", card_id, e)
                continue
            held = self.waiting(card.id, data)
            if last:
                held += self.waiting(card.id, data, "failed")
            if last and not held:
                continue
            phone = detect_phone(card.title, card.snippet)
            if not phone:
                self.users.drop_check(card_id)
                continue
            market = self.monitor.reference(phone, region, eval_condition(card.condition))
            was = data.get("was") if isinstance(data.get("was"), int) else None
            if last:
                self.start(self.release(card, region, phone, market, data.get("company") is True, held, was))
                continue
            log.info("Пользователям: повторная проверка страницы (попытка %s) — %s", attempt + 1, card.url)
            read_at, dropped_from = data.get("read_at"), data.get("dropped_from")
            self.start(self.check(card, region, phone, market, {**dict.fromkeys(held), **self.users.live_deliveries(card.id)},
                                  read_at if isinstance(read_at, (int, float)) else None,
                                  dropped_from if isinstance(dropped_from, int) else None, data.get("ordinary") is not False,
                                  was))
            return

    def waiting(self, card_id: str, data: dict, key: str = "held") -> list[int]:
        held = data.get(key)
        got = self.users.delivered(card_id)
        return [uid for uid in held if isinstance(uid, int) and uid not in got] if isinstance(held, list) else []

    async def release(self, card, region, phone, market, company: bool, held: list[int], was: int | None = None) -> None:
        active = {uid for uid, _, _ in self.recipients()}
        uids = [uid for uid in held if uid in active]
        if not uids:
            return
        text = f"{card.title}\n{card.snippet}"
        offer = self.make_offer(card, phone, market, text, card.condition, company, card.seller or "")
        dmg = caption_damage(text, card.condition)
        caption = by_view(lambda view, old: user_caption(self.monitor, card, region, phone, market, dmg, card.condition,
                                                         card.seller, card.snippet, company=company,
                                                         esim=offer.esim_only, view=view, dropped_from=old, was=was))
        sent = await self.send_groups(card, uids, self.people(uids), offer, caption, card.photos)
        log.info("Пользователям: страница не проверилась — отправила отложенный пост %s из %s — %s", len(sent), len(uids),
                 card.url)

    async def check(self, card, region, phone, market, sent: dict[int, int], read_at: float | None = None,
                    dropped_from: int | None = None, ordinary: bool = True, was: int | None = None):
        self.checking.add(card.id)
        try:
            await self.settle(card, region, phone, market, sent, read_at, dropped_from, ordinary, was)
        finally:
            self.checking.discard(card.id)

    def seen_age(self, card, posted: str, read_at: float | None, page_at: float | None) -> float | None:
        now = time.time()
        born = earliest(listing_born(card, posted, now, read_at, page_at), self.saved_born(card.id))
        seen = now if read_at is None else min(read_at, now)
        return None if born is None else max(0.0, seen - born)

    def page_age_gate(self, card, posted: str, final: set[int], sent: dict[int, int], read_at: float | None,
                      page_at: float | None = None) -> set[int]:
        now = time.time()
        born = earliest(listing_born(card, posted, now, read_at, page_at), self.saved_born(card.id))
        if born is None:
            log.info("Пользователям: возраст объявления неизвестен и по странице, рассылаю как обычно — %s", card.url)
            return final
        if parse_age(posted, strict=True) is not None:
            self.remember_born(card.id, born)
        age = age_at(born, now)
        if not too_old(age):
            return final
        decided = now if read_at is None else min(read_at, now)
        times = self.users.delivery_times(card.id)
        stale = {uid for uid in sent if uid in times and too_old(age_at(born, min(times[uid], decided)))}
        log.info("Пользователям: по странице объявлению %.1f ч, старше %s ч — не досылаю, снимаю отправленных уже старым %s — %s",
                 age, MAX_USER_AGE_HOURS, len(stale), card.url)
        return final & set(sent) - stale

    async def settle(self, card, region, phone, market, sent: dict[int, int], read_at: float | None = None,
                     dropped_from: int | None = None, ordinary: bool = True, was: int | None = None):
        m = self.monitor
        try:
            html, page_at = await m.item_page(card.url)
        except Exception as e:
            log.warning("Пользователям: страница не проверена (%s), повторю — %s", type(e).__name__, card.url)
            return
        if is_closed(html):
            gone = self.make_offer(card, phone, market, f"{card.title}\n{card.snippet}", card.condition, False, "")
            for uid in sent:
                log.info("Пользователям: снято у %s: %s — %s — %s", uid, CLOSED, removal_details(gone, market), card.url)
            await self.retract(card.id, sent)
            self.users.drop_check(card.id)
            log.info("Пользователям: снято с публикации, посты удалены — %s", card.url)
            return
        item = parse_item(html)
        params = "\n".join(f"{k}: {v}" for k, v in item.params.items())
        full = f"{card.title}\n{item.description or card.snippet}\n{params}"
        condition = item.params.get("Состояние", card.condition)
        if not phone.storage_gb:
            phone = detect_phone(card.title, full) or phone
        market = m.eval_market(phone, eval_condition(condition), region) or market
        seller_url = item.seller_url or card.seller_url
        seller = item.seller or card.seller
        key = seller_key(seller_url, seller)
        company = (bool(item.seller_label) and "частн" not in item.seller_label.lower()
                   or is_shop_text(full) or m.store.is_shop(seller_url) or self.users.seller_is_company(key))
        if item.seller_label:
            self.users.remember_seller(key, company)
        self.users.remember_offer(card.id, key, seller or "", card.url, card.title)
        offer = self.make_offer(card, phone, market, full, condition, company, key)
        offer.dropped_from, offer.was = dropped_from, was
        offer.age_sec = self.seen_age(card, item.posted, read_at, page_at)
        people = self.people(sent)
        olds = self.users.drop_posts(card.id)
        plain = {uid for uid, (f, blocked) in people.items() if uid not in olds and wants(f, offer, blocked)}
        final = self.page_age_gate(card, item.posted, plain, {uid: mid for uid, mid in sent.items() if uid not in olds},
                                   read_at, page_at)
        final |= {uid for uid in olds if uid in people and self.wants_drop(people[uid], offer)}
        dmg = caption_damage(full, condition)
        caption = by_view(lambda view, old: user_caption(m, card, region, phone, market, dmg, condition, seller,
                                                         item.description or card.snippet, item.posted, company=company,
                                                         esim=offer.esim_only, view=view, dropped_from=old, was=was))
        markup = post_markup(card.id, card.url)
        dropped = {uid: mid for uid, mid in sent.items() if uid not in final}
        shops = len(dropped) if company else 0
        for uid in dropped:
            f, blocked = people[uid]
            reason = why_not(f, offer, blocked, drop=uid in olds) or f"объявление старше {MAX_USER_AGE_HOURS} ч"
            log.info("Пользователям: снято у %s: %s — %s — %s", uid, reason, removal_details(offer, market), card.url)
        await self.retract(card.id, dropped)
        views = {uid: chosen(people[uid][0], offer, people[uid][1], drop=uid in olds) for uid in sent
                 if uid in final and sent[uid] is not None}
        await asyncio.gather(*(self.fanout.edit_caption(uid, sent[uid], caption(view, olds.get(uid)), markup)
                               for uid, view in views.items()))
        late_drops = [] if dropped_from is None else self.late_drops(card, offer, people, sent)
        waiting = {uid for uid, mid in sent.items() if mid is None}
        late = sorted((final if ordinary else final & waiting) - self.users.delivered(card.id) - set(late_drops))
        if late or late_drops:
            await self.send_groups(card, late + late_drops, people, offer, caption, item.photos or card.photos,
                                   {uid: dropped_from for uid in late_drops})
        self.users.drop_check(card.id)
        posted = sum(mid is not None for mid in sent.values())
        taken = sum(mid is not None for mid in dropped.values())
        log.info("Пользователям: после проверки оставлено %s, снято %s, магазин у частников %s, дослано %s — %s",
                 posted - taken, taken, shops, len(late) + len(late_drops), card.url)

    @staticmethod
    def wants_drop(person: tuple, offer: Offer) -> bool:
        f, blocked = person
        return wants(f, offer, blocked, drop=True) or wants(f, offer, blocked)

    def late_drops(self, card, offer: Offer, people: dict[int, tuple], sent: dict[int, int]) -> list[int]:
        got = self.users.drop_receivers(card.id, card.price)
        return sorted(uid for uid, (f, blocked) in people.items()
                      if uid not in got and uid not in sent and wants(f, offer, blocked, drop=True))

    async def retract(self, card_id: str, sent: dict[int, int]) -> None:
        for uid, message_id in sent.items():
            if message_id is None:
                continue
            self.users.mark_retracted(card_id, uid)
            await self.fanout.delete(uid, message_id)
