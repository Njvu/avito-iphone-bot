import functools
import http.server
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "webapp"
EMOJI = re.compile("✅|🟢|🔴|⛔")


def read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def tag(text: str, marker: str) -> str:
    return re.search(rf"<input[^>]*{re.escape(marker)}[^>]*>", text).group(0)


def css_rule(css: str, selector: str) -> str:
    return re.search(re.escape(selector) + r" \{([^}]*)\}", css).group(1)


def test_cut_parts_are_gone_from_the_app():
    assert sorted(path.name for path in WEB.iterdir() if not path.name.startswith(".")) == [
        "admin-ops.js", "admin-search.js", "app.css", "app.js", "i18n.js", "index.html", "logo.webp", "space.jpg", "telegram-web-app.js"]
    app, page = read("app.js"), read("index.html")
    for word in ("подписк", "Подписк", "промокод", "оплат", "Склад", "поддержк", "Поддержк", "оферт", "/api/city", "/api/stock",
                 "/api/support", "/api/consent", "/api/forget-me", "/api/invoice", "/api/payment", "/api/admin/people",
                 "/api/admin/export", "location.replace('/info')"):
        assert word not in app, word
    assert re.findall(r'data-tab="(\w+)"', page) == ["finds", "searches", "market", "more", "admin"]
    assert re.findall(r'<script src="([\w-]+\.js)">', page) == [
        "telegram-web-app.js", "i18n.js", "admin-ops.js", "admin-search.js", "app.js"]


def test_app_texts_use_neutral_marks():
    app = read("app.js")
    assert not EMOJI.search("\n".join(line for line in app.splitlines() if "MARKS" not in line))
    assert "toastBox.textContent = neutral(message);" in app and "return e(neutral(child.textContent));" in app
    assert "${P.e(P.neutral(data.check.lines.join('\\n')))}" in read("admin-search.js")


def test_same_action_same_words():
    app, search = read("app.js"), read("admin-search.js")
    assert ">${t('Разблокировать продавца')}</button>" in app
    assert "P.actionButton(t('Разблокировать продавца'), 'search-unblock'" in search
    assert "Через сколько удалять объявления в чате" in app and "объявления из чата" not in app


def test_user_actions_are_guarded_against_double_clicks():
    app = read("app.js")
    guarded = set(re.search(r"const GUARDED = \[([^\]]+)\]", app).group(1).replace("'", "").replace(" ", "").split(","))
    assert guarded >= {"toggle-pause", "toggle-search", "delete-search", "save-search", "unblock"}
    assert "if (GUARDED.includes(action)) return guarded(" in app


def test_buttons_differ_by_shape():
    css = read("app.css")
    assert "dashed" in css_rule(css, ".button.red") and "border-width: 1px" in css_rule(css, ".button.secondary")
    assert "opacity" in css_rule(css, ".button:disabled, .link-button:disabled")


def test_switches_and_placeholder_only_inputs_have_labels():
    app, ops = read("app.js"), read("admin-ops.js")
    for marker in ('id="quiet-toggle"', 'id="pause-toggle"', 'data-action="toggle-search"'):
        assert "aria-label=" in tag(app, marker), marker
    search = tag(app, 'data-action="toggle-search"')
    assert "Присылать находки поиска" in search and "включён" not in search
    assert "aria-label=" in tag(ops, 'id="ops-captcha-text"')


def test_one_plural_helper_for_counts():
    app = read("app.js")
    assert app.count("const plural = ") == 1
    for usage in ("t('{0} {1} назад', minutes, plural(minutes, [t('минуту'), t('минуты'), t('минут')]))",
                  "t('{0} {1} назад', hours, plural(hours, [t('час'), t('часа'), t('часов')]))",
                  "plural(n, [t('объявление'), t('объявления'), t('объявлений')])"):
        assert usage in app, usage


def test_market_fork_shows_the_average_and_honest_dates():
    app, css = read("app.js"), read("app.css")
    assert "<small>${t('ср. {0}', money(item.avg))}</small>" in app and '<i class="scale-mid" style="left:${pos(item.avg).toFixed(2)}%">' in app
    mid = css_rule(css, ".scale-mid")
    assert "width: 2px" in mid and "#fff" in mid and not re.search(r"red|green|--(green|red|blue|purple)", mid)
    assert "средней цены рынка («ср.»)" in app
    assert "t('обновлено {0}', e(date(market.updated)))" in app and "<em>${t('от {0}', e(date(item.updated)))}</em>" in app
    assert "market.stale ? t('Свежей оценки Авито за двое суток нет — показываем последнюю за неделю. ') : ''" in app


def test_other_city_card_says_whose_price_it_shows():
    app = read("app.js")
    assert "item.ref.city && item.ref.city !== item.title ? ` ${t('· как {0}', e(cityIn(item.ref.city)))}` : ''" in app
    assert "'Краснодар': t('в Краснодаре'), 'Москва': t('в Москве')" in app
    assert "ref: ref && { ...ref, city: other.title }" in app


