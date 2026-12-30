import functools
import http.server
import json
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "webapp"
BOT = Path(__file__).resolve().parent.parent / "bot"
EMOJI = re.compile("✅|🟢|🔴|⛔")


def read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def tag(text: str, marker: str) -> str:
    return re.search(rf"<input[^>]*{re.escape(marker)}[^>]*>", text).group(0)


def css_rule(css: str, selector: str) -> str:
    return re.search(re.escape(selector) + r" \{([^}]*)\}", css).group(1)


def test_closed_screen_uses_the_server_flag_and_invitation_wording():
    app = read("app.js")
    assert "startsWith('⛔')" not in app and "const blocked = !!state.me.blocked;" in app
    assert "только для тестеров" not in app and "работает по приглашению" in app


def test_app_texts_use_neutral_marks():
    app = read("app.js")
    assert not EMOJI.search("\n".join(line for line in app.splitlines() if "MARKS" not in line))
    assert "toastBox.textContent = neutral(message);" in app and "return e(neutral(child.textContent));" in app
    for name in ("admin-access.js", "admin-support.js"):
        assert not EMOJI.search(read(name)), name
    assert "${P.e(P.neutral(data.check.lines.join('\\n')))}" in read("admin-search.js")
    assert not EMOJI.search((BOT / "admin_access.py").read_text(encoding="utf-8"))


def test_same_action_same_words():
    app, access, support, search = read("app.js"), read("admin-access.js"), read("admin-support.js"), read("admin-search.js")
    scripts = "".join(path.read_text(encoding="utf-8") for path in WEB.glob("*.js"))
    assert "Выгрузка в Excel" not in scripts and "actionButton('Выгрузить в Excel', 'admin-export'" in app
    assert "P.actionButton('Снять админку', 'access-admin-remove'" in access
    assert "P.actionButton('Закрыть доступ', 'access-tester-remove'" in access and "'Убрать'" not in access
    assert "P.actionButton('Закрыть обращение', 'ticket-close'" in support and "Люди пишут во вкладке «Поддержка»" in support
    assert ">Разблокировать продавца</button>" in app and "P.actionButton('Разблокировать продавца', 'search-unblock'" in search
    assert "Через сколько удалять объявления в чате" in app and "Через сколько удалять объявления в чате" in access
    assert "объявления в личке" not in access and "объявления из чата" not in app
    assert "скоро откроется" not in scripts and app.count("Оплата скоро появится") >= 3


def test_promo_cards_have_their_own_titles():
    app = read("app.js")
    assert '<label for="promo-code">Промокод на скидку</label>' in app and "<h2>Промокод на дни подписки</h2>" in app
    assert "<h2>Промокод</h2>" not in app and "promoRedeemCard()" not in app
    assert "${payable ? '. Промокод на скидку вводится при оплате' : ''}" in app
    assert app.count("promoRedeemCard(false)") == 3 and app.count("promoRedeemCard(true)") == 1


def test_soon_and_referral_texts_promise_only_what_happens():
    app, bot = read("app.js"), (BOT / "userbot.py").read_text(encoding="utf-8")
    assert "продолжает работать" not in app and "продолжает работать" not in bot
    assert "оплатит подписку от недели без промокода" in app and "Друг оформит подписку от недели" not in app
    assert "Осталось дней" not in app and app.count("statusCardHtml(") == 3


def test_subscription_puts_plans_right_after_the_status():
    layout = '<div class="col">${statusCard}${plansCard}</div><div class="col">${promoRedeemCard(true)}${referralCard}</div>'
    assert layout in read("app.js")


def test_payment_card_comes_before_prices():
    sales = read("app.js").split("function adminSalesHtml", 1)[1].split("async function adminAction", 1)[0]
    assert sales.count("paymentCard(") == 1
    assert sales.index("${paymentCard(data.payment)}") < sales.index("<h2>Цены, ₽</h2>") < sales.index("<h2>Промокоды</h2>")


def test_user_actions_are_guarded_against_double_clicks():
    app = read("app.js")
    guarded = set(re.search(r"const GUARDED = \[([^\]]+)\]", app).group(1).replace("'", "").replace(" ", "").split(","))
    assert guarded >= {"invoice", "trial", "promo", "sell-stock", "unsell-stock", "toggle-pause", "toggle-search", "repair-add",
                       "repair-delete", "delete-search", "delete-stock", "save-search", "save-stock", "support-close", "unblock"}
    assert "if (GUARDED.includes(action)) return guarded(" in app
    assert "guarded(form.querySelector('[type=\"submit\"]'), 'promo-redeem'" in app


def test_buttons_and_pills_differ_by_shape():
    css = read("app.css")
    assert "dashed" in css_rule(css, ".button.red") and "border-width: 1px" in css_rule(css, ".button.secondary")
    assert "opacity" in css_rule(css, ".button:disabled, .link-button:disabled")
    shapes = {}
    for name in ("open", "answered", "closed", "blocked"):
        rule = css_rule(css, f".pill.state-{name}")
        shapes[name] = (re.search(r"border: [\d.]+px (\w+)", rule).group(1), "background: transparent" in rule, "border-radius" in rule)
    assert len(set(shapes.values())) == 4
    app, support = read("app.js"), read("admin-support.js")
    pills = "{ open: 'pill state-open', answered: 'pill state-answered', closed: 'pill state-closed' }"
    assert pills in app and pills in support and "blocked: 'pill state-blocked'" in app


def test_switches_and_placeholder_only_inputs_have_labels():
    app, ops = read("app.js"), read("admin-ops.js")
    for marker in ('id="quiet-toggle"', 'data-action="toggle-search"', 'id="admin-sales-open"', 'id="promo-redeem"', 'id="admin-q"',
                   'id="admin-f-promo"', 'id="repair-amount"', 'id="repair-comment"', "data-price-plan="):
        assert "aria-label=" in tag(app, marker), marker
    search = tag(app, 'data-action="toggle-search"')
    assert "Присылать находки поиска" in search and "включён" not in search
    assert "aria-label=" in tag(ops, 'id="ops-captcha-text"')


def test_support_photo_input_is_reachable_by_keyboard():
    app = read("app.js")
    assert '<label for="support-photo">Фото' in app and 'for="support-photo-pick"' not in app
    photo = tag(app, 'id="support-photo"')
    assert "visually-hidden" in photo and " hidden" not in photo
    assert "clip-path" in css_rule(read("app.css"), ".visually-hidden")


def test_one_plural_helper_for_counts():
    app = read("app.js")
    assert app.count("const plural = ") == 1
    for usage in ("${plural(me.sub.days_left || 0, DAYS)} подписки", "+${e(me.referral.days)} ${plural(me.referral.days, DAYS)}",
                  "`+${days} ${plural(days, DAYS)}`"):
        assert usage in app, usage
    assert "дней подписки</span>" not in app and "поисков</small>" not in app


def test_person_card_wording_limit_and_delete_confirmation():
    app = read("app.js")
    assert "'+ дни'" not in app and "actionButton('Свои дни', 'admin-act'" in app
    assert "<h2>${owner ? 'Платная подписка' : 'Подписка'}</h2>" in app and "<h2>Бесплатный доступ</h2>" in app
    assert "days > p.grant_left ? ' disabled' : ''" in app and "дн. (лимит: 30 дней на человека за 30 дней)" in app
    assert "Лимит 30 дней на человека исчерпан до ${date(p.grant_frees)}" in app
    assert "'<div class=\"tiny\">Сначала снимите блок — потом можно выдать подписку</div>'" in app
    forget = app.split("if (action === 'admin-forget')", 1)[1].split("if (action === 'admin-forget-request')", 1)[0]
    assert "askNumber(" not in forget and "typed" not in forget and forget.count("confirmBox(") == 1
    assert "!isOwner() || p.admin" in forget and forget.index("confirmBox(") < forget.index("/forget`")
    ask = app.split("if (action === 'admin-forget-request')", 1)[1].split("if (action === 'admin-act')", 1)[0]
    assert "isOwner() || p.admin" in ask and ask.index("confirmBox(") < ask.index("/forget-request`")
    assert "actionButton('Попросить владельцев удалить данные', 'admin-forget-request'" in app and "isFinance() && !p.admin" not in app


def test_admin_promo_form_is_labelled_and_readable():
    app = read("app.js")
    for field, title in (("promo-code-new", "Код"), ("promo-uses", "Сколько человек"), ("promo-days", "Действует, дней")):
        assert f'<label for="{field}">{title}</label>' in app
    assert "<label for=\"promo-percent\">${state.promoKind === 'days' ? 'Дней подписки' : 'Скидка, %'}</label>" in app
    assert "дн. подписки" in app and "использован ${e(item.uses)} из ${e(item.max_uses)} раз" in app and "'∞'" not in app


def test_market_fork_shows_the_average_and_honest_dates():
    app, css = read("app.js"), read("app.css")
    assert "<small>ср. ${money(item.avg)}</small>" in app and '<i class="scale-mid" style="left:${pos(item.avg).toFixed(2)}%">' in app
    mid = css_rule(css, ".scale-mid")
    assert "width: 2px" in mid and "#fff" in mid and not re.search(r"red|green|--(green|red|blue|purple)", mid)
    assert "средней цены рынка («ср.»)" in app
    assert "обновлено ${e(date(market.updated))}" in app and "<em>от ${e(date(item.updated))}</em>" in app
    assert "${market.stale ? 'Свежей оценки Авито за двое суток нет — показываем последнюю за неделю. ' : ''}" in app


def test_other_city_card_says_whose_price_it_shows():
    app = read("app.js")
    assert "item.ref.city && item.ref.city !== item.title ? ` · как ${e(cityIn(item.ref.city))}` : ''" in app
    assert "'Краснодар': 'в Краснодаре', 'Москва': 'в Москве'" in app
    assert "ref: ref && { ...ref, city: other.title }" in app


def test_market_chart_spaces_real_days_and_has_one_empty_state():
    app = read("app.js")
    assert "x = index =>" not in app and "const x = day =>" in app and "/ 864e5" in app
    assert "Пока одна оценка — ${e(date(items[0].day).replace(/\\.$/, ''))}. Линия появится после следующего обновления" in app
    assert "${money(trend.last)} · ${trend.change ?" in app and "за ${trend.days} дн." in app and "market.trend)" in app
    assert "Авито ещё не оценил iPhone ${e(market.model)}. База цен обновляется каждую ночь" in app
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


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    handler = Quiet
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler, directory=str(WEB)))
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


def test_demo_helpers_stock_and_subscription_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    words = page.evaluate("[1, 2, 5, 11, 21, 22, 111].map(n => ParserApp.plural(n, ['день', 'дня', 'дней']))")
    assert words == ["день", "дня", "дней", "дней", "день", "дня", "дней"]
    assert page.evaluate("ParserApp.neutral('✅ а 🟢 б 🔴 в ⛔️ г')") == "✓ а ● б ○ в ○ г"
    go(page, '[data-tab="subscription"]')
    order = page.eval_on_selector_all("#app .card", "cards => cards.map(card => card.id || (card.querySelector('h2') || {}).textContent || card.className)")
    assert "status-card" in order[0] and order.index("Поиск объявлений") < order.index("promo-redeem-form") < order.index("Приведи друга")
    go(page, '[data-tab="stock"]')
    go(page, '[data-action="edit-stock"][data-id="4"]')
    assert page.locator("#stock-status").count() == 0
    page.fill("#stock-title", "Чёрный 14 Pro, продан")
    go(page, '[data-action="save-stock"]')
    assert page.locator('.stock-item:has-text("Чёрный 14 Pro, продан") .pill').inner_text() == "Продан"
    go(page, '[data-action="edit-stock"][data-id="1"]')
    assert page.locator("#stock-status").count() == 1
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
    go(page, '[data-action="city-pick"]')
    assert page.locator("#city-choices [data-action=set-city]").all_inner_texts() == TWO_CITIES
    go(page, '[data-action="set-city"][data-city="moskva"]')
    page.wait_for_function("document.getElementById('toast').textContent.includes('Город: Москва')")
    assert flat(page.inner_text(".search-city-name")) == "Ваш город — Москва"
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
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    assert page.locator("#admin-f-city option").all_inner_texts() == ["Любой город", *TWO_CITIES]
    page.evaluate("() => { const box = document.getElementById('admin-f-city'); box.value = 'moskva'; "
                  "box.dispatchEvent(new Event('change', { bubbles: true })); }")
    page.wait_for_function("ParserApp.state.admin.filters.city === 'moskva'")
    page.wait_for_timeout(300)
    assert people_ids(page) == ["5000000002"] and "Неверный фильтр" not in page.inner_text("body")
    assert not errors
    page.close()


