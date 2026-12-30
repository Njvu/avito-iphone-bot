from dataclasses import dataclass
from datetime import datetime

from bot.billing import Billing

DAY = 86400
RUB = "RUB"
API_CHARGE = "yk:"
DEVELOPER_ONLY = "Возврат оформляет только разработчик"
NOTHING = "Возвращать нечего: оплаченный срок закончился"
DONE_TEXT = "Возврат {amount} ₽ оформлен. Деньги придут тем же способом, которым вы платили. Подписка закрыта."


@dataclass(frozen=True)
class Part:
    charge_id: str
    paid_at: datetime
    plan: str
    paid: int
    amount: int
    left_days: int
    total_days: int


def parts(rows: list[tuple], asked: datetime, refunded: set[str] = frozenset(), now: datetime | None = None) -> list[Part]:
    found = []
    now = max(now or asked, asked)
    for charge_id, plan, amount, currency, paid_at, before, after in rows:
        if charge_id in refunded or currency != RUB or not amount or amount < 0 or not after:
            continue
        paid, ends = datetime.fromisoformat(paid_at), datetime.fromisoformat(after)
        start = max(datetime.fromisoformat(before), paid) if before else paid
        at = asked if paid <= asked else now
        days = round((ends - start).total_seconds() / DAY)
        if days <= 0 or ends <= at:
            continue
        left = days - max(0, int((at - start).total_seconds() // DAY))
        rub = amount * left // days // 100
        if rub <= 0:
            continue
        found.append(Part(charge_id, paid, plan, amount // 100, int(rub), left, days))
    return found


def total(items: list[Part]) -> int:
    return sum(p.amount for p in items)


def calculate(billing: Billing, uid: int, asked: datetime, now: datetime | None = None) -> list[Part]:
    return parts(billing.refund_rows(uid), asked, billing.refunded_charges(uid), now)


def view(billing: Billing, uid: int, asked: datetime, now: datetime | None = None) -> dict:
    items = calculate(billing, uid, asked, now)
    return {"total": total(items), "items": [{"paid_at": p.paid_at.isoformat(timespec="seconds"), "paid": p.paid, "amount": p.amount,
                                              "left_days": p.left_days, "total_days": p.total_days,
                                              "api": p.charge_id.startswith(API_CHARGE)} for p in items]}


def make(billing: Billing, uid: int, actor: int, now: datetime, ticket: int | None, asked: datetime | None = None) -> int:
    items = calculate(billing, uid, asked or now, now)
    if not items:
        return 0
    billing.record_refund(uid, total(items), [p.charge_id for p in items], actor, now, ticket)
    return total(items)