def test_market_chart_spaces_real_days_and_has_one_empty_state():
    app = read("app.js")
    assert "x = index =>" not in app and "const x = day =>" in app and "/ 864e5" in app
    assert "t('Пока одна оценка — {0}. Линия появится после следующего обновления', e(date(items[0].day).replace(/\\.$/, '')))" in app
    assert "t('· {0} · {1} за {2} дн.', money(trend.last), trend.change ?" in app and "trend.days)" in app and "market.trend)" in app
    assert "t('Авито ещё не оценил iPhone {0}. База цен обновляется каждую ночь', e(market.model))" in app
    assert "trend: { 'Отличное': { last: 51500, change: -500, days: 8 }" in app and "avg: 47750" in app


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.split("?")[0].endswith("/telegram-web-app.js"):
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        super().do_GET()


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 128


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    handler = Quiet
    server = Server(("127.0.0.1", 0), functools.partial(handler, directory=str(WEB)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    manager = sync_api.sync_playwright().start()
    try:
        chromium = manager.chromium.launch()
    except Exception as e:
        manager.stop()
        server.shutdown()
        pytest.skip(f"Chromium недоступен: {e}")
    yield chromium, f"http://127.0.0.1:{server.server_address[1]}/index.html"
    chromium.close()
    manager.stop()
    server.shutdown()


SIGNED_IN = "window.Telegram = { WebApp: { ready() {}, expand() {}, platform: 'android', initData: 'signed' } };"


def open_app(browser, query, script="", api=None, dialog=None):
    chromium, base = browser
    page = chromium.new_page(viewport={"width": 390, "height": 900})
    page.add_init_script("try { sessionStorage.setItem('splash', '1'); } catch (_) {}" + script)
    if "demo=1" not in query and "Telegram" not in script:
        page.add_init_script(SIGNED_IN)
    page.route("https://telegram.org/**", lambda route: route.abort())
    if api:
        page.route("**/api/**", api)
    page.on("dialog", dialog or (lambda box: box.accept()))
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{base}?{query}")
    page.wait_for_selector("#app > *")
    return page, errors


def go(page, selector):
    page.click(selector)
    page.wait_for_timeout(150)


def test_demo_helpers_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    words = page.evaluate("[1, 2, 5, 11, 21, 22, 111].map(n => ParserApp.plural(n, ['день', 'дня', 'дней']))")
    assert words == ["день", "дня", "дней", "дней", "день", "дня", "дней"]
    assert page.evaluate("ParserApp.neutral('✅ а 🟢 б 🔴 в ⛔️ г')") == "✓ а ● б ○ в ○ г"
    assert page.locator("#admin-tab").is_hidden() and "active" in page.get_attribute('[data-tab="finds"]', "class")
    assert not errors
    page.close()


def test_market_tab_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="market"]')
    page.wait_for_selector(".scale-mid")
    assert page.locator(".scale-mid").count() == 3 and "ср. 47" in page.inner_text(".scale")
    assert page.inner_text(".market-card-head .pill").startswith("обновлено")
    assert "↓450 ₽ за 8 дн." in page.inner_text(".legend") and page.locator(".chart-line").count() == 3
    assert "как в" not in page.inner_text(".market-others")
    go(page, '[data-market-city="moskva"]')
    assert "Краснодар" in page.inner_text(".market-others") and "как в" not in page.inner_text(".market-others")
    page.evaluate("const m = ParserApp.state.market; m.others[0].ref.city = 'Москва'; m.history = m.history.slice(-1); "
                  "m.stale = true; m.avito[2].updated = '2026-11-01'; ParserApp.render();")
    body = page.inner_text("#app")
    assert "как в Москве" in body and "Пока одна оценка" in body and "Свежей оценки Авито за двое суток нет" in body
    assert ".." not in page.inner_text(".market-body .empty")
    assert page.locator(".scale-name em").count() == 1 and page.locator(".chart").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.evaluate("ParserApp.state.market = { ...ParserApp.state.market, storages: [], avito: [], history: [], trend: {}, others: [] }; "
                  "ParserApp.render();")
    model = page.evaluate("ParserApp.state.market.model")
    assert f"Авито ещё не оценил iPhone {model}. База цен обновляется каждую ночь" in page.inner_text("#app")
    assert page.locator(".market-body").count() == 1 and page.locator(".market-others-card").count() == 0
    assert page.locator("#market-storage option").count() > 0
    assert not errors
    page.close()


TWO_CITIES = ["Краснодар", "Москва"]


def test_app_shows_two_cities_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="market"]')
    page.wait_for_selector(".market-other")
    segments = ".segmented [data-market-city]"
    assert page.eval_on_selector_all(segments, "items => items.map(item => item.textContent)") == TWO_CITIES
    assert page.eval_on_selector_all(segments, "items => items.every(item => item.scrollWidth <= item.clientWidth)")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    go(page, '.segmented [data-market-city="moskva"]')
    page.wait_for_function("ParserApp.state.market.city === 'moskva' && !!document.querySelector('.market-other')")
    assert page.locator(".market-other strong").all_inner_texts() == ["Краснодар"]
    assert page.inner_text(".market-others-card h2") == "Другой город"
    page.evaluate("const m = ParserApp.state.market; m.others[0].ref.city = 'Москва'; "
                  "ParserApp.render();")
    others = page.inner_text(".market-others")
    assert "как в Москве" in others
    assert not errors
    page.close()


def flat(text: str) -> str:
    return text.replace("\xa0", " ").replace("\u202f", " ")


OPTIONS = {"cities": [{"key": "krasnodar", "title": "Краснодар"}, {"key": "moskva", "title": "Москва"}], "models": ["13"],
           "storages": [128], "ttl": [{"minutes": 0, "title": "Не удалять"}]}


def person(**extra):
    return {"id": 1, "name": "Т", "access": True, "closed_text": "", "paused": False, "ttl": 0, "quiet": None, "today": 0, "total": 0,
            "admin": False, "owner": False, "local": False, **extra}


def answering(answers, calls=None):
    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        if calls is not None:
            body = route.request.post_data
            calls.append((route.request.method, path, json.loads(body) if body else None, route.request.headers))
        body = {"week": 0} if path == "searches/preview" else answers.get(path, {})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    return api


def answers_of(me=None, searches=(), **extra):
    return {"me": me or person(), "options": OPTIONS, "searches": {"items": list(searches)}, "finds": {"items": []}, **extra}


def ago(**shift):
    return (datetime.now(timezone.utc) - timedelta(**shift)).isoformat()


def found(ident, title, price=None, old=None, at=None, url="https://www.avito.ru/x_1"):
    return {"id": ident, "title": title, "price": price, "old_price": old, "url": url, "at": at or ago(minutes=5)}


