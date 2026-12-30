import json
import re
from dataclasses import asdict, dataclass, field, fields
from functools import cached_property
from urllib.parse import urlsplit

from bot.config import CITY, CITY_NAME, settings
from bot.damage import DEFAULT_ALLOWED, DamageResult, inspect_damage
from bot.i18n import english, tr
from bot.models import esim_only
from bot.text import normalize

ALL_CITIES = {"krasnodar": "Краснодар", "moskva": "Москва"}
CITIES = {key: name for key, name in ALL_CITIES.items() if key == CITY or key not in settings.cities_off}
LOCATIVE = {"krasnodar": "Краснодаре", "moskva": "Москве"}
UNCONFIRMED = "состояние не подтверждено"
SUSPICIOUS_RATIO = 2.5
FRESH_SEC = 600
DROP_DEPTHS = (50, 150, 250, 500)
MAX_WORDS = 20
WORDS_TEXT = 400
WORD_MIN, WORD_MAX = 2, 30
WORD_LEN = f"Слово-исключение: от {WORD_MIN} до {WORD_MAX} символов"
TOO_MANY_WORDS = f"Слов-исключений не больше {MAX_WORDS}"
WORDS_TOO_LONG = f"Слова-исключения: не больше {WORDS_TEXT} символов"
VIEW_FIELDS = ("send_photos", "send_description", "show_seller", "compare_market", "mark_suspicious")


def city_of(url: str) -> str:
    parts = urlsplit(url).path.split("/")
    return parts[1] if len(parts) > 2 else ""


def city_name(name: str) -> str:
    title = tr(name)
    if not english() or title != name:
        return title
    slug = next((key for key, value in (*ALL_CITIES.items(), (CITY, CITY_NAME)) if value == name), "")
    return slug.replace("_", " ").replace("-", " ").title() or name


def joined(items) -> str:
    items = list(items)
    return tr("{0} и {1}", ", ".join(items[:-1]), items[-1]) if len(items) > 1 else "".join(items)


def all_cities() -> str:
    return joined(city_name(name) for name in CITIES.values())


def all_cities_in() -> str:
    return "in " + all_cities() if english() else "в " + joined(LOCATIVE[key] for key in CITIES)


def clean_words(raw) -> tuple[str, ...]:
    if isinstance(raw, str) and len(raw) > WORDS_TEXT:
        raise ValueError(WORDS_TOO_LONG)
    if not isinstance(raw, (str, list, tuple)):
        raise ValueError(WORD_LEN)
    if len(raw) > WORDS_TEXT:
        raise ValueError(TOO_MANY_WORDS)
    items = re.split(r"[,;\n]", raw) if isinstance(raw, str) else raw
    words: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError(WORD_LEN)
        word = " ".join(normalize(item).split())
        if not word or word in words:
            continue
        if not WORD_MIN <= len(word) <= WORD_MAX:
            raise ValueError(WORD_LEN)
        words.append(word)
    if len(words) > MAX_WORDS:
        raise ValueError(TOO_MANY_WORDS)
    return tuple(words)


@dataclass(frozen=True)
class Filters:
    cities: frozenset[str] = frozenset()
    models: frozenset[str] = frozenset()
    storages: frozenset[int] = frozenset()
    price_min: int | None = None
    price_max: int | None = None
    profit_rub: int | None = None
    profit_pct: int | None = None
    exclude_words: tuple[str, ...] = ()
    esim_only_ok: bool = True
    compare_market: bool = True
    mark_suspicious: bool = True
    skip_suspicious: bool = False
    send_photos: bool = True
    send_description: bool = True
    show_seller: bool = True
    price_drops: bool = False
    drop_depth: int = 250
    drops_only: bool = False
    fresh_only: bool = False

    def to_json(self) -> str:
        return json.dumps({k: sorted(v) if isinstance(v, frozenset) else v for k, v in asdict(self).items()},
                          ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | None) -> "Filters":
        data = json.loads(raw) if raw else {}
        kinds = {f.name: f.default.__class__ for f in fields(cls)}
        return cls(**{k: kinds[k](v) if kinds[k] in (frozenset, tuple) else v for k, v in data.items() if k in kinds})


@dataclass
class Offer:
    city: str
    model: str
    storage_gb: int
    price: int
    market: int | None
    text: str
    condition: str = ""
    company: bool = False
    seller: str = ""
    average: int | None = None
    dropped_from: int | None = None
    was: int | None = None
    age_sec: float | None = None
    _damage: DamageResult | None = field(default=None, repr=False)

    @property
    def base(self) -> int | None:
        return self.average if self.average is not None else self.market

    @property
    def profit(self) -> int | None:
        return None if self.base is None else self.base - self.price

    @cached_property
    def plain(self) -> str:
        return normalize(self.text)

    @cached_property
    def esim_only(self) -> bool:
        title, _, rest = self.text.partition("\n")
        return esim_only(title, rest)

    def damage(self) -> DamageResult:
        if self._damage is None:
            self._damage = inspect_damage(self.text, self.condition, "warn", DEFAULT_ALLOWED)
        return self._damage


