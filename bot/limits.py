from dataclasses import dataclass

from bot.matching import CITIES

PLAN = "search"
ADMIN = "admin"


@dataclass(frozen=True)
class Limits:
    searches: int | None
    cities: int | None


ONE_SEARCH = Limits(1, 1)
PLAN_LIMITS = {PLAN: ONE_SEARCH}
ROLE_LIMITS = {ADMIN: ONE_SEARCH}


def limits_for(uid: int, admins, plan: str = PLAN) -> Limits:
    return ROLE_LIMITS[ADMIN] if uid in admins else PLAN_LIMITS[plan]


def city_set(limits: Limits, home: str | None, cities: frozenset[str]) -> frozenset[str]:
    if limits.cities is None or not home:
        return cities
    rest = [key for key in CITIES if key in cities and key != home]
    return frozenset([home, *rest][:limits.cities])


def searches_text(n: int | None) -> str:
    return "один поиск" if n == 1 else f"до {n} поисков" if n else "поиски без ограничения"


def cities_text(n: int | None, whose: str) -> str:
    return f"по {whose} городу" if n == 1 else f"до {n} городов" if n else "по всем городам"


def scope(limits: Limits, whose: str = "выбранному") -> str:
    return f"{searches_text(limits.searches)} {cities_text(limits.cities, whose)}"


def too_many(limits: Limits) -> str:
    if limits.searches == 1:
        return "Доступен один поиск — измените текущий"
    return f"Доступно до {limits.searches} поисков — измените текущие"


def limit_note(limits: Limits) -> str:
    text = scope(limits, "вашему")
    return text[:1].upper() + text[1:]
