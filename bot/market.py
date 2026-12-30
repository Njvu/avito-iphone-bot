import sqlite3
import time
from datetime import date, datetime, timedelta

from bot import i18n
from bot.db import EVAL_FALLBACK_HOURS, EVAL_HOURS
from bot.evaluation import EVAL_CONDITIONS, NEIGHBORS, eval_price
from bot.matching import Filters, city_name

CHART_DAYS = 30
WEEK = timedelta(days=7)
CACHE_SEC = 300
GOOD = "Хорошее"
COMPARED = (GOOD, *NEIGHBORS[GOOD])
GRADES = {"excellent": "Отличное", "good": "Хорошее", "fair": "Удовлетворительное"}


class Market:
    def __init__(self, db: sqlite3.Connection, cities: dict[str, str], home: str):
        self.db, self.cities, self.home = db, cities, home
        self.cache: dict[tuple, tuple[float, tuple, dict]] = {}

    def storages(self, model: str, city: str, since: str) -> list[int]:
        found = {r[0] for r in self.db.execute("SELECT storage_gb FROM avito_eval WHERE model=? AND min>0 AND storage_gb>0 "
                                               "AND updated_at>=?", (model, since))}
        if city != self.home:
            found |= {r[0] for r in self.db.execute("SELECT storage_gb FROM avito_eval_city WHERE city=? AND model=? AND min>0 "
                                                    "AND storage_gb>0 AND updated_at>=?", (city, model, since))}
        return sorted(found)

    def priced(self, city: str, model: str, storage: int) -> dict[str, str]:
        key = "" if city == self.home else city
        return dict(self.db.execute("SELECT condition, MAX(day) FROM avito_eval_history WHERE city=? AND model=? AND storage_gb=? "
                                    "GROUP BY condition", (key, model, storage)))

    def evaluation(self, city: str, model: str, storage: int, since: str) -> list[dict]:
        known = {condition: (low, high, updated, self.home) for condition, low, high, updated in self.db.execute(
            "SELECT condition, min, max, updated_at FROM avito_eval WHERE model=? AND storage_gb=? AND min>0 AND updated_at>=?",
            (model, storage, since))}
        if city != self.home:
            known |= {condition: (low, high, updated, city) for condition, low, high, updated in self.db.execute(
                "SELECT condition, min, max, updated_at FROM avito_eval_city WHERE city=? AND model=? AND storage_gb=? AND min>0 "
                "AND updated_at>=?", (city, model, storage, since))}
        days = {source: self.priced(source, model, storage) for source in {row[3] for row in known.values()}}
        rows = []
        for condition in EVAL_CONDITIONS:
            if condition in known:
                low, high, updated, source = known[condition]
                rows.append({"condition": condition, "min": low, "max": high, "avg": eval_price(low, high),
                             "updated": min(updated[:10], days[source].get(condition) or updated[:10]), "city": city_name(source)})
        return rows

    def history(self, city: str, model: str, storage: int, since: datetime) -> list[dict]:
        days: dict[str, dict[str, int]] = {}
        key = "" if city == self.home else city
        for day, condition, low, high in self.db.execute(
                "SELECT day, condition, min, max FROM avito_eval_history WHERE city=? AND model=? AND storage_gb=? AND day>=? "
                "ORDER BY day", (key, model, storage, since.date().isoformat())):
            if condition in EVAL_CONDITIONS:
                days.setdefault(day, {})[condition] = eval_price(low, high)
        return [{"day": day, "values": values} for day, values in sorted(days.items())]

    @staticmethod
    def trend(history: list[dict]) -> dict[str, dict]:
        result = {}
        for condition in EVAL_CONDITIONS:
            points = [(item["day"], item["values"][condition]) for item in history if condition in item["values"]]
            if len(points) > 1:
                (first_day, first), (last_day, last) = points[0], points[-1]
                result[condition] = {"last": last, "change": last - first,
                                     "days": (date.fromisoformat(last_day) - date.fromisoformat(first_day)).days}
        return result

    def report(self, model: str, storage: int, city: str, now: datetime) -> dict:
        title = self.cities[city]
        fresh, week = ((now - timedelta(hours=hours)).isoformat() for hours in (EVAL_HOURS, EVAL_FALLBACK_HOURS))
        storages = self.storages(model, title, week)
        if storages and storage not in storages:
            storage = min(storages, key=lambda s: (abs(s - storage), s))
        key = (model, storage, city, i18n.current)
        stamp = tuple(self.db.execute("SELECT (SELECT MAX(updated_at) FROM avito_eval), "
                                      "(SELECT MAX(updated_at) FROM avito_eval_city)").fetchone())
        cached = self.cache.get(key)
        if cached and cached[1] == stamp and time.monotonic() - cached[0] < CACHE_SEC:
            return cached[2]
        stale = bool(storages) and storage not in self.storages(model, title, fresh)
        since = week if stale else fresh
        avito = self.evaluation(title, model, storage, since)
        others = []
        for other, name in self.cities.items():
            if other != city:
                rows = {r["condition"]: r for r in self.evaluation(name, model, storage, since)}
                others.append({"city": other, "title": city_name(name), "ref": next((rows[c] for c in COMPARED if c in rows), None)})
        history = self.history(title, model, storage, now - timedelta(days=CHART_DAYS))
        result = {"model": model, "storage": storage, "storages": storages, "city": city, "city_title": city_name(title), "avito": avito,
                  "updated": max((r["updated"] for r in avito), default=None), "stale": stale, "conditions": list(EVAL_CONDITIONS),
                  "history": history, "trend": self.trend(history), "others": others}
        self.cache[key] = (time.monotonic(), stamp, result)
        return result

    def week_matches(self, f: Filters, now: datetime) -> int:
        titles = sorted(self.cities[key] for key in f.cities if key in self.cities)
        if not titles:
            return 0
        where, args = [f"region IN ({','.join('?' * len(titles))})"], [*titles]
        for column, values in (("model", sorted(f.models)), ("storage_gb", sorted(f.storages))):
            if values:
                where.append(f"{column} IN ({','.join('?' * len(values))})")
                args += values
        for sign, price in ((">=", f.price_min), ("<=", f.price_max)):
            if price is not None:
                where.append(f"price{sign}?")
                args.append(price)
        return self.db.execute(f"SELECT COUNT(*) FROM listings WHERE clean=1 AND seen_at>=? AND {' AND '.join(where)}",
                               ((now - WEEK).isoformat(), *args)).fetchone()[0]

    def value(self, model: str, storage: int, grade: str = "") -> int | None:
        row = self.db.execute("SELECT min, max FROM avito_eval WHERE model=? AND storage_gb=? AND condition=? AND min>0",
                              (model, storage, GRADES.get(grade, GOOD))).fetchone()
        return eval_price(*row) if row else None