def test_finds_tab_lists_price_drops_and_time_in_the_browser(browser):
    items = [found("1", "iPhone 13 Pro 128 ГБ", 38500, at=ago(minutes=5, seconds=10)),
             found("2", "iPhone 14 Pro 256 ГБ", 52000, 57000, at=ago(hours=2, minutes=5)),
             found("3", "iPhone 12 64 ГБ", None, 20000, at=ago(days=1, hours=1)),
             found("4", "", 60000, 55000, at=ago(seconds=5))]
    page, errors = open_app(browser, "", api=answering(answers_of(person(today=4, total=247), finds={"items": items})))
    page.wait_for_selector(".find-item")
    assert page.inner_text("h1.screen-title") == "Находки" and "active" in page.get_attribute('[data-tab="finds"]', "class")
    cards = [flat(text).split("\n") for text in page.locator(".find-item").all_inner_texts()]
    assert cards == [["iPhone 13 Pro 128 ГБ", "38 500 ₽", "5 минут назад"],
                     ["iPhone 14 Pro 256 ГБ", "52 000 ₽", "цена была 57 000 ₽", "2 часа назад"],
                     ["iPhone 12 64 ГБ", "Цена не указана", "1 день назад"],
                     ["iPhone", "60 000 ₽", "только что"]]
    assert page.locator(".find-summary .stat strong").all_inner_texts() == ["4", "247"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not errors
    page.close()


def test_empty_finds_and_the_refresh_button_in_the_browser(browser):
    answers = answers_of()
    page, errors = open_app(browser, "", api=answering(answers))
    page.wait_for_selector("#app .empty:has-text('Пока ничего')")
    assert page.inner_text("#app .empty") == "Пока ничего не нашлось. Находки появятся здесь и придут в чат."
    assert page.locator(".find-item").count() == 0
    answers["finds"] = {"items": [found("1", "iPhone 13", 30000)]}
    page.click("#refresh-button")
    page.wait_for_selector(".find-item")
    assert page.locator(".find-item").count() == 1 and not errors
    page.close()


def test_finds_are_escaped_and_only_web_links_open_in_the_browser(browser):
    items = [found("1", '<img src=x onerror="window.hacked=1">"<b>x</b>', 1000, url="https://www.avito.ru/a_1"),
             found("2", "Плохая ссылка", 2000, url="javascript:window.hacked=2")]
    opening = "window.opened = []; window.open = (...args) => { window.opened.push(args); };"
    telegram = SIGNED_IN.replace("expand() {},", "expand() {}, openLink(url) { (window.links = window.links || []).push(url); },")
    page, errors = open_app(browser, "", telegram + opening, answering(answers_of(finds={"items": items})))
    page.wait_for_selector(".find-item")
    assert page.locator("#app img, #app b").count() == 0
    assert page.locator(".find-title").first.inner_text() == items[0]["title"]
    page.locator(".find-item").nth(0).click()
    page.locator(".find-item").nth(1).click()
    assert page.evaluate("window.links") == ["https://www.avito.ru/a_1"] and page.evaluate("window.opened") == []
    assert page.evaluate("window.hacked") is None and not errors
    page.close()


def test_local_browser_sends_x_local_and_survives_without_telegram(browser):
    calls = []
    chromium, base = browser
    page = chromium.new_page(viewport={"width": 390, "height": 900})
    page.add_init_script("try { sessionStorage.setItem('splash', '1'); } catch (_) {} "
                         "window.opened = []; window.open = (...args) => { window.opened.push(args); };")
    real = (WEB / "telegram-web-app.js").read_text(encoding="utf-8")
    page.route("**/telegram-web-app.js", lambda route: route.fulfill(content_type="application/javascript", body=real))
    search = {"id": 1, "name": "Первый", "active": True, "filters": {"cities": ["moskva"], "models": ["13"], "storages": [128]}}
    answers = answers_of(person(local=True), [search], finds={"items": [found("1", "iPhone 13", 30000)]}, blocked={"items": []})
    page.route("**/api/**", answering(answers, calls))
    asked, errors = [], []
    page.on("dialog", lambda box: (asked.append(box.message), box.accept()))
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.wait_for_selector(".find-item")
    assert page.url == base
    page.click(".find-item")
    assert page.evaluate("window.opened") == [["https://www.avito.ru/x_1", "_blank", "noopener"]]
    go(page, '[data-tab="searches"]')
    go(page, '[data-action="edit-search"]')
    go(page, '[data-action="delete-search"]')
    assert asked == ["Удалить этот поиск?"] and page.inner_text("#toast") == "Поиск удалён"
    go(page, '[data-tab="more"]')
    go(page, "label.switch:has(#quiet-toggle)")
    go(page, '[data-action="blocked"]')
    go(page, "#back-button")
    assert page.inner_text("h1.screen-title") == "Ещё"
    assert calls and all(headers.get("x-local") == "1" and "authorization" not in headers for *_, headers in calls)
    assert not errors
    page.close()


def test_telegram_sends_its_login_and_no_local_header(browser):
    calls = []
    page, errors = open_app(browser, "", api=answering(answers_of(), calls))
    page.wait_for_selector("#app .empty")
    assert calls and all(headers.get("authorization") == "tma signed" and "x-local" not in headers for *_, headers in calls)
    assert not errors
    page.close()


def test_unauthorized_person_is_asked_to_open_from_telegram(browser):
    def api(route):
        route.fulfill(status=401, content_type="application/json", body='{"error": "x"}')

    page, errors = open_app(browser, "", api=api)
    page.wait_for_selector("#app h1")
    assert page.inner_text("#app h1") == "Откройте приложение из Telegram" and page.locator("#tabbar").is_hidden()
    assert not errors
    page.close()


def test_closed_screen_shows_the_server_text(browser):
    me = person(access=False, closed_text="Бот <b>личный</b>")

    def api(route):
        allowed = route.request.url.endswith("/api/me")
        route.fulfill(status=200 if allowed else 403, content_type="application/json", body=json.dumps(me if allowed else {"error": "x"}))

    page, errors = open_app(browser, "", api=api)
    assert page.inner_text("#app h1") == "Доступ закрыт" and "Бот <b>личный</b>" in page.inner_text("#app")
    assert "Ваш ID: 1" in page.inner_text("#app") and page.locator("#tabbar").is_hidden() and page.locator("#app button").count() == 0
    assert not errors
    page.close()
    page, errors = open_app(browser, "demo=1&closed=1")
    assert page.inner_text("#app h1") == "Доступ закрыт" and not errors
    page.close()


def test_second_click_does_not_repeat_a_running_action(browser):
    calls = []
    slow = ("const real = window.fetch; window.fetch = async (url, options) => { if (String(url).includes('/api/pause')) "
            "await new Promise(done => setTimeout(done, 700)); return real(url, options); };")
    page, errors = open_app(browser, "", SIGNED_IN + slow, answering(answers_of(blocked={"items": []}), calls))
    go(page, '[data-tab="more"]')
    switch = page.locator("#pause-toggle")
    page.click("label.switch:has(#pause-toggle)")
    page.wait_for_timeout(100)
    assert switch.is_disabled() and switch.get_attribute("aria-busy") == "true"
    page.evaluate("() => { const box = document.getElementById('pause-toggle'); box.disabled = false; box.click(); }")
    page.wait_for_selector("#pause-toggle:not([aria-busy])", state="attached")
    assert [call[1] for call in calls].count("pause") == 1 and "Подождите" in page.inner_text("#toast")
    assert switch.is_checked() and page.evaluate("ParserApp.state.me.paused") is True
    assert not errors
    page.close()


def test_search_summary_uses_the_chat_words():
    app = read("app.js")
    summary = app.split("function searchParts(f) {", 1)[1].split("\n  }", 1)[0]
    assert "`${number(f.price_min)} – ${money(f.price_max)}`" in summary
    assert "t('выгода от {0}', money(f.profit_rub))" in summary and "t('выгода от {0}%', f.profit_pct)" in summary
    assert "t('без: {0}{1}', words.slice(0, 2).join(', '), words.length > 2 ? '…' : '')" in summary
    for word in ("АКБ от", "Face ID любой", "iCloud любой", "battery", "faceid_required", "icloud_required", "BATTERY_HINTS",
                 "syncBatteryUnknown"):
        assert word not in app, word
    assert "t('любая цена')" in summary
    assert "t('от {0}', money(f.price_min))" in summary and "t('до {0}', money(f.price_max))" in summary
    assert "function searchSummary(f) { return searchParts(f).join(' · '); }" in app
    assert "searchParts(f).forEach((part, index) => pills.push([capital(part), !index]));" in app


def names(page):
    return page.locator(".search-main h2").all_inner_texts()


def test_search_screen_lists_every_search_with_its_switch_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="searches"]')
    assert names(page) == ["Тринадцатый для перепродажи", "Айфоны 14 Pro", "Запасной поиск"]
    assert "не работает" not in page.inner_text("#app") and page.locator('[data-action="new-search"]').count() == 1
    main = page.locator(".search-main").first
    switch = main.locator('input[data-action="toggle-search"][data-id="1"]')
    assert switch.is_checked() and switch.get_attribute("aria-label") == "Присылать находки поиска «Тринадцатый для перепродажи»"
    pills = [flat(text) for text in main.locator(".search-pill").all_inner_texts()]
    assert pills == ["Краснодар, Москва", "iPhone 13, 13 Pro", "128 ГБ, 256 ГБ", "18 000 – 65 000 ₽", "Выгода от 15%", "Без: витрина, ремонт…"]
    assert main.locator(".search-pill.strong").all_inner_texts()[0] == "iPhone 13, 13 Pro"
    assert flat(main.locator(".search-state").inner_text()) == "Работает · присылаем свежие объявления"
    edit = main.locator('[data-action="edit-search"][data-id="1"]')
    assert edit.inner_text() == "Изменить" and edit.get_attribute("aria-label") == "Изменить поиск «Тринадцатый для перепродажи»"
    third = page.locator(".search-main").nth(2)
    assert flat(third.locator(".search-state").inner_text()) == "Выключен · включите, чтобы объявления приходили"
    assert third.locator(".status-dot.off").count() == 1 and "is-off" in third.get_attribute("class")
    go(page, '.search-main[data-search="3"] label.switch')
    assert "Работает" in page.inner_text('.search-main[data-search="3"] .search-state')
    for ident in (1, 2, 3):
        go(page, f'.search-main[data-search="{ident}"] label.switch')
    assert page.locator(".search-main.is-off").count() == 3 and "Поиск выключен — объявления не придут" in page.inner_text("#toast")
    go(page, '.search-main[data-search="1"] label.switch')
    go(page, '[data-tab="more"]')
    go(page, "label.switch:has(#pause-toggle)")
    go(page, '[data-tab="searches"]')
    assert flat(page.inner_text('.search-main[data-search="1"] .search-state')) == "На паузе · объявления не приходят"
    go(page, '.search-main[data-search="2"] [data-action="edit-search"]')
    assert page.inner_text("#app .screen-title") == "Изменить поиск" and page.input_value("#search-name") == "Айфоны 14 Pro"
    go(page, '[data-action="delete-search"]')
    assert names(page) == ["Тринадцатый для перепродажи", "Запасной поиск"] and page.inner_text("#toast") == "Поиск удалён"
    assert not errors
    page.close()