def test_deals_show_losses_and_counts_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="stock"]')
    go(page, '[data-action="deals"]')
    page.evaluate("""() => { const deals = ParserApp.state.deals; deals.count = 1;
        deals.items.push({ title: 'Наушники', model: '', sold_price: 3000, profit: -5000, sold_at: '2026-11-05' });
        deals.chart.push({ day: '2026-11-05', profit: -5000 }); ParserApp.render(); }""")
    text = page.inner_text("#app").replace("\xa0", " ")
    assert "−5 000 ₽" in text and "+-" not in text and "+−" not in text and "1 сделка" in text and "другой товар · " in text
    assert "+11 000 ₽" in text and "iPhone 14 Pro · " in text and "По дням" in text
    loss = page.locator("svg.chart rect.loss")
    assert loss.count() == 1 and loss.text_content().replace("\xa0", " ").endswith(": −5 000 ₽") and page.locator(".sale-item.loss").count() == 1
    assert page.locator("svg.chart .chart-zero").count() == 1
    page.evaluate("() => { ParserApp.state.deals.step = 'month'; ParserApp.state.deals.count = 2; ParserApp.render(); }")
    text = page.inner_text("#app")
    assert "По месяцам" in text and "2 сделки" in text and "По дням" not in text
    assert not errors
    page.close()


def test_unsell_asks_first_and_sale_price_is_editable_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="stock"]')
    pill = '.stock-item:has([data-id="4"]) .pill'
    page.evaluate("window.realConfirm = window.confirm; window.confirm = text => { window.asked = text; return false; }")
    go(page, '[data-action="unsell-stock"][data-id="4"]')
    assert page.evaluate("window.asked").replace("\xa0", " ") == "Вернуть в продажу? Продажа за 79 500 ₽ пропадёт из сделок"
    assert page.locator(pill).inner_text() == "Продан"
    go(page, '[data-action="edit-stock"][data-id="4"]')
    assert page.locator("#stock-status").count() == 0 and page.input_value("#stock-sold-price") == "79500"
    assert "Дата продажи останется прежней" in page.inner_text("#stock-form")
    page.fill("#stock-sold-price", "")
    go(page, '[data-action="save-stock"]')
    assert page.inner_text("#toast") == "Укажите цену продажи" and page.evaluate("ParserApp.state.route") == "stock-editor"
    page.fill("#stock-sold-price", "81000")
    go(page, '[data-action="save-stock"]')
    assert page.evaluate("ParserApp.state.stock.items.find(item => item.id === 4).sold_price") == 81000
    assert page.locator(pill).inner_text() == "Продан"
    page.evaluate("window.confirm = window.realConfirm")
    go(page, '[data-action="unsell-stock"][data-id="4"]')
    assert page.locator(pill).inner_text() == "В наличии"
    assert not errors
    page.close()


def test_new_item_needs_a_purchase_price_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="stock"]')
    before = page.locator(".stock-item").count()
    go(page, '[data-action="new-stock"]')
    page.fill("#stock-price", "15000")
    go(page, '[data-action="save-stock"]')
    assert page.inner_text("#toast") == "Укажите название"
    page.fill("#stock-price", "")
    page.fill("#stock-title", "Без цены")
    go(page, '[data-action="save-stock"]')
    assert page.inner_text("#toast") == "Укажите цену покупки" and page.evaluate("ParserApp.state.route") == "stock-editor"
    assert page.evaluate("ParserApp.state.stock.items.length") == before
    go(page, '[data-action="back"]')
    assert page.locator(".stock-item").count() == before
    go(page, '[data-action="new-stock"]')
    page.fill("#stock-title", "Подарок")
    page.fill("#stock-price", "0")
    go(page, '[data-action="save-stock"]')
    assert page.evaluate("ParserApp.state.route") is None and page.locator(".stock-item").count() == before + 1
    assert page.evaluate("ParserApp.state.stock.items[0].buy_price") == 0
    assert not errors
    page.close()


def test_stock_buttons_share_a_row_and_market_tile_is_honest_on_small_phones(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    page.set_viewport_size({"width": 360, "height": 800})
    go(page, '[data-tab="stock"]')
    buttons = page.locator(".stock-item").first.locator(".actions > .button")
    tops = [buttons.nth(index).bounding_box()["y"] for index in range(buttons.count())]
    assert len(tops) == 3 and max(tops) - min(tops) < 3
    summary = page.inner_text(".stock-summary")
    assert "товара" in summary and "товаров" not in summary and "если продать по рынку" in summary and "оценено" not in summary
    page.evaluate("() => { ParserApp.state.stock.summary.market_count = 2; ParserApp.render(); }")
    summary = page.inner_text(".stock-summary")
    assert "оценено 2 из 3" in summary and "если продать по рынку" not in summary
    page.set_viewport_size({"width": 390, "height": 900})
    page.evaluate("() => { ParserApp.state.stock.summary.count = 1; ParserApp.state.stock.summary.market_count = 1; ParserApp.render(); }")
    assert "товар\n" in page.inner_text(".stock-summary") + "\n"
    assert not errors
    page.close()


def test_closed_screens_in_the_browser(browser):
    for query, title, button in (("demo=1&role=user&closed=1", "Бот в разработке", 1), ("demo=1&role=user&blocked=1", "Доступ закрыт", 0)):
        page, errors = open_app(browser, query)
        body = page.inner_text("#app")
        assert title in body and "при оплате" not in body and page.locator("#promo-redeem-form").count() == 0
        assert page.locator('[data-action="closed-sub"]').count() == button
        if button:
            page.click('[data-action="closed-sub"]')
            assert "Подписка" in page.inner_text("#app .screen-title") and page.locator("#promo-redeem-form").count() == 1
            page.evaluate("() => { ParserApp.state.route = null; ParserApp.render(); }")
            assert title in page.inner_text("#app") and page.locator("#promo-redeem-form").count() == 0
        assert not errors
        page.close()


def test_person_card_limit_and_one_step_delete_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=admin")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="5000000002"]')
    assert [page.locator(f'[data-act="g{days}"]').is_disabled() for days in (1, 7, 30)] == [False, False, True]
    assert page.locator('[data-action="admin-forget"]').count() == 0
    asked = []
    page.on("dialog", lambda box: asked.append(box.message))
    go(page, '[data-action="admin-forget-request"]')
    page.wait_for_function("document.getElementById('toast').textContent.includes('Запрос отправлен владельцам')")
    assert asked == ["Попросить владельцев удалить все данные Тест-Бета · ID 5000000002?"]
    go(page, '[data-action="admin-forget-request"]')
    page.wait_for_function("document.getElementById('toast').textContent.includes('Запрос уже отправлен владельцам')")
    assert not errors
    page.close()
    shown = []
    page, errors = open_app(browser, "demo=1", dialog=lambda box: (shown.append(box.message), box.dismiss()))
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="5000000001"]')
    assert page.locator('[data-action="admin-forget-request"]').count() == 0
    go(page, '[data-action="admin-forget"]')
    assert page.locator(".ask-overlay").count() == 0 and page.locator('[data-action="admin-forget"]').count() == 1
    page.close()
    page, errors = open_app(browser, "demo=1", dialog=lambda box: (shown.append(box.message), box.accept()))
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="5000000001"]')
    go(page, '[data-action="admin-forget"]')
    page.wait_for_function("document.getElementById('toast').textContent.includes('Данные удалены')")
    assert page.locator(".ask-overlay").count() == 0 and page.locator('[data-admin-person="5000000001"]').count() == 0
    assert shown == ["Удалить все данные Тест-Альфа · ID 5000000001? Это нельзя отменить. Платежи останутся для отчёта."] * 2
    assert not errors
    page.close()


def test_second_click_does_not_repeat_a_running_action(browser):
    calls = []
    me = {"id": 1, "name": "Т", "access": True, "blocked": False, "closed_text": "", "receives": True, "paused": False, "ttl": 60,
          "today": 0, "total": 0, "quiet": None, "sub": {"status": "tester"}, "limits": {"searches": 5}, "trial": {"available": False},
          "sales_open": True, "payments_on": True, "sub_soon": False, "plans": [], "tiers": [], "admin": False, "support": True,
          "referral": {"link": "x", "invited": 0, "paid": 0, "days": 3}}
    answers = {"me": me, "options": {"cities": [], "models": ["13"], "storages": [128], "ttl": []}, "searches": {"items": [], "limit": 5}}
    slow = ("const real = window.fetch; window.fetch = async (url, options) => { if (String(url).includes('/api/pause')) "
            "await new Promise(done => setTimeout(done, 700)); return real(url, options); };")

    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        calls.append(path)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answers.get(path, {})))

    page, errors = open_app(browser, "", slow, api)
    button = page.locator('[data-action="toggle-pause"]')
    button.click()
    page.wait_for_timeout(100)
    assert button.is_disabled() and button.get_attribute("aria-busy") == "true"
    page.evaluate("document.querySelector('[data-action=toggle-pause]').disabled = false")
    button.click(force=True)
    page.wait_for_selector('[data-action="toggle-pause"]:not([aria-busy])')
    assert calls.count("pause") == 1 and "Подождите" in page.inner_text("#toast")
    assert not errors
    page.close()


def flat(text: str) -> str:
    return text.replace("\xa0", " ").replace("\u202f", " ")


def test_search_summary_uses_the_chat_words():
    app = read("app.js")
    summary = app.split("function searchParts(f) {", 1)[1].split("\n  }", 1)[0]
    assert "`${number(f.price_min)} – ${money(f.price_max)}`" in summary
    assert "`выгода от ${money(f.profit_rub)}`" in summary and "`выгода от ${f.profit_pct}%`" in summary
    assert "`без: ${words.slice(0, 2).join(', ')}${words.length > 2 ? '…' : ''}`" in summary
    for word in ("АКБ от", "Face ID любой", "iCloud любой", "battery", "faceid_required", "icloud_required", "BATTERY_HINTS",
                 "syncBatteryUnknown"):
        assert word not in app, word
    assert "'любая цена'" in summary
    assert "`от ${money(f.price_min)}`" in summary and "`до ${money(f.price_max)}`" in summary
    assert "function searchSummary(f) { return searchParts(f).join(' · '); }" in app
    assert "searchParts(f).forEach((part, index) => pills.push([capital(part), !index]));" in app


def main_name(page):
    return page.inner_text(".search-main h2")


