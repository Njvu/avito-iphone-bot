from datetime import date, datetime, timedelta

WORKDAYS = 10
ALERT_LEFT = 2
TOPICS = ("refund", "delete")


def weekdays(after: date, until: date) -> int:
    return sum((after + timedelta(days=i)).weekday() < 5 for i in range(1, (until - after).days + 1))


def due(start: datetime | str) -> date:
    day = (datetime.fromisoformat(start) if isinstance(start, str) else start).date()
    left = WORKDAYS
    while left:
        day += timedelta(days=1)
        left -= day.weekday() < 5
    return day


def left(start: datetime | str, now: datetime) -> int:
    end, today = due(start), now.date()
    return weekdays(today, end) if today < end else -weekdays(end, today)


def view(start: datetime | str, now: datetime) -> dict:
    end, rest = due(start), left(start, now)
    return {"due": end.strftime("%d.%m"), "left": rest, "total": WORKDAYS, "alert": rest <= ALERT_LEFT}
