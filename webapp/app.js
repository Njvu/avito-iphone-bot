(() => {
  'use strict';

  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  const devHost = location.protocol === 'file:' || ['localhost', '127.0.0.1', '[::1]', '::1'].includes(location.hostname) || /\.(test|localhost)$/.test(location.hostname);
  const demo = devHost && new URLSearchParams(location.search).get('demo') === '1';
  if (tg && tg.initData && /tgWebApp/.test(location.hash)) { try { history.replaceState(null, '', location.pathname + location.search); } catch (_) {} }
  const app = document.getElementById('app');
  const tabbar = document.getElementById('tabbar');
  const backButton = document.getElementById('back-button');
  const refreshButton = document.getElementById('refresh-button');
  const toastBox = document.getElementById('toast');
  const tabs = ['searches', 'market', 'stock', 'subscription', 'support', 'more', 'admin'];
  const LAYOUT_TABS = ['searches', 'market', 'stock', 'subscription', 'support'];
  const SECTION_FEATURE = { people: 'people', access: 'access', groups: 'groups', lab: 'lab', support: 'helpdesk', ops: 'ops', search: 'search' };
  const state = {
    tab: 'searches',
    route: null,
    me: null,
    options: null,
    searches: [],
    limit: 5,
    cityPick: false,
    market: null,
    marketModel: '',
    marketStorage: 128,
    marketCity: '',
    stock: null,
    stockFilter: 'all',
    deals: null,
    dealsPeriod: 'week',
    blocked: null,
    promo: 0,
    promoCode: '',
    offerOk: false,
    planCode: 'month',
    loading: true,
    demoData: null,
    support: null,
    supportTicket: null,
    supportError: '',
    supportBusy: false,
    supportDrafts: {},
    admin: { section: null, overview: null, people: null, query: '', filters: { status: '', city: '', promo: '', joined: '', sort: 'joined' }, person: null, sales: null, data: {}, busy: false, running: {}, gen: {}, errors: {} }
  };
  let toastTimer = 0;
  let enterTimer = 0;

  const e = value => String(value === undefined || value === null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const badgesHtml = badges => (badges || []).map(badge => `<span class="pill role-pill">${e(badge)}</span>`).join(' ');
  const number = value => Math.round(Number(value) || 0).toLocaleString('ru-RU');
  const money = value => `${number(value)} ₽`;
  const date = value => value ? new Date(value).toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }) : '—';
  const dateTime = value => value ? new Date(value).toLocaleString('ru-RU', { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' }) : '—';
  const gradeTitle = key => ((state.options.grades || []).find(grade => grade.key === key) || {}).title || key;
  const simTitle = key => ((state.options.sims || []).find(sim => sim.key === key) || {}).title || key;
  const storageTitle = value => Number(value) >= 1024 ? `${Number(value) / 1024} ТБ` : Number(value) ? `${value} ГБ` : 'любая память';
  const orDash = (value, suffix = '') => value === null || value === undefined || value === '' ? '—' : `${e(value)}${suffix}`;
  const moneyOrDash = value => value === null || value === undefined ? '—' : money(value);
  const signedMoney = value => (value < 0 ? '−' : '+') + money(Math.abs(value));
  const chartLabel = day => /^\d{4}-\d{2}$/.test(day) ? new Date(`${day}-01T12:00:00`).toLocaleDateString('ru-RU', { month: 'long', year: 'numeric' }) : /^\d{4}-\d{2}-\d{2}$/.test(day) ? date(`${day}T12:00:00`) : day;
  const nowPlus = hours => new Date(Date.now() + hours * 3600000).toISOString();
  const plural = (n, forms) => { const a = Math.abs(Math.trunc(Number(n) || 0)) % 100, b = a % 10; return forms[a > 10 && a < 20 ? 2 : b === 1 ? 0 : b > 1 && b < 5 ? 1 : 2]; };
  const DAYS = ['день', 'дня', 'дней'];
  const PROFIT_HINTS = { pct: 'например 10', rub: 'например 3000' };
  const SEARCH_DEFAULTS = { exclude_words: [], esim_only_ok: true, compare_market: true, mark_suspicious: true, skip_suspicious: false, send_photos: true, send_description: true, show_seller: true, price_drops: false, drop_depth: 250, drops_only: false, fresh_only: false };
  const MORE_SWITCHES = [['esim-only-ok', 'esim_only_ok', 'Присылать iPhone только с eSIM', 'Выключите, чтобы не получать телефоны, где есть только eSIM без слота под SIM-карту. Если про SIM ничего не сказано — объявление придёт.'], ['compare-market', 'compare_market', 'Сравнивать с рыночной ценой', 'Рыночная цена — свежая оценка Авито для этой модели, памяти и состояния. В посте будет строка «📊 На 12% ниже средней цены рынка (82 000 ₽)».'], ['mark-suspicious', 'mark_suspicious', 'Помечать подозрительно дешёвые', 'Если цена в 2,5 раза и больше ниже рыночной, в конце поста будет «⚠️ Подозрительно дёшево» — часто это обман, iCloud или брак.'], ['skip-suspicious', 'skip_suspicious', 'Не присылать подозрительно дешёвые', 'Такие объявления не придут совсем.'], ['send-photos', 'send_photos', 'Присылать фото', ''], ['send-description', 'send_description', 'Присылать описание', ''], ['show-seller', 'show_seller', 'Показывать продавца', '']];
  const MORE_NOTES = [['esim_only_ok', 'без только-eSIM'], ['compare_market', 'без сравнения с рынком'], ['mark_suspicious', 'без пометки подозрительных'], ['skip_suspicious', 'без подозрительных'], ['send_photos', 'без фото'], ['send_description', 'без описания'], ['show_seller', 'без продавца'], ['price_drops', 'снижения цены'], ['drops_only', 'только снижения']];
  const DROP_DEPTHS = [50, 150, 250, 500];
  const WORDS = { max: 20, min: 2, long: 30, text: 400 };
  const MAX_PRICE = 10000000;
  let previewTimer = 0, previewTurn = 0;
  const RENEWAL_CHECKS = 8;
  const MARKS = { '✅': '✓', '🟢': '●', '🔴': '○', '⛔': '○' };
  const neutral = text => String(text === undefined || text === null ? '' : text).replace(/(✅|🟢|🔴|⛔)\uFE0F?/gu, (_, mark) => MARKS[mark]);

  const demoCount = () => { const query = new URLSearchParams(location.search); const count = Number(query.get('searches')); return query.has('searches') && Number.isInteger(count) && count >= 0 ? count : query.get('plan') === 'search' ? 1 : 3; };
  const demoData = () => ({
    me: {
      id: 1, name: 'Демо-владелец', access: !['closed', 'blocked'].some(key => new URLSearchParams(location.search).get(key) === '1'), blocked: new URLSearchParams(location.search).get('blocked') === '1', closed_text: '', receives: new URLSearchParams(location.search).get('nosub') !== '1', paused: false, ttl: 0,
      today: 8, total: 247, quiet: { from: 23, to: 8 }, consent: { pd: new URLSearchParams(location.search).get('consent') !== '0' },
      sub: { status: 'paid', ends_at: nowPlus(24 * 18), days_left: 18, hours_left: 24 * 18 },
      limits: { searches: 1, cities: 1, note: 'Один поиск по вашему городу' }, trial: { available: true, hours: 48 }, sale_until: '2027-01-01T00:00:00', sales_open: true, payments_on: new URLSearchParams(location.search).get('nopay') !== '1', kassa: { on: new URLSearchParams(location.search).get('kassa') === '1', test: true }, sub_soon: new URLSearchParams(location.search).get('soon') === '1',
      plans: [
        { code: 'day', title: '1 день', days: 1, price: 49, old_price: null },
        { code: 'week', title: '1 неделя', days: 7, price: 149, old_price: null },
        { code: 'month', title: '1 месяц', days: 30, price: 349, old_price: 449 }
      ],
      plan_title: 'Поиск объявлений', plan_scope: 'один поиск по выбранному городу', city: 'krasnodar',
      referral: { link: 'https://t.me/demo_bot?start=ref_123', invited: 7, paid: 3, days: 3 },
      offer_url: 'https://example.com/offer', support: new URLSearchParams(location.search).get('blocked') !== '1', support_unread: 1, admin: new URLSearchParams(location.search).get('role') !== 'user', owner: !['admin', 'user'].includes(new URLSearchParams(location.search).get('role')),
      finance: !['admin', 'user', 'partner'].includes(new URLSearchParams(location.search).get('role')), partner: new URLSearchParams(location.search).get('role') === 'partner',
      ...(new URLSearchParams(location.search).get('role') === 'partner' ? { layout: { tabs: ['searches', 'market', 'stock', 'subscription', 'support'].filter(key => !(new URLSearchParams(location.search).get('hide') || '').split(',').includes(key)), admin: ['people', 'export', 'pause', 'access', 'groups', 'helpdesk', 'ops', 'search', 'lab'].filter(key => !(new URLSearchParams(location.search).get('hide') || '').split(',').includes(key)) } } : {}),
      badges: new URLSearchParams(location.search).get('role') === 'admin' ? ['Админ'] : new URLSearchParams(location.search).get('role') === 'partner' ? ['Владелец'] : ['Владелец', 'Разработчик']
    },
    admin: {
      overview: { search: { paused: false, browser: false, last_check_sec: 4, posts_hour: 6, posts_day: 71, blocks_hour: 9, account: true, captcha: false }, users: { total: 128, access: 56, paid: 41, trial: 12, free: 3, paused: 5, blocked: 3, expired: 2 }, support: { open: 2 }, money: { month: 38450, total: 112300, payments_month: 63 }, sales_open: false, payments_on: true, autodelete: { hours: 0, choices: [{ hours: 0, title: 'Выкл' }, { hours: 1, title: '1 ч' }, { hours: 6, title: '6 ч' }, { hours: 24, title: '24 ч' }] } },
      people: [
        { id: 5000000001, name: 'Тест-Альфа', username: 'demo_alpha', status: 'paid', cities: ['krasnodar'], promos: ['START'], ends_at: '2026-11-28T14:02:00', status_title: 'Подписка до 28.11 14:02', joined_at: '2026-10-29T12:00:00', seen_at: '2026-11-05T19:12:00' },
        { id: 5000000002, name: 'Тест-Бета', username: '', status: 'trial', cities: ['moskva'], promos: [], ends_at: '2026-11-06T21:40:00', status_title: 'Пробный до 06.11 21:40', joined_at: '2026-11-04T21:40:00', seen_at: '2026-11-05T18:01:00' },
        { id: 5000000003, name: 'Тест-Гамма', username: 'demo_gamma', status: 'ended', status_title: 'Подписка закончилась', joined_at: '2026-10-20T09:15:00', seen_at: '2026-11-01T10:00:00' },
        { id: 5000000004, name: 'Магазин «Телефончик»', username: 'shop', status: 'blocked', status_title: 'Заблокирован', joined_at: '2026-10-22T09:15:00', seen_at: '2026-10-23T10:00:00' }
      ],
      sales: { payment: { token_set: false, token_tail: '', env: false, on: true, sno: '', sno_options: ['usn_income', 'usn_income_outcome', 'esn', 'patent'] }, yookassa: { set: false, shop: '', tail: '', test: false, hook: 'https://example.com/api/yookassa' }, open: true, payments_on: true, trial_hours: 48, plans: [{ code: 'day', title: '1 день', days: 1, price: 49 }, { code: 'week', title: '1 неделя', days: 7, price: 159 }, { code: 'month', title: '1 месяц', days: 30, price: 299 }], plan_title: 'Поиск объявлений', promos: [{ code: 'START', percent: 20, max_uses: 100, uses: 37, ends_at: '2026-11-30T00:00:00', active: true }, { code: 'FRIENDS', percent: 10, max_uses: 0, uses: 12, ends_at: null, active: false }] }
    },
    options: {
      cities: [{ key: 'krasnodar', title: 'Краснодар' }, { key: 'moskva', title: 'Москва' }],
      models: ['12', '13', '13 Pro', '14 Pro', '15', '15 Pro', '16', '17 Pro'],
      storages: [64, 128, 256, 512, 1024, 2048],
      sims: [{ key: 'sim', title: 'SIM' }, { key: 'sim_esim', title: 'SIM + eSIM' }, { key: 'esim', title: 'eSIM' }, { key: 'dual', title: '2 SIM' }],
      grades: [{ key: 'fair', title: 'Удовлетворительное' }, { key: 'good', title: 'Хорошее' }, { key: 'excellent', title: 'Отличное' }],
      ttl: [{ minutes: 0, title: 'Не удалять' }, { minutes: 30, title: '30 минут' }, { minutes: 60, title: '1 час' }, { minutes: 480, title: '8 часов' }, { minutes: 720, title: '12 часов' }, { minutes: 1440, title: '24 часа' }]
    },
    searches: {
      items: [
        { id: 1, name: 'Тринадцатый для перепродажи', active: true, filters: { cities: ['krasnodar', 'moskva'], models: ['13', '13 Pro'], storages: [128, 256], price_min: 18000, price_max: 65000, profit_pct: 15, exclude_words: ['витрина', 'ремонт', 'копия'] } },
        { id: 2, name: 'Айфоны 14 Pro', active: true, filters: { cities: ['krasnodar'], models: ['14 Pro'], storages: [256], price_min: 45000, price_max: 90000, profit_rub: 7000, esim_only_ok: false, price_drops: true, drop_depth: 150 } },
        { id: 3, name: 'Запасной поиск', active: false, filters: { cities: ['moskva'], models: ['12'], storages: [128], price_min: 15000, price_max: 35000, profit_pct: 10, skip_suspicious: true, send_photos: false } }
      ].slice(0, demoCount()), limit: 1
    },
    market: {
      model: '15 Pro', storage: 128, storages: [128, 256, 512, 1024], city: 'krasnodar', city_title: 'Краснодар',
      updated: '2026-11-05', stale: false, conditions: ['Отличное', 'Хорошее', 'Удовлетворительное'],
      avito: [{ condition: 'Отличное', min: 49000, max: 54000, avg: 51500, updated: '2026-11-05', city: 'Краснодар' }, { condition: 'Хорошее', min: 45000, max: 50500, avg: 47750, updated: '2026-11-05', city: 'Краснодар' }, { condition: 'Удовлетворительное', min: 38000, max: 43000, avg: 40500, updated: '2026-11-05', city: 'Краснодар' }],
      history: [{ day: '2026-10-28', values: { 'Отличное': 52000, 'Хорошее': 48200, 'Удовлетворительное': 41000 } }, { day: '2026-10-29', values: { 'Отличное': 51800, 'Хорошее': 48000, 'Удовлетворительное': 40800 } }, { day: '2026-10-30', values: { 'Отличное': 51900, 'Хорошее': 47900, 'Удовлетворительное': 40500 } }, { day: '2026-10-31', values: { 'Отличное': 51500, 'Хорошее': 47600, 'Удовлетворительное': 40500 } }, { day: '2026-11-01', values: { 'Отличное': 51600, 'Хорошее': 47800, 'Удовлетворительное': 40700 } }, { day: '2026-11-02', values: { 'Отличное': 51400, 'Хорошее': 47500, 'Удовлетворительное': 40400 } }, { day: '2026-11-03', values: { 'Отличное': 51200, 'Хорошее': 47400, 'Удовлетворительное': 40200 } }, { day: '2026-11-04', values: { 'Отличное': 51500, 'Хорошее': 47700, 'Удовлетворительное': 40400 } }, { day: '2026-11-05', values: { 'Отличное': 51500, 'Хорошее': 47750, 'Удовлетворительное': 40500 } }],
      trend: { 'Отличное': { last: 51500, change: -500, days: 8 }, 'Хорошее': { last: 47750, change: -450, days: 8 }, 'Удовлетворительное': { last: 40500, change: -500, days: 8 } },
      others: [{ city: 'moskva', title: 'Москва', ref: { condition: 'Хорошее', min: 43500, max: 48500, avg: 46000, updated: '2026-11-05', city: 'Москва' } }]
    },
    stock: {
      items: [
        { id: 1, title: 'Синий красавчик', model: '13', storage_gb: 128, sim: 'sim_esim', grade: 'excellent', imei: '350766430875825', repairs: [{ id: 11, amount: 1200, comment: 'Замена АКБ', at: '2026-10-30T12:00:00' }], buy_price: 39000, extra_cost: 1200, status: 'stock', bought_at: '2026-10-29', sold_price: null, sold_at: null, note: 'Батарея 88%, коробка есть' },
        { id: 2, title: 'Прошлый флагман', model: '13 Pro', storage_gb: 256, sim: 'dual', grade: 'good', repairs: [{ id: 21, amount: 2500, comment: 'Расходы', at: '2026-11-02T12:00:00' }], buy_price: 56000, extra_cost: 2500, status: 'transit', bought_at: '2026-11-02', sold_price: null, sold_at: null, note: 'Жду доставку' },
        { id: 3, title: 'Белый 12-й', model: '12', storage_gb: 64, repairs: [{ id: 31, amount: 800, comment: 'Расходы', at: '2026-10-24T12:00:00' }], buy_price: 28000, extra_cost: 800, status: 'repair', bought_at: '2026-10-24', sold_price: null, sold_at: null, note: 'Замена стекла камеры' },
        { id: 4, title: 'Чёрный 14 Pro', model: '14 Pro', storage_gb: 256, repairs: [{ id: 41, amount: 1500, comment: 'Расходы', at: '2026-10-01T12:00:00' }], buy_price: 67000, extra_cost: 1500, status: 'sold', bought_at: '2026-10-01', sold_price: 79500, sold_at: '2026-10-18', note: '' }
      ], summary: { money: 126500, count: 3, market_value: 145000, market_count: 3, avg_days: 11, counts: { stock: 1, transit: 1, repair: 1, sold: 1, all: 4 } }
    },
    deals: {
      profit: 11000, count: 4, turnover: 288000, avg_profit: 2750, avg_days: 12, roi: 9.8,
      chart: [{ day: '29 окт', profit: 1800 }, { day: '30 окт', profit: 0 }, { day: '31 окт', profit: 4200 }, { day: '1 ноя', profit: 2500 }, { day: '2 ноя', profit: 0 }, { day: '3 ноя', profit: 2500 }, { day: '4 ноя', profit: 0 }],
      items: [{ title: 'Чёрный 14 Pro', model: '14 Pro', sold_price: 79500, profit: 11000, sold_at: '2026-10-18' }, { title: 'Розовый 13', model: '13', sold_price: 49900, profit: 3600, sold_at: '2026-10-27' }]
    },
    blocked: { items: [{ index: 1, title: 'Магазин «Телефончик»' }, { index: 2, title: 'Иван, рейтинг 3.8' }] }
  });
  const demoSupport = () => {
    const at = minutes => new Date(Date.now() - minutes * 60000).toISOString().slice(0, 19);
    const say = (id, mine, text, minutes, photo = false) => ({ id, mine, author: mine ? 'Вы' : 'Поддержка', text, photo: photo ? `/api/support/photo/${id}` : null, at: at(minutes) });
    return {
      limits: { text: 2000, photo_mb: 5, open: 3, hour: 10 },
      topics: [{ key: 'question', title: 'Вопрос' }, { key: 'refund', title: 'Возврат' }, { key: 'delete', title: 'Удаление данных' }],
      items: [
        { id: 14, topic: 'question', topic_title: 'Вопрос', status: 'answered', status_title: 'Есть ответ', created_at: at(300), updated_at: at(40), closed_at: null, unread: true,
          messages: [say(141, true, 'Оплатил месяц Про, а в приложении всё ещё Базовый. Скрин оплаты прикладываю.', 300, true), say(142, false, 'Спасибо, платёж нашли: Про включили и добавили сутки за ожидание.', 40)] },
        { id: 9, topic: 'question', topic_title: 'Вопрос', status: 'closed', status_title: 'Закрыто', created_at: at(4000), updated_at: at(3900), closed_at: at(3900), unread: false,
          messages: [say(91, true, 'Как добавить второй город в поиск?', 4000), say(92, false, 'Откройте поиск → Города и отметьте оба, объявления придут сразу.', 3950)] }
      ]
    };
  };

  function confirmBox(text) {
    return new Promise(resolve => { if (tg && tg.showConfirm) { try { tg.showConfirm(text, resolve); return; } catch (_) {} } resolve(window.confirm(text)); });
  }
  function askNumber(title) {
    return new Promise(resolve => {
      const box = document.createElement('div');
      box.className = 'ask-overlay';
      const card = document.createElement('form'); card.className = 'card ask-card';
      const label = document.createElement('h2'); label.textContent = title;
      const input = document.createElement('input'); input.className = 'input'; input.type = 'number'; input.min = '1'; input.inputMode = 'numeric';
      const row = document.createElement('div'); row.className = 'actions';
      const ok = document.createElement('button'); ok.className = 'button green'; ok.textContent = 'Готово';
      const no = document.createElement('button'); no.className = 'button secondary'; no.type = 'button'; no.textContent = 'Отмена';
      const finish = value => { box.remove(); resolve(value); };
      card.addEventListener('submit', event => { event.preventDefault(); finish(Number(input.value) || 0); });
      no.addEventListener('click', () => finish(0));
      row.append(ok, no); card.append(label, input, row); box.append(card); document.body.append(box); input.focus();
    });
  }
  function clone(value) { return JSON.parse(JSON.stringify(value)); }
  function toast(message) {
    toastBox.textContent = neutral(message);
    toastBox.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastBox.classList.remove('show'), 2800);
  }
  function haptic(type = 'light') {
    if (tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred) tg.HapticFeedback.impactOccurred(type);
  }
  function apiError(message) { toast(message || 'Не удалось выполнить запрос'); }
  const CONSENT_DOCS = [['Политика обработки персональных данных', '/privacy'], ['Согласие на обработку персональных данных', '/consent']];
  const CONSENT_TEXT = 'Принимаю согласие с политикой обработки персональных данных';
  const CONSENT_NEEDED = 'Чтобы продолжить, примите документы';
  let consentAsk = null;
  function askConsent() {
    if (consentAsk) return consentAsk;
    consentAsk = new Promise(resolve => {
      const box = document.createElement('div');
      box.className = 'ask-overlay consent-overlay';
      const docs = [...CONSENT_DOCS, ['Публичная оферта', '/oferta']].map(([title, href]) => `<li><a class="offer-link" href="${href}" target="_blank" rel="noopener">${e(title)}</a></li>`).join('');
      box.innerHTML = `<section class="card ask-card"><h2>Документы</h2><p class="muted">${e(CONSENT_NEEDED)}</p><ul class="consent-docs">${docs}</ul><label class="offer-check"><input type="checkbox" id="consent-pd"><span>${e(CONSENT_TEXT)}</span></label><div class="actions"><button type="button" class="button green" id="consent-ok" disabled>Принимаю</button><button type="button" class="button secondary" id="consent-no">Отмена</button></div></section>`;
      const check = box.querySelector('#consent-pd'); const ok = box.querySelector('#consent-ok'); const no = box.querySelector('#consent-no');
      const finish = value => { box.remove(); consentAsk = null; resolve(value); };
      check.addEventListener('change', () => { ok.disabled = !check.checked; });
      no.addEventListener('click', () => finish(false));
      ok.addEventListener('click', async () => {
        ok.disabled = true;
        try { const result = await send('/api/consent', { method: 'POST', body: JSON.stringify({ kinds: ['pd'] }) }); if (result.me) state.me = result.me; haptic(); finish(true); }
        catch (error) { ok.disabled = !check.checked; apiError(error.message); }
      });
      document.body.append(box);
    });
    return consentAsk;
  }
  async function consentGiven() {
    const known = state.me && state.me.consent;
    if (!known || known.pd) return true;
    const agreed = await askConsent();
    if (!agreed) toast(CONSENT_NEEDED);
    return agreed;
  }
  function setLoading(flag) { state.loading = flag; if (flag) app.innerHTML = '<div class="empty">Загружаем данные…</div>'; }

  async function request(path, options = {}) {
    try { return await send(path, options); } catch (error) {
      if (!error.consent || !(await askConsent())) throw error;
      return send(path, options);
    }
  }
  async function send(path, options = {}) {
    if (demo) return demoRequest(path, options);
    const headers = options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' };
    const initData = tg && tg.initData ? tg.initData : '';
    headers.Authorization = `tma ${initData}`;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), Math.min(Number(options.timeout) || 15000, 180000));
    let response;
    try {
      response = await fetch(path, { ...options, signal: controller.signal, headers: { ...headers, ...(options.headers || {}) } });
    } catch (_) {
      throw new Error('Нет связи с сервером, попробуйте ещё раз');
    } finally { clearTimeout(timer); }
    let body = null;
    try { body = await response.json(); } catch (_) { body = {}; }
    if (!response.ok) {
      const error = new Error(body.error || (response.status === 413 ? 'Файл слишком большой' : 'Ошибка сервера'));
      error.status = response.status;
      error.consent = response.status === 403 && body.consent === true;
      throw error;
    }
    return body;
  }

  function demoRequest(path, options = {}) {
    const method = options.method || 'GET';
    if (!state.demoData) state.demoData = demoData();
    const data = state.demoData;
    if (path === '/api/consent') { data.me.consent = { pd: true }; return Promise.resolve({ me: clone(data.me) }); }
    if (!data.me.consent.pd && method === 'POST' && /^\/api\/(stock|invoice|payment)$/.test(path)) { const error = new Error(CONSENT_NEEDED); error.status = 403; error.consent = true; return Promise.reject(error); }
    if (path === '/api/me') return Promise.resolve(clone(data.me));
    if (path === '/api/options') return Promise.resolve(clone(data.options));
    if (path === '/api/searches' && method === 'GET') return Promise.resolve(clone(data.searches));
    if (path.startsWith('/api/market') && method === 'GET') {
      const query = new URLSearchParams(path.split('?')[1] || ''); const market = clone(data.market);
      const city = data.options.cities.find(item => item.key === query.get('city')) || data.options.cities[0];
      const storage = market.storages.includes(Number(query.get('storage'))) ? Number(query.get('storage')) : market.storages[0];
      Object.assign(market, { model: query.get('model') || market.model, storage, city: city.key, city_title: city.title });
      market.avito.forEach(item => { item.city = city.title; });
      const ref = market.others[0].ref;
      market.others = data.options.cities.filter(item => item.key !== city.key).map(other => ({ city: other.key, title: other.title, ref: ref && { ...ref, city: other.title } }));
      return Promise.resolve(market);
    }
    if (path === '/api/stock' && method === 'GET') return Promise.resolve(clone(data.stock));
    if (path.startsWith('/api/deals') && method === 'GET') return Promise.resolve(clone(data.deals));
    if (path === '/api/blocked' && method === 'GET') return Promise.resolve(clone(data.blocked));
    let body = {};
    try { body = options.body ? JSON.parse(options.body) : {}; } catch (_) {}
    if (path === '/api/support') {
      if (!data.support) data.support = demoSupport();
      if (method === 'POST') {
        const form = options.body instanceof FormData ? options.body : null; const field = key => form ? form.get(key) : body[key];
        const now = new Date().toISOString().slice(0, 19); const photo = form && form.get('photo');
        let ticket = data.support.items.find(item => String(item.id) === String(field('ticket_id') || '') && item.status !== 'closed'); const fresh = !ticket;
        if (fresh) { ticket = { id: Math.max(0, ...data.support.items.map(item => item.id)) + 1, created_at: now, closed_at: null, messages: [] }; data.support.items.push(ticket); }
        ticket.messages.push({ id: Date.now(), mine: true, author: 'Вы', text: String(field('text') || '').trim(), photo: photo ? '/api/support/photo/1' : null, at: now });
        Object.assign(ticket, { status: 'open', status_title: 'Ждёт ответа', updated_at: now, unread: false });
        data.support.items.sort((a, b) => b.updated_at.localeCompare(a.updated_at));
        return Promise.resolve(clone({ ...data.support, ticket_id: ticket.id, new: fresh }));
      }
      return Promise.resolve(clone(data.support));
    }
    if (/^\/api\/support\/\d{1,9}\/seen$/.test(path)) {
      if (!data.support) data.support = demoSupport();
      const ticket = data.support.items.find(item => String(item.id) === path.split('/')[3]); if (ticket) ticket.unread = false;
      data.me.support_unread = data.support.items.filter(item => item.unread).length;
      return Promise.resolve({ unread: data.me.support_unread });
    }
    if (path.startsWith('/api/admin/')) {
      const sectionKey = path.split('?')[0].split('/')[3];
      const section = (window.ParserAdminSections || []).find(item => item.key === sectionKey);
      if (section && section.demo) {
        data.sections = data.sections || {}; data.sections[sectionKey] = data.sections[sectionKey] || {};
        const result = section.demo(path, method, body, data.sections[sectionKey]);
        return result instanceof Error ? Promise.reject(result) : Promise.resolve(clone(result === undefined ? { ok: true } : result));
      }
      const admin = data.admin; const route = path.split('?')[0]; const owner = !!data.me.owner; const finance = !!data.me.finance;
      const overview = () => { const { money: _money, sales_open: _open, payments_on: _on, ...rest } = admin.overview; return clone({ ...(finance ? admin.overview : rest), owner, ...(data.me.partner ? { income: demoIncome() } : {}) }); };
      const demoIncome = () => { const section = (window.ParserAdminSections || []).find(item => item.key === 'income'); data.sections = data.sections || {}; data.sections.income = data.sections.income || {}; const view = section ? section.demo('/api/admin/income/view', 'GET', null, data.sections.income) : null; return view && !(view instanceof Error) ? { title: view.title, month: view.month, month_title: view.month_title, amount: view.amount, as_of: view.as_of } : undefined; };
      if (route === '/api/admin/overview') return Promise.resolve(overview());
      if (route === '/api/admin/pause') { admin.overview.search.paused = !!body.paused; return Promise.resolve(overview()); }
      if (route === '/api/admin/autodelete') {
        const auto = admin.overview.autodelete;
        if (method !== 'POST') return Promise.resolve(clone(auto));
        const item = auto.choices.find(choice => choice.hours === body.hours);
        if (!item) return Promise.reject(new Error('Проверьте срок'));
        auto.hours = item.hours;
        return Promise.resolve(clone({ ...auto, result: item.hours ? `Служебные сообщения удалятся через ${item.title}` : 'Автоудаление служебных сообщений выключено' }));
      }
      if (!owner && route === '/api/admin/export') return Promise.reject(new Error('Только для владельцев из .env'));
      if (!finance && (route === '/api/admin/sales' || route === '/api/admin/payment' || route === '/api/admin/yookassa' || route.startsWith('/api/admin/promos') || (route === '/api/admin/people' && /[?&]promo=/.test(path)))) return Promise.reject(new Error('Только для главного владельца'));
      if (route === '/api/admin/export') return Promise.resolve({ ok: true });
      if (route === '/api/admin/people') {
        const q = (new URLSearchParams(path.split('?')[1] || '').get('q') || '').toLowerCase().replace('@', '');
        const params = new URLSearchParams(path.split('?')[1] || '');
        const promo = (params.get('promo') || '').toUpperCase(); const days = Number(params.get('joined')) || 0; const sort = params.get('sort') || 'joined';
        const bad = (key, allowed) => params.get(key) && !allowed.includes(params.get(key));
        if (bad('status', ['paid', 'trial', 'ended', 'member', 'expired', 'guest', 'admin', 'blocked']) || bad('city', data.options.cities.map(item => item.key)) || bad('joined', ['7', '30', '90']) || bad('sort', ['joined', 'seen', 'ends'])) return Promise.reject(new Error('Неверный фильтр'));
        const items = admin.people.filter(item => (!q || String(item.id) === q || item.name.toLowerCase().includes(q) || item.username.toLowerCase().includes(q))
          && (!params.get('status') || item.status === params.get('status'))
          && (!params.get('city') || (item.cities || []).includes(params.get('city'))) && (!promo || (item.promos || []).includes(promo))
          && (!days || Date.parse(item.joined_at) >= Date.now() - days * 86400000));
        const field = sort === 'seen' ? 'seen_at' : 'joined_at';
        const ends = item => (item.status === 'paid' || item.status === 'trial' ? item.ends_at : item.status === 'member' ? item.access_until : '') || '~';
        items.sort(sort === 'ends' ? (a, c) => ends(a).localeCompare(ends(c)) : (a, c) => c[field].localeCompare(a[field]));
        return Promise.resolve({ counts: admin.overview.users, found: items.length, items: clone(items) });
      }
      if (route.startsWith('/api/admin/people/')) {
        const item = admin.people.find(x => String(x.id) === route.split('/')[4]);
        if (!item) return Promise.reject(new Error('Не найдено'));
        if (method === 'POST' && route.endsWith('/forget')) { if (!owner) return Promise.reject(new Error('Только для владельцев из .env')); admin.people.splice(admin.people.indexOf(item), 1); return Promise.resolve({ result: 'Данные удалены. Сообщений в чате убрано: 3' }); }
        if (method === 'POST' && route.endsWith('/export')) return Promise.resolve({ result: 'Файл отправлен в личку' });
        if (method === 'POST' && route.endsWith('/forget-request')) {
          if (owner) return Promise.reject(new Error('Владелец удаляет данные сам: кнопка «Удалить все данные»'));
          if (item.forget_asked) return Promise.reject(new Error('Запрос уже отправлен владельцам'));
          item.forget_asked = true; return Promise.resolve({ result: 'Запрос отправлен владельцам' });
        }
        let result = '';
        if (method === 'POST' && !owner && ['open', 'open30', 'days', 'close', 'rev'].includes(body.action)) return Promise.reject(new Error('Только для владельцев из .env'));
        if (method === 'POST') {
          if (body.action === 'block' || body.action === 'unblock') { item.status = body.action === 'block' ? 'blocked' : 'guest'; item.status_title = body.action === 'block' ? 'Заблокирован' : 'Без доступа'; result = body.action === 'block' ? 'Заблокирован' : 'Блок снят'; }
          else if (body.action === 'rev') { item.status = 'ended'; item.status_title = 'Подписка закончилась'; result = 'Подписка забрана'; }
          else if (/^g\d+$/.test(body.action)) { item.status = 'paid'; item.status_title = `Подписка до ${new Date(Date.now() + Number(body.action.slice(1)) * 86400000).toLocaleDateString('ru-RU')}`; result = item.status_title; }
          else if (body.action === 'close') { item.status = 'guest'; item.status_title = 'Без доступа'; result = 'Доступ закрыт'; }
          else {
            const days = body.action === 'open30' ? 30 : body.action === 'days' ? body.days : 0;
            const base = item.status === 'member' && item.access_until ? Math.max(Date.now(), Date.parse(item.access_until)) : Date.now();
            item.access_until = days ? new Date(base + days * 86400000).toISOString().slice(0, 19) : null;
            item.status = 'member'; item.status_title = item.access_until ? `С доступом до ${dayTime(item.access_until)}` : 'С доступом навсегда';
            result = `Доступ открыт ${item.access_until ? `до ${dayTime(item.access_until)}` : 'навсегда'}`;
          }
        }
        const person = { ...clone(item), role: item.status === 'member' ? 'tester' : 'guest', onboarded: true, paused: false, admin: item.status === 'admin', sub_active: item.status === 'paid' || item.status === 'trial', trial_used: true, ends_at: nowPlus(24 * 20), payments: 3, paid_rub: 2047, finds: 214, searches: 2 };
        if (!finance) { delete person.trial_used; delete person.payments; delete person.paid_rub; }
        if (!owner) { person.grant_left = 23; person.grant_frees = null; }
        return Promise.resolve(method === 'POST' ? { result, person } : person);
      }
      if (route === '/api/admin/sales' && method === 'POST') {
        if (body.open !== undefined) admin.sales.open = body.open;
        if (body.trial_hours !== undefined) admin.sales.trial_hours = body.trial_hours;
        (body.prices || []).forEach(item => { const plan = admin.sales.plans.find(x => x.code === item.plan); if (plan) plan.price = item.rub; });
      }
      if (route === '/api/admin/yookassa') { const kassa = body.remove ? { set: false, shop: '', tail: '', test: false, hook: 'https://example.com/api/yookassa' } : { set: true, shop: body.shop, tail: String(body.secret || '').slice(-4), test: String(body.secret || '').startsWith('test_'), hook: 'https://example.com/api/yookassa' }; admin.sales.yookassa = kassa; return Promise.resolve(clone({ result: body.remove ? 'Ключ ЮKassa убран' : 'Ключ ЮKassa сохранён', yookassa: kassa })); }
      if (route === '/api/admin/payment') { const pay = admin.sales.payment || {}; if (body.remove) Object.assign(pay, { token_set: false, token_tail: '', on: false }); else { if (body.token) Object.assign(pay, { token_set: true, token_tail: body.token.slice(-4), on: true }); if (body.sno !== undefined) pay.sno = body.sno; } admin.sales.payment = pay; return Promise.resolve(clone({ result: body.remove ? 'Ключ оплаты убран' : 'Сохранено', payment: pay })); }
      if (route === '/api/admin/promos') admin.sales.promos.push({ code: body.code.toUpperCase(), percent: body.percent || 0, days: body.gift_days || 0, max_uses: body.max_uses, uses: 0, ends_at: body.days ? nowPlus(body.days * 24) : null, active: true });
      if (route.startsWith('/api/admin/promos/')) { const promo = admin.sales.promos.find(x => x.code === decodeURIComponent(route.split('/')[4])); if (promo) promo.active = false; }
      return Promise.resolve(clone(admin.sales));
    }
    if (path === '/api/forget-me') return Promise.resolve({ result: 'Заявка принята. Данные будут удалены не позже чем через 10 дней', created: true });
    if (path === '/api/pause') { data.me.paused = !!body.paused; return Promise.resolve({}); }
    if (path === '/api/ttl') { data.me.ttl = Number(body.minutes); return Promise.resolve({}); }
    if (path === '/api/city') { data.me.city = body.city; return Promise.resolve({}); }
    if (path === '/api/quiet') { data.me.quiet = body.from !== null ? { from: body.from, to: body.to } : null; return Promise.resolve({}); }
    if (path === '/api/trial') { data.me.trial.available = false; data.me.sub = { status: 'trial', ends_at: nowPlus(data.me.trial.hours), days_left: 2, hours_left: data.me.trial.hours }; return Promise.resolve({ ends_at: data.me.sub.ends_at }); }
    if (path === '/api/promo') { return Promise.resolve({ percent: body.code === 'IPHONE' ? 15 : 0 }); }
    if (path === '/api/promo/redeem') { if (String(body.code || '').toUpperCase() !== 'GIFT7') return Promise.reject(new Error('Промокод не подходит или уже использован')); const ends = new Date(Date.now() + 7 * 86400000).toISOString().slice(0, 19); data.me = { ...data.me, access: true, sub: { ...(data.me.sub || {}), status: 'manual', ends_at: ends, days_left: 7, hours_left: 168 } }; return Promise.resolve({ result: 'Промокод активирован: подписка на 7 дней', me: clone(data.me) }); }
    if (path === '/api/payment') return body.offer === true ? Promise.resolve({ url: 'https://yoomoney.ru/checkout/payments/v2/contract?orderId=demo' }) : Promise.reject(new Error('Примите условия оферты'));
    if (path === '/api/invoice') return body.offer === true ? Promise.resolve({ link: 'https://t.me/$demo-invoice' }) : Promise.reject(new Error('Примите условия оферты'));
    if (path === '/api/searches/preview') { const f = body.filters || {}; return Promise.resolve({ week: (f.models || []).length ? 9 * f.models.length : 120 }); }
    if (path.startsWith('/api/searches/') && path.endsWith('/active')) {
      const id = Number(path.split('/')[3]); const item = data.searches.items.find(x => x.id === id); if (item) item.active = !!body.active; return Promise.resolve({});
    }
    const ownCities = filters => (data.me.limits.cities === 1 && data.me.city ? { ...filters, cities: [data.me.city] } : filters);
    if (path === '/api/searches' && method === 'POST') { if (data.searches.items.length >= data.searches.limit) return Promise.reject(new Error('Доступен один поиск — измените текущий')); const item = { id: Date.now(), name: body.name || `Поиск ${data.searches.items.length + 1}`, active: true, filters: ownCities(body.filters) }; data.searches.items.push(item); return Promise.resolve(item); }
    if (path.startsWith('/api/searches/') && method === 'PUT') { const id = Number(path.split('/')[3]); const item = data.searches.items.find(x => x.id === id); if (item) Object.assign(item, body, { filters: ownCities(body.filters) }); return Promise.resolve(item || {}); }
    if (path.startsWith('/api/searches/') && method === 'DELETE') { const id = Number(path.split('/')[3]); data.searches.items = data.searches.items.filter(x => x.id !== id); return Promise.resolve({}); }
    if (path.startsWith('/api/blocked/') && method === 'DELETE') { const index = Number(path.split('/')[3]); data.blocked.items = data.blocked.items.filter(x => x.index !== index); return Promise.resolve({}); }
    if (path === '/api/stock' && method === 'POST') { const item = { ...body, id: Date.now(), extra_cost: 0, repairs: [], bought_at: new Date().toISOString(), sold_price: null, sold_at: null }; data.stock.items.unshift(item); return Promise.resolve(item); }
    if (path.startsWith('/api/stock/') && path.endsWith('/sell')) { const id = Number(path.split('/')[3]); const item = data.stock.items.find(x => x.id === id); if (item) { item.status = 'sold'; item.sold_price = Number(body.price); item.sold_at = new Date().toISOString(); } return Promise.resolve({}); }
    if (path.startsWith('/api/stock/') && path.endsWith('/unsell')) { const id = Number(path.split('/')[3]); const item = data.stock.items.find(x => x.id === id); if (item) { item.status = 'stock'; item.sold_price = null; item.sold_at = null; } return Promise.resolve({}); }
    if (path.startsWith('/api/stock/') && method === 'PUT') { const id = Number(path.split('/')[3]); const item = data.stock.items.find(x => x.id === id); if (item) Object.assign(item, body, { status: item.status === 'sold' ? 'sold' : body.status || 'stock' }); return Promise.resolve({}); }
    if (path.includes('/repairs')) { const id = Number(path.split('/')[3]); const item = data.stock.items.find(x => x.id === id); if (item) { item.repairs = item.repairs || []; if (method === 'POST') item.repairs.push({ id: Date.now(), amount: Number(body.amount), comment: body.comment || '', at: new Date().toISOString() }); else item.repairs = item.repairs.filter(r => String(r.id) !== path.split('/')[5]); item.extra_cost = item.repairs.reduce((s, r) => s + r.amount, 0); } return Promise.resolve({ ok: true }); }
    if (path.startsWith('/api/stock/') && method === 'DELETE') { const id = Number(path.split('/')[3]); data.stock.items = data.stock.items.filter(x => x.id !== id); return Promise.resolve({}); }
    return Promise.resolve({});
  }

  async function loadBase() {
    if (!demo && !(tg && tg.initData)) { location.replace('/info'); return; }
    setLoading(true);
    try {
      const [me, options] = await Promise.all([request('/api/me'), request('/api/options')]);
      state.me = me; state.options = options;
      document.getElementById('admin-tab').hidden = !me.admin; document.getElementById('support-tab').hidden = !me.support; tabbar.classList.toggle('with-admin', !!me.admin); supportBadge();
      if (!me.access) { state.loading = false; render(); startGo(); return; }
      applyLayout();
      const searches = shownTab('searches') ? await request('/api/searches') : { items: [], limit: 0 };
      state.searches = searches.items || []; state.limit = limitOf(searches.limit, me.limits.searches);
      if (!me.admin && state.tab === 'admin') state.tab = 'searches';
      const first = (state.searches.find(item => item.active) || state.searches[0] || {}).filters || {};
      if (!state.marketModel) state.marketModel = (first.models || []).find(model => options.models.includes(model)) || (options.models.includes('15 Pro') ? '15 Pro' : options.models[0]);
      if (!state.marketCity) state.marketCity = options.cities.some(city => city.key === me.city) ? me.city : (first.cities || []).find(key => options.cities.some(city => city.key === key)) || (options.cities[0] || {}).key || '';
      state.loading = false; render(); startGo();
    } catch (error) { state.loading = false; app.innerHTML = `<div class="card"><h2>Не получилось загрузить приложение</h2><p class="muted">${e(error.message)}</p><button class="button block" data-action="refresh">Повторить</button></div>`; }
  }
  function marketPath() { return `/api/market?model=${encodeURIComponent(state.marketModel)}&storage=${state.marketStorage}&city=${encodeURIComponent(state.marketCity)}`; }
  async function fetchMarket() { state.market = await request(marketPath()); state.marketStorage = state.market.storage; state.marketCity = state.market.city; }
  async function loadMarket() {
    app.querySelectorAll('.market-body').forEach(card => card.classList.add('busy'));
    try { await fetchMarket(); } catch (error) {
      if (state.market) { state.marketModel = state.market.model; state.marketStorage = state.market.storage; state.marketCity = state.market.city; }
      apiError(error.message);
    }
    if (state.tab === 'market' && !state.route) render();
  }
  async function loadTabData(tab) {
    try {
      if (tab === 'market' && !state.market) await fetchMarket();
      if (tab === 'stock' && !state.stock) state.stock = await request('/api/stock');
      if (tab === 'more' && !state.blocked) state.blocked = await request('/api/blocked');
      if (tab === 'admin' && state.me && state.me.admin) await loadAdmin();
      if (tab === 'support') await loadSupport();
      state.loadError = '';
    } catch (error) { state.loadError = error.message; apiError(error.message); }
    render();
  }
  async function switchTab(tab) {
    if (!tabs.includes(tab) || !shownTab(tab)) return;
    haptic(); state.route = null; state.tab = tab; state.cityPick = false;
    document.querySelectorAll('.tab-button').forEach(button => button.classList.toggle('active', button.dataset.tab === tab));
    await loadTabData(tab);
  }
  function actionButton(label, action, extra = '', className = 'button') { return `<button type="button" class="${className}" data-action="${e(action)}" ${extra}>${e(label)}</button>`; }
  function statusLabel(status) { return ({ stock: 'В наличии', transit: 'В пути', repair: 'Ремонт', sold: 'Продан' })[status] || status; }
  function statusClass(status) { return ({ stock: 'green', transit: 'blue', repair: '', sold: 'red' })[status] || ''; }
  function freeAccess(sub) { return sub.status === 'tester' || sub.status === 'admin'; }
  function paidSub(sub) { return !!sub && !freeAccess(sub) && sub.status !== 'none'; }
  function underDay(sub) { return !!sub && sub.hours_left !== undefined && sub.hours_left !== null && Number(sub.hours_left) < 24; }
  function leftText(sub) {
    if (underDay(sub)) return Number(sub.hours_left) <= 1 ? 'меньше часа' : `${Number(sub.hours_left)} ч`;
    const days = Number(sub.days_left) || 0;
    return `${days} ${plural(days, DAYS)}`;
  }
  function loadingBox(title) {
    if (state.loadError) return `<section class="card empty"><p>${e(state.loadError)}</p><button type="button" class="button" data-action="refresh">Повторить</button></section>`;
    return `<div class="empty">Загружаем ${e(title)}…</div>`;
  }
  function enhanceSelects() {
    app.querySelectorAll('select.select').forEach(select => {
      if (select.dataset.ready) return;
      select.dataset.ready = '1';
      select.hidden = true;
      const box = document.createElement('div'); box.className = 'pick';
      const head = document.createElement('button'); head.type = 'button'; head.className = 'select pick-head';
      const label = document.createElement('span'); head.append(label);
      const list = document.createElement('div'); list.className = 'pick-list'; list.hidden = true;
      const show = () => { label.textContent = select.selectedOptions[0] ? select.selectedOptions[0].textContent : ''; };
      [...select.options].forEach(option => {
        const item = document.createElement('button'); item.type = 'button'; item.className = 'pick-item'; item.textContent = option.textContent;
        if (option.selected) item.classList.add('selected');
        item.addEventListener('click', () => {
          select.value = option.value; show(); list.hidden = true; box.classList.remove('open');
          list.querySelectorAll('.pick-item').forEach(x => x.classList.toggle('selected', x === item));
          select.dispatchEvent(new Event('change', { bubbles: true }));
        });
        list.append(item);
      });
      head.addEventListener('click', event => {
        event.stopPropagation();
        const open = list.hidden;
        document.querySelectorAll('.pick-list').forEach(x => { x.hidden = true; x.parentElement.classList.remove('open'); });
        list.hidden = !open; box.classList.toggle('open', open);
      });
      show(); box.append(head, list); select.after(box);
    });
  }
  function animateScreen() {
    const view = state.route || state.tab;
    if (state.view === view) return;
    state.view = view;
    app.classList.remove('enter');
    void app.offsetWidth;
    app.classList.add('enter');
    clearTimeout(enterTimer);
    enterTimer = setTimeout(() => app.classList.remove('enter'), 1100);
  }
  function render() {
    if (state.loading || !state.me) return;
    animateScreen();
    backButton.hidden = !state.route;
    if (tg && tg.BackButton) { if (state.route) tg.BackButton.show(); else tg.BackButton.hide(); }
    if (state.route) tabbar.style.display = 'none'; else tabbar.style.display = 'grid';
    if (!state.me.access && !supportRoute()) { tabbar.style.display = 'none'; if (state.route === 'closed-sub' && !state.me.blocked) { app.innerHTML = `<h1 class="screen-title">Подписка</h1>${promoRedeemCard(false)}`; return; } const closed = String(state.me.closed_text || '').trim(); const blocked = !!state.me.blocked; const body = closed ? `<p class="muted closed-text">${e(closed)}</p>` : `${blocked ? '' : '<p class="muted">Скоро запустимся. Сейчас бот работает по приглашению.</p>'}<p class="tiny">Ваш ID: ${e(state.me.id)}</p>`; app.innerHTML = `<section class="card"><div class="brand-mark">⌁</div><h1 class="screen-title">${blocked ? 'Доступ закрыт' : 'Бот в разработке'}</h1>${body}${blocked ? '' : `<div class="actions">${actionButton('Подписка', 'closed-sub', '', 'button block')}</div>`}${state.me.support ? `<div class="actions">${actionButton('Написать в поддержку', 'support', '', 'button secondary block')}</div>` : ''}</section>`; return; }
    if (state.route === 'search-editor') { if (state.me.city) renderSearchEditor(); else renderEditorCity(); }
    else if (state.route === 'stock-editor') renderStockEditor();
    else if (state.route === 'deals') renderDeals();
    else if (state.route === 'blocked') renderBlocked();
    else if (state.route === 'stock-detail') renderStockDetail();
    else if (state.route === 'admin-person') renderAdminPerson();
    else if (state.route === 'admin-section') renderAdminSection();
    else if (state.route === 'support') renderSupport();
    else if (state.route === 'support-thread') renderSupportThread();
    else if (state.tab === 'admin') renderAdmin();
    else if (state.tab === 'searches') renderSearches();
    else if (state.tab === 'market') renderMarket();
    else if (state.tab === 'stock') renderStock();
    else if (state.tab === 'subscription') renderSubscription();
    else if (state.tab === 'support') renderSupport();
    else renderMore();
    enhanceSelects();
    loadPhotos();
  }
  function limitOf(value, fallback) { return value === null || (value === undefined && fallback === null) ? Infinity : value || fallback || 5; }
  function cityLock() { const me = state.me || {}; return me.limits && me.limits.cities === 1 && me.city ? me.city : ''; }
  function cityTitle(key) { return ((state.options.cities || []).find(city => city.key === key) || {}).title || key; }
  function searchOrder() { return [...state.searches].sort((a, b) => Number(a.id) - Number(b.id)); }
  function workingSearches() { return searchOrder().filter(item => item.active).slice(0, state.limit); }
  function mainSearch() { return workingSearches()[0] || searchOrder()[0] || null; }
  function capital(text) { const value = String(text || ''); return value.charAt(0).toUpperCase() + value.slice(1); }
  function modelsText(f) { const models = f.models || []; return models.length ? `iPhone ${models.slice(0, 3).join(', ')}${models.length > 3 ? ` и ещё ${models.length - 3}` : ''}` : 'Все модели'; }
  function storagesText(f) { return (f.storages || []).map(storageTitle).join(', ') || 'Любая память'; }
  function searchPills(f, lock) {
    const pills = [[modelsText(f), true], [storagesText(f), false]];
    if (!lock && (f.cities || []).length) pills.unshift([(f.cities || []).map(cityTitle).join(', '), false]);
    searchParts(f).forEach((part, index) => pills.push([capital(part), !index]));
    return `<ul class="search-pills" aria-label="Настройки поиска">${pills.map(([text, strong]) => `<li class="search-pill${strong ? ' strong' : ''}">${e(text)}</li>`).join('')}</ul>`;
  }
  function renderEditorCity() {
    app.innerHTML = `<section class="card"><h1 class="screen-title">Выберите город</h1><p class="muted">Город нужен, чтобы искать объявления и показывать рынок. Его можно сменить позже.</p><div class="chips city-choices" role="group" aria-label="Выбор города">${(state.options.cities || []).map(city => `<button type="button" class="chip" data-action="set-city" data-city="${e(city.key)}">${e(city.title)}</button>`).join('')}</div></section>`;
  }
  function cityBlockHtml(me) {
    const open = !!state.cityPick; const title = me.city ? cityTitle(me.city) : '';
    const hint = me.limits && me.limits.note ? me.limits.note : 'Подставляется в новые поиски и во вкладку «Рынок»';
    const choices = open ? `<div class="chips city-choices" id="city-choices" role="group" aria-label="Выбор города">${(state.options.cities || []).map(city => `<button type="button" class="chip${city.key === me.city ? ' selected' : ''}" data-action="set-city" data-city="${e(city.key)}" aria-pressed="${city.key === me.city}">${e(city.title)}</button>`).join('')}</div>` : '';
    return `<section class="card search-city wide"><div class="search-city-row"><span class="city-mark" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M12 21s-6.5-5.7-6.5-11a6.5 6.5 0 0 1 13 0c0 5.3-6.5 11-6.5 11Z"/><circle cx="12" cy="10" r="2.3"/></svg></span><div class="search-city-text"><div class="search-city-name">${title ? `Ваш город — <strong>${e(title)}</strong>` : 'Город не выбран'}</div><div class="tiny">${e(hint)}</div></div>${actionButton(open ? 'Готово' : title ? 'Сменить' : 'Выбрать', 'city-pick', `aria-expanded="${open}"${open ? ' aria-controls="city-choices"' : ''} aria-label="${open ? 'Закрыть выбор города' : title ? 'Сменить город' : 'Выбрать город'}"`, 'button secondary small')}</div>${choices}</section>`;
  }
  function searchStateHtml(me, item) {
    const [title, note] = !me.receives ? ['Нет подписки', 'объявления не приходят'] : me.paused ? ['На паузе', 'объявления не приходят'] : !item.active ? ['Выключен', 'включите, чтобы объявления приходили'] : ['Работает', 'присылаем свежие объявления'];
    const on = me.receives && !me.paused && item.active;
    return `<div class="search-state${on ? '' : ' off'}"><span class="status-dot${on ? '' : ' off'}"></span><span><strong>${title}</strong> · ${note}</span></div>`;
  }
  function renderSearches() {
    const me = state.me; const lock = cityLock(); const main = mainSearch();
    const working = new Set(workingSearches().map(item => item.id));
    const subscribe = me.receives || me.sub_soon ? '' : actionButton('Оформить подписку', 'go-subscription', '', main ? 'button green' : 'button secondary block');
    const mainCard = main ? `<section class="card search-main${main.active ? '' : ' is-off'}" data-search="${e(main.id)}"><div class="search-main-head"><div class="search-main-title"><span class="overline">Ваш поиск</span><h2>${e(main.name)}</h2></div><label class="switch"><input type="checkbox" data-action="toggle-search" data-id="${e(main.id)}" ${main.active ? 'checked' : ''} aria-label="${e(`Присылать находки поиска «${main.name}»`)}"><span></span></label></div>${searchStateHtml(me, main)}${searchPills(main.filters || {}, lock)}<div class="actions search-main-actions">${subscribe}${actionButton('Изменить', 'edit-search', `data-id="${e(main.id)}" aria-label="${e(`Изменить поиск «${main.name}»`)}"`, 'button secondary')}</div>${state.searches.length < state.limit ? '<button class="add-button" data-action="new-search">＋ Добавить поиск</button>' : ''}</section>`
      : `<section class="card search-start"><div class="search-mark" aria-hidden="true"><svg viewBox="0 0 48 48"><circle cx="18" cy="22" r="10"/><path d="m25.5 29.5 10 10"/><path d="M12.6 20.6a5.6 5.6 0 0 1 4.2-4.2"/><path d="M20.6 7.2A15 15 0 0 1 32.8 19.4"/><path d="M23.4 2.2A20.5 20.5 0 0 1 37.8 16.6" stroke-opacity=".5"/></svg></div>${me.receives ? `<h2>Создайте свой поиск</h2><p class="muted">Выберите модель, память и цену — свежие объявления с Авито придут в чат, как только появятся.</p>${actionButton('Создать поиск', 'new-search', '', 'button green block')}` : `<h2>Поиск по подписке</h2><p class="muted">Поиск объявлений доступен по подписке. Рынок, склад и поддержка работают без неё.</p>${actionButton('Оформить подписку', 'go-subscription', '', 'button green block')}`}</section>`;
    const subStat = paidSub(me.sub) ? (underDay(me.sub) ? `<div class="stat"><strong>${Number(me.sub.hours_left) <= 1 ? '&lt;1' : e(me.sub.hours_left)}</strong><span>ч подписки</span></div>` : `<div class="stat"><strong>${e(me.sub.days_left || 0)}</strong><span>${plural(me.sub.days_left || 0, DAYS)} подписки</span></div>`) : '';
    const finds = `<section class="card find-card"><div class="row"><h2>Находки</h2>${actionButton(me.paused ? 'Продолжить' : 'Пауза', 'toggle-pause', `aria-label="${me.paused ? 'Снова присылать объявления' : 'Поставить объявления на паузу'}"`, 'button secondary small')}</div><div class="stats find-stats"><div class="stat"><strong>${e(me.today)}</strong><span>сегодня</span></div><div class="stat"><strong>${e(me.total)}</strong><span>всего</span></div>${subStat}</div></section>`;
    const others = searchOrder().filter(item => !main || item.id !== main.id);
    const extras = others.length ? `<section class="card search-extras wide"><div class="row"><h2>Другие поиски</h2><span class="pill">${e(others.length)}</span></div><p class="tiny search-extras-note">${state.limit === 1 ? 'Работает один поиск' : `Работает до ${e(state.limit)} поисков`}. Остальные сохранены, но объявления по ним не приходят.</p><div class="list extra-list">${others.map(item => { const f = item.filters || {}; const live = working.has(item.id); return `<article class="extra-item${live ? '' : ' is-off'}" data-search="${e(item.id)}"><div class="extra-text"><strong>${e(item.name)}</strong><div class="search-meta">${e([modelsText(f), storagesText(f), searchParts(f)[0]].join(' · '))}</div></div><span class="pill ${live ? 'search-live' : 'search-over'}">${live ? 'работает' : 'не работает'}</span><div class="extra-actions">${actionButton('Открыть', 'edit-search', `data-id="${e(item.id)}" aria-label="${e(`Открыть поиск «${item.name}»`)}"`, 'button secondary small')}${actionButton('Удалить', 'delete-search', `data-id="${e(item.id)}" aria-label="${e(`Удалить поиск «${item.name}»`)}"`, 'button red small')}</div></article>`; }).join('')}</div></section>` : '';
    app.innerHTML = `<section class="hero"><img class="hero-logo" src="logo.webp" alt="iPhone Finder"><p class="hero-quote">Вы ищете. Мы находим первыми.</p></section>${cityBlockHtml(me)}${mainCard}${finds}${extras}`;
  }

  function choiceChips(list, selected, action, all) {
    const values = (selected || []).map(String);
    const allChip = all ? `<button type="button" class="chip ${values.length ? '' : 'selected'}" data-chip-all="${e(action)}">${e(all)}</button>` : '';
    return `<div class="chips" data-chip-group="${e(action)}">${allChip}${(list || []).map(item => `<button type="button" class="chip ${values.includes(String(item.key)) ? 'selected' : ''}" data-chip-value="${e(item.key)}" data-chip-action="${e(action)}">${e(item.title)}</button>`).join('')}</div>`;
  }
  function switchRow(id, title, hint, checked, disabled = false) {
    return `<div class="switch-row${disabled ? ' muted' : ''}"><div><strong>${e(title)}</strong>${hint ? `<div class="tiny">${e(hint)}</div>` : ''}</div><label class="switch"><input id="${e(id)}" type="checkbox" aria-label="${e(title)}" ${checked ? 'checked' : ''}${disabled ? ' disabled' : ''}><span></span></label></div>`;
  }
  function newSearch() {
    return { id: null, name: '', filters: { cities: state.me && state.me.city ? [state.me.city] : (state.options.cities || []).map(city => city.key), models: [], storages: [], price_min: null, price_max: null, ...SEARCH_DEFAULTS, exclude_words: [] } };
  }
  function renderSearchEditorNow() {
    const item = state.editor || state.editingSearch || newSearch(); const lock = cityLock();
    const f = { ...(item.filters || {}), ...(lock ? { cities: [lock] } : {}) };
    const profitPct = f.profit_pct !== undefined && f.profit_pct !== null && f.profit_pct !== '';
    const profitRub = f.profit_rub !== undefined && f.profit_rub !== null && f.profit_rub !== '';
    const mode = f.profitMode || (profitRub ? 'rub' : 'pct');
    const advanced = profitPct || profitRub;
    const more = { ...SEARCH_DEFAULTS, ...f, exclude_words: Array.isArray(f.exclude_words) ? f.exclude_words : [] };
    const models = state.options.models.map(model => ({ key: model, title: model }));
    const storages = state.options.storages.map(storage => ({ key: storage, title: storageTitle(storage) }));
    app.innerHTML = `<h1 class="screen-title">${item.id ? 'Изменить поиск' : 'Новый поиск'}</h1><form class="card search-form" id="search-form">`
      + `<div class="tiny field-hint">Приходят только объявления не старше 24 часов.</div>`
      + `<div class="field"><label for="search-name">Название</label><input class="input" id="search-name" name="name" maxlength="40" value="${e(item.name)}" placeholder="Необязательно, например «13 Pro на продажу»"></div>`
      + (lock ? `<div class="city-fixed">Город: <strong>${e(cityTitle(lock))}</strong> · сменить в «Ещё → Мой город»</div>` : `<span class="section-label">Города</span>${choiceChips(state.options.cities, f.cities, 'city', '')}`)
      + `<span class="section-label">Модели</span>${choiceChips(models, f.models, 'model', 'Все модели')}`
      + `<span class="section-label">Память</span>${choiceChips(storages, f.storages, 'storage', 'Любая')}`
      + `<span class="section-label">Цена, ₽</span><div class="form-grid"><input class="input" id="price-min" type="number" min="0" inputmode="numeric" value="${e(f.price_min ?? '')}" placeholder="от — не важно" aria-label="Цена от"><input class="input" id="price-max" type="number" min="0" inputmode="numeric" value="${e(f.price_max ?? '')}" placeholder="до — не важно" aria-label="Цена до"></div><div class="tiny field-hint">Пустое поле не учитывается.</div><div class="tiny field-hint" id="search-preview" aria-live="polite"></div>`
      + `<details class="more-settings" ${advanced ? 'open' : ''}><summary>Дополнительно</summary>`
      + `<span class="section-label">Выгода</span><div class="tiny field-hint">Выгода — насколько цена ниже средней цены рынка (середины оценки Авито). Пусто — приходят все объявления в рынке и ниже, то есть не дороже верхней оценки.</div><div class="inline-controls"><div class="segmented" id="profit-mode"><button type="button" data-profit-mode="pct" class="${mode === 'pct' ? 'selected' : ''}">%</button><button type="button" data-profit-mode="rub" class="${mode === 'rub' ? 'selected' : ''}">₽</button></div><input class="input" id="profit-value" type="number" min="0"${mode === 'pct' ? ' max="90"' : ''} inputmode="numeric" value="${e(profitPct ? f.profit_pct : profitRub ? f.profit_rub : '')}" placeholder="${PROFIT_HINTS[mode]}" aria-label="Выгода"></div>`
      + `</details>${moreSettingsHtml(more)}<div class="actions">${actionButton('Сохранить', 'save-search', '', 'button green')} ${item.id ? actionButton('Удалить', 'delete-search', `data-id="${e(item.id)}"`, 'button red') : actionButton('Отмена', 'back', '', 'button secondary')}</div></form>`;
    state.editor = { ...item, filters: { ...more, cities: [...(f.cities || [])], models: [...(f.models || [])], storages: [...(f.storages || [])], exclude_words: [...more.exclude_words], profitMode: mode } };
  }
  function moreSettingsHtml(f) {
    const drops = f.price_drops === true; const depth = DROP_DEPTHS.includes(Number(f.drop_depth)) ? Number(f.drop_depth) : SEARCH_DEFAULTS.drop_depth;
    const changed = f.exclude_words.length > 0 || Object.keys(SEARCH_DEFAULTS).some(key => key !== 'exclude_words' && f[key] !== SEARCH_DEFAULTS[key]);
    return `<details class="more-settings" id="extra-settings" ${changed ? 'open' : ''}><summary>Ещё настройки</summary>`
      + `<span class="section-label">Слова-исключения</span><input class="input" id="exclude-words" maxlength="${WORDS.text}" value="${e(f.exclude_words.join(', '))}" placeholder="например: витрина, ремонт, копия" aria-label="Слова-исключения"><div class="tiny field-hint" style="margin-top:6px">Если слово есть в названии или описании, объявление не придёт. Через запятую.</div>`
      + MORE_SWITCHES.map(([id, key, title, hint]) => switchRow(id, title, hint, f[key] === true)).join('')
      + switchRow('price-drops', '📉 Старые объявления со сниженной ценой', 'Новые объявления приходят, только если им не больше 5 минут. Включите, чтобы получать и старые — когда продавец снизил цену: «цена снижена с … до …» и пометка «старое объявление». Проверка раз в 15 минут.', drops)
      + `<div class="drop-depth${drops ? '' : ' muted'}"><span class="section-label">Сколько объявлений смотреть</span><div class="segmented" id="drop-depth" role="group" aria-label="Сколько объявлений смотреть">${DROP_DEPTHS.map(n => `<button type="button" data-drop-depth="${n}" class="${n === depth ? 'selected' : ''}" aria-pressed="${n === depth}"${drops ? '' : ' disabled'}>${n}</button>`).join('')}</div><div class="tiny field-hint" style="margin-top:6px">Работает, когда включено «Ловить снижение цены». Обычно хватает 250.</div></div>`
      + switchRow('drops-only', 'Только снижения', 'Новые объявления по этому поиску приходить не будут — только подешевевшие.', drops && f.drops_only === true, !drops)
      + '</details>';
  }
  function readWords(raw) {
    const words = [];
    String(raw || '').split(/[,;\n]/).map(word => word.toLowerCase().replace(/ё/g, 'е').split(/\s+/).filter(Boolean).join(' ')).forEach(word => { if (word && !words.includes(word)) words.push(word); });
    return words;
  }
  function syncDrops() {
    const on = document.getElementById('price-drops').checked; const only = document.getElementById('drops-only');
    document.querySelectorAll('[data-drop-depth]').forEach(button => { button.disabled = !on; });
    document.querySelector('.drop-depth').classList.toggle('muted', !on);
    if (!on) only.checked = false;
    only.disabled = !on; only.closest('.switch-row').classList.toggle('muted', !on);
  }
  function setDropDepth(depth) {
    state.editor.filters.drop_depth = depth;
    document.querySelectorAll('[data-drop-depth]').forEach(button => { const on = Number(button.dataset.dropDepth) === depth; button.classList.toggle('selected', on); button.setAttribute('aria-pressed', String(on)); });
  }
  function renderSearchEditor() { renderSearchEditorNow(); enhanceSelects(); loadPreview(); }
  const cityIn = city => ({ 'Краснодар': 'в Краснодаре', 'Москва': 'в Москве' })[city] || `в г. ${city}`;
  function evalScale(market) {
    const ranges = market.avito || [];
    if (!ranges.length) return '<div class="empty">Авито пока не даёт оценку для этой модели и памяти</div>';
    const points = ranges.flatMap(item => [item.min, item.max]);
    const low = Math.min(...points), high = Math.max(...points), pad = (high - low) * .1 || high * .05 || 1;
    const from = low - pad, span = high + pad - from;
    const pos = value => (value - from) / span * 100;
    const rows = ranges.map(item => `<div class="scale-row"><div class="row"><span class="scale-name">${e(item.condition)}${item.city && item.city !== market.city_title ? `<em>${e(item.city)}</em>` : ''}${item.updated && market.updated && item.updated < market.updated ? `<em>от ${e(date(item.updated))}</em>` : ''}</span><span class="scale-sum"><strong>${number(item.min)} – ${money(item.max)}</strong><small>ср. ${money(item.avg)}</small></span></div><div class="scale-track"><i class="scale-bar" style="left:${pos(item.min).toFixed(2)}%;width:${(pos(item.max) - pos(item.min)).toFixed(2)}%"></i><i class="scale-mid" style="left:${pos(item.avg).toFixed(2)}%"></i></div></div>`).join('');
    return `<div class="scale">${rows}</div>`;
  }
  const chartLines = { 'Отличное': 'chart-line-1', 'Хорошее': 'chart-line-2', 'Удовлетворительное': 'chart-line-3' };
  function trendText(items, condition, trend) {
    if (!trend) { const known = items.filter(item => item.values[condition]); return known.length ? ` · ${money(known[known.length - 1].values[condition])}` : ''; }
    return ` · ${money(trend.last)} · ${trend.change ? `${trend.change < 0 ? '↓' : '↑'}${money(Math.abs(trend.change))}` : 'без изменений'} за ${trend.days} дн.`;
  }
  function marketChart(items, conditions, trend) {
    const shown = conditions.filter(condition => items.some(item => item.values[condition]));
    if (!shown.length) return '<div class="empty">История появится после следующих обновлений базы Авито</div>';
    if (items.length < 2) return `<div class="empty">Пока одна оценка — ${e(date(items[0].day).replace(/\.$/, ''))}. Линия появится после следующего обновления</div>`;
    const width = 440, height = 150, padX = 12, padY = 18;
    const all = items.flatMap(item => shown.map(condition => item.values[condition]).filter(Boolean));
    const spread = (Math.max(...all) - Math.min(...all)) * .14 || Math.max(...all) * .05 || 1;
    const min = Math.min(...all) - spread, max = Math.max(...all) + spread;
    const y = value => height - padY - (value - min) / (max - min) * (height - padY * 2);
    const offset = day => (Date.parse(day) - Date.parse(items[0].day)) / 864e5;
    const span = offset(items[items.length - 1].day) || 1;
    const x = day => padX + offset(day) / span * (width - padX * 2);
    const lines = shown.map(condition => {
      const points = items.filter(item => item.values[condition]).map(item => `${x(item.day).toFixed(1)},${y(item.values[condition]).toFixed(1)}`);
      const dots = points.map(point => { const [cx, cy] = point.split(','); return `<circle class="chart-dot ${chartLines[condition]}" cx="${cx}" cy="${cy}" r="3"/>`; }).join('');
      return `<polyline class="chart-line ${chartLines[condition]}" points="${points.join(' ')}"/>${dots}`;
    }).join('');
    const legend = `<div class="legend">${shown.map(condition => `<span><i class="legend-line ${chartLines[condition]}"></i>${e(condition)}${e(trendText(items, condition, (trend || {})[condition]))}</span>`).join('')}</div>`;
    return `<svg class="chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="Средняя цена Авито по дням">${lines}</svg><div class="row tiny chart-days"><span>${e(date(items[0].day))}</span><span>${e(date(items[items.length - 1].day))}</span></div>${legend}`;
  }
  function renderMarket() {
    const market = state.market;
    if (!market) { app.innerHTML = loadingBox('рынок'); return; }
    const storages = market.storages && market.storages.length ? market.storages : state.options.storages || [];
    const cities = state.options.cities || [];
    const borrowed = (market.avito || []).find(item => item.city && item.city !== market.city_title);
    const states = (market.avito || []).map(item => item.condition);
    const basis = states.length === 1 ? `Авито оценил только состояние «${e(states[0])}» — бот сравнивает с этой оценкой все объявления. ` : !states.includes('Хорошее') && states.includes('Отличное') ? 'Оценки «Хорошее» у Авито нет — хорошие объявления бот сравнивает с «Отличным». ' : '';
    const others = (market.others || []).map(item => `<button type="button" class="market-other" data-market-city="${e(item.city)}"><span><strong>${e(item.title)}</strong><small>${item.ref ? `«${e(item.ref.condition)}» ${number(item.ref.min)} – ${money(item.ref.max)}${item.ref.city && item.ref.city !== item.title ? ` · как ${e(cityIn(item.ref.city))}` : ''}` : 'Оценки Авито нет'}</small></span></button>`).join('');
    const head = `<h1 class="screen-title">Рынок</h1><section class="card wide market-head"><div class="market-pickers"><select class="select" id="market-model" aria-label="Модель">${(state.options.models || []).map(model => `<option value="${e(model)}" ${model === market.model ? 'selected' : ''}>iPhone ${e(model)}</option>`).join('')}</select><select class="select" id="market-storage" aria-label="Память">${storages.map(storage => `<option value="${e(storage)}" ${Number(storage) === Number(market.storage) ? 'selected' : ''}>${e(storageTitle(storage))}</option>`).join('')}</select></div>${cities.length > 1 ? `<div class="segmented">${cities.map(city => `<button type="button" data-market-city="${e(city.key)}" class="${city.key === market.city ? 'selected' : ''}">${e(city.title)}</button>`).join('')}</div>` : ''}</section>`;
    if (!(market.storages || []).length) { app.innerHTML = `${head}<section class="card market-body"><div class="empty">Авито ещё не оценил iPhone ${e(market.model)}. База цен обновляется каждую ночь</div></section>`; return; }
    app.innerHTML = `${head}<section class="card market-body"><div class="row market-card-head"><h2>Оценка Авито</h2>${market.updated ? `<span class="pill">обновлено ${e(date(market.updated))}</span>` : ''}</div>${evalScale(market)}<p class="tiny market-note">${market.stale ? 'Свежей оценки Авито за двое суток нет — показываем последнюю за неделю. ' : ''}${borrowed ? `Где Авито не даёт цену по городу, берём ${e(borrowed.city)}, как и в поиске. ` : ''}${basis}Выгоду бот считает от средней цены рынка («ср.») для состояния объявления. Без фильтра выгоды приходят все объявления в рынке и ниже.</p></section><section class="card market-body"><div class="row market-card-head"><h2>Цена Авито по дням</h2><span class="pill">${e(market.city_title)}</span></div>${marketChart(market.history || [], market.conditions || [], market.trend)}<p class="tiny market-note">Средняя оценка Авито на каждый день.${states.some(state => state !== 'Удовлетворительное') ? ' «Удовлетворительное» только для справки — объявления бот с ним не сравнивает.' : ''}</p></section>${others ? `<section class="card market-body market-others-card"><h2 class="market-title">${(market.others || []).length > 1 ? 'Другие города' : 'Другой город'}</h2><div class="market-others">${others}</div></section>` : ''}`;
  }
  function renderStock() {
    if (!state.stock) { app.innerHTML = loadingBox('склад'); return; }
    const summary = state.stock.summary || { counts: {} }; const statuses = [['all', 'Все'], ['stock', 'В наличии'], ['transit', 'В пути'], ['repair', 'Ремонт'], ['sold', 'Продан']];
    const filtered = state.stock.items.filter(item => state.stockFilter === 'all' || item.status === state.stockFilter);
    app.innerHTML = `<h1 class="screen-title">Склад</h1><section class="card wide"><div class="stock-summary"><div class="stat"><strong>${money(summary.money)}</strong><span>денег в товаре</span></div><div class="stat"><strong>${e(summary.count)}</strong><span>${plural(summary.count, ['товар', 'товара', 'товаров'])}</span></div><div class="stat"><strong>${moneyOrDash(summary.market_value)}</strong><span>${summary.market_count < summary.count ? `по рынку · оценено ${e(summary.market_count)} из ${e(summary.count)}` : 'если продать по рынку'}</span></div><div class="stat"><strong>${e(summary.avg_days)} дн.</strong><span>в среднем лежит</span></div></div></section><div class="segmented" style="margin-bottom:14px"><button data-action="stock-tab" class="${state.route === 'deals' ? '' : 'selected'}">Склад</button><button data-action="deals">Сделки</button></div><div class="filter-scroll">${statuses.map(([key, title]) => `<button class="chip ${state.stockFilter === key ? 'selected' : ''}" data-stock-filter="${e(key)}">${e(title)} <span>${e(summary.counts[key] || 0)}</span></button>`).join('')}</div><section class="list" style="margin-top:10px">${filtered.length ? filtered.map(stockItemHtml).join('') : '<div class="card empty">В этом разделе пока пусто</div>'}</section><button class="fab" data-action="new-stock" aria-label="Добавить товар">＋</button>`;
  }
  function stockItemHtml(item) {
    return `<article class="stock-item"><div class="row"><div class="row" style="justify-content:flex-start"><div class="stock-thumb">📱</div><div><strong>${e(item.title)}</strong><div class="search-meta">${item.model ? `iPhone ${e(item.model)} · ${e(storageTitle(item.storage_gb))}${item.sim ? ` · ${e(simTitle(item.sim))}` : ''}${item.grade ? ` · ${e(gradeTitle(item.grade).toLowerCase())}` : ''}` : 'другой товар'}</div></div></div><span class="pill ${statusClass(item.status)}">${e(statusLabel(item.status))}</span></div><div class="row" style="margin-top:11px"><span class="muted">Покупка ${money(item.buy_price)}${item.extra_cost ? ` · ремонт ${money(item.extra_cost)}` : ''}</span><span class="tiny">${e(date(item.bought_at))}</span></div>${item.imei ? `<div class="tiny" style="margin-top:6px">IMEI ${e(item.imei)}</div>` : ''}${item.note ? `<div class="tiny" style="margin-top:8px">${e(item.note)}</div>` : ''}<div class="actions">${actionButton('Изменить', 'edit-stock', `data-id="${e(item.id)}"`, 'button secondary small')}${item.status === 'sold' ? actionButton('Вернуть в продажу', 'unsell-stock', `data-id="${e(item.id)}"`, 'button small') : actionButton('Продал', 'sell-stock', `data-id="${e(item.id)}"`, 'button green small')}${actionButton('Удалить', 'delete-stock', `data-id="${e(item.id)}"`, 'button red small')}</div></article>`;
  }
  function renderStockEditor() {
    const item = state.editingStock || { id: null, title: '', model: '', storage_gb: 0, sim: '', grade: '', imei: '', repairs: [], buy_price: '', extra_cost: '', status: 'stock', note: '' };
    app.innerHTML = `<h1 class="screen-title">${item.id ? 'Изменить товар' : 'Новый товар'}</h1><form class="card" id="stock-form"><div class="field"><label for="stock-title">Название</label><input class="input" id="stock-title" name="title" value="${e(item.title)}" required placeholder="Например, Синий красавчик"></div><div class="field"><label for="stock-model">Модель</label><select class="select" id="stock-model" name="model"><option value="">Другой товар</option>${state.options.models.map(model => `<option ${model === item.model ? 'selected' : ''}>${e(model)}</option>`).join('')}</select></div><div class="form-grid"><div class="field"><label for="stock-storage">Память</label><select class="select" id="stock-storage" name="storage_gb"><option value="0">—</option>${state.options.storages.map(storage => `<option value="${e(storage)}" ${Number(storage) === Number(item.storage_gb) ? 'selected' : ''}>${e(storageTitle(storage))}</option>`).join('')}</select></div><div class="field"><label for="stock-price">Цена покупки</label><input class="input" id="stock-price" name="buy_price" type="number" value="${e(item.buy_price)}" required></div></div><div class="field"><span class="field-label" id="stock-sim-label">SIM</span><div class="segmented sim-choice" role="radiogroup" aria-labelledby="stock-sim-label">${(state.options.sims || []).map(sim => `<label class="${sim.key === item.sim ? 'selected' : ''}"><input type="radio" name="sim" value="${e(sim.key)}" ${sim.key === item.sim ? 'checked' : ''}><span>${e(sim.title)}</span></label>`).join('')}</div></div><div class="field"><span class="field-label" id="stock-grade-label">Состояние</span><div class="segmented sim-choice grade-choice" role="radiogroup" aria-labelledby="stock-grade-label">${(state.options.grades || []).map(grade => `<label><input type="radio" name="grade" value="${e(grade.key)}" ${grade.key === item.grade ? 'checked' : ''}><span>${e(grade.title)}</span></label>`).join('')}</div></div><div class="field"><label for="stock-imei">IMEI</label><input class="input" id="stock-imei" name="imei" inputmode="numeric" maxlength="20" autocomplete="off" value="${e(item.imei || '')}" placeholder="15 цифр, необязательно"></div>${item.status === 'sold' ? `<div class="field"><label for="stock-sold-price">Цена продажи</label><input class="input" id="stock-sold-price" name="sold_price" type="number" min="0" inputmode="numeric" value="${e(item.sold_price)}" required><div class="tiny" style="margin-top:6px">Дата продажи останется прежней</div></div>` : `<div class="field"><label for="stock-status">Статус</label><select class="select" id="stock-status" name="status"><option value="stock" ${item.status === 'stock' ? 'selected' : ''}>В наличии</option><option value="transit" ${item.status === 'transit' ? 'selected' : ''}>В пути</option><option value="repair" ${item.status === 'repair' ? 'selected' : ''}>Ремонт</option></select></div>`}<div class="field"><label for="stock-note">Заметка</label><textarea class="input" id="stock-note" name="note" rows="3">${e(item.note)}</textarea></div><div class="actions">${actionButton('Сохранить', 'save-stock', '', 'button green')}${actionButton('Отмена', 'back', '', 'button secondary')}</div></form>${repairCard(item)}`;
  }
  function barChart(items, step) {
    if (!items.length) return '<div class="empty">Сделок за этот период нет</div>';
    const width = 440, height = 145, pad = 14, values = items.map(item => Number(item.profit) || 0), split = values.some(value => value < 0);
    const max = Math.max(...values.map(Math.abs), 1), base = split ? 72 : height - pad, room = split ? 52 : 105, gap = (width - pad * 2) / items.length;
    return `<svg class="chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="${step === 'month' ? 'Прибыль по месяцам' : 'Прибыль по дням'}"><path class="chart-grid" d="M14 30H426M14 72H426M14 114H426"/>${split ? `<path class="chart-zero" d="M14 ${base}H426"/>` : ''}${items.map((item, index) => { const value = values[index]; const size = (Math.abs(value) / max) * room; return `<rect class="chart-bar${value < 0 ? ' loss' : ''}" x="${pad + index * gap + gap * .2}" y="${value < 0 ? base : base - size}" width="${gap * .6}" height="${size}" rx="5"><title>${e(chartLabel(item.day))}: ${e(value ? signedMoney(value) : money(0))}</title></rect>`; }).join('')}</svg>`;
  }
  function renderDeals() {
    const deals = state.deals;
    if (!deals) { app.innerHTML = loadingBox('сделки'); return; }
    app.innerHTML = `<h1 class="screen-title">Сделки</h1><div class="segmented" style="margin-bottom:14px"><button data-action="stock-tab">Склад</button><button class="selected">Сделки</button></div><div class="segmented"><button data-period="week" class="${state.dealsPeriod === 'week' ? 'selected' : ''}">Неделя</button><button data-period="month" class="${state.dealsPeriod === 'month' ? 'selected' : ''}">Месяц</button><button data-period="all" class="${state.dealsPeriod === 'all' ? 'selected' : ''}">Всё</button></div><section class="card" style="margin-top:14px"><div class="tiny">Чистая прибыль</div><div class="market-number profit${deals.profit < 0 ? ' loss' : ''}">${deals.profit < 0 ? signedMoney(deals.profit) : money(deals.profit)}</div><div class="row" style="margin-top:12px"><span>${e(deals.count)} ${plural(deals.count, ['сделка', 'сделки', 'сделок'])}</span><span>${money(deals.turnover)} оборот</span></div></section><section class="card"><h2>${deals.step === 'month' ? 'По месяцам' : 'По дням'}</h2>${barChart(deals.chart || [], deals.step)}</section><section class="card"><div class="stats"><div class="stat"><strong>${deals.avg_profit < 0 ? signedMoney(deals.avg_profit) : moneyOrDash(deals.avg_profit)}</strong><span>в среднем с телефона</span></div><div class="stat"><strong>${orDash(deals.avg_days, ' дн.')}</strong><span>от покупки до продажи</span></div><div class="stat"><strong>${money(deals.turnover)}</strong><span>оборот</span></div><div class="stat"><strong>${orDash(deals.roi, '%')}</strong><span>к вложенному</span></div></div></section><section class="card"><h2>Продажи</h2><div class="list">${(deals.items || []).map(item => { const profit = Number(item.profit) || 0; const loss = profit < 0 ? ' loss' : ''; return `<div class="sale-item${loss}"><div class="row"><div><strong>${e(item.title)}</strong><div class="search-meta">${item.model ? `iPhone ${e(item.model)}` : 'другой товар'} · ${e(date(item.sold_at))}</div></div><strong class="profit${loss}">${signedMoney(profit)}</strong></div><div class="tiny" style="margin-top:7px">Продано за ${money(item.sold_price)}</div></div>`; }).join('') || '<div class="empty">Продаж пока нет</div>'}</div></section>`;
  }
  function statusCardHtml(me, payable) {
    const sub = me.sub || {}; const ended = sub.status === 'none' && !!sub.ended_at;
    const title = sub.status === 'none' ? (ended ? `${sub.ended_trial ? 'Пробный период закончился' : 'Подписка закончилась'} ${dateTime(sub.ended_at)}` : 'Подписка не активна') : sub.status === 'tester' ? (sub.ends_at ? `Доступ по приглашению до ${dateTime(sub.ends_at)}` : 'Доступ по приглашению') : sub.status === 'admin' ? 'Вы админ' : `${sub.status === 'trial' ? 'Пробный период' : 'Подписка'} до ${dateTime(sub.ends_at)}`;
    const note = sub.status === 'none' ? (payable ? (ended ? 'Фильтры сохранены. Продлите, чтобы снова получать объявления.' : 'Оформите доступ к новым находкам.') : `${ended ? 'Фильтры сохранены. ' : ''}Есть промокод на дни — введите его ниже.`) : sub.status === 'tester' ? (sub.ends_at ? `Осталось ${leftText(sub)}. Продлить доступ можно через поддержку.` : 'Админ открыл вам доступ: все функции работают, платить не нужно.') : sub.status === 'admin' ? 'Все функции открыты, подписка не нужна.' : `Осталось ${leftText(sub)}`;
    return `<section class="card status-card"><div class="status-main"><span class="status-dot ${sub.status === 'none' ? 'off' : ''}"></span>${e(title)}</div><p class="muted">${e(note)}</p>${me.trial && me.trial.available && !me.sub_soon ? actionButton(`Попробовать бесплатно ${e(me.trial.hours)} ч`, 'trial', '', 'button green block') : ''}</section>`;
  }
  function saleText(iso) { const until = new Date(iso); return `Акция до ${until.getDate()} ${['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'][until.getMonth()]}`; }
  function renderSubscription() {
    if (state.me.sub_soon) { renderSoon(); return; }
    const me = state.me; const sub = me.sub || {}; const plans = (me.plans || []).filter(option => option.price); const plan = plans.find(option => option.code === state.planCode) || plans[0]; if (plan) state.planCode = plan.code; const full = plan ? plan.price : 0; const price = state.promo ? Math.max(1, Math.round(full * (100 - state.promo) / 100)) : full;
    const planButtons = plans.map(option => { const value = option.price; return `<button type="button" class="price-option ${state.planCode === option.code ? 'selected' : ''}" data-plan-code="${e(option.code)}"><span><strong>${e(option.title)}</strong><br>${money(value / option.days)} в день</span><span class="price-now">${option.old_price > value ? `<s class="price-old">${money(option.old_price)}</s>` : ''}<strong>${money(value)}</strong>${option.old_price > value ? `<em class="price-cut">−${Math.round((option.old_price - value) / option.old_price * 100)}%</em>` : ''}</span></button>`; }).join('');
    const closed = !me.sales_open || !plan;
    const statusCard = statusCardHtml(me, !closed);
    const renewing = sub.status === 'paid' || sub.status === 'manual'; const until = plan ? new Date(Math.max(Date.now(), paidSub(sub) && Date.parse(sub.ends_at) || 0) + plan.days * 86400000) : null;
    const kassa = me.kassa || {}; const lock = state.offerOk ? '' : 'disabled style="pointer-events:none"'; const verb = renewing ? 'Продлить' : 'Оплатить';
    const testNote = (me.payments_on && me.test_payments) || (kassa.on && kassa.test);
    const kassaMain = kassa.test ? `<button class="button purple block pay-button" data-action="kassa-pay" data-method="" ${lock}>${verb} через ЮKassa — ${money(price)}</button><p class="tiny">В тестовом магазине ЮKassa нет СБП — на странице оплаты выберите карту.</p>` : `<button class="button purple block pay-button" data-action="kassa-pay" data-method="sbp" ${lock}>${verb} через СБП — ${money(price)}</button>`;
    const kassaCardButton = kassa.test ? '' : `<button class="button secondary block pay-button" data-action="kassa-pay" data-method="" ${lock}>Картой и другими способами</button>`;
    const payButtons = kassa.on ? `${kassaMain}${me.payments_on ? `<button class="button secondary block pay-button" id="invoice-button" data-action="invoice" ${lock}>${verb} картой — ${money(price)}</button>` : kassaCardButton}` :`<button class="button purple block pay-button" id="invoice-button" data-action="invoice" ${lock}>${renewing ? `Продлить — ${money(price)}` : `Оплатить ${money(price)}`}</button>`;
    const plansCard = closed ? '' : `<section class="card"><h2>${e(me.plan_title)}</h2><p class="muted">Все функции бота</p><span class="section-label">Срок</span>${me.sale_until ? `<p class="sale-note">${e(saleText(me.sale_until))}</p>` : ''}<div class="price-list">${planButtons}</div><div class="field" style="margin-top:14px"><label for="promo-code">Промокод на скидку</label><div class="inline-controls"><input class="input" id="promo-code" value="${e(state.promoCode)}" placeholder="Введите код"><button class="button secondary small" data-action="promo">Применить</button></div>${state.promo ? `<div class="tiny" style="margin-top:6px">Скидка ${e(state.promo)}% применена</div>` : ''}</div><label class="offer-check"><input type="checkbox" id="offer-ok" ${state.offerOk ? 'checked' : ''}><span>С условиями <a class="offer-link" href="/oferta" target="_blank" rel="noopener">публичной оферты</a> ознакомлен и согласен</span></label>${testNote ? '<p class="test-note">🧪 Тестовый режим: оплата пробная, деньги не спишутся, подписка не включится.</p>' : ''}<div class="offer-gate pay-buttons" data-action="invoice-gate">${payButtons}</div><p class="tiny until-note">Подписка будет до ${e(dateTime(until))}</p><p class="bottom-note">Новая оплата продлевает срок от даты окончания. Автоматических списаний нет. Отказ и возврат — по разделу 6 оферты.</p></section>`;
    const referralCard = `<section class="card referral"><h2>Приведи друга</h2><p>Друг перейдёт по вашей ссылке и оплатит подписку от недели без промокода — вам обоим <strong>+${e(me.referral.days)} ${plural(me.referral.days, DAYS)}</strong></p><div class="stats"><div class="stat"><strong>${e(me.referral.invited)}</strong><span>приглашено</span></div><div class="stat"><strong>${e(me.referral.paid)}</strong><span>оплатили</span></div></div><div class="referral-code">${e(me.referral.link)}</div><div class="actions">${actionButton('Отправить другу', 'share-referral', '', 'button')} ${actionButton('Скопировать', 'copy-referral', '', 'button secondary')}</div></section>`;
    const offer = me.offer_url ? `<p class="bottom-note wide"><a href="${e(me.offer_url)}" target="_blank" rel="noopener">Оферта</a></p>` : '';
    app.innerHTML = `<h1 class="screen-title">Подписка</h1>${closed ? `<div class="notice">Оплата скоро появится</div>${statusCard}${promoRedeemCard(false)}${referralCard}` : `<div class="col">${statusCard}${plansCard}</div><div class="col">${promoRedeemCard(true)}${referralCard}</div>`}${offer}`;
  }
  function promoRedeemCard(payable) {
    if (state.me.admin) return '';
    return `<form class="card" id="promo-redeem-form"><h2>Промокод на дни подписки</h2><div class="inline-controls"><input class="input" id="promo-redeem" maxlength="30" placeholder="КОД" aria-label="Промокод на дни подписки" autocomplete="off" autocapitalize="characters" spellcheck="false"><button type="submit" class="button small">Активировать</button></div><div class="tiny" style="margin-top:8px">Дни подписки добавятся сразу${payable ? '. Промокод на скидку вводится при оплате' : ''}</div></form>`;
  }
  async function redeemPromo(form) {
    const input = form.querySelector('#promo-redeem'); const code = input.value.trim();
    if (!code) return toast('Введите промокод');
    return guarded(form.querySelector('[type="submit"]'), 'promo-redeem', async () => {
      try { const result = await request('/api/promo/redeem', { method: 'POST', body: JSON.stringify({ code }) }); state.me = result.me; tabbar.classList.toggle('with-admin', !!state.me.admin); if (state.route === 'closed-sub' && state.me.access) { state.route = null; state.tab = 'subscription'; } toast(result.result); haptic(); render(); }
      catch (error) { apiError(error.message); }
    });
  }
  function renderSoon() {
    app.innerHTML = `<h1 class="screen-title">Подписка</h1>${statusCardHtml(state.me, false)}<section class="card soon-card"><div class="soon-mark">Скоро</div><h2>Оплата скоро появится</h2><p class="muted">Сейчас бот работает по приглашению. Когда оплата откроется, здесь появятся тарифы, пробный период и «Приведи друга».</p></section>${promoRedeemCard(false)}`;
  }
  async function saveQuiet(source) {
    const enabled = document.getElementById('quiet-toggle').checked;
    if (!enabled && source !== 'quiet-toggle') return;
    const from = Number(document.getElementById('quiet-from').value); const to = Number(document.getElementById('quiet-to').value);
    if (enabled && from === to) { toast('Начало и конец должны отличаться'); return; }
    try { await request('/api/quiet', { method: 'POST', body: JSON.stringify(enabled ? { from, to } : { from: null, to: null }) }); state.me.quiet = enabled ? { from, to } : null; toast(enabled ? 'Тихие часы включены' : 'Тихие часы выключены'); } catch (error) { document.getElementById('quiet-toggle').checked = !!state.me.quiet; apiError(error.message); }
  }
  function hours(selected) { return Array.from({ length: 24 }, (_, hour) => `<option value="${hour}" ${hour === selected ? 'selected' : ''}>${String(hour).padStart(2, '0')}:00</option>`).join(''); }
  function renderMore() {
    const me = state.me; const quiet = me.quiet || {}; const blocked = state.blocked && state.blocked.items ? state.blocked.items.length : 0; const ttl = state.options.ttl || []; const cities = state.options.cities || [];
    app.innerHTML = `<h1 class="screen-title">Ещё</h1><section class="more-list"><article class="more-item"><div class="row"><div><h3>Ночью без звука</h3><div class="tiny">Тихие часы по московскому времени</div></div><label class="switch"><input id="quiet-toggle" type="checkbox" ${me.quiet ? 'checked' : ''} aria-label="Ночью без звука"><span></span></label></div><div class="form-grid" style="margin-top:12px"><div class="field"><label for="quiet-from">С</label><select class="select" id="quiet-from">${hours(me.quiet ? quiet.from : 0)}</select></div><div class="field"><label for="quiet-to">До</label><select class="select" id="quiet-to">${hours(me.quiet ? quiet.to : 8)}</select></div></div></article><article class="more-item"><h3>Мой город</h3><div class="tiny" style="margin-bottom:9px">${me.limits && me.limits.cities === 1 ? 'По нему работает ваш поиск и вкладка «Рынок»' : 'Подставляется в новые поиски и во вкладку «Рынок»'}</div><select class="select" id="city-select">${me.city ? '' : '<option value="" selected>Не выбран</option>'}${cities.map(option => `<option value="${e(option.key)}" ${me.city === option.key ? 'selected' : ''}>${e(option.title)}</option>`).join('')}</select></article><article class="more-item"><h3>Чистый чат</h3><div class="tiny" style="margin-bottom:9px">Через сколько удалять объявления в чате</div><select class="select" id="ttl-select">${ttl.map(option => `<option value="${e(option.minutes)}" ${Number(me.ttl) === Number(option.minutes) ? 'selected' : ''}>${e(option.title)}</option>`).join('')}</select><div class="tiny" id="ttl-hint" style="margin-top:8px" ${Number(me.ttl) ? 'hidden' : ''}>Сейчас посты не удаляются. Чтобы включить, выберите срок.</div></article><article class="more-item"><div class="row"><div><h3>Чёрный список продавцов</h3><div class="tiny">Скрыто продавцов: ${e(blocked)}</div></div>${actionButton('Открыть', 'blocked', '', 'button secondary small')}</div></article><article class="more-item"><h3>Как это работает</h3><p class="muted">Мы следим за новыми объявлениями, сравниваем их с вашими поисками и присылаем только выгодные варианты. Вы выбираете город, модель и свою цену — остальное сделаем сами.</p></article><article class="more-item"><h3>Мои данные</h3><p class="muted">Можно попросить удалить всё, что мы о вас храним. Это же отзыв согласия на обработку данных.</p>${actionButton('Удалить мои данные', 'forget-me', '', 'button secondary block')}</article><article class="more-item"><h3>Документы</h3><ul class="consent-docs">${[['Публичная оферта', '/oferta'], ...CONSENT_DOCS].map(([title, href]) => `<li><a class="offer-link" href="${href}" target="_blank" rel="noopener">${e(title)}</a></li>`).join('')}</ul></article></section>`;
  }
  function renderBlocked() {
    const items = state.blocked && state.blocked.items ? state.blocked.items : [];
    app.innerHTML = `<h1 class="screen-title">Чёрный список</h1><section class="card"><p class="muted">Заблокированные продавцы не попадут в ваши находки.</p><div class="list">${items.length ? items.map(item => `<div class="blocked-item row"><span>${e(item.title)}</span><button class="link-button" data-action="unblock" data-index="${e(item.index)}">Разблокировать продавца</button></div>`).join('') : '<div class="empty">Список пуст</div>'}</div></section>`;
  }
  function renderStockDetail() { renderStock(); }
  const PHOTO_PATH = /^\/api\/(admin\/)?support\/photo\/\d{1,9}$/;
  const PHOTO_MAX = 5 * 1024 * 1024;
  const photoCache = new Map();
  const supportPill = { open: 'pill state-open', answered: 'pill state-answered', closed: 'pill state-closed' };
  const supportRoute = () => state.route === 'support' || state.route === 'support-thread' || (!state.route && state.tab === 'support');
  const demoPhoto = () => `data:image/svg+xml,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 220"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset=".45" stop-color="#6c7792"/><stop offset="1" stop-color="#e4e9f4"/></linearGradient></defs><rect width="320" height="220" fill="#0b0b0d"/><rect x="124" y="26" width="72" height="168" rx="16" fill="none" stroke="url(#g)" stroke-width="5"/><rect x="146" y="38" width="28" height="7" rx="3.5" fill="#a9b4cb"/><text x="160" y="124" fill="#a9b4cb" font-family="system-ui" font-size="15" text-anchor="middle">Скрин</text></svg>')}`;
  function photoTag(path) { return `<img class="support-photo" data-photo="${e(path)}" alt="Фото">`; }
  async function photoUrl(path) {
    if (demo) return demoPhoto();
    const controller = new AbortController(); const timer = setTimeout(() => controller.abort(), 45000);
    try {
      const response = await fetch(path, { headers: { Authorization: `tma ${tg && tg.initData ? tg.initData : ''}` }, signal: controller.signal });
      if (!response.ok || !/^image\/(jpeg|png)\b/.test(response.headers.get('Content-Type') || '')) throw new Error('photo');
      const blob = await response.blob(); if (blob.size > PHOTO_MAX) throw new Error('photo');
      return URL.createObjectURL(blob);
    } finally { clearTimeout(timer); }
  }
  function loadPhotos() {
    app.querySelectorAll('img[data-photo]').forEach(img => {
      const path = img.dataset.photo; if (!PHOTO_PATH.test(path) || img.getAttribute('src')) return;
      if (!photoCache.has(path)) photoCache.set(path, photoUrl(path).catch(() => { photoCache.delete(path); return ''; }));
      photoCache.get(path).then(url => { if (url) img.src = url; else { img.alt = 'Фото не загрузилось'; img.classList.add('failed'); } });
    });
  }
  function showPhoto(src) {
    const box = document.createElement('div'); box.className = 'photo-overlay';
    const img = document.createElement('img'); img.src = src; img.alt = 'Фото';
    box.append(img); box.addEventListener('click', () => box.remove()); document.body.append(box);
  }
  function supportTyping() {
    const text = document.getElementById('support-text'); const photo = document.getElementById('support-photo');
    return !!((text && (text.value.trim() || document.activeElement === text)) || (photo && photo.files && photo.files.length));
  }
  function supportBadge() {
    const tab = document.getElementById('support-tab'); if (tab) tab.classList.toggle('has-unread', !!(state.me && state.me.support_unread > 0));
  }
  function setSupport(data) {
    state.support = data;
    if (state.me) state.me.support_unread = ((data && data.items) || []).filter(t => t.unread).length;
    supportBadge();
  }
  function markSeen(t) {
    const last = t.messages[t.messages.length - 1]; t.unread = false;
    if (last) request(`/api/support/${encodeURIComponent(t.id)}/seen`, { method: 'POST', body: JSON.stringify({ last: last.id }) }).catch(() => {});
    setSupport(state.support);
  }
  async function loadSupport() {
    state.supportError = '';
    try { setSupport(await request('/api/support')); } catch (error) { state.supportError = error.message; apiError(error.message); }
    if (supportRoute() && !(state.support && supportTyping())) render();
  }
  function openSupport(id) {
    const tab = state.me.access && state.me.support;
    state.supportTicket = id || null;
    if (tab) { state.tab = 'support'; document.querySelectorAll('.tab-button').forEach(button => button.classList.toggle('active', button.dataset.tab === 'support')); }
    state.route = id ? 'support-thread' : tab ? null : 'support';
    render();
    return loadSupport();
  }
  function supportForm(ticket) {
    const limits = (state.support && state.support.limits) || { text: 2000, photo_mb: 5 };
    const hint = ticket ? 'Сообщение поддержке' : 'Опишите вопрос: что случилось и что уже пробовали';
    const topics = (state.support && state.support.topics) || [{ key: 'question', title: 'Вопрос' }, { key: 'refund', title: 'Возврат' }, { key: 'delete', title: 'Удаление данных' }];
    const topic = ticket ? '' : `<div class="field"><label for="support-topic">Тема</label><select class="select" id="support-topic">${topics.map(item => `<option value="${e(item.key)}">${e(item.title)}</option>`).join('')}</select><div class="tiny" style="margin-top:6px">«Удаление данных» создаёт заявку: данные удалим не позже чем через 10 дней</div></div>`;
    return `<form class="card wide" id="support-form" data-ticket="${ticket ? e(ticket.id) : ''}">${topic}<div class="field"><label for="support-text">${ticket ? 'Дописать в обращение' : 'Новое обращение'}</label><textarea class="input" id="support-text" rows="4" maxlength="${e(limits.text)}" placeholder="${e(hint)}" style="resize:vertical">${e(state.supportDrafts[ticket ? ticket.id : 'new'] || '')}</textarea></div><div class="field"><label for="support-photo">Фото — по желанию, JPG или PNG до ${e(limits.photo_mb)} МБ</label><input id="support-photo" class="visually-hidden" type="file" accept="image/jpeg,image/png"><div class="photo-pick"><label class="button secondary" id="support-photo-pick" for="support-photo">📷 Добавить фото</label><button type="button" class="link-button tiny" data-action="support-photo-clear" hidden>Убрать</button></div></div><div class="actions"><button type="submit" class="button">Отправить</button></div></form>`;
  }
  function ticketItem(t) {
    const last = t.messages[t.messages.length - 1] || {};
    return `<button type="button" class="person-item" data-action="support-open" data-id="${e(t.id)}"><span class="person-main"><strong>Обращение №${e(t.id)}${t.topic && t.topic !== 'question' ? ` · ${e(t.topic_title)}` : ''}</strong><small>${last.mine ? '' : 'Поддержка: '}${e(last.text || (last.photo ? '📎 Фото' : ''))}</small><small>${t.unread ? '<span class="new-mark">Новый ответ</span>' : ''}${e(dayTime(t.updated_at))}</small></span><span class="${supportPill[t.status] || 'pill'}">${e(t.status_title)}</span></button>`;
  }
  function supportPhotoPicked(input) {
    const file = input.files && input.files[0]; const pick = document.getElementById('support-photo-pick'); const clear = document.querySelector('[data-action="support-photo-clear"]');
    if (pick) pick.textContent = file ? `📷 ${file.name.length > 24 ? `${file.name.slice(0, 21)}…` : file.name}` : '📷 Добавить фото';
    if (clear) clear.hidden = !file;
  }
  document.addEventListener('change', event => { if (event.target && event.target.id === 'support-photo') supportPhotoPicked(event.target); });
  function renderSupport() {
    const data = state.support;
    if (!data) { app.innerHTML = `<h1 class="screen-title">Поддержка</h1>${state.supportError ? `<section class="card empty"><p>${e(state.supportError)}</p>${actionButton('Повторить', 'support')}</section>` : '<div class="empty">Загружаем обращения…</div>'}`; return; }
    const items = data.items || [];
    const list = items.length ? `<div class="list ticket-list">${items.map(ticketItem).join('')}</div>` : '<div class="empty" style="padding:12px">Обращений пока нет</div>';
    app.innerHTML = `<h1 class="screen-title">Поддержка</h1>${supportForm(null)}<section class="card wide"><div class="row market-card-head"><h2>Мои обращения</h2><span class="pill">${e(items.length)}</span></div>${list}<p class="tiny" style="margin:12px 0 0">Ответ придёт в чат с ботом и появится здесь. Уведомления в чате удаляются через 12 часов.</p></section>`;
  }
  function renderSupportThread() {
    const t = state.support && (state.support.items || []).find(item => String(item.id) === String(state.supportTicket));
    if (!t) { renderSupport(); return; }
    if (t.unread) markSeen(t);
    const messages = t.messages.map(m => `<div class="bubble ${m.mine ? 'mine' : ''}"><small>${m.mine ? 'Вы' : 'Поддержка'} · ${e(dayTime(m.at))}</small>${m.text ? `<p>${e(m.text)}</p>` : ''}${m.photo ? photoTag(m.photo) : ''}</div>`).join('');
    const note = t.status === 'closed' ? '<div class="notice">Обращение закрыто. Если вопрос остался, напишите — откроется новое обращение.</div>' : '';
    const closer = state.support.staff && t.status !== 'closed' ? `<div class="actions">${actionButton('Закрыть обращение', 'support-close', `data-id="${e(t.id)}"`, 'button secondary block')}</div>` : '';
    app.innerHTML = `<h1 class="screen-title">Обращение №${e(t.id)} <span class="${supportPill[t.status] || 'pill'} role-pill">${e(t.status_title)}</span></h1><section class="card wide"><div class="thread">${messages}</div></section>${note}${supportForm(t.status === 'closed' ? null : t)}${closer}`;
  }
  async function sendSupport(form) {
    if (state.supportBusy) return toast('Подождите, отправляем');
    const text = form.querySelector('#support-text').value.trim(); const input = form.querySelector('#support-photo'); const file = input && input.files && input.files[0];
    const limits = (state.support && state.support.limits) || { text: 2000, photo_mb: 5 };
    if (!text && !file) return toast('Напишите сообщение или приложите фото');
    if (text.length > limits.text) return toast(`Текст — до ${limits.text} символов`);
    if (file && !['image/jpeg', 'image/png'].includes(file.type)) return toast('Фото — только JPG или PNG');
    if (file && file.size > limits.photo_mb * 1024 * 1024) return toast(`Фото больше ${limits.photo_mb} МБ`);
    const ticket = form.dataset.ticket || ''; let body;
    const topicInput = form.querySelector('#support-topic'); const topic = topicInput ? topicInput.value : '';
    if (file) { body = new FormData(); body.append('text', text); if (ticket) body.append('ticket_id', ticket); if (topic) body.append('topic', topic); body.append('photo', file, file.name); }
    else body = JSON.stringify({ text, ...(ticket ? { ticket_id: Number(ticket) } : {}), ...(topic ? { topic } : {}) });
    const button = form.querySelector('[type="submit"]'); state.supportBusy = true; if (button) button.disabled = true;
    try {
      const result = await request('/api/support', { method: 'POST', body, timeout: 60000 });
      delete state.supportDrafts[ticket || 'new']; setSupport(result); state.supportTicket = result.ticket_id; state.route = 'support-thread';
      toast(result.new ? `Обращение №${result.ticket_id} отправлено` : 'Сообщение отправлено'); render();
    } catch (error) { apiError(error.message); } finally { state.supportBusy = false; if (button && button.isConnected) button.disabled = false; }
  }
  let go = new URLSearchParams(location.search).get('go') || '';
  function startGo() {
    const target = go; go = '';
    const mine = /^support(?:-(\d{1,9}))?$/.exec(target); const staff = /^admin-support(?:-(\d{1,9}))?$/.exec(target);
    if (mine && state.me.support) openSupport(Number(mine[1]) || undefined);
    else if (staff && state.me.admin && state.me.access) switchTab('admin').then(() => openSection('support', staff[1] ? { ticket: Number(staff[1]) } : undefined));
    else if (target === 'admin-erasures' && state.me.admin && state.me.access) switchTab('admin').then(() => openSection('erasures'));
    else if (target === 'subscription' && state.me.access) switchTab('subscription');
  }

  const builtinSections = [
    { key: 'people', title: 'Люди', hint: owner => owner ? 'поиск, карточки, доступ, подписки, блок' : 'поиск, карточки, подписки, блок', order: 30, load: () => request(peoplePath()), render: data => adminPeopleHtml(data) },
    { key: 'sales', title: 'Продажи', hint: 'цены, пробный период, промокоды', order: 41, owner: true, finance: true, load: () => request('/api/admin/sales'), render: data => adminSalesHtml(data) }
  ];
  function isOwner() { return !!(state.me && state.me.owner); }
  function isFinance() { return !!(state.me && state.me.finance); }
  function isPartner() { return !!(state.me && state.me.partner); }
  function layoutOf() { return state.me && state.me.layout; }
  function shownTab(tab) { const layout = layoutOf(); return !layout || !LAYOUT_TABS.includes(tab) || (layout.tabs || []).includes(tab); }
  function shownFeature(key) { const layout = layoutOf(); return !layout || (layout.admin || []).includes(key); }
  function shownSection(key) { return !SECTION_FEATURE[key] || shownFeature(SECTION_FEATURE[key]); }
  function applyLayout() {
    document.querySelectorAll('.tab-button[data-tab]').forEach(button => { if (LAYOUT_TABS.includes(button.dataset.tab) && !shownTab(button.dataset.tab)) button.hidden = true; });
    if (!shownTab(state.tab)) state.tab = state.me && state.me.admin ? 'admin' : 'more';
    document.querySelectorAll('.tab-button').forEach(button => button.classList.toggle('active', button.dataset.tab === state.tab));
  }
  function adminSections() { return [...builtinSections, ...(window.ParserAdminSections || [])].filter(section => (!section.owner || isOwner()) && (!section.finance || isFinance()) && (!section.partner || isPartner()) && shownSection(section.key)).sort((a, b) => (a.order || 50) - (b.order || 50)); }
  function tileBadge(section, overview) { const value = overview && section.badge ? section.badge(overview) : ''; return value ? `<span class="pill tile-badge">${e(value)}</span>` : ''; }
  function sectionHint(section) { return typeof section.hint === 'function' ? section.hint(isOwner()) : section.hint || ''; }
  function sectionOf(key) { return adminSections().find(section => section.key === key); }
  function sectionData(key) { return key === 'people' ? state.admin.people : key === 'sales' ? state.admin.sales : state.admin.data[key]; }
  function setSectionData(key, data) { if (key === 'people') state.admin.people = data; else if (key === 'sales') state.admin.sales = data; else state.admin.data[key] = data; }
  async function openSection(key, hint) {
    const section = sectionOf(key); if (!section) return;
    const admin = state.admin; const gen = (admin.gen[key] || 0) + 1;
    admin.gen[key] = gen; admin.errors[key] = ''; admin.section = key; state.route = 'admin-section'; render();
    try { const data = await section.load(window.ParserApp, hint); if (admin.gen[key] === gen) setSectionData(key, data); } catch (error) { if (admin.gen[key] === gen) admin.errors[key] = error.message; apiError(error.message); }
    if (state.route === 'admin-section' && admin.section === key) render();
  }
  function renderAdminSection() {
    const key = state.admin.section; const section = sectionOf(key); const data = sectionData(key); const failed = state.admin.errors[key];
    if (!section) { state.route = null; renderAdmin(); return; }
    let body;
    try {
      body = data !== undefined && data !== null ? section.render(data, window.ParserApp)
        : failed ? `<section class="card empty"><p>${e(failed)}</p><button type="button" class="button" data-admin-section="${e(key)}">Повторить</button></section>` : loadingBox('раздел');
    } catch (error) { body = `<section class="card empty">Не удалось показать раздел: ${e(error.message)}</section>`; }
    app.innerHTML = `<h1 class="screen-title">${e(section.title)}</h1>${body}`;
  }
  function tgHtml(text) {
    const allowed = { B: 'b', STRONG: 'b', I: 'i', EM: 'i', U: 'u', S: 's', CODE: 'code', PRE: 'pre', A: 'a', BR: 'br' };
    const walk = node => [...node.childNodes].map(child => {
      if (child.nodeType === 3) return e(neutral(child.textContent));
      if (child.nodeType !== 1) return '';
      const tag = allowed[child.tagName]; const inner = walk(child);
      if (!tag) return inner;
      if (tag === 'br') return '<br>';
      if (tag === 'a') { const href = child.getAttribute('href') || ''; return /^https:\/\//i.test(href) ? `<a href="${e(href)}" target="_blank" rel="noopener noreferrer">${inner}</a>` : inner; }
      return `<${tag}>${inner}</${tag}>`;
    }).join('');
    const doc = new DOMParser().parseFromString(`<div>${String(text === undefined || text === null ? '' : text)}</div>`, 'text/html');
    return `<div class="tg-text">${walk(doc.body.firstChild)}</div>`;
  }
  const statusPill = { paid: 'pill blue', trial: 'pill blue', admin: 'pill green', member: 'pill green', blocked: 'pill state-blocked', expired: 'pill', ended: 'pill', guest: 'pill' };
  const ago = sec => sec === null || sec === undefined ? '—' : sec < 90 ? `${sec} с` : sec < 5400 ? `${Math.round(sec / 60)} мин` : `${Math.round(sec / 3600)} ч`;
  const dayTime = value => value ? new Date(value).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—';
  async function loadAdmin() { state.admin.overview = await request('/api/admin/overview'); }
  function renderAdmin() {
    const overview = state.admin.overview;
    const tiles = adminSections().map(section => `<button type="button" class="admin-tile" data-admin-section="${e(section.key)}"><strong>${e(section.title)}</strong><small>${e(sectionHint(section))}</small>${tileBadge(section, overview)}</button>`).join('');
    app.innerHTML = `<h1 class="screen-title">Админ ${badgesHtml(state.me.badges)}</h1>${overview ? adminOverviewHtml(overview) : loadingBox('обзор')}<section class="card wide"><h2>Разделы</h2><div class="admin-tiles">${tiles}</div></section>`;
  }
  function moneyCardHtml(data) {
    const income = (window.ParserAdminSections || []).find(section => section.key === 'income');
    if (data.income && income && income.card && isPartner()) return income.card(data.income, window.ParserApp);
    const m = data.money;
    if (!data.owner || !m) return '';
    return `<section class="card"><div class="row market-card-head"><h2>Деньги</h2><span class="pill">${data.sales_open ? 'продажи открыты' : 'продажи закрыты'}</span></div><div class="market-number">${money(m.month)}</div><div class="tiny">за месяц · платежей ${e(m.payments_month)} · всего ${money(m.total)}</div></section>`;
  }
  function adminOverviewHtml(data) {
    const s = data.search, u = data.users || {}; const peopleOn = !!data.users && shownFeature('people');
    const exportBox = data.owner && shownFeature('export') ? `<div class="actions">${actionButton('Выгрузить в Excel', 'admin-export', '', 'button secondary')}</div><div class="tiny" style="margin-top:8px">Файл придёт в чат с ботом</div>` : '';
    const state_ = s.captcha ? 'Ждёт капчу' : s.browser ? 'Вход через браузер' : s.paused ? 'Поиск на паузе' : 'Поиск работает';
    const lanes = Array.isArray(s.accounts) && s.accounts.length > 1 ? s.accounts : null;
    const word = account => account === true ? 'есть' : account === false ? 'нет' : 'не определён';
    const lost = lanes ? lanes.filter(lane => lane.account === false).map(lane => lane.n) : [];
    const how = lost.map(n => n === 1 ? 'линия 1 — кнопкой ниже или /browser' : `линия ${n} — /browser${n} в чате с ботом`).join(', ');
    const login = lanes ? lanes.map(lane => `линия ${lane.n} — ${word(lane.account)}`).join(' · ') + (lost.length ? (data.owner ? `. Войти: ${how}` : '. Сообщите владельцу') : '')
      : s.account === true ? 'есть' : s.account === false ? (data.owner ? 'нет — войдите через браузер бота' : 'нет — сообщите владельцу') : 'ещё не проверен';
    const loginButton = (lanes ? lost.includes(1) : s.account === false) && data.owner ? `<div class="actions">${actionButton('Войти в Авито', 'admin-go-ops', '', 'button secondary small')}</div>` : '';
    return `<section class="card wide status-card"><div class="status-row"><div class="status-main"><span class="status-dot ${s.paused || s.captcha ? 'off' : ''}"></span>${state_}</div><div class="row" style="flex:none;gap:8px">${s.captcha && data.owner ? actionButton('Решить капчу', 'admin-go-ops', '', 'button small') : ''}${!shownFeature('pause') ? '' : actionButton(s.paused ? 'Запустить' : 'Пауза', 'admin-pause', '', 'button secondary small')}</div></div><div class="stats"><div class="stat"><strong>${e(ago(s.last_check_sec))}</strong><span>с последней проверки</span></div><div class="stat"><strong>${e(s.posts_hour)} / ${e(s.posts_day)}</strong><span>постов за час / сутки</span></div><div class="stat"><strong>${e(s.blocks_hour)}</strong><span>блоков за час</span></div></div><div class="tiny">Вход в Авито: ${login}</div>${loginButton}</section>${peopleOn ? `<section class="card"><div class="row market-card-head"><h2>Люди</h2>${actionButton('Открыть', 'admin-go-people', '', 'button secondary small')}</div><div class="stats admin-stats"><div class="stat"><strong>${e(u.total)}</strong><span>всего</span></div><div class="stat"><strong>${e(u.paid)}</strong><span>с подпиской</span></div><div class="stat"><strong>${e(u.trial)}</strong><span>на пробном</span></div><div class="stat"><strong>${e(u.free)}</strong><span>с доступом</span></div><div class="stat"><strong>${e(u.paused)}</strong><span>на паузе</span></div><div class="stat"><strong>${e(u.blocked)}</strong><span>заблокировано</span></div></div>${exportBox}</section>` : ''}${moneyCardHtml(data)}${autodeleteCardHtml(data.autodelete)}`;
  }
  function autodeleteCardHtml(data) {
    if (!data) return '';
    const current = Number(data.hours) || 0;
    const buttons = (data.choices || []).map(item => `<button type="button" data-action="admin-autodelete" data-hours="${e(item.hours)}" class="${Number(item.hours) === current ? 'selected' : ''}" aria-pressed="${Number(item.hours) === current}">${e(item.title)}</button>`).join('');
    return `<section class="card autodelete-card"><h2>Автоудаление служебных сообщений</h2><div class="segmented" id="admin-autodelete" role="group" aria-label="Автоудаление служебных сообщений">${buttons}</div><div class="tiny" style="margin-top:8px">Технические уведомления и сообщения поддержки в вашем чате с ботом</div></section>`;
  }
  const peopleFilterDefaults = { status: '', city: '', promo: '', joined: '', sort: 'joined' };
  const peopleFilterOptions = {
    status: ['Любой статус', ['paid', 'Подписка'], ['trial', 'Пробный'], ['ended', 'Подписка закончилась'], ['member', 'С доступом'], ['expired', 'Доступ закончился'], ['guest', 'Без доступа'], ['admin', 'Админы'], ['blocked', 'Заблокированные']],
    city: ['Любой город', ['krasnodar', 'Краснодар'], ['moskva', 'Москва']],
    joined: ['Любое время', ['7', 'За 7 дней'], ['30', 'За 30 дней'], ['90', 'За 90 дней']],
    sort: [null, ['joined', 'Сначала новые'], ['seen', 'Недавно были'], ['ends', 'Скоро закончатся']]
  };
  function peoplePath() {
    const query = new URLSearchParams({ q: state.admin.query.trim() });
    Object.entries(state.admin.filters).forEach(([key, value]) => { if (value && value !== peopleFilterDefaults[key]) query.set(key, value); });
    return `/api/admin/people?${query}`;
  }
  function peopleFiltersSet() { return Object.keys(peopleFilterDefaults).some(key => state.admin.filters[key] !== peopleFilterDefaults[key]); }
  function peopleFiltersHtml() {
    const selects = Object.entries(peopleFilterOptions).map(([key, [any, ...options]]) => `<select class="select" id="admin-f-${key}" aria-label="${any || 'Порядок'}">${(any === null ? [] : [['', any]]).concat(options).map(([value, title]) => `<option value="${value}"${state.admin.filters[key] === value ? ' selected' : ''}>${title}</option>`).join('')}</select>`).join('');
    const promo = isFinance() ? `<input class="input" id="admin-f-promo" maxlength="30" value="${e(state.admin.filters.promo)}" placeholder="Промокод" aria-label="Промокод" autocomplete="off">` : '';
    return `<div class="people-filters">${selects}${promo}</div>`;
  }
  function adminPeopleHtml(data) {
    const items = data.items || [];
    const list = items.map(item => `<button type="button" class="person-item" data-admin-person="${e(item.id)}"><span class="person-main"><strong>${e(item.name || 'Без имени')}</strong><small>${item.username ? `@${e(item.username)} · ` : ''}${e(item.id)}</small></span><span class="${statusPill[item.status] || 'pill'}">${e(item.status_title)}</span></button>`).join('');
    return `<form class="card wide admin-search" id="admin-search-form"><div class="inline-controls"><input class="input" id="admin-q" type="search" maxlength="40" value="${e(state.admin.query)}" placeholder="ID, @ник или имя" aria-label="ID, @ник или имя" autocomplete="off"><button type="submit" class="button small">Найти</button></div>${peopleFiltersHtml()}<div class="tiny" style="margin-top:8px">Всего ${e(data.counts.total)} · с подпиской ${e(data.counts.paid)} · на пробном ${e(data.counts.trial)}${state.admin.query || peopleFiltersSet() ? ` · найдено ${e(data.found)}` : ''}${peopleFiltersSet() ? ' · <button type="button" class="link-button tiny" data-action="admin-people-reset">Сбросить</button>' : ''}</div></form><section class="list people-list">${list || '<div class="card empty">Никого не нашли</div>'}</section>${data.found > items.length ? `<p class="bottom-note">Показаны первые ${e(items.length)} из ${e(data.found)}</p>` : ''}`;
  }
  function renderAdminPerson() {
    const p = state.admin.person;
    if (!p) { app.innerHTML = loadingBox('карточку'); return; }
    const liveTerm = p.role === 'tester' && !p.admin && (!p.access_until || Date.parse(p.access_until) > Date.now());
    const owner = isOwner();
    const rows = [['ID', p.id], ['Ник', p.username ? `@${p.username}` : '—'], ['Пришёл', dayTime(p.joined_at)], ['Был', dayTime(p.seen_at)],
      ...(!p.admin ? [['Подписка', p.ends_at ? `до ${dayTime(p.ends_at)}` : 'не было']] : []),
      ...(isFinance() && p.payments !== undefined ? [['Пробный', p.trial_used ? 'использован' : 'не использован'], ['Платежей', `${p.payments} на ${money(p.paid_rub)}`]] : []),
      ['Находок', p.finds], ['Поисков', p.searches],
      ['Рассылка', p.paused ? 'на паузе' : 'включена'], ['Настроен', p.onboarded ? 'да' : 'нет'],
      ...(!p.admin ? [['Доступ', liveTerm ? (p.access_until ? `до ${dayTime(p.access_until)}` : 'навсегда') : p.role === 'tester' && p.access_until ? `закончился ${dayTime(p.access_until)}` : 'нет']] : [])];
    const member = liveTerm;
    const terms = `<div class="grant-row">${actionButton(member ? '+1 месяц' : '1 месяц', 'admin-act', 'data-act="open30"', 'button')}${actionButton('Свои дни', 'admin-act', 'data-act="days"', 'button')}${actionButton('Навсегда', 'admin-act', 'data-act="open"', 'button')}</div>`;
    const accessButtons = p.status === 'blocked' ? actionButton('Снять блок', 'admin-act', 'data-act="unblock"', 'button secondary block')
      : p.admin ? '<div class="tiny">У админа доступ есть всегда: закрыть его или заблокировать админа нельзя</div>'
        : `${terms}<div class="actions">${member ? actionButton('Закрыть доступ', 'admin-act', 'data-act="close"', 'button secondary') : ''}${actionButton('Заблокировать', 'admin-act', 'data-act="block"', 'button secondary')}</div>`;
    const notice = p.status === 'blocked' || p.admin ? '' : member ? 'Новый срок прибавится к текущему. Человек получит сообщение с датой' : 'Человек получит сообщение, что доступ открыт, и до какой даты';
    const accessCard = owner ? `<section class="card"><h2>Бесплатный доступ</h2>${accessButtons}${notice ? `<div class="tiny" style="margin-top:8px">${notice}</div>` : ''}</section>`
      : p.admin ? '' : `<section class="card"><h2>Блокировка</h2>${p.status === 'blocked' ? actionButton('Снять блок', 'admin-act', 'data-act="unblock"', 'button secondary block') : actionButton('Заблокировать', 'admin-act', 'data-act="block"', 'button secondary block')}</section>`;
    const grantRow = p.status === 'blocked' ? '<div class="tiny">Сначала снимите блок — потом можно выдать подписку</div>'
      : `<div class="grant-row">${[1, 7, 30].map(days => actionButton(`+${days} ${plural(days, DAYS)}`, 'admin-act', `data-act="g${days}"${!owner && p.grant_left !== undefined && days > p.grant_left ? ' disabled' : ''}`, 'button')).join('')}</div>`;
    const grantNote = owner ? 'Человек получит сообщение о продлении или отключении' : p.grant_left === 0 && p.grant_frees ? `Лимит 30 дней на человека исчерпан до ${date(p.grant_frees)}` : `Человек получит сообщение о продлении. Можно выдать ещё ${p.grant_left === undefined ? '—' : p.grant_left} дн. (лимит: 30 дней на человека за 30 дней)`;
    app.innerHTML = `<h1 class="screen-title">${e(p.name || 'Без имени')}</h1><section class="card"><div class="row market-card-head"><h2>Карточка</h2><span class="${statusPill[p.status] || 'pill'}">${e(p.status_title)}</span></div><div class="detail-list">${rows.map(([title, value]) => `<div class="row detail-row"><span>${e(title)}</span><strong>${e(value)}</strong></div>`).join('')}</div></section><div class="col">${p.admin ? '<section class="card">У админа полный доступ: подписку и доступ выдать нельзя</section>' : `<section class="card"><h2>${owner ? 'Платная подписка' : 'Подписка'}</h2>${grantRow}${owner && p.sub_active ? `<div class="actions">${actionButton('Забрать подписку', 'admin-act', 'data-act="rev"', 'button secondary block')}</div>` : ''}${p.status === 'blocked' ? '' : `<div class="tiny" style="margin-top:8px">${e(grantNote)}</div>`}</section>${accessCard}`}${isOwner() ? `<section class="card"><h2>Права</h2>${p.owner ? '<div class="tiny">Владелец из .env: права меняются только на сервере</div>' : p.admin ? `${actionButton('Снять админку', 'admin-role-off', '', 'button secondary block')}<div class="tiny" style="margin-top:8px">Вкладка «Админ» у человека пропадёт</div>` : p.status === 'blocked' ? '<div class="tiny">Сначала снимите блок</div>' : `${actionButton('Сделать админом', 'admin-role-on', '', 'button block')}<div class="tiny" style="margin-top:8px">Админ видит вкладку «Админ»: люди, подписка до 30 дней одному человеку за месяц, блок, поиск, группы, поддержка</div>`}</section>` : ''}<section class="card"><h2>Выгрузка</h2>${actionButton('Выгрузить данные', 'admin-export-person', '', 'button secondary block')}<div class="tiny" style="margin-top:8px">Все данные человека одним файлом придут вам в личку</div></section>${p.admin ? '' : owner ? `<section class="card"><h2>Данные</h2>${actionButton('Удалить все данные', 'admin-forget', '', 'button secondary block')}<div class="tiny" style="margin-top:8px">По требованию человека: поиски, склад, обращения, подписка и доступ удаляются насовсем. Платежи остаются для отчёта</div></section>` : `<section class="card"><h2>Данные</h2>${actionButton('Попросить владельцев удалить данные', 'admin-forget-request', '', 'button secondary block')}<div class="tiny" style="margin-top:8px">Удаляют только владельцы: им придёт запрос в чат с ботом, ответ придёт вам</div></section>`}</div>`;
  }
  const SNO_TITLES = { '': 'Без чека от бота (самозанятый или чек делает Робокасса)', osn: 'ОСН', usn_income: 'УСН доходы', usn_income_outcome: 'УСН доходы − расходы', esn: 'ЕСХН', patent: 'Патент' };
  function paymentCard(pay) {
    pay = pay || {}; const options = ['', ...(pay.sno_options || [])].map(code => `<option value="${e(code)}" ${pay.sno === code ? 'selected' : ''}>${e(SNO_TITLES[code] || code)}</option>`).join('');
    const status = pay.token_set ? `Ключ задан: …${e(pay.token_tail)}` : pay.env ? 'Ключ задан на сервере' : 'Ключа нет — кнопок оплаты не будет';
    return `<section class="card"><h2>Оплата счётом Telegram</h2><div class="tiny" style="margin-bottom:10px">${status}</div><div class="field"><label for="payment-token">Токен из бота Робокассы для Telegram</label><input class="input" id="payment-token" type="password" autocomplete="off" spellcheck="false" placeholder="${pay.token_set ? 'оставьте пустым, чтобы не менять' : '123456789:LIVE:…'}"></div><div class="field"><label for="payment-sno">Чек по 54-ФЗ</label><select class="select" id="payment-sno">${options}</select></div><div class="tiny" style="margin:6px 0 10px">Ключ проверяется в Telegram при сохранении и больше нигде не показывается. Тестовый ключ (TEST) — для пробных оплат без денег. После ключа откройте продажи переключателем выше</div><div class="actions">${actionButton('Сохранить', 'admin-payment-save', '', 'button')}${pay.token_set ? actionButton('Убрать ключ', 'admin-payment-remove', '', 'button secondary') : ''}</div></section>`;
  }
  function kassaCard(kassa) {
    kassa = kassa || {};
    const status = kassa.set ? `Ключ задан: магазин ${e(kassa.shop)}, …${e(kassa.tail)} · ${kassa.test ? 'тестовый' : 'боевой'}` : 'Ключа нет — кнопки «Оплатить через СБП» не будет';
    return `<section class="card"><h2>ЮKassa API: СБП и карты</h2><div class="tiny" style="margin-bottom:10px">${status}</div><div class="field"><label for="kassa-shop">ЮKassa API: shopId</label><input class="input" id="kassa-shop" inputmode="numeric" autocomplete="off" spellcheck="false" value="${e(kassa.shop || '')}" placeholder="123456"></div><div class="field"><label for="kassa-secret">Секретный ключ</label><input class="input" id="kassa-secret" type="password" autocomplete="off" spellcheck="false" placeholder="${kassa.set ? 'введите заново, чтобы заменить' : 'live_… или test_…'}"></div><div class="tiny" style="margin:6px 0 10px">Ключ проверяется в ЮKassa при сохранении и больше нигде не показывается. В кабинете ЮKassa («Интеграция → HTTP-уведомления») укажите адрес <b>${e(kassa.hook || '')}</b> и события payment.succeeded, payment.canceled, refund.succeeded. Тестовый магазин (ключ test_…) — пробные оплаты без денег, подписка не включается; СБП в тестовом магазине недоступна, только карта</div><div class="actions">${actionButton('Сохранить', 'admin-kassa-save', '', 'button')}${kassa.set ? actionButton('Убрать', 'admin-kassa-remove', '', 'button secondary') : ''}</div></section>`;
  }
  function adminSalesHtml(data) {
    const plans = data.plans || [];
    const promos = (data.promos || []).map(item => `<div class="entry-item row"><span><strong>${e(item.code)}</strong><small>${item.days ? `+${e(item.days)} дн. подписки` : `−${e(item.percent)}%`} · ${item.max_uses ? `использован ${e(item.uses)} из ${e(item.max_uses)} раз` : `использован ${e(item.uses)} ${plural(item.uses, ['раз', 'раза', 'раз'])}, без лимита`}${item.ends_at ? ` · до ${e(date(item.ends_at))}` : ''}${item.active ? '' : ' · выключен'}</small></span>${item.active ? actionButton('Выключить', 'admin-promo-stop', `data-code="${e(item.code)}"`, 'button secondary small') : ''}</div>`).join('');
    return `<section class="card wide"><div class="status-row"><div><h2 style="margin:0">Продажи ${data.open ? 'открыты' : 'закрыты'}</h2><div class="tiny" style="margin-top:4px">${data.open ? 'Гости могут оформить подписку' : 'Гости видят «Оплата скоро появится»'}${data.payments_on ? '' : ' · ключа оплаты нет, кнопок оплаты не будет'}</div></div><label class="switch"><input type="checkbox" id="admin-sales-open" ${data.open ? 'checked' : ''} aria-label="Продажи открыты"><span></span></label></div></section>${paymentCard(data.payment)}${kassaCard(data.yookassa)}<section class="card"><h2>Цены, ₽</h2><div class="price-table"><div class="price-head"><span>Срок</span><span>Цена, ₽</span></div>${plans.map(plan => `<div class="price-line"><span>${e(plan.title)}</span><input class="input" type="number" min="1" inputmode="numeric" data-price-plan="${e(plan.code)}" value="${plan.price ? e(plan.price) : ''}" placeholder="—" aria-label="${e(plan.title)}, ₽"></div>`).join('')}</div><div class="field" style="margin-top:12px"><label for="admin-trial">Пробный период, часов (0 — выключен)</label><input class="input" id="admin-trial" type="number" min="0" max="720" inputmode="numeric" value="${e(data.trial_hours)}"></div>${actionButton('Сохранить цены', 'admin-save-prices', '', 'button block')}</section><section class="card"><h2>Промокоды</h2><div class="list entry-list">${promos || '<div class="empty" style="padding:12px">Промокодов нет</div>'}</div><div class="segmented" style="margin:10px 0"><button type="button" data-action="admin-promo-kind" data-kind="percent" class="${state.promoKind === 'days' ? '' : 'selected'}">Скидка %</button><button type="button" data-action="admin-promo-kind" data-kind="days" class="${state.promoKind === 'days' ? 'selected' : ''}">Дни подписки</button></div><div class="promo-form"><div class="field"><label for="promo-code-new">Код</label><input class="input" id="promo-code-new" maxlength="30" placeholder="От 6 символов" autocomplete="off"></div><div class="field"><label for="promo-percent">${state.promoKind === 'days' ? 'Дней подписки' : 'Скидка, %'}</label><input class="input" id="promo-percent" type="number" min="1" max="${state.promoKind === 'days' ? 365 : 90}" inputmode="numeric" placeholder="${state.promoKind === 'days' ? '7' : '10'}"></div><div class="field"><label for="promo-uses">Сколько человек</label><input class="input" id="promo-uses" type="number" min="0" inputmode="numeric" placeholder="без лимита"></div><div class="field"><label for="promo-days">Действует, дней</label><input class="input" id="promo-days" type="number" min="0" max="365" inputmode="numeric" placeholder="без срока"></div></div><div class="tiny" style="margin:2px 0 10px">${state.promoKind === 'days' ? 'Человек вводит код во вкладке «Подписка» и сразу получает дни подписки. ' : 'Скидка применяется при оплате. '}Пустые поля — без ограничений. Один человек — один раз</div>${actionButton('Добавить промокод', 'admin-promo-add', '', 'button secondary block')}</section>`;
  }
  function syncPersonRow(person) {
    const admin = state.admin; admin.overview = null;
    if (admin.people && admin.people.items) admin.people.items = admin.people.items.map(item => item.id === person.id ? { ...item, status: person.status, status_title: person.status_title } : item);
  }
  async function adminAction(action, button) {
    const admin = state.admin;
    if (action === 'admin-pause') {
      const paused = !admin.overview.search.paused;
      if (paused && !await confirmBox('Поставить поиск на паузу? Новые объявления перестанут приходить всем.')) return;
      if (!paused && admin.overview.search.browser && !await confirmBox('Сейчас идёт вход в Авито через браузер бота. Запустить поиск? Вход может прерваться.')) return;
      admin.overview = await request('/api/admin/pause', { method: 'POST', body: JSON.stringify({ paused }) }); toast(paused ? 'Поиск на паузе' : 'Поиск запущен'); return render();
    }
    if (action === 'admin-export') { await request('/api/admin/export', { method: 'POST', body: '{}' }); return toast('Файл отправлен в чат'); }
    if (action === 'admin-autodelete') {
      const hours = Number(button.dataset.hours); const auto = admin.overview && admin.overview.autodelete;
      if (!auto || hours === Number(auto.hours)) return;
      const result = await request('/api/admin/autodelete', { method: 'POST', body: JSON.stringify({ hours }) });
      if (admin.overview) admin.overview.autodelete = { hours: result.hours, choices: result.choices };
      toast(result.result || 'Сохранено'); return render();
    }
    if (action === 'admin-go-people') return openSection('people');
    if (action === 'admin-go-ops') return openSection('ops');
    if (action === 'admin-go-income') return openSection('income');
    if (action === 'admin-people-reset') { state.admin.filters = { ...peopleFilterDefaults }; const promo = document.getElementById('admin-f-promo'); if (promo) promo.value = ''; return adminSearch(); }
    if (action === 'admin-role-on' || action === 'admin-role-off') {
      const p = admin.person; if (!p || !isOwner() || p.owner) return;
      const on = action === 'admin-role-on';
      if (!await confirmBox(on ? `Сделать ${p.name || p.id} · ID ${p.id} админом?` : `Снять админку у ${p.name || p.id} · ID ${p.id}?`)) return;
      const data = await request(on ? '/api/admin/access/admins' : `/api/admin/access/admins/${encodeURIComponent(p.id)}`, on ? { method: 'POST', body: JSON.stringify({ id: p.id }) } : { method: 'DELETE' });
      toast(data.result || 'Готово'); admin.person = await request(`/api/admin/people/${encodeURIComponent(p.id)}`); syncPersonRow(admin.person); return render();
    }
    if (action === 'admin-forget') {
      const p = admin.person; if (!p || !isOwner() || p.admin) return;
      if (!await confirmBox(`Удалить все данные ${p.name || p.id} · ID ${p.id}? Это нельзя отменить. Платежи останутся для отчёта.`)) return;
      const data = await request(`/api/admin/people/${encodeURIComponent(p.id)}/forget`, { method: 'POST', body: '{}' });
      toast(data.result || 'Данные удалены'); admin.person = null; return openSection('people');
    }
    if (action === 'admin-export-person') {
      const p = admin.person; if (!p) return;
      const data = await request(`/api/admin/people/${encodeURIComponent(p.id)}/export`, { method: 'POST', body: '{}' });
      return toast(data.result || 'Файл отправлен в личку');
    }
    if (action === 'admin-forget-request') {
      const p = admin.person; if (!p || isOwner() || p.admin) return;
      if (!await confirmBox(`Попросить владельцев удалить все данные ${p.name || p.id} · ID ${p.id}?`)) return;
      const data = await request(`/api/admin/people/${encodeURIComponent(p.id)}/forget-request`, { method: 'POST', body: '{}' });
      return toast(data.result || 'Запрос отправлен владельцам');
    }
    if (action === 'admin-act') {
      const act = button.dataset.act; const p = admin.person;
      const ask = { rev: 'Забрать подписку? Если другого доступа нет, объявления перестанут приходить.', close: 'Закрыть доступ? Объявления перестанут приходить, если нет подписки.', block: 'Заблокировать? Человек потеряет доступ к боту.' }[act];
      if (ask && !await confirmBox(ask)) return;
      const payload = { action: act };
      if (act === 'days') {
        const days = await askNumber('На сколько дней открыть доступ?');
        if (!days) return;
        if (!Number.isInteger(days) || days < 1 || days > 3650) return toast('Дней: от 1 до 3650');
        payload.days = days;
      }
      const result = await request(`/api/admin/people/${p.id}`, { method: 'POST', body: JSON.stringify(payload) });
      admin.person = result.person; syncPersonRow(result.person);
      toast(result.result); return render();
    }
    if (action === 'admin-save-prices') {
      const old = plan => ((admin.sales.plans || []).find(item => item.code === plan) || {}).price || null;
      const prices = [...app.querySelectorAll('[data-price-plan]')].filter(input => input.value.trim() !== '')
        .map(input => ({ plan: input.dataset.pricePlan, rub: Number(input.value) }))
        .filter(item => item.rub !== old(item.plan));
      if (prices.some(item => !Number.isInteger(item.rub) || item.rub < 1)) return toast('Цена — целое число рублей больше нуля');
      const body = { prices }; const raw = document.getElementById('admin-trial').value.trim();
      if (raw !== '') {
        const trial = Number(raw);
        if (!Number.isInteger(trial) || trial < 0 || trial > 720) return toast('Пробный период — от 0 до 720 часов');
        if (trial !== admin.sales.trial_hours) body.trial_hours = trial;
      }
      if (!prices.length && body.trial_hours === undefined) return toast('Изменений нет');
      admin.sales = await request('/api/admin/sales', { method: 'POST', body: JSON.stringify(body) }); toast('Сохранено'); return render();
    }
    if (action === 'admin-promo-kind') { state.promoKind = button.dataset.kind === 'days' ? 'days' : 'percent'; return render(); }
    if (action === 'admin-payment-save' || action === 'admin-payment-remove') {
      const remove = action === 'admin-payment-remove';
      if (remove && !await confirmBox('Убрать ключ оплаты? Кнопки оплаты пропадут у всех.')) return;
      const token = remove ? '' : document.getElementById('payment-token').value.trim(); const sno = remove ? undefined : document.getElementById('payment-sno').value;
      const payload = remove ? { remove: true } : { sno, ...(token ? { token } : {}) };
      const result = await request('/api/admin/payment', { method: 'POST', body: JSON.stringify(payload) });
      admin.sales = { ...admin.sales, payment: result.payment }; toast(result.result); return render();
    }
    if (action === 'admin-kassa-save' || action === 'admin-kassa-remove') {
      const remove = action === 'admin-kassa-remove';
      if (remove && !await confirmBox('Убрать ключ ЮKassa? Кнопка «Оплатить через СБП» пропадёт у всех.')) return;
      const shop = remove ? '' : document.getElementById('kassa-shop').value.trim(); const secret = remove ? '' : document.getElementById('kassa-secret').value.trim();
      if (!remove && (!shop || !secret)) return toast('Введите shopId и секретный ключ');
      const result = await request('/api/admin/yookassa', { method: 'POST', body: JSON.stringify(remove ? { remove: true } : { shop, secret }) });
      admin.sales = { ...admin.sales, yookassa: result.yookassa }; toast(result.result); return render();
    }
    if (action === 'admin-promo-add') {
      const value = id => document.getElementById(id).value.trim();
      const gift = state.promoKind === 'days'; const amount = Number(value('promo-percent'));
      const body = { code: value('promo-code-new'), kind: gift ? 'days' : 'percent', ...(gift ? { gift_days: amount } : { percent: amount }), max_uses: Number(value('promo-uses') || 0), days: Number(value('promo-days') || 0) };
      if (!body.code || !amount) return toast(gift ? 'Укажите код и сколько дней' : 'Укажите код и скидку');
      if (body.code.length < 6) return toast('Код — минимум 6 символов');
      admin.sales = await request('/api/admin/promos', { method: 'POST', body: JSON.stringify(body) }); toast(`Промокод ${body.code.toUpperCase()} добавлен`); return render();
    }
    if (action === 'admin-promo-stop') {
      if (!await confirmBox(`Выключить промокод ${button.dataset.code}?`)) return;
      admin.sales = await request(`/api/admin/promos/${encodeURIComponent(button.dataset.code)}`, { method: 'DELETE' }); toast('Промокод выключен'); return render();
    }
  }
  async function openPerson(id) {
    state.admin.person = null; state.route = 'admin-person'; render();
    await loadPerson(id);
  }
  async function loadPerson(id) {
    try { state.admin.person = await request(`/api/admin/people/${encodeURIComponent(id)}`); } catch (error) { apiError(error.message); if (state.route === 'admin-person') { leavePerson(); return; } }
    render();
  }
  function leavePerson() {
    state.route = 'admin-section'; const key = state.admin.section; const data = sectionData(key);
    if (sectionOf(key) && (data === null || data === undefined)) { openSection(key); return; }
    render();
  }
  async function adminSearch() {
    state.admin.query = (document.getElementById('admin-q') || {}).value || '';
    const promo = document.getElementById('admin-f-promo'); state.admin.filters.promo = promo && isFinance() ? promo.value.trim() : '';
    try { state.admin.people = await request(peoplePath()); render(); } catch (error) { apiError(error.message); }
  }

  const chipKeys = { city: 'cities', model: 'models', storage: 'storages' };
  function chipState(action, value) {
    const key = chipKeys[action]; if (!key) return;
    const list = state.editor.filters[key]; const index = list.map(String).indexOf(String(value)); if (index >= 0) list.splice(index, 1); else list.push(action === 'storage' ? Number(value) : value);
  }
  function syncChips(action) {
    const list = state.editor.filters[chipKeys[action]].map(String);
    app.querySelectorAll(`[data-chip-group="${action}"] [data-chip-value]`).forEach(chip => chip.classList.toggle('selected', list.includes(chip.dataset.chipValue)));
    const all = app.querySelector(`[data-chip-all="${action}"]`); if (all) all.classList.toggle('selected', !list.length);
  }
  function editorFiltersFromForm() {
    const filters = state.editor.filters; const mode = state.editor.filters.profitMode || 'pct'; const raw = document.getElementById('profit-value').value;
    filters.price_min = document.getElementById('price-min').value ? Number(document.getElementById('price-min').value) : null;
    filters.price_max = document.getElementById('price-max').value ? Number(document.getElementById('price-max').value) : null;
    delete filters.profit_pct; delete filters.profit_rub; filters[mode === 'pct' ? 'profit_pct' : 'profit_rub'] = raw ? Number(raw) : null;
    const checked = id => document.getElementById(id).checked;
    filters.exclude_words = readWords(document.getElementById('exclude-words').value);
    MORE_SWITCHES.forEach(([id, key]) => { filters[key] = checked(id); });
    filters.price_drops = checked('price-drops'); filters.drops_only = filters.price_drops && checked('drops-only');
    filters.drop_depth = DROP_DEPTHS.includes(Number(filters.drop_depth)) ? Number(filters.drop_depth) : SEARCH_DEFAULTS.drop_depth; return filters;
  }
  function searchParts(f) {
    const set = value => value !== undefined && value !== null && value !== '';
    const low = set(f.price_min), high = set(f.price_max);
    const parts = [low && high ? `${number(f.price_min)} – ${money(f.price_max)}` : low ? `от ${money(f.price_min)}` : high ? `до ${money(f.price_max)}` : 'любая цена'];
    if (set(f.profit_pct)) parts.push(`выгода от ${f.profit_pct}%`); else if (set(f.profit_rub)) parts.push(`выгода от ${money(f.profit_rub)}`);
    const words = Array.isArray(f.exclude_words) ? f.exclude_words : [];
    if (words.length) parts.push(`без: ${words.slice(0, 2).join(', ')}${words.length > 2 ? '…' : ''}`);
    MORE_NOTES.forEach(([key, note]) => { if (f[key] !== undefined && f[key] !== SEARCH_DEFAULTS[key]) parts.push(note); });
    return parts;
  }
  function searchSummary(f) { return searchParts(f).join(' · '); }
  function setProfitMode(mode) {
    const input = document.getElementById('profit-value');
    if (state.editor.filters.profitMode !== mode) { if (input) input.value = ''; delete state.editor.filters.profit_pct; delete state.editor.filters.profit_rub; }
    state.editor.filters.profitMode = mode;
    document.querySelectorAll('[data-profit-mode]').forEach(item => item.classList.toggle('selected', item.dataset.profitMode === mode));
    if (!input) return;
    input.placeholder = PROFIT_HINTS[mode];
    if (mode === 'pct') input.max = '90'; else input.removeAttribute('max');
    input.focus();
  }
  function schedulePreview() { clearTimeout(previewTimer); previewTimer = setTimeout(loadPreview, 400); }
  async function loadPreview() {
    const box = document.getElementById('search-preview'); if (!box || !state.editor) return;
    const turn = ++previewTurn; const f = state.editor.filters;
    const low = document.getElementById('price-min'), high = document.getElementById('price-max');
    const price = input => input.value.trim() === '' ? null : Number(input.value);
    if (!f.cities.length || low.validity.badInput || high.validity.badInput) { box.textContent = ''; return; }
    try {
      const result = await request('/api/searches/preview', { method: 'POST', body: JSON.stringify({ filters: { cities: f.cities, models: f.models, storages: f.storages, price_min: price(low), price_max: price(high) } }) });
      if (turn !== previewTurn || !box.isConnected) return;
      const n = Number(result.week) || 0;
      box.textContent = n ? `За неделю на Авито: ${number(n)} ${plural(n, ['объявление', 'объявления', 'объявлений'])} под модели, память, цену и города. Выгоду и состояние бот проверит в каждом.` : 'За неделю таких не было — попробуйте шире цену или больше моделей.';
    } catch (_) { if (turn === previewTurn) box.textContent = ''; }
  }
  function editorProblem() {
    const read = id => { const input = document.getElementById(id); const raw = input.value.trim(); const value = raw === '' ? null : Number(raw); return { input, value, bad: input.validity.badInput || (value !== null && !Number.isInteger(value)) }; };
    const low = read('price-min'), high = read('price-max'), profit = read('profit-value');
    const amount = (field, title) => field.bad || field.value < 0 ? `${title}: введите целое число` : field.value > MAX_PRICE ? `${title}: не больше 10 000 000 ₽` : '';
    for (const [field, title] of [[low, 'Цена от'], [high, 'Цена до']]) { const text = amount(field, title); if (text) return [field.input, text]; }
    if (low.value !== null && high.value !== null && high.value < low.value) return [high.input, 'Цена до меньше цены от'];
    if ((state.editor.filters.profitMode || 'pct') === 'pct') {
      if (profit.bad || (profit.value !== null && (profit.value < 1 || profit.value > 90))) return [profit.input, 'Выгода: целый процент от 1 до 90'];
    } else if (amount(profit, 'Выгода')) return [profit.input, amount(profit, 'Выгода')];
    const wordsInput = document.getElementById('exclude-words'); const words = readWords(wordsInput.value);
    if (wordsInput.value.length > WORDS.text) return [wordsInput, `Слова-исключения: не больше ${WORDS.text} символов`];
    if (words.some(word => word.length < WORDS.min || word.length > WORDS.long)) return [wordsInput, `Слово-исключение: от ${WORDS.min} до ${WORDS.long} символов`];
    if (words.length > WORDS.max) return [wordsInput, `Слов-исключений не больше ${WORDS.max}`];
    return null;
  }
  function closePhotos() {
    const open = document.querySelectorAll('.photo-overlay'); open.forEach(box => box.remove()); return open.length > 0;
  }
  function goBack() {
    if (closePhotos()) return;
    state.editor = null;
    if (state.route === 'support-thread') { if (state.me.access && state.me.support) { state.route = null; state.tab = 'support'; } else state.route = 'support'; render(); return; }
    if (state.route === 'admin-section') {
      const section = sectionOf(state.admin.section);
      if (section && section.back && section.back(sectionData(section.key), window.ParserApp)) { render(); return; }
    }
    if (state.route === 'admin-person') { leavePerson(); return; }
    state.route = null;
    if (!state.route && state.tab === 'admin') loadAdmin().then(render, () => {});
    render();
  }
  async function reloadSearches() {
    const data = await request('/api/searches'); state.searches = data.items || []; state.limit = limitOf(data.limit, state.limit);
  }
  function repairCard(item) {
    if (!item.id) return '<section class="card"><h2>Ремонт</h2><p class="tiny">Ремонт можно добавить после сохранения товара.</p></section>';
    const repairs = item.repairs || [];
    const total = repairs.reduce((sum, r) => sum + Number(r.amount || 0), 0);
    const rows = repairs.map(r => `<div class="entry-item row"><span><strong>${money(r.amount)}</strong><small>${e(r.comment || 'без комментария')} · ${e(date(r.at))}</small></span>${actionButton('Удалить', 'repair-delete', `data-id="${e(r.id)}"`, 'button secondary small')}</div>`).join('');
    return `<section class="card"><div class="row market-card-head"><h2 style="margin:0">Ремонт</h2>${total ? `<span class="pill">${money(total)}</span>` : ''}</div>${rows ? `<div class="list entry-list">${rows}</div>` : '<p class="tiny">Ремонта пока не было.</p>'}<div class="repair-form"><input class="input" id="repair-amount" type="number" min="1" inputmode="numeric" placeholder="Сумма, ₽" aria-label="Сумма ремонта, ₽"><input class="input" id="repair-comment" maxlength="80" placeholder="Что сделали" aria-label="Что сделали"></div>${actionButton('Добавить ремонт', 'repair-add', '', 'button secondary block')}</section>`;
  }
  function keepStockDraft() {
    const form = document.getElementById('stock-form');
    if (form && state.editingStock) Object.assign(state.editingStock, Object.fromEntries(new FormData(form).entries()));
  }
  async function reloadEditingStock() {
    state.stock = await request('/api/stock');
    const fresh = state.stock.items.find(item => item.id === state.editingStock.id);
    if (fresh) { const draft = state.editingStock; state.editingStock = { ...draft, repairs: fresh.repairs, extra_cost: fresh.extra_cost }; }
    render();
  }
  async function reloadStock() {
    state.stock = await request('/api/stock'); render();
  }
  async function setCity(key) {
    if (!key || key === state.me.city) { state.cityPick = false; render(); return; }
    try { await request('/api/city', { method: 'POST', body: JSON.stringify({ city: key }) }); state.me.city = key; state.cityPick = false; toast(`Город: ${cityTitle(key)}`); render(); } catch (error) { apiError(error.message); }
  }
  async function saveSearch() {
    const filters = editorFiltersFromForm(); const name = document.getElementById('search-name').value.trim();
    if (!filters.cities.length) return toast('Выберите хотя бы один город');
    const problem = editorProblem(); if (problem) { const box = problem[0].closest('details'); if (box) box.open = true; problem[0].focus(); return toast(problem[1]); }
    const { profitMode, ...clean } = filters;
    try {
      await request(state.editor.id ? `/api/searches/${state.editor.id}` : '/api/searches', { method: state.editor.id ? 'PUT' : 'POST', body: JSON.stringify({ name, filters: clean }) });
      await reloadSearches(); state.editor = null; state.route = null; toast('Поиск сохранён'); render();
    } catch (error) { apiError(error.message); }
  }
  async function saveStock() {
    const form = document.getElementById('stock-form'); const data = Object.fromEntries(new FormData(form).entries());
    if (!String(data.title || '').trim()) return toast('Укажите название');
    if (!String(data.buy_price || '').trim()) return toast('Укажите цену покупки');
    if ('sold_price' in data && !String(data.sold_price).trim()) return toast('Укажите цену продажи');
    data.storage_gb = Number(data.storage_gb); data.buy_price = Number(data.buy_price); if ('sold_price' in data) data.sold_price = Number(data.sold_price);
    const editing = state.editingStock && state.editingStock.id;
    try {
      const result = await request(editing ? `/api/stock/${editing}` : '/api/stock', { method: editing ? 'PUT' : 'POST', body: JSON.stringify(data) });
      state.route = null; toast(result && result.warning ? result.warning : 'Товар сохранён'); await reloadStock();
    } catch (error) { apiError(error.message); }
  }
  async function paymentDone(status, before) {
    if (status === 'failed') return toast('Оплата не прошла, попробуйте ещё раз');
    if (status === 'pending') return toast('Платёж обрабатывается, подписка включится сама');
    if (status !== 'paid') return;
    state.promo = 0; state.promoCode = '';
    if (freeAccess(before)) { try { state.me = await request('/api/me'); } catch (_) {} toast('Оплата прошла'); render(); return; }
    await waitForRenewal(before.ends_at || null);
  }
  async function kassaReturn() {
    const wait = state.kassaWait; if (!wait || document.visibilityState === 'hidden') return;
    if (Date.now() - wait.at > 3600000) { state.kassaWait = null; return; }
    let me = null; try { me = await request('/api/me'); } catch (_) { return; }
    const sub = me.sub || {};
    if (sub.ends_at && sub.ends_at !== wait.ends && !['none', 'tester'].includes(sub.status)) { state.kassaWait = null; state.me = me; state.promo = 0; state.promoCode = ''; render(); toast(`Оплата прошла: подписка до ${dateTime(sub.ends_at)}`); }
  }
  document.addEventListener('visibilitychange', kassaReturn);
  if (tg && tg.onEvent) tg.onEvent('activated', kassaReturn);
  async function waitForRenewal(before) {
    toast('Оплата прошла, обновляем подписку…');
    for (let attempt = 0; attempt < RENEWAL_CHECKS; attempt += 1) {
      if (attempt) await new Promise(done => setTimeout(done, 1000));
      let me = null;
      try { me = await request('/api/me'); } catch (_) { continue; }
      const sub = me.sub || {};
      if (sub.ends_at && sub.ends_at !== before && !['none', 'tester'].includes(sub.status)) { state.me = me; render(); toast(`Оплата прошла: подписка до ${dateTime(sub.ends_at)}`); return true; }
    }
    render(); toast('Оплата прошла. Подписка обновится в течение минуты — нажмите «Обновить»');
    return false;
  }
  async function refresh() {
    state.market = null; state.stock = null; state.blocked = null; Object.assign(state.admin, { overview: null, people: null, sales: null, data: {} }); state.loadError = '';
    const section = state.route === 'admin-section' ? state.admin.section : null;
    const person = state.route === 'admin-person' && state.admin.person ? state.admin.person.id : null;
    if (person) state.admin.person = null;
    await loadBase(); await loadTabData(state.tab);
    if (section) await openSection(section);
    if (person && state.route === 'admin-person') await loadPerson(person);
    if (supportRoute()) await loadSupport();
  }
  const GUARDED = ['invoice', 'kassa-pay', 'trial', 'promo', 'sell-stock', 'unsell-stock', 'toggle-pause', 'toggle-search', 'repair-add', 'repair-delete', 'delete-search', 'delete-stock', 'save-search', 'save-stock', 'support-close', 'unblock', 'set-city'];
  const running = new Set();
  function markBusy(button, flag) {
    if (!button) return;
    button.disabled = flag; button.classList.toggle('busy', flag);
    if (flag) button.setAttribute('aria-busy', 'true'); else button.removeAttribute('aria-busy');
  }
  async function guarded(button, key, task) {
    if (running.has(key)) { if (button && button.type === 'checkbox') button.checked = !button.checked; return toast('Подождите, ещё выполняется предыдущее действие'); }
    running.add(key); markBusy(button, true);
    try { return await task(); } finally { running.delete(key); markBusy(button, false); }
  }
  async function runSection(kind, name, target) {
    const admin = state.admin; const key = admin.section; const section = sectionOf(key); const handler = section && section[kind] && section[kind][name];
    if (!handler) return false;
    if (admin.running[key]) {
      toast('Подождите, ещё выполняется предыдущее действие');
      if (kind === 'change') render();
      return true;
    }
    const gen = admin.gen[key] || 0; let failed = false;
    admin.running[key] = true; if (target && 'disabled' in target && kind === 'actions') target.disabled = true;
    try { const result = await handler(target, sectionData(key), window.ParserApp); if (result !== undefined && (admin.gen[key] || 0) === gen) setSectionData(key, result); } catch (error) { failed = true; apiError(error.message); } finally { admin.running[key] = false; if (target && kind === 'actions') target.disabled = false; }
    if ((!failed || kind === 'change') && state.route === 'admin-section' && admin.section === key) render();
    return true;
  }

  document.addEventListener('click', async event => {
    const tab = event.target.closest('[data-tab]'); if (tab) return switchTab(tab.dataset.tab);
    const button = event.target.closest('[data-action]'); if (!button) return;
    const action = button.dataset.action; haptic();
    if (action === 'refresh') return refresh();
    if (state.route === 'admin-section' && !action.startsWith('admin-') && await runSection('actions', action, button)) return;
    if (action.startsWith('admin-')) {
      if (state.admin.busy) return toast('Подождите, ещё выполняется предыдущее действие');
      state.admin.busy = true; button.disabled = true;
      try { await adminAction(action, button); } catch (error) { apiError(error.message); } finally { state.admin.busy = false; button.disabled = false; }
      return;
    }
    if (GUARDED.includes(action)) return guarded(button, `${action}:${button.dataset.id || button.dataset.index || ''}`, () => userAction(action, button));
    return userAction(action, button);
  });
  async function userAction(action, button) {
    if (action === 'back') { goBack(); return; }
    if (action === 'closed-sub') { state.route = 'closed-sub'; render(); return; }
    if (action === 'support') return openSupport();
    if (action === 'forget-me') {
      if (!await confirmBox('Мы удалим ваши данные — поиски, склад, обращения, историю оплат — не позже чем через 10 дней. Подписка пропадёт, отменить нельзя.')) return;
      try { const result = await request('/api/forget-me', { method: 'POST', body: '{}' }); toast(result.result); } catch (error) { apiError(error.message); }
      return;
    }
    if (action === 'support-photo-clear') { const input = document.getElementById('support-photo'); if (input) { input.value = ''; supportPhotoPicked(input); } return; }
    if (action === 'support-close') {
      if (!await confirmBox('Закрыть обращение? Если вопрос вернётся, можно написать новое.')) return;
      try { const result = await request(`/api/support/${encodeURIComponent(button.dataset.id)}/close`, { method: 'POST', body: '{}' }); setSupport(result); toast(result.result || 'Обращение закрыто'); render(); } catch (error) { apiError(error.message); }
      return;
    }
    if (action === 'support-open') { state.supportTicket = Number(button.dataset.id); state.route = 'support-thread'; render(); return; }
    if (action === 'go-subscription') return switchTab('subscription');
    if (action === 'city-pick') { state.cityPick = !state.cityPick; render(); return; }
    if (action === 'set-city') return setCity(button.dataset.city);
    if ((action === 'new-search' || action === 'edit-search') && !state.me.receives) { toast('Поиск объявлений доступен по подписке'); return switchTab('subscription'); }
    if (action === 'new-search') { state.editingSearch = null; state.editor = null; state.route = 'search-editor'; render(); return; }
    if (action === 'edit-search') { state.editor = null; state.editingSearch = clone(state.searches.find(item => String(item.id) === String(button.dataset.id))); state.route = 'search-editor'; render(); return; }
    if (action === 'delete-search') { if (!await confirmBox('Удалить этот поиск?')) return; try { await request(`/api/searches/${button.dataset.id}`, { method: 'DELETE' }); state.searches = state.searches.filter(item => String(item.id) !== String(button.dataset.id)); state.route = null; toast('Поиск удалён'); render(); } catch (error) { apiError(error.message); } return; }
    if (action === 'toggle-search') { const input = button; try { await request(`/api/searches/${input.dataset.id}/active`, { method: 'POST', body: JSON.stringify({ active: input.checked }) }); const item = state.searches.find(x => String(x.id) === String(input.dataset.id)); if (item) item.active = input.checked; const now = mainSearch(); if (now && now.active && String(now.id) !== String(input.dataset.id)) toast(`Теперь работает «${now.name}»`); else if (!input.checked && !state.searches.some(x => x.active)) toast('Поиск выключен — объявления не придут'); render(); } catch (error) { input.checked = !input.checked; apiError(error.message); } return; }
    if (action === 'toggle-pause') { try { await request('/api/pause', { method: 'POST', body: JSON.stringify({ paused: !state.me.paused }) }); state.me.paused = !state.me.paused; render(); } catch (error) { apiError(error.message); } return; }
    if (action === 'save-search') return saveSearch();
    if (action === 'new-stock') { if (!(await consentGiven())) return; state.editingStock = null; state.route = 'stock-editor'; render(); return; }
    if (action === 'edit-stock') { state.editingStock = clone(state.stock.items.find(item => String(item.id) === String(button.dataset.id))); state.route = 'stock-editor'; render(); return; }
    if (action === 'save-stock') return saveStock();
    if (action === 'repair-add') {
      const amount = Number(document.getElementById('repair-amount').value); const comment = document.getElementById('repair-comment').value.trim();
      if (!Number.isInteger(amount) || amount < 1) return toast('Укажите сумму ремонта');
      keepStockDraft();
      try { await request(`/api/stock/${state.editingStock.id}/repairs`, { method: 'POST', body: JSON.stringify({ amount, comment }) }); toast('Ремонт добавлен'); await reloadEditingStock(); } catch (error) { apiError(error.message); }
      return;
    }
    if (action === 'repair-delete') {
      if (!await confirmBox('Удалить запись ремонта?')) return;
      keepStockDraft();
      try { await request(`/api/stock/${state.editingStock.id}/repairs/${button.dataset.id}`, { method: 'DELETE' }); await reloadEditingStock(); } catch (error) { apiError(error.message); }
      return;
    }
    if (action === 'delete-stock') { if (!await confirmBox('Удалить товар?')) return; try { await request(`/api/stock/${button.dataset.id}`, { method: 'DELETE' }); await reloadStock(); } catch (error) { apiError(error.message); } return; }
    if (action === 'sell-stock') { const id = button.dataset.id; const price = await askNumber('За сколько продали, ₽'); if (!price) return; try { await request(`/api/stock/${id}/sell`, { method: 'POST', body: JSON.stringify({ price }) }); toast('Продажа записана'); await reloadStock(); } catch (error) { apiError(error.message); } return; }
    if (action === 'unsell-stock') { const sold = state.stock && state.stock.items.find(item => String(item.id) === String(button.dataset.id)); if (!await confirmBox(sold && sold.sold_price !== null && sold.sold_price !== undefined ? `Вернуть в продажу? Продажа за ${money(sold.sold_price)} пропадёт из сделок` : 'Вернуть в продажу? Продажа пропадёт из сделок')) return; try { await request(`/api/stock/${button.dataset.id}/unsell`, { method: 'POST', body: '{}' }); await reloadStock(); } catch (error) { apiError(error.message); } return; }
    if (action === 'stock-tab') { state.route = null; state.tab = 'stock'; render(); return; }
    if (action === 'deals') { state.route = 'deals'; try { state.deals = await request(`/api/deals?period=${state.dealsPeriod}`); } catch (error) { apiError(error.message); } render(); return; }
    if (action === 'trial') { try { await request('/api/trial', { method: 'POST', body: '{}' }); state.me = await request('/api/me'); toast('Пробный период активирован'); render(); } catch (error) { apiError(error.message); } return; }
    if (action === 'promo') { const code = document.getElementById('promo-code').value.trim(); if (!code) return toast('Введите промокод'); try { const result = await request('/api/promo', { method: 'POST', body: JSON.stringify({ code }) }); state.promo = Number(result.percent) || 0; state.promoCode = state.promo ? code : ''; toast(state.promo ? `Скидка ${state.promo}% применена` : 'Промокод не подходит'); render(); } catch (error) { state.promo = 0; state.promoCode = ''; apiError(error.message); render(); } return; }
    if (action === 'invoice-gate') { if (!state.offerOk) toast('Отметьте согласие с офертой'); return; }
    if (action === 'kassa-pay') { if (!state.offerOk) return toast('Отметьте согласие с офертой'); if (!(await consentGiven())) return; try { const result = await request('/api/payment', { method: 'POST', body: JSON.stringify({ plan: state.planCode, promo: state.promoCode || null, offer: true, method: button.dataset.method || '' }) }); state.kassaWait = { ends: (state.me.sub || {}).ends_at || null, at: Date.now() }; if (tg && tg.openLink) tg.openLink(result.url); else window.open(result.url, '_blank', 'noopener'); toast('Оплатите на странице ЮKassa — подписка включится сама'); } catch (error) { apiError(error.message); } return; }
    if (action === 'invoice') { if (!state.offerOk) return toast('Отметьте согласие с офертой'); if (!state.me.payments_on) return toast('Оплата откроется в ближайшие дни'); if (!(await consentGiven())) return; try { const result = await request('/api/invoice', { method: 'POST', body: JSON.stringify({ plan: state.planCode, promo: state.promoCode || null, offer: true }) }); if (tg && tg.openInvoice) { const before = state.me.sub || {}; tg.openInvoice(result.link, status => paymentDone(status, before)); } else toast('Ссылка на оплату готова'); } catch (error) { apiError(error.message); } return; }
    if (action === 'share-referral') { const link = `https://t.me/share/url?url=${encodeURIComponent(state.me.referral.link)}`; if (tg && tg.openTelegramLink) tg.openTelegramLink(link); else window.open(link, '_blank', 'noopener'); return; }
    if (action === 'copy-referral') { try { await navigator.clipboard.writeText(state.me.referral.link); toast('Ссылка скопирована'); } catch (_) { toast(state.me.referral.link); } return; }
    if (action === 'blocked') { state.route = 'blocked'; render(); return; }
    if (action === 'unblock') { try { await request(`/api/blocked/${button.dataset.index}`, { method: 'DELETE' }); state.blocked.items = state.blocked.items.filter(item => String(item.index) !== String(button.dataset.index)); toast('Продавец разблокирован'); render(); } catch (error) { apiError(error.message); } return; }
  }
  document.addEventListener('submit', async event => {
    event.preventDefault();
    if (event.target.id === 'admin-search-form') return adminSearch();
    if (event.target.id === 'support-form') return sendSupport(event.target);
    if (event.target.id === 'promo-redeem-form') return redeemPromo(event.target);
    if (state.route === 'admin-section' && event.target.id) await runSection('submit', event.target.id, event.target);
  });
  document.addEventListener('input', event => {
    if (event.target.id === 'support-text' && event.target.form) state.supportDrafts[event.target.form.dataset.ticket || 'new'] = event.target.value;
    if (state.route === 'search-editor' && ['price-min', 'price-max'].includes(event.target.id)) schedulePreview();
  });
  document.addEventListener('click', () => document.querySelectorAll('.pick-list').forEach(list => { list.hidden = true; list.parentElement.classList.remove('open'); }));
  document.addEventListener('change', async event => {
    if (['quiet-toggle', 'quiet-from', 'quiet-to'].includes(event.target.id)) return saveQuiet(event.target.id);
    if (event.target.id === 'offer-ok') { state.offerOk = event.target.checked; document.querySelectorAll('.pay-button').forEach(pay => { pay.disabled = !state.offerOk; pay.style.pointerEvents = state.offerOk ? '' : 'none'; }); return; }
    if (event.target.id === 'price-drops' && state.route === 'search-editor') return syncDrops();
    if (event.target.id === 'city-select') { try { const key = event.target.value; await request('/api/city', { method: 'POST', body: JSON.stringify({ city: key }) }); state.me.city = key; const city = (state.options.cities || []).find(item => item.key === key); toast(`Город: ${city ? city.title : key}`); } catch (error) { apiError(error.message); } }
    if (event.target.id === 'ttl-select') { try { await request('/api/ttl', { method: 'POST', body: JSON.stringify({ minutes: Number(event.target.value) }) }); state.me.ttl = Number(event.target.value); const ttlHint = document.getElementById('ttl-hint'); if (ttlHint) ttlHint.hidden = !!state.me.ttl; toast('Настройка сохранена'); } catch (error) { apiError(error.message); } }
    if (event.target.id === 'admin-sales-open') {
      const open = event.target.checked;
      if (!await confirmBox(open ? 'Открыть продажи? Гости смогут оформить подписку.' : 'Закрыть продажи? Гости увидят «Оплата скоро появится».')) { event.target.checked = !open; return; }
      try { state.admin.sales = await request('/api/admin/sales', { method: 'POST', body: JSON.stringify({ open }) }); state.admin.overview = null; toast(open ? 'Продажи открыты' : 'Продажи закрыты'); } catch (error) { event.target.checked = !open; apiError(error.message); }
      render();
    }
    if (event.target.id && event.target.id.startsWith('admin-f-') && event.target.id !== 'admin-f-promo') { state.admin.filters[event.target.id.slice(8)] = event.target.value; return adminSearch(); }
    if (state.route === 'admin-section' && event.target.id && await runSection('change', event.target.id, event.target)) return;
    if (event.target.id === 'market-model') { state.marketModel = event.target.value; await loadMarket(); }
    if (event.target.id === 'market-storage') { state.marketStorage = Number(event.target.value); await loadMarket(); }
    if (event.target.dataset && event.target.dataset.action === 'toggle-search') return;
  });
  document.addEventListener('click', async event => {
    const chip = event.target.closest('[data-chip-action]');
    if (chip && state.route === 'search-editor') { chipState(chip.dataset.chipAction, chip.dataset.chipValue); syncChips(chip.dataset.chipAction); schedulePreview(); }
    const allChip = event.target.closest('[data-chip-all]'); if (allChip && state.route === 'search-editor') { state.editor.filters[chipKeys[allChip.dataset.chipAll]] = []; syncChips(allChip.dataset.chipAll); schedulePreview(); }
    const profit = event.target.closest('[data-profit-mode]'); if (profit && state.route === 'search-editor') setProfitMode(profit.dataset.profitMode);
    const depth = event.target.closest('[data-drop-depth]'); if (depth && !depth.disabled && state.route === 'search-editor') setDropDepth(Number(depth.dataset.dropDepth));
    const adminTile = event.target.closest('[data-admin-section]'); if (adminTile) { haptic(); await openSection(adminTile.dataset.adminSection); }
    const photo = event.target.closest('img[data-photo]'); if (photo && photo.getAttribute('src')) showPhoto(photo.src);
    const offerLink = event.target.closest('.offer-link'); if (offerLink && tg && tg.openLink) { event.preventDefault(); tg.openLink(new URL(offerLink.getAttribute('href'), location.href).href); }
    const tgLink = event.target.closest('.tg-text a'); if (tgLink && tg && tg.openLink) { event.preventDefault(); tg.openLink(tgLink.href); }
    const person = event.target.closest('[data-admin-person]'); if (person) { haptic(); await openPerson(person.dataset.adminPerson); }
    const marketCity = event.target.closest('[data-market-city]'); if (marketCity && marketCity.dataset.marketCity !== state.marketCity) { haptic(); state.marketCity = marketCity.dataset.marketCity; await loadMarket(); }
    const stockFilter = event.target.closest('[data-stock-filter]'); if (stockFilter) { state.stockFilter = stockFilter.dataset.stockFilter; render(); }
    const plan = event.target.closest('[data-plan-code]'); if (plan) { state.planCode = plan.dataset.planCode; render(); }
    const period = event.target.closest('[data-period]'); if (period) { state.dealsPeriod = period.dataset.period; try { state.deals = await request(`/api/deals?period=${encodeURIComponent(state.dealsPeriod)}`); render(); } catch (error) { apiError(error.message); } }
  });
  backButton.addEventListener('click', () => { haptic(); goBack(); });
  refreshButton.addEventListener('click', () => { haptic(); refresh(); });
  function startSky() {
    const canvas = document.getElementById('sky'); const ctx = canvas.getContext('2d');
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const fine = window.matchMedia('(pointer: fine)').matches;
    const LAYERS = [
      { share: .5, r: [.32, .55], drift: .45, sway: .25, glow: .48, amp: .16 },
      { share: .3, r: [.45, .9], drift: 1.1, sway: .55, glow: .5, amp: .3 },
      { share: .12, r: [.8, 1.55], drift: 2.6, sway: 1, glow: .68, amp: .32 },
    ];
    const TINTS = [[236, 241, 255], [255, 244, 230], [214, 226, 255], [246, 247, 252]];
    let stars = []; let width = 0; let height = 0; let meteor = null; let glint = null; let prev = 0;
    let nextMeteor = 2500; let nextGlint = 4000; let aimX = 0; let aimY = 0; let offX = 0; let offY = 0;
    const makeSprite = ([r, g, b]) => {
      const sprite = document.createElement('canvas'); sprite.width = sprite.height = 64;
      const sctx = sprite.getContext('2d'); const glow = sctx.createRadialGradient(32, 32, 0, 32, 32, 32);
      glow.addColorStop(0, 'rgba(255,255,255,1)'); glow.addColorStop(.08, `rgba(${r},${g},${b},.95)`); glow.addColorStop(.2, `rgba(${r},${g},${b},.38)`);
      glow.addColorStop(.46, `rgba(${r},${g},${b},.08)`); glow.addColorStop(1, `rgba(${r},${g},${b},0)`);
      sctx.fillStyle = glow; sctx.fillRect(0, 0, 64, 64);
      return sprite;
    };
    const sprites = TINTS.map(makeSprite);
    const pick = () => { const roll = Math.random(); return roll < .55 ? 0 : roll < .72 ? 3 : roll < .87 ? 2 : 1; };
    const size = () => {
      const ratio = Math.min(window.devicePixelRatio || 1, 3);
      width = window.innerWidth; height = window.innerHeight;
      canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio); ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      const count = Math.min(190, Math.round(width * height / 6500));
      stars = [];
      LAYERS.forEach((layer, depth) => {
        for (let i = 0; i < Math.round(count * layer.share); i++) {
          stars.push({ x: Math.random() * width, y: Math.random() * height, r: layer.r[0] + Math.random() * (layer.r[1] - layer.r[0]), depth,
            p: Math.random() * 6.28, q: Math.random() * 6.28, v: .25 + Math.random() * .7, w: .9 + Math.random() * 1.6,
            dx: layer.drift * (.7 + Math.random() * .3), dy: layer.drift * .32 * (Math.random() - .35), sprite: sprites[pick()] });
        }
      });
    };
    const star = (sprite, x, y, r, alpha) => { const d = r * 9; ctx.globalAlpha = alpha; ctx.drawImage(sprite, x - d / 2, y - d / 2, d, d); };
    const draw = (time, step) => {
      ctx.clearRect(0, 0, width, height);
      const t = time / 1000;
      if (fine) { offX += (aimX - offX) * Math.min(1, step * 2.2); offY += (aimY - offY) * Math.min(1, step * 2.2); }
      else { offX = Math.sin(t / 23) * 5; offY = Math.cos(t / 31) * 3.5; }
      for (const s of stars) {
        const layer = LAYERS[s.depth];
        s.x += s.dx * step; s.y += s.dy * step;
        if (s.x > width + 6) s.x = -6; if (s.y > height + 6) s.y = -6; if (s.y < -6) s.y = height + 6;
        const twinkle = .62 * Math.sin(s.p + t * s.v) + .38 * Math.sin(s.q + t * s.v * s.w);
        const alpha = Math.max(.3, Math.min(1, layer.glow + layer.amp * twinkle));
        star(s.sprite, s.x + offX * layer.sway, s.y + offY * layer.sway, s.r, alpha);
      }
      if (glint) {
        const age = (time - glint.start) / 1800;
        if (age >= 1) glint = null;
        else {
          const a = Math.sin(age * Math.PI) ** 2; const s = glint.star; const layer = LAYERS[s.depth];
          star(s.sprite, s.x + offX * layer.sway, s.y + offY * layer.sway, s.r * (1 + 1.8 * a), Math.min(1, layer.glow + a * .7));
        }
      } else if (time > nextGlint && stars.length) {
        const bright = stars.filter(s => s.depth > 0);
        glint = { start: time, star: bright[Math.floor(Math.random() * bright.length)] || stars[0] };
        nextGlint = time + 6000 + Math.random() * 7000;
      }
      ctx.globalAlpha = 1;
      if (meteor) {
        const age = (time - meteor.start) / meteor.span;
        if (age >= 1) meteor = null;
        else {
          const ease = 1 - (1 - age) ** 2;
          const fade = age < .12 ? age / .12 : (1 - age) ** 1.3;
          const x = meteor.x + ease * meteor.vx; const y = meteor.y + ease * meteor.vy;
          const tx = x - meteor.vx * .32; const ty = y - meteor.vy * .32;
          const line = ctx.createLinearGradient(x, y, tx, ty);
          line.addColorStop(0, `rgba(255,255,255,${.9 * fade})`); line.addColorStop(.25, `rgba(220,228,248,${.42 * fade})`); line.addColorStop(1, 'rgba(255,255,255,0)');
          ctx.strokeStyle = line; ctx.lineWidth = 1.4; ctx.lineCap = 'round'; ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(tx, ty); ctx.stroke();
          star(sprites[0], x, y, 1.15, fade);
          ctx.globalAlpha = 1;
        }
      } else if (time > nextMeteor) {
        const angle = .3 + Math.random() * .32; const speed = 320 + Math.random() * 180;
        meteor = { start: time, span: 1300 + Math.random() * 600, x: Math.random() * width * .75, y: Math.random() * height * .4, vx: Math.cos(angle) * speed, vy: Math.sin(angle) * speed };
        nextMeteor = time + 24000 + Math.random() * 26000;
      }
    };
    const loop = time => {
      if (!document.hidden) { const step = prev ? Math.min((time - prev) / 1000, .1) : 0; prev = time; draw(time, step); } else prev = 0;
      requestAnimationFrame(loop);
    };
    if (fine && !calm) window.addEventListener('pointermove', event => { aimX = (event.clientX / width - .5) * -14; aimY = (event.clientY / height - .5) * -10; }, { passive: true });
    window.addEventListener('resize', () => { size(); if (calm) draw(0, 0); });
    size();
    if (calm) draw(0, 0); else requestAnimationFrame(loop);
  }
  function startSplash() {
    const splash = document.getElementById('splash');
    let seen = false;
    try { seen = sessionStorage.getItem('splash') === '1'; sessionStorage.setItem('splash', '1'); } catch (_) {}
    if (seen) { splash.remove(); return; }
    setTimeout(() => { splash.classList.add('done'); setTimeout(() => splash.remove(), 700); }, 2400);
  }
  window.ParserApp = { request, e, plural, neutral, money, number, date, dayTime, ago, storageTitle, searchSummary, moneyOrDash, orDash, toast, apiError, confirmBox, askNumber, actionButton, haptic, render, tgHtml, loadingBox, photoTag, badgesHtml, state, demo };
  startSky();
  startSplash();
  if (tg) { tg.ready(); tg.expand(); if (['tdesktop', 'macos', 'weba', 'webk', 'web', 'unigram'].includes(tg.platform) && tg.isVersionAtLeast && tg.isVersionAtLeast('8.0') && tg.requestFullscreen) { try { tg.requestFullscreen(); } catch (_) {} } if (tg.setHeaderColor) tg.setHeaderColor('#000000'); if (tg.setBackgroundColor) tg.setBackgroundColor('#000000'); if (tg.BackButton && tg.BackButton.onClick) tg.BackButton.onClick(() => { if (state.route || document.querySelector('.photo-overlay')) goBack(); }); }
  loadBase();
})();