def test_search_screen_has_the_city_one_main_search_and_marked_extras_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    screen = flat(page.inner_text("#app"))
    assert page.locator(".pill.blue").count() == 0 and not re.search(r"\d+ из \d+", screen) and "Мои поиски" not in screen
    city = flat(page.inner_text(".search-city"))
    assert "Ваш город — Краснодар" in city and "Один поиск по вашему городу" in city
    change = page.locator('.search-city [data-action="city-pick"]')
    assert change.inner_text() == "Сменить" and change.get_attribute("aria-label") == "Сменить город"
    assert change.get_attribute("aria-expanded") == "false"
    main = page.locator(".search-main")
    assert main.count() == 1 and main_name(page) == "Тринадцатый для перепродажи"
    switch = main.locator('input[data-action="toggle-search"][data-id="1"]')
    assert switch.is_checked() and switch.get_attribute("aria-label") == "Присылать находки поиска «Тринадцатый для перепродажи»"
    pills = [flat(text) for text in main.locator(".search-pill").all_inner_texts()]
    assert pills == ["iPhone 13, 13 Pro", "128 ГБ, 256 ГБ", "18 000 – 65 000 ₽", "Выгода от 15%", "Без: витрина, ремонт…"]
    assert main.locator(".search-pill.strong").all_inner_texts()[0] == "iPhone 13, 13 Pro"
    assert flat(main.locator(".search-state").inner_text()) == "Работает · присылаем свежие объявления"
    edit = main.locator('[data-action="edit-search"][data-id="1"]')
    assert edit.inner_text() == "Изменить" and edit.get_attribute("aria-label") == "Изменить поиск «Тринадцатый для перепродажи»"
    extras = page.locator(".search-extras .extra-item")
    assert extras.count() == 2 and page.locator(".search-extras .search-over").all_inner_texts() == ["не работает", "не работает"]
    assert "Работает один поиск. Остальные сохранены, но объявления по ним не приходят." in page.inner_text(".search-extras")
    assert "iPhone 14 Pro · 256 ГБ · 45 000 – 90 000 ₽" in flat(extras.nth(0).inner_text())
    assert "iPhone 12 · 128 ГБ · 15 000 – 35 000 ₽" in flat(extras.nth(1).inner_text())
    assert extras.nth(0).locator('[data-action="edit-search"][data-id="2"]').get_attribute("aria-label") == "Открыть поиск «Айфоны 14 Pro»"
    assert extras.nth(1).locator('[data-action="delete-search"][data-id="3"]').get_attribute("aria-label") == "Удалить поиск «Запасной поиск»"
    assert page.locator('[data-action="new-search"]').count() == 0 and page.locator(".find-card .stat").count() == 3
    assert page.get_attribute('[data-action="toggle-pause"]', "aria-label") == "Поставить объявления на паузу"
    go(page, ".search-main label.switch")
    assert main_name(page) == "Айфоны 14 Pro" and "Теперь работает «Айфоны 14 Pro»" in page.inner_text("#toast")
    assert page.locator(".extra-item .extra-text strong").all_inner_texts() == ["Тринадцатый для перепродажи", "Запасной поиск"]
    go(page, ".search-main label.switch")
    assert main_name(page) == "Тринадцатый для перепродажи" and page.locator(".search-main.is-off").count() == 1
    assert flat(page.inner_text(".search-main .search-state")) == "Выключен · включите, чтобы объявления приходили"
    assert page.locator(".search-main .status-dot.off").count() == 1 and "Поиск выключен — объявления не придут" in page.inner_text("#toast")
    go(page, ".search-main label.switch")
    assert "Работает" in page.inner_text(".search-main .search-state") and page.locator(".search-main .status-dot.off").count() == 0
    go(page, '[data-action="toggle-pause"]')
    assert flat(page.inner_text(".search-main .search-state")) == "На паузе · объявления не приходят"
    assert page.inner_text('[data-action="toggle-pause"]') == "Продолжить"
    go(page, '.extra-item [data-action="delete-search"][data-id="3"]')
    assert page.locator(".extra-item").count() == 1 and page.inner_text("#toast") == "Поиск удалён"
    go(page, '.extra-item [data-action="edit-search"][data-id="2"]')
    assert page.inner_text("#app .screen-title") == "Изменить поиск" and page.input_value("#search-name") == "Айфоны 14 Pro"
    assert not errors
    page.close()


def test_empty_search_screen_invites_to_create_one_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user&plan=search&searches=0")
    start = page.locator(".search-start")
    assert start.count() == 1 and page.locator(".search-main, .search-extras").count() == 0
    assert start.locator("h2").inner_text() == "Создайте свой поиск" and start.locator(".search-mark svg").count() == 1
    assert "Выберите модель, память и цену" in start.inner_text() and start.locator(".search-mark").get_attribute("aria-hidden") == "true"
    assert start.locator('[data-action="new-search"]').inner_text() == "Создать поиск"
    assert "Ваш город — Краснодар" in flat(page.inner_text(".search-city")) and page.locator(".find-card").count() == 1
    page.evaluate("() => { ParserApp.state.me.receives = false; ParserApp.state.me.sub = { status: 'none' }; ParserApp.render(); }")
    assert start.locator('[data-action="go-subscription"]').inner_text() == "Оформить подписку" and page.locator(".find-card .stat").count() == 2
    assert "Поиск объявлений доступен по подписке" in start.inner_text() and start.locator('[data-action="new-search"]').count() == 0
    page.evaluate("() => { ParserApp.state.me.receives = true; ParserApp.render(); }")
    go(page, '.search-start [data-action="new-search"]')
    assert page.inner_text("#app .screen-title") == "Новый поиск"
    page.fill("#search-name", "Первый")
    go(page, '[data-action="save-search"]')
    assert main_name(page) == "Первый" and page.locator(".search-start").count() == 0
    page.evaluate("() => { ParserApp.state.me.receives = false; ParserApp.render(); }")
    assert flat(page.inner_text(".search-main .search-state")) == "Нет подписки · объявления не приходят"
    buttons = page.locator(".search-main-actions .button").all_inner_texts()
    assert buttons == ["Оформить подписку", "Изменить"] and page.locator('[data-action="new-search"]').count() == 0
    assert not errors
    page.close()


def test_city_is_changed_right_on_the_search_screen_in_the_browser(browser):
    posts = []
    sub = {"status": "paid", "ends_at": "2026-11-21T14:05:00", "days_left": 13, "hours_left": 300}
    answers = {"me": person(sub, limits=LIMITED), "options": CITY_OPTIONS, "searches": {"items": [], "limit": 1}}
    page, errors = open_app(browser, "", "", recording(answers, posts))
    assert flat(page.inner_text(".search-city-name")) == "Город не выбран"
    assert page.get_attribute('[data-action="city-pick"]', "aria-label") == "Выбрать город"
    go(page, '[data-action="city-pick"]')
    pick = page.locator('[data-action="city-pick"]')
    assert pick.get_attribute("aria-expanded") == "true" and pick.get_attribute("aria-controls") == "city-choices"
    assert page.locator("#city-choices [data-action=set-city]").all_inner_texts() == ["Краснодар", "Москва"]
    go(page, '[data-action="set-city"][data-city="moskva"]')
    page.wait_for_function("document.getElementById('toast').textContent.includes('Город: Москва')")
    assert posts == [("city", {"city": "moskva"})] and page.locator("#city-choices").count() == 0
    assert flat(page.inner_text(".search-city-name")) == "Ваш город — Москва"
    go(page, '[data-action="city-pick"]')
    assert page.get_attribute('[data-action="set-city"][data-city="moskva"]', "aria-pressed") == "true"
    go(page, '[data-action="set-city"][data-city="moskva"]')
    assert posts == [("city", {"city": "moskva"})] and page.locator("#city-choices").count() == 0
    go(page, '.search-start [data-action="new-search"]')
    assert "Город: Москва" in flat(page.inner_text(".city-fixed"))
    assert not errors
    page.close()


def test_search_screen_fits_phones_and_desktop_in_the_browser(browser):
    chromium, base = browser
    for width, height in ((360, 740), (390, 844), (420, 900), (1280, 800)):
        for query in ("demo=1", "demo=1&role=user&plan=search", "demo=1&searches=0"):
            page = chromium.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
            page.add_init_script("try { sessionStorage.setItem('splash', '1'); } catch (_) {}")
            page.route("https://telegram.org/**", lambda route: route.abort())
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{base}?{query}")
            page.wait_for_selector("#app .find-card")
            page.wait_for_timeout(200)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (width, query)
            card = page.locator(".search-main, .search-start").first.bounding_box()
            finds, city = page.locator(".find-card").bounding_box(), page.locator(".search-city").bounding_box()
            assert city["y"] + city["height"] <= card["y"] and abs(city["x"] - card["x"]) < 1, (width, query)
            if width >= 900:
                assert abs(card["y"] - finds["y"]) < 1 and card["x"] + card["width"] < finds["x"], query
                assert abs(card["height"] - finds["height"]) < 1 and city["width"] > card["width"] + finds["width"], query
            else:
                assert card["y"] + card["height"] <= finds["y"] and abs(card["width"] - finds["width"]) < 1, (width, query)
            for box in page.locator(".search-pill, .extra-item, .search-city .button").all():
                place = box.bounding_box()
                assert place["x"] >= 0 and place["x"] + place["width"] <= width, (width, query)
            assert not errors
            page.close()


def test_search_editor_profit_unit_and_preview_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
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
    assert main_name(page) == "Новый"
    pills = [flat(text) for text in page.locator(".search-main .search-pill").all_inner_texts()]
    assert pills[-6:] == ["Без: витрина, ремонт…", "Без только-eSIM", "Без подозрительных", "Без фото", "Снижения цены", "Только снижения"]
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


ENTRY_BOXES = """items => items.map(item => {
  const box = el => { const r = el.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }; };
  const style = getComputedStyle(item);
  const inner = { ...box(item), left: box(item).left + parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft),
                  right: box(item).right - parseFloat(style.borderRightWidth) - parseFloat(style.paddingRight) };
  const parts = [...item.querySelectorAll('.entry-side > *')].map(el => {
    const css = getComputedStyle(el);
    return { text: el.textContent, ...box(el), fits: el.scrollWidth <= el.clientWidth + 1, pill: el.classList.contains('role-pill'),
             pads: [css.paddingLeft, css.paddingRight], align: css.justifyContent, wrap: css.whiteSpace };
  });
  return { name: item.querySelector('.entry-main strong').textContent, card: box(item), inner, main: box(item.querySelector('.entry-main')), parts };
})"""


def entry_problems(rows, width):
    problems = []
    for row in rows:
        card, inner, main, parts = row["card"], row["inner"], row["main"], row["parts"]
        if abs(main["left"] - inner["left"]) > 1:
            problems.append((width, row["name"], "имя не слева"))
        for part in parts:
            if part["left"] < inner["left"] - 1 or part["right"] > inner["right"] + 1 or part["top"] < card["top"] or part["bottom"] > card["bottom"]:
                problems.append((width, row["name"], part["text"], "вылезает из карточки"))
            if not part["fits"]:
                problems.append((width, row["name"], part["text"], "текст не влезает"))
            if part["pill"] and (part["pads"][0] != part["pads"][1] or part["align"] != "center" or part["wrap"] != "nowrap"):
                problems.append((width, row["name"], part["text"], "значок неровный"))
        for before, after in zip(parts, parts[1:]):
            if abs(before["top"] - after["top"]) < 2 and after["left"] - before["right"] < 4:
                problems.append((width, row["name"], before["text"], after["text"], "нет зазора"))
        if parts and parts[0]["top"] < main["bottom"] - 1 and parts[-1]["right"] < inner["right"] - 1:
            problems.append((width, row["name"], "значки рядом с именем, но не справа"))
        if parts and parts[0]["top"] >= main["bottom"] - 1 and abs(parts[0]["left"] - inner["left"]) > 1:
            problems.append((width, row["name"], "значки под именем, но не слева"))
    return problems


def test_access_badges_and_buttons_stay_inside_their_cards_on_a_phone(browser):
    for role in ("", "&role=admin"):
        page, errors = open_app(browser, f"demo=1{role}")
        go(page, '[data-tab="admin"]')
        go(page, '[data-admin-section="access"]')
        page.wait_for_selector(".person-entry .role-pill")
        for width in (360, 390, 700):
            page.set_viewport_size({"width": width, "height": 780})
            page.wait_for_timeout(50)
            rows = page.eval_on_selector_all(".person-entry", ENTRY_BOXES)
            assert len(rows) >= 3 and entry_problems(rows, width) == []
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            owner = rows[0]
            assert [part["text"] for part in owner["parts"]] == ["Владелец", "Разработчик"]
            beside = owner["parts"][0]["top"] < owner["main"]["bottom"]
            assert beside is (width == 700), width
        assert not errors
        page.close()


def test_admin_clean_chat_demo_starts_with_auto_delete_off(browser):
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="access"]')
    chips = page.locator('[data-action="access-ttl"]').all_inner_texts()
    assert chips == ["Не удалять", "30 мин", "1 ч", "8 ч", "12 ч", "24 ч"]
    assert page.inner_text('[data-action="access-ttl"].selected') == "Не удалять"
    go(page, '[data-action="access-ttl"][data-minutes="60"]')
    assert page.inner_text('[data-action="access-ttl"].selected') == "1 ч"
    assert not errors
    page.close()


def search_api(answers, calls):
    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        calls.append((route.request.method, path))
        body = {"week": 0} if path == "searches/preview" else answers.get(path, {})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    return api


