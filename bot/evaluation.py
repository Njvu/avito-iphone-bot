import asyncio
import logging
import random
import re
import time
from collections.abc import Callable, Iterable
from datetime import date, datetime

from bot.matching import CITIES
from bot.models import canonical_model
from bot.text import normalize

log = logging.getLogger(__name__)

CATEGORY = 84
ATTR_BRAND, ATTR_MODEL, ATTR_MEMORY, ATTR_COLOR, ATTR_CONDITION = 110618, 110617, 110615, 110616, 121588
APPLE = 469735
CONDITIONS = {"Отличное": 2850685, "Хорошее": 2850686, "Удовлетворительное": 2850687, "Требуется ремонт": 2850688}
EVAL_CONDITIONS = ("Отличное", "Хорошее", "Удовлетворительное")
NEIGHBORS = {"Отличное": ("Хорошее", "Удовлетворительное"), "Хорошее": ("Отличное", "Удовлетворительное")}
SHORT = {"Отличное": "отл", "Хорошее": "хор", "Удовлетворительное": "удовл", "Требуется ремонт": "ремонт"}
LAYOUT = "/web/1/imv/goods/landing/layout"
RETRIES, RETRY_WAIT, PAUSE, COOLDOWN = 5, 120, (3.0, 5.0), 1800
RATE_LIMITED = (429, 439)
LANE_STREAK, LANE_OUT_SEC = 3, 1800
PREDICTION = "/web/1/imv/goods/landing/prediction"
COMPARE_LOG_EVERY = 25


def storage_from_label(label: str) -> int:
    s = normalize(label)
    m = re.search(r"(\d+)\s*(тб|tb)", s)
    if m:
        return int(m.group(1)) * 1024
    m = re.search(r"(\d+)", s)
    return int(m.group(1)) if m else 0


class RateLimited(RuntimeError):
    pass


def why(error: BaseException) -> str:
    text = (str(error).splitlines() or [""])[0][:200]
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