def test_empty_search_screen_invites_to_create_one_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user&searches=0")
    go(page, '[data-tab="searches"]')
    start = page.locator(".search-start")
    assert start.count() == 1 and page.locator(".search-main, .add-button").count() == 0
    assert start.locator("h2").inner_text() == "Создайте свой поиск" and start.locator(".search-mark svg").count() == 1
    assert "Выберите модель, память и цену" in start.inner_text() and start.locator(".search-mark").get_attribute("aria-hidden") == "true"
    assert start.locator('[data-action="new-search"]').inner_text() == "Создать поиск"
    go(page, '.search-start [data-action="new-search"]')
    assert page.inner_text("#app .screen-title") == "Новый поиск"
    assert page.locator('[data-chip-action="city"].selected').all_inner_texts() == TWO_CITIES
    page.fill("#search-name", "Первый")
    go(page, '[data-action="save-search"]')
    assert names(page) == ["Первый"] and page.locator(".search-start").count() == 0
    go(page, '[data-action="new-search"]')
    for city in ("krasnodar", "moskva"):
        go(page, f'[data-chip-action="city"][data-chip-value="{city}"]')
    go(page, '[data-action="save-search"]')
    assert page.inner_text("#toast") == "Выберите хотя бы один город"
    assert not errors
    page.close()


def test_search_screen_fits_phones_and_desktop_in_the_browser(browser):
    chromium, base = browser
    for width, height in ((360, 740), (390, 844), (420, 900), (1280, 800)):
        for query in ("demo=1", "demo=1&role=user&searches=0"):
            page = chromium.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
            page.add_init_script("try { sessionStorage.setItem('splash', '1'); } catch (_) {}")
            page.route("https://telegram.org/**", lambda route: route.abort())
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{base}?{query}")
            page.wait_for_selector("#app .find-item")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (width, query)
            page.click('[data-tab="searches"]')
            page.wait_for_selector("#app .search-main, #app .search-start")
            page.wait_for_timeout(200)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (width, query)
            for box in page.locator(".search-pill, .search-main, .search-start, .add-button").all():
                place = box.bounding_box()
                assert place["x"] >= 0 and place["x"] + place["width"] <= width, (width, query)
            assert not errors
            page.close()


