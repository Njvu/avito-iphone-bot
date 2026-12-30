import logging
import re
from functools import lru_cache

from bot.config import settings
from bot.lang_en import EN

LANGS = {"ru": "Русский", "en": "English"}
KEY = "language"
CYRILLIC = re.compile(r"[а-яё]", re.I)
SLOT = re.compile(r"\{(\d+)[^{}]*\}")
MAX_TEXT = 500
current = settings.language


def use(code: str | None) -> str:
    global current
    current = code if code in LANGS else settings.language
    return current


def english() -> bool:
    return current == "en"


def tr(text: str, *args) -> str:
    if english():
        text = EN.get(text, text)
    return text.format(*args) if args else text


def plural(n: int, one: str, few: str, many: str) -> str:
    if english():
        return tr(one) if n == 1 else tr(many)
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


@lru_cache(maxsize=1)
def patterns() -> list[tuple[re.Pattern, str]]:
    found = []
    for source, target in EN.items():
        parts = SLOT.split(source)
        solid = "".join(parts[::2])
        if len(parts) > 1 and CYRILLIC.search(solid):
            seen: set[str] = set()
            body = re.escape(parts[0])
            for slot, tail in zip(parts[1::2], parts[2::2]):
                body += f"(?P=a{slot})" if slot in seen else f"(?P<a{slot}>.+?)"
                body += re.escape(tail)
                seen.add(slot)
            found.append((len(solid), re.compile(body, re.S), SLOT.sub(r"{a\1}", target)))
    return [(rule, target) for _, rule, target in sorted(found, key=lambda x: -x[0])]


@lru_cache(maxsize=2000)
def translated(text: str) -> str:
    if text in EN:
        return EN[text]
    for rule, target in patterns():
        if m := rule.fullmatch(text):
            return target.format(**{key: translated(value) if CYRILLIC.search(value) else value for key, value in m.groupdict().items()})
    return text


def shown(value) -> str:
    text = str(value)
    return translated(text) if english() and len(text) <= MAX_TEXT and CYRILLIC.search(text) else text


class LogLanguage(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if english() and isinstance(record.msg, str):
            record.msg = EN.get(record.msg, record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(shown(x) if isinstance(x, (str, BaseException)) else x for x in record.args)
        return True
