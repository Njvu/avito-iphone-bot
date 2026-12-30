import logging
from collections import deque
from itertools import accumulate

log = logging.getLogger(__name__)

PERIOD = 30.0
STEP = 0.005
KEEP = 400
KEEP_SEC = 86400.0
MIN_SAMPLES = 24
MIN_AFTER_SHIFT = 12
TIGHT_GAP = 6.0
HALF_LIFE = 3 * 3600.0
ROUNDS = 25
CORE = 0.85
PEAK = 1.0
LEAD = 1.0
TAIL = 0.5
MIN_SPAN = 6.0
MAX_SPAN = 15.0
EARLY = 3.0
LATE = 3.0
RECENT = 24
MAX_MISSES = 10
SAME_POLL = 1.0


class SwitchClock:
    def __init__(self, period: float = PERIOD):
        self.period = period
        self.bins = round(period / STEP)
        self.samples: deque = deque(maxlen=KEEP)
        self.recent: deque = deque(maxlen=RECENT)
        self.last = float("-inf")
        self.relearned = 0
        self.found: tuple[float, float] | None = None
        self.core: tuple[float, float] | None = None
        self.peak: float | None = None

    def segments(self, seen: float, gap: float) -> list[tuple[int, int]]:
        lo = int(((seen - gap) % self.period) / STEP) % self.bins
        hi = int((seen % self.period) / STEP) % self.bins
        return [(lo, hi)] if lo <= hi else [(lo, self.bins - 1), (0, hi)]

    def density(self, now: float) -> list[float] | None:
        rows = [(0.5 ** (max(0.0, now - seen) / HALF_LIFE), self.segments(seen, gap)) for seen, gap in self.samples]
        total = sum(weight for weight, _ in rows)
        if not rows or total <= 0:
            return None
        f = [1.0 / self.bins] * self.bins
        for _ in range(ROUNDS):
            sums = [0.0, *accumulate(f)]
            marks = [0.0] * (self.bins + 1)
            for weight, parts in rows:
                mass = sum(sums[hi + 1] - sums[lo] for lo, hi in parts)
                if mass <= 0:
                    continue
                share = weight / mass
                for lo, hi in parts:
                    marks[lo] += share
                    marks[hi + 1] -= share
            f = [value * cover / total for value, cover in zip(f, accumulate(marks))]
        return f

    def arc(self, f: list[float], need: float) -> tuple[int, int]:
        doubled = [0.0, *accumulate(f + f)]
        best, j = (0, self.bins), 0
        for i in range(self.bins):
            j = max(j, i)
            while j < i + self.bins and doubled[j + 1] - doubled[i] < need:
                j += 1
            if j - i + 1 < best[1]:
                best = (i, j - i + 1)
        return best

    def densest(self, f: list[float], width: int) -> int:
        doubled = [0.0, *accumulate(f + f)]
        start = max(range(self.bins), key=lambda i: doubled[i + width] - doubled[i])
        return start + width // 2

    def learn(self, now: float | None = None) -> tuple[float, float] | None:
        self.core = self.peak = None
        if len(self.samples) < (MIN_AFTER_SHIFT if self.relearned else MIN_SAMPLES):
            return None
        f = self.density(self.samples[-1][0] if now is None else now)
        if f is None:
            return None
        lo, length = self.arc(f, CORE * sum(f))
        if length * STEP > MAX_SPAN:
            return None
        self.core = ((lo * STEP) % self.period, length * STEP)
        self.peak = ((self.densest(f, round(PEAK / STEP)) + 0.5) * STEP) % self.period
        start = (lo * STEP - LEAD) % self.period
        return round(start, 3), round(max(MIN_SPAN, length * STEP + LEAD + TAIL), 3)

    def window(self) -> tuple[float, float] | None:
        return self.found

    def missed(self, seen_at: float, gap: float) -> bool:
        if self.found is None:
            return False
        if gap >= self.period:
            return False
        start, span = self.found
        lead = (seen_at - gap - start + EARLY) % self.period
        return lead > span + EARLY + LATE and lead + gap < self.period

    def misses(self) -> int:
        return sum(missed for _, missed in self.recent)

    def shift(self, seen_at: float) -> None:
        cut = min(at for at, missed in self.recent if missed)
        keep = [(seen, gap) for seen, gap in self.samples if seen >= cut]
        self.samples.clear()
        self.samples.extend(keep)
        self.recent.clear()
        self.relearned += 1
        self.found = self.learn(seen_at)

    def moved(self, seen_at: float) -> None:
        misses, seen = self.misses(), len(self.recent)
        self.shift(seen_at)
        log.info("Смена выдачи Авито: %s из последних %s новых объявлений появились вне окна — окно сдвинулось, "
                 "учусь по свежим замерам (%s): %s", misses, seen, len(self.samples), self.note() or "окна пока нет")

    def observe(self, seen_at: float, gap: float | None) -> None:
        if gap is None or gap <= 0 or gap >= self.period / 2 or seen_at - self.last < SAME_POLL:
            return
        self.last = seen_at
        if self.found is not None:
            self.recent.append((seen_at, self.missed(seen_at, gap)))
        while self.samples and seen_at - self.samples[0][0] > KEEP_SEC:
            self.samples.popleft()
        if gap <= TIGHT_GAP:
            self.samples.append((seen_at, gap))
        if self.found is not None and self.misses() >= MAX_MISSES:
            self.moved(seen_at)
            return
        if gap > TIGHT_GAP:
            return
        had, core, peak = self.found, self.core, self.peak
        found = self.learn(seen_at)
        if found is None and had is not None:
            self.core, self.peak = core, peak
            return
        self.found = found
        if had is None and found is not None:
            log.info("Смена выдачи Авито: окно определено — %s", self.note())

    def dump(self) -> list[list[float]]:
        return [[round(seen, 3), round(gap, 3)] for seen, gap in self.samples]

    def load(self, rows, now: float) -> int:
        for seen, gap in sorted((float(seen), float(gap)) for seen, gap in rows):
            if 0 < gap <= TIGHT_GAP and now - seen <= KEEP_SEC and seen - self.last >= SAME_POLL:
                self.samples.append((seen, gap))
                self.last = seen
        self.found = self.learn(now)
        if self.found is not None:
            log.info("Смена выдачи Авито: окно по сохранённым замерам — %s", self.note())
        return len(self.samples)

    def hot(self, moment: float, span: float = 0.0) -> bool:
        if self.found is None:
            return False
        start, length = self.found
        return (moment - start) % self.period <= (min(length, span) if span > 0 else length)

    def due(self, at: float, last: float | None = None, offset: float = 0.0, idle: float = 0.0,
            span: float = 0.0) -> float:
        if self.found is None:
            return at
        start, length = self.found
        if span > 0:
            length = min(length, span)
        pos = (at - start - offset) % self.period
        if pos <= max(0.0, length - offset):
            return at
        target = at + self.period - pos
        if idle > 0 and last is not None and target - last > idle:
            return max(at, last + idle)
        return target

    def note(self) -> str:
        if self.found is None:
            return ""
        start, span = self.found
        text = f"с {start:.0f}-й по {(start + span) % self.period:.0f}-ю с каждых {self.period:.0f} с"
        if self.core is not None and self.peak is not None:
            low, width = self.core
            text += (f" (смена: {CORE:.0%} — с {low:.3f} по {(low + width) % self.period:.3f} с, "
                     f"чаще всего около {self.peak:.3f} с)")
        return text + f" (замеров {len(self.samples)}, вне окна {self.misses()} из {len(self.recent)})"