def test_search_editor_profit_unit_and_preview_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="searches"]')
    go(page, '[data-action="edit-search"][data-id="1"]')
    profit = page.locator("#profit-value")
    assert profit.input_value() == "15" and profit.get_attribute("max") == "90" and "10" in profit.get_attribute("placeholder")
    go(page, '[data-profit-mode="rub"]')
    assert profit.input_value() == "" and "3000" in profit.get_attribute("placeholder") and profit.get_attribute("max") is None
    assert page.evaluate("document.activeElement.id") == "profit-value"
    profit.fill("5000")
    go(page, '[data-profit-mode="pct"]')
    assert profit.input_value() == "" and profit.get_attribute("max") == "90" and "10" in profit.get_attribute("placeholder")
    go(page, '[data-profit-mode="pct"]')
    profit.fill("20")
    go(page, '[data-profit-mode="pct"]')
    assert profit.input_value() == "20"
    page.wait_for_function("document.getElementById('search-preview').textContent.includes('18 объявлений')")
    preview = page.inner_text("#search-preview")
    assert preview.startswith("За неделю на Авито: 18 объявлений под модели, память, цену и города.") and "Выгоду и состояние" in preview
    go(page, '[data-chip-action="model"][data-chip-value="15"]')
    page.wait_for_function("document.getElementById('search-preview').textContent.includes('27 объявлений')")
    go(page, '[data-chip-all="model"]')
    page.wait_for_function("document.getElementById('search-preview').textContent.includes('120 объявлений')")
    assert page.locator("#battery-min, #battery-unknown, #faceid-required, #icloud-required").count() == 0
    assert not errors
    page.close()


MORE_IDS = ("esim-only-ok", "compare-market", "mark-suspicious", "skip-suspicious", "send-photos", "send-description", "show-seller")


def test_more_settings_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user&searches=0")
    go(page, '[data-tab="searches"]')
    go(page, '[data-action="new-search"]')
    more = page.locator("details#extra-settings")
    assert more.count() == 1 and more.get_attribute("open") is None and more.locator("summary").inner_text() == "Ещё настройки"
    assert page.locator("details.more-settings").first.locator("summary").inner_text() == "Дополнительно"
    assert page.locator("details.more-settings:not(#extra-settings) #profit-value").count() == 1
    go(page, "#extra-settings summary")
    words = page.locator("#exclude-words")
    assert words.get_attribute("placeholder") == "например: витрина, ремонт, копия" and words.get_attribute("aria-label") == "Слова-исключения"
    body = page.inner_text("#extra-settings")
    for phrase in ("Если слово есть в названии или описании, объявление не придёт. Через запятую.",
                   "Присылать iPhone только с eSIM", "Если про SIM ничего не сказано — объявление придёт.",
                   "Сравнивать с рыночной ценой", "📊 На 12% ниже средней цены рынка (82 000 ₽)", "Помечать подозрительно дешёвые",
                   "⚠️ Подозрительно дёшево", "Не присылать подозрительно дешёвые", "Такие объявления не придут совсем.",
                   "Присылать фото", "Присылать описание", "Показывать продавца", "📉 Старые объявления со сниженной ценой", "Проверка раз в 15 минут", "не больше 5 минут",
                   "«цена снижена с … до …»", "Сколько объявлений смотреть", "Обычно хватает 250.", "Только снижения",
                   "только подешевевшие"):
        assert phrase in body, phrase
    assert [page.is_checked(f"#{name}") for name in MORE_IDS] == [True, True, True, False, True, True, True]
    assert not page.is_checked("#price-drops") and page.is_disabled("#drops-only") and not page.is_checked("#drops-only")
    assert page.locator("[data-drop-depth]:disabled").count() == 4 and page.locator(".drop-depth.muted").count() == 1
    assert page.locator("#drop-depth [data-drop-depth].selected").inner_text() == "250"
    assert page.locator(".switch-row.muted #drops-only").count() == 1
    assert all(page.locator(f"#{name}").get_attribute("aria-label") for name in (*MORE_IDS, "price-drops", "drops-only"))
    go(page, 'label.switch:has(#price-drops)')
    assert not page.is_disabled("#drops-only") and page.locator("[data-drop-depth]:disabled").count() == 0
    assert page.locator(".drop-depth.muted").count() == 0 and page.locator(".switch-row.muted").count() == 0
    go(page, '[data-drop-depth="500"]')
    assert page.locator("#drop-depth .selected").inner_text() == "500"
    go(page, 'label.switch:has(#drops-only)')
    go(page, 'label.switch:has(#price-drops)')
    assert not page.is_checked("#drops-only") and page.is_disabled("#drops-only")
    go(page, 'label.switch:has(#price-drops)')
    go(page, 'label.switch:has(#drops-only)')
    go(page, 'label.switch:has(#esim-only-ok)')
    go(page, 'label.switch:has(#skip-suspicious)')
    go(page, 'label.switch:has(#send-photos)')
    words.fill("Витрина, ремонт, витрина, Копия")
    page.fill("#search-name", "Новый")
    go(page, '[data-action="save-search"]')
    assert page.inner_text("#toast") == "Поиск сохранён"
    saved = page.evaluate("ParserApp.state.searches.find(item => item.name === 'Новый').filters")
    assert saved["exclude_words"] == ["витрина", "ремонт", "копия"] and saved["drop_depth"] == 500 and saved["drops_only"] is True
    assert (saved["esim_only_ok"], saved["skip_suspicious"], saved["send_photos"], saved["price_drops"]) == (False, True, False, True)
    assert all(key in saved for key in ("compare_market", "mark_suspicious", "send_description", "show_seller"))
    assert "profitMode" not in saved
    assert names(page) == ["Новый"]
    pills = [flat(text) for text in page.locator(".search-main .search-pill").all_inner_texts()]
    assert pills[0] == "Краснодар, Москва" and pills[-6:] == ["Без: витрина, ремонт…", "Без только-eSIM", "Без подозрительных", "Без фото", "Снижения цены", "Только снижения"]
    go(page, '.search-main [data-action="edit-search"]')
    assert page.locator("details#extra-settings").get_attribute("open") is not None
    assert page.input_value("#exclude-words") == "витрина, ремонт, копия" and page.is_checked("#drops-only")
    assert page.locator("#drop-depth .selected").inner_text() == "500"
    assert not errors
    page.close()


def pick_ttl(page, title):
    go(page, "#ttl-select + .pick .pick-head")
    go(page, f'#ttl-select + .pick .pick-item:text-is("{title}")')


def test_clean_chat_says_how_to_turn_auto_delete_on_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="more"]')
    hint = page.locator("#ttl-hint")
    options = page.eval_on_selector_all("#ttl-select option", "items => items.map(item => item.textContent)")
    assert options[0] == "Не удалять" and page.input_value("#ttl-select") == "0"
    assert hint.is_visible() and hint.inner_text() == "Сейчас посты не удаляются. Чтобы включить, выберите срок."
    pick_ttl(page, "1 час")
    assert not hint.is_visible() and page.inner_text("#toast") == "Настройка сохранена"
    assert page.evaluate("ParserApp.state.me.ttl") == 60
    go(page, '[data-tab="searches"]')
    go(page, '[data-tab="more"]')
    assert page.input_value("#ttl-select") == "60" and not page.locator("#ttl-hint").is_visible()
    pick_ttl(page, "Не удалять")
    assert page.locator("#ttl-hint").is_visible() and page.evaluate("ParserApp.state.me.ttl") == 0
    assert not errors
    page.close()


