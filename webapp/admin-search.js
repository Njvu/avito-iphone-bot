(() => {
  'use strict';

  const BASE = '/api/admin/search';
  const MAX_REPAIR = 500000;
  const PRICE_COLUMNS = 'grid-template-columns:minmax(0,.9fr) minmax(0,1.5fr) minmax(0,1fr)';
  const VIEWS = [['models', t('Модели')], ['market', t('Рынок')], ['overview', t('Аналитика')], ['repair', t('Ремонт')], ['check', t('Проверка')], ['sellers', t('Продавцы')]];
  const AVITO_PROFILE = /^https:\/\/www\.avito\.ru\/(brands|user)\/[A-Za-z0-9_-]+$/;
  const remembered = { view: 'models', model: '', storage: '', lines: [] };

  const post = (P, path, body, timeout) => P.request(`${BASE}/${path}`, { method: 'POST', body: JSON.stringify(body), timeout });
  const thousands = value => (Number(value) / 1000).toFixed(1).replace(/\.0$/, '').replace('.', ',');
  const range = (P, low, high) => `${P.number(low)}–${P.money(high)}`;
  const defaultModel = status => status.models.tracked[0] || status.models.all[0];
  const inputValue = id => (document.getElementById(id) || { value: '' }).value.trim();

  async function marketOf(P, model, storage) {
    const query = new URLSearchParams({ model });
    if (storage) query.set('storage', storage);
    const market = await P.request(`${BASE}/market?${query}`);
    remembered.model = market.model;
    remembered.storage = market.storage ? String(market.storage) : '';
    return market;
  }

  async function open(data, view, P) {
    const next = { ...data, view: VIEWS.some(([key]) => key === view) ? view : 'models' };
    if (next.view === 'market' && !next.market) next.market = await marketOf(P, remembered.model || defaultModel(next.status), remembered.storage);
    if (next.view === 'overview' && !next.overview) next.overview = await P.request(`${BASE}/overview`);
    remembered.view = next.view;
    return next;
  }

  async function load(P) {
    const status = await P.request(`${BASE}/status`);
    return open({ status, market: null, overview: null, catalog: null, check: null, why: null, notice: '', link: '', seller: '', pending: '' }, remembered.view, P);
  }

  async function slow(data, P, pending, reset, job) {
    Object.assign(data, reset, { pending });
    P.render();
    try { return { ...data, ...await job(), pending: '' }; } finally { data.pending = ''; }
  }

  function tabsHtml(data, P) {
    return `<div class="chips admin-tabs wide">${VIEWS.map(([key, title]) => `<button type="button" class="chip ${data.view === key ? 'selected' : ''}" data-action="search-view" data-view="${key}">${P.e(title)}</button>`).join('')}</div>`;
  }

  function modelsHtml(data, P) {
    const { all, tracked } = data.status.models;
    const on = new Set(tracked);
    const chips = all.map(model => `<button type="button" class="chip ${on.has(model) ? 'selected' : ''}" data-action="search-model" data-model="${P.e(model)}">${P.e(model)}</button>`).join('');
    return `<section class="card wide"><div class="row market-card-head"><h2>${t('Отслеживаемые модели')}</h2><span class="pill">${t('{0} из {1}', P.e(on.size), P.e(all.length))}</span></div><div class="tiny" style="margin-bottom:12px">${t('Нажмите на модель, чтобы включить или выключить. Выключенные модели бот не ищет и не публикует.')}</div><div class="chips">${chips}</div><div class="actions">${P.actionButton(t('Все'), 'search-models-all', '', 'button secondary')}${P.actionButton(t('Ни одной'), 'search-models-none', '', 'button secondary')}</div></section>`;
  }

  function priceGroupsHtml(market, P) {
    return market.rows.map(row => `<span class="section-label">${P.e(P.storageTitle(row.storage))}</span><div class="price-table"><div class="price-head" style="${PRICE_COLUMNS}"><span>${t('Состояние')}</span><span>${t('Вилка')}</span><span>${t('Средняя')}</span></div>${row.conditions.map(item => `<div class="price-line" style="${PRICE_COLUMNS}"><span>${P.e(t(item.condition))}</span><span>${P.e(range(P, item.min, item.max))}</span><span>${P.e(P.money(item.avg))}</span></div>`).join('')}</div>`).join('');
  }

  function modelCardHtml(data, P) {
    const market = data.market;
    if (!market) return '';
    const options = data.status.models.all.map(model => `<option value="${P.e(model)}" ${model === market.model ? 'selected' : ''}>iPhone ${P.e(model)}</option>`).join('');
    const sizes = [['', t('Вся память')], ...market.storages.map(gb => [String(gb), P.storageTitle(gb)])];
    const chips = sizes.map(([value, title]) => `<button type="button" class="chip ${String(market.storage || '') === value ? 'selected' : ''}" data-action="search-storage" data-storage="${P.e(value)}">${P.e(title)}</button>`).join('');
    const empty = market.storage ? t('Для этой памяти оценок пока нет.') : t('Калькулятор Авито ещё не оценил эту модель — оценки обновляются раз в сутки.');
    return `<section class="card wide"><h2>${t('Цены по модели')}</h2><select class="select" id="search-market-model" aria-label="${t('Модель')}">${options}</select><div class="chips" style="margin-top:10px">${chips}</div><div class="tiny" style="margin-top:10px">${t('Калькулятор Авито, {0}. Публикуем, если цена ≤ максимум − {1}; ниже минимума — 🔥.', P.e(market.city), P.e(P.money(market.min_profit)))}</div>${priceGroupsHtml(market, P) || `<div class="empty">${P.e(empty)}</div>`}</section>`;
  }

  function baseCardHtml(data, P) {
    const m = data.status.market;
    const lines = (data.status.lines || []).map(n => `<button type="button" class="chip ${remembered.lines.includes(n) ? 'selected' : ''}" data-action="search-line" data-line="${P.e(n)}">${P.e(n === 10 ? 'X (10)' : n)}</button>`).join('');
    const notice = data.notice ? `<div class="notice" style="margin:12px 0 0">${P.e(data.notice)}</div>` : '';
    const linesLabel = remembered.lines.length ? t('Обновить линейки {0}', remembered.lines.join(', ')) : t('Выберите линейки');
    const linesAttr = remembered.lines.length ? '' : 'disabled';
    return `<section class="card"><div class="row market-card-head"><h2>${t('База цен Авито')}</h2>${P.actionButton(t('Обновить'), 'search-status', '', 'button secondary small')}</div><div class="stats" style="grid-template-columns:repeat(2,minmax(0,1fr));margin-top:0"><div class="stat"><strong>${P.e(P.number(m.count))}</strong><span>${t('вилок в базе')}</span></div><div class="stat"><strong style="font-size:16px">${P.e(P.dayTime(m.updated))}</strong><span>${t('обновлено')}</span></div></div>${P.tgHtml(m.text)}${notice}<div class="actions">${P.actionButton(m.refreshing ? t('База цен обновляется…') : t('Обновить базу цен'), 'search-prices', '', 'button')}</div><div class="tiny" style="margin-top:8px">${t('Около 25 минут запросов к калькулятору Авито, мониторинг идёт параллельно. Итог придёт в чат с ботом.')}</div><div class="field" style="margin:14px 0 0"><label>${t('Только выбранные линейки — несколько минут')}</label><div class="chips">${lines}</div></div><div class="actions">${P.actionButton(linesLabel, 'search-prices-lines', linesAttr, 'button secondary block')}</div></section>`;
  }

  function catalogHtml(data, P) {
    const c = data.catalog;
    let result = '';
    if (data.pending === 'catalog') result = `<div class="empty">${t('Спрашиваю каталог Авито…')}</div>`;
    else if (c) {
      const rows = [[t('Моделей iPhone в каталоге'), c.total], [t('Новых для бота'), c.unknown.length], ...c.unknown.map(item => [item.label, item.id])];
      result = `<div class="detail-list" style="margin-top:12px">${rows.map(([title, value]) => `<div class="row detail-row"><span>${P.e(title)}</span><strong>${P.e(value)}</strong></div>`).join('')}</div>`;
    }
    return `<section class="card"><h2>${t('Новые модели на Авито')}</h2><div class="tiny">${t('Один запрос к Авито: какие iPhone есть в каталоге и каких бот ещё не знает.')}</div>${result}<div class="actions">${P.actionButton(t('Проверить каталог'), 'search-catalog', '', 'button secondary')}</div></section>`;
  }

  function marketHtml(data, P) {
    return modelCardHtml(data, P) + baseCardHtml(data, P) + catalogHtml(data, P);
  }

  function overviewHtml(data, P) {
    const o = data.overview;
    if (!o) return P.loadingBox(t('аналитику'));
    if (!o.updated) return `<section class="card wide empty">${t('Калькулятор Авито ещё не заполнен — оценки появятся в течение часа.')}</section>`;
    const columns = `grid-template-columns:minmax(0,.9fr) repeat(${o.conditions.length},minmax(0,1fr))`;
    const cell = (row, condition) => {
      const item = row.conditions.find(x => x.condition === condition);
      return item ? `${thousands(item.min)}–${thousands(item.max)}` : '—';
    };
    const cards = o.models.map(item => `<section class="card"><div class="row market-card-head"><h2>iPhone ${P.e(item.model)}</h2>${P.actionButton(t('Подробнее'), 'search-market-open', `data-model="${P.e(item.model)}"`, 'button secondary small')}</div><div class="price-table"><div class="price-head" style="${columns}"><span>${t('Память')}</span>${o.conditions.map(c => `<span>${P.e(c.short)}</span>`).join('')}</div>${item.rows.map(row => `<div class="price-line" style="${columns}"><span>${P.e(P.storageTitle(row.storage))}</span>${o.conditions.map(c => `<span>${P.e(cell(row, c.condition))}</span>`).join('')}</div>`).join('')}</div></section>`).join('');
    return `<section class="card wide"><div class="row market-card-head"><h2>${t('Рынок Авито')}</h2><span class="pill">${P.e(P.dayTime(o.updated))}</span></div><div class="tiny">${t('Калькулятор Авито, {0}. Вилка цен по состоянию, тыс. ₽: {1}. Только отслеживаемые модели.', P.e(o.city), P.e(o.conditions.map(c => c.short).join(' · ')))}</div></section>${cards || `<section class="card wide empty">${t('Для отслеживаемых моделей оценок пока нет.')}</section>`}`;
  }

  function repairHtml(data, P) {
    const input = (item, part) => `<input class="input" type="number" min="0" max="${MAX_REPAIR}" step="1" inputmode="numeric" data-repair-model="${P.e(item.model)}" data-repair-part="${part}" value="${item[part] === null ? '' : P.e(item[part])}" placeholder="—" aria-label="${P.e(item.model)}, ${part === 'screen' ? t('экран') : t('крышка')}">`;
    const lines = data.status.repair.map(item => `<div class="price-line"><span>${P.e(item.model)}${item.tracked ? '' : ` <small class="tiny">${t('выкл.')}</small>`}</span>${input(item, 'screen')}${input(item, 'back')}</div>`).join('');
    return `<form class="card wide" id="search-repair-form"><div class="row market-card-head"><h2>${t('Стоимость ремонта')}</h2><span class="pill">${t('экран / крышка')}</span></div><div class="tiny" style="margin-bottom:12px">${t('Пока не учитывается в выгоде. Отслеживаемые модели; пустые поля — не задано.')}</div>${lines ? `<div class="price-table"><div class="price-head"><span>${t('Модель')}</span><span>${t('Экран, ₽')}</span><span>${t('Крышка, ₽')}</span></div>${lines}</div><button type="submit" class="button block" style="margin-top:14px">${t('Сохранить')}</button>` : `<div class="empty">${t('Нет отслеживаемых моделей')}</div>`}</form>`;
  }

  function checkHtml(data, P) {
    const waiting = { check: t('Открываю объявление на Авито — до 1,5 минуты…'), why: t('Ищу объявление в базе…') }[data.pending];
    let result = '';
    if (waiting) result = `<section class="card wide empty">${P.e(waiting)}</section>`;
    else if (data.check) result = `<section class="card wide"><div class="row market-card-head"><h2>${t('Пройдёт ли')}</h2>${P.tgHtml(`<a href="${P.e(data.check.url)}">${t('Открыть ↗')}</a>`)}</div><div class="tg-text">${P.e(P.neutral(data.check.lines.join('\n')))}</div></section>`;
    else if (data.why) result = `<section class="card wide"><h2>${t('Что бот видел')}</h2>${P.tgHtml(data.why.text)}</section>`;
    return `<form class="card wide" id="search-check-form"><h2>${t('Проверить объявление')}</h2><div class="field"><label for="search-check-link">${t('Ссылка на объявление или его номер')}</label><input class="input" id="search-check-link" maxlength="500" autocomplete="off" inputmode="url" placeholder="https://www.avito.ru/…_1234567890" value="${P.e(data.link)}"></div><div class="actions" style="margin-top:4px"><button type="submit" class="button">${t('Пройдёт ли?')}</button>${P.actionButton(t('Почему не ушло'), 'search-why', '', 'button secondary')}</div><div class="tiny" style="margin-top:8px">${t('«Пройдёт ли» открывает объявление на Авито и объясняет, опубликует ли его бот. «Почему не ушло» — что бот видел и решил по этому объявлению, работает и по номеру.')}</div></form>${result}`;
  }

  function sellerHtml(item, P) {
    const path = item.url.replace(/^https:\/\/www\.avito\.ru\//, '');
    const title = AVITO_PROFILE.test(item.url) ? P.tgHtml(`<a href="${P.e(item.url)}">${P.e(path)}</a>`) : `<strong>${P.e(item.url)}</strong>`;
    return `<div class="entry-item row"><div style="min-width:0;overflow-wrap:anywhere">${title}<small>${item.added_at ? t('с {0}', P.e(P.dayTime(item.added_at))) : ''}</small></div>${P.actionButton(t('Разблокировать продавца'), 'search-unblock', `data-url="${P.e(item.url)}"`, 'button secondary small')}</div>`;
  }

  function sellersHtml(data, P) {
    const s = data.status.sellers;
    const items = s.items.map(item => sellerHtml(item, P)).join('');
    const more = s.count > s.items.length ? `<div class="tiny">${t('Показаны последние {0}', P.e(s.items.length))}</div>` : '';
    return `<form class="card wide" id="search-seller-form"><h2>${t('Чёрный список продавцов')}</h2><div class="field"><label for="search-seller-link">${t('Ссылка на профиль продавца')}</label><input class="input" id="search-seller-link" maxlength="500" autocomplete="off" inputmode="url" placeholder="https://www.avito.ru/brands/…" value="${P.e(data.seller)}"></div><div class="actions" style="margin-top:4px"><button type="submit" class="button">${t('Заблокировать')}</button>${P.actionButton(t('Разблокировать'), 'search-unblock-link', '', 'button secondary')}</div><div class="tiny" style="margin-top:8px">${t('Продавец из чёрного списка считается магазином, его объявления людям не приходят.')}</div></form><section class="card wide"><div class="row market-card-head"><h2>${t('Заблокированы админами')}</h2><span class="pill">${P.e(s.count)}</span></div>${items ? `<div class="list entry-list">${items}</div>` : `<div class="empty">${t('Пока никого')}</div>`}${more}</section>`;
  }

  const VIEW_HTML = { models: modelsHtml, market: marketHtml, overview: overviewHtml, repair: repairHtml, check: checkHtml, sellers: sellersHtml };

  function render(data, P) {
    return tabsHtml(data, P) + (VIEW_HTML[data.view] || modelsHtml)(data, P);
  }

  async function setAll(tracked, data, P) {
    const status = await post(P, 'models', { all: tracked });
    P.toast(tracked ? t('Все модели добавлены') : t('Все модели убраны'));
    return { ...data, status, overview: null };
  }

  async function unblock(url, data, P) {
    const result = await post(P, 'unblock', { url });
    P.toast(result.result);
    return { ...data, status: result.status, seller: result.removed && url === data.seller ? '' : data.seller };
  }

  function repairItems(form, data) {
    const known = new Map(data.status.repair.map(item => [item.model, item]));
    const rows = new Map();
    form.querySelectorAll('[data-repair-model]').forEach(input => {
      const model = input.dataset.repairModel;
      rows.set(model, { ...(rows.get(model) || {}), [input.dataset.repairPart]: input.value.trim() });
    });
    const items = [];
    rows.forEach((values, model) => {
      if (values.screen === '' && values.back === '') return;
      if (values.screen === '' || values.back === '') throw new Error(t('iPhone {0}: укажите и экран, и крышку', model));
      const screen = Number(values.screen); const back = Number(values.back);
      if (![screen, back].every(value => Number.isInteger(value) && value >= 0 && value <= MAX_REPAIR)) throw new Error(t('iPhone {0}: целое число от 0 до 500 000 ₽', model));
      const old = known.get(model);
      if (!old || old.screen !== screen || old.back !== back) items.push({ model, screen, back });
    });
    return items;
  }

  const actions = {
    'search-view': (button, data, P) => open(data, button.dataset.view, P),
    'search-model': async (button, data, P) => {
      const model = button.dataset.model;
      const tracked = !data.status.models.tracked.includes(model);
      const status = await post(P, 'models', { model, tracked });
      P.toast(`iPhone ${model} ${tracked ? t('добавлен') : t('убран')}`);
      return { ...data, status, overview: null };
    },
    'search-models-all': (button, data, P) => setAll(true, data, P),
    'search-models-none': async (button, data, P) => {
      if (!await P.confirmBox(t('Выключить все модели? Бот перестанет искать и публиковать находки.'))) return undefined;
      return setAll(false, data, P);
    },
    'search-storage': async (button, data, P) => ({ ...data, market: await marketOf(P, data.market.model, button.dataset.storage) }),
    'search-market-open': async (button, data, P) => {
      remembered.view = 'market';
      return { ...data, view: 'market', market: await marketOf(P, button.dataset.model, '') };
    },
    'search-prices': async (button, data, P) => {
      if (!await P.confirmBox(t('Обновить базу цен Авито сейчас? Это около 25 минут запросов к калькулятору, мониторинг идёт параллельно. Итог придёт в чат с ботом.'))) return undefined;
      const result = await post(P, 'prices', {});
      P.toast(result.busy ? t('База цен уже обновляется') : t('Обновление базы цен запущено'));
      return { ...data, status: result.status, notice: result.message };
    },
    'search-line': async button => {
      const n = Number(button.dataset.line);
      remembered.lines = remembered.lines.includes(n) ? remembered.lines.filter(x => x !== n) : [...remembered.lines, n].sort((a, b) => a - b);
      return undefined;
    },
    'search-prices-lines': async (button, data, P) => {
      if (!remembered.lines.length) return undefined;
      if (!await P.confirmBox(t('Обновить базу цен для линеек {0}? Оба города, вся память. Итог придёт в чат с ботом.', remembered.lines.join(', ')))) return undefined;
      const result = await post(P, 'prices', { lines: remembered.lines });
      P.toast(result.busy ? t('Начну сразу после текущего обновления') : t('Обновление линеек запущено'));
      return { ...data, status: result.status, notice: result.message };
    },
    'search-status': async (button, data, P) => ({ ...data, status: await P.request(`${BASE}/status`), notice: '' }),
    'search-catalog': (button, data, P) => slow(data, P, 'catalog', { catalog: null }, async () => ({ catalog: await post(P, 'catalog', {}, 170000) })),
    'search-why': (button, data, P) => {
      const link = inputValue('search-check-link');
      if (!link) throw new Error(t('Вставьте ссылку на объявление или его номер'));
      return slow(data, P, 'why', { link, check: null, why: null }, async () => ({ why: await P.request(`${BASE}/why?${new URLSearchParams({ link })}`) }));
    },
    'search-unblock-link': (button, data, P) => {
      const url = inputValue('search-seller-link');
      if (!url) throw new Error(t('Вставьте ссылку на профиль продавца'));
      return unblock(url, { ...data, seller: url }, P);
    },
    'search-unblock': (button, data, P) => unblock(button.dataset.url, data, P)
  };

  const change = {
    'search-market-model': async (target, data, P) => ({ ...data, market: await marketOf(P, target.value, '') })
  };

  const submit = {
    'search-repair-form': async (form, data, P) => {
      const items = repairItems(form, data);
      if (!items.length) { P.toast(t('Изменений нет')); return undefined; }
      const status = await post(P, 'repair', { items });
      P.toast(items.length === 1 ? t('Ремонт iPhone {0}: экран {1}, крышка {2}', items[0].model, P.money(items[0].screen), P.money(items[0].back)) : t('Сохранено моделей: {0}', items.length));
      return { ...data, status };
    },
    'search-check-form': (form, data, P) => {
      const link = inputValue('search-check-link');
      if (!link) throw new Error(t('Вставьте ссылку на объявление'));
      return slow(data, P, 'check', { link, check: null, why: null }, async () => ({ check: await post(P, 'check', { url: link }, 100000) }));
    },
    'search-seller-form': async (form, data, P) => {
      const url = inputValue('search-seller-link');
      if (!url) throw new Error(t('Вставьте ссылку на профиль продавца'));
      if (!await P.confirmBox(t('Заблокировать продавца? Его объявления перестанут публиковаться.'))) return { ...data, seller: url };
      const result = await post(P, 'block', { url });
      P.toast(result.result);
      return { ...data, status: result.status, seller: '' };
    }
  };

  const DEMO = {
    models: ['X', 'XR', 'XS', 'XS Max', '11', '11 Pro', '11 Pro Max', '12 mini', '12', '12 Pro', '12 Pro Max', '13 mini', '13', '13 Pro', '13 Pro Max', '14', '14 Plus', '14 Pro', '14 Pro Max', '15', '15 Plus', '15 Pro', '15 Pro Max', '16e', '16', '16 Plus', '16 Pro', '16 Pro Max', '17', '17e', 'Air', '17 Pro', '17 Pro Max', '18 Pro', '18 Pro Max', 'Duo'],
    conditions: [{ condition: 'Отличное', short: t('отл') }, { condition: 'Хорошее', short: t('хор') }],
    city: t('Краснодар'),
    profile: /\/(brands|user)\/([A-Za-z0-9_-]+)/g
  };
  const two = value => String(value).padStart(2, '0');
  const local = date => `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}T${two(date.getHours())}:${two(date.getMinutes())}:${two(date.getSeconds())}`;
  const short = date => `${two(date.getDate())}.${two(date.getMonth() + 1)} ${two(date.getHours())}:${two(date.getMinutes())}`;

  function demoRows(model, storage) {
    const index = DEMO.models.indexOf(model);
    if (index < 0 || index > 32) return [];
    const sizes = index < 7 ? [64, 256] : model.includes('Pro Max') ? [256, 512, 1024] : [128, 256, 512];
    return sizes.filter(gb => !storage || gb === storage).map(gb => {
      const top = Math.round((12000 + index * 2600 + sizes.indexOf(gb) * 5000) / 500) * 500;
      const pair = (condition, min, max) => ({ condition, short: condition === 'Отличное' ? t('отл') : t('хор'), min, max, avg: Math.floor((min + max) / 2) });
      return { storage: gb, conditions: [pair('Отличное', top - 4000, top), pair('Хорошее', top - 8500, top - 3500)] };
    });
  }

  function demoSeed(store) {
    if (store.ready) return;
    const now = Date.now();
    Object.assign(store, {
      ready: true, tracked: DEMO.models.slice(4, 33), refreshing: false, since: null,
      updated: new Date(now - 5 * 3600000),
      repair: { '13 Pro': [9000, 4000], '14 Pro': [14500, 6000], '15 Pro': [19000, 7500] },
      sellers: [{ url: 'https://www.avito.ru/brands/i_store_krd', added_at: local(new Date(now - 3 * 86400000)) }, { url: 'https://www.avito.ru/user/5a1b2c3d4e5f', added_at: local(new Date(now - 9 * 86400000)) }]
    });
  }

  function demoStatus(store) {
    const count = DEMO.models.reduce((sum, model) => sum + demoRows(model).length * DEMO.conditions.length, 0);
    const progress = store.refreshing ? t('\n⏳ Идёт обновление цен с {0}: обновлено {1} из ~{2}', short(store.since).slice(6), Math.min(count, Math.round((Date.now() - store.since) / 4000)), count) : '';
    return {
      models: { all: DEMO.models, tracked: DEMO.models.filter(model => store.tracked.includes(model)) },
      market: { count, updated: local(store.updated), refreshing: store.refreshing, text: t('калькулятор Авито, вилок {0} (отл · хор), обновлено {1}{2}', count, short(store.updated), progress) },
      repair: DEMO.models.filter(model => store.tracked.includes(model) || store.repair[model]).map(model => ({ model, tracked: store.tracked.includes(model), screen: store.repair[model] ? store.repair[model][0] : null, back: store.repair[model] ? store.repair[model][1] : null })),
      sellers: { count: store.sellers.length, items: store.sellers.slice() },
      lines: [10, 11, 12, 13, 14, 15, 16, 17, 18]
    };
  }

  function demoProfiles(url) {
    return typeof url === 'string' ? [...url.matchAll(DEMO.profile)].map(match => `https://www.avito.ru/${match[1]}/${match[2]}`) : [];
  }

  function demo(path, method, body, store) {
    demoSeed(store);
    const [route, search] = path.split('?');
    const query = new URLSearchParams(search || '');
    const name = route.slice(BASE.length + 1);
    if (name === 'status') return demoStatus(store);
    if (name === 'models') {
      const models = body.all !== undefined ? DEMO.models : [body.model];
      const tracked = body.all !== undefined ? body.all : body.tracked;
      if (!models.every(model => DEMO.models.includes(model))) return new Error(t('Выберите модель из списка'));
      store.tracked = tracked ? [...new Set([...store.tracked, ...models])] : store.tracked.filter(model => !models.includes(model));
      return demoStatus(store);
    }
    if (name === 'market') {
      const model = query.get('model'); const storage = Number(query.get('storage')) || null;
      if (!DEMO.models.includes(model)) return new Error(t('Выберите модель из списка'));
      return { model, storage, storages: demoRows(model).map(row => row.storage), rows: demoRows(model, storage), updated: local(store.updated), city: DEMO.city, min_profit: 1000 };
    }
    if (name === 'overview') {
      const models = DEMO.models.filter(model => store.tracked.includes(model)).map(model => ({ model, rows: demoRows(model) })).filter(item => item.rows.length);
      return { updated: local(store.updated), city: DEMO.city, models, conditions: DEMO.conditions };
    }
    if (name === 'repair') {
      (body.items || []).forEach(item => { store.repair[item.model] = [item.screen, item.back]; });
      return demoStatus(store);
    }
    if (name === 'prices' && body.lines && body.lines.length) return { busy: false, message: t('Обновляю базу цен для линеек {0} — города с поисками. Итог придёт в чат с ботом.', body.lines.join(', ')), status: { ...demoStatus(store), market: { ...demoStatus(store).market, refreshing: true } } };
    if (name === 'prices') {
      const busy = store.refreshing;
      if (!busy) Object.assign(store, { refreshing: true, since: Date.now() });
      return { busy, message: busy ? t('База цен уже обновляется — сообщение о завершении придёт в чат с ботом.') : t('Обновляю базу цен по калькулятору Авито: все модели, память и состояния. Это около 25 минут, мониторинг идёт параллельно. Итог придёт в чат с ботом.'), status: demoStatus(store) };
    }
    if (name === 'catalog') return { total: 37, unknown: [{ label: 'iPhone 17 Fold', id: 98765432 }] };
    if (name === 'check') {
      if (typeof body.url !== 'string' || !/^https:\/\/([a-z0-9-]+\.)*avito\.ru\//i.test(body.url.trim())) return new Error(t('Пришлите ссылку на объявление Авито: https://www.avito.ru/…'));
      return { url: body.url.trim().split('?')[0], lines: [t('📄 iPhone 13 Pro, 256 ГБ'), t('💰 52 000 ₽ · состояние «Отличное»'), t('🕒 Сегодня 14:05 · 👤 Андрей (Частное лицо)'), t('📱 iPhone 13 Pro, 256 ГБ'), t('📊 вилка «Отличное»: 50 500–55 000 ₽, порог 54 000 ₽'), t('✅ В РЫНКЕ'), t('✅ Прошло бы — бот опубликует')] };
    }
    if (name === 'why') {
      const link = (query.get('link') || '').trim();
      const id = /^\d{1,20}$/.test(link) ? link : ((link.split('?')[0].match(/_(\d{6,})$/) || [])[1]);
      if (!id) return new Error(t('Пришлите ссылку на объявление Авито или его номер'));
      return { text: `<b>${t('🔎 Объявление {0}', id)}</b>${t('\niPhone 13 Pro 256 ГБ · 52000 ₽ · Краснодар · Андрей\nВпервые увидел: 2026-11-05 14:05:12\n11-05 14:05 — новое, ниже рынка\n11-05 14:05 — опубликовано в группу')}` };
    }
    if (name === 'block' || name === 'unblock') {
      const profiles = demoProfiles(body.url);
      if (!profiles.length) return new Error(t('Пришлите ссылку на профиль продавца: https://www.avito.ru/brands/… или /user/…'));
      if (name === 'block') {
        profiles.filter(url => !store.sellers.some(item => item.url === url)).forEach(url => store.sellers.unshift({ url, added_at: local(new Date()) }));
        return { result: t('Продавец заблокирован, его объявления больше не публикуются ({0} ID).', profiles.length), status: demoStatus(store) };
      }
      const before = store.sellers.length;
      store.sellers = store.sellers.filter(item => !profiles.includes(item.url));
      const removed = store.sellers.length < before;
      return { removed, result: removed ? t('Продавец разблокирован.') : t('Этого продавца нет в чёрном списке.'), status: demoStatus(store) };
    }
    return new Error(t('Не найдено'));
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'search', title: t('Поиск и цены'), hint: t('модели, цены Авито, ремонт, продавцы'), order: 20, owner: true,
    load, render, actions, change, submit, demo
  });
})();
