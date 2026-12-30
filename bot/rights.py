from bot.config import settings

MAIN, PARTNER = "main", "partner"
FINANCE, PARTNERS, OWN_INCOME = "finance", "partners", "own_income"
LEVEL_RIGHTS = {MAIN: frozenset({FINANCE, PARTNERS}), PARTNER: frozenset({OWN_INCOME})}
MAIN_ONLY = "Только для главного владельца"


def level(uid: int | None) -> str | None:
    if uid is None or uid not in settings.admin_ids:
        return None
    return PARTNER if uid in settings.partner_ids else MAIN


def can(uid: int | None, right: str) -> bool:
    return right in LEVEL_RIGHTS.get(level(uid), frozenset())


def finance(uid: int | None) -> bool:
    return can(uid, FINANCE)


def developer(uid: int | None) -> bool:
    return uid is not None and uid in settings.developer_ids


def partner(uid: int | None) -> bool:
    return level(uid) == PARTNER


def main_owners() -> list[int]:
    return sorted(uid for uid in settings.admin_ids if level(uid) == MAIN)


def partners() -> list[int]:
    return sorted(uid for uid in settings.admin_ids if level(uid) == PARTNER)