def test_bad_search_fields_are_refused_before_sending_in_the_browser(browser):
    filters = {"cities": ["krasnodar"], "models": ["13"], "storages": [128], "price_min": None, "price_max": None, "profit_pct": None,
               "profit_rub": None, "exclude_words": []}
    items = [{"id": 1, "name": "Первый", "active": True, "filters": filters}]
    calls = []
    page, errors = open_app(browser, "", api=answering(answers_of(searches=items), calls))
    go(page, '[data-tab="searches"]')
    go(page, '[data-action="edit-search"][data-id="1"]')
    page.wait_for_function("document.getElementById('search-preview').textContent.includes('таких не было')")
    assert page.inner_text("#search-preview") == "За неделю таких не было — попробуйте шире цену или больше моделей."
    go(page, ".more-settings summary")
    for fields, focus, words in (({"#price-min": "70000", "#price-max": "20000"}, "price-max", "Цена до меньше цены от"),
                                 ({"#price-min": "25000.5"}, "price-min", "Цена от: введите целое число"),
                                 ({"#price-max": "20000000"}, "price-max", "Цена до: не больше 10 000 000 ₽"),
                                 ({"#profit-value": "95"}, "profit-value", "Выгода: целый процент от 1 до 90"),
                                 ({"#profit-value": "15.5"}, "profit-value", "Выгода: целый процент от 1 до 90"),
                                 ({"#exclude-words": "ремонт, я"}, "exclude-words", "Слово-исключение: от 2 до 30 символов"),
                                 ({"#exclude-words": "ремонт, " + "x" * 31}, "exclude-words", "Слово-исключение: от 2 до 30 символов"),
                                 ({"#exclude-words": ", ".join(f"слово{i}" for i in range(21))}, "exclude-words",
                                  "Слов-исключений не больше 20")):
        page.evaluate("document.getElementById('extra-settings').open = true")
        for selector in ("#price-min", "#price-max", "#profit-value", "#exclude-words"):
            page.fill(selector, fields.get(selector, ""))
        page.evaluate("document.getElementById('extra-settings').open = false")
        go(page, '[data-action="save-search"]')
        assert flat(page.inner_text("#toast")) == words and page.evaluate("document.activeElement.id") == focus, words
    page.evaluate("document.getElementById('extra-settings').open = true")
    for selector in ("#price-min", "#price-max", "#profit-value", "#exclude-words"):
        page.fill(selector, "")
    page.locator("#price-min").press_sequentially("1e")
    assert page.evaluate("document.getElementById('price-min').validity.badInput")
    go(page, '[data-action="save-search"]')
    assert page.inner_text("#toast") == "Цена от: введите целое число"
    assert not [call for call in calls if call[0] == "PUT"]
    page.fill("#price-min", "")
    page.fill("#price-max", "60000")
    go(page, '[data-action="save-search"]')
    assert ("PUT", "searches/1") in [call[:2] for call in calls]
    assert not errors
    page.close()


def test_overview_points_to_captcha_and_login_in_the_app():
    app, ops = read("app.js"), read("admin-ops.js")
    assert "/browser в чате" not in app and "actionButton(t('Войти в Авито'), 'admin-go-ops'" in app
    assert "actionButton(t('Решить капчу'), 'admin-go-ops'" in app and "if (action === 'admin-go-ops') return openSection('ops');" in app
    assert "badge: overview => overview.search && overview.search.captcha ? t('Ждёт капчу') : ''" in ops


def test_pause_card_names_the_browser_login():
    ops = read("admin-ops.js")
    assert "t('Поиск на паузе: вход в Авито через браузер до {0}.', clock(d.browser_until))" in ops
    assert "d.browser_until ? t('вход в Авито') : d.paused ? t('на паузе') : t('работает')" in ops
    assert "P.actionButton(t('Я вошёл — запустить поиск'), 'ops-resume', 'data-done=\"1\"', 'button block')" in ops


def overview_of(owner=False, **search):
    return {"search": {"paused": False, "browser": False, "captcha": False, "last_check_sec": 40, "posts_hour": 1, "posts_day": 5,
                       "blocks_hour": 0, "account": True, **search}, "owner": owner,
            "autodelete": {"hours": 0, "choices": [{"hours": 0, "title": "Выкл"}, {"hours": 1, "title": "1 ч"}]}}


def admin_app(browser, answers, owner=False, dialog=None):
    calls = []
    known = answers_of(person(admin=True, owner=owner), **answers)

    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        calls.append((route.request.method, path))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(known.get(path, {})))

    page, errors = open_app(browser, "", api=api, dialog=dialog)
    return page, errors, calls


def test_overview_shows_the_captcha_in_the_browser(browser):
    status = {"status": "<b>Статус</b>", "speed": "", "paused": False, "browser_until": None, "captcha_wait": True,
              "remote": True, "live": None, "uid": 1, "owner": False, "debug": "", "at": "2026-11-08T12:00:00"}
    page, errors, calls = admin_app(browser, {"admin/overview": overview_of(True, captcha=True), "admin/ops/status": {**status, "owner": True}}, owner=True)
    go(page, '[data-tab="admin"]')
    page.wait_for_selector(".status-main")
    assert page.inner_text(".status-main").strip() == "Ждёт капчу" and "off" in page.get_attribute(".status-dot", "class")
    assert page.inner_text('[data-admin-section="ops"] .tile-badge') == "Ждёт капчу"
    assert page.inner_text('[data-action="admin-go-ops"]') == "Решить капчу"
    go(page, '[data-action="admin-go-ops"]')
    assert ("GET", "admin/ops/status") in calls and page.inner_text("h1.screen-title") == "Состояние и отладка"
    assert page.locator('[data-action="ops-captcha-show"]').count() == 1
    assert not errors
    page.close()
    for owner, wording, button in ((True, "нет — войдите через браузер бота", 1), (False, "нет — сообщите владельцу", 0)):
        page, errors, _ = admin_app(browser, {"admin/overview": overview_of(owner, account=False)}, owner=owner)
        go(page, '[data-tab="admin"]')
        page.wait_for_selector(".status-main")
        assert f"Вход в Авито: {wording}" in page.inner_text("#app") and page.inner_text(".status-main").strip() == "Поиск работает"
        assert page.locator('[data-action="admin-go-ops"]:has-text("Войти в Авито")').count() == button
        assert page.locator('[data-admin-section="ops"] .tile-badge').count() == 0
        assert not errors
        page.close()


