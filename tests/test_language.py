import ast
import asyncio
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot.__main__ as ui
from bot import ai, control, i18n, remote, setup_env, webapp
from bot.db import Store
from bot.i18n import shown, tr
from bot.lang_en import EN

ROOT = Path(__file__).resolve().parent.parent
CYRILLIC = re.compile("[а-яё]", re.I)
SLOT = re.compile(r"\{\w*[^{}]*\}")
PARSING = {"damage.py", "parser.py", "models.py", "text.py", "lang_en.py", "i18n.py", "setup_env.py", "browser.py", "__init__.py"}
DATA = {"тб", "гб", "ваш-токен", "нов", "отличн", "частн", "выше рыночн", "Состояние", "Краснодаре", "Москве", "в ",
        "кратко по-русски, 1 предложение", "📊 Статус", "📱 Модели", "💰 Рынок", "🔧 Ремонт", "🔄 Цены Авито", "⏸ Пауза", "▶️ Запуск",
        "❓ Помощь", "📈 Аналитика", "🔁 Рестарт", "(\\d+)\\s*(тб|tb)", "[0-9A-Za-zА-Яа-яЁё]{1,20}"}
BILINGUAL = ("BOT_TOKEN", "TG_PROXY", "REMOTE_PORT", "firewall", "aiogram", "<!doctype", "Ты проверяешь", "магазин(?!", "экран|стекл",
             "aria-label")
APP_DATA = {"Отличное", "Хорошее", "Удовлетворительное", "Краснодар", "Москва", "Русский", "е", "ё", "^[0-9A-Za-zА-Яа-яЁё]{1,20}$"}


@pytest.fixture
def english(monkeypatch):
    monkeypatch.setattr(i18n, "current", "en")