def rub(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def storage_text(gb: int) -> str:
    return tr("{0} ТБ", gb // 1024) if gb >= 1024 else tr("{0} ГБ", gb)


def suspicious(offer: Offer) -> bool:
    return offer.average is not None and offer.price * SUSPICIOUS_RATIO <= offer.average


def market_gap(offer: Offer) -> str | None:
    if offer.market is None:
        return "нет рыночной цены"
    return None if offer.price <= offer.market else f"дороже рынка: {rub(offer.price)} > {rub(offer.market)}"


def price_gap(f: Filters, offer: Offer) -> str | None:
    low = f.price_min is not None and offer.price < f.price_min
    high = f.price_max is not None and offer.price > f.price_max
    if not (low or high):
        return None
    if f.price_min is not None and f.price_max is not None:
        return f"цена вне {rub(f.price_min)}–{rub(f.price_max)}"
    return f"цена ниже {rub(f.price_min)}" if low else f"цена выше {rub(f.price_max)}"


def profit_gap(f: Filters, offer: Offer) -> str | None:
    if f.profit_rub is None and f.profit_pct is None:
        return None
    if offer.profit is None:
        return "выгода неизвестна: нет рыночной цены"
    if f.profit_rub is not None and offer.profit < f.profit_rub:
        return f"мала выгода: {rub(offer.profit)} ₽ при пороге {rub(f.profit_rub)} ₽"
    if f.profit_pct is not None and offer.profit * 100 < f.profit_pct * offer.base:
        return f"мала выгода: {offer.profit * 100 // offer.base}% при пороге {f.profit_pct}%"
    return None


def excluded_word(f: Filters, offer: Offer) -> str | None:
    return next((word for word in f.exclude_words if re.search(r"(?<!\w)" + re.escape(word), offer.plain)), None)


def mismatch(f: Filters, offer: Offer, blocked: set[str] | frozenset[str] = frozenset(), early: bool = False,
             drop: bool = False) -> str | None:
    if offer.city not in f.cities:
        return "другой город"
    if offer.seller and offer.seller in blocked:
        return "продавец в чёрном списке"
    if gap := market_gap(offer):
        return gap
    if f.models and offer.model not in f.models:
        return f"модель {offer.model} не выбрана"
    if f.storages and offer.storage_gb not in f.storages:
        return f"память {storage_text(offer.storage_gb)} не выбрана" if offer.storage_gb else "память не указана"
    if gap := price_gap(f, offer):
        return gap
    if offer.company:
        return "компания"
    if gap := profit_gap(f, offer):
        return gap
    dmg = offer.damage()
    if not dmg.accepted and dmg.reason != UNCONFIRMED:
        return f"поломка: {dmg.reason}"
    if word := excluded_word(f, offer):
        return f"слово-исключение «{word}»"
    if not f.esim_only_ok and offer.esim_only:
        return "только eSIM"
    if f.skip_suspicious and suspicious(offer):
        return "подозрительно дёшево"
    if f.drops_only and not drop:
        return "только снижения"
    if not drop and too_old(offer.age_sec):
        return f"выставлено больше {settings.max_send_age_min:g} минут назад"
    if f.fresh_only and not drop and offer.age_sec is not None and offer.age_sec > FRESH_SEC:
        return f"выставлено больше {FRESH_SEC // 60} минут назад"
    if drop and not f.price_drops:
        return "снижения цены выключены"
    return None


def too_old(age_sec: float | None) -> bool:
    return settings.max_send_age_min > 0 and age_sec is not None and age_sec > settings.max_send_age_min * 60


def wants(f: "Filters | list[Filters]", offer: Offer, blocked: set[str] | frozenset[str] = frozenset(), early: bool = False,
          drop: bool = False) -> bool:
    if isinstance(f, list):
        return any(wants(item, offer, blocked, early, drop) for item in f)
    return mismatch(f, offer, blocked, early, drop) is None


def searches_of(f: "Filters | list[Filters]") -> list[Filters]:
    return (f if isinstance(f, list) else [f]) or [Filters()]


def chosen(f: "Filters | list[Filters]", offer: Offer, blocked: set[str] | frozenset[str] = frozenset(),
           drop: bool = False) -> Filters:
    items = searches_of(f)
    return next((item for item in items if mismatch(item, offer, blocked, drop=drop) is None), items[0])


def why_not(f: "Filters | list[Filters]", offer: Offer, blocked: set[str] | frozenset[str] = frozenset(),
            drop: bool = False) -> str | None:
    reasons = [mismatch(item, offer, blocked, drop=drop) for item in searches_of(f)]
    return None if None in reasons else "; ".join(dict.fromkeys(reasons))


def view_of(f: Filters) -> tuple[bool, ...]:
    return tuple(getattr(f, name) for name in VIEW_FIELDS)