def test_overview_and_ip_card_show_login_of_each_lane(browser):
    status = {"status": "<b>Статус</b>", "speed": "", "paused": False, "browser_until": None, "captcha_wait": False,
              "remote": True, "live": None, "uid": 1, "owner": True, "debug": "", "at": "2026-11-16T21:00:00"}
    lanes = [{"n": 1, "ip": "RU Beeline 1.1.1.1", "proxy": "http://p1", "account": True},
             {"n": 2, "ip": "RU Beeline 2.2.2.2", "proxy": "http://p2", "account": None}]
    answers = {"admin/overview": overview_of(True, accounts=[{"n": 1, "account": True}, {"n": 2, "account": False}]),
               "admin/ops/status": status, "admin/ops/ip": {**lanes[0], "lanes": lanes}}
    page, errors, calls = admin_app(browser, answers, owner=True)
    go(page, '[data-tab="admin"]')
    page.wait_for_selector(".status-main")
    assert "Вход в Авито: линия 1 — есть · линия 2 — нет. Войти: линия 2 — /browser2 в чате с ботом" in page.inner_text("#app")
    assert page.locator('[data-action="admin-go-ops"]:has-text("Войти в Авито")').count() == 0
    go(page, '[data-admin-section="ops"]')
    go(page, '[data-action="ops-ip"]')
    page.wait_for_selector("text=Линия 2: вход в аккаунт")
    body = page.inner_text("#app")
    assert "Линия 1: Авито видит" in body and "RU Beeline 2.2.2.2" in body and "не определён" in body
    assert not errors
    page.close()


def test_starting_search_during_browser_login_asks_first(browser):
    asked, accept = [], []

    def dialog(box):
        asked.append(box.message)
        if accept:
            box.accept()
        else:
            box.dismiss()

    login = {"status": "<b>Статус</b>", "speed": "", "paused": True, "browser_until": "2030-01-01T12:00:00",
             "captcha_wait": False, "remote": True, "live": None, "uid": 1, "owner": True, "debug": "", "at": "2030-01-01T11:50:00"}
    page, errors, calls = admin_app(browser, {"admin/overview": overview_of(True, paused=True, browser=True), "admin/pause": overview_of(True),
                                              "admin/ops/status": login}, owner=True, dialog=dialog)
    go(page, '[data-tab="admin"]')
    page.wait_for_selector('[data-action="admin-pause"]')
    go(page, '[data-action="admin-pause"]')
    assert len(asked) == 1 and "вход в Авито" in asked[0] and ("POST", "admin/pause") not in calls
    accept.append(True)
    go(page, '[data-action="admin-pause"]')
    page.wait_for_selector('[data-action="admin-pause"]:has-text("Пауза")')
    assert len(asked) == 2 and calls.count(("POST", "admin/pause")) == 1
    accept.clear()
    go(page, '[data-admin-section="ops"]')
    page.wait_for_selector('[data-action="ops-resume"][data-done]')
    text = page.inner_text("#app")
    assert "вход в Авито через браузер до" in text
    go(page, '[data-action="ops-resume"]:not([data-done])')
    assert len(asked) == 3 and "вход в Авито" in asked[2] and calls.count(("POST", "admin/pause")) == 1
    reads = calls.count(("GET", "admin/ops/status"))
    go(page, '[data-action="ops-resume"][data-done]')
    assert len(asked) == 3 and calls.count(("POST", "admin/pause")) == 2
    assert calls.count(("GET", "admin/ops/status")) == reads + 1
    assert not errors
    page.close()


def test_ops_pause_uses_the_admin_route_and_rereads_the_status_in_the_browser(browser):
    status = {"status": "<b>Статус</b>", "speed": "", "paused": False, "browser_until": None, "captcha_wait": False, "remote": True,
              "live": None, "uid": 1, "owner": True, "debug": "", "at": "2026-11-14T12:00:00"}
    answers = answers_of(person(admin=True, owner=True), **{"admin/overview": overview_of(True), "admin/ops/status": status,
                         "admin/pause": overview_of(True, paused=True)})
    posts, asked = [], []

    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        if route.request.method == "POST":
            body = json.loads(route.request.post_data)
            posts.append((path, body))
            answers["admin/ops/status"] = {**status, "paused": body["paused"]}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answers.get(path, {})))

    page, errors = open_app(browser, "", api=api, dialog=lambda box: (asked.append(box.message), box.accept()))
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="ops"]')
    page.wait_for_selector('[data-action="ops-pause"]')
    body = page.inner_text("#app")
    assert "технических работ" not in body and "Всем пользователям" not in body
    go(page, '[data-action="ops-pause"]')
    page.wait_for_selector('[data-action="ops-resume"]')
    go(page, '[data-action="ops-resume"]')
    page.wait_for_selector('[data-action="ops-pause"]')
    assert posts == [("admin/pause", {"paused": True}), ("admin/pause", {"paused": False})] and len(asked) == 1
    assert not errors
    page.close()


def test_ops_pill_follows_the_server_health_and_errors_note_coverage():
    ops = read("admin-ops.js")
    assert "(d.health && HEALTH[d.health.key])" in ops and "Пауза после блока" in ops and "Нет проверок" in ops
    assert "В логе есть записи только с" in ops and "r.partial" in ops and "от владельца" not in ops


def test_ops_section_in_the_browser_shows_health_and_log_coverage(browser):
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="ops"]')
    page.wait_for_selector('[data-action="ops-errors"]')
    body = page.inner_text("#app")
    assert "Ждёт капчу" in body and "у админов в личке" in body and "Краснодар" in body and "от владельца" not in body
    go(page, '[data-action="ops-errors"][data-minutes="1440"]')
    page.wait_for_selector("text=В логе есть записи только с")
    go(page, '[data-action="ops-errors"][data-minutes="60"]')
    assert "В логе есть записи только с" not in page.inner_text("#app")
    assert not errors
    page.close()


def test_admin_without_owner_rights_has_no_sections(browser):
    page, errors = open_app(browser, "demo=1&role=admin")
    go(page, '[data-tab="admin"]')
    assert page.locator(".status-card").count() == 1 and page.locator(".autodelete-card").count() == 1
    assert page.locator("[data-admin-section]").count() == 0 and "Разделы" not in page.inner_text("#app")
    go(page, '[data-action="admin-pause"]')
    assert page.inner_text(".status-main").strip() == "Поиск на паузе"
    assert not errors
    page.close()
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    assert page.eval_on_selector_all("[data-admin-section]", "items => items.map(item => item.dataset.adminSection)") == ["ops", "search"]
    assert not errors
    page.close()


