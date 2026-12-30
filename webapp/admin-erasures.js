(() => {
  'use strict';

  const base = '/api/admin/erasures';
  const label = p => p ? [p.name || 'Без имени', p.username ? `@${p.username}` : ''].filter(Boolean).join(' ') : '';

  const load = P => P.request(`${base}/`);

  function openHtml(item, P) {
    const hot = item.alert ? ' style="font-weight:600"' : '';
    return `<div class="person-item"><span class="person-main"><strong>${P.e(label(item.user))}</strong><small>ID ${P.e(item.user.id)} · заявка ${P.e(P.dayTime(item.at))}${item.source === 'ticket' ? ' · из обращения' : ''}</small><small${hot}>ответить до ${P.e(item.due)}, ${item.left < 0 ? `просрочено на ${P.e(-item.left)} раб. дн.` : `осталось ${P.e(item.left)} из ${P.e(item.total)} раб. дн.`}</small></span>${P.actionButton('Удалить', 'erasure-delete', `data-id="${P.e(item.id)}" data-user="${P.e(item.user.id)}"`, 'button secondary small')}</div>`;
  }

  function doneHtml(item, P) {
    return `<div class="person-item"><span class="person-main"><strong>${item.user_id ? `ID ${P.e(item.user_id)}` : 'Человек'}</strong><small>заявка ${P.e(P.dayTime(item.at))} · удалено ${P.e(P.dayTime(item.closed_at))}${item.actor ? `, ${P.e(label(item.actor))}` : ''}</small></span></div>`;
  }

  function render(data, P) {
    const open = data.open || []; const done = data.done || [];
    const list = open.length ? `<div class="list">${open.map(item => openHtml(item, P)).join('')}</div>` : '<div class="empty" style="padding:12px">Открытых заявок нет</div>';
    const closed = done.length ? `<section class="card wide"><div class="row market-card-head"><h2>Удалено недавно</h2><span class="pill">${P.e(done.length)}</span></div><div class="list">${done.map(item => doneHtml(item, P)).join('')}</div></section>` : '';
    return `<section class="card wide"><div class="row market-card-head"><h2>Заявки на удаление данных</h2><span class="pill">${P.e(open.length)}</span></div>${list}<p class="tiny" style="margin:12px 0 0">Срок ответа — ${P.e(data.total || 10)} рабочих дней со дня заявки (суббота и воскресенье не считаются). Перед удалением человеку уходит акт об уничтожении данных. Админов и владельцев так удалить нельзя.</p></section>${closed}`;
  }

  const actions = {
    'erasure-delete': async (button, data, P) => {
      const id = button.dataset.id;
      if (!await P.confirmBox(`Удалить все данные человека ID ${button.dataset.user}? Ему уйдёт акт об уничтожении данных. Отменить нельзя.`)) return undefined;
      const result = await P.request(`${base}/${encodeURIComponent(id)}/delete`, { method: 'POST', body: '{}' });
      P.toast(result.result);
      return { open: result.open, done: result.done, total: result.total };
    }
  };

  function demo(route, method, body, store) {
    if (!store.open) {
      const at = days => new Date(Date.now() - days * 86400000).toISOString().slice(0, 19);
      store.open = [
        { id: 3, user: { id: 5000000001, name: 'Тест-Альфа', username: 'demo_alpha' }, at: at(8), total: 10, source: 'app' },
        { id: 4, user: { id: 5000000002, name: 'Тест-Бета', username: '' }, at: at(2), total: 10, source: 'ticket' }
      ];
      store.done = [{ id: 1, user_id: 5000000009, at: at(12), closed_at: at(4), actor: { id: 99, name: 'Демо-владелец', username: 'owner' } }];
    }
    const view = () => ({ total: 10, open: store.open.map(item => { const left = Math.max(-5, Math.ceil(7 - (Date.now() - Date.parse(`${item.at}Z`)) / 86400000)); return { ...item, due: '28.11', left, alert: left <= 2 }; }), done: store.done });
    const parts = new URL(route, 'https://demo.local').pathname.split('/');
    if (method === 'POST' && parts[5] === 'delete') {
      const item = store.open.find(x => String(x.id) === parts[4]);
      if (!item) return new Error('Заявка не найдена');
      const me = (window.ParserApp && window.ParserApp.state.me) || {};
      store.open = store.open.filter(x => x !== item);
      store.done.unshift({ id: item.id, user_id: item.user.id, at: item.at, closed_at: new Date().toISOString().slice(0, 19), actor: { id: me.id || 99, name: me.name || 'Вы', username: '' } });
      return { result: 'Данные удалены. Сообщений в чате убрано: 0', ...view() };
    }
    return view();
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'erasures',
    title: 'Удаление данных',
    hint: 'заявки людей, акт, срок 10 дней',
    order: 51,
    badge: overview => overview.erasures && overview.erasures.open ? `Заявок: ${overview.erasures.open}` : '',
    load,
    render,
    actions,
    demo
  });
})();
