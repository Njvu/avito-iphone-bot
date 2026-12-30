import logging
import statistics
from urllib.parse import urlencode

from bot.catalog import CATALOG_PARAMS

log = logging.getLogger(__name__)

MOBILE_LANE = 1
MOBILE_INTERVAL = 10.0
MOBILE_SHARE_SEC = 30.0
MOBILE_FAILS = 5
MOBILE_COOLDOWN = 30.0
MOBILE_ORIGIN = "https://m.avito.ru"
MOBILE_PAGE = MOBILE_ORIGIN + "/krasnodar/telefony"
MOBILE_KEY = "af0deccbgcgidddjgnvljitntccdduijhdinfgjgfjir"
MOBILE_REFUSED = {401, 403, 429}
MOBILE_FRESH_SEC = 900
MOBILE_JS = """async (path) => {
    try {
        const r = await fetch(path, {headers: {accept: 'application/json'}, credentials: 'include'});
        const text = await r.text();
        let body = null;
        try { body = JSON.parse(text); } catch (e) {}
        const items = ((body && body.result && body.result.items) || []).map((it) => it.value || it)
            .filter((v) => v && v.id).map((v) => [String(v.id), Number(v.time) || 0]);
        return {status: r.status, items, head: body ? Object.keys(body).slice(0, 5).join(',') : text.slice(0, 120)};
    } catch (e) { return {status: -1, items: [], head: String(e).slice(0, 120)}; }
}"""
SOURCES = ("mobile", "web")
TITLES = {"mobile": "мобильное API", "web": "обычный список"}


def mobile_path(location: int) -> str:
    query = {k: v for k, v in CATALOG_PARAMS.items() if k.startswith(("categoryId", "params"))}
    query.update({"key": MOBILE_KEY, "locationId": location, "sort": "date", "page": 1, "display": "list", "limit": 50})
    return f"/api/11/items?{urlencode(query)}"


