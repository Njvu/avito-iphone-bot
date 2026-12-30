(() => {
  'use strict';

  const base = '/api/admin/revenue';
  const rub = value => `${(Number(value) || 0).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 })} ₽`;
  const RATE = /^\d{1,2}([.,]\d{1,2})?$/;
  const field = id => (document.getElementById(id) || {}).value || '';

  function totalsCard(data, P) {
    const t = data.totals; const rates = data.settings.fee_pct || data.settings.tax_pct;
    const cell = (title, item) => `<div class="stat"><strong>${P.e(rub(item.gross))}</strong><span>${P.e(title)} · ${P.e(item.count)} опл.</span>${rates ? `<span>чистыми ${P.e(rub(item.net))}</span>` : ''}</div>`;
    const note = !rates ? 'Впишите ставки комиссии и налога внизу — появятся суммы «чистыми».'
      : data.estimated ? 'Часть платежей посчитана по текущим ставкам: на дату оплаты ставок ещё не было.' : 'Комиссия и налог — по ставкам на дату каждого платежа.';
    const other = data.other_currency ? ` Платежей в другой валюте: ${data.other_currency}, в суммы не входят.` : '';
    return `<section class="card wide"><div class="row market-card-head"><h2>Итоги</h2><span class="pill">${data.sales_open ? 'продажи открыты' : 'продажи закрыты'}</span></div><div class="stats revenue-stats">${cell('сегодня', t.today)}${cell('за месяц', t.month)}${cell('за год', t.year)}${cell('всего', t.all)}</div><p class="tiny" style="margin:12px 0 0">${P.e(note + other)}</p></section>`;
  }

  function daysCard(data, P) {
    const days = data.days || []; const width = 440; const height = 150; const pad = 14;
    const max = Math.max(...days.map(day => day.gross), 1); const gap = (width - pad * 2) / Math.max(days.length, 1);
    const bars = days.map((day, index) => {
      const h = day.gross ? Math.max(3, (day.gross / max) * 110) : 0;
      return `<rect x="${(pad + index * gap + gap * 0.18).toFixed(1)}" y="${(height - pad - h).toFixed(1)}" width="${(gap * 0.64).toFixed(1)}" height="${h.toFixed(1)}" rx="3" fill="#d7dbe4"><title>${P.e(P.date(day.day))}: ${P.e(rub(day.gross))}, ${P.e(day.count)} опл.</title></rect>`;
    }).join('');
    const sum = days.reduce((acc, day) => acc + day.gross, 0); const count = days.reduce((acc, day) => acc + day.count, 0);
    return `<section class="card"><div class="row market-card-head"><h2>По дням</h2><span class="pill">30 дней</span></div><svg class="chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="Доход по дням"><path class="chart-grid" d="M14 36H426M14 76H426M14 116H426"/>${bars}</svg><div class="row tiny chart-days"><span>${P.e(P.date(days.length ? days[0].day : ''))}</span><span>${P.e(P.date(days.length ? days[days.length - 1].day : ''))}</span></div><div class="tiny" style="margin-top:8px">За 30 дней: ${P.e(rub(sum))} · платежей ${P.e(count)}</div></section>`;
  }

  function monthsCard(data, P) {
    const rows = (data.months || []).filter((month, index) => month.count || index < 3);
    const rates = data.settings.fee_pct || data.settings.tax_pct;
    return `<section class="card"><h2>По месяцам</h2><table class="table"><thead><tr><th>Месяц</th><th>Опл.</th><th>Сумма</th>${rates ? '<th>Чистыми</th>' : ''}</tr></thead><tbody>${rows.map(month => `<tr><td>${P.e(month.title)}</td><td>${P.e(month.count)}</td><td>${P.e(rub(month.gross))}</td>${rates ? `<td>${P.e(rub(month.net))}</td>` : ''}</tr>`).join('')}</tbody></table></section>`;
  }

  function list(items, empty, line) {
    return items.length ? `<div class="list entry-list">${items.map(line).join('')}</div>` : `<div class="empty" style="padding:12px">${empty}</div>`;
  }

  function plansCard(data, P) {
    return `<section class="card"><h2>Сроки</h2>${list(data.plans || [], 'Оплат ещё не было', item => `<div class="entry-item row"><span><strong>${P.e(item.plan)}</strong><small>${P.e(item.count)} опл.</small></span><strong>${P.e(rub(item.gross))}</strong></div>`)}</section>`;
  }

  function promosCard(data, P) {
    const r = data.referrals || {};
    return `<section class="card"><h2>Промокоды и друзья</h2>${list(data.promos || [], 'Оплат с промокодом ещё не было', item => `<div class="entry-item row"><span><strong>${P.e(item.code)}</strong><small>${P.e(item.count)} опл. · скидок ${P.e(rub(item.discount))}</small></span><strong>${P.e(rub(item.gross))}</strong></div>`)}<div class="stats" style="margin-bottom:0"><div class="stat"><strong>${P.e(r.invited || 0)}</strong><span>пришли по ссылке</span></div><div class="stat"><strong>${P.e(r.rewarded || 0)}</strong><span>оплатили</span></div><div class="stat"><strong>${P.e(r.bonus_days || 0)}</strong><span>бонусных дней</span></div></div></section>`;
  }

  function recentCard(data, P) {
    const items = data.recent || [];
    return `<section class="card wide"><h2>Последние платежи</h2>${list(items, 'Платежей пока нет', item => `<div class="entry-item row"><span><strong>${P.e(item.name || (item.username ? `@${item.username}` : `ID ${item.user_id}`))}</strong><small>${P.e(P.dayTime(item.paid_at))} · ${P.e(item.plan)}${item.promo ? ` · ${P.e(item.promo)} −${P.e(item.percent)}%` : ''}</small></span><strong>${P.e(rub(item.gross))}</strong></div>`)}</section>`;
  }

  function settingsCard(data, P) {
    const s = data.settings;
    return `<form class="card wide" id="revenue-settings-form"><h2>Продавец и ставки</h2><div class="field"><label for="revenue-seller">Продавец (ИП, на которого подключена Робокасса)</label><input class="input" id="revenue-seller" maxlength="200" value="${P.e(s.seller)}" placeholder="ИП Фамилия И. О., ИНН" autocomplete="off"></div><div class="form-grid"><div class="field"><label for="revenue-fee">Комиссия Робокассы, %</label><input class="input" id="revenue-fee" inputmode="decimal" value="${P.e(s.fee_pct)}" placeholder="например 3,9"></div><div class="field"><label for="revenue-tax">Налог ИП, %</label><input class="input" id="revenue-tax" inputmode="decimal" value="${P.e(s.tax_pct)}" placeholder="например 6"></div></div><p class="tiny" style="margin:0 0 12px">Каждый платёж запоминает продавца и ставки на дату оплаты. Комиссия и налог считаются от суммы оплаты; возвратов нет.</p><div class="actions">${P.actionButton('Сохранить', 'revenue-save', '', 'button')}${P.actionButton('Выгрузить в Excel', 'revenue-export', '', 'button secondary')}</div></form>`;
  }

  function rateOf(raw, title, P) {
    const text = raw.trim();
    if (text === '') return '';
    if (!RATE.test(text) || Number(text.replace(',', '.')) > 30) { P.toast(`${title}: число от 0 до 30, например 3,9`); return null; }
    return text.replace(',', '.');
  }

  async function save(data, P) {
    const fee = rateOf(field('revenue-fee'), 'Комиссия', P); const tax = rateOf(field('revenue-tax'), 'Налог', P);
    if (fee === null || tax === null) return undefined;
    const result = await P.request(`${base}/settings`, { method: 'POST', body: JSON.stringify({ seller: field('revenue-seller'), fee_pct: fee, tax_pct: tax }) });
    P.toast('Сохранено');
    return result;
  }

  function demoView() {
    const now = new Date(); const iso = shift => new Date(now.getTime() - shift * 3600000).toISOString().slice(0, 19);
    const days = Array.from({ length: 30 }, (_, index) => { const day = new Date(now.getTime() - (29 - index) * 86400000); const count = [0, 1, 2, 0, 3][index % 5]; return { day: day.toISOString().slice(0, 10), count, gross: count * 549, discount: 0, fee: count * 21.41, tax: count * 32.94, net: count * 494.65 }; });
    const sum = (list, key) => Math.round(list.reduce((acc, item) => acc + item[key], 0) * 100) / 100;
    const total = list => ({ count: sum(list, 'count'), gross: sum(list, 'gross'), discount: 0, fee: sum(list, 'fee'), tax: sum(list, 'tax'), net: sum(list, 'net') });
    return {
      totals: { today: total(days.slice(-1)), month: total(days.slice(-5)), year: total(days), all: total(days) },
      days,
      months: Array.from({ length: 12 }, (_, index) => ({ month: '', title: ['ноябрь 2026', 'октябрь 2026', 'сентябрь 2026'][index] || `${12 - index} мес. назад`, ...(index ? { count: 0, gross: 0, net: 0 } : total(days)) })),
      plans: [{ plan: '1 месяц', count: 18, gross: 17982 }, { plan: '1 неделя', count: 12, gross: 6588 }],
      promos: [{ code: 'START', count: 4, gross: 3196, discount: 799 }],
      referrals: { invited: 7, rewarded: 3, bonus_days: 18 },
      recent: [{ paid_at: iso(2), user_id: 7012345, name: 'Тест-Дельта', username: 'demo_delta', plan: '1 месяц', promo: 'START', percent: 20, gross: 799, discount: 200, net: 719.9 },
        { paid_at: iso(26), user_id: 1234567, name: '', username: 'buyer', plan: '1 неделя', promo: '', percent: 0, gross: 549, discount: 0, net: 494.65 }],
      estimated: false, other_currency: 0, sales_open: true, payments_on: false,
      settings: { fee_pct: '3.9', tax_pct: '6', seller: 'ИП Демо Д. Д.' }
    };
  }

  function demo(path, method, body, store) {
    if (!store.view) store.view = demoView();
    const route = path.split('?')[0].slice(base.length);
    if (route === '/summary') return store.view;
    if (route === '/settings') { store.view.settings = { fee_pct: body.fee_pct, tax_pct: body.tax_pct, seller: body.seller }; return store.view; }
    if (route === '/export') return { result: 'Файл с доходами отправлен в чат' };
    return new Error('Не найдено');
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'revenue',
    title: 'Доходы',
    hint: 'платежи, итоги по дням и месяцам, ставки, Excel',
    order: 42,
    owner: true,
    finance: true,
    load: P => P.request(`${base}/summary`),
    render: (data, P) => [totalsCard, daysCard, monthsCard, plansCard, promosCard, recentCard, settingsCard].map(card => card(data, P)).join(''),
    actions: {
      'revenue-save': (button, data, P) => save(data, P),
      'revenue-export': async (button, data, P) => {
        const result = await P.request(`${base}/export`, { method: 'POST', body: '{}', timeout: 60000 });
        P.toast(result.result || 'Файл отправлен в чат');
        return undefined;
      }
    },
    submit: { 'revenue-settings-form': (form, data, P) => save(data, P) },
    demo
  });
})();