def phrases(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    inner = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            yield node.lineno, "".join(part.value if isinstance(part, ast.Constant) else "7" for part in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in inner:
            yield node.lineno, node.value


def test_every_phrase_of_the_bot_has_an_english_version(english):
    left = [f"{path.name}:{line} {text[:80]}" for path in sorted((ROOT / "bot").glob("*.py")) if path.name not in PARSING
            for line, text in phrases(path) if CYRILLIC.search(text) and text not in EN and text not in DATA
            and not any(word in text for word in BILINGUAL) and CYRILLIC.search(shown(text))]
    assert left == []


def test_english_phrases_are_english_and_keep_their_slots():
    for source, target in EN.items():
        assert sorted(set(SLOT.findall(source))) == sorted(set(SLOT.findall(target))), source
        assert len(re.findall("%[sd]", source)) == len(re.findall("%[sd]", target)), source
    assert [target for target in EN.values() if CYRILLIC.search(target)] == []


def app_words():
    pairs = re.findall(r"^    '((?:[^'\\]|\\.)*)': '((?:[^'\\]|\\.)*)',?$", (ROOT / "webapp" / "i18n.js").read_text(encoding="utf-8"), re.M)
    assert len(pairs) > 400
    return dict(pairs)


def test_every_phrase_of_the_app_has_an_english_version():
    known, call = app_words(), re.compile(r"(?<![\w.])t\('((?:[^'\\]|\\.)*)'")
    for name in ("app.js", "admin-ops.js", "admin-search.js"):
        code = (ROOT / "webapp" / name).read_text(encoding="utf-8")
        assert [text for text in call.findall(code) if CYRILLIC.search(text) and text not in known] == [], name
        rest = re.findall(r"[^'\"`<>\n/]*[а-яёА-ЯЁ][^'\"`<>\n/]*", call.sub("", code))
        assert [text for text in rest if text.strip() not in APP_DATA | {"Язык"}] == [], name
    for source, target in known.items():
        assert sorted(set(SLOT.findall(source))) == sorted(set(SLOT.findall(target))), source


def test_page_of_the_app_follows_the_language(english):
    page = webapp.render_index("1")
    assert '<html lang="en">' in page and "<span>Finds</span>" in page and not CYRILLIC.search(page)
    assert '"i18n.js?v=1"' in page and "/i18n.js" in webapp.PUBLIC_FILES
    i18n.current = "ru"
    page = webapp.render_index("1")
    assert '<html lang="ru">' in page and "<span>Находки</span>" in page


def test_captcha_page_follows_the_language(english):
    for page in (remote.PAGE, remote.BUSY_PAGE):
        text = remote.in_language(page).replace("«проблема с IP»", "")
        assert '<html lang="en">' in text and not CYRILLIC.search(text)
    assert remote.policy(remote.in_language(remote.PAGE)) != remote.policy(remote.PAGE)
    i18n.current = "ru"
    assert remote.in_language(remote.PAGE) == remote.PAGE


def test_stored_russian_reasons_are_shown_in_english(english):
    assert shown("поломка: разбит экран") == "damage: cracked screen"
    assert shown("Хорошее") == "Good" and shown("сегодня в 12:58") == "today at 12:58"
    assert shown("Доступ ограничен: проблема с IP") == "Access restricted: a problem with the IP"
    assert shown("Иван") == "Иван" and shown("iPhone 13") == "iPhone 13" and shown(None) == "None"
    i18n.current = "ru"
    assert shown("Хорошее") == "Хорошее"


def test_log_follows_the_language(english):
    record = logging.LogRecord("bot", logging.WARNING, "", 0, "ИИ %s недоступен: %s", ("openai", "все модели временно недоступны"), None)
    assert i18n.LogLanguage().filter(record)
    assert record.getMessage() == "AI openai is unavailable: every model is temporarily unavailable"


def test_help_profile_and_ai_question_in_english(english):
    for text in (ui.help_text(), ui.short_description(), ui.description()):
        assert text and not CYRILLIC.search(text)
    assert len(ui.short_description()) <= 120 and len(ui.description()) <= 512
    assert "/lang en" in ui.help_text()
    assert '"verdict": "short, in English, 1 sentence"' in ai.prompt("x")


def test_owner_switches_the_language_and_it_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "current", "ru")
    store, changed = Store(tmp_path / "t.db"), []
    monkeypatch.setattr(control, "ctx", SimpleNamespace(store=store, language_changed=lambda: changed.append(1)), raising=False)
    control.set_language("en")
    assert i18n.english() and store.get_state(i18n.KEY) == "en" and changed == [1]
    assert tr("Находки") == "Finds"
    control.set_language("ru")
    assert not i18n.english() and store.get_state(i18n.KEY) == "ru" and tr("Находки") == "Находки"
    assert i18n.use(None) == i18n.settings.language and i18n.use("de") == i18n.settings.language


def test_only_the_owner_switches_the_language_in_the_app(monkeypatch):
    chosen, app = [], webapp.WebApp.__new__(webapp.WebApp)

    async def body(request):
        return request.data
    monkeypatch.setattr(app, "body", body, raising=False)
    monkeypatch.setattr(control, "is_owner", lambda uid: uid == 1)
    monkeypatch.setattr(control, "set_language", chosen.append)

    def ask(uid, value):
        request = type("Request", (dict,), {"data": {"language": value}})(uid=uid)
        return asyncio.run(app.admin_language(request))
    with pytest.raises(webapp.adminapi.Denied):
        ask(2, "en")
    for bad in ("de", None, 1, ["en"]):
        with pytest.raises(webapp.Invalid):
            ask(1, bad)
    assert chosen == [] and ask(1, "en").status == 200 and chosen == ["en"]


def test_setup_asks_for_the_language_first(tmp_path, monkeypatch, capsys):
    env = tmp_path / ".env"
    env.write_text("BOT_LANGUAGE=ru\nBOT_TOKEN=\nADMIN_IDS=\n", encoding="utf-8")
    monkeypatch.setattr(setup_env, "ENV", env)
    asked, answers = [], iter(["en", "1:x", "5", "", ""])
    monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or next(answers))
    setup_env.main()
    assert "BOT_LANGUAGE=en\nBOT_TOKEN=1:x\nADMIN_IDS=5" in env.read_text(encoding="utf-8")
    assert not any(CYRILLIC.search(text) for text in asked[1:]) and not CYRILLIC.search(capsys.readouterr().out.replace(str(env), ""))


def test_english_readme_has_no_russian_and_no_long_dashes():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert not CYRILLIC.search(text) and "—" not in text and "–" not in text
