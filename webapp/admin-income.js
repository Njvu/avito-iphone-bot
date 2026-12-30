(() => {
  'use strict';

  const base = '/api/admin/income';
  const MONTHS = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь', 'ноябрь', 'декабрь'];
  const rub = value => `${(Number(value) || 0).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 })} ₽`;
  const OF = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
  const counted = day => (/^\d{4}-\d{2}-\d{2}$/.test(day || '') ? `Учтено по ${Number(day.slice(8))} ${OF[Number(day.slice(5, 7)) - 1]} · обновляется раз в день` : 'Обновляется раз в день');
  const dayTitle = day => `${Number(day.slice(8))} ${OF[Number(day.slice(5, 7)) - 1]}`;
  const today = shift => { const day = new Date(Date.now() - shift * 86400000); return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`; };

  function head(data, P, tag) {
    return `<div class="row market-card-head"><${tag}>${P.e(data.title || 'Доход за месяц')}</${tag}><span class="pill">${P.e(data.month_title)}</span></div><div class="market-number income-amount">${P.e(rub(data.amount))}</div><div class="tiny income-as-of">${P.e(counted(data.as_of))}</div>`;
  }

  function chart(days, P) {
    const width = 440; const height = 130; const pad = 12;
    const max = Math.max(...days.map(day => Number(day.amount) || 0), 1); const gap = (width - pad * 2) / Math.max(days.length, 1);
    const bars = days.map((day, index) => {
      const h = day.amount > 0 ? Math.max(3, (day.amount / max) * 100) : 0;
      return `<rect x="${(pad + index * gap + gap * 0.18).toFixed(1)}" y="${(height - pad - h).toFixed(1)}" width="${(gap * 0.64).toFixed(1)}" height="${h.toFixed(1)}" rx="3" fill="#d7dbe4"><title>${P.e(dayTitle(day.day))}: ${P.e(rub(day.amount))}</title></rect>`;
    }).join('');
    return `<svg class="chart income-chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="Доход по дням"><path class="chart-grid" d="M12 30H428M12 68H428M12 106H428"/>${bars}</svg>`;
  }

  function daysBlock(data, P) {
    const days = data.days || [];
    if (!days.length) return '<div class="empty income-days" style="padding:12px">Дни этого месяца появятся завтра</div>';
    const list = days.slice().reverse().map(day => `<div class="row detail-row"><span>${P.e(dayTitle(day.day))}</span><strong>${P.e(rub(day.amount))}</strong></div>`).join('');
    return `<div class="income-days">${chart(days, P)}<details class="more-settings"><summary>По дням списком</summary><div class="detail-list">${list}</div></details></div>`;
  }

  function page(data, P) {
    return `<section class="card wide income-hero">${head(data, P, 'h2')}</section><section class="card wide"><h2>По дням</h2>${daysBlock(data, P)}</section>`;
  }

  function card(data, P) {
    return `<section class="card income-card"><div class="row market-card-head"><h2>${P.e(data.title || 'Доход за месяц')}</h2>${P.actionButton('Открыть', 'admin-go-income', '', 'button secondary small')}</div><div class="market-number income-amount">${P.e(rub(data.amount))}</div><div class="tiny">${P.e(data.month_title)} · ${P.e(counted(data.as_of))}</div></section>`;
  }

  function inner(data, P) {
    return `<div class="income-preview">${head(data, P, 'h3')}<span class="section-label">По дням</span>${daysBlock(data, P)}</div>`;
  }

  function demoView() {
    const now = new Date(); const key = shift => { const index = now.getFullYear() * 12 + now.getMonth() - shift; return `${Math.floor(index / 12)}-${String(index % 12 + 1).padStart(2, '0')}`; };
    const title = month => `${MONTHS[Number(month.slice(5)) - 1]} ${month.slice(0, 4)}`;
    const current = key(0); const count = now.getDate() - 1;
    const days = Array.from({ length: count }, (_, index) => ({ day: `${current}-${String(index + 1).padStart(2, '0')}`, amount: [449, 0, 898, 199, 449.5, 0, 1347][index % 7] }));
    const amount = Math.round(days.reduce((sum, day) => sum + day.amount, 0) * 100) / 100;
    return { title: 'Доход за месяц', month: current, month_title: title(current), amount, as_of: today(1), days };
  }

  function demo(path, method, body, store) {
    const P = window.ParserApp;
    if (!(P && P.state.me && P.state.me.partner)) return new Error('Не найдено');
    if (path.split('?')[0] !== `${base}/view`) return new Error('Не найдено');
    if (!store.view) store.view = demoView();
    return store.view;
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'income',
    title: 'Доход',
    hint: 'за месяц и по дням',
    order: 40,
    partner: true,
    load: P => P.request(`${base}/view`),
    render: page,
    view: inner,
    card,
    today,
    demo
  });
})();