def test_bad_search_fields_are_refused_before_sending_in_the_browser(browser):
    me = {"id": 1, "name": "Т", "access": True, "blocked": False, "closed_text": "", "receives": True, "paused": False, "ttl": 60,
          "today": 0, "total": 0, "quiet": None, "sub": {"status": "tester"}, "limits": {"searches": 1}, "trial": {"available": False},
          "sales_open": True, "payments_on": True, "sub_soon": False, "plans": [], "tiers": [], "admin": False, "support": True,
          "referral": {"link": "x", "invited": 0, "paid": 0, "days": 3}}
    filters = {"cities": ["krasnodar"], "models": ["13"], "storages": [128], "price_min": None, "price_max": None, "profit_pct": None,
               "profit_rub": None, "exclude_words": []}
    items = [{"id": 1, "name": "Первый", "active": True, "filters": filters}, {"id": 2, "name": "Второй", "active": True, "filters": filters}]
    answers = {"me": me, "options": {"cities": [{"key": "krasnodar", "title": "Краснодар"}], "models": ["13"], "storages": [128], "ttl": []},
               "searches": {"items": items, "limit": 1}}
    calls = []
    page, errors = open_app(browser, "", "", search_api(answers, calls))
    over = page.locator(".extra-item .search-over")
    assert over.count() == 1 and over.inner_text() == "не работает" and main_name(page) == "Первый"
    assert page.locator('.extra-item:has([data-id="2"]) .search-over').count() == 1
    assert flat(page.inner_text(".search-city-name")) == "Город не выбран" and "во вкладку «Рынок»" in page.inner_text(".search-city")
    go(page, '[data-action="edit-search"][data-id="1"]')
    go(page, '[data-action="set-city"][data-city="krasnodar"]')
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
    assert ("PUT", "searches/1") in calls
    assert not errors
    page.close()
    answers["searches"] = {"items": [], "limit": 1}
    page, errors = open_app(browser, "", "", search_api(answers, []))
    assert page.locator(".search-start").count() == 1 and page.locator('.search-start [data-action="new-search"]').count() == 1
    assert page.locator(".search-main, .search-extras").count() == 0
    assert not errors
    page.close()
def test_overview_points_to_captcha_and_login_in_the_app():
    app, ops = read("app.js"), read("admin-ops.js")
    assert "/browser в чате" not in app and "actionButton('Войти в Авито', 'admin-go-ops'" in app
    assert "actionButton('Решить капчу', 'admin-go-ops'" in app and "if (action === 'admin-go-ops') return openSection('ops');" in app
    assert "badge: overview => overview.search && overview.search.captcha ? 'Ждёт капчу' : ''" in ops


def test_pause_card_names_the_browser_login():
    ops = read("admin-ops.js")
    assert "`Поиск на паузе: вход в Авито через браузер до ${clock(d.browser_until)}.`" in ops
    assert "d.browser_until ? 'вход в Авито' : d.paused ? 'на паузе' : 'работает'" in ops
    assert "P.actionButton('Я вошёл — запустить поиск', 'ops-resume', 'data-done=\"1\"', 'button block')" in ops


ADMIN_ME = {"id": 1, "name": "Т", "access": True, "blocked": False, "closed_text": "", "receives": True, "paused": False, "ttl": 60,
            "today": 0, "total": 0, "quiet": None, "sub": {"status": "tester"}, "limits": {"searches": 5}, "trial": {"available": False},
            "sales_open": True, "payments_on": True, "sub_soon": False, "plans": [], "tiers": [], "admin": True, "owner": False,
            "support": True, "referral": {"link": "x", "invited": 0, "paid": 0, "days": 3}}
USERS = {"total": 3, "access": 2, "paid": 0, "trial": 0, "free": 2, "paused": 0, "blocked": 0, "expired": 0}


def overview_of(owner=False, **search):
    return {"search": {"paused": False, "browser": False, "captcha": False, "last_check_sec": 40, "posts_hour": 1, "posts_day": 5,
                       "blocks_hour": 0, "account": True, **search}, "users": USERS, "support": {"open": 0}, "owner": owner}


def admin_app(browser, answers, owner=False, dialog=None):
    calls = []
    known = {"me": {**ADMIN_ME, "owner": owner}, "options": {"cities": [], "models": ["13"], "storages": [128], "ttl": []},
             "searches": {"items": [], "limit": 5}, **answers}

    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        calls.append((route.request.method, path))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(known.get(path, {})))

    page, errors = open_app(browser, "", api=api, dialog=dialog)
    return page, errors, calls


def people_ids(page):
    return page.eval_on_selector_all(".person-item", "rows => rows.map(row => row.dataset.adminPerson)")


def test_people_reset_clears_the_promo_filter_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    everyone = people_ids(page)
    assert len(everyone) == 4
    page.fill("#admin-f-promo", "START")
    go(page, '#admin-search-form [type="submit"]')
    assert people_ids(page) == ["5000000001"]
    go(page, '[data-action="admin-people-reset"]')
    assert page.input_value("#admin-f-promo") == "" and page.locator('[data-action="admin-people-reset"]').count() == 0
    assert people_ids(page) == everyone
    assert not errors
    page.close()


OPTIONS = {"cities": [], "models": ["13"], "storages": [128], "ttl": []}


def person(sub, **extra):
    me = {"id": 1, "name": "Т", "access": True, "blocked": False, "closed_text": "", "receives": True, "paused": False, "ttl": 60,
          "today": 0, "total": 0, "quiet": None, "sub": sub, "limits": {"searches": 10}, "trial": {"available": False, "hours": 0},
          "sales_open": True, "payments_on": True, "sub_soon": False, "admin": False, "support": True, "offer_url": "",
          "plans": [{"code": "month", "title": "1 месяц", "days": 30, "price": 299}], "plan_title": "Поиск объявлений", "city": None,
          "referral": {"link": "x", "invited": 0, "paid": 0, "days": 5}}
    me.update(extra)
    return me


def mocked(answers, calls=None):
    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        if calls is not None:
            calls.append(path)
        answer = answers.get(path, {})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answer() if callable(answer) else answer))
    return api


def open_person(browser, me, script=""):
    return open_app(browser, "", script, mocked({"me": me, "options": OPTIONS, "searches": {"items": [], "limit": 5}}))


def test_offer_checkbox_gates_the_pay_button_and_keeps_its_state(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="subscription"]')
    pay = page.locator('[data-action="invoice"]')
    assert not page.is_checked("#offer-ok") and pay.is_disabled()
    assert page.get_attribute(".offer-link", "href") == "/oferta" and "публичной оферты" in page.inner_text(".offer-check")
    page.evaluate("document.querySelector('.offer-gate').scrollIntoView({ block: 'center' })")
    page.click(".offer-gate", force=True)
    page.wait_for_timeout(150)
    assert "Отметьте согласие с офертой" in page.inner_text("#toast")
    page.check("#offer-ok")
    assert pay.is_enabled()
    go(page, '[data-action="promo"]')
    assert page.is_checked("#offer-ok") and pay.is_enabled()
    page.uncheck("#offer-ok")
    assert pay.is_disabled()
    assert not errors
    page.close()


def test_payments_off_still_shows_prices_and_the_button_only_says_soon(browser):
    calls = []
    me = person({"status": "none", "ends_at": None}, receives=False, payments_on=False)
    page, errors = open_app(browser, "", "", mocked({"me": me, "options": OPTIONS, "searches": {"items": [], "limit": 5}}, calls))
    go(page, '[data-tab="subscription"]')
    assert page.locator(".price-list .price-option").count() == 1 and "299" in page.inner_text(".price-list")
    assert page.locator('[data-action="invoice"]').is_visible() and "Оплата скоро появится" not in page.inner_text("#app")
    page.check("#offer-ok")
    page.click('[data-action="invoice"]')
    page.wait_for_timeout(200)
    assert "Оплата откроется в ближайшие дни" in page.inner_text("#toast")
    assert "invoice" not in calls and not errors
    page.close()


def test_invoice_request_carries_the_offer(browser):
    bodies = []

    def api(route):
        if route.request.url.endswith("/api/invoice"):
            bodies.append(json.loads(route.request.post_data))
        return mocked({"me": person({"status": "none", "ends_at": None}, receives=False), "options": OPTIONS,
                       "searches": {"items": [], "limit": 5}, "invoice": {"link": "https://t.me/$i"}})(route)

    page, errors = open_app(browser, "", "", api)
    go(page, '[data-tab="subscription"]')
    page.check("#offer-ok")
    page.click('[data-action="invoice"]')
    page.wait_for_timeout(200)
    assert bodies and bodies[0]["offer"] is True and bodies[0]["plan"] == "month" and not errors
    page.close()


def test_searching_without_a_subscription_leads_to_the_subscription_tab(browser):
    me = person({"status": "none", "ends_at": None}, receives=False)
    page, errors = open_app(browser, "", "", mocked({"me": me, "options": OPTIONS, "searches": {"items": [], "limit": 1}}))
    assert page.locator('[data-action="new-search"]').count() == 0
    assert "Поиск объявлений доступен по подписке" in page.inner_text("#app")
    go(page, '[data-action="go-subscription"]')
    assert "active" in page.get_attribute('[data-tab="subscription"]', "class") and page.locator("#search-form").count() == 0
    page.close()
    item = {"id": 5, "name": "Мой", "active": True, "filters": {"cities": ["krasnodar"], "models": ["13 Pro"], "storages": [128]}}
    page, errors = open_app(browser, "", "", mocked({"me": me, "options": OPTIONS, "searches": {"items": [item], "limit": 3}}))
    for action in ("edit-search", "new-search"):
        go(page, '[data-tab="searches"]')
        go(page, f'[data-action="{action}"]')
        assert "Поиск объявлений доступен по подписке" in page.inner_text("#toast")
        assert "active" in page.get_attribute('[data-tab="subscription"]', "class") and page.locator("#search-form").count() == 0
    assert not errors
    page.close()


def test_demo_nosub_and_nopay_switches(browser):
    page, errors = open_app(browser, "demo=1&nosub=1&nopay=1&role=user")
    assert page.locator('[data-action="new-search"]').count() == 0
    go(page, '[data-tab="subscription"]')
    page.check("#offer-ok")
    page.click('[data-action="invoice"]')
    page.wait_for_timeout(200)
    assert "Оплата откроется в ближайшие дни" in page.inner_text("#toast") and not errors
    page.close()


def test_go_link_opens_the_subscription_tab(browser):
    page, errors = open_app(browser, "demo=1&go=subscription")
    page.wait_for_selector('[data-tab="subscription"].active')
    page.wait_for_selector("#app .screen-title")
    assert page.inner_text("#app .screen-title") == "Подписка" and page.locator("#app .status-card").count() == 1
    assert not errors
    page.close()


def test_person_card_refresh_and_back_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="5000000001"]')
    page.evaluate("ParserApp.state.demoData.admin.people.find(item => item.id === 5000000001).name = 'Анна Н.'")
    page.click("#refresh-button")
    page.wait_for_selector('h1.screen-title:has-text("Анна Н.")')
    go(page, "#back-button")
    page.wait_for_selector(".person-item")
    assert len(people_ids(page)) == 4 and "Загружаем" not in page.inner_text("#app")
    assert "Анна Н." in page.inner_text('[data-admin-person="5000000001"]')
    go(page, '[data-admin-person="5000000002"]')
    page.evaluate("ParserApp.state.demoData.admin.people = ParserApp.state.demoData.admin.people.filter(item => item.id !== 5000000002)")
    page.click("#refresh-button")
    page.wait_for_selector('[data-admin-person="5000000001"]')
    assert sorted(people_ids(page)) == ["5000000001", "5000000003", "5000000004"] and "Загружаем" not in page.inner_text("#app")
    assert not errors
    page.close()


def test_role_change_updates_the_people_list_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="5000000002"]')
    page.evaluate("Object.assign(ParserApp.state.demoData.admin.people.find(item => item.id === 5000000002), { status: 'admin', status_title: 'Админ' })")
    go(page, '[data-action="admin-role-on"]')
    assert page.locator('[data-action="admin-role-off"]').count() == 1
    assert page.evaluate("ParserApp.state.admin.overview") is None
    go(page, "#back-button")
    assert page.inner_text('[data-admin-person="5000000002"] .pill') == "Админ"
    assert not errors
    page.close()