class MobileProbe:
    def __init__(self, minutes: float, interval: float = MOBILE_INTERVAL):
        self.minutes, self.interval = minutes, interval
        self.end: float | None = None
        self.fails = 0
        self.rest_until = 0.0
        self.stopped = ""
        self.done = False
        self.polls = 0
        self.answered = 0
        self.statuses: dict[str, int] = {}
        self.polled: dict[str, float] = {}
        self.started: set[str] = set()
        self.baseline: dict[str, set[str]] = {source: set() for source in SOURCES}
        self.first: dict[str, dict[str, tuple[float, float | None]]] = {}
        self.lags: dict[str, list[tuple[float, float | None]]] = {source: [] for source in SOURCES}

    def active(self, now: float) -> bool:
        return not self.done and (self.end is None or now < self.end)

    def expired(self, now: float) -> bool:
        return not self.done and self.end is not None and now >= self.end

    def note_poll(self, res: dict, now: float, clock: float) -> None:
        self.polls += 1
        status = res.get("status")
        self.statuses[str(status)] = self.statuses.get(str(status), 0) + 1
        if self.end is None:
            self.end = clock + self.minutes * 60
            log.info("Мобильный опыт: первый запрос — HTTP %s, %s шт., %s; опыт идёт %g мин", status,
                     len(res.get("items") or ()), res.get("head", ""), self.minutes)
        if status in MOBILE_REFUSED:
            self.rest_until = clock + MOBILE_COOLDOWN
        if status == 200 and res.get("items"):
            self.fails = 0
            self.answered += 1
            stamps = [published for _, published in res["items"] if published]
            log.info("Мобильный опыт: ответ — %s шт., самое новое %s, моложе %s мин — %s шт.", len(res["items"]),
                     f"{now - max(stamps):.0f} с назад" if stamps else "без времени", MOBILE_FRESH_SEC // 60,
                     sum(now - published <= MOBILE_FRESH_SEC for published in stamps))
            self.observe("mobile", res["items"], now)
            return
        self.fails += 1
        log.info("Мобильный опыт: ответ без списка — HTTP %s, %s", status, res.get("head", ""))
        if self.fails >= MOBILE_FAILS:
            self.stop(f"{self.fails} ответов подряд без списка (последний HTTP {status}: {res.get('head', '')})")

    def wait(self, clock: float) -> float:
        return max(self.interval, self.rest_until - clock)

    def stop(self, why: str) -> None:
        if not self.stopped:
            self.stopped = why
            log.warning("Мобильный опыт: остановлен — %s", why)
        self.end = 0.0

    def observe(self, source: str, items, now: float) -> None:
        prev = self.polled.get(source)
        self.polled[source] = now
        if source not in self.started:
            self.started.add(source)
            self.baseline[source].update(item_id for item_id, _ in items)
            return
        other = "web" if source == "mobile" else "mobile"
        for item_id, published in items:
            if item_id in self.baseline[source] or not published or now - published > MOBILE_FRESH_SEC:
                continue
            seen = self.first.setdefault(item_id, {})
            if source in seen:
                continue
            seen[source] = (now, prev)
            gap = now - prev if prev else None
            self.lags[source].append((now - published, gap))
            if source == "mobile" and other not in seen:
                log.info("Мобильный опыт: мобильное API увидело %s через %.0f с после публикации (прошлый его запрос %s)",
                         item_id, now - published, f"{gap:.0f} с назад" if gap is not None else "—")
            if other in seen:
                ahead = seen["web"][0] - seen["mobile"][0]
                log.info("Мобильный опыт: %s — мобильное API %s на %.0f с", item_id,
                         "раньше" if ahead > 0 else "позже", abs(ahead))

    def duel(self) -> dict:
        ahead, mobile_sure, web_sure = [], 0, 0
        for seen in self.first.values():
            if "mobile" not in seen or "web" not in seen:
                continue
            (m_at, m_prev), (w_at, w_prev) = seen["mobile"], seen["web"]
            ahead.append(w_at - m_at)
            if w_prev is not None and m_at < w_prev:
                mobile_sure += 1
            if m_prev is not None and w_at < m_prev:
                web_sure += 1
        return {"pairs": len(ahead), "mobile_first": sum(a > 0 for a in ahead),
                "median": statistics.median(ahead) if ahead else None, "mobile_sure": mobile_sure, "web_sure": web_sure}

    def avito_part(self, source: str) -> float | None:
        parts = [max(0.0, lag - gap) for lag, gap in self.lags[source] if gap is not None]
        return statistics.median(parts) if parts else None

    def summary(self) -> str:
        d = self.duel()
        lines = [f"запросов мобильного API {self.polls} (ответов со списком {self.answered}; коды "
                 + ", ".join(f"{k}: {v}" for k, v in sorted(self.statuses.items())) + ")"]
        if self.stopped:
            lines.append(f"остановлен: {self.stopped}")
        if d["pairs"]:
            lines.append(f"новых объявлений, увиденных обоими: {d['pairs']}, мобильное API раньше в {d['mobile_first']}, "
                         f"медиана опережения {d['median']:+.0f} с; точно раньше (до прошлого запроса другого): "
                         f"мобильное {d['mobile_sure']}, обычный {d['web_sure']}")
        else:
            lines.append("общих новых объявлений нет")
        for source in SOURCES:
            lags = [lag for lag, _ in self.lags[source]]
            part = self.avito_part(source)
            if lags:
                lines.append(f"{TITLES[source]}: новых {len(lags)}, задержка медиана {statistics.median(lags):.0f} с, "
                             f"часть Авито (нижняя граница) {'—' if part is None else f'{part:.0f} с'}")
        return "; ".join(lines)

    def finish(self) -> str:
        self.done = True
        text = self.summary()
        log.info("Мобильный опыт: итог — %s", text)
        return text
