(() => {
  'use strict';

  const base = '/api/admin/audit';
  const PAGE = 100;
  const KINDS = [['', 'Все записи'], ['admin', 'Действия админов'], ['support', 'Поддержка'], ['security', 'Безопасность']];
  const PERIODS = [['', 'Всё время'], ['today', 'Сегодня'], ['7', '7 дней'], ['30', '30 дней']];
  const ID = /^\d{1,15}$/;
  const filters = { kind: '', period: '', actor: '' };

  function path(before) {
    const query = new URLSearchParams();
    Object.entries(filters).forEach(([key, value]) => { if (value) query.set(key, value); });
    if (before) query.set('before', before);
    const text = query.toString();
    return `${base}/list${text ? `?${text}` : ''}`;
  }
  const reload = P => P.request(path());

  function select(P, id, label, options, value) {
    return `<select class="select" id="${id}" aria-label="${P.e(label)}">${options.map(([key, title]) => `<option value="${P.e(key)}"${key === value ? ' selected' : ''}>${P.e(title)}</option>`).join('')}</select>`;
  }

  function filtersCard(P) {
    const reset = filters.actor ? P.actionButton('Все люди', 'audit-actor-reset', '', 'button secondary small') : '';
    return `<section class="card wide"><h2>Фильтры</h2><div class="people-filters">${select(P, 'audit-kind', 'Вид записей', KINDS, filters.kind)}${select(P, 'audit-period', 'Период', PERIODS, filters.period)}</div><form id="audit-actor-form" class="inline-controls" style="margin-top:8px"><input class="input" id="audit-actor" inputmode="numeric" maxlength="15" value="${P.e(filters.actor)}" placeholder="ID того, кто действовал" autocomplete="off"><button type="submit" class="button small">Найти</button>${reset}</form></section>`;
  }

  function who(item, P) {
    const a = item.actor;
    if (!a) return P.e(item.role_title);
    const label = [a.name, a.username ? `@${a.username}` : ''].filter(Boolean).join(' ') || `ID ${a.id}`;
    return `<button type="button" class="link-button" data-action="audit-actor" data-id="${P.e(a.id)}">${P.e(label)}</button> · ${(item.badges || []).length ? P.badgesHtml(item.badges) : P.e(item.role_title)}${label === `ID ${a.id}` ? '' : ` · ID ${P.e(a.id)}`}`;
  }

  function row(item, P) {
    const where = [item.via, item.ip ? `IP ${item.ip}` : ''].filter(Boolean).join(' · ');
    return `<div class="entry-item"><div class="row" style="align-items:flex-start"><strong>${P.e(item.action)}</strong><span class="pill">${P.e(item.kind_title)}</span></div><small>${P.e(P.dayTime(item.at))} · ${who(item, P)}</small>${item.target ? `<small>Объект: ${P.e(item.target)}</small>` : ''}${item.details ? `<small style="overflow-wrap:anywhere">${P.e(item.details)}</small>` : ''}${where ? `<small>${P.e(where)}</small>` : ''}</div>`;
  }

  function listCard(data, P) {
    const items = data.items || [];
    const body = items.length ? `<div class="list entry-list">${items.map(item => row(item, P)).join('')}</div>` : '<div class="empty" style="padding:12px">Записей нет</div>';
    const more = data.more ? `<div class="actions">${P.actionButton('Ещё', 'audit-more', '', 'button secondary block')}</div>` : '';
    return `<section class="card wide"><div class="row market-card-head"><h2>Записи</h2><span class="pill">${P.e(items.length)}${data.more ? '+' : ''}</span></div>${body}${more}<p class="tiny" style="margin:12px 0 0">Новые сверху. Записи хранятся 180 дней, журнал видят только владельцы.</p></section>`;
  }

  const actions = {
    'audit-more': async (button, data, P) => {
      const items = data.items || []; const last = items[items.length - 1];
      if (!last) return undefined;
      const next = await P.request(path(last.id));
      return { ...next, items: [...items, ...(next.items || [])] };
    },
    'audit-actor': (button, data, P) => { filters.actor = button.dataset.id || ''; return reload(P); },
    'audit-actor-reset': (button, data, P) => { filters.actor = ''; return reload(P); }
  };

  const change = {
    'audit-kind': (target, data, P) => { filters.kind = target.value; return reload(P); },
    'audit-period': (target, data, P) => { filters.period = target.value; return reload(P); }
  };

  const submit = {
    'audit-actor-form': (form, data, P) => {
      const id = ((document.getElementById('audit-actor') || {}).value || '').trim();
      if (id && !ID.test(id)) { P.toast('ID — это число'); return undefined; }
      filters.actor = id;
      return reload(P);
    }
  };

  function demoItems() {
    const now = Date.now(); const iso = minutes => new Date(now - minutes * 60000).toISOString().slice(0, 19);
    const owner = { id: 99, name: 'Демо-владелец', username: 'owner' }; const helper = { id: 98, name: 'Модератор', username: '' };
    const buyer = { id: 7012345, name: 'Тест-Дельта', username: 'demo_delta' };
    const samples = [
      { kind: 'admin', role: 'admin', actor: helper, action: 'Выдать подписку на 7 дней', target: 'Тест-Дельта @demo_delta · ID 7012345', details: 'action: g7 · итог: Подписка до 15.11 12:00', via: 'в приложении', ip: '203.0.113.7' },
      { kind: 'admin', role: 'owner', actor: owner, action: 'Добавить админа', target: 'Модератор · ID 98', details: '/add_admin 98', via: 'в чате', ip: '' },
      { kind: 'security', role: 'user', actor: null, action: 'Вход в приложение отклонён', target: 'GET /api/admin/overview', details: 'подпись не сходится: данные подделаны или от другого бота · назвался ID 99', via: 'в приложении', ip: '198.51.100.23' },
      { kind: 'security', role: 'admin', actor: helper, action: 'Админ открыл раздел владельца', target: 'GET /api/admin/revenue/summary', details: 'раздел только для владельцев', via: 'в приложении', ip: '203.0.113.7' },
      { kind: 'support', role: 'user', actor: buyer, action: 'Вопрос по оплате', target: '', details: '/paysupport', via: 'в чате', ip: '' },
      { kind: 'security', role: 'user', actor: { id: 1234567, name: '', username: 'buyer' }, action: 'Слишком много запросов', target: 'POST /api/searches', details: 'больше 60 изменений за 60 с', via: 'в приложении', ip: '192.0.2.10' },
      { kind: 'admin', role: 'admin', actor: helper, action: 'Пауза поиска', target: '', details: 'minutes: 30 · итог: Поиск на паузе', via: 'в приложении', ip: '203.0.113.7' },
      { kind: 'security', role: 'system', actor: null, action: 'Тревога владельцам', target: 'IP 198.51.100.23', details: 'отправлено владельцам: 1', via: '', ip: '' }
    ];
    const kinds = { admin: 'действие', support: 'поддержка', security: 'безопасность' }; const roles = { owner: 'владелец', admin: 'админ', user: 'пользователь', system: 'система' };
    return Array.from({ length: 140 }, (_, index) => {
      const sample = samples[index % samples.length];
      return { id: 140 - index, at: iso(index * 41), ...sample, badges: sample.actor === owner ? ['Владелец', 'Разработчик'] : sample.actor === helper ? ['Админ'] : [], kind_title: kinds[sample.kind], role_title: roles[sample.role] };
    });
  }

  function demo(route, method, body, store) {
    if (!store.items) store.items = demoItems();
    const url = new URL(route, 'https://demo.local'); const q = url.searchParams;
    if (url.pathname !== `${base}/list`) return new Error('Не найдено');
    const days = { today: 1, 7: 7, 30: 30 }[q.get('period') || '']; const before = Number(q.get('before')) || Infinity; const actor = Number(q.get('actor')) || 0;
    const found = store.items.filter(item => item.id < before && (!q.get('kind') || item.kind === q.get('kind')) && (!actor || (item.actor && item.actor.id === actor)) && (!days || Date.now() - new Date(item.at).getTime() < days * 86400000));
    return { items: found.slice(0, PAGE), more: found.length > PAGE, page: PAGE };
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'audit',
    title: 'Журнал',
    hint: 'действия админов, поддержка, безопасность',
    order: 60,
    owner: true,
    finance: true,
    load: reload,
    render: (data, P) => filtersCard(P) + listCard(data, P),
    actions,
    change,
    submit,
    demo
  });
})();