def eval_price(low: int, high: int, basis: str = "avg") -> int:
    return {"max": high, "min": low}.get(basis, (low + high) // 2)


def eval_condition(condition: str) -> str:
    c = normalize(condition)
    if "нов" in c or "отличн" in c:
        return "Отличное"
    return "Хорошее"


def _field(layout: dict, attr: int) -> dict | None:
    for block in layout.get("layout", []):
        for f in block.get("fields", []):
            if f.get("attrId") == attr:
                return f
    return None


def city_gap(rows: list[tuple]) -> dict:
    gaps = [((there_min - here_min) + (there_max - here_max)) / 2
            for _, _, _, here_min, here_max, there_min, there_max in rows]
    if not gaps:
        return {"count": 0, "mean": 0.0, "mean_abs": 0.0, "max_abs": 0.0, "same": 0}
    return {"count": len(gaps), "mean": sum(gaps) / len(gaps), "mean_abs": sum(map(abs, gaps)) / len(gaps),
            "max_abs": max(map(abs, gaps)), "same": sum(abs(g) < 1 for g in gaps)}


def _params(**values: int) -> list[dict]:
    ids = {"memory": ATTR_MEMORY, "model": ATTR_MODEL, "brand": ATTR_BRAND, "condition": ATTR_CONDITION,
           "color": ATTR_COLOR}
    return [{"attrId": ids[k], "valueId": v} for k, v in values.items() if v]


class AvitoEvaluation:
    def __init__(self, avito, store, city: str, wanted: Callable[[], Iterable[str]] | None = None):
        self.avito, self.store, self.city, self.wanted = avito, store, city, wanted
        self.extra_cities = tuple(name for name in CITIES.values() if name != city)
        self.refresh_since: datetime | None = None
        self.fresh_since: datetime | None = None
        self.cooldown_until = 0.0
        self._day = None
        self._location = None
        self._models: dict[str, int] = {}
        self._options: dict[str, tuple[dict[int, int], int]] = {}
        self._patient = False
        self.streak = self.rejected = 0
        self.max_streak: int | None = None

    def worker(self, avito) -> "AvitoEvaluation":
        self._reset_daily()
        w = AvitoEvaluation(avito, self.store, self.city, self.wanted)
        w.refresh_since, w.fresh_since, w._day = self.refresh_since, self.fresh_since, self._day
        w._models, w._options, w._location = self._models, self._options, self._location
        w.extra_cities, w.max_streak = self.extra_cities, LANE_STREAK
        return w

    def _reset_daily(self):
        if self._day != date.today():
            self._day = date.today()
            self._models.clear()
            self._options.clear()

    async def _call(self, path: str, body: dict | None = None, patient: bool = False) -> dict:
        for attempt in range(RETRIES + 1):
            await asyncio.sleep(random.uniform(*PAUSE))
            data = await self.avito.api(path, body)
            limited = isinstance(data, dict) and data.get("__status") in RATE_LIMITED
            if limited:
                self.streak += 1
                self.rejected += 1
            elif isinstance(data, dict) and "__status" not in data:
                self.streak = 0
            if limited and self.max_streak and self.streak >= self.max_streak:
                raise RateLimited(f"{path}: {data['__status']} {self.streak} раза подряд")
            if limited and not patient:
                self.cooldown_until = time.monotonic() + COOLDOWN
                raise RateLimited(f"{path}: {data['__status']}, следующая попытка через {COOLDOWN // 60} мин")
            if limited and attempt < RETRIES:
                log.info("Калькулятор Авито: слишком часто (%s), жду %s с", data["__status"], RETRY_WAIT)
                await asyncio.sleep(RETRY_WAIT)
                continue
            if limited:
                raise RateLimited(f"{path}: {data['__status']}")
            if not isinstance(data, dict) or "__status" in data:
                raise RuntimeError(f"{path}: {data.get('__status') if isinstance(data, dict) else data}")
            return data

    async def location_id(self) -> int:
        key = f"eval_location:{self.city}"
        if not self._location:
            self._location = int(self.store.get_state(key, "0")) or None
        if not self._location:
            data = await self._call(f"/web/1/slocations?q={self.city}", patient=self._patient)
            locations = data.get("result", {}).get("locations", [])
            exact = [x for x in locations if x.get("names", {}).get("1") == self.city]
            self._location = (exact or locations)[0]["id"]
            self.store.set_state(key, self._location)
        return self._location

    async def _model_ids(self) -> dict[str, int]:
        if not self._models:
            layout = await self._call(LAYOUT, {"categoryId": CATEGORY, "params": _params(brand=APPLE)},
                                      patient=self._patient)
            for o in (_field(layout, ATTR_MODEL) or {}).get("options", []):
                model = canonical_model(o["label"])
                if model:
                    self._models[model] = o["valueId"]
        return self._models

    async def city_location(self, city: str) -> int:
        data = await self._call(f"/web/1/slocations?q={city}", patient=True)
        locations = data.get("result", {}).get("locations", [])
        exact = [x for x in locations if x.get("names", {}).get("1") == city]
        return (exact or locations)[0]["id"]

    async def _predict(self, location: int, model_id: int, mem_id: int, color: int, cond: str,
                       patient: bool = True) -> tuple[int, int] | None:
        body = {"categoryId": CATEGORY, "locationID": location,
                "params": _params(memory=mem_id, model=model_id, brand=APPLE, condition=CONDITIONS[cond], color=color)}
        pred = await self._call(PREDICTION, body, patient=patient)
        if pred.get("isPredicted") and pred.get("min") and pred.get("max"):
            return int(pred["min"]), int(pred["max"])
        return None

    async def compare_cities(self, city: str) -> list[tuple[str, int, str, int, int, int, int]]:
        self._patient = True
        log.info("Сравнение городов: начало, %s", city)
        home, other = await self.location_id(), await self.city_location(city)
        ids = await self._model_ids()
        rows = []
        for model in sorted(ids):
            known = {(storage, cond) for storage, cond, _, _ in self.store.evals_for(model)}
            if not known:
                continue
            memory, color = await self._model_options(model, ids[model])
            for storage, cond in sorted(known):
                if storage not in memory:
                    continue
                try:
                    here = await self._predict(home, ids[model], memory[storage], color, cond)
                    there = await self._predict(other, ids[model], memory[storage], color, cond)
                except Exception as e:
                    log.warning("Сравнение городов, %s %s ГБ «%s»: %s", model, storage, cond, e)
                    continue
                if here and there:
                    rows.append((model, storage, cond, *here, *there))
                    if len(rows) % COMPARE_LOG_EVERY == 0:
                        log.info("Сравнение городов: пар %s, сейчас iPhone %s", len(rows), model)
        log.info("Сравнение городов: конец, пар %s", len(rows))
        return rows

    async def catalog_models(self) -> list[tuple[str, int]]:
        layout = await self._call(LAYOUT, {"categoryId": CATEGORY, "params": _params(brand=APPLE)}, patient=True)
        return [(o["label"], o["valueId"]) for o in (_field(layout, ATTR_MODEL) or {}).get("options", [])]

    async def _model_options(self, model: str, model_id: int) -> tuple[dict[int, int], int]:
        if model not in self._options:
            layout = await self._call(LAYOUT, {"categoryId": CATEGORY, "params": _params(brand=APPLE, model=model_id)},
                                      patient=self._patient)
            memory = {storage_from_label(o["label"]): o["valueId"]
                      for o in (_field(layout, ATTR_MEMORY) or {}).get("options", [])}
            colors = (_field(layout, ATTR_COLOR) or {}).get("options", [])
            self._options[model] = ({k: v for k, v in memory.items() if k}, colors[0]["valueId"] if colors else 0)
        return self._options[model]

    def priced_cities(self) -> tuple[str, ...]:
        if self.wanted is None:
            return self.extra_cities
        wanted = set(self.wanted())
        return tuple(city for city in self.extra_cities if city in wanted)

    def pending(self, models: list[str]) -> bool:
        return not self._models or any(m in self._models and not self._fresh(m) for m in models) or any(
            m in self._models and not self._city_fresh(city, m) for city in self.priced_cities() for m in models)

    def _city_fresh(self, city: str, model: str) -> bool:
        storages = list(self._options[model][0]) if model in self._options else self.store.eval_storages(model)
        return bool(storages) and all(self._city_is_fresh(city, model, s, c) for s in storages for c in EVAL_CONDITIONS)

    def _city_is_fresh(self, city: str, model: str, storage: int, cond: str) -> bool:
        return self.store.city_eval_fresh(city, model, storage, cond, self._fresh_hours())

    async def city_id(self, city: str) -> int:
        key = f"eval_location:{city}"
        location = int(self.store.get_state(key, "0"))
        if not location:
            location = await self.city_location(city)
            self.store.set_state(key, location)
        return location

    async def _fill_city(self, city: str, models: list[str], ids: dict[str, int], budget: int, done: int,
                         patient: bool) -> int:
        location = await self.city_id(city)
        for model in models:
            if model not in ids or self._city_fresh(city, model):
                continue
            memory, color = await self._model_options(model, ids[model])
            for storage, mem_id in sorted(memory.items()):
                for cond in EVAL_CONDITIONS:
                    if self._city_is_fresh(city, model, storage, cond):
                        continue
                    if done >= budget:
                        return done
                    try:
                        price = await self._predict(location, ids[model], mem_id, color, cond, patient)
                    except RateLimited:
                        raise
                    except Exception as e:
                        log.warning("Калькулятор Авито, %s, %s %s ГБ «%s»: %s", city, model, storage, cond, why(e))
                        continue
                    done += 1
                    self.store.save_city_eval(city, model, storage, cond, *(price or (0, 0)))
        return done

    def _fresh(self, model: str) -> bool:
        storages = list(self._options[model][0]) if model in self._options else self.store.eval_storages(model)
        return bool(storages) and all(self._is_fresh(model, s, c) for s in storages for c in EVAL_CONDITIONS)

    def _fresh_hours(self) -> float:
        since = self.refresh_since or self.fresh_since
        return (datetime.now() - since).total_seconds() / 3600 if since else 24

    def _is_fresh(self, model: str, storage: int, cond: str) -> bool:
        return self.store.eval_fresh(model, storage, cond, self._fresh_hours())

    async def step(self, models: list[str], budget: int = 15, patient: bool = False) -> int:
        self._reset_daily()
        done = 0
        if not patient and time.monotonic() < self.cooldown_until:
            return 0
        self._patient = patient
        try:
            location = await self.location_id()
            ids = await self._model_ids()
            for model in models:
                if model not in ids or self._fresh(model):
                    continue
                memory, color = await self._model_options(model, ids[model])
                for storage, mem_id in sorted(memory.items()):
                    for cond in EVAL_CONDITIONS:
                        if self._is_fresh(model, storage, cond):
                            continue
                        if done >= budget:
                            return done
                        body = {"categoryId": CATEGORY, "locationID": location,
                                "params": _params(memory=mem_id, model=ids[model], brand=APPLE,
                                                  condition=CONDITIONS[cond], color=color)}
                        try:
                            pred = await self._call(PREDICTION, body, patient=patient)
                        except RateLimited:
                            raise
                        except Exception as e:
                            log.warning("Калькулятор Авито, %s %s ГБ «%s»: %s", model, storage, cond, why(e))
                            continue
                        done += 1
                        ok = pred.get("isPredicted") and pred.get("min") and pred.get("max")
                        self.store.save_eval(model, storage, cond, int(pred["min"]) if ok else 0,
                                             int(pred["max"]) if ok else 0)
            for city in self.priced_cities():
                done = await self._fill_city(city, models, ids, budget, done, patient)
        except Exception as e:
            log.warning("Калькулятор Авито: %s", why(e))
        finally:
            if done:
                log.info("Калькулятор Авито: обновлено %s оценок, всего %s", done, self.store.evals_count())
        return done
