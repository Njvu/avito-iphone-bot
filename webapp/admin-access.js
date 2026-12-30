(() => {
  'use strict';

  const base = '/api/admin/access';
  const idPattern = /^\d{1,15}$/;
  const send = (P, path, method, body, timeout) => P.request(`${base}${path}`, { method, body: JSON.stringify(body || {}), timeout });
  const shown = (P, data) => { if (data && data.result) P.toast(data.result); return data; };
  const field = (form, name) => (form.querySelector(`[name="${name}"]`) || {}).value || '';
  const keep = (data, name, value) => ({ ...data, drafts: { ...(data.drafts || {}), [name]: value } });
  const draft = (data, name) => (data.drafts || {})[name] || '';
  const label = person => person.name || (person.username ? `@${person.username}` : `ID ${person.id}`);

  function personItem(P, person, side, extra = '') {
    const meta = [person.username ? `@${person.username}` : '', `ID ${person.id}`, extra].filter(Boolean).join(' · ');
    return `<div class="entry-item row person-entry"><span class="entry-main"><strong>${P.e(person.name || 'Без имени')}</strong><small>${P.e(meta)}</small></span>${side ? `<span class="entry-side">${side}</span>` : ''}</div>`;
  }

  function idForm(P, id, value, button) {
    return `<form id="${id}" class="inline-controls" style="margin-top:12px"><input class="input" id="${id}-person" name="person" value="${P.e(value)}" inputmode="numeric" maxlength="15" placeholder="ID человека" aria-label="ID человека" autocomplete="off"><button type="submit" class="button small" style="flex:none;white-space:nowrap">${P.e(button)}</button></form>`;
  }

  function adminsCard(data, P) {
    const owners = data.owners.map(person => personItem(P, person, P.badgesHtml(person.badges), person.id === data.me ? 'это вы' : ''));
    const admins = data.admins.map(person => personItem(P, person, `${P.badgesHtml(person.badges)}${data.owner ? P.actionButton('Снять админку', 'access-admin-remove', `data-id="${P.e(person.id)}"`, 'button secondary small') : ''}`, person.id === data.me ? 'это вы' : ''));
    const manage = data.owner
      ? `${idForm(P, 'access-admin-form', draft(data, 'admin'), 'Добавить')}<div class="tiny" style="margin-top:8px">Свой ID человек узнаёт командой /myid в личке с ботом. Новый админ сразу получит меню команд.</div>`
      : '';
    return `<section class="card"><div class="row market-card-head"><h2 style="margin:0">Админы</h2><span class="pill">${P.e(data.owners.length + data.admins.length)}</span></div>
      <div class="tiny" style="margin-bottom:8px">Владельцы — из .env, управляют списком</div><div class="list entry-list">${owners.join('') || '<div class="empty">Владельцев нет</div>'}</div>
      <div class="tiny" style="margin:14px 0 8px">Добавлены через чат или приложение</div><div class="list entry-list">${admins.join('') || '<div class="empty" style="padding:12px">Пока нет</div>'}</div>${manage}</section>`;
  }

  function testersCard(data, P) {
    const term = person => !person.live ? 'доступ закончился' : person.access_until ? `до ${P.dayTime(person.access_until)}` : 'навсегда';
    const items = data.testers.map(person => personItem(P, person, data.owner ? P.actionButton('Закрыть доступ', 'access-tester-remove', `data-id="${P.e(person.id)}"`, 'button secondary small') : '',
      `${term(person)} · ${person.onboarded ? 'настроен' : 'не настроен'} · ${person.paused ? 'пауза' : 'активен'}`));
    const intro = '<p class="tiny" style="margin:0 0 10px">Бот закрытый: объявления приходят только им и админам.</p>';
    const list = `<div class="list entry-list">${items.join('') || '<div class="empty" style="padding:12px">Пока нет</div>'}</div>`;
    const head = `<div class="row market-card-head"><h2 style="margin:0">Люди с доступом</h2><span class="pill">${P.e(data.testers.length)}</span></div>`;
    if (!data.owner) return `<section class="card">${head}${intro}${list}</section>`;
    const convert = data.testers.length
      ? `<form id="access-convert-form" style="margin-top:16px" novalidate><div class="field" style="margin:0"><label for="access-convert-days">Перевести всех с доступом на подписку, дней</label><div class="inline-controls"><input class="input" id="access-convert-days" name="days" type="number" min="1" max="365" inputmode="numeric" value="${P.e(draft(data, 'days'))}" placeholder="30"><button type="submit" class="button small secondary" style="flex:none;white-space:nowrap">Перевести</button></div></div><div class="tiny" style="margin-top:8px">Тестовый доступ закончится, каждому придёт сообщение о подписке.</div></form>`
      : '';
    return `<section class="card">${head}
      ${intro}${list}
      <form id="access-tester-form" class="tester-form"><input class="input" name="person" value="${P.e(draft(data, 'tester'))}" inputmode="numeric" maxlength="15" placeholder="ID человека" aria-label="ID человека" autocomplete="off"><input class="input" name="days" value="${P.e(draft(data, 'tester-days'))}" inputmode="numeric" maxlength="4" placeholder="дней" aria-label="Дней доступа" autocomplete="off"><button type="submit" class="button small">Открыть доступ</button></form>
      <div class="tiny" style="margin-top:8px">Дни: пусто — навсегда, 30 — месяц. Если доступ уже есть, срок прибавится. Человек получит сообщение с датой.</div>${convert}</section>`;
  }

  function feedbackCard(data, P) {
    const items = data.feedback.map(item => {
      const open = /^https:\/\//i.test(item.url) ? P.actionButton('Открыть', 'access-open', `data-url="${P.e(item.url)}"`, 'button secondary small') : '';
      const who = `${label(item.user)} · ID ${item.user.id}`;
      return `<div class="entry-item row"><span><strong>${P.e(item.title || 'Объявление удалено из базы')}</strong><small>${P.e(P.dayTime(item.at))} · ${P.e(who)}</small></span>${open}</div>`;
    }).join('');
    return `<section class="card wide"><div class="row market-card-head"><h2 style="margin:0">Отметки «Не то»</h2><span class="pill">${P.e(data.feedback.length)}</span></div>
      <p class="tiny" style="margin:0 0 10px">Последние нажатия «👎 Не то» под постами — так видно, что фильтр пропускает зря.</p><div class="list entry-list">${items || '<div class="empty">Отметок пока нет</div>'}</div></section>`;
  }

  function cleanCard(data, P) {
    const chips = data.ttl_options.map(option => `<button type="button" class="chip ${option.minutes === data.ttl ? 'selected' : ''}" data-action="access-ttl" data-minutes="${P.e(option.minutes)}">${P.e(option.title)}</button>`).join('');
    return `<section class="card"><h2>Чистый чат</h2><p class="tiny" style="margin:0 0 12px">Ответы бота и команды можно удалить кнопкой ниже. Файлы и тревоги остаются.</p>
      <div class="field" style="margin:0"><label>Через сколько удалять объявления в чате</label><div class="chips">${chips}</div></div>
      <div class="actions">${P.actionButton('Очистить чат сейчас', 'access-wipe', '', 'button secondary block')}</div></section>`;
  }

  function clientCard(data, P) {
    const what = data.webapp ? 'стартовый экран с кнопкой приложения' : 'главное меню клиента';
    return `<section class="card"><h2>Как у клиента</h2><p class="tiny" style="margin:0 0 12px">Вкладки «Поиски», «Рынок», «Склад», «Подписка» и «Ещё» — это и есть вид клиента. Отличия у вас два: подписка бесплатная, и есть вкладка «Админ».</p>
      ${P.actionButton('Прислать экран в чат', 'access-client', '', 'button secondary block')}<div class="tiny" style="margin-top:8px">Бот пришлёт вам ${P.e(what)} — как после /start у клиента.</div></section>`;
  }

  function helpCard(data, P) {
    const app = 'Управление находится в приложении, во вкладке «Админ». Рискованные действия спрашивают подтверждение. Долгие задачи запускаются отсюда, а итог, как и раньше, приходит в чат с ботом. Кнопка ↻ сверху обновляет данные.';
    return `<section class="card wide"><h2>Помощь</h2><p class="tiny" style="margin:0 0 14px">${P.e(app)}</p><h3>В чате с ботом</h3>${P.tgHtml(data.help)}</section>`;
  }

  async function sendKeeping(P, data, name, raw, path, body, timeout) {
    try { return shown(P, await send(P, path, 'POST', body, timeout)); } catch (error) { P.apiError(error.message); return keep(data, name, raw); }
  }

  async function submitId(form, data, P, name, path, confirmText) {
    const raw = field(form, 'person').trim();
    if (!idPattern.test(raw) || Number(raw) <= 0) { P.toast('ID — это число из профиля, его даёт /myid'); return keep(data, name, raw); }
    if (confirmText && !await P.confirmBox(confirmText(raw))) return keep(data, name, raw);
    return sendKeeping(P, data, name, raw, path, { id: Number(raw) });
  }

  async function removeId(button, data, P, path, list, text) {
    const id = Number(button.dataset.id); const person = data[list].find(item => item.id === id);
    if (!person || !await P.confirmBox(text(`${label(person)} · ID ${id}`))) return undefined;
    return shown(P, await send(P, `${path}/${id}`, 'DELETE'));
  }

  function demoOwner() {
    const P = window.ParserApp;
    return !!(P && P.state.me && P.state.me.owner);
  }

  function demoView() {
    const ago = hours => new Date(Date.now() - hours * 3600000).toISOString().slice(0, 19);
    const owner = demoOwner();
    return {
      owner, me: owner ? 99 : 5551234,
      owners: [{ id: 99, name: 'Демо Админ', username: 'demo_admin', badges: ['Владелец', 'Разработчик'] }],
      admins: [{ id: 5551234, name: 'Тест-Эта', username: 'demo_eta', badges: ['Админ'] },
        { id: 5559876, name: 'Тест-Омега Константинопольская-Длинноимённая', username: 'demo_omega_with_a_very_long_nickname', badges: ['Админ', 'Разработчик'] }],
      testers: [{ id: 7012345, name: 'Тест-Дельта', username: 'demo_delta', onboarded: true, paused: false, joined_at: ago(240), access_until: ago(-24 * 21), live: true },
        { id: 7098765, name: 'Тест-Зета', username: '', onboarded: false, paused: true, joined_at: ago(100), access_until: null, live: true },
        { id: 7055555, name: 'Тест-Эпсилон', username: 'demo_epsilon', onboarded: true, paused: false, joined_at: ago(900), access_until: ago(30), live: false }],
      feedback: [{ at: ago(2), user: { id: 7012345, name: 'Тест-Дельта', username: 'demo_delta' }, url: 'https://www.avito.ru/krasnodar/telefony/iphone_13_pro_128', title: 'iPhone 13 Pro, 128 ГБ' },
        { at: ago(30), user: { id: 1234567, name: '', username: 'buyer' }, url: '', title: '' }],
      ttl: 0,
      ttl_options: [{ minutes: 0, title: 'Не удалять' }, { minutes: 30, title: '30 мин' }, { minutes: 60, title: '1 ч' }, { minutes: 480, title: '8 ч' }, { minutes: 720, title: '12 ч' }, { minutes: 1440, title: '24 ч' }],
      webapp: true,
      help: `Управление находится в приложении, во вкладке «Админ».\n\n<b>Команды с параметрами</b>\n/user ID, @ник или имя\n${owner ? '/set_price day 150\n' : ''}/debug — все команды отладки`
    };
  }

  function demo(path, method, body, store) {
    if (!store.view) store.view = demoView();
    const view = store.view; const route = path.split('?')[0].slice(base.length);
    if (!view.owner && method !== 'GET' && (route.startsWith('/admins') || route.startsWith('/testers'))) return new Error('Только для владельцев из .env');
    const done = result => ({ ...view, result });
    const id = Number(route.split('/')[2]);
    if (route === '/status') return view;
    if (route === '/admins' && method === 'POST') {
      if (view.owners.some(item => item.id === body.id)) return new Error('Это владелец из .env — он и так админ');
      if (view.admins.some(item => item.id === body.id)) return done('Уже админ.');
      view.admins.push({ id: body.id, name: '', username: '', badges: ['Админ'] }); return done(`✓ ${body.id} — админ.`);
    }
    if (route.startsWith('/admins/') && method === 'DELETE') { view.admins = view.admins.filter(item => item.id !== id); return done('Админка снята.'); }
    if (route === '/testers' && method === 'POST') {
      const until = body.days ? new Date(Date.now() + body.days * 86400000).toISOString().slice(0, 19) : null;
      view.testers = view.testers.filter(item => item.id !== body.id);
      view.testers.push({ id: body.id, name: '', username: '', onboarded: false, paused: false, joined_at: new Date().toISOString().slice(0, 19), access_until: until, live: true });
      return done(`✓ Доступ для ${body.id} открыт ${until ? `до ${until.slice(0, 10)}` : 'навсегда'}, уведомление отправлено.`);
    }
    if (route === '/testers/convert') {
      if (!Number.isInteger(body.days) || body.days < 1 || body.days > 365) return new Error('Дней подписки: от 1 до 365');
      const count = view.testers.length; view.testers = []; return done(`Переведено на подписку: ${count}.`);
    }
    if (route.startsWith('/testers/') && method === 'DELETE') { view.testers = view.testers.filter(item => item.id !== id); return done(`🗑 Доступ для ${id} закрыт.`); }
    if (route === '/ttl') { view.ttl = body.minutes; return done(`Автоудаление: ${(view.ttl_options.find(item => item.minutes === body.minutes) || {}).title}`); }
    if (route === '/wipe') return done('Чат очищен');
    if (route === '/client') return done('Экран клиента отправлен в чат');
    return new Error('Не найдено');
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'access',
    title: 'Доступ',
    hint: 'админы, люди с доступом, «Не то», чистый чат, помощь',
    order: 31,
    load: P => P.request(`${base}/status`),
    render: (data, P) => [adminsCard, testersCard, feedbackCard, cleanCard, clientCard, helpCard].map(card => card(data, P)).join(''),
    actions: {
      'access-admin-remove': (button, data, P) => removeId(button, data, P, '/admins', 'admins', name => `Снять админку у ${name}? Вкладка «Админ» и меню команд для него закроются.`),
      'access-tester-remove': (button, data, P) => removeId(button, data, P, '/testers', 'testers', name => `Закрыть доступ у ${name}? Объявления приходить перестанут.`),
      'access-ttl': async (button, data, P) => {
        const minutes = Number(button.dataset.minutes);
        if (minutes === data.ttl) return undefined;
        const result = shown(P, await send(P, '/ttl', 'POST', { minutes }));
        if (P.state.me) P.state.me.ttl = minutes;
        return result;
      },
      'access-wipe': async (button, data, P) => {
        if (!await P.confirmBox('Убрать из чата ответы бота и ваши команды? Файлы и тревоги останутся.')) return undefined;
        return shown(P, await send(P, '/wipe', 'POST', {}, 60000));
      },
      'access-client': async (button, data, P) => shown(P, await send(P, '/client', 'POST', {}, 30000)),
      'access-open': async button => {
        const url = button.dataset.url || '';
        if (!/^https:\/\//i.test(url)) return undefined;
        const tg = window.Telegram && window.Telegram.WebApp;
        if (tg && tg.openLink) tg.openLink(url); else window.open(url, '_blank', 'noopener');
        return undefined;
      }
    },
    submit: {
      'access-admin-form': (form, data, P) => submitId(form, data, P, 'admin', '/admins', id => `Сделать ${id} админом? Он получит админку в приложении и команды в чате.`),
      'access-tester-form': async (form, data, P) => {
        const raw = field(form, 'days').trim(); const kept = keep(data, 'tester-days', raw);
        if (raw && (!/^\d{1,4}$/.test(raw) || Number(raw) < 1 || Number(raw) > 3650)) { P.toast('Дней: от 1 до 3650, пусто — навсегда'); return keep(kept, 'tester', field(form, 'person').trim()); }
        const person = field(form, 'person').trim();
        if (!idPattern.test(person) || Number(person) <= 0) { P.toast('ID — это число из профиля, его даёт /myid'); return keep(kept, 'tester', person); }
        return sendKeeping(P, kept, 'tester', person, '/testers', { id: Number(person), days: raw ? Number(raw) : null });
      },
      'access-convert-form': async (form, data, P) => {
        const raw = field(form, 'days').trim(); const days = Number(raw);
        if (!/^\d+$/.test(raw) || days < 1 || days > 365) { P.toast('Дней подписки: от 1 до 365'); return keep(data, 'days', raw); }
        if (!await P.confirmBox(`Перевести всех с доступом (${data.testers.length}) на подписку на ${days} дн.? Доступ по приглашению у них закроется.`)) return keep(data, 'days', raw);
        return sendKeeping(P, data, 'days', raw, '/testers/convert', { days }, 120000);
      }
    },
    demo
  });
})();