def open_support_admin(page):
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="support"]')
    page.wait_for_selector(".ticket-list")


def test_admin_support_keeps_the_reply_draft_and_the_open_ticket(browser):
    page, errors = open_app(browser, "demo=1")
    open_support_admin(page)
    go(page, '[data-action="ticket-open"][data-id="14"]')
    page.fill("#ticket-reply", "Проверяю платёж")
    go(page, '[data-admin-person="5000000001"]')
    page.wait_for_selector('[data-action="admin-forget"]')
    go(page, "#back-button")
    assert page.input_value("#ticket-reply") == "Проверяю платёж"
    go(page, "#refresh-button")
    page.wait_for_selector("#ticket-reply")
    assert page.inner_text("#app h2") == "Обращение №14" and page.input_value("#ticket-reply") == "Проверяю платёж"
    go(page, "#back-button")
    go(page, '[data-action="ticket-open"][data-id="13"]')
    assert page.inner_text("#app h2") == "Обращение №13" and page.input_value("#ticket-reply") == ""
    go(page, '[data-action="ticket-list"]')
    go(page, '[data-action="ticket-open"][data-id="14"]')
    assert page.input_value("#ticket-reply") == "Проверяю платёж"
    go(page, '#ticket-reply-form [type="submit"]')
    assert page.input_value("#ticket-reply") == "" and "Проверяю платёж" in page.inner_text("#app .thread")
    go(page, "#back-button")
    assert page.inner_text("#app h2") == "Обращения"
    go(page, "#back-button")
    go(page, '[data-admin-section="support"]')
    page.wait_for_selector(".ticket-list")
    assert page.inner_text("#app h2") == "Обращения" and page.locator("#ticket-reply").count() == 0
    assert not errors
    page.close()


def test_blocked_person_gets_no_subscription_buttons_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="5000000004"]')
    assert page.locator('[data-act^="g"]').count() == 0
    assert "Сначала снимите блок — потом можно выдать подписку" in page.inner_text("#app")
    assert page.locator('[data-act="unblock"]').count() == 1
    assert not errors
    page.close()


def test_admin_support_queue_shows_how_long_people_wait(browser):
    page, errors = open_app(browser, "demo=1")
    open_support_admin(page)
    items = page.locator(".ticket-list .person-item").all_inner_texts()
    assert [item.split(" ·")[0] for item in items] == ["№13", "№14"]
    assert "ждёт 3 ч · сообщений 1" in items[0] and "ждёт 1 ч 35 мин · сообщений 2" in items[1]
    go(page, '[data-action="ticket-filter"][data-status="answered"]')
    assert "ждёт" not in page.inner_text(".ticket-list")
    go(page, '[data-action="ticket-filter"][data-status="open"]')
    go(page, '[data-action="ticket-open"][data-id="14"]')
    assert "· ждёт 1 ч 35 мин" in page.inner_text("#app")
    assert not errors
    page.close()


def test_spent_admin_limit_shows_when_it_frees_in_the_browser(browser):
    row = {"id": 3, "name": "Иван", "username": "", "status": "paid", "status_title": "Базовый до 01.12 10:00", "access_until": None,
           "joined_at": "2026-11-01T10:00:00", "seen_at": "2026-11-07T10:00:00"}
    card = {**row, "role": "guest", "onboarded": True, "paused": False, "admin": False, "owner": False, "ends_at": "2026-12-01T10:00:00",
            "tier": "Базовый", "sub_active": True, "grant_left": 0, "grant_frees": "2026-12-01T10:00:00", "finds": 0, "searches": 0}
    page, errors, _ = admin_app(browser, {"admin/overview": overview_of(), "admin/people": {"counts": USERS, "found": 1, "items": [row]},
                                          "admin/people/3": card})
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="3"]')
    page.wait_for_selector('[data-act="g1"]')
    text = page.inner_text("#app")
    assert "Лимит 30 дней на человека исчерпан до" in text and "Можно выдать ещё" not in text
    assert [page.locator(f'[data-act="g{days}"]').is_disabled() for days in (1, 7, 30)] == [True, True, True]
    assert not errors
    page.close()


def test_overview_shows_the_captcha_in_the_browser(browser):
    status = {"status": "<b>Статус</b>", "speed": "", "paused": False, "maintenance": False, "browser_until": None, "captcha_wait": True,
              "remote": True, "live": None, "uid": 1, "owner": False, "debug": "", "announce": [], "at": "2026-11-08T12:00:00"}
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
    status = {"status": "<b>Статус</b>", "speed": "", "paused": False, "maintenance": False, "browser_until": None, "captcha_wait": False,
              "remote": True, "live": None, "uid": 1, "owner": True, "debug": "", "announce": [], "at": "2026-11-16T21:00:00"}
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


def test_notification_buttons_open_the_exact_ticket(browser):
    for query, wait, heading, title in (("demo=1&role=user&go=support-14", ".thread", "#app h1", "Обращение №14"),
                                        ("demo=1&role=user&go=support-77", ".ticket-list", "#app h1", "Поддержка"),
                                        ("demo=1&go=admin-support-13", ".thread", "#app h2", "Обращение №13"),
                                        ("demo=1&go=admin-support-77", ".ticket-list", "#app h2", "Обращения")):
        page, errors = open_app(browser, query)
        page.wait_for_selector(wait)
        assert page.inner_text(heading).startswith(title), query
        if "role=user" in query:
            assert "active" in page.get_attribute('[data-tab="support"]', "class")
        assert not errors
        page.close()


def test_soon_mode_shows_the_own_status(browser):
    for query in ("demo=1&soon=1", "demo=1&soon=1&role=user"):
        page, errors = open_app(browser, query)
        go(page, '[data-tab="subscription"]')
        card = page.locator("#app .status-card")
        assert card.count() == 1 and card.is_visible() and " до " in card.inner_text()
        body = page.inner_text("#app")
        assert "Оплата скоро появится" in body and "продолжает работать" not in body and page.locator('[data-action="trial"]').count() == 0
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

    login = {"status": "<b>Статус</b>", "speed": "", "paused": True, "maintenance": False, "browser_until": "2030-01-01T12:00:00",
             "captcha_wait": False, "remote": True, "live": None, "uid": 1, "owner": True, "debug": "", "announce": [], "at": "2030-01-01T11:50:00"}
    page, errors, calls = admin_app(browser, {"admin/overview": overview_of(True, paused=True, browser=True), "admin/pause": overview_of(True),
                                              "admin/ops/status": login, "admin/ops/resume": {**login, "paused": False, "browser_until": None,
                                                                                              "message": "Мониторинг запущен."}},
                                    owner=True, dialog=dialog)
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
    assert "вход в Авито через браузер до" in text and "о работах не сообщали" not in text
    go(page, '[data-action="ops-resume"]:not([data-done])')
    assert len(asked) == 3 and "вход в Авито" in asked[2] and ("POST", "admin/ops/resume") not in calls
    go(page, '[data-action="ops-resume"][data-done]')
    page.wait_for_selector('[data-action="ops-resume"]', state="detached")
    assert len(asked) == 3 and calls.count(("POST", "admin/ops/resume")) == 1
    assert not errors
    page.close()


def test_ops_pause_can_tell_every_user_in_the_browser(browser):
    assert "aria-label=" in tag(read("admin-ops.js"), 'id="ops-everyone"')
    status = {"status": "<b>Статус</b>", "speed": "", "paused": False, "maintenance": False, "maintenance_all": False, "browser_until": None,
              "captcha_wait": False, "remote": True, "live": None, "uid": 1, "debug": "", "announce": [{"minutes": 30, "title": "30 мин"}],
              "at": "2026-11-14T12:00:00"}
    for owner in (True, False):
        asked, posts = [], []
        told = {**status, "owner": owner, "paused": True, "maintenance": True, "maintenance_all": owner, "message": "Сообщил"}
        answers = {"me": {**ADMIN_ME, "owner": owner}, "options": {"cities": [], "models": ["13"], "storages": [128], "ttl": []},
                   "searches": {"items": [], "limit": 5}, "admin/overview": overview_of(owner), "admin/ops/status": {**status, "owner": owner},
                   "admin/ops/pause": told}

        def dialog(box):
            asked.append(box.message)
            box.accept()

        page, errors = open_app(browser, "", api=recording(answers, posts), dialog=dialog)
        go(page, '[data-tab="admin"]')
        if not owner:
            assert page.locator('[data-admin-section="ops"]').count() == 0 and not errors
            page.close()
            continue
        go(page, '[data-admin-section="ops"]')
        page.wait_for_selector('[data-action="ops-pause"][data-minutes="30"]')
        assert page.locator("#ops-everyone").count() == 1
        if owner:
            assert not page.is_checked("#ops-everyone")
            go(page, "label.switch:has(#ops-everyone)")
            assert page.is_checked("#ops-everyone")
            go(page, '[data-action="ops-refresh"]')
            assert page.is_checked("#ops-everyone")
        go(page, '[data-action="ops-pause"][data-minutes="30"]')
        page.wait_for_selector('[data-action="ops-resume"]')
        assert [body for path, body in posts if path == "admin/ops/pause"] == [{"minutes": 30, "everyone": owner}]
        assert ("админам и всем пользователям" in asked[-1] and "группам" not in asked[-1]) is owner and "о технических работах (примерно 30 мин)" in asked[-1]
        assert ("все пользователи получат «работы завершены»" in page.inner_text("#app")) is owner
        if owner:
            assert not page.is_checked("#ops-everyone")
        assert not errors
        page.close()


def test_ended_subscription_trial_and_invited_access_cards(browser):
    ended = {"status": "none", "ends_at": None, "days_left": 0, "hours_left": 0,
             "ended_at": "2026-11-07T14:00:00", "ended_trial": False}
    cases = (
        (person(ended, sub_soon=True, sales_open=False, receives=False), ("Подписка закончилась 7 ноября", "Фильтры сохранены. Есть промокод на дни — введите его ниже.")),
        (person({**ended, "ended_trial": True}, receives=False), ("Пробный период закончился 7 ноября", "Фильтры сохранены. Продлите, чтобы снова получать объявления.")),
        (person({"status": "tester", "ends_at": "2026-11-20T14:05:00", "days_left": 12, "hours_left": 290}, sub_soon=True, sales_open=False), ("Доступ по приглашению до 20 ноября", "Осталось 12 дней. Продлить доступ можно через поддержку.")),
    )
    for me, words in cases:
        page, errors = open_person(browser, me)
        go(page, '[data-tab="subscription"]')
        card = page.inner_text("#app .status-card")
        assert all(word in card for word in words), card
        assert not errors
        page.close()


def test_short_time_left_is_shown_in_hours(browser):
    for hours, stat, left in ((5, "5", "Осталось 5 ч"), (1, "<1", "Осталось меньше часа")):
        sub = {"status": "paid", "ends_at": "2026-11-20T14:05:00", "days_left": 1, "hours_left": hours}
        page, errors = open_person(browser, person(sub))
        home = page.locator("#app .stat").last.inner_text()
        assert stat in home and "ч подписки" in home and "день" not in home
        go(page, '[data-tab="subscription"]')
        card = page.inner_text("#app .status-card")
        assert "20 ноября" in card and "14:05" in card and left in card and "Осталось дней" not in card
        assert not errors
        page.close()


def test_running_subscription_shows_the_new_end(browser):
    ends = (datetime.now() + timedelta(days=20)).replace(microsecond=0).isoformat()
    sub = {"status": "paid", "ends_at": ends, "days_left": 20, "hours_left": 480}
    page, errors = open_person(browser, person(sub))
    go(page, '[data-tab="subscription"]')
    assert page.locator("[data-tier]").count() == 0
    pay = page.inner_text('[data-action="invoice"]')
    assert "Продлить" in pay and "299" in pay
    until = page.evaluate(f"new Date(Date.parse('{ends}') + 30 * 86400000).toLocaleString('ru-RU', {{ day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' }})")
    assert page.inner_text("#app .until-note") == f"Подписка будет до {until}"
    assert "без промокода" in page.inner_text("#app .referral")
    page.close()
    page, errors = open_person(browser, person({**sub, "status": "none", "ends_at": None}, receives=False))
    go(page, '[data-tab="subscription"]')
    assert page.inner_text('[data-action="invoice"]').startswith("Оплатить") and "299" in page.inner_text('[data-action="invoice"]')
    assert not errors
    page.close()


