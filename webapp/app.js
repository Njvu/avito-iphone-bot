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
  const inTelegram = !!(tg && tg.initData);
  const tabs = ['finds', 'searches', 'market', 'more', 'admin'];
  const state = {
    tab: 'finds',
    route: null,
    me: null,
    options: null,
    finds: null,
    searches: [],
    market: null,
    marketModel: '',
    marketStorage: 128,
    marketCity: '',
    blocked: null,
    loading: true,
    demoData: null,
    admin: { section: null, overview: null, data: {}, busy: false, running: {}, gen: {}, errors: {} }
  };
  let toastTimer = 0;
  let enterTimer = 0;

  const e = value => String(value === undefined || value === null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const number = value => Math.round(Number(value) || 0).toLocaleString('ru-RU');
  const money = value => `${number(value)} ₽`;
  const date = value => value ? new Date(value).toLocaleDateString(appLocale, { day: 'numeric', month: 'short' }) : '—';
  const storageTitle = value => Number(value) >= 1024 ? t('{0} ТБ', Number(value) / 1024) : Number(value) ? t('{0} ГБ', value) : t('любая память');
  const plural = (n, forms) => { if (appLang === 'en') return forms[Number(n) === 1 ? 0 : 2]; const a = Math.abs(Math.trunc(Number(n) || 0)) % 100, b = a % 10; return forms[a > 10 && a < 20 ? 2 : b === 1 ? 0 : b > 1 && b < 5 ? 1 : 2]; };
  const LANGS = [['ru', 'Русский'], ['en', 'English']];
  const PROFIT_HINTS = { pct: t('например 10'), rub: t('например 3000') };
  const SEARCH_DEFAULTS = { exclude_words: [], esim_only_ok: true, compare_market: true, mark_suspicious: true, skip_suspicious: false, send_photos: true, send_description: true, show_seller: true, price_drops: false, drop_depth: 250, drops_only: false, fresh_only: false };
  const MORE_SWITCHES = [['esim-only-ok', 'esim_only_ok', t('Присылать iPhone только с eSIM'), t('Выключите, чтобы не получать телефоны, где есть только eSIM без слота под SIM-карту. Если про SIM ничего не сказано — объявление придёт.')], ['compare-market', 'compare_market', t('Сравнивать с рыночной ценой'), t('Рыночная цена — свежая оценка Авито для этой модели, памяти и состояния. В посте будет строка «📊 На 12% ниже средней цены рынка (82 000 ₽)».')], ['mark-suspicious', 'mark_suspicious', t('Помечать подозрительно дешёвые'), t('Если цена в 2,5 раза и больше ниже рыночной, в конце поста будет «⚠️ Подозрительно дёшево» — часто это обман, iCloud или брак.')], ['skip-suspicious', 'skip_suspicious', t('Не присылать подозрительно дешёвые'), t('Такие объявления не придут совсем.')], ['send-photos', 'send_photos', t('Присылать фото'), ''], ['send-description', 'send_description', t('Присылать описание'), ''], ['show-seller', 'show_seller', t('Показывать продавца'), '']];
  const MORE_NOTES = [['esim_only_ok', t('без только-eSIM')], ['compare_market', t('без сравнения с рынком')], ['mark_suspicious', t('без пометки подозрительных')], ['skip_suspicious', t('без подозрительных')], ['send_photos', t('без фото')], ['send_description', t('без описания')], ['show_seller', t('без продавца')], ['price_drops', t('снижения цены')], ['drops_only', t('только снижения')]];
  const DROP_DEPTHS = [50, 150, 250, 500];
  const WORDS = { max: 20, min: 2, long: 30, text: 400 };
  const MAX_PRICE = 10000000;
  let previewTimer = 0, previewTurn = 0;
  const MARKS = { '✅': '✓', '🟢': '●', '🔴': '○', '⛔': '○' };
  const neutral = text => String(text === undefined || text === null ? '' : text).replace(/(✅|🟢|🔴|⛔)\uFE0F?/gu, (_, mark) => MARKS[mark]);

  const demoCount = () => { const query = new URLSearchParams(location.search); const count = Number(query.get('searches')); return query.has('searches') && Number.isInteger(count) && count >= 0 ? count : 3; };
  const demoAt = minutes => new Date(Date.now() - minutes * 60000).toISOString();
  const demoData = () => {
    const query = new URLSearchParams(location.search); const role = query.get('role'); const closed = query.get('closed') === '1';
    return {
    me: {
      id: 1, name: t('Демо-владелец'), access: !closed, closed_text: closed ? t('Это личный бот. Доступ открывает владелец.') : '', paused: false, ttl: 0, quiet: { from: 23, to: 8 },
      today: 8, total: 247, admin: role !== 'user', owner: !['admin', 'user'].includes(role), local: false
    },
    admin: {
      overview: { search: { paused: false, browser: false, last_check_sec: 4, posts_hour: 6, posts_day: 71, blocks_hour: 9, account: true, captcha: false }, autodelete: { hours: 0, choices: [{ hours: 0, title: t('Выкл') }, { hours: 1, title: t('1 ч') }, { hours: 6, title: t('6 ч') }, { hours: 24, title: t('24 ч') }] } }
    },
    finds: {
      items: query.get('finds') === '0' ? [] : [
        { id: '3', title: t('iPhone 13 Pro 128 ГБ'), price: 38500, old_price: null, url: 'https://www.avito.ru/', at: demoAt(5) },
        { id: '2', title: t('iPhone 14 Pro 256 ГБ, в отличном состоянии'), price: 52000, old_price: 57000, url: 'https://www.avito.ru/', at: demoAt(130) },
        { id: '1', title: t('iPhone 12 64 ГБ'), price: null, old_price: null, url: 'https://www.avito.ru/', at: demoAt(2900) }
      ]
    },
    options: {
      cities: [{ key: 'krasnodar', title: t('Краснодар') }, { key: 'moskva', title: t('Москва') }],
      models: ['12', '13', '13 Pro', '14 Pro', '15', '15 Pro', '16', '17 Pro'],
      storages: [64, 128, 256, 512, 1024, 2048],
      ttl: [{ minutes: 0, title: t('Не удалять') }, { minutes: 30, title: t('30 минут') }, { minutes: 60, title: t('1 час') }, { minutes: 480, title: t('8 часов') }, { minutes: 720, title: t('12 часов') }, { minutes: 1440, title: t('24 часа') }]
    },
    searches: {
      items: [
        { id: 1, name: t('Тринадцатый для перепродажи'), active: true, filters: { cities: ['krasnodar', 'moskva'], models: ['13', '13 Pro'], storages: [128, 256], price_min: 18000, price_max: 65000, profit_pct: 15, exclude_words: [t('витрина'), t('ремонт'), t('копия')] } },
        { id: 2, name: t('Айфоны 14 Pro'), active: true, filters: { cities: ['krasnodar'], models: ['14 Pro'], storages: [256], price_min: 45000, price_max: 90000, profit_rub: 7000, esim_only_ok: false, price_drops: true, drop_depth: 150 } },
        { id: 3, name: t('Запасной поиск'), active: false, filters: { cities: ['moskva'], models: ['12'], storages: [128], price_min: 15000, price_max: 35000, profit_pct: 10, skip_suspicious: true, send_photos: false } }
      ].slice(0, demoCount())
    },
    market: {
      model: '15 Pro', storage: 128, storages: [128, 256, 512, 1024], city: 'krasnodar', city_title: t('Краснодар'),
      updated: '2026-11-05', stale: false, conditions: ['Отличное', 'Хорошее', 'Удовлетворительное'],
      avito: [{ condition: 'Отличное', min: 49000, max: 54000, avg: 51500, updated: '2026-11-05', city: t('Краснодар') }, { condition: 'Хорошее', min: 45000, max: 50500, avg: 47750, updated: '2026-11-05', city: t('Краснодар') }, { condition: 'Удовлетворительное', min: 38000, max: 43000, avg: 40500, updated: '2026-11-05', city: t('Краснодар') }],
      history: [{ day: '2026-10-28', values: { 'Отличное': 52000, 'Хорошее': 48200, 'Удовлетворительное': 41000 } }, { day: '2026-10-29', values: { 'Отличное': 51800, 'Хорошее': 48000, 'Удовлетворительное': 40800 } }, { day: '2026-10-30', values: { 'Отличное': 51900, 'Хорошее': 47900, 'Удовлетворительное': 40500 } }, { day: '2026-10-31', values: { 'Отличное': 51500, 'Хорошее': 47600, 'Удовлетворительное': 40500 } }, { day: '2026-11-01', values: { 'Отличное': 51600, 'Хорошее': 47800, 'Удовлетворительное': 40700 } }, { day: '2026-11-02', values: { 'Отличное': 51400, 'Хорошее': 47500, 'Удовлетворительное': 40400 } }, { day: '2026-11-03', values: { 'Отличное': 51200, 'Хорошее': 47400, 'Удовлетворительное': 40200 } }, { day: '2026-11-04', values: { 'Отличное': 51500, 'Хорошее': 47700, 'Удовлетворительное': 40400 } }, { day: '2026-11-05', values: { 'Отличное': 51500, 'Хорошее': 47750, 'Удовлетворительное': 40500 } }],
      trend: { 'Отличное': { last: 51500, change: -500, days: 8 }, 'Хорошее': { last: 47750, change: -450, days: 8 }, 'Удовлетворительное': { last: 40500, change: -500, days: 8 } },
      others: [{ city: 'moskva', title: t('Москва'), ref: { condition: 'Хорошее', min: 43500, max: 48500, avg: 46000, updated: '2026-11-05', city: t('Москва') } }]
    },
    blocked: { items: [{ index: 1, title: t('Магазин «Телефончик»') }, { index: 2, title: t('Иван, рейтинг 3.8') }] }
    };
  };

  function confirmBox(text) {
    return new Promise(resolve => { if (inTelegram && tg.showConfirm) { try { tg.showConfirm(text, resolve); return; } catch (_) {} } resolve(window.confirm(text)); });
  }
  function clone(value) { return JSON.parse(JSON.stringify(value)); }
  function toast(message) {
    toastBox.textContent = neutral(message);
    toastBox.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastBox.classList.remove('show'), 2800);
  }
  function haptic(type = 'light') {
    if (inTelegram && tg.HapticFeedback && tg.HapticFeedback.impactOccurred) tg.HapticFeedback.impactOccurred(type);
  }
  function openUrl(url) {
    if (!/^https?:\/\//i.test(String(url || ''))) return;
    if (inTelegram && tg.openLink) tg.openLink(url); else window.open(url, '_blank', 'noopener');
  }
  function apiError(message) { toast(message || t('Не удалось выполнить запрос')); }
  function setLoading(flag) { state.loading = flag; if (flag) app.innerHTML = `<div class="empty">${t('Загружаем данные…')}</div>`; }

  async function request(path, options = {}) {
    if (demo) return demoRequest(path, options);
    const headers = { 'Content-Type': 'application/json' };
    if (inTelegram) headers.Authorization = `tma ${tg.initData}`; else headers['X-Local'] = '1';
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), Math.min(Number(options.timeout) || 15000, 180000));
    let response;
    try {
      response = await fetch(path, { ...options, signal: controller.signal, headers: { ...headers, ...(options.headers || {}) } });
    } catch (_) {
      throw new Error(t('Нет связи с сервером, попробуйте ещё раз'));
    } finally { clearTimeout(timer); }
    let body = null;
    try { body = await response.json(); } catch (_) { body = {}; }
    if (!response.ok) {
      const error = new Error(body.error || t('Ошибка сервера'));
      error.status = response.status;
      throw error;
    }
    return body;
  }

  function demoRequest(path, options = {}) {
    const method = options.method || 'GET';
    if (!state.demoData) state.demoData = demoData();
    const data = state.demoData;
    if (path === '/api/me') return Promise.resolve(clone(data.me));
    if (path === '/api/options') return Promise.resolve(clone(data.options));
    if (path === '/api/finds') return Promise.resolve(clone(data.finds));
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
    if (path === '/api/blocked' && method === 'GET') return Promise.resolve(clone(data.blocked));
    let body = {};
    try { body = options.body ? JSON.parse(options.body) : {}; } catch (_) {}
    if (path.startsWith('/api/admin/')) {
      const sectionKey = path.split('?')[0].split('/')[3];
      const section = (window.ParserAdminSections || []).find(item => item.key === sectionKey);
      if (section && section.demo) {
        data.sections = data.sections || {}; data.sections[sectionKey] = data.sections[sectionKey] || {};
        const result = section.demo(path, method, body, data.sections[sectionKey]);
        return result instanceof Error ? Promise.reject(result) : Promise.resolve(clone(result === undefined ? { ok: true } : result));
      }
      const admin = data.admin; const route = path.split('?')[0];
      const overview = () => clone({ ...admin.overview, owner: !!data.me.owner });
      if (route === '/api/admin/overview') return Promise.resolve(overview());
      if (route === '/api/admin/pause') { admin.overview.search.paused = !!body.paused; if (data.sections && data.sections.ops) data.sections.ops.browserUntil = 0; return Promise.resolve(overview()); }
      if (route === '/api/admin/autodelete') {
        const auto = admin.overview.autodelete;
        if (method !== 'POST') return Promise.resolve(clone(auto));
        const item = auto.choices.find(choice => choice.hours === body.hours);
        if (!item) return Promise.reject(new Error(t('Проверьте срок')));
        auto.hours = item.hours;
        return Promise.resolve(clone({ ...auto, result: item.hours ? t('Служебные сообщения удалятся через {0}', item.title) : t('Автоудаление служебных сообщений выключено') }));
      }
      return Promise.resolve({});
    }
    if (path === '/api/pause') { data.me.paused = !!body.paused; return Promise.resolve({}); }
    if (path === '/api/ttl') { data.me.ttl = Number(body.minutes); return Promise.resolve({}); }
    if (path === '/api/quiet') { data.me.quiet = body.from !== null ? { from: body.from, to: body.to } : null; return Promise.resolve({}); }
    if (path === '/api/searches/preview') { const f = body.filters || {}; return Promise.resolve({ week: (f.models || []).length ? 9 * f.models.length : 120 }); }
    if (path.startsWith('/api/searches/') && path.endsWith('/active')) {
      const id = Number(path.split('/')[3]); const item = data.searches.items.find(x => x.id === id); if (item) item.active = !!body.active; return Promise.resolve({});
    }
    if (path === '/api/searches' && method === 'POST') { const item = { id: Date.now(), name: body.name || t('Поиск {0}', data.searches.items.length + 1), active: true, filters: body.filters }; data.searches.items.push(item); return Promise.resolve(item); }
    if (path.startsWith('/api/searches/') && method === 'PUT') { const id = Number(path.split('/')[3]); const item = data.searches.items.find(x => x.id === id); if (item) Object.assign(item, body); return Promise.resolve(item || {}); }
    if (path.startsWith('/api/searches/') && method === 'DELETE') { const id = Number(path.split('/')[3]); data.searches.items = data.searches.items.filter(x => x.id !== id); return Promise.resolve({}); }
    if (path.startsWith('/api/blocked/') && method === 'DELETE') { const index = Number(path.split('/')[3]); data.blocked.items = data.blocked.items.filter(x => x.index !== index); return Promise.resolve({}); }
    return Promise.resolve({});
  }

  function messageScreen(title, body) {
    tabbar.style.display = 'none'; backButton.hidden = true;
    app.innerHTML = `<section class="card wide"><h1 class="screen-title">${e(title)}</h1>${body}</section>`;
  }
  async function loadBase() {
    setLoading(true);
    try {
      const me = await request('/api/me');
      state.me = me;
      document.getElementById('admin-tab').hidden = !me.admin;
      if (!me.access) { state.loading = false; render(); return; }
      const options = await request('/api/options');
      state.options = options;
      const searches = await request('/api/searches');
      state.searches = searches.items || [];
      if (!me.admin && state.tab === 'admin') state.tab = 'finds';
      const first = (state.searches.find(item => item.active) || state.searches[0] || {}).filters || {};
      if (!state.marketModel) state.marketModel = (first.models || []).find(model => options.models.includes(model)) || (options.models.includes('15 Pro') ? '15 Pro' : options.models[0]);
      if (!state.marketCity) state.marketCity = (first.cities || []).find(key => options.cities.some(city => city.key === key)) || (options.cities[0] || {}).key || '';
      state.loading = false; render();
      await loadTabData(state.tab);
    } catch (error) {
      state.loading = false;
      if (error.status === 401) { state.me = null; messageScreen(t('Откройте приложение из Telegram'), `<p class="muted">${t('Нажмите кнопку приложения в чате с ботом.')}</p>`); return; }
      app.innerHTML = `<div class="card"><h2>${t('Не получилось загрузить приложение')}</h2><p class="muted">${e(error.message)}</p><button class="button block" data-action="refresh">${t('Повторить')}</button></div>`;
    }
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
      if (tab === 'finds' && !state.finds) state.finds = await request('/api/finds');
      if (tab === 'market' && !state.market) await fetchMarket();
      if (tab === 'more' && !state.blocked) state.blocked = await request('/api/blocked');
      if (tab === 'admin' && state.me && state.me.admin) await loadAdmin();
      state.loadError = '';
    } catch (error) { state.loadError = error.message; apiError(error.message); }
    render();
  }
  async function switchTab(tab) {
    if (!tabs.includes(tab) || !state.me || !state.me.access) return;
    haptic(); state.route = null; state.tab = tab;
    document.querySelectorAll('.tab-button').forEach(button => button.classList.toggle('active', button.dataset.tab === tab));
    await loadTabData(tab);
  }
  function actionButton(label, action, extra = '', className = 'button') { return `<button type="button" class="${className}" data-action="${e(action)}" ${extra}>${e(label)}</button>`; }
  function loadingBox(title) {
    if (state.loadError) return `<section class="card empty"><p>${e(state.loadError)}</p><button type="button" class="button" data-action="refresh">${t('Повторить')}</button></section>`;
    return `<div class="empty">${t('Загружаем {0}…', e(title))}</div>`;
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
    if (inTelegram && tg.BackButton) { if (state.route) tg.BackButton.show(); else tg.BackButton.hide(); }
    if (state.route) tabbar.style.display = 'none'; else tabbar.style.display = 'grid';
    if (!state.me.access) { const closed = String(state.me.closed_text || '').trim(); messageScreen(t('Доступ закрыт'), `<p class="muted closed-text">${e(closed || t('Это личный бот. Доступ открывает владелец.'))}</p><p class="tiny">${t('Ваш ID: {0}', e(state.me.id))}</p>`); return; }
    if (state.route === 'search-editor') renderSearchEditor();
    else if (state.route === 'blocked') renderBlocked();
    else if (state.route === 'admin-section') renderAdminSection();
    else if (state.tab === 'admin') renderAdmin();
    else if (state.tab === 'finds') renderFinds();
    else if (state.tab === 'searches') renderSearches();
    else if (state.tab === 'market') renderMarket();
    else renderMore();
    enhanceSelects();
  }
  function cityTitle(key) { return ((state.options.cities || []).find(city => city.key === key) || {}).title || key; }
  function since(value) {
    const passed = Date.now() - Date.parse(value);
    if (Number.isNaN(passed)) return '';
    const minutes = Math.floor(passed / 60000);
    if (minutes < 1) return t('только что');
    if (minutes < 60) return t('{0} {1} назад', minutes, plural(minutes, [t('минуту'), t('минуты'), t('минут')]));
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return t('{0} {1} назад', hours, plural(hours, [t('час'), t('часа'), t('часов')]));
    const days = Math.floor(hours / 24);
    return t('{0} {1} назад', days, plural(days, [t('день'), t('дня'), t('дней')]));
  }
  const hasPrice = value => value !== null && value !== undefined;
  function findHtml(item, index) {
    const cut = hasPrice(item.price) && hasPrice(item.old_price) && Number(item.old_price) > Number(item.price);
    return `<button type="button" class="find-item" data-find="${index}"><strong class="find-title">${e(item.title || 'iPhone')}</strong><span class="find-price">${hasPrice(item.price) ? money(item.price) : t('Цена не указана')}</span>${cut ? `<span class="find-old">${t('цена была {0}', money(item.old_price))}</span>` : ''}<span class="find-time">${e(since(item.at))}</span></button>`;
  }
  function renderFinds() {
    if (!state.finds) { app.innerHTML = loadingBox(t('находки')); return; }
    const items = state.finds.items || [];
    const stats = `<section class="card wide find-summary"><div class="stats find-stats"><div class="stat"><strong>${e(state.me.today)}</strong><span>${t('сегодня')}</span></div><div class="stat"><strong>${e(state.me.total)}</strong><span>${t('всего')}</span></div></div></section>`;
    app.innerHTML = `<h1 class="screen-title">${t('Находки')}</h1>${stats}${items.length ? `<section class="list find-list">${items.map(findHtml).join('')}</section>` : `<section class="card wide empty">${t('Пока ничего не нашлось. Находки появятся здесь и придут в чат.')}</section>`}`;
  }
  function capital(text) { const value = String(text || ''); return value.charAt(0).toUpperCase() + value.slice(1); }
  function modelsText(f) { const models = f.models || []; return models.length ? `iPhone ${models.slice(0, 3).join(', ')}${models.length > 3 ? ` ${t('и ещё {0}', models.length - 3)}` : ''}` : t('Все модели'); }
  function storagesText(f) { return (f.storages || []).map(storageTitle).join(', ') || t('Любая память'); }
  function searchPills(f) {
    const pills = [[modelsText(f), true], [storagesText(f), false]];
    if ((f.cities || []).length) pills.unshift([(f.cities || []).map(cityTitle).join(', '), false]);
    searchParts(f).forEach((part, index) => pills.push([capital(part), !index]));
    return `<ul class="search-pills" aria-label="${t('Настройки поиска')}">${pills.map(([text, strong]) => `<li class="search-pill${strong ? ' strong' : ''}">${e(text)}</li>`).join('')}</ul>`;
  }
  function searchStateHtml(me, item) {
    const [title, note] = me.paused ? [t('На паузе'), t('объявления не приходят')] : !item.active ? [t('Выключен'), t('включите, чтобы объявления приходили')] : [t('Работает'), t('присылаем свежие объявления')];
    const on = !me.paused && item.active;
    return `<div class="search-state${on ? '' : ' off'}"><span class="status-dot${on ? '' : ' off'}"></span><span><strong>${title}</strong> · ${note}</span></div>`;
  }
  function searchCard(me, item) {
    return `<section class="card search-main${item.active ? '' : ' is-off'}" data-search="${e(item.id)}"><div class="search-main-head"><div class="search-main-title"><h2>${e(item.name)}</h2></div><label class="switch"><input type="checkbox" data-action="toggle-search" data-id="${e(item.id)}" ${item.active ? 'checked' : ''} aria-label="${e(t('Присылать находки поиска «{0}»', item.name))}"><span></span></label></div>${searchStateHtml(me, item)}${searchPills(item.filters || {})}<div class="actions search-main-actions">${actionButton(t('Изменить'), 'edit-search', `data-id="${e(item.id)}" aria-label="${e(t('Изменить поиск «{0}»', item.name))}"`, 'button secondary')}</div></section>`;
  }
  function renderSearches() {
    const me = state.me;
    const hero = `<section class="hero"><img class="hero-logo" src="logo.webp" alt="iPhone Finder"><p class="hero-quote">${t('Вы ищете. Мы находим первыми.')}</p></section>`;
    const searches = [...state.searches].sort((a, b) => Number(a.id) - Number(b.id));
    const cards = searches.length ? `${searches.map(item => searchCard(me, item)).join('')}<button class="add-button wide" data-action="new-search">${t('＋ Добавить поиск')}</button>`
      : `<section class="card wide search-start"><div class="search-mark" aria-hidden="true"><svg viewBox="0 0 48 48"><circle cx="18" cy="22" r="10"/><path d="m25.5 29.5 10 10"/><path d="M12.6 20.6a5.6 5.6 0 0 1 4.2-4.2"/><path d="M20.6 7.2A15 15 0 0 1 32.8 19.4"/><path d="M23.4 2.2A20.5 20.5 0 0 1 37.8 16.6" stroke-opacity=".5"/></svg></div><h2>${t('Создайте свой поиск')}</h2><p class="muted">${t('Выберите модель, память и цену. Свежие объявления с Авито придут в чат, как только появятся.')}</p>${actionButton(t('Создать поиск'), 'new-search', '', 'button green block')}</section>`;
    app.innerHTML = `${hero}${cards}`;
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
    return { id: null, name: '', filters: { cities: (state.options.cities || []).map(city => city.key), models: [], storages: [], price_min: null, price_max: null, ...SEARCH_DEFAULTS, exclude_words: [] } };
  }
  function renderSearchEditorNow() {
    const item = state.editor || state.editingSearch || newSearch();
    const f = item.filters || {};
    const profitPct = f.profit_pct !== undefined && f.profit_pct !== null && f.profit_pct !== '';
    const profitRub = f.profit_rub !== undefined && f.profit_rub !== null && f.profit_rub !== '';
    const mode = f.profitMode || (profitRub ? 'rub' : 'pct');
    const advanced = profitPct || profitRub;
    const more = { ...SEARCH_DEFAULTS, ...f, exclude_words: Array.isArray(f.exclude_words) ? f.exclude_words : [] };
    const models = state.options.models.map(model => ({ key: model, title: model }));
    const storages = state.options.storages.map(storage => ({ key: storage, title: storageTitle(storage) }));
    app.innerHTML = `<h1 class="screen-title">${item.id ? t('Изменить поиск') : t('Новый поиск')}</h1><form class="card search-form" id="search-form">`
      + `<div class="tiny field-hint">${t('Приходят только объявления не старше 24 часов.')}</div>`
      + `<div class="field"><label for="search-name">${t('Название')}</label><input class="input" id="search-name" name="name" maxlength="40" value="${e(item.name)}" placeholder="${t('Необязательно, например «13 Pro на продажу»')}"></div>`
      + `<span class="section-label">${t('Города')}</span>${choiceChips(state.options.cities, f.cities, 'city', '')}`
      + `<span class="section-label">${t('Модели')}</span>${choiceChips(models, f.models, 'model', t('Все модели'))}`
      + `<span class="section-label">${t('Память')}</span>${choiceChips(storages, f.storages, 'storage', t('Любая'))}`
      + `<span class="section-label">${t('Цена, ₽')}</span><div class="form-grid"><input class="input" id="price-min" type="number" min="0" inputmode="numeric" value="${e(f.price_min ?? '')}" placeholder="${t('от — не важно')}" aria-label="${t('Цена от')}"><input class="input" id="price-max" type="number" min="0" inputmode="numeric" value="${e(f.price_max ?? '')}" placeholder="${t('до — не важно')}" aria-label="${t('Цена до')}"></div><div class="tiny field-hint">${t('Пустое поле не учитывается.')}</div><div class="tiny field-hint" id="search-preview" aria-live="polite"></div>`
      + `<details class="more-settings" ${advanced ? 'open' : ''}><summary>${t('Дополнительно')}</summary>`
      + `<span class="section-label">${t('Выгода')}</span><div class="tiny field-hint">${t('Выгода — насколько цена ниже средней цены рынка (середины оценки Авито). Пусто — приходят все объявления в рынке и ниже, то есть не дороже верхней оценки.')}</div><div class="inline-controls"><div class="segmented" id="profit-mode"><button type="button" data-profit-mode="pct" class="${mode === 'pct' ? 'selected' : ''}">%</button><button type="button" data-profit-mode="rub" class="${mode === 'rub' ? 'selected' : ''}">₽</button></div><input class="input" id="profit-value" type="number" min="0"${mode === 'pct' ? ' max="90"' : ''} inputmode="numeric" value="${e(profitPct ? f.profit_pct : profitRub ? f.profit_rub : '')}" placeholder="${PROFIT_HINTS[mode]}" aria-label="${t('Выгода')}"></div>`
      + `</details>${moreSettingsHtml(more)}<div class="actions">${actionButton(t('Сохранить'), 'save-search', '', 'button green')} ${item.id ? actionButton(t('Удалить'), 'delete-search', `data-id="${e(item.id)}"`, 'button red') : actionButton(t('Отмена'), 'back', '', 'button secondary')}</div></form>`;
    state.editor = { ...item, filters: { ...more, cities: [...(f.cities || [])], models: [...(f.models || [])], storages: [...(f.storages || [])], exclude_words: [...more.exclude_words], profitMode: mode } };
  }
  function moreSettingsHtml(f) {
    const drops = f.price_drops === true; const depth = DROP_DEPTHS.includes(Number(f.drop_depth)) ? Number(f.drop_depth) : SEARCH_DEFAULTS.drop_depth;
    const changed = f.exclude_words.length > 0 || Object.keys(SEARCH_DEFAULTS).some(key => key !== 'exclude_words' && f[key] !== SEARCH_DEFAULTS[key]);
    return `<details class="more-settings" id="extra-settings" ${changed ? 'open' : ''}><summary>${t('Ещё настройки')}</summary>`
      + `<span class="section-label">${t('Слова-исключения')}</span><input class="input" id="exclude-words" maxlength="${WORDS.text}" value="${e(f.exclude_words.join(', '))}" placeholder="${t('например: витрина, ремонт, копия')}" aria-label="${t('Слова-исключения')}"><div class="tiny field-hint" style="margin-top:6px">${t('Если слово есть в названии или описании, объявление не придёт. Через запятую.')}</div>`
      + MORE_SWITCHES.map(([id, key, title, hint]) => switchRow(id, title, hint, f[key] === true)).join('')
      + switchRow('price-drops', t('📉 Старые объявления со сниженной ценой'), t('Новые объявления приходят, только если им не больше 5 минут. Включите, чтобы получать и старые — когда продавец снизил цену: «цена снижена с … до …» и пометка «старое объявление». Проверка раз в 15 минут.'), drops)
      + `<div class="drop-depth${drops ? '' : ' muted'}"><span class="section-label">${t('Сколько объявлений смотреть')}</span><div class="segmented" id="drop-depth" role="group" aria-label="${t('Сколько объявлений смотреть')}">${DROP_DEPTHS.map(n => `<button type="button" data-drop-depth="${n}" class="${n === depth ? 'selected' : ''}" aria-pressed="${n === depth}"${drops ? '' : ' disabled'}>${n}</button>`).join('')}</div><div class="tiny field-hint" style="margin-top:6px">${t('Работает, когда включено «Ловить снижение цены». Обычно хватает 250.')}</div></div>`
      + switchRow('drops-only', t('Только снижения'), t('Новые объявления по этому поиску приходить не будут — только подешевевшие.'), drops && f.drops_only === true, !drops)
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
  const cityIn = city => ({ 'Краснодар': t('в Краснодаре'), 'Москва': t('в Москве') })[city] || t('в г. {0}', city);
  function evalScale(market) {
    const ranges = market.avito || [];
    if (!ranges.length) return `<div class="empty">${t('Авито пока не даёт оценку для этой модели и памяти')}</div>`;
    const points = ranges.flatMap(item => [item.min, item.max]);
    const low = Math.min(...points), high = Math.max(...points), pad = (high - low) * .1 || high * .05 || 1;
    const from = low - pad, span = high + pad - from;
    const pos = value => (value - from) / span * 100;
    const rows = ranges.map(item => `<div class="scale-row"><div class="row"><span class="scale-name">${e(t(item.condition))}${item.city && item.city !== market.city_title ? `<em>${e(item.city)}</em>` : ''}${item.updated && market.updated && item.updated < market.updated ? `<em>${t('от {0}', e(date(item.updated)))}</em>` : ''}</span><span class="scale-sum"><strong>${number(item.min)} – ${money(item.max)}</strong><small>${t('ср. {0}', money(item.avg))}</small></span></div><div class="scale-track"><i class="scale-bar" style="left:${pos(item.min).toFixed(2)}%;width:${(pos(item.max) - pos(item.min)).toFixed(2)}%"></i><i class="scale-mid" style="left:${pos(item.avg).toFixed(2)}%"></i></div></div>`).join('');
    return `<div class="scale">${rows}</div>`;
  }
  const chartLines = { 'Отличное': 'chart-line-1', 'Хорошее': 'chart-line-2', 'Удовлетворительное': 'chart-line-3' };
  function trendText(items, condition, trend) {
    if (!trend) { const known = items.filter(item => item.values[condition]); return known.length ? ` · ${money(known[known.length - 1].values[condition])}` : ''; }
    return ` ${t('· {0} · {1} за {2} дн.', money(trend.last), trend.change ? `${trend.change < 0 ? '↓' : '↑'}${money(Math.abs(trend.change))}` : t('без изменений'), trend.days)}`;
  }
  function marketChart(items, conditions, trend) {
    const shown = conditions.filter(condition => items.some(item => item.values[condition]));
    if (!shown.length) return `<div class="empty">${t('История появится после следующих обновлений базы Авито')}</div>`;
    if (items.length < 2) return `<div class="empty">${t('Пока одна оценка — {0}. Линия появится после следующего обновления', e(date(items[0].day).replace(/\.$/, '')))}</div>`;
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
    const legend = `<div class="legend">${shown.map(condition => `<span><i class="legend-line ${chartLines[condition]}"></i>${e(t(condition))}${e(trendText(items, condition, (trend || {})[condition]))}</span>`).join('')}</div>`;
    return `<svg class="chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="${t('Средняя цена Авито по дням')}">${lines}</svg><div class="row tiny chart-days"><span>${e(date(items[0].day))}</span><span>${e(date(items[items.length - 1].day))}</span></div>${legend}`;
  }
  function renderMarket() {
    const market = state.market;
    if (!market) { app.innerHTML = loadingBox(t('рынок')); return; }
    const storages = market.storages && market.storages.length ? market.storages : state.options.storages || [];
    const cities = state.options.cities || [];
    const borrowed = (market.avito || []).find(item => item.city && item.city !== market.city_title);
    const states = (market.avito || []).map(item => item.condition);
    const basis = states.length === 1 ? `${t('Авито оценил только состояние «{0}» — бот сравнивает с этой оценкой все объявления.', e(t(states[0])))} ` : !states.includes('Хорошее') && states.includes('Отличное') ? t('Оценки «Хорошее» у Авито нет — хорошие объявления бот сравнивает с «Отличным». ') : '';
    const others = (market.others || []).map(item => `<button type="button" class="market-other" data-market-city="${e(item.city)}"><span><strong>${e(item.title)}</strong><small>${item.ref ? `«${e(t(item.ref.condition))}» ${number(item.ref.min)} – ${money(item.ref.max)}${item.ref.city && item.ref.city !== item.title ? ` ${t('· как {0}', e(cityIn(item.ref.city)))}` : ''}` : t('Оценки Авито нет')}</small></span></button>`).join('');
    const head = `<h1 class="screen-title">${t('Рынок')}</h1><section class="card wide market-head"><div class="market-pickers"><select class="select" id="market-model" aria-label="${t('Модель')}">${(state.options.models || []).map(model => `<option value="${e(model)}" ${model === market.model ? 'selected' : ''}>iPhone ${e(model)}</option>`).join('')}</select><select class="select" id="market-storage" aria-label="${t('Память')}">${storages.map(storage => `<option value="${e(storage)}" ${Number(storage) === Number(market.storage) ? 'selected' : ''}>${e(storageTitle(storage))}</option>`).join('')}</select></div>${cities.length > 1 ? `<div class="segmented">${cities.map(city => `<button type="button" data-market-city="${e(city.key)}" class="${city.key === market.city ? 'selected' : ''}">${e(city.title)}</button>`).join('')}</div>` : ''}</section>`;
    if (!(market.storages || []).length) { app.innerHTML = `${head}<section class="card market-body"><div class="empty">${t('Авито ещё не оценил iPhone {0}. База цен обновляется каждую ночь', e(market.model))}</div></section>`; return; }
    app.innerHTML = `${head}<section class="card market-body"><div class="row market-card-head"><h2>${t('Оценка Авито')}</h2>${market.updated ? `<span class="pill">${t('обновлено {0}', e(date(market.updated)))}</span>` : ''}</div>${evalScale(market)}<p class="tiny market-note">${t('{0}{1}{2}Выгоду бот считает от средней цены рынка («ср.») для состояния объявления. Без фильтра выгоды приходят все объявления в рынке и ниже.', market.stale ? t('Свежей оценки Авито за двое суток нет — показываем последнюю за неделю. ') : '', borrowed ? `${t('Где Авито не даёт цену по городу, берём {0}, как и в поиске.', e(borrowed.city))} ` : '', basis)}</p></section><section class="card market-body"><div class="row market-card-head"><h2>${t('Цена Авито по дням')}</h2><span class="pill">${e(market.city_title)}</span></div>${marketChart(market.history || [], market.conditions || [], market.trend)}<p class="tiny market-note">${t('Средняя оценка Авито на каждый день.{0}', states.some(state => state !== 'Удовлетворительное') ? t(' «Удовлетворительное» только для справки — объявления бот с ним не сравнивает.') : '')}</p></section>${others ? `<section class="card market-body market-others-card"><h2 class="market-title">${(market.others || []).length > 1 ? t('Другие города') : t('Другой город')}</h2><div class="market-others">${others}</div></section>` : ''}`;
  }
  async function saveQuiet(source) {
    const enabled = document.getElementById('quiet-toggle').checked;
    if (!enabled && source !== 'quiet-toggle') return;
    const from = Number(document.getElementById('quiet-from').value); const to = Number(document.getElementById('quiet-to').value);
    if (enabled && from === to) { toast(t('Начало и конец должны отличаться')); return; }
    try { await request('/api/quiet', { method: 'POST', body: JSON.stringify(enabled ? { from, to } : { from: null, to: null }) }); state.me.quiet = enabled ? { from, to } : null; toast(enabled ? t('Тихие часы включены') : t('Тихие часы выключены')); } catch (error) { document.getElementById('quiet-toggle').checked = !!state.me.quiet; apiError(error.message); }
  }
  function hours(selected) { return Array.from({ length: 24 }, (_, hour) => `<option value="${hour}" ${hour === selected ? 'selected' : ''}>${String(hour).padStart(2, '0')}:00</option>`).join(''); }
  function renderMore() {
    const me = state.me; const quiet = me.quiet || {}; const blocked = state.blocked && state.blocked.items ? state.blocked.items.length : 0; const ttl = state.options.ttl || [];
    app.innerHTML = `<h1 class="screen-title">${t('Ещё')}</h1><section class="more-list"><article class="more-item"><div class="row"><div><h3>${t('Пауза')}</h3><div class="tiny">${t('Пока включена, объявления не приходят')}</div></div><label class="switch"><input id="pause-toggle" type="checkbox" data-action="toggle-pause" ${me.paused ? 'checked' : ''} aria-label="${t('Пауза объявлений')}"><span></span></label></div></article><article class="more-item"><div class="row"><div><h3>${t('Ночью без звука')}</h3><div class="tiny">${t('Тихие часы по московскому времени')}</div></div><label class="switch"><input id="quiet-toggle" type="checkbox" ${me.quiet ? 'checked' : ''} aria-label="${t('Ночью без звука')}"><span></span></label></div><div class="form-grid" style="margin-top:12px"><div class="field"><label for="quiet-from">${t('С')}</label><select class="select" id="quiet-from">${hours(me.quiet ? quiet.from : 0)}</select></div><div class="field"><label for="quiet-to">${t('До')}</label><select class="select" id="quiet-to">${hours(me.quiet ? quiet.to : 8)}</select></div></div></article><article class="more-item"><h3>${t('Чистый чат')}</h3><div class="tiny" style="margin-bottom:9px">${t('Через сколько удалять объявления в чате')}</div><select class="select" id="ttl-select">${ttl.map(option => `<option value="${e(option.minutes)}" ${Number(me.ttl) === Number(option.minutes) ? 'selected' : ''}>${e(option.title)}</option>`).join('')}</select><div class="tiny" id="ttl-hint" style="margin-top:8px" ${Number(me.ttl) ? 'hidden' : ''}>${t('Сейчас посты не удаляются. Чтобы включить, выберите срок.')}</div></article><article class="more-item"><div class="row"><div><h3>${t('Чёрный список продавцов')}</h3><div class="tiny">${t('Скрыто продавцов: {0}', e(blocked))}</div></div>${actionButton(t('Открыть'), 'blocked', '', 'button secondary small')}</div></article>${isOwner() ? `<article class="more-item"><h3>Язык / Language</h3><div class="segmented" style="margin-top:9px">${LANGS.map(([code, title]) => `<button type="button" data-language="${code}" class="${code === appLang ? 'selected' : ''}">${title}</button>`).join('')}</div></article>` : ''}<article class="more-item"><h3>${t('Как это работает')}</h3><p class="muted">${t('Программа следит за новыми объявлениями на Авито, сверяет их с вашими поисками и ценами калькулятора и присылает то, что дешевле рынка.')}</p></article></section>`;
  }
  async function setLanguage(code) {
    if (code === appLang) return;
    try { await request('/api/admin/language', { method: 'POST', body: JSON.stringify({ language: code }) }); location.reload(); } catch (error) { apiError(error.message); }
  }
  function renderBlocked() {
    const items = state.blocked && state.blocked.items ? state.blocked.items : [];
    app.innerHTML = `<h1 class="screen-title">${t('Чёрный список')}</h1><section class="card"><p class="muted">${t('Заблокированные продавцы не попадут в ваши находки.')}</p><div class="list">${items.length ? items.map(item => `<div class="blocked-item row"><span>${e(item.title)}</span><button class="link-button" data-action="unblock" data-index="${e(item.index)}">${t('Разблокировать продавца')}</button></div>`).join('') : `<div class="empty">${t('Список пуст')}</div>`}</div></section>`;
  }
  function isOwner() { return !!(state.me && state.me.owner); }
  function adminSections() { return (window.ParserAdminSections || []).filter(section => !section.owner || isOwner()).sort((a, b) => (a.order || 50) - (b.order || 50)); }
  function tileBadge(section, overview) { const value = overview && section.badge ? section.badge(overview) : ''; return value ? `<span class="pill tile-badge">${e(value)}</span>` : ''; }
  function sectionHint(section) { return typeof section.hint === 'function' ? section.hint(isOwner()) : section.hint || ''; }
  function sectionOf(key) { return adminSections().find(section => section.key === key); }
  function sectionData(key) { return state.admin.data[key]; }
  function setSectionData(key, data) { state.admin.data[key] = data; }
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
        : failed ? `<section class="card empty"><p>${e(failed)}</p><button type="button" class="button" data-admin-section="${e(key)}">${t('Повторить')}</button></section>` : loadingBox(t('раздел'));
    } catch (error) { body = `<section class="card empty">${t('Не удалось показать раздел: {0}', e(error.message))}</section>`; }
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
  const ago = sec => sec === null || sec === undefined ? '—' : sec < 90 ? t('{0} с', sec) : sec < 5400 ? t('{0} мин', Math.round(sec / 60)) : t('{0} ч', Math.round(sec / 3600));
  const dayTime = value => value ? new Date(value).toLocaleString(appLocale, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—';
  async function loadAdmin() { state.admin.overview = await request('/api/admin/overview'); }
  function renderAdmin() {
    const overview = state.admin.overview;
    const tiles = adminSections().map(section => `<button type="button" class="admin-tile" data-admin-section="${e(section.key)}"><strong>${e(section.title)}</strong><small>${e(sectionHint(section))}</small>${tileBadge(section, overview)}</button>`).join('');
    app.innerHTML = `<h1 class="screen-title">${t('Админ')}</h1>${overview ? adminOverviewHtml(overview) : loadingBox(t('обзор'))}${tiles ? `<section class="card wide"><h2>${t('Разделы')}</h2><div class="admin-tiles">${tiles}</div></section>` : ''}`;
  }
  function adminOverviewHtml(data) {
    const s = data.search;
    const state_ = s.captcha ? t('Ждёт капчу') : s.browser ? t('Вход через браузер') : s.paused ? t('Поиск на паузе') : t('Поиск работает');
    const lanes = Array.isArray(s.accounts) && s.accounts.length > 1 ? s.accounts : null;
    const word = account => account === true ? t('есть') : account === false ? t('нет') : t('не определён');
    const lost = lanes ? lanes.filter(lane => lane.account === false).map(lane => lane.n) : [];
    const how = lost.map(n => n === 1 ? t('линия 1 — кнопкой ниже или /browser') : t('линия {0} — /browser{0} в чате с ботом', n)).join(', ');
    const login = lanes ? lanes.map(lane => t('линия {0} — {1}', lane.n, word(lane.account))).join(' · ') + (lost.length ? (data.owner ? t('. Войти: {0}', how) : t('. Сообщите владельцу')) : '')
      : s.account === true ? t('есть') : s.account === false ? (data.owner ? t('нет — войдите через браузер бота') : t('нет — сообщите владельцу')) : t('ещё не проверен');
    const loginButton = (lanes ? lost.includes(1) : s.account === false) && data.owner ? `<div class="actions">${actionButton(t('Войти в Авито'), 'admin-go-ops', '', 'button secondary small')}</div>` : '';
    return `<section class="card wide status-card"><div class="status-row"><div class="status-main"><span class="status-dot ${s.paused || s.captcha ? 'off' : ''}"></span>${state_}</div><div class="row" style="flex:none;gap:8px">${s.captcha && data.owner ? actionButton(t('Решить капчу'), 'admin-go-ops', '', 'button small') : ''}${actionButton(s.paused ? t('Запустить') : t('Пауза'), 'admin-pause', '', 'button secondary small')}</div></div><div class="stats"><div class="stat"><strong>${e(ago(s.last_check_sec))}</strong><span>${t('с последней проверки')}</span></div><div class="stat"><strong>${e(s.posts_hour)} / ${e(s.posts_day)}</strong><span>${t('постов за час / сутки')}</span></div><div class="stat"><strong>${e(s.blocks_hour)}</strong><span>${t('блоков за час')}</span></div></div><div class="tiny">${t('Вход в Авито: {0}', login)}</div>${loginButton}</section>${autodeleteCardHtml(data.autodelete)}`;
  }
  function autodeleteCardHtml(data) {
    if (!data) return '';
    const current = Number(data.hours) || 0;
    const buttons = (data.choices || []).map(item => `<button type="button" data-action="admin-autodelete" data-hours="${e(item.hours)}" class="${Number(item.hours) === current ? 'selected' : ''}" aria-pressed="${Number(item.hours) === current}">${e(item.title)}</button>`).join('');
    return `<section class="card autodelete-card"><h2>${t('Автоудаление служебных сообщений')}</h2><div class="segmented" id="admin-autodelete" role="group" aria-label="${t('Автоудаление служебных сообщений')}">${buttons}</div><div class="tiny" style="margin-top:8px">${t('Технические уведомления в вашем чате с ботом')}</div></section>`;
  }
  async function adminAction(action, button) {
    const admin = state.admin;
    if (action === 'admin-pause') {
      const paused = !admin.overview.search.paused;
      if (paused && !await confirmBox(t('Поставить поиск на паузу? Новые объявления перестанут приходить всем.'))) return;
      if (!paused && admin.overview.search.browser && !await confirmBox(t('Сейчас идёт вход в Авито через браузер бота. Запустить поиск? Вход может прерваться.'))) return;
      admin.overview = await request('/api/admin/pause', { method: 'POST', body: JSON.stringify({ paused }) }); toast(paused ? t('Поиск на паузе') : t('Поиск запущен')); return render();
    }
    if (action === 'admin-autodelete') {
      const hours = Number(button.dataset.hours); const auto = admin.overview && admin.overview.autodelete;
      if (!auto || hours === Number(auto.hours)) return;
      const result = await request('/api/admin/autodelete', { method: 'POST', body: JSON.stringify({ hours }) });
      if (admin.overview) admin.overview.autodelete = { hours: result.hours, choices: result.choices };
      toast(result.result || t('Сохранено')); return render();
    }
    if (action === 'admin-go-ops') return openSection('ops');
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
    const parts = [low && high ? `${number(f.price_min)} – ${money(f.price_max)}` : low ? t('от {0}', money(f.price_min)) : high ? t('до {0}', money(f.price_max)) : t('любая цена')];
    if (set(f.profit_pct)) parts.push(t('выгода от {0}%', f.profit_pct)); else if (set(f.profit_rub)) parts.push(t('выгода от {0}', money(f.profit_rub)));
    const words = Array.isArray(f.exclude_words) ? f.exclude_words : [];
    if (words.length) parts.push(t('без: {0}{1}', words.slice(0, 2).join(', '), words.length > 2 ? '…' : ''));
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
      box.textContent = n ? t('За неделю на Авито: {0} {1} под модели, память, цену и города. Выгоду и состояние бот проверит в каждом.', number(n), plural(n, [t('объявление'), t('объявления'), t('объявлений')])) : t('За неделю таких не было — попробуйте шире цену или больше моделей.');
    } catch (_) { if (turn === previewTurn) box.textContent = ''; }
  }
  function editorProblem() {
    const read = id => { const input = document.getElementById(id); const raw = input.value.trim(); const value = raw === '' ? null : Number(raw); return { input, value, bad: input.validity.badInput || (value !== null && !Number.isInteger(value)) }; };
    const low = read('price-min'), high = read('price-max'), profit = read('profit-value');
    const amount = (field, title) => field.bad || field.value < 0 ? t('{0}: введите целое число', title) : field.value > MAX_PRICE ? t('{0}: не больше 10 000 000 ₽', title) : '';
    for (const [field, title] of [[low, t('Цена от')], [high, t('Цена до')]]) { const text = amount(field, title); if (text) return [field.input, text]; }
    if (low.value !== null && high.value !== null && high.value < low.value) return [high.input, t('Цена до меньше цены от')];
    if ((state.editor.filters.profitMode || 'pct') === 'pct') {
      if (profit.bad || (profit.value !== null && (profit.value < 1 || profit.value > 90))) return [profit.input, t('Выгода: целый процент от 1 до 90')];
    } else if (amount(profit, t('Выгода'))) return [profit.input, amount(profit, t('Выгода'))];
    const wordsInput = document.getElementById('exclude-words'); const words = readWords(wordsInput.value);
    if (wordsInput.value.length > WORDS.text) return [wordsInput, t('Слова-исключения: не больше {0} символов', WORDS.text)];
    if (words.some(word => word.length < WORDS.min || word.length > WORDS.long)) return [wordsInput, t('Слово-исключение: от {0} до {1} символов', WORDS.min, WORDS.long)];
    if (words.length > WORDS.max) return [wordsInput, t('Слов-исключений не больше {0}', WORDS.max)];
    return null;
  }
  function goBack() {
    state.editor = null;
    if (state.route === 'admin-section') {
      const section = sectionOf(state.admin.section);
      if (section && section.back && section.back(sectionData(section.key), window.ParserApp)) { render(); return; }
    }
    state.route = null;
    if (state.tab === 'admin') loadAdmin().then(render, () => {});
    render();
  }
  async function reloadSearches() {
    const data = await request('/api/searches'); state.searches = data.items || [];
  }
  async function saveSearch() {
    const filters = editorFiltersFromForm(); const name = document.getElementById('search-name').value.trim();
    if (!filters.cities.length) return toast(t('Выберите хотя бы один город'));
    const problem = editorProblem(); if (problem) { const box = problem[0].closest('details'); if (box) box.open = true; problem[0].focus(); return toast(problem[1]); }
    const { profitMode, ...clean } = filters;
    try {
      await request(state.editor.id ? `/api/searches/${state.editor.id}` : '/api/searches', { method: state.editor.id ? 'PUT' : 'POST', body: JSON.stringify({ name, filters: clean }) });
      await reloadSearches(); state.editor = null; state.route = null; toast(t('Поиск сохранён')); render();
    } catch (error) { apiError(error.message); }
  }
  async function refresh() {
    state.finds = null; state.market = null; state.blocked = null; Object.assign(state.admin, { overview: null, data: {} }); state.loadError = '';
    const section = state.route === 'admin-section' ? state.admin.section : null;
    await loadBase();
    if (section && state.me) await openSection(section);
  }
  const GUARDED = ['toggle-pause', 'toggle-search', 'delete-search', 'save-search', 'unblock'];
  const running = new Set();
  function markBusy(button, flag) {
    if (!button) return;
    button.disabled = flag; button.classList.toggle('busy', flag);
    if (flag) button.setAttribute('aria-busy', 'true'); else button.removeAttribute('aria-busy');
  }
  async function guarded(button, key, task) {
    if (running.has(key)) { if (button && button.type === 'checkbox') button.checked = !button.checked; return toast(t('Подождите, ещё выполняется предыдущее действие')); }
    running.add(key); markBusy(button, true);
    try { return await task(); } finally { running.delete(key); markBusy(button, false); }
  }
  async function runSection(kind, name, target) {
    const admin = state.admin; const key = admin.section; const section = sectionOf(key); const handler = section && section[kind] && section[kind][name];
    if (!handler) return false;
    if (admin.running[key]) {
      toast(t('Подождите, ещё выполняется предыдущее действие'));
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
      if (state.admin.busy) return toast(t('Подождите, ещё выполняется предыдущее действие'));
      state.admin.busy = true; button.disabled = true;
      try { await adminAction(action, button); } catch (error) { apiError(error.message); } finally { state.admin.busy = false; button.disabled = false; }
      return;
    }
    if (GUARDED.includes(action)) return guarded(button, `${action}:${button.dataset.id || button.dataset.index || ''}`, () => userAction(action, button));
    return userAction(action, button);
  });
  async function userAction(action, button) {
    if (action === 'back') { goBack(); return; }
    if (action === 'new-search') { state.editingSearch = null; state.editor = null; state.route = 'search-editor'; render(); return; }
    if (action === 'edit-search') { state.editor = null; state.editingSearch = clone(state.searches.find(item => String(item.id) === String(button.dataset.id))); state.route = 'search-editor'; render(); return; }
    if (action === 'delete-search') { if (!await confirmBox(t('Удалить этот поиск?'))) return; try { await request(`/api/searches/${button.dataset.id}`, { method: 'DELETE' }); state.searches = state.searches.filter(item => String(item.id) !== String(button.dataset.id)); state.route = null; toast(t('Поиск удалён')); render(); } catch (error) { apiError(error.message); } return; }
    if (action === 'toggle-search') { const input = button; try { await request(`/api/searches/${input.dataset.id}/active`, { method: 'POST', body: JSON.stringify({ active: input.checked }) }); const item = state.searches.find(x => String(x.id) === String(input.dataset.id)); if (item) item.active = input.checked; if (!input.checked && !state.searches.some(x => x.active)) toast(t('Поиск выключен — объявления не придут')); render(); } catch (error) { input.checked = !input.checked; apiError(error.message); } return; }
    if (action === 'toggle-pause') { try { await request('/api/pause', { method: 'POST', body: JSON.stringify({ paused: !state.me.paused }) }); state.me.paused = !state.me.paused; } catch (error) { apiError(error.message); } render(); return; }
    if (action === 'save-search') return saveSearch();
    if (action === 'blocked') { state.route = 'blocked'; render(); return; }
    if (action === 'unblock') { try { await request(`/api/blocked/${button.dataset.index}`, { method: 'DELETE' }); state.blocked.items = state.blocked.items.filter(item => String(item.index) !== String(button.dataset.index)); toast(t('Продавец разблокирован')); render(); } catch (error) { apiError(error.message); } return; }
  }

  document.addEventListener('submit', async event => {
    event.preventDefault();
    if (state.route === 'admin-section' && event.target.id) await runSection('submit', event.target.id, event.target);
  });
  document.addEventListener('input', event => {
    if (state.route === 'search-editor' && ['price-min', 'price-max'].includes(event.target.id)) schedulePreview();
  });
  document.addEventListener('click', () => document.querySelectorAll('.pick-list').forEach(list => { list.hidden = true; list.parentElement.classList.remove('open'); }));
  document.addEventListener('change', async event => {
    if (['quiet-toggle', 'quiet-from', 'quiet-to'].includes(event.target.id)) return saveQuiet(event.target.id);
    if (event.target.id === 'price-drops' && state.route === 'search-editor') return syncDrops();
    if (event.target.id === 'ttl-select') { try { await request('/api/ttl', { method: 'POST', body: JSON.stringify({ minutes: Number(event.target.value) }) }); state.me.ttl = Number(event.target.value); const ttlHint = document.getElementById('ttl-hint'); if (ttlHint) ttlHint.hidden = !!state.me.ttl; toast(t('Настройка сохранена')); } catch (error) { apiError(error.message); } }
    if (state.route === 'admin-section' && event.target.id && await runSection('change', event.target.id, event.target)) return;
    if (event.target.id === 'market-model') { state.marketModel = event.target.value; await loadMarket(); }
    if (event.target.id === 'market-storage') { state.marketStorage = Number(event.target.value); await loadMarket(); }
  });
  document.addEventListener('click', async event => {
    const chip = event.target.closest('[data-chip-action]');
    if (chip && state.route === 'search-editor') { chipState(chip.dataset.chipAction, chip.dataset.chipValue); syncChips(chip.dataset.chipAction); schedulePreview(); }
    const allChip = event.target.closest('[data-chip-all]'); if (allChip && state.route === 'search-editor') { state.editor.filters[chipKeys[allChip.dataset.chipAll]] = []; syncChips(allChip.dataset.chipAll); schedulePreview(); }
    const profit = event.target.closest('[data-profit-mode]'); if (profit && state.route === 'search-editor') setProfitMode(profit.dataset.profitMode);
    const depth = event.target.closest('[data-drop-depth]'); if (depth && !depth.disabled && state.route === 'search-editor') setDropDepth(Number(depth.dataset.dropDepth));
    const adminTile = event.target.closest('[data-admin-section]'); if (adminTile) { haptic(); await openSection(adminTile.dataset.adminSection); }
    const find = event.target.closest('[data-find]'); if (find && state.finds) { haptic(); openUrl(((state.finds.items || [])[Number(find.dataset.find)] || {}).url); }
    const tgLink = event.target.closest('.tg-text a'); if (tgLink && inTelegram && tg.openLink) { event.preventDefault(); tg.openLink(tgLink.href); }
    const language = event.target.closest('[data-language]'); if (language) { haptic(); await setLanguage(language.dataset.language); return; }
    const marketCity = event.target.closest('[data-market-city]'); if (marketCity && marketCity.dataset.marketCity !== state.marketCity) { haptic(); state.marketCity = marketCity.dataset.marketCity; await loadMarket(); }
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
  window.ParserApp = { request, e, plural, neutral, money, number, date, dayTime, storageTitle, searchSummary, toast, apiError, confirmBox, actionButton, haptic, render, tgHtml, loadingBox, state, demo };
  startSky();
  startSplash();
  if (inTelegram) { tg.ready(); tg.expand(); if (['tdesktop', 'macos', 'weba', 'webk', 'web', 'unigram'].includes(tg.platform) && tg.isVersionAtLeast && tg.isVersionAtLeast('8.0') && tg.requestFullscreen) { try { tg.requestFullscreen(); } catch (_) {} } if (tg.setHeaderColor) tg.setHeaderColor('#000000'); if (tg.setBackgroundColor) tg.setBackgroundColor('#000000'); if (tg.BackButton && tg.BackButton.onClick) tg.BackButton.onClick(() => { if (state.route) goBack(); }); }
  loadBase();
})();
