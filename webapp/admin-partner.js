(() => {
  'use strict';

  const base = '/api/admin/partner';
  const MONTHS = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь', 'ноябрь', 'декабрь'];
  const NUMBER = /^[+-]?\d{1,9}([.,]\d{1,2})?$/;
  const MONTH_KEY = /^\d{4}-(0[1-9]|1[0-2])$/;
  const ACTIONS = { entry: 'корректировка', void: 'корректировка отменена', layout: 'изменён интерфейс второго владельца' };
  const ui = { pid: '', month: '', drafts: {}, open: {} };

  const rub = value => `${(Number(value) || 0).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 })} ₽`;
  const signedRub = value => (Number(value) > 0 ? `+${rub(value)}` : Number(value) < 0 ? `−${rub(-value)}` : rub(0));
  const signedPct = value => `${Number(value) > 0 ? '+' : Number(value) < 0 ? '−' : ''}${Math.abs(Number(value)).toLocaleString('ru-RU', { maximumFractionDigits: 2 })}%`;
  const valueText = item => (item.kind === 'percent' ? signedPct(item.value) : signedRub(item.value));
  const title = key => (typeof key === 'string' && MONTH_KEY.test(key) ? `${MONTHS[Number(key.slice(5)) - 1]} ${key.slice(0, 4)}` : '');
  const shift = (key, by) => { const index = Number(key.slice(0, 4)) * 12 + Number(key.slice(5)) - 1 + by; return `${Math.floor(index / 12)}-${String(index % 12 + 1).padStart(2, '0')}`; };
  const who = (data, actor) => (actor === null || actor === undefined ? 'автоматически' : (data.names || {})[String(actor)] || `ID ${actor}`);
  const viewPath = () => `${base}/view${ui.pid ? `?id=${encodeURIComponent(ui.pid)}` : ''}`;
  const post = (P, route, body) => P.request(`${base}${route}`, { method: 'POST', body: JSON.stringify(body) });
  const parse = raw => Number(String(raw || '').replace(/\s/g, '').replace(/[−–]/g, '-').replace(',', '.'));

  const mine = () => { const P = window.ParserApp; return !!(P && P.state.route === 'admin-section' && P.state.admin.section === 'partner'); };
  function remember(event) {
    const t = event.target;
    if (!t || !t.name || !mine()) return;
    if (t.type === 'radio') { if (t.checked) ui.drafts[t.name] = t.value; } else if (t.type === 'checkbox') ui.drafts[`${t.name}:${t.value}`] = t.checked;
    else ui.drafts[t.name] = t.value;
    if (t.name.startsWith('entry-')) live();
  }
  document.addEventListener('input', remember);
  document.addEventListener('change', remember);
  document.addEventListener('toggle', event => { const t = event.target; if (t && t.dataset && t.dataset.fold && mine()) ui.open[t.dataset.fold] = t.open; }, true);
  const draft = (name, fallback) => (Object.prototype.hasOwnProperty.call(ui.drafts, name) ? ui.drafts[name] : fallback);
  const forget = prefix => Object.keys(ui.drafts).forEach(key => { if (key.startsWith(prefix)) delete ui.drafts[key]; });
  const field = name => document.querySelector(`#app [name="${name}"]`);
  const value = name => { const el = field(name); return el ? el.value.trim() : ''; };
  const picked = name => { const el = document.querySelector(`#app [name="${name}"]:checked`); return el ? el.value : ''; };

  function chosen(data) {
    const key = ui.month || data.current;
    return (data.months || []).find(item => item.month === key) || { month: key, title: title(key), current: key === data.current, net: 0, gross: 0, count: 0, total: 0, steps: [] };
  }

  function after(total, kind, raw) {
    const number = parse(raw);
    if (!Number.isFinite(number) || !number) return null;
    const cents = Math.round(Number(total) * 100);
    const next = kind === 'percent' ? cents + Math.round(cents * number / 100) : cents + Math.round(number * 100);
    return Math.max(0, next) / 100;
  }

  function live() {
    const box = document.querySelector('#app .partner-live'); const P = window.ParserApp;
    if (!box || !P || !ui.data) return;
    const m = chosen(ui.data); const next = after(m.total, picked('entry-kind') || 'amount', value('entry-value'));
    box.textContent = next === null ? 'Введите сумму или процент со знаком: +500, −500, −30' : `У него станет: ${rub(m.total)} → ${rub(next)}`;
  }

  function pickCard(data, P) {
    const list = data.partners || [];
    if (list.length < 2) return '';
    return `<section class="card wide"><div class="field" style="margin:0"><label for="partner-pick">Второй владелец</label><select class="select" id="partner-pick">${list.map(item => `<option value="${P.e(item.id)}"${item.id === data.partner ? ' selected' : ''}>${P.e(item.name || 'Без имени')} · ID ${P.e(item.id)}</option>`).join('')}</select></div></section>`;
  }

  function stepRow(item, data, P) {
    return `<div class="entry-item row partner-step"><span><strong>${P.e(valueText(item))}</strong><small>${P.e(`${rub(item.before)} → ${rub(item.after)}${item.note ? ` · ${item.note}` : ''} · ${P.dayTime(item.created_at)} · ${who(data, item.actor)}`)}</small></span>${P.actionButton('Отменить', 'partner-void', `data-id="${P.e(item.id)}"`, 'button secondary small')}</div>`;
  }

  function monthCard(data, P) {
    const m = chosen(data); const kind = draft('entry-kind', 'amount'); const next = after(m.total, kind, draft('entry-value', ''));
    const liveText = next === null ? 'Введите сумму или процент со знаком: +500, −500, −30' : `У него станет: ${rub(m.total)} → ${rub(next)}`;
    const months = Array.from({ length: (data.months_back || 36) + 1 }, (_, index) => shift(data.current, -index))
      .map(key => `<option value="${key}"${key === m.month ? ' selected' : ''}>${P.e(title(key))}${key === data.current ? ' (текущий)' : ''}</option>`).join('');
    const steps = (m.steps || []).map(item => stepRow(item, data, P)).join('');
    const kinds = [['amount', 'Сумма, ₽'], ['percent', 'Процент, %']].map(([key, label]) => `<label><input type="radio" name="entry-kind" value="${key}"${key === kind ? ' checked' : ''}><span>${label}</span></label>`).join('');
    return `<section class="card wide partner-month"><div class="field" style="margin-bottom:12px"><label for="partner-month">Месяц</label><select class="select" id="partner-month">${months}</select></div>`
      + `<div class="stats partner-stats" style="margin-bottom:12px"><div class="stat"><strong>${P.e(rub(m.net))}</strong><span>доход бота, чистыми</span><span>${P.e(`оплачено ${rub(m.gross)} · ${m.count || 0} опл.`)}</span></div>`
      + `<div class="stat partner-shown-total"><strong>${P.e(rub(m.total))}</strong><span>у него за ${P.e(m.title)}</span></div></div>`
      + `${steps ? `<span class="section-label">Ваши корректировки по порядку</span><div class="list entry-list partner-steps">${steps}</div>` : '<div class="tiny" style="margin-bottom:12px">Корректировок за этот месяц нет — у него ровно доход бота.</div>'}`
      + `<form id="partner-entry-form" novalidate><span class="section-label">Добавить корректировку</span><div class="field" style="margin-bottom:8px"><div class="segmented sim-choice" role="radiogroup" aria-label="Вид корректировки">${kinds}</div></div>`
      + `<div class="form-grid"><div class="field"><label for="partner-entry-value">Сколько</label><input class="input" id="partner-entry-value" name="entry-value" inputmode="decimal" maxlength="14" value="${P.e(draft('entry-value', ''))}" placeholder="−500 или +10" autocomplete="off"></div>`
      + `<div class="field"><label for="partner-entry-note">Комментарий для себя</label><input class="input" id="partner-entry-note" name="entry-note" maxlength="200" value="${P.e(draft('entry-note', ''))}" autocomplete="off"></div></div>`
      + `<div class="tiny partner-live partner-example">${P.e(liveText)}</div><div class="actions"><button type="submit" class="button">Добавить</button></div></form>`
      + `<p class="tiny" style="margin:12px 0 0">Проценты считаются от уже изменённой суммы, по порядку. Он видит только итог за месяц и по дням — ваши корректировки распределены по дням и нигде ему не показываются. Цифры здесь обновляются каждый час (последнее обновление ${P.e(P.dayTime(data.updated))}), у него — раз в сутки.</p></section>`;
  }

  function fold(key, heading, hint, body) {
    return `<details class="card wide partner-fold partner-${key}" data-fold="${key}"${ui.open[key] ? ' open' : ''}><summary><div><h2>${heading}</h2><span class="tiny">${hint}</span></div></summary>${body}</details>`;
  }

  function previewFold(data, P) {
    const income = (window.ParserAdminSections || []).find(item => item.key === 'income');
    const body = `<div class="partner-preview-box">${data.preview && income && income.view ? income.view(data.preview, P) : '<div class="empty">Нет данных</div>'}</div>`;
    return fold('preview', 'Что видит второй владелец', `за месяц ${rub((data.preview || {}).amount)} · обновляется раз в сутки`, body);
  }

  function layoutFold(data, P) {
    const layout = data.layout || {}; const off = new Set(layout.hidden || []);
    const chips = items => (items || []).map(item => `<label><input type="checkbox" name="layout" value="${P.e(item.key)}"${draft(`layout:${item.key}`, !off.has(item.key)) ? ' checked' : ''}><span>${P.e(item.title)}</span></label>`).join('');
    const body = `<div class="field"><span class="field-label">Вкладки</span><div class="segmented sim-choice">${chips(layout.tabs)}</div></div>`
      + `<div class="field"><span class="field-label">Разделы админки</span><div class="segmented sim-choice">${chips(layout.admin)}</div></div>`
      + `<div class="actions">${P.actionButton('Сохранить', 'partner-layout-save', '', 'button')}</div><p class="tiny" style="margin:12px 0 0">Отмеченное он видит. Снятое у него просто пропадает — и в приложении, и в командах бота; ему об этом ничего не сообщается. Страница «Доход» у него есть всегда.</p>`;
    return fold('layout', 'Интерфейс второго владельца', off.size ? `скрыто: ${off.size}` : 'всё открыто', body);
  }

  function details(row, data) {
    const d = row.details || {};
    if (row.action === 'entry') return `${title(d.month)}: ${valueText({ kind: d.kind, value: Number(d.amount) / 100 })}${d.note ? ` · ${d.note}` : ''}`;
    if (row.action === 'void') return `корректировка №${d.id}`;
    if (row.action === 'layout') return (d.after || []).length ? `скрыто: ${(d.after || []).length}` : 'всё открыто';
    return '';
  }

  function historyFold(data, P) {
    const rows = (data.months || []).map(m => `<tr data-month="${P.e(m.month)}"><td><strong>${P.e(m.title)}</strong></td><td style="white-space:nowrap;padding-left:8px">${P.e(rub(m.net))}</td><td style="white-space:nowrap;padding-left:8px">${P.e(rub(m.total))}</td></tr>`).join('');
    const log = (data.log || []).map(row => { const text = details(row, data); return `<div class="entry-item"><strong>${P.e(ACTIONS[row.action] || row.title || row.action)}</strong><small>${P.e(P.dayTime(row.at))} · ${P.e(who(data, row.actor))}</small>${text ? `<small style="overflow-wrap:anywhere">${P.e(text)}</small>` : ''}</div>`; }).join('');
    const body = `<div style="overflow-x:auto"><table class="table partner-months"><thead><tr><th>Месяц</th><th style="white-space:nowrap;padding-left:8px">Доход бота</th><th style="white-space:nowrap;padding-left:8px">У него</th></tr></thead><tbody>${rows}</tbody></table></div>`
      + `<span class="section-label">Журнал изменений</span>${log ? `<div class="list entry-list">${log}</div>` : '<div class="empty" style="padding:12px">Изменений ещё не было</div>'}`;
    return fold('history', 'Месяцы и история', 'доход бота и его сумма по месяцам, журнал', body);
  }

  async function load(P) {
    ui.drafts = {}; ui.open = {}; ui.month = '';
    if (!ui.pid) return P.request(viewPath());
    try { return await P.request(viewPath()); } catch (error) { ui.pid = ''; return P.request(viewPath()); }
  }

  const actions = {
    'partner-void': async (button, data, P) => {
      const entry = Number(button.dataset.id); const item = (data.entries || []).find(row => row.id === entry);
      if (!await P.confirmBox(`Отменить корректировку ${item ? valueText(item) : ''}? Запись останется в журнале.`)) return undefined;
      const next = await post(P, '/entry/void', { id: data.partner, entry });
      P.toast('Корректировка отменена');
      return next;
    },
    'partner-layout-save': async (button, data, P) => {
      const all = [...((data.layout || {}).tabs || []), ...((data.layout || {}).admin || [])].map(item => item.key);
      const shown = new Set([...document.querySelectorAll('#app [name="layout"]:checked')].map(el => el.value));
      const next = await post(P, '/layout', { id: data.partner, hidden: all.filter(key => !shown.has(key)) });
      forget('layout'); P.toast('Сохранено');
      return next;
    }
  };

  const submit = {
    'partner-entry-form': async (form, data, P) => {
      const kind = picked('entry-kind') || 'amount'; const raw = value('entry-value').replace(/\s/g, '').replace(/[−–]/g, '-');
      if (!NUMBER.test(raw) || !parse(raw)) { P.toast('Введите сумму или процент со знаком, например −500 или +10'); return undefined; }
      if (kind === 'percent' && (parse(raw) < -100 || parse(raw) > 1000)) { P.toast('Процент: от −100 до +1000'); return undefined; }
      const m = chosen(data);
      if (!await P.confirmBox(`${m.title}: ${kind === 'percent' ? signedPct(parse(raw)) : signedRub(parse(raw))}. У него станет ${rub(after(m.total, kind, raw))}. Добавить?`)) return undefined;
      const next = await post(P, '/entry', { id: data.partner, month: m.month, kind, value: raw.replace(',', '.'), note: value('entry-note') });
      forget('entry-value'); forget('entry-note'); P.toast('Корректировка добавлена');
      return next;
    }
  };

  const change = {
    'partner-pick': (target, data, P) => { ui.pid = target.value; ui.drafts = {}; ui.month = ''; return P.request(viewPath()); },
    'partner-month': (target, data) => { ui.month = target.value; return { ...data }; }
  };

  const DEMO = { owner: 99, partner: 98 };
  const pad = n => String(n).padStart(2, '0');
  const monthNow = () => { const now = new Date(); return `${now.getFullYear()}-${pad(now.getMonth() + 1)}`; };
  const stamp = days => new Date(Date.now() - days * 86400000).toISOString().slice(0, 19);
  const cents = value => Math.round(value * 100);

  function demoState() {
    const current = monthNow(); const nets = [28300.5, 97730.15, 65751.2, 72921.2, 48770.9, 52210, 39120.45, 31000, 27015.6, 20480, 15000, 9800];
    const months = nets.map((net, index) => ({ month: shift(current, -index), net, gross: Math.round(net * 1.19 * 100) / 100, count: Math.max(1, Math.round(net / 400)) }));
    const entries = [
      { id: 1, kind: 'percent', month: shift(current, -1), amount: -2000, note: 'доля 80%', created_at: stamp(12), actor: DEMO.owner, voided_at: null, voided_by: null },
      { id: 2, kind: 'amount', month: shift(current, -1), amount: 150000, note: 'премия', created_at: stamp(11), actor: DEMO.owner, voided_at: null, voided_by: null },
      { id: 3, kind: 'amount', month: shift(current, -2), amount: -30000, note: 'ошибка', created_at: stamp(40), actor: DEMO.owner, voided_at: stamp(39), voided_by: DEMO.owner }];
    return { current, months, entries, hidden: [], log: [], next: 4 };
  }

  function demoView(s) {
    const steps = key => {
      const base = (s.months.find(m => m.month === key) || { net: 0 }).net; let value = cents(base); const list = [];
      s.entries.filter(e => e.month === key && !e.voided_at).forEach(e => { const before = value; value = e.kind === 'percent' ? value + Math.round(value * e.amount / 10000) : value + e.amount; list.push({ id: e.id, kind: e.kind, value: e.amount / 100, note: e.note, created_at: e.created_at, actor: e.actor, before: before / 100, after: value / 100 }); });
      return { total: Math.max(0, value) / 100, steps: list };
    };
    const keys = [...new Set([s.current, ...s.months.map(m => m.month), ...s.entries.filter(e => !e.voided_at).map(e => e.month)])].sort().reverse();
    const months = keys.map(key => { const m = s.months.find(item => item.month === key) || { net: 0, gross: 0, count: 0 }; const r = steps(key); return { month: key, title: title(key), current: key === s.current, net: m.net, gross: m.gross, count: m.count, total: r.total, steps: r.steps }; });
    const now = new Date(); const day = now.getDate(); const current = months[0];
    const daily = Array.from({ length: Math.max(0, day - 1) }, (_, index) => ({ day: `${s.current}-${pad(index + 1)}`, amount: Math.round(current.total / Math.max(1, day - 1) * (index % 3 === 1 ? 0.6 : 1.2) * 100) / 100 }));
    const fix = Math.round((current.total - daily.reduce((sum, item) => sum + item.amount, 0)) * 100) / 100;
    if (daily.length) daily[daily.length - 1].amount = Math.round((daily[daily.length - 1].amount + fix) * 100) / 100;
    const yesterday = new Date(now.getTime() - 86400000);
    const tabs = { searches: 'Поиски', market: 'Рынок', stock: 'Склад', subscription: 'Подписка', support: 'Поддержка' };
    const admin = { people: 'Люди', export: 'Выгрузить в Excel', pause: 'Пауза поиска', access: 'Доступ', groups: 'Группы и рассылка', helpdesk: 'Поддержка в админке', ops: 'Состояние и отладка', search: 'Поиск и цены', lab: 'Эксперименты' };
    return {
      partners: [{ id: DEMO.partner, name: 'Второй владелец' }], partner: DEMO.partner, names: { [DEMO.partner]: 'Второй владелец', [DEMO.owner]: 'Демо-владелец' },
      current: s.current, updated: `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T${pad(now.getHours())}:00`, months, months_back: 36, kinds: { amount: 'сумма', percent: 'процент' },
      entries: s.entries.slice().reverse().map(e => ({ ...e, value: e.amount / 100, month_title: title(e.month) })),
      log: s.log.slice().reverse(),
      layout: { tabs: Object.entries(tabs).map(([key, name]) => ({ key, title: name })), admin: Object.entries(admin).map(([key, name]) => ({ key, title: name })), hidden: s.hidden.slice() },
      preview: { title: 'Доход за месяц', month: current.month, month_title: current.title, amount: current.total, as_of: `${yesterday.getFullYear()}-${pad(yesterday.getMonth() + 1)}-${pad(yesterday.getDate())}`, days: daily, history: months.slice(1).map(m => ({ month: m.month, title: m.title, amount: m.total })) }
    };
  }

  function demo(path, method, body, store) {
    const P = window.ParserApp;
    if (!(P && P.state.me && P.state.me.finance)) return new Error('Только для главного владельца');
    if (!store.state) store.state = demoState();
    const s = store.state; const route = path.split('?')[0].slice(base.length);
    const note = action => s.log.push({ at: new Date().toISOString().slice(0, 19), actor: DEMO.owner, action, title: ACTIONS[action], details: {} });
    if (route === '/view') return demoView(s);
    if (route === '/entry') {
      const raw = String(body.value || '').replace(',', '.'); const number = Number(raw);
      if (!['amount', 'percent'].includes(body.kind) || !NUMBER.test(raw) || !number) return new Error('Проверьте корректировку');
      const entry = { id: s.next++, kind: body.kind, month: body.month || s.current, amount: Math.round(number * 100), note: String(body.note || ''), created_at: new Date().toISOString().slice(0, 19), actor: DEMO.owner, voided_at: null, voided_by: null };
      s.entries.push(entry); s.log.push({ at: entry.created_at, actor: DEMO.owner, action: 'entry', title: ACTIONS.entry, details: { month: entry.month, kind: entry.kind, amount: entry.amount, note: entry.note } });
      return demoView(s);
    }
    if (route === '/entry/void') {
      const entry = s.entries.find(e => e.id === body.entry && !e.voided_at);
      if (!entry) return new Error('Корректировка не найдена или уже отменена');
      entry.voided_at = new Date().toISOString().slice(0, 19); entry.voided_by = DEMO.owner; note('void');
      return demoView(s);
    }
    if (route === '/layout') { s.hidden = (body.hidden || []).slice(); note('layout'); return demoView(s); }
    return new Error('Не найдено');
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'partner',
    title: 'Доход второго владельца',
    hint: 'корректировки по месяцам, его интерфейс',
    order: 43,
    owner: true,
    finance: true,
    load,
    render: (data, P) => { ui.data = data; return [pickCard, monthCard, previewFold, layoutFold, historyFold].map(card => card(data, P)).join(''); },
    actions,
    submit,
    change,
    demo
  });
})();
