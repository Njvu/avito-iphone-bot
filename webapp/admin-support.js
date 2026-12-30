(() => {
  'use strict';

  const base = '/api/admin/support';
  const TEXT_MAX = 2000;
  const FILTERS = [['open', 'Ждут ответа'], ['answered', 'С ответом'], ['closed', 'Закрытые'], ['', 'Все']];
  const TITLES = { open: 'Ждёт ответа', answered: 'Есть ответ', closed: 'Закрыто' };
  const PILLS = { open: 'pill state-open', answered: 'pill state-answered', closed: 'pill state-closed' };
  const ROLES = { user: 'Пользователь', admin: 'Админ', owner: 'Владелец' };
  const TOPIC_TITLES = { question: 'Вопрос', refund: 'Возврат', delete: 'Удаление данных' };
  const view = { status: 'open', drafts: {}, open: null };

  const deadlineTitle = d => d ? `ответить до ${d.due}${d.left < 0 ? `, просрочено на ${-d.left} раб. дн.` : `, осталось ${d.left} раб. дн.`}` : '';
  const deadlineHtml = (d, P) => d ? `<span class="${d.alert ? 'pill state-open' : 'tiny'}" ${d.alert ? 'style="font-weight:600"' : ''}>${P.e(deadlineTitle(d))}</span>` : '';
  const listPath = () => `${base}/${view.status ? `?status=${view.status}` : ''}`;
  const ticketPath = id => `${base}/${encodeURIComponent(id)}`;
  const label = p => p ? [p.name || 'Без имени', p.username ? `@${p.username}` : ''].filter(Boolean).join(' ') : '';
  const pill = (t, P) => `<span class="${PILLS[t.status] || 'pill'}">${P.e(t.status_title)}</span>`;
  const lastId = t => { const messages = t.messages || []; const last = messages[messages.length - 1]; return last && last.id > 0 ? last.id : undefined; };
  const withList = async (data, P, ticket) => ({ ...data, list: await P.request(listPath()), ticket });

  async function load(P, hint) {
    if (hint && hint.ticket) view.open = String(hint.ticket);
    const ticket = view.open ? P.request(ticketPath(view.open)).catch(() => { view.open = null; return null; }) : null;
    return { list: await P.request(listPath()), ticket: await ticket };
  }

  document.addEventListener('input', event => {
    const form = event.target.form;
    if (event.target.id === 'ticket-reply' && form && form.dataset.ticket) view.drafts[form.dataset.ticket] = event.target.value;
  });

  function filtersHtml(counts, P) {
    const total = (counts.open || 0) + (counts.answered || 0) + (counts.closed || 0);
    return `<div class="segmented ticket-filters">${FILTERS.map(([key, title]) => `<button type="button" class="${view.status === key ? 'selected' : ''}" data-action="ticket-filter" data-status="${key}">${P.e(title)} · ${P.e(key ? counts[key] || 0 : total)}</button>`).join('')}</div>`;
  }

  function itemHtml(item, P) {
    const who = item.last_role === 'user' ? '' : 'Поддержка: ';
    const photos = item.photos ? ` · фото ${P.e(item.photos)}` : '';
    return `<button type="button" class="person-item" data-action="ticket-open" data-id="${P.e(item.id)}"><span class="person-main"><strong>№${P.e(item.id)} · ${P.e(label(item.user))}${item.topic && item.topic !== 'question' ? ` · ${P.e(item.topic_title)}` : ''}</strong><small>${P.e(who)}${P.e(item.preview)}</small><small>${item.wait ? `ждёт ${P.e(item.wait)}` : P.e(P.dayTime(item.updated_at))} · сообщений ${P.e(item.messages)}${photos}</small>${item.deadline ? `<small${item.deadline.alert ? ' style="font-weight:600"' : ''}>${P.e(deadlineTitle(item.deadline))}</small>` : ''}</span>${pill(item, P)}</button>`;
  }

  function listHtml(list, P) {
    const items = list.items || [];
    const body = items.length ? `<div class="list ticket-list">${items.map(item => itemHtml(item, P)).join('')}</div>` : '<div class="empty" style="padding:12px">Обращений нет</div>';
    return `<section class="card wide"><div class="row market-card-head"><h2>Обращения</h2><span class="pill">${P.e(items.length)}</span></div>${filtersHtml(list.counts || {}, P)}${body}<p class="tiny" style="margin:12px 0 0">Люди пишут во вкладке «Поддержка». Ответ придёт человеку в чат с ботом, уведомления удаляются через 12 часов.</p></section>`;
  }

  function messageHtml(m, P) {
    const author = m.role === 'user' ? P.e(label(m.author) || 'Пользователь') : `${P.e(label(m.author) || 'Без имени')} ${P.badgesHtml(m.author && m.author.badges)}`;
    return `<div class="bubble ${m.role === 'user' ? '' : 'mine'}"><small>${author} · ${P.e(P.dayTime(m.at))}</small>${m.text ? `<p>${P.e(m.text)}</p>` : ''}${m.photo ? P.photoTag(m.photo) : ''}</div>`;
  }

  function refundHtml(t, P) {
    const r = t.refund;
    if (!r) return '';
    if (r.done) return `<section class="card wide"><h2>Возврат оформлен</h2><div class="tiny">${P.e(r.done.amount)} ₽ · ${P.e(P.dayTime(r.done.at))}${r.done.actor ? `, ${P.e(label(r.done.actor))}` : ''}</div></section>`;
    if (!r.total) return '<section class="card wide"><h2>Возврат</h2><p class="muted" style="margin:0">Возвращать нечего: оплаченный срок закончился</p></section>';
    const lines = (r.items || []).map(i => `<div class="tiny">${P.e(P.dayTime(i.paid_at))} · оплачено ${P.e(i.paid)} ₽${i.api ? ' через ЮKassa' : ''} · осталось ${P.e(i.left_days)} из ${P.e(i.total_days)} дн. · к возврату ${P.e(i.amount)} ₽</div>`).join('');
    const api = (r.items || []).some(i => i.api);
    const buttons = api ? `${P.actionButton('Вернуть через ЮKassa', 'ticket-refund', '', 'button')}${P.actionButton('Вернула вручную — записать', 'ticket-refund-manual', '', 'button secondary')}` : P.actionButton('Возврат сделан', 'ticket-refund-manual', '', 'button');
    const hint = api ? 'Оплаты через ЮKassa бот вернёт сам. Если ЮKassa откажет, верните деньги в её кабинете и нажмите «Вернула вручную — записать». Остальные оплаты возвращаются вручную' : 'Деньги вы возвращаете сами в кабинете платёжного сервиса. Кнопка записывает возврат, закрывает подписку и сообщает человеку';
    const action = r.can ? `<div class="actions">${buttons}</div><div class="tiny" style="margin-top:8px">${hint}</div>` : '<div class="tiny" style="margin-top:8px">Возврат оформляет только разработчик</div>';
    return `<section class="card wide"><h2>К возврату: ${P.e(r.total)} ₽</h2>${lines}${action}</section>`;
  }

  function threadHtml(t, P) {
    const u = t.user || {};
    const closed = t.closed_at ? ` · закрыто ${P.e(P.dayTime(t.closed_at))}${t.closed_by ? `, ${P.e(label(t.closed_by))}` : ''}` : '';
    const head = `<section class="card wide"><div class="row market-card-head"><h2>Обращение №${P.e(t.id)}</h2>${pill(t, P)}</div><div class="tiny">Тема: ${P.e(t.topic_title || 'Вопрос')} ${deadlineHtml(t.deadline, P)}</div><div class="tiny">${P.e(label(u))} · ID ${P.e(u.id)}${u.status_title ? ` · ${P.e(u.status_title)}` : ''}</div><div class="actions"><button type="button" class="button secondary small" data-admin-person="${P.e(u.id)}">Открыть профиль</button></div><div class="tiny">Создано ${P.e(P.dayTime(t.created_at))}${t.wait ? ` · ждёт ${P.e(t.wait)}` : ''}${closed}</div></section>`;
    const thread = `<section class="card wide"><div class="thread">${(t.messages || []).map(m => messageHtml(m, P)).join('')}</div></section>`;
    const back = P.actionButton('К списку', 'ticket-list', '', 'button secondary');
    const remove = P.state.me && P.state.me.owner ? `<section class="card wide"><div class="actions">${P.actionButton('Удалить обращение', 'ticket-delete', '', 'button secondary block')}</div><div class="tiny" style="margin-top:8px">Только владельцы. Обращение и фото удалятся насовсем</div></section>` : '';
    const form = t.status === 'closed'
      ? `<section class="card wide"><p class="muted" style="margin:0">Обращение закрыто. Если человек напишет снова, откроется новое.</p><div class="actions">${back}</div></section>`
      : `<form class="card wide" id="ticket-reply-form" data-ticket="${P.e(t.id)}"><div class="field"><label for="ticket-reply">Ответ</label><textarea class="input" id="ticket-reply" rows="4" maxlength="${TEXT_MAX}" placeholder="Ответ придёт человеку в чат с ботом" style="resize:vertical">${P.e(view.drafts[t.id] || '')}</textarea></div><div class="actions"><button type="submit" class="button">Ответить</button>${P.actionButton('Закрыть обращение', 'ticket-close', '', 'button secondary')}${back}</div></form>`;
    return head + refundHtml(t, P) + thread + form + remove;
  }

  async function refundTicket(data, P, manual) {
    const id = data.ticket.id; const total = data.ticket.refund ? data.ticket.refund.total : 0;
    const question = manual ? `Вы вернули ${total} ₽ в кабинете платёжного сервиса? Подписка человека закроется, ему уйдёт сообщение, обращение №${id} закроется.` : `Вернуть ${total} ₽ через ЮKassa? Оплаты через ЮKassa вернутся сразу, остальные верните вручную. Подписка закроется, человеку уйдёт сообщение, обращение №${id} закроется.`;
    if (!await P.confirmBox(question)) return undefined;
    let result;
    try {
      result = await P.request(`${ticketPath(id)}/refund`, { method: 'POST', body: JSON.stringify(manual ? {} : { api: true }) });
    } catch (error) {
      P.apiError(error.message);
      const ticket = await P.request(ticketPath(id)).catch(() => null);
      return ticket ? { ...data, ticket } : undefined;
    }
    delete view.drafts[id]; view.open = String(id);
    P.toast(result.result);
    return withList(data, P, result.ticket);
  }

  const actions = {
    'ticket-filter': (button, data, P) => { view.status = button.dataset.status || ''; view.open = null; return withList(data, P, null); },
    'ticket-open': async (button, data, P) => { const ticket = await P.request(ticketPath(button.dataset.id)); view.open = String(ticket.id); return { ...data, ticket }; },
    'ticket-list': (button, data, P) => { view.open = null; return withList(data, P, null); },
    'ticket-delete': async (button, data, P) => {
      const id = data.ticket.id;
      if (!await P.confirmBox(`Удалить обращение №${id} насовсем? Переписка и фото пропадут.`)) return undefined;
      const result = await P.request(ticketPath(id), { method: 'DELETE' });
      delete view.drafts[id]; view.open = null;
      P.toast(result.result);
      return withList(data, P, null);
    },
    'ticket-refund': (button, data, P) => refundTicket(data, P, false),
    'ticket-refund-manual': (button, data, P) => refundTicket(data, P, true),
    'ticket-close': async (button, data, P) => {
      const id = data.ticket.id;
      if (!await P.confirmBox(`Закрыть обращение №${id}? Человек получит сообщение, что оно закрыто.`)) return undefined;
      let result;
      try {
        result = await P.request(`${ticketPath(id)}/close`, { method: 'POST', body: JSON.stringify({ last: lastId(data.ticket) }) });
      } catch (error) {
        P.apiError(error.message);
        const ticket = await P.request(ticketPath(id)).catch(() => null);
        return ticket ? { ...data, ticket } : undefined;
      }
      delete view.drafts[id]; view.open = String(id);
      P.toast(result.result);
      return withList(data, P, result.ticket);
    }
  };

  const submit = {
    'ticket-reply-form': async (form, data, P) => {
      const id = data.ticket.id; const input = form.querySelector('#ticket-reply');
      const text = (input ? input.value : view.drafts[id] || '').trim();
      if (!text) { P.toast('Напишите ответ'); return undefined; }
      if (text.length > TEXT_MAX) { P.toast(`Ответ — до ${TEXT_MAX} символов`); return undefined; }
      const result = await P.request(`${ticketPath(id)}/reply`, { method: 'POST', body: JSON.stringify({ text, last: lastId(data.ticket) }) });
      delete view.drafts[id]; view.open = String(id);
      P.toast(result.result);
      return withList(data, P, result.ticket);
    }
  };

  function back(data) {
    if (!data || !data.ticket) return false;
    data.ticket = null; view.open = null;
    return true;
  }

  function waitTitle(seconds) {
    const minutes = Math.floor(Math.max(seconds, 0) / 60);
    if (minutes < 60) return minutes ? `${minutes} мин` : 'меньше минуты';
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return minutes % 60 ? `${hours} ч ${minutes % 60} мин` : `${hours} ч`;
    const days = Math.floor(hours / 24); const title = `${days} ${window.ParserApp.plural(days, ['день', 'дня', 'дней'])}`;
    return hours % 24 ? `${title} ${hours % 24} ч` : title;
  }

  function waitingSince(t) {
    const staff = t.messages.reduce((found, m, index) => m.role === 'user' ? found : index, -1);
    const first = t.messages.slice(staff + 1).find(m => m.role === 'user');
    return first ? first.at : '';
  }

  function demoRefund(t) {
    const me = (window.ParserApp && window.ParserApp.state.me) || {};
    if (t.topic !== 'refund') return null;
    if (t.refunded) return { done: { amount: 199, at: t.refunded, actor: { id: me.id || 99, name: me.name || 'Вы', username: '' } }, can: false };
    return { total: 199, items: [{ paid_at: new Date(Date.now() - 10 * 86400000).toISOString().slice(0, 19), paid: 299, amount: 199, left_days: 20, total_days: 30 }], can: !!me.developer };
  }

  function demoDeadline(t) {
    if (!['refund', 'delete'].includes(t.topic) || t.status === 'closed') return null;
    let day = new Date(Date.parse(`${t.created_at}Z`)); let left = 10;
    while (left) { day = new Date(day.getTime() + 86400000); if (day.getUTCDay() % 6) left -= 1; }
    let rest = 0; let cursor = new Date(); cursor.setUTCHours(0, 0, 0, 0); const end = new Date(day); end.setUTCHours(0, 0, 0, 0);
    const step = cursor < end ? 1 : -1;
    while (cursor.getTime() !== end.getTime()) { if (step > 0) { cursor = new Date(cursor.getTime() + 86400000); if (cursor.getUTCDay() % 6) rest += 1; } else { if (cursor.getUTCDay() % 6) rest -= 1; cursor = new Date(cursor.getTime() - 86400000); } }
    return { due: `${String(day.getUTCDate()).padStart(2, '0')}.${String(day.getUTCMonth() + 1).padStart(2, '0')}`, left: rest, total: 10, alert: rest <= 2 };
  }

  function withWait(t) {
    const since = t.status === 'open' ? waitingSince(t) : '';
    return { ...t, deadline: demoDeadline(t), topic: t.topic || 'question', topic_title: TOPIC_TITLES[t.topic || 'question'], refund: demoRefund(t), wait: since ? waitTitle((Date.now() - Date.parse(`${since}Z`)) / 1000) : '' };
  }

  function demoTickets() {
    const at = minutes => new Date(Date.now() - minutes * 60000).toISOString().slice(0, 19);
    const anna = { id: 5000000001, name: 'Тест-Альфа', username: 'demo_alpha' }; const dima = { id: 5000000002, name: 'Тест-Бета', username: '' };
    const kirill = { id: 5000000003, name: 'Тест-Гамма', username: 'demo_gamma' }; const owner = { id: 99, name: 'Демо-владелец', username: 'owner', badges: ['Владелец', 'Разработчик'] };
    const helper = { id: 98, name: 'Модератор', username: '', badges: ['Админ'] };
    const say = (id, role, author, text, minutes, photo = false) => ({ id, role, role_title: ROLES[role], author, text, photo: photo ? `${base}/photo/${id}` : null, at: at(minutes) });
    return [
      { id: 14, topic: 'refund', status: 'open', user: { ...anna, status_title: 'Про до 28.11 14:02' }, created_at: at(95), updated_at: at(12), closed_at: null, closed_by: null,
        messages: [say(141, 'user', anna, 'Оплатила месяц Про, а в приложении всё ещё Базовый. Скрин оплаты прикладываю.', 95, true), say(142, 'user', anna, 'Прошёл час — всё так же.', 12)] },
      { id: 13, status: 'open', user: { ...dima, status_title: 'Пробный до 06.11 21:40' }, created_at: at(180), updated_at: at(180), closed_at: null, closed_by: null,
        messages: [say(131, 'user', dima, '', 180, true)] },
      { id: 12, status: 'answered', user: { ...kirill, status_title: 'Подписка закончилась' }, created_at: at(1500), updated_at: at(1380), closed_at: null, closed_by: null,
        messages: [say(121, 'user', kirill, 'Не вижу 16 Pro в списке моделей, добавьте, пожалуйста.', 1500), say(122, 'admin', helper, 'Добавили 16 Pro в каталог — отметьте модель в поиске.', 1380)] },
      { id: 9, status: 'closed', user: { ...anna, status_title: 'Про до 28.11 14:02' }, created_at: at(6000), updated_at: at(5800), closed_at: at(5800), closed_by: owner,
        messages: [say(91, 'user', anna, 'Как включить тихие часы?', 6000), say(92, 'owner', owner, 'Ещё → Ночью без звука, выберите часы и сохраните.', 5900)] }
    ].map(t => ({ ...t, status_title: TITLES[t.status] }));
  }

  function summary(t) {
    const last = t.messages[t.messages.length - 1] || {};
    return { id: t.id, status: t.status, status_title: t.status_title, user: { id: t.user.id, name: t.user.name, username: t.user.username },
      topic: t.topic || 'question', topic_title: TOPIC_TITLES[t.topic || 'question'], deadline: demoDeadline(t), created_at: t.created_at, updated_at: t.updated_at, messages: t.messages.length, photos: t.messages.filter(m => m.photo).length,
      last_role: last.role, preview: (last.text || '').slice(0, 120) || (last.photo ? '📎 Фото' : ''), wait: withWait(t).wait };
  }

  function demo(route, method, body, store) {
    if (!store.tickets) store.tickets = demoTickets();
    const url = new URL(route, 'https://demo.local'); const parts = url.pathname.split('/'); const now = new Date().toISOString().slice(0, 19);
    const me = (window.ParserApp && window.ParserApp.state.me) || {};
    if (url.pathname === `${base}/`) {
      const status = url.searchParams.get('status') || ''; const counts = { open: 0, answered: 0, closed: 0 };
      store.tickets.forEach(t => { counts[t.status] += 1; });
      const items = store.tickets.filter(t => !status || t.status === status).sort((a, b) => status === 'open' ? waitingSince(a).localeCompare(waitingSince(b)) || a.id - b.id : b.updated_at.localeCompare(a.updated_at));
      return { status, counts, items: items.map(summary) };
    }
    const ticket = store.tickets.find(t => String(t.id) === parts[4]);
    if (!ticket) return new Error('Не найдено');
    if (method === 'DELETE') { if (!me.owner) return new Error('Только для владельцев из .env'); store.tickets.splice(store.tickets.indexOf(ticket), 1); return { result: 'Обращение удалено' }; }
    if (parts[5] === 'reply') {
      const text = String(body.text || '').trim();
      if (!text) return new Error('Напишите ответ');
      if (ticket.status === 'closed') return new Error('Обращение закрыто — человек может написать новое');
      const role = me.owner ? 'owner' : 'admin';
      ticket.messages.push({ id: Date.now(), role, role_title: ROLES[role], author: { id: me.id || 99, name: me.name || 'Вы', username: '', badges: me.badges || [] }, text, photo: null, at: now });
      Object.assign(ticket, { status: 'answered', status_title: TITLES.answered, updated_at: now });
      return { result: 'Ответ отправлен', delivered: true, ticket: withWait(ticket) };
    }
    if (parts[5] === 'refund') {
      if (!me.developer) return new Error('Возврат оформляет только разработчик');
      if (ticket.refunded) return new Error('Возврат по этому обращению уже оформлен');
      const now2 = new Date().toISOString().slice(0, 19);
      Object.assign(ticket, { refunded: now2, status: 'closed', status_title: TITLES.closed, updated_at: now2, closed_at: now2, closed_by: { id: me.id || 99, name: me.name || 'Вы', username: '' } });
      return { result: 'Возврат 199 ₽ записан, подписка закрыта', delivered: true, ticket: withWait(ticket) };
    }
    if (parts[5] === 'close') {
      if (ticket.status === 'closed') return new Error('Обращение уже закрыто');
      Object.assign(ticket, { status: 'closed', status_title: TITLES.closed, updated_at: now, closed_at: now, closed_by: { id: me.id || 99, name: me.name || 'Вы', username: '' } });
      return { result: 'Обращение закрыто', delivered: true, ticket: withWait(ticket) };
    }
    return withWait(ticket);
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'support',
    title: 'Поддержка',
    hint: 'обращения людей, ответы, закрытие',
    order: 50,
    badge: overview => overview.support && overview.support.open ? `Ждут ответа: ${overview.support.open}` : '',
    load,
    render: (data, P) => data.ticket ? threadHtml(data.ticket, P) : listHtml(data.list || {}, P),
    actions,
    submit,
    back,
    demo
  });
})();
