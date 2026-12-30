(() => {
  const sections = window.ParserAdminSections = window.ParserAdminSections || [];
  const TEXT_MAX = 4096;
  const MINUTES = { min: 5, max: 120, default: 30 };
  const KINDS = ['race', 'probe', 'scan', 'compare'];
  const PROBE_URL = /^https:\/\/([a-z0-9-]+\.)*avito\.ru\/\S*_\d{6,}$/i;
  const EXPERIMENTS = {
    race: { title: 'Перезагрузка против JSON', chat: '/race 30', text: 'Третья вкладка перезагружает поиск раз в ~5 с, бот сравнивает, кто первым видит новые объявления.' },
    probe: { title: 'Тест объявления', chat: '/probe ссылка', text: 'Раз в 5 с открываю страницу объявления и смотрю, когда оно появится в выдаче бота. До 20 минут.' },
    scan: { title: 'Поиск по всей России', chat: '/scan 30 все', text: 'Основной поиск на это время стоит, людям ничего не уходит. Считаю новые объявления, скорость и города.' },
    compare: { title: 'Сравнить с другим городом', chat: '/compare_city Москва', text: 'Цены калькулятора Авито в двух городах по всем моделям из базы: ~400 запросов, около получаса.' }
  };

  const clock = value => value ? new Date(value).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }) : '';
  const note = text => `<p class="tiny" style="margin:0 0 12px">${text}</p>`;

  const UPLOAD_MAX = 20 * 1024 * 1024;
  const CAPTION_MAX = 1024;
  function keepDraft(data) {
    const input = document.getElementById('groups-say-text');
    if (input) data.draft = input.value;
    return data.draft || '';
  }
  function chosenFile() {
    const input = document.getElementById('groups-say-file');
    return input && input.files && input.files[0] ? input.files[0] : null;
  }
  function sentLine(sent, P) {
    if (!sent) return '';
    const where = sent.to === 'users' ? 'пользователям' : 'админам';
    if (sent.started) return `<p class="tiny" style="margin:12px 0 0">${P.e(sent.result)} ${where}: получателей ${P.e(sent.total)}. Итог придёт в чат.</p>`;
    const failed = (sent.failed || []).length ? ` Не доставлено: ${sent.failed.join(', ')} — не открывали бота.` : '';
    return `<p class="tiny" style="margin:12px 0 0">Отправлено ${where}: ${P.e(sent.delivered)} из ${P.e(sent.total)}.${P.e(failed)}</p>`;
  }
  function renderGroups(data, P) {
    const buttons = P.actionButton(`Админам · ${data.admins}`, 'groups-say', 'data-to="admins"')
      + P.actionButton(`Пользователям · ${data.users || 0}`, 'groups-say', 'data-to="users"', 'button secondary');
    const mail = '<p class="tiny" style="margin:0 0 10px">Пользователям — только служебные сообщения: о работе бота, техработах, оплате. Рекламу не рассылаем.</p>';
    const file = '<div class="field"><label for="groups-say-file">Фото, видео или файл — по желанию</label><input class="input file-input" id="groups-say-file" type="file"></div>';
    return `<section class="card wide"><h2>Написать от имени бота</h2><div class="field"><label for="groups-say-text">Текст сообщения</label><textarea class="input" id="groups-say-text" rows="5" maxlength="${TEXT_MAX}" placeholder="Например: сегодня с 15:00 короткий перерыв" style="resize:vertical">${P.e(data.draft || '')}</textarea></div>${file}${mail}<div class="actions" style="margin-top:4px">${buttons}</div><p class="tiny" style="margin:10px 0 0">С файлом текст станет подписью — до ${CAPTION_MAX} символов. Файл до 20 МБ: фото придёт картинкой, видео — видео, остальное — файлом.</p>${sentLine(data.sent, P)}</section>`;
  }

  function groupsDemo(path, method, body, store) {
    if (!store.admins) {
      Object.assign(store, { owner: !!(window.ParserApp && window.ParserApp.state.me && window.ParserApp.state.me.owner), admins: 2, users: 40 });
    }
    const route = path.split('?')[0];
    const view = () => ({ owner: store.owner, admins: store.admins, users: store.users });
    if (route === '/api/admin/groups/status' && method === 'GET') return view();
    if (route === '/api/admin/groups/say' && method === 'POST') {
      if (!body.to) return { to: 'admins', delivered: store.admins, total: store.admins, failed: [], kind: 'photo' };
      const text = typeof body.text === 'string' ? body.text.trim() : '';
      if (!text || text.length > TEXT_MAX) return new Error(`Напишите текст — до ${TEXT_MAX} символов`);
      if (body.to === 'users') {
        return { to: 'users', mail: 'service', delivered: store.users, total: store.users, failed: [], kind: 'text' };
      }
      if (!store.admins) return new Error('Некому отправить: список пуст (админам в личку).');
      return { to: 'admins', delivered: store.admins, total: store.admins, failed: [] };
    }
    return new Error('Не найдено');
  }

  sections.push({
    key: 'groups', title: 'Рассылка', hint: 'сообщения от имени бота админам и пользователям', order: 33, owner: true,
    load: P => P.request('/api/admin/groups/status', { timeout: 30000 }),
    render: renderGroups,
    actions: {
      'groups-say': async (button, data, P) => {
        const text = keepDraft(data).trim(); const file = chosenFile();
        const to = button.dataset.to === 'users' ? 'users' : 'admins';
        const mail = 'service';
        if (!text && !file) { P.toast('Напишите текст или выберите файл'); return; }
        if (file && file.size > UPLOAD_MAX) { P.toast('Файл больше 20 МБ'); return; }
        if (file && text.length > CAPTION_MAX) { P.toast(`Подпись к файлу — до ${CAPTION_MAX} символов`); return; }
        if (text.length > TEXT_MAX) { P.toast(`Не длиннее ${TEXT_MAX} символов`); return; }
        const count = to === 'users' ? data.users : data.admins;
        const where = to === 'users' ? `пользователям в личку (${count})` : `админам в личку (${count})`;
        if (!await P.confirmBox(`Отправить ${file ? `«${file.name.slice(0, 40)}»` : 'сообщение'} от имени бота ${where}?`)) return;
        let payload = JSON.stringify({ to, text, mail });
        if (file) { payload = new FormData(); payload.append('to', to); payload.append('text', text); payload.append('mail', mail); payload.append('file', file, file.name); }
        const sent = await P.request('/api/admin/groups/say', { method: 'POST', body: payload, timeout: 170000 });
        P.toast(sent.started ? `${sent.result}: ${sent.total} получателей, итог придёт в чат` : `Отправлено: ${sent.delivered} из ${sent.total}`);
        return { ...data, draft: '', sent };
      }
    },
    demo: groupsDemo
  });

  function remember(data) {
    const fields = { race: ['minutes'], probe: ['url'], scan: ['minutes', 'all'], compare: ['city'] };
    data.form = data.form || {};
    Object.entries(fields).forEach(([kind, names]) => {
      const form = document.getElementById(`lab-${kind}-form`);
      if (!form) return;
      data.form[kind] = Object.fromEntries(names.filter(name => form.elements[name]).map(name => {
        const field = form.elements[name];
        return [name, field.type === 'checkbox' ? field.checked : field.value];
      }));
    });
    return data.form;
  }
  function minutesValue(raw, data, P) {
    const limits = data.minutes || MINUTES;
    const text = String(raw === undefined || raw === null ? '' : raw).trim();
    if (!text) return limits.default;
    const minutes = Number(text);
    if (Number.isInteger(minutes) && minutes >= limits.min && minutes <= limits.max) return minutes;
    P.toast(`Минуты: от ${limits.min} до ${limits.max}`);
    return null;
  }
  async function start(kind, payload, ask, data, P) {
    if (!await P.confirmBox(ask)) return;
    const next = await P.request(`/api/admin/lab/${kind}`, { method: 'POST', body: JSON.stringify(payload), timeout: 30000 });
    P.toast('Запущено — итог придёт в чат');
    return { ...next, form: data.form };
  }
  function runLine(item, P) {
    const who = item.source === 'chat' ? 'запущено из чата — итог придёт туда' : item.mine ? 'итог придёт вам в чат' : 'запустил другой админ — итог придёт ему';
    const parts = [item.detail, item.ends_at ? `до ${clock(item.ends_at)}` : '', who].filter(Boolean).join(' · ');
    return `<div class="entry-item row"><span><strong>${P.e(EXPERIMENTS[item.key].title)}</strong><small>${P.e(parts)}</small></span><span class="pill blue">идёт</span></div>`;
  }
  function minutesField(kind, value, data, P) {
    const limits = data.minutes || MINUTES;
    return `<div class="field"><label for="lab-${kind}-minutes">Минут, от ${limits.min} до ${limits.max}</label><input class="input" id="lab-${kind}-minutes" name="minutes" type="number" inputmode="numeric" min="${limits.min}" max="${limits.max}" value="${P.e(value === undefined ? limits.default : value)}"></div>`;
  }
  function labCard(item, fields, P, blocked = '') {
    const meta = EXPERIMENTS[item.key];
    const label = item.running ? 'Идёт — итог придёт в чат' : blocked || 'Запустить';
    const head = `<div class="row market-card-head"><h2>${P.e(meta.title)}</h2>${item.running ? '<span class="pill blue">идёт</span>' : ''}</div>`;
    return `<section class="card">${head}${note(`${P.e(meta.text)} В чате: ${P.e(meta.chat)}`)}<form id="lab-${item.key}-form" novalidate>${fields}<button type="submit" class="button block" ${item.running || blocked ? 'disabled' : ''}>${P.e(label)}</button></form></section>`;
  }
  function renderLab(data, P) {
    const items = data.experiments || [];
    const byKey = Object.fromEntries(items.map(item => [item.key, item]));
    const form = data.form || {};
    const running = items.filter(item => item.running);
    const value = (kind, name) => (form[kind] || {})[name];
    const status = `<section class="card wide"><div class="row market-card-head"><h2>Сейчас</h2>${P.actionButton('Обновить', 'lab-refresh', '', 'button secondary small')}</div>`
      + (data.notice ? `<p class="muted" style="margin:0 0 12px">${P.e(data.notice)}</p>` : '')
      + (running.length ? `<div class="list entry-list">${running.map(item => runLine(item, P)).join('')}</div>` : '<p class="tiny" style="margin:0">Ничего не запущено. Итог каждого эксперимента бот пришлёт в чат тому, кто его запустил.</p>')
      + '</section>';
    const cards = [];
    if (byKey.race) cards.push(labCard(byKey.race, minutesField('race', value('race', 'minutes'), data, P), P));
    if (byKey.probe) cards.push(labCard(byKey.probe, `<div class="field"><label for="lab-probe-url">Ссылка на объявление</label><input class="input" id="lab-probe-url" name="url" type="url" inputmode="url" maxlength="500" autocomplete="off" placeholder="https://www.avito.ru/…_1234567890" value="${P.e(value('probe', 'url') || '')}"></div>`, P));
    if (byKey.scan) {
      const all = value('scan', 'all') ? 'checked' : '';
      const fields = `${minutesField('scan', value('scan', 'minutes'), data, P)}<div class="row field"><span class="muted">Вместе с компаниями</span><label class="switch"><input type="checkbox" id="lab-scan-all" name="all" ${all} aria-label="Вместе с компаниями"><span></span></label></div>`
        + (data.paused ? note('Поиск на паузе — сначала запустите его в обзоре админки.') : '');
      cards.push(labCard(byKey.scan, fields, P, data.paused ? 'Сначала запустите поиск' : ''));
    }
    if (byKey.compare) cards.push(labCard(byKey.compare, `<div class="field"><label for="lab-compare-city">Другой город — сравним с: ${P.e(data.city || '')}</label><input class="input" id="lab-compare-city" name="city" maxlength="40" autocomplete="off" placeholder="${P.e(data.default_city || '')}" value="${P.e(value('compare', 'city') || '')}"></div>`, P));
    return status + cards.join('');
  }

  function labDemo(path, method, body, store) {
    store.runs = store.runs || {};
    const now = Date.now();
    Object.keys(store.runs).forEach(kind => { if (store.runs[kind].until < now) delete store.runs[kind]; });
    const view = extra => ({
      experiments: KINDS.map(key => {
        const run = store.runs[key];
        return run ? { key, running: true, source: 'app', mine: true, started_at: run.started_at, ends_at: run.ends_at, detail: run.detail }
          : { key, running: false, source: null, mine: false, started_at: null, ends_at: null, detail: '' };
      }),
      paused: false, city: 'Краснодар', default_city: 'Москва', minutes: MINUTES, ...extra
    });
    const route = path.split('?')[0];
    if (route === '/api/admin/lab/status' && method === 'GET') return view({});
    const kind = route.split('/').pop();
    if (method !== 'POST' || !KINDS.includes(kind)) return new Error('Не найдено');
    if (store.runs[kind]) return new Error('Уже идёт — итог придёт в чат.');
    const minutes = kind === 'probe' ? 20 : kind === 'compare' ? 30 : body.minutes === undefined ? MINUTES.default : body.minutes;
    if (!Number.isInteger(minutes) || minutes < MINUTES.min || minutes > MINUTES.max) return new Error(`Минуты: от ${MINUTES.min} до ${MINUTES.max}`);
    if (kind === 'probe' && !PROBE_URL.test(String(body.url || '').trim())) return new Error('Пришлите ссылку на объявление: https://www.avito.ru/krasnodar/telefony/..._1234567890');
    const city = String(body.city || '').trim() || 'Москва';
    if (kind === 'compare' && !/^[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё .-]{0,39}$/.test(city)) return new Error('Город: буквы, пробелы и дефис, до 40 символов');
    const sellers = body.all ? 'частников и компаний' : 'частников';
    const id = kind === 'probe' ? String(body.url).trim().match(/_(\d{6,})$/)[1] : '';
    const detail = { race: `${minutes} мин`, probe: `объявление ${id}`, scan: `${minutes} мин, ${sellers}`, compare: `Краснодар ↔ ${city}` }[kind];
    const notice = {
      race: `🏁 Запустил эксперимент на ${minutes} мин: третья вкладка перезагружает поиск раз в ~5 с, бот сравнивает, кто первым видит новые объявления. Итог пришлю в чат.`,
      probe: `🔬 Слежу за объявлением ${id}: раз в 5 с открываю его страницу и смотрю, когда оно появится в выдаче бота (до 20 мин). Итог пришлю в чат.`,
      scan: `🇷🇺 Запустил тест на ${minutes} мин: основной поиск стоит, раз в ~3 с смотрю новые объявления ${sellers} по всей России. Людям ничего не уходит. Итог пришлю в чат.`,
      compare: `🏙 Сравниваю цены калькулятора Авито: Краснодар и ${city} — по всем моделям, памяти и состояниям из базы, оба города подряд. Это ~400 запросов, около получаса. Итог пришлю в чат.`
    }[kind];
    store.runs[kind] = { until: now + minutes * 60000, started_at: new Date(now).toISOString(), ends_at: kind === 'compare' ? null : new Date(now + minutes * 60000).toISOString(), detail };
    return view({ notice });
  }

  sections.push({
    key: 'lab', title: 'Эксперименты', hint: 'гонка вкладок, тест объявления, вся Россия, другой город', order: 25, owner: true,
    load: P => P.request('/api/admin/lab/status'),
    render: renderLab,
    actions: {
      'lab-refresh': async (button, data, P) => {
        remember(data);
        return { ...await P.request('/api/admin/lab/status'), form: data.form };
      }
    },
    submit: {
      'lab-race-form': async (form, data, P) => {
        const minutes = minutesValue(remember(data).race.minutes, data, P);
        if (minutes === null) return;
        return start('race', { minutes }, `Запустить эксперимент на ${minutes} мин? Третья вкладка будет перезагружать поиск Авито раз в ~5 с.`, data, P);
      },
      'lab-probe-form': async (form, data, P) => {
        const url = String(remember(data).probe.url || '').trim();
        if (!url) { P.toast('Вставьте ссылку на объявление'); return; }
        return start('probe', { url }, 'Следить за объявлением до 20 минут? Итог придёт в чат.', data, P);
      },
      'lab-scan-form': async (form, data, P) => {
        const values = remember(data).scan;
        const minutes = minutesValue(values.minutes, data, P);
        if (minutes === null) return;
        return start('scan', { minutes, all: !!values.all }, `Остановить основной поиск на ${minutes} мин и смотреть всю Россию? Людям за это время ничего не придёт.`, data, P);
      },
      'lab-compare-form': async (form, data, P) => {
        const city = String(remember(data).compare.city || '').trim();
        return start('compare', { city }, `Сравнить цены с городом «${(city || data.default_city || '').slice(0, 40)}»? Это ~400 запросов к Авито, около получаса.`, data, P);
      }
    },
    demo: labDemo
  });
})();