def test_unread_support_reply_dot_clears_after_reading(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    assert "has-unread" in page.get_attribute("#support-tab", "class")
    go(page, '[data-tab="support"]')
    page.wait_for_selector(".ticket-list")
    assert page.inner_text('[data-action="support-open"][data-id="14"] .new-mark') == "Новый ответ"
    assert page.locator('[data-action="support-open"][data-id="9"] .new-mark').count() == 0
    go(page, '[data-action="support-open"][data-id="14"]')
    assert "has-unread" not in page.get_attribute("#support-tab", "class")
    go(page, "#back-button")
    assert page.locator(".new-mark").count() == 0
    go(page, "#refresh-button")
    page.wait_for_selector(".ticket-list")
    assert page.locator(".new-mark").count() == 0 and "has-unread" not in page.get_attribute("#support-tab", "class")
    assert not errors
    page.close()


def test_unread_dot_is_silver_not_coloured():
    css = read("app.css")
    dot = css_rule(css, ".tab-button.has-unread::after")
    assert "var(--chrome)" in dot and "red" not in dot and "green" not in dot
    assert "var(--chrome)" in css_rule(css, ".new-mark")


TELEGRAM = ("window.Telegram = { WebApp: { ready() {}, expand() {}, platform: 'android', initData: 'signed', "
            "openInvoice(link, cb) { setTimeout(() => cb(window.invoiceStatus || 'paid'), 50); } } };")


def paying(browser, status):
    old = person({"status": "paid", "ends_at": "2026-11-21T14:05:00", "days_left": 13, "hours_left": 300})
    new = json.loads(json.dumps(old))
    new["sub"].update(ends_at="2026-12-21T14:05:00", days_left=43, hours_left=1020)
    seen = {"invoice": False, "me": 0}

    def me():
        if not seen["invoice"]:
            return old
        seen["me"] += 1
        return old if seen["me"] <= 2 else new

    def invoice():
        seen["invoice"] = True
        return {"link": "https://t.me/$invoice"}

    answers = {"me": me, "invoice": invoice, "options": OPTIONS, "searches": {"items": [], "limit": 5}}
    page, errors = open_app(browser, "", TELEGRAM + f"window.invoiceStatus = '{status}';", mocked(answers))
    go(page, '[data-tab="subscription"]')
    page.check("#offer-ok")
    page.click('[data-action="invoice"]')
    return page, errors, seen


def test_paid_invoice_waits_until_the_subscription_moves(browser):
    page, errors, seen = paying(browser, "paid")
    page.wait_for_function("document.querySelector('#app .status-card').textContent.includes('21 декабря')", timeout=9000)
    assert "14:05" in page.inner_text("#app .status-card") and "Оплата прошла: подписка до 21 декабря" in page.inner_text("#toast")
    page.wait_for_timeout(1300)
    assert seen["me"] == 3 and not errors
    page.close()


def test_failed_and_pending_invoices_are_reported(browser):
    for status, words in (("failed", "Оплата не прошла, попробуйте ещё раз"), ("pending", "Платёж обрабатывается, подписка включится сама")):
        page, errors, seen = paying(browser, status)
        page.wait_for_function(f"document.getElementById('toast').textContent.includes('{words}')", timeout=3000)
        page.wait_for_timeout(300)
        assert seen["me"] == 0 and "21 ноября" in page.inner_text("#app .status-card") and not errors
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


CITY_OPTIONS = {**OPTIONS, "cities": [{"key": "krasnodar", "title": "Краснодар"}, {"key": "moskva", "title": "Москва"}]}


def recording(answers, posts):
    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        if route.request.method == "POST":
            posts.append((path, json.loads(route.request.post_data or "{}")))
        answer = answers.get(path, {})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answer))
    return api


def test_sale_caption_is_shown_on_the_subscription(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="subscription"]')
    assert page.inner_text("#app .sale-note") == "Акция до 1 января" and not errors
    page.close()


def test_info_page_inside_telegram_opens_the_app(browser):
    chromium, base = browser
    page = chromium.new_page()
    page.route("https://telegram.org/**", lambda route: route.fulfill(content_type="application/javascript", body=""))
    page.add_init_script("window.Telegram = { WebApp: { initData: 'signed', ready() {}, expand() {} } };")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base.replace("index.html", "info.html"))
    page.wait_for_url(re.compile(r"[?]v=app$"))
    assert not errors
    page.close()


def test_info_page_opened_from_telegram_goes_to_the_app_before_it_is_drawn(browser):
    chromium, base = browser
    page = chromium.new_page()
    page.route("https://telegram.org/**", lambda route: route.fulfill(content_type="application/javascript", body=""))
    shown = []
    page.on("console", lambda message: shown.append(message.text))
    page.add_init_script("document.addEventListener('DOMContentLoaded', () => { if (location.pathname.endsWith('info.html')) "
                         "console.log('visibility:' + document.documentElement.style.visibility); });")
    visited = []
    page.on("framenavigated", lambda frame: visited.append(frame.url))
    page.goto(base.replace("index.html", "info.html") + "#tgWebAppData=query_id%3D1&tgWebAppPlatform=tdesktop")
    page.wait_for_timeout(1000)
    assert any(url.endswith("/?v=app#tgWebAppData=query_id%3D1&tgWebAppPlatform=tdesktop") for url in visited), visited
    assert "visibility:" not in " ".join(shown) or "visibility:hidden" in shown
    page.close()


def test_discounted_term_shows_the_old_price_struck_and_the_percent(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="subscription"]')
    month = page.locator('[data-plan-code="month"]')
    assert month.locator("s.price-old").inner_text().replace("\xa0", " ").startswith("449")
    assert page.evaluate("getComputedStyle(document.querySelector('[data-plan-code=month] s')).textDecorationLine") == "line-through"
    assert month.locator("strong").last.inner_text().replace("\xa0", " ").startswith("349")
    assert month.locator(".price-cut").inner_text() == "\u221222%"
    assert page.locator('[data-plan-code="week"] s, [data-plan-code="day"] s, [data-plan-code="week"] .price-cut').count() == 0
    assert not errors
    page.close()


def test_subscription_is_one_card_with_three_terms_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user")
    go(page, '[data-tab="subscription"]')
    titles = page.eval_on_selector_all("#app .card h2", "items => items.map(item => item.textContent)")
    assert titles.count("Поиск объявлений") == 1 and "Выберите тариф" not in titles
    card = page.locator("#app .card:has(.price-option)")
    assert card.count() == 1 and "Поиск объявлений" in card.inner_text() and "Все функции бота" in card.inner_text() and "поиск по" not in card.inner_text()
    options = page.eval_on_selector_all("#app .price-option", "items => items.map(item => item.textContent.replace(/\\s+/g, ' ').trim())")
    assert len(options) == 3 and all(word in text for text, word in zip(options, ("1 день", "1 неделя", "1 месяц")))
    assert [bool(re.search(price, text)) for text, price in zip(options, ("49", "149", "349"))] == [True, True, True]
    assert page.locator("[data-tier]").count() == 0 and "Тариф" not in page.inner_text("#app")
    go(page, '[data-plan-code="week"]')
    assert "149" in page.inner_text('[data-action="invoice"]')
    assert not errors
    page.close()


def test_my_city_in_more_is_sent_to_the_server_in_the_browser(browser):
    posts = []
    answers = {"me": person({"status": "paid", "ends_at": "2026-11-21T14:05:00", "days_left": 13, "hours_left": 300}), "options": CITY_OPTIONS,
               "searches": {"items": [], "limit": 10}}
    page, errors = open_app(browser, "", "", recording(answers, posts))
    go(page, '[data-tab="more"]')
    select = page.locator("#city-select")
    assert select.input_value() == "" and select.locator("option").all_inner_texts() == ["Не выбран", "Краснодар", "Москва"]
    assert "Подставляется в новые поиски и во вкладку «Рынок»" in page.inner_text("#app")
    page.evaluate("() => { const box = document.getElementById('city-select'); box.value = 'moskva'; box.dispatchEvent(new Event('change', { bubbles: true })); }")
    page.wait_for_function("document.getElementById('toast').textContent.includes('Город: Москва')")
    assert posts == [("city", {"city": "moskva"})]
    assert not errors
    page.close()


def test_new_search_takes_the_city_of_the_user_in_the_browser(browser):
    sub = {"status": "paid", "ends_at": "2026-11-21T14:05:00", "days_left": 13, "hours_left": 300}
    answers = {"me": person(sub, city="moskva"), "options": CITY_OPTIONS, "searches": {"items": [], "limit": 10}}
    page, errors = open_app(browser, "", "", recording(answers, []))
    go(page, '[data-action="new-search"]')
    selected = page.eval_on_selector_all('[data-chip-action="city"].selected', "items => items.map(item => item.textContent)")
    assert selected == ["Москва"] and not errors
    page.close()


def test_new_search_asks_for_a_city_first_when_there_is_none_in_the_browser(browser):
    sub = {"status": "paid", "ends_at": "2026-11-21T14:05:00", "days_left": 13, "hours_left": 300}
    answers = {"me": person(sub, city=None), "options": CITY_OPTIONS, "searches": {"items": [], "limit": 10}}
    calls = []
    page, errors = open_app(browser, "", "", recording(answers, calls))
    go(page, '[data-action="new-search"]')
    assert page.locator("#search-name").count() == 0 and page.locator('[data-action="set-city"]').count() == len(CITY_OPTIONS["cities"])
    assert "Выберите город" in page.inner_text(".screen-title")
    go(page, '[data-action="set-city"][data-city="moskva"]')
    page.wait_for_selector("#search-name")
    selected = page.eval_on_selector_all('[data-chip-action="city"].selected', "items => items.map(item => item.textContent)")
    assert selected == ["Москва"] and not errors
    page.close()


CONSENT_TEXT = "Принимаю согласие с политикой обработки персональных данных"


def consent_window(page):
    page.wait_for_selector(".consent-overlay")
    box = page.locator(".consent-overlay")
    hrefs = box.locator(".consent-docs a").evaluate_all("items => items.map(item => item.getAttribute('href'))")
    assert hrefs == ["/privacy", "/consent", "/oferta"] and "Чтобы продолжить, примите документы" in box.inner_text()
    assert flat(box.locator("label").inner_text()).strip() == CONSENT_TEXT and box.locator("input[type=checkbox]").count() == 1
    return box


def test_app_opens_without_consent_and_the_window_shows_only_when_adding_a_phone_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user&consent=0")
    assert page.locator(".consent-overlay").count() == 0 and page.locator("#app .search-main").count() == 1
    for tab in ("market", "subscription", "more", "support", "stock"):
        go(page, f'[data-tab="{tab}"]')
        assert page.locator(".consent-overlay").count() == 0, tab
    assert "Реклама и акции" not in page.inner_text("#app") and page.locator("#ads-toggle").count() == 0
    page.wait_for_selector(".stock-item")
    go(page, '[data-action="new-stock"]')
    consent_window(page)
    accept = page.locator("#consent-ok")
    assert accept.is_disabled() and page.locator("#stock-form").count() == 0
    page.check("#consent-pd")
    assert accept.is_enabled()
    page.uncheck("#consent-pd")
    assert accept.is_disabled()
    page.check("#consent-pd")
    go(page, "#consent-ok")
    page.wait_for_selector("#stock-form")
    assert page.locator(".consent-overlay").count() == 0 and not errors
    page.close()


def test_cancel_closes_the_window_and_the_action_is_not_done_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user&consent=0")
    go(page, '[data-tab="stock"]')
    page.wait_for_selector(".stock-item")
    go(page, '[data-action="new-stock"]')
    consent_window(page)
    go(page, "#consent-no")
    assert page.locator(".consent-overlay").count() == 0 and page.locator("#stock-form").count() == 0
    assert "Чтобы продолжить, примите документы" in page.inner_text("body")
    assert not errors
    page.close()