AUTODELETE = '[data-action="admin-autodelete"]'


def test_every_admin_sets_service_autodelete_on_the_admin_screen(browser):
    for role in ("", "&role=admin"):
        page, errors = open_app(browser, f"demo=1{role}")
        go(page, '[data-tab="admin"]')
        card = page.locator(".autodelete-card")
        assert card.count() == 1, role
        text = card.inner_text()
        assert "Автоудаление служебных сообщений" in text and "Технические уведомления в вашем чате с ботом" in text
        assert page.eval_on_selector_all(AUTODELETE, "items => items.map(item => item.textContent)") == ["Выкл", "1 ч", "6 ч", "24 ч"]
        assert page.inner_text(f"{AUTODELETE}.selected") == "Выкл" and page.locator(f"{AUTODELETE}.selected").count() == 1
        assert not errors, role
        page.close()
    page, errors = open_app(browser, "demo=1&role=admin")
    go(page, '[data-tab="admin"]')
    go(page, f'{AUTODELETE}[data-hours="6"]')
    assert page.inner_text(f"{AUTODELETE}.selected") == "6 ч" and page.get_attribute(f'{AUTODELETE}[data-hours="6"]', "aria-pressed") == "true"
    assert "Служебные сообщения удалятся через 6 ч" in page.inner_text("#toast")
    assert page.evaluate("ParserApp.request('/api/admin/autodelete').then(data => data.hours)") == 6
    bad = "ParserApp.request('/api/admin/autodelete', { method: 'POST', body: JSON.stringify({ hours: 5 }) }).then(() => 'ok', error => error.message)"
    assert page.evaluate(bad) == "Проверьте срок"
    go(page, f'{AUTODELETE}[data-hours="0"]')
    assert page.inner_text(f"{AUTODELETE}.selected") == "Выкл" and "выключено" in page.inner_text("#toast")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not errors
    page.close()


def open_on_host(browser, host, query, hash_="", signed=True):
    chromium, _ = browser
    page = chromium.new_page(viewport={"width": 390, "height": 900})
    page.add_init_script("try { sessionStorage.setItem('splash', '1'); } catch (_) {}" + (SIGNED_IN if signed else ""))

    def serve(route):
        file = WEB / (route.request.url.split(host, 1)[1].split("?")[0].lstrip("/") or "index.html")
        if file.name == "telegram-web-app.js":
            route.fulfill(content_type="application/javascript", body="")
        elif file.is_file():
            route.fulfill(path=str(file))
        else:
            route.fulfill(status=401, content_type="application/json", body='{"error":"x"}')

    page.route(f"https://{host}/**", serve)
    page.route("https://telegram.org/**", lambda route: route.abort())
    page.goto(f"https://{host}/?{query}{hash_}")
    page.wait_for_function("window.ParserApp")
    return page


@pytest.mark.parametrize("host,demo", [("example.com", False), ("site.example", False), ("app.test", True), ("x.localhost", True)])
def test_demo_mode_opens_only_on_development_hosts(browser, host, demo):
    page = open_on_host(browser, host, "v=1&demo=1&role=owner")
    page.wait_for_timeout(300)
    assert page.evaluate("ParserApp.demo") is demo
    assert (page.evaluate("ParserApp.state.demoData") is not None) is demo
    page.close()


def test_telegram_login_hash_is_removed_from_the_address(browser):
    page = open_on_host(browser, "example.com", "v=app", "#tgWebAppData=user%3D1&tgWebAppPlatform=android")
    page.wait_for_timeout(300)
    assert page.evaluate("location.hash") == "" and page.evaluate("location.search") == "?v=app"
    page.close()


@pytest.mark.parametrize("owner", [True, False])
def test_owner_switches_the_language_in_the_app(browser, owner):
    calls = []
    page, errors = open_app(browser, "", api=answering(answers_of(person(admin=True, owner=owner)), calls))
    go(page, '[data-tab="more"]')
    assert page.locator("[data-language]").count() == (2 if owner else 0)
    if owner:
        go(page, '[data-language="ru"]')
        assert not [call for call in calls if call[1] == "admin/language"]
        with page.expect_navigation():
            page.click('[data-language="en"]')
        assert [call[:3] for call in calls if call[1] == "admin/language"] == [("POST", "admin/language", {"language": "en"})]
    assert not errors
    page.close()


def test_whole_app_in_english(browser):
    from bot import i18n, webapp
    before, i18n.current = i18n.current, "en"
    try:
        html = webapp.render_index("1")
    finally:
        i18n.current = before
    chromium, base = browser
    page = chromium.new_page(viewport={"width": 390, "height": 900})
    page.set_default_timeout(5000)
    page.add_init_script("try { sessionStorage.setItem('splash', '1'); } catch (_) {}")
    page.route("**/index.html*", lambda route: route.fulfill(status=200, content_type="text/html", body=html))
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{base}?demo=1&role=owner")
    page.wait_for_selector("#app > *")
    seen = {}

    def look(name):
        page.wait_for_timeout(150)
        seen[name] = page.evaluate("""() => { const box = document.body.cloneNode(true); box.querySelectorAll('script').forEach(x => x.remove());
            const marks = [...box.querySelectorAll('[placeholder],[aria-label],[title]')].flatMap(x => ['placeholder', 'aria-label', 'title'].map(k => x.getAttribute(k) || ''));
            return box.textContent + ' ' + marks.join(' '); }""")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
    for tab in ("finds", "searches", "market", "more"):
        page.click(f'[data-tab="{tab}"]')
        look(tab)
    page.click('[data-language="ru"]:not(.selected)', trial=True)
    page.click('[data-tab="searches"]')
    page.click('[data-action="new-search"]')
    look("editor")
    page.click("#back-button")
    page.click('[data-tab="admin"]')
    look("admin")
    sections = page.evaluate("ParserAdminSections.map(section => section.key)")
    for key in sections:
        page.click(f'[data-admin-section="{key}"]')
        page.wait_for_timeout(300)
        look(key)
        page.click("#back-button")
    allowed = re.compile("Язык / Language|Русский|витрина, ремонт, копия")
    left = {name: re.findall("[^<>\\n]{0,30}[а-яёА-ЯЁ]+[^<>\\n]{0,40}", allowed.sub("", text)) for name, text in seen.items()}
    assert {name: found for name, found in left.items() if found} == {} and not errors
    page.close()
