from collections import defaultdict
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from bot.billing import REFERRAL_DAYS, plan_title

RUB = "RUB"
MAX_RATE = Decimal(30)
DAYS_SHOWN, MONTHS_SHOWN, RECENT_SHOWN = 30, 12, 30
MONEY_FORMAT = '#,##0.00 "₽"'
DATE_FORMAT, DAY_FORMAT = "DD.MM.YYYY HH:MM", "DD.MM.YYYY"
HEADER_FILL = PatternFill("solid", start_color="FFE7EAF0")
MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь")


def parse_rate(raw) -> Decimal | None:
    if raw in (None, ""):
        return None
    try:
        value = Decimal(str(raw).replace(",", "."))
    except InvalidOperation:
        return None
    return value if value.is_finite() and 0 <= value <= MAX_RATE else None


def share(kopecks: int, rate: Decimal | None) -> int:
    if not rate:
        return 0
    return int((Decimal(kopecks) * rate / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def rub(kopecks: int) -> float:
    return round(kopecks / 100, 2)


def month_title(key: str) -> str:
    year, month = key.split("-")
    return f"{MONTHS[int(month) - 1]} {year}"


def entries(rows: list[dict], fee_now, tax_now) -> list[dict]:
    fee_now, tax_now = parse_rate(fee_now), parse_rate(tax_now)
    result = []
    for row in rows:
        if row["currency"] != RUB:
            continue
        gross = int(row["amount"])
        full = int(row["full_amount"]) if row["full_amount"] else gross
        fee_rate, tax_rate = parse_rate(row["fee_pct"]), parse_rate(row["tax_pct"])
        estimated = (fee_rate is None and fee_now is not None) or (tax_rate is None and tax_now is not None)
        fee_rate, tax_rate = fee_rate if fee_rate is not None else fee_now, tax_rate if tax_rate is not None else tax_now
        fee, tax = share(gross, fee_rate), share(gross, tax_rate)
        result.append({**row, "at": datetime.fromisoformat(row["paid_at"]), "gross": gross, "full": max(full, gross),
                       "discount": max(0, full - gross), "fee": fee, "tax": tax, "net": gross - fee - tax,
                       "fee_rate": fee_rate, "tax_rate": tax_rate, "estimated": estimated})
    return sorted(result, key=lambda item: item["at"])


def total(items: list[dict]) -> dict:
    sums = {key: sum(item[key] for item in items) for key in ("gross", "discount", "fee", "tax", "net")}
    return {"count": len(items), **{key: rub(value) for key, value in sums.items()}}


def summary(rows: list[dict], referrals: list[tuple], fee_now, tax_now, now: datetime, names: dict[int, dict], bonus_days: int = 0) -> dict:
    items = entries(rows, fee_now, tax_now)
    today, month, year = now.date(), now.strftime("%Y-%m"), now.year
    days = [today - timedelta(days=offset) for offset in range(DAYS_SHOWN - 1, -1, -1)]
    by_day, by_month = defaultdict(list), defaultdict(list)
    for item in items:
        by_day[item["at"].date()].append(item)
        by_month[item["at"].strftime("%Y-%m")].append(item)
    months, cursor = [], now.replace(day=1)
    for _ in range(MONTHS_SHOWN):
        months.append(cursor.strftime("%Y-%m"))
        cursor = (cursor - timedelta(days=1)).replace(day=1)
    plans = defaultdict(list)
    for item in items:
        plans[item["plan"]].append(item)
    promos = defaultdict(list)
    for item in items:
        if item["promo"]:
            promos[item["promo"]].append(item)
    rewarded = sum(1 for *_, done in referrals if done == 1)
    return {
        "totals": {"today": total(by_day.get(today, [])), "month": total(by_month.get(month, [])),
                   "year": total([i for i in items if i["at"].year == year]), "all": total(items)},
        "days": [{"day": day.isoformat(), **total(by_day.get(day, []))} for day in days],
        "months": [{"month": key, "title": month_title(key), **total(by_month.get(key, []))} for key in months],
        "plans": sorted(({"plan": plan_title(code), **total(group)} for code, group in plans.items()), key=lambda x: -x["gross"]),
        "promos": sorted(({"code": code, **total(group)} for code, group in promos.items()), key=lambda x: -x["count"]),
        "referrals": {"invited": len(referrals), "rewarded": rewarded, "bonus_days": bonus_days},
        "recent": [recent(item, names) for item in reversed(items[-RECENT_SHOWN:])],
        "estimated": any(item["estimated"] for item in items),
        "other_currency": sum(1 for row in rows if row["currency"] != RUB),
    }


def recent(item: dict, names: dict[int, dict]) -> dict:
    person = names.get(item["user_id"], {})
    return {"paid_at": item["paid_at"], "user_id": item["user_id"], "name": person.get("name", ""), "username": person.get("username", ""),
            "plan": plan_title(item["plan"]),
            "promo": item["promo"] or "", "percent": item["percent"] or 0, "gross": rub(item["gross"]), "discount": rub(item["discount"]),
            "net": rub(item["net"])}


def percent_text(rate: Decimal | None) -> str:
    return f"{rate.normalize():f}%" if rate is not None else ""


def workbook(rows: list[dict], referrals: list[tuple], fee_now, tax_now, now: datetime, names: dict[int, dict], seller: str) -> bytes:
    items, book = entries(rows, fee_now, tax_now), Workbook()
    book.remove(book.active)

    def sheet(title: str, headers: tuple, data, money: tuple = (), dates: tuple = (), day_format: tuple = ()):
        ws = book.create_sheet(title)
        ws.append(headers)
        for values in data:
            ws.append(list(values))
            for cell in ws[ws.max_row]:
                if cell.data_type == "f":
                    cell.data_type, cell.quotePrefix = "s", True
        for cell in ws[1]:
            cell.font, cell.fill = Font(bold=True), HEADER_FILL
        for index, header in enumerate(headers, 1):
            letter = get_column_letter(index)
            for cell in ws[letter][1:]:
                if header in money:
                    cell.number_format = MONEY_FORMAT
                elif header in dates:
                    cell.number_format = DATE_FORMAT
                elif header in day_format:
                    cell.number_format = DAY_FORMAT
            longest = max((len(str(c.value)) for c in ws[letter] if c.value is not None), default=0)
            ws.column_dimensions[letter].width = min(max(longest + 2, 10 if header in money + dates else 6), 50)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions

    money = ("Цена без скидки", "Скидка, ₽", "Оплачено", "Комиссия", "Налог", "Чистыми")
    sheet("Платежи", ("Дата", "ID", "Имя", "Ник", "Срок", "Промокод", "Скидка, %", *money, "Ставка комиссии",
                      "Ставка налога", "Ставка", "Продавец", "Номер Telegram", "Номер платёжки"),
          ((i["at"], i["user_id"], names.get(i["user_id"], {}).get("name", ""), at_nick(names, i["user_id"]),
            plan_title(i["plan"]), i["promo"] or "", i["percent"] or 0,
            rub(i["full"]), rub(i["discount"]), rub(i["gross"]), rub(i["fee"]), rub(i["tax"]), rub(i["net"]),
            percent_text(i["fee_rate"]), percent_text(i["tax_rate"]), "текущая" if i["estimated"] else "на дату платежа",
            i["seller"] or seller, i["charge_id"], i["provider_charge_id"]) for i in items),
          money=money, dates=("Дата",))
    columns = ("Платежей", "Оплачено", "Скидка, ₽", "Комиссия", "Налог", "Чистыми")
    sums = ("Оплачено", "Скидка, ₽", "Комиссия", "Налог", "Чистыми")

    def line(group):
        t = total(group)
        return (t["count"], t["gross"], t["discount"], t["fee"], t["tax"], t["net"])

    by_day, by_month = defaultdict(list), defaultdict(list)
    for i in items:
        by_day[i["at"].date()].append(i)
        by_month[i["at"].strftime("%Y-%m")].append(i)
    sheet("По дням", ("День", *columns), ((datetime.combine(day, datetime.min.time()), *line(by_day[day])) for day in sorted(by_day)),
          money=sums, day_format=("День",))
    sheet("По месяцам", ("Месяц", *columns), ((month_title(key), *line(by_month[key])) for key in sorted(by_month)), money=sums)
    plans = defaultdict(list)
    for i in items:
        plans[plan_title(i["plan"])].append(i)
    sheet("По срокам", ("Срок", *columns), ((plan, *line(group)) for plan, group in sorted(plans.items())), money=sums)
    promos = defaultdict(list)
    for i in items:
        if i["promo"]:
            promos[i["promo"]].append(i)
    sheet("Промокоды", ("Промокод", *columns), ((code, *line(group)) for code, group in sorted(promos.items())), money=sums)
    sheet("Приведи друга", ("Друг, ID", "Друг", "Пригласил, ID", "Пригласил", "Пришёл", "Бонус выдан", "Дней каждому"),
          ((uid, names.get(uid, {}).get("name", ""), ref, names.get(ref, {}).get("name", ""),
            datetime.fromisoformat(joined) if joined else None, "Да" if done else "Нет", REFERRAL_DAYS if done else 0)
           for uid, ref, joined, done in referrals), dates=("Пришёл",))
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def at_nick(names: dict[int, dict], uid: int) -> str:
    nick = names.get(uid, {}).get("username", "")
    return f"@{nick}" if nick else ""