def test_accepting_sends_only_the_pd_mark_and_repeats_the_request_in_the_browser(browser):
    calls, state = [], {"agreed": False}
    me = person({"status": "paid", "ends_at": "2026-12-01T10:00:00", "days_left": 12, "hours_left": 288}, consent={"pd": False})
    stock = {"items": [], "summary": {"counts": {}, "money": 0, "count": 0}}

    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        body = json.loads(route.request.post_data or "{}") if route.request.method == "POST" else None
        calls.append((route.request.method, path, body))
        if path == "consent":
            state["agreed"] = True
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"me": {**me, "consent": {"pd": True}}}))
        if path == "stock" and not state["agreed"]:
            return route.fulfill(status=403, content_type="application/json",
                                 body=json.dumps({"error": "Чтобы продолжить, примите документы", "consent": True}))
        answer = {"me": me, "options": OPTIONS, "searches": {"items": [], "limit": 5}, "stock": stock}.get(path, {})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answer))

    page, errors = open_app(browser, "", "", api)
    assert page.locator(".consent-overlay").count() == 0
    go(page, '[data-tab="stock"]')
    consent_window(page)
    page.check("#consent-pd")
    go(page, "#consent-ok")
    page.wait_for_function("!document.querySelector('.consent-overlay')")
    page.wait_for_timeout(150)
    assert [c for c in calls if c[1] in ("stock", "consent")] == [("GET", "stock", None), ("POST", "consent", {"kinds": ["pd"]}), ("GET", "stock", None)]
    assert "Склад" in page.inner_text("#app") and not errors
    page.close()


def test_app_has_no_adult_mark_ads_switch_or_refusal_screen():
    app = read("app.js")
    for word in ("Мне есть 18 лет", "adult", "/api/ads", "ads-toggle", "Реклама и акции", "consent-refuse", "/api/consent/refuse",
                 "Не принимаю", "/consent-mailing", "Согласие на получение рассылки", "consent_updated", "consentScreen"):
        assert word not in app, word
    assert "['Публичная оферта', '/oferta']" in app and "kinds: ['pd']" in app


def test_sales_price_table_has_a_term_and_a_price_column_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1")
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="sales"]')
    inputs = page.locator("[data-price-plan]")
    assert inputs.count() == 3 and page.locator("[data-price-tier]").count() == 0
    assert [inputs.nth(n).input_value() for n in range(3)] == ["49", "159", "299"]
    assert "Цена, ₽" in page.inner_text(".price-head")
    assert page.evaluate("getComputedStyle(document.querySelector('.price-head')).gridTemplateColumns.split(' ').length") == 2
    inputs.nth(1).fill("199")
    go(page, '[data-action="admin-save-prices"]')
    page.wait_for_function("document.querySelector('[data-price-plan=\"week\"]').value === '199'")
    assert not errors
    page.close()


def test_browser_without_telegram_goes_to_the_public_page(browser):
    chromium, base = browser
    page = chromium.new_page(viewport={"width": 375, "height": 800})
    page.add_init_script("try { sessionStorage.setItem('splash', '1'); } catch (_) {}")
    page.route("https://telegram.org/**", lambda route: route.abort())
    calls = []
    page.route("**/api/**", lambda route: (calls.append(route.request.url), route.abort()))
    page.goto(base)
    page.wait_for_url(re.compile(r"/info$"))
    assert calls == []
    page.close()
    page, errors = open_app(browser, "demo=1&role=user")
    assert page.url.endswith("demo=1&role=user") and page.locator("#app .search-main").count() == 1 and not errors
    page.close()


LIMITED = {"searches": 1, "cities": 1, "note": "Один поиск по вашему городу"}


def test_one_search_in_the_city_of_the_person_in_the_browser(browser):
    filters = {"cities": ["krasnodar", "moskva"], "models": ["13"], "storages": [128], "price_min": None, "price_max": None,
               "profit_pct": None, "profit_rub": None, "exclude_words": []}
    items = [{"id": 1, "name": "Первый", "active": True, "filters": filters}, {"id": 2, "name": "Второй", "active": True, "filters": filters}]
    sub = {"status": "paid", "ends_at": "2026-11-21T14:05:00", "days_left": 13, "hours_left": 300}
    answers = {"me": person(sub, city="moskva", limits=LIMITED, plan_scope="один поиск по выбранному городу"), "options": CITY_OPTIONS,
               "searches": {"items": items, "limit": 1}}
    sent = []

    def api(route):
        path = route.request.url.split("/api/", 1)[1].split("?")[0]
        if route.request.method in ("POST", "PUT") and path != "searches/preview":
            sent.append((route.request.method, path, json.loads(route.request.post_data or "{}")))
        body = {"week": 0} if path == "searches/preview" else answers.get(path, {})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page, errors = open_app(browser, "", "", api)
    assert page.locator('[data-action="new-search"]').count() == 0
    assert flat(page.inner_text(".search-city")) == "Ваш город — Москва\nОдин поиск по вашему городу\nСменить"
    assert page.locator(".search-over").count() == 1 and page.locator('.extra-item:has([data-id="2"]) .search-over').count() == 1
    assert [flat(text) for text in page.locator(".search-main .search-pill").all_inner_texts()] == ["iPhone 13", "128 ГБ", "Любая цена"]
    go(page, '[data-action="edit-search"][data-id="1"]')
    assert page.locator('[data-chip-action="city"]').count() == 0
    assert flat(page.inner_text(".city-fixed")) == "Город: Москва · сменить в «Ещё → Мой город»"
    go(page, '[data-action="save-search"]')
    assert [(method, path, body["filters"]["cities"]) for method, path, body in sent] == [("PUT", "searches/1", ["moskva"])]
    go(page, '[data-tab="more"]')
    assert "По нему работает ваш поиск и вкладка «Рынок»" in page.inner_text("#app")
    go(page, '[data-tab="subscription"]')
    assert "Все функции бота" in page.inner_text("#app") and "поиск по выбранному" not in page.inner_text("#app")
    assert not errors
    page.close()
    answers["searches"] = {"items": [], "limit": 1}
    page, errors = open_app(browser, "", "", api)
    go(page, '[data-action="new-search"]')
    assert page.locator('[data-chip-action="city"]').count() == 0 and "Москва" in page.inner_text(".city-fixed")
    assert not errors
    page.close()


def test_wider_limits_still_work_without_a_counter_in_the_browser(browser):
    sub = {"status": "paid", "ends_at": "2026-11-21T14:05:00", "days_left": 13, "hours_left": 300}
    filters = {"cities": ["krasnodar", "moskva"], "models": [], "storages": [], "price_min": None, "price_max": 50000}
    answers = {"me": person(sub, city="moskva", limits={"searches": 3, "cities": None, "note": ""}), "options": CITY_OPTIONS,
               "searches": {"items": [{"id": 4, "name": "Оба", "active": True, "filters": filters}], "limit": 3}}
    page, errors = open_app(browser, "", "", recording(answers, []))
    assert page.locator(".pill.blue").count() == 0 and "Подставляется в новые поиски" in page.inner_text(".search-city")
    pills = [flat(text) for text in page.locator(".search-main .search-pill").all_inner_texts()]
    assert pills == ["Краснодар, Москва", "Все модели", "Любая память", "До 50 000 ₽"]
    go(page, '.search-main [data-action="new-search"]')
    assert page.locator(".city-fixed").count() == 0 and page.locator('[data-chip-action="city"]').count() == 2
    assert not errors
    page.close()


def test_admin_demo_has_one_search_in_the_city_too_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1")
    assert page.locator("#admin-tab").is_visible() and page.locator(".search-main").count() == 1
    assert page.locator(".extra-item .search-over").count() == 2 and page.locator('[data-action="new-search"]').count() == 0
    go(page, '.search-main [data-action="edit-search"]')
    assert page.locator('[data-chip-action="city"]').count() == 0 and "Город: Краснодар" in flat(page.inner_text(".city-fixed"))
    assert not errors
    page.close()


def test_demo_shows_one_search_for_a_subscriber_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=user&plan=search")
    assert page.locator(".search-main").count() == 1 and page.locator(".search-extras, .search-over").count() == 0
    assert page.locator('[data-action="new-search"]').count() == 0 and "Один поиск по вашему городу" in page.inner_text(".search-city")
    go(page, '[data-action="edit-search"][data-id="1"]')
    assert "Город: Краснодар" in flat(page.inner_text(".city-fixed"))
    go(page, '[data-action="save-search"]')
    assert page.inner_text("#toast") == "Поиск сохранён"
    assert page.evaluate("ParserApp.state.searches.find(item => item.id === 1).filters.cities") == ["krasnodar"]
    assert not errors
    page.close()


INCOME_FORBIDDEN = ("бот", "выручка", "вычет", "процент", "корректировк", "платеж")
FINANCE_SECTIONS = {"partner", "revenue", "sales", "audit"}


def admin_tiles(page):
    go(page, '[data-tab="admin"]')
    page.wait_for_selector(".admin-tile")
    return page.eval_on_selector_all(".admin-tile", "tiles => tiles.map(tile => tile.dataset.adminSection)")


def demo_answer(page, path, method="GET"):
    script = "([path, method]) => ParserApp.request(path, method === 'GET' ? {} : { method, body: '{}' }).then(() => 'ok', error => error.message)"
    return page.evaluate(script, [path, method])


def test_finance_sections_follow_the_owner_rights_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1")
    tiles = admin_tiles(page)
    assert FINANCE_SECTIONS <= set(tiles) and "income" not in tiles
    assert "Доход второго владельца" in page.inner_text(".admin-tiles") and "Деньги" in page.inner_text("#app")
    assert not errors
    page.close()
    page, errors = open_app(browser, "demo=1&role=admin")
    tiles = admin_tiles(page)
    assert not (FINANCE_SECTIONS | {"income"}) & set(tiles) and "people" in tiles
    assert demo_answer(page, "/api/admin/partner/view") == "Только для главного владельца"
    assert demo_answer(page, "/api/admin/income/view") == "Не найдено"
    assert not errors
    page.close()


def test_admin_tiles_follow_one_logical_order_and_have_no_group_section_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1")
    tiles = admin_tiles(page)
    assert tiles == ["ops", "search", "lab", "people", "access", "groups", "sales", "revenue", "partner", "support", "erasures", "audit"]
    titles = page.eval_on_selector_all(".admin-tile strong", "items => items.map(item => item.textContent)")
    assert "Рассылка" in titles and "Группы и рассылка" not in titles
    go(page, '[data-admin-section="groups"]')
    page.wait_for_selector("#groups-say-text")
    text = page.inner_text("#app")
    assert "Админам" in text and "Пользователям" in text and "Добавить группу" not in text and "Куда публикуются" not in text
    assert page.locator("#groups-add-chat").count() == 0 and page.locator("#groups-live-form").count() == 0
    assert not errors
    page.close()


def test_regular_admin_has_no_status_and_search_sections_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=admin")
    tiles = admin_tiles(page)
    titles = page.inner_text(".admin-tiles")
    assert not {"ops", "search"} & set(tiles) and "people" in tiles
    assert "Состояние и отладка" not in titles and "Поиск и цены" not in titles
    assert not errors
    page.close()
    for role in ("", "&role=partner"):
        page, errors = open_app(browser, f"demo=1{role}")
        assert {"ops", "search"} <= set(admin_tiles(page)), role
        assert not errors
        page.close()


def test_second_owner_sees_his_income_card_on_the_admin_screen(browser):
    page, errors = open_app(browser, "demo=1&role=partner")
    admin_tiles(page)
    card = page.locator(".income-card")
    assert card.count() == 1
    text = card.inner_text()
    assert "Доход за месяц" in text and "₽" in text and "Учтено по" in text
    assert not any(word in text.lower() for word in ("бот", "выручк", "вычет", "процент", "корректировк", "платеж"))
    go(page, '[data-action="admin-go-income"]')
    page.wait_for_selector(".income-hero")
    assert "По дням" in page.inner_text("#app") and "Прошлые месяцы" not in page.inner_text("#app")
    assert not errors
    page.close()
    for role in ("", "&role=admin"):
        page, errors = open_app(browser, f"demo=1{role}")
        admin_tiles(page)
        assert page.locator(".income-card").count() == 0, role
        assert not errors
        page.close()


