(() => {
  const root = '/api/admin/ops';
  const LOG_SIZES = [30, 50, 100, 200];
  const ERROR_SPANS = [[15, t('15 мин')], [60, t('1 час')], [180, t('3 часа')], [1440, t('сутки')]];
  const CAPTCHA_TEXT = /^[0-9A-Za-zА-Яа-яЁё]{1,20}$/;
  const LOGIN_RESUME = t('Сейчас идёт вход в Авито через браузер бота. Запустить поиск? Вход может прерваться.');
  const post = (P, path, body = {}, timeout) => P.request(`${root}${path}`, { method: 'POST', body: JSON.stringify(body), timeout });
  const picture = value => typeof value === 'string' && /^data:image\/(?:png|jpeg);base64,[A-Za-z0-9+/]+=*$/.test(value) ? value : '';
  const shot = (P, value, alt, width = '100%') => picture(value) ? `<img class="admin-shot" src="${P.e(value)}" alt="${P.e(alt)}" style="display:block;width:100%;max-width:${width};height:auto;margin-top:12px;border-radius:12px;border:1px solid var(--line)">` : '';
  const clock = value => value ? new Date(value).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }) : '';
  const head = (P, title, side = '') => `<div class="row market-card-head"><h2>${P.e(title)}</h2>${side}</div>`;
  const note = (P, text, top = 8) => `<div class="tiny" style="margin-top:${top}px">${P.e(text)}</div>`;
  const pre = (P, lines) => lines && lines.length ? `<div class="tg-text"><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${P.e(P.neutral(lines.join('\n')))}</pre></div>` : note(P, t('Пусто'), 0);
  const link = (P, url) => /^https?:\/\//i.test(url) ? `<a href="${P.e(url)}" target="_blank" rel="noopener noreferrer">${P.e(url)}</a>` : P.e(url);
  const segmented = (P, action, name, options, current) => `<div class="segmented" style="margin-bottom:12px">${options.map(([value, title]) => `<button type="button" data-action="${action}" data-${name}="${P.e(value)}" class="${value === current ? 'selected' : ''}">${P.e(title)}</button>`).join('')}</div>`;
  const HEALTH = { ok: t('Работает'), paused: t('На паузе'), captcha: t('Ждёт капчу'), browser: t('Вход через браузер'), blocked: t('Пауза после блока'), held: t('Тест владельца'), late: t('Нет проверок') };
  const stateTitle = d => (d.health && HEALTH[d.health.key]) || (d.captcha_wait ? t('Ждёт капчу') : d.browser_until ? t('Вход через браузер') : d.paused ? t('На паузе') : t('Работает'));
  const pad = n => String(n).padStart(2, '0');
  const dayTime = value => { const d = new Date(value); return Number.isNaN(d.getTime()) ? '' : `${pad(d.getDate())}.${pad(d.getMonth() + 1)} ${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const fresh = (data, next) => ({ ...data, ...next, browser: next.browser || (next.browser_until ? data.browser : null), captcha: next.captcha_wait ? data.captcha : null });

  function statusCard(d, P) {
    return `<section class="card"><div class="row" style="align-items:flex-start"><div style="min-width:0;flex:1">${P.tgHtml(d.status)}</div><span class="pill">${P.e(stateTitle(d))}</span></div><div class="actions">${P.actionButton(t('Обновить'), 'ops-refresh', '', 'button secondary')}</div>${note(P, t('Обновлено в {0}', clock(d.at)))}</section>`;
  }
  function speedCard(d, P) {
    return `<section class="card">${P.tgHtml(d.speed)}</section>`;
  }
  function captchaCard(d, P) {
    if (!d.captcha_wait) return '';
    const c = d.captcha;
    let body = `<div class="tiny">${t('Авито просит капчу, поиск ждёт. Картинка и ссылка уже в личке с ботом — можно решить и здесь.')}</div><div class="actions">${P.actionButton(t('Показать капчу'), 'ops-captcha-show', '', 'button block')}</div>`;
    if (c && c.kind === 'text') {
      body = `<div class="tiny">${t('Введите символы с картинки. Итог придёт в чат.')}</div>${shot(P, c.image, t('Капча'), '360px')}<form id="ops-captcha-form" class="inline-controls" style="margin-top:12px"><input class="input" id="ops-captcha-text" maxlength="20" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="${t('Символы с картинки')}" aria-label="${t('Символы с картинки')}"><button type="submit" class="button small">${t('Ввести')}</button></form><div class="actions">${P.actionButton(t('Другая картинка'), 'ops-captcha-new', '', 'button secondary')}${P.actionButton(t('Обновить'), 'ops-captcha-show', '', 'button secondary')}</div>`;
    } else if (c) {
      const go = (c.links || []).length ? `<div class="tg-text actions"><a class="button block" href="${P.e(c.links[0])}" target="_blank" rel="noopener noreferrer">${t('🧩 Решить капчу')}</a></div>` : '';
      body = `<div class="tiny">${t('Нажмите «Решить капчу» — откроется браузер бота: нажимайте и тяните прямо по картинке, как на сайте.')}</div>${go}${shot(P, c.image, t('Страница Авито'))}<div class="actions">${P.actionButton(t('Обновить'), 'ops-captcha-show', '', 'button secondary')}</div>`;
    }
    return `<section class="card wide">${head(P, t('Капча'), `<span class="pill">${t('ждёт ответа')}</span>`)}${body}</section>`;
  }
  function pauseCard(d, P) {
    const now = d.browser_until ? t('Поиск на паузе: вход в Авито через браузер до {0}.', clock(d.browser_until)) : d.paused ? t('Поиск на паузе, новые объявления не приходят.') : t('Поиск работает.');
    const button = d.paused ? P.actionButton(t('Запустить поиск'), 'ops-resume', '', 'button block') : P.actionButton(t('Поставить на паузу'), 'ops-pause', '', 'button secondary block');
    return `<section class="card">${head(P, t('Пауза поиска'), `<span class="pill">${d.browser_until ? t('вход в Авито') : d.paused ? t('на паузе') : t('работает')}</span>`)}<div class="tiny">${P.e(now)}</div><div class="actions">${button}</div></section>`;
  }
  function ipCard(d, P) {
    const ip = d.ip;
    const lanes = ip && Array.isArray(ip.lanes) && ip.lanes.length > 1 ? ip.lanes : ip ? [ip] : [];
    const word = account => account === true ? t('есть') : account === false ? t('нет') : t('не определён');
    const pairs = lanes.flatMap(lane => { const p = lanes.length > 1 ? `${t('Линия {0}:', lane.n)} ` : ''; return [[t('{0}Авито видит', p), lane.ip], [p ? t('{0}прокси', p) : t('Прокси'), lane.proxy], [p ? t('{0}вход в аккаунт', p) : t('Вход в аккаунт Авито'), word(lane.account)]]; });
    const rows = ip ? `<div class="detail-list">${pairs.map(([title, value]) => `<div class="row detail-row"><span>${P.e(title)}</span><strong>${P.e(value)}</strong></div>`).join('')}</div>` : note(P, t('Какой IP видит Авито и есть ли вход в аккаунт.'), 0);
    const rotate = d.owner ? P.actionButton(t('Сменить IP'), 'ops-rotate', '', 'button secondary') : '';
    return `<section class="card">${head(P, t('IP и вход в Авито'))}${rows}<div class="actions">${P.actionButton(t('Проверить IP'), 'ops-ip', '', 'button secondary')}${rotate}</div>${d.owner ? note(P, t('Смена IP выполнится перед следующей проверкой, итог придёт в чат')) : ''}</section>`;
  }
  function browserCard(d, P) {
    if (!d.owner) return '';
    const b = d.browser_until && d.browser;
    const urls = b && Array.isArray(b.urls) ? b.urls : [];
    const opened = b ? `<div class="tg-text" style="margin-top:12px">${urls.map(url => link(P, url)).join('<br>')}</div>${b.hint ? P.tgHtml(b.hint) : ''}${note(P, t('Ссылка открывается на одном устройстве и действует до {0}. Войдите в Авито или решите капчу, потом нажмите кнопку ниже.', clock(d.browser_until)))}`
      : d.browser_until ? note(P, t('Поиск на паузе для входа через браузер до {0}.', clock(d.browser_until))) : '';
    const done = d.browser_until ? `<div class="actions">${P.actionButton(t('Я вошёл — запустить поиск'), 'ops-resume', 'data-done="1"', 'button block')}</div>` : '';
    const enter = d.remote ? P.actionButton(t('Войти в Авито'), 'ops-browser', '', 'button secondary') : '';
    return `<section class="card">${head(P, t('Браузер бота'))}${enter ? `<div class="actions" style="margin-top:0">${enter}</div>` : ''}${d.remote ? '' : note(P, t('Страница браузера выключена: REMOTE_ENABLED=false или занят REMOTE_PORT.'))}${opened}${done}</section>`;
  }
  function logCard(d, P) {
    const l = d.log;
    return `<section class="card wide">${head(P, t('Лог'), `<span class="pill">${t('строк')}</span>`)}${segmented(P, 'ops-log', 'lines', LOG_SIZES.map(n => [n, String(n)]), l ? l.count : null)}${l ? pre(P, l.lines) : note(P, t('Выберите, сколько последних строк показать.'), 0)}${d.owner ? `<div class="actions">${P.actionButton(t('Файл лога в чат'), 'ops-logfile', '', 'button secondary block')}</div>` : ''}</section>`;
  }
  function errorsCard(d, P) {
    const r = d.errors;
    const span = r ? (ERROR_SPANS.find(([minutes]) => minutes === r.minutes) || [r.minutes, t('{0} мин', r.minutes)])[1] : '';
    const kinds = r && r.kinds.length ? `<div class="detail-list" style="margin-top:12px">${r.kinds.map(item => `<div class="row detail-row"><span style="min-width:0;overflow-wrap:anywhere">${P.e(P.neutral(item.text))}</span><strong>${P.e(item.count)}×</strong></div>`).join('')}</div>` : '';
    const body = r ? `<div class="market-number">${P.e(P.number(r.count))}</div>${note(P, t('предупреждений и ошибок за {0}', span), 2)}${r.partial && dayTime(r.from) ? note(P, t('В логе есть записи только с {0}', dayTime(r.from)), 2) : ''}${kinds}${r.lines.length ? `<span class="section-label">${t('Последние')}</span>${pre(P, r.lines)}` : ''}` : note(P, t('Предупреждения и ошибки из лога: сколько, какие чаще, последние строки.'), 0);
    return `<section class="card wide">${head(P, t('Ошибки'))}${segmented(P, 'ops-errors', 'minutes', ERROR_SPANS, r ? r.minutes : null)}${body}</section>`;
  }
  function liveCard(d, P) {
    const live = d.live;
    const where = !live ? t('Выключен') : live.mine ? t('У вас в личке с ботом') : live.group ? t('В группе {0}{1}', live.chat, live.thread ? t(', тема {0}', live.thread) : '') : t('В личке админа {0}', live.chat);
    const buttons = [live ? P.actionButton(t('Выключить'), 'ops-live-off', '', 'button secondary') : '', live && live.mine ? '' : P.actionButton(t('Включить у меня'), 'ops-live-here', '', 'button secondary')].join('');
    return `<section class="card">${head(P, t('Живой статус'), `<span class="pill">${live ? t('включён') : t('выключен')}</span>`)}<div class="detail-list"><div class="row detail-row"><span>${t('Где')}</span><strong>${P.e(where)}</strong></div></div><div class="actions">${buttons}</div>${note(P, t('Закреплённое сообщение со статусом и скоростью, обновляется само. Выключить можно здесь же.'))}</section>`;
  }
  function restartCard(d, P) {
    if (!d.owner) return '';
    return `<section class="card">${head(P, t('Перезапуск'))}<div class="tiny">${t('Поиск остановится примерно на 30 секунд, потом бот вернётся сам.')}</div><div class="actions">${P.actionButton(t('Перезапустить бота'), 'ops-restart', '', 'button secondary block')}</div></section>`;
  }
  function helpCard(d, P) {
    return `<section class="card wide">${head(P, t('Команды в чате'))}<div class="detail-list" style="margin-bottom:12px"><div class="row detail-row"><span>${t('Ваш ID')}</span><strong>${P.e(d.uid)}</strong></div></div>${P.tgHtml(d.debug)}</section>`;
  }

  async function showCaptcha(data, P) {
    const c = await P.request(`${root}/captcha`, { timeout: 75000 });
    if (!c.waiting) { P.toast(t('Капчу уже решили')); return { ...data, captcha_wait: false, captcha: null }; }
    return { ...data, captcha_wait: true, captcha: c };
  }

  async function setPaused(data, P, paused) {
    await P.request('/api/admin/pause', { method: 'POST', body: JSON.stringify({ paused }), timeout: 60000 });
    P.toast(paused ? t('Поиск на паузе') : t('Поиск запущен'));
    return fresh(data, await P.request(`${root}/status`));
  }

  function demoShot(title) {
    const canvas = document.createElement('canvas'); canvas.width = 640; canvas.height = 360;
    const g = canvas.getContext('2d');
    const fill = g.createLinearGradient(0, 0, 0, 360); fill.addColorStop(0, '#24262d'); fill.addColorStop(1, '#050507');
    g.fillStyle = fill; g.fillRect(0, 0, 640, 360);
    g.strokeStyle = 'rgba(255,255,255,.35)'; g.lineWidth = 2; g.strokeRect(24, 24, 592, 312);
    g.fillStyle = '#dfe2ea'; g.font = '600 30px system-ui, sans-serif'; g.textAlign = 'center'; g.fillText(title, 320, 190);
    return canvas.toDataURL('image/png');
  }
  function demoSearch() {
    return window.ParserApp.state.demoData.admin.overview.search;
  }
  function demoHealth(s) {
    if (s.browserUntil && s.browserUntil > Date.now()) return ['browser', t('🖥 Вход через браузер до {0}', clock(new Date(s.browserUntil).toISOString()))];
    if (demoSearch().paused) return ['paused', t('⏸ На паузе')];
    if (s.captcha) return ['captcha', t('🧩 Ждёт капчу — картинка у админов в личке, решить можно в приложении: Админ → Состояние')];
    return ['ok', t('🟢 Мониторинг работает')];
  }
  function demoStatus(s) {
    const now = new Date();
    const time = now.toLocaleTimeString('ru-RU');
    return [`<b>${t('📊 Статус')}</b>`, demoHealth(s)[1], t('🕒 Последняя проверка: {0} (4 с назад)', time), t('🏙 Краснодар: 4 с назад · Москва: нет поисков'), t('⏱ Ритм: проверка раз в ~6 с'),
      t('⛔ Блокировок: 2 (последняя: 05.11 09:14)'), t('⚠️ Ошибка: нет'), t('🎯 Постов: за час 3, за сутки 41'),
      t('🌐 Соединение: socks5://***@mobile-proxy:1080'), t('💰 Рынок: 312 оценок, обновлено сегодня'),
      t('👤 Аккаунт Авито: вход есть'), t('📱 Моделей: 18 · 🤖 ИИ: deepseek (сбоев: 0)')].join('\n');
  }
  function demoOwner() {
    const P = window.ParserApp;
    return !!(P && P.state.me && P.state.me.owner);
  }
  function demoSnapshot(s) {
    const [key, title] = demoHealth(s);
    return {
      status: demoStatus(s), health: { key, title },
      speed: `<b>${t('⚡ За последний час')}</b>${t('\n🔍 Проверок: 588 (раз в ~6.1 с), полной загрузкой страницы: 12\n⛔ Блоков: 1 · 🔄 смен IP по запросу: 0\n🎯 Постов: 3 · 🗑 снято после проверки: 1 · ⌛ пропущено поздних (> 30 мин): 0\n⏱ Свежесть (опубликовано → бот увидел): медиана 41 с, лучшая 9 с (по 7 новым)\n')}<b>${t('Последние посты')}</b>${t('\n• 14:02 iPhone 13 Pro 128 ГБ — 38 500 ₽')} <a href="https://www.avito.ru/">↗</a>${t('\n• 13:37 iPhone 12 64 ГБ — 19 900 ₽')}`,
      paused: demoSearch().paused, browser_until: s.browserUntil && s.browserUntil > Date.now() ? new Date(s.browserUntil).toISOString() : null,
      captcha_wait: s.captcha, remote: true, live: s.live, uid: 99, at: new Date().toISOString(), owner: demoOwner(),
      debug: [[`<b>${t('🛠 Отладка и управление')}</b>`], [t('/status_here — живой статус в этом чате/теме, /status_off — выключить')], [t('/speed — проверки, блоки, посты, свежесть за час')],
        [t('/log 50 — последние строки лога · /errors 60 — ошибки за N минут')], [t('/logfile — файл лога'), true], [t('/ip — какой IP видит Авито')],
        [t('/rotate — сменить IP · /screen — скриншот браузера бота · /browser — войти в Авито'), true], [t('/restart — перезапустить бота'), true],
        [t('/myid — узнать свой ID (работает у всех)')]].filter(([, only]) => !only || demoOwner()).map(([line]) => line).join('\n')
    };
  }
  const demoLines = [t('14:02:11 Пост: iPhone 13 Pro 128 ГБ — 38 500 ₽'), t('14:01:57 Проверка: 50 объявлений, новых 1'), t('14:01:20 Авито ответил 429, пауза 30 с'), t('14:00:43 Проверка: 50 объявлений, новых 0'), t('13:59:02 Калькулятор Авито: таймаут'), t('13:58:40 Смена IP мобильного прокси: HTTP 200')];
  function demo(path, method, body, store) {
    const [route, query] = path.slice(root.length).split('?');
    const params = new URLSearchParams(query || '');
    if (!demoOwner() && ['/logfile', '/rotate', '/restart', '/browser', '/captcha', '/captcha/new'].includes(route)) return new Error(t('Только для владельцев из .env'));
    if (!store.ready) Object.assign(store, { ready: true, browserUntil: 0, captcha: true, live: { chat: -1001234567890, message: 77, thread: 12, mine: false, group: true } });
    const snap = () => demoSnapshot(store);
    if (route === '/status') return snap();
    if (route === '/log') { const n = Number(params.get('lines')) || 30; if (n < 1 || n > 200) return new Error(t('Строк: от 1 до 200')); return { count: n, lines: Array.from({ length: Math.min(n, 18) }, (_, i) => demoLines[i % demoLines.length]) }; }
    if (route === '/errors') { const minutes = Number(params.get('minutes')) || 60; return { minutes, count: minutes >= 180 ? 14 : 3, kinds: [{ text: t('Авито ответил #, пауза # с'), count: 2 }, { text: t('Калькулятор Авито: таймаут'), count: 1 }], lines: [demoLines[2], demoLines[4]], from: new Date(Date.now() - 9 * 3600000).toISOString(), partial: minutes > 540 }; }
    if (route === '/logfile') return { ok: true };
    if (route === '/ip') return { ip: 'RU PJSC MegaFon 203.0.113.7', proxy: 'socks5://***@mobile-proxy:1080', account: true };
    if (route === '/rotate') return { started: true };
    if (route === '/restart') return { message: t('♻️ Перезапускаю бота — вернусь через ~30 с.') };
    if (route === '/browser') {
      demoSearch().paused = true; store.browserUntil = Date.now() + 15 * 60000;
      return { ...snap(), browser: { urls: ['https://bot.example.ru/c/demo-link'], hint: '' } };
    }
    if (route === '/captcha' && method === 'GET') return store.captcha ? { waiting: true, kind: 'text', image: demoShot('x7k2m9') } : { waiting: false };
    if (route === '/captcha') {
      if (!store.captcha) return new Error(t('Капчу сейчас не ждём — её уже решили или время вышло'));
      if (!CAPTCHA_TEXT.test(String(body.text || '').trim())) return new Error(t('Введите символы с картинки: буквы и цифры'));
      store.captcha = false;
      return { message: t('⏳ Ввожу символы на Авито… Итог придёт в чат.') };
    }
    if (route === '/captcha/new') return store.captcha ? { message: t('Запрашиваю другую картинку…') } : new Error(t('Капчу сейчас не ждём — её уже решили или время вышло'));
    if (route === '/live/off') { store.live = null; return { ...snap(), message: t('⏹ Живой статус больше не обновляется.') }; }
    if (route === '/live/here') { store.live = { chat: 99, message: 501, thread: null, mine: true, group: false }; return { ...snap(), message: t('📌 Живой статус теперь у вас в личке с ботом.') }; }
    return new Error(t('Не найдено'));
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'ops',
    owner: true,
    title: t('Состояние и отладка'),
    hint: t('статус, лог, IP, браузер, капча'),
    badge: overview => overview.search && overview.search.captcha ? t('Ждёт капчу') : '',
    order: 10,
    load: P => P.request(`${root}/status`),
    render: (d, P) => [captchaCard(d, P), statusCard(d, P), `<div class="col">${speedCard(d, P)}${pauseCard(d, P)}</div>`, ipCard(d, P), browserCard(d, P), liveCard(d, P), restartCard(d, P), logCard(d, P), errorsCard(d, P), helpCard(d, P)].join(''),
    actions: {
      'ops-refresh': async (button, data, P) => fresh(data, await P.request(`${root}/status`)),
      'ops-pause': async (button, data, P) => {
        if (!await P.confirmBox(t('Поставить поиск на паузу? Новые объявления перестанут приходить всем.'))) return undefined;
        return setPaused(data, P, true);
      },
      'ops-resume': async (button, data, P) => {
        if (data.browser_until && !button.dataset.done && !await P.confirmBox(LOGIN_RESUME)) return undefined;
        return setPaused(data, P, false);
      },
      'ops-captcha-show': async (button, data, P) => showCaptcha(data, P),
      'ops-captcha-new': async (button, data, P) => {
        const result = await post(P, '/captcha/new', {}, 45000);
        P.toast(t('{0} Она придёт в чат и появится здесь.', result.message));
        await new Promise(resolve => setTimeout(resolve, 5000));
        return showCaptcha(data, P);
      },
      'ops-ip': async (button, data, P) => ({ ...data, ip: await P.request(`${root}/ip`, { timeout: 45000 }) }),
      'ops-rotate': async (button, data, P) => {
        if (!await P.confirmBox(t('Сменить IP? Выполнится перед следующей проверкой, итог придёт в чат.'))) return undefined;
        const result = await post(P, '/rotate');
        P.toast(result.started ? t('🔄 Меняю IP — итог придёт в чат') : t('Смена IP уже идёт — итог придёт в чат'));
        return undefined;
      },
      'ops-browser': async (button, data, P) => {
        if (!await P.confirmBox(t('Открыть браузер бота на 15 минут? Поиск встанет на паузу, пока вы входите в Авито.'))) return undefined;
        const next = await post(P, '/browser', {}, 75000);
        P.toast(t('Ссылка на браузер готова')); return fresh(data, next);
      },
      'ops-log': async (button, data, P) => ({ ...data, log: await P.request(`${root}/log?lines=${encodeURIComponent(button.dataset.lines)}`, { timeout: 30000 }) }),
      'ops-logfile': async (button, data, P) => { await post(P, '/logfile', {}, 120000); P.toast(t('Файл лога отправлен в чат')); return undefined; },
      'ops-errors': async (button, data, P) => ({ ...data, errors: await P.request(`${root}/errors?minutes=${encodeURIComponent(button.dataset.minutes)}`, { timeout: 30000 }) }),
      'ops-live-off': async (button, data, P) => {
        if (!await P.confirmBox(t('Выключить живой статус? Закреплённое сообщение перестанет обновляться.'))) return undefined;
        const next = await post(P, '/live/off'); P.toast(next.message); return fresh(data, next);
      },
      'ops-live-here': async (button, data, P) => {
        if (data.live && !await P.confirmBox(t('Перенести живой статус к вам в личку? В старом месте он перестанет обновляться.'))) return undefined;
        const next = await post(P, '/live/here', {}, 30000); P.toast(next.message); return fresh(data, next);
      },
      'ops-restart': async (button, data, P) => {
        if (!await P.confirmBox(t('Перезапустить бота? Поиск остановится примерно на 30 секунд.'))) return undefined;
        const result = await post(P, '/restart'); P.toast(result.message); return undefined;
      }
    },
    submit: {
      'ops-captcha-form': async (form, data, P) => {
        const text = form.querySelector('#ops-captcha-text').value.trim();
        if (!CAPTCHA_TEXT.test(text)) { P.toast(t('Введите символы с картинки: буквы и цифры')); return undefined; }
        const result = await post(P, '/captcha', { text }, 45000);
        P.toast(result.message); return { ...data, captcha: null };
      }
    },
    demo
  });
})();