def test_second_owner_has_no_money_sections_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=partner")
    tiles = admin_tiles(page)
    titles = page.eval_on_selector_all(".admin-tile strong", "items => items.map(item => item.textContent)")
    assert "income" in tiles and "Доход" in titles and not FINANCE_SECTIONS & set(tiles)
    assert not {"Доходы", "Продажи", "Журнал", "Доход второго владельца"} & set(titles)
    assert "Деньги" not in page.inner_text("#app") and page.locator('[data-action="admin-export"]').count() == 1
    assert "Владелец" in page.inner_text("h1.screen-title") and "Разработчик" not in page.inner_text("h1.screen-title")
    for path in ("/api/admin/sales", "/api/admin/people?promo=START", "/api/admin/partner/view"):
        assert demo_answer(page, path) == "Только для главного владельца", path
    assert demo_answer(page, "/api/admin/people/5000000002/forget-request", "POST").startswith("Владелец удаляет данные сам")
    assert demo_answer(page, "/api/admin/export", "POST") == "ok"
    go(page, '[data-admin-section="people"]')
    page.wait_for_selector(".person-item")
    assert page.locator("#admin-f-promo").count() == 0
    go(page, '[data-admin-person="5000000001"]')
    page.wait_for_selector(".detail-list")
    text = page.inner_text("#app")
    assert "Платежей" not in text and "Пробный" not in text and "Платная подписка" in text and "Бесплатный доступ" in text
    assert page.locator('[data-act="rev"]').count() == 1 and page.locator('[data-act="open30"]').count() == 1
    assert page.locator('[data-act="g30"]').is_enabled() and "Можно выдать ещё" not in text
    assert "Удалить все данные" in text and page.locator('[data-action="admin-forget"]').count() == 1
    assert page.locator('[data-action="admin-forget-request"]').count() == 0
    go(page, '[data-action="admin-forget"]')
    page.wait_for_function("document.getElementById('toast').textContent.includes('Данные удалены')")
    assert not errors
    page.close()
    page, errors = open_app(browser, "demo=1")
    admin_tiles(page)
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="5000000001"]')
    page.wait_for_selector(".detail-list")
    assert "Платежей" in page.inner_text("#app") and page.locator('[data-action="admin-forget"]').count() == 1
    assert not errors
    page.close()


def test_second_owner_income_page_texts_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=partner")
    admin_tiles(page)
    go(page, '[data-admin-section="income"]')
    page.wait_for_selector(".income-hero")
    text = flat(page.inner_text("#app"))
    assert page.inner_text("h1.screen-title") == "Доход" and "Доход за месяц" in text and "По дням" in text and "Прошлые месяцы" not in text
    assert re.search(r"Учтено по \d{1,2} [а-я]+ · обновляется раз в день", page.inner_text(".income-as-of"))
    assert page.locator(".income-history").count() == 0
    low = text.lower().replace("ё", "е")
    assert [word for word in INCOME_FORBIDDEN if word in low] == []
    assert not errors
    page.close()
    me = {**ADMIN_ME, "owner": True, "finance": False, "partner": True, "badges": ["Владелец"]}
    days = [{"day": "2026-11-01", "amount": 0}, {"day": "2026-11-02", "amount": 500}, {"day": "2026-11-03", "amount": 200}]
    for shown, empty in ((days, False), ([], True)):
        view = {"title": "Доход за месяц", "month": "2026-11", "month_title": "ноябрь 2026", "amount": 700, "as_of": "2026-11-03",
                "days": shown}
        page, errors = open_app(browser, "", api=mocked({"me": me, "options": OPTIONS, "searches": {"items": [], "limit": 5},
                                                          "admin/overview": overview_of(True), "admin/income/view": view}))
        admin_tiles(page)
        go(page, '[data-admin-section="income"]')
        page.wait_for_selector(".income-hero")
        text = flat(page.inner_text("#app"))
        assert "ноябрь 2026" in text and "700 ₽" in text and "Учтено по 3 ноября" in text
        if empty:
            assert "Дни этого месяца появятся завтра" in text and page.locator(".income-chart").count() == 0
        else:
            assert page.locator(".income-chart rect").count() == 3
            go(page, ".income-days summary")
            assert "2 ноября" in page.inner_text(".income-days .detail-list") and "500 ₽" in flat(page.inner_text(".income-days .detail-list"))
        assert not errors
        page.close()


def test_hidden_tabs_and_sections_vanish_for_the_second_owner_in_the_browser(browser):
    page, errors = open_app(browser, "demo=1&role=partner&hide=stock,market,people,ops,export,pause")
    tiles = admin_tiles(page)
    shown = page.eval_on_selector_all(".tab-button", "items => items.filter(item => !item.hidden).map(item => item.dataset.tab)")
    assert "stock" not in shown and "market" not in shown and "searches" in shown and "admin" in shown
    assert "ops" not in tiles and "people" not in tiles and "income" in tiles and "search" in tiles
    assert page.locator('[data-action="admin-go-people"]').count() == 0 and page.locator('[data-action="admin-export"]').count() == 0
    assert page.locator('[data-action="admin-pause"]').count() == 0 and page.locator(".income-card").count() == 1
    assert "скрыт" not in page.inner_text("body").lower()
    assert not errors
    page.close()


def pick(page, select, title):
    go(page, f"{select} + .pick .pick-head")
    go(page, f'{select} + .pick .pick-item:text-is("{title}")')


def test_main_owner_corrects_a_month_and_the_interface_in_the_demo(browser):
    asked = []
    page, errors = open_app(browser, "demo=1", dialog=lambda box: (asked.append(box.message), box.accept()))
    admin_tiles(page)
    go(page, '[data-admin-section="partner"]')
    page.wait_for_selector("#partner-entry-form")
    assert page.locator("details.partner-fold").count() == 3 and page.locator("details.partner-fold[open]").count() == 0
    assert "Корректировок за этот месяц нет" in page.inner_text(".partner-month")
    label = page.eval_on_selector("#partner-month", "select => select.options[1].textContent")
    pick(page, "#partner-month", label)
    page.wait_for_selector(".partner-step")
    assert page.locator(".partner-step").count() == 2 and "−20%" in flat(page.inner_text(".partner-steps"))
    assert flat(page.inner_text(".partner-shown-total strong")) == "79 684,12 ₽"
    page.click('label:has(input[name="entry-kind"][value="percent"])')
    page.fill("#partner-entry-value", "-10")
    assert flat(page.inner_text(".partner-live")) == "У него станет: 79 684,12 ₽ → 71 715,71 ₽"
    page.fill("#partner-entry-note", "тест")
    go(page, '#partner-entry-form [type="submit"]')
    assert "Корректировка добавлена" in page.inner_text("#toast") and "−10%" in asked[-1] and "71 715,71" in flat(asked[-1])
    assert page.locator(".partner-step").count() == 3 and flat(page.inner_text(".partner-shown-total strong")) == "71 715,71 ₽"
    assert page.input_value("#partner-entry-value") == ""
    page.locator('.partner-step [data-action="partner-void"]').first.click()
    page.wait_for_timeout(200)
    assert page.locator(".partner-step").count() == 2 and "Корректировка отменена" in page.inner_text("#toast")
    page.fill("#partner-entry-value", "сто")
    go(page, '#partner-entry-form [type="submit"]')
    assert "со знаком" in page.inner_text("#toast") and page.locator(".partner-step").count() == 2
    go(page, 'details[data-fold="layout"] > summary')
    page.click('label:has(input[name="layout"][value="stock"])')
    page.click('label:has(input[name="layout"][value="people"])')
    go(page, '[data-action="partner-layout-save"]')
    assert "Сохранено" in page.inner_text("#toast") and "скрыто: 2" in page.inner_text('details[data-fold="layout"] summary')
    assert not page.is_checked('input[name="layout"][value="stock"]') and page.is_checked('input[name="layout"][value="search"]')
    go(page, 'details[data-fold="history"] > summary')
    assert "изменён интерфейс второго владельца" in page.inner_text(".partner-history")
    assert not errors
    page.close()


def partner_view(pid):
    month = {"month": "2026-11", "title": "ноябрь 2026", "current": True, "net": 1000.0, "gross": 1190.0, "count": 2, "total": 1000.0, "steps": []}
    return {"partners": [{"id": 11, "name": "Первый"}, {"id": 22, "name": "Второй"}], "partner": pid, "names": {"99": "Главный"},
            "current": "2026-11", "updated": "2026-11-14T13:00", "months": [month], "entries": [], "log": [], "months_back": 36,
            "kinds": {"amount": "сумма", "percent": "процент"},
            "layout": {"tabs": [{"key": "stock", "title": "Склад"}], "admin": [{"key": "people", "title": "Люди"}], "hidden": ["people"]},
            "preview": {"title": "Доход за месяц", "month": "2026-11", "month_title": "ноябрь 2026", "amount": 1000.0, "as_of": "2026-11-13",
                        "days": []}}


def test_partner_page_sends_the_chosen_owner_month_and_layout(browser):
    calls = []
    me = {**ADMIN_ME, "owner": True, "finance": True, "partner": False}
    known = {"me": me, "options": OPTIONS, "searches": {"items": [], "limit": 5}, "admin/overview": overview_of(True)}

    def api(route):
        request = route.request
        path = request.url.split("/api/", 1)[1]
        key = path.split("?")[0]
        body = json.loads(request.post_data) if request.method == "POST" and request.post_data else None
        calls.append((request.method, path, body))
        if key == "admin/partner/view":
            answer = partner_view(22 if "id=22" in path else 11)
        elif key.startswith("admin/partner/"):
            answer = partner_view(22)
        else:
            answer = known.get(key, {})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answer))

    page, errors = open_app(browser, "", api=api, dialog=lambda box: box.accept())
    admin_tiles(page)
    go(page, '[data-admin-section="partner"]')
    page.wait_for_selector("#partner-entry-form")
    assert ("GET", "admin/partner/view", None) in calls and "у него ровно доход бота" in page.inner_text(".partner-month")
    pick(page, "#partner-pick", "Второй · ID 22")
    page.wait_for_timeout(200)
    assert ("GET", "admin/partner/view?id=22", None) in calls and page.input_value("#partner-pick") == "22"
    pick(page, "#partner-month", "сентябрь 2026")
    page.fill("#partner-entry-value", "+250,5")
    page.fill("#partner-entry-note", "аванс")
    go(page, '#partner-entry-form [type="submit"]')
    assert calls[-1] == ("POST", "admin/partner/entry", {"id": 22, "month": "2026-09", "kind": "amount", "value": "+250.5", "note": "аванс"})
    go(page, 'details[data-fold="layout"] > summary')
    page.click('label:has(input[name="layout"][value="people"])')
    page.click('label:has(input[name="layout"][value="stock"])')
    go(page, '[data-action="partner-layout-save"]')
    assert calls[-1] == ("POST", "admin/partner/layout", {"id": 22, "hidden": ["stock"]})
    assert not errors
    page.close()


AUTODELETE = '[data-action="admin-autodelete"]'


def test_every_admin_sets_service_autodelete_on_the_admin_screen(browser):
    for role in ("", "&role=admin", "&role=partner"):
        page, errors = open_app(browser, f"demo=1{role}")
        admin_tiles(page)
        card = page.locator(".autodelete-card")
        assert card.count() == 1, role
        text = card.inner_text()
        assert "Автоудаление служебных сообщений" in text and "Технические уведомления и сообщения поддержки в вашем чате с ботом" in text
        assert page.eval_on_selector_all(AUTODELETE, "items => items.map(item => item.textContent)") == ["Выкл", "1 ч", "6 ч", "24 ч"]
        assert page.inner_text(f"{AUTODELETE}.selected") == "Выкл" and page.locator(f"{AUTODELETE}.selected").count() == 1
        assert not errors, role
        page.close()
    page, errors = open_app(browser, "demo=1&role=admin")
    admin_tiles(page)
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


def test_admin_confirmations_name_the_person_with_id(browser):
    asked = []
    page, errors = open_app(browser, "demo=1", dialog=lambda box: (asked.append(box.message), box.dismiss()))
    go(page, '[data-tab="admin"]')
    go(page, '[data-admin-section="people"]')
    go(page, '[data-admin-person="5000000001"]')
    page.click('[data-action="admin-role-on"]')
    page.wait_for_timeout(200)
    assert asked and "ID 5000000001" in asked[0] and "админом" in asked[0]
    page.close()
