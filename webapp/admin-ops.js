(() => {
  const root = '/api/admin/ops';
  const LOG_SIZES = [30, 50, 100, 200];
  const ERROR_SPANS = [[15, '15 мин'], [60, '1 час'], [180, '3 часа'], [1440, 'сутки']];
  const CAPTCHA_TEXT = /^[0-9A-Za-zА-Яа-яЁё]{1,20}$/;
  const LOGIN_RESUME = 'Сейчас идёт вход в Авито через браузер бота. Запустить поиск? Вход может прерваться.';
  const post = (P, path, body = {}, timeout) => P.request(`${root}${path}`, { method: 'POST', body: JSON.stringify(body), timeout });
  const picture = value => typeof value === 'string' && /^data:image\/(?:png|jpeg);base64,[A-Za-z0-9+/]+=*$/.test(value) ? value : '';
  const shot = (P, value, alt, width = '100%') => picture(value) ? `<img class="admin-shot" src="${P.e(value)}" alt="${P.e(alt)}" style="display:block;width:100%;max-width:${width};height:auto;margin-top:12px;border-radius:12px;border:1px solid var(--line)">` : '';
  const clock = value => value ? new Date(value).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }) : '';
  const head = (P, title, side = '') => `<div class="row market-card-head"><h2>${P.e(title)}</h2>${side}</div>`;
  const note = (P, text, top = 8) => `<div class="tiny" style="margin-top:${top}px">${P.e(text)}</div>`;
  const pre = (P, lines) => lines && lines.length ? `<div class="tg-text"><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${P.e(P.neutral(lines.join('\n')))}</pre></div>` : note(P, 'Пусто', 0);
  const link = (P, url) => /^https?:\/\//i.test(url) ? `<a href="${P.e(url)}" target="_blank" rel="noopener noreferrer">${P.e(url)}</a>` : P.e(url);
  const segmented = (P, action, name, options, current) => `<div class="segmented" style="margin-bottom:12px">${options.map(([value, title]) => `<button type="button" data-action="${action}" data-${name}="${P.e(value)}" class="${value === current ? 'selected' : ''}">${P.e(title)}</button>`).join('')}</div>`;
  const HEALTH = { ok: 'Работает', paused: 'На паузе', captcha: 'Ждёт капчу', browser: 'Вход через браузер', blocked: 'Пауза после блока', held: 'Тест владельца', late: 'Нет проверок' };
  const stateTitle = d => (d.health && HEALTH[d.health.key]) || (d.captcha_wait ? 'Ждёт капчу' : d.browser_until ? 'Вход через браузер' : d.paused ? 'На паузе' : 'Работает');
  const pad = n => String(n).padStart(2, '0');
  const dayTime = value => { const d = new Date(value); return Number.isNaN(d.getTime()) ? '' : `${pad(d.getDate())}.${pad(d.getMonth() + 1)} ${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const fresh = (data, next) => ({ ...data, ...next, browser: next.browser || (next.browser_until ? data.browser : null), captcha: next.captcha_wait ? data.captcha : null });

  function statusCard(d, P) {
    return `<section class="card"><div class="row" style="align-items:flex-start"><div style="min-width:0;flex:1">${P.tgHtml(d.status)}</div><span class="pill">${P.e(stateTitle(d))}</span></div><div class="actions">${P.actionButton('Обновить', 'ops-refresh', '', 'button secondary')}</div>${note(P, `Обновлено в ${clock(d.at)}`)}</section>`;
  }
  function speedCard(d, P) {
    return `<section class="card">${P.tgHtml(d.speed)}</section>`;
  }
  function captchaCard(d, P) {
    if (!d.captcha_wait) return '';
    const c = d.captcha;
    let body = `<div class="tiny">Авито просит капчу, поиск ждёт. Картинка и ссылка уже в личке с ботом — можно решить и здесь.</div><div class="actions">${P.actionButton('Показать капчу', 'ops-captcha-show', '', 'button block')}</div>`;
    if (c && c.kind === 'text') {
      body = `<div class="tiny">Введите символы с картинки. Итог придёт в чат.</div>${shot(P, c.image, 'Капча', '360px')}<form id="ops-captcha-form" class="inline-controls" style="margin-top:12px"><input class="input" id="ops-captcha-text" maxlength="20" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="Символы с картинки" aria-label="Символы с картинки"><button type="submit" class="button small">Ввести</button></form><div class="actions">${P.actionButton('Другая картинка', 'ops-captcha-new', '', 'button secondary')}${P.actionButton('Обновить', 'ops-captcha-show', '', 'button secondary')}</div>`;
    } else if (c) {
      const go = (c.links || []).length ? `<div class="tg-text actions"><a class="button block" href="${P.e(c.links[0])}" target="_blank" rel="noopener noreferrer">🧩 Решить капчу</a></div>` : '';
      body = `<div class="tiny">Нажмите «Решить капчу» — откроется браузер бота: нажимайте и тяните прямо по картинке, как на сайте.</div>${go}${shot(P, c.image, 'Страница Авито')}<div class="actions">${P.actionButton('Обновить', 'ops-captcha-show', '', 'button secondary')}</div>`;
    }
    return `<section class="card wide">${head(P, 'Капча', '<span class="pill">ждёт ответа</span>')}${body}</section>`;
  }
  function pauseCard(d, P) {
    const options = [...(d.announce || []).map(item => [item.minutes, item.title]), [0, 'Без срока'], ...(d.paused ? [] : [[-1, 'Не сообщать']])];
    const buttons = `<div class="grant-row">${options.map(([minutes, title]) => P.actionButton(title, 'ops-pause', `data-minutes="${P.e(minutes)}"`, 'button secondary small')).join('')}</div>`;
    const everyone = d.owner ? `<div class="row field"><span class="muted">Всем пользователям</span><label class="switch"><input type="checkbox" id="ops-everyone" ${d.everyone ? 'checked' : ''} aria-label="Всем пользователям"><span></span></label></div>` : '';
    const now = d.browser_until ? `Поиск на паузе: вход в Авито через браузер до ${clock(d.browser_until)}.` : d.paused ? (d.maintenance ? (d.maintenance_all ? 'Поиск на паузе, админы и все пользователи знают о работах.' : 'Поиск на паузе, админы знают о работах.') : 'Поиск на паузе, о работах не сообщали.') : 'Поиск работает.';
    const ask = d.paused ? 'Сообщить о работах, примерно:' : 'Поставить на паузу и сообщить админам о работах, примерно:';
    const resume = d.paused ? `<div class="actions">${P.actionButton('Запустить поиск', 'ops-resume', '', 'button block')}</div>${d.maintenance ? note(P, d.maintenance_all ? 'Админы и все пользователи получат «работы завершены»' : 'Админы получат «работы завершены»') : ''}` : '';
    return `<section class="card">${head(P, 'Пауза и работы', `<span class="pill">${d.browser_until ? 'вход в Авито' : d.paused ? 'на паузе' : 'работает'}</span>`)}<div class="tiny" style="margin-bottom:12px">${P.e(now)} ${P.e(ask)}</div>${everyone}${buttons}${resume}</section>`;
  }
  function ipCard(d, P) {
    const ip = d.ip;
    const lanes = ip && Array.isArray(ip.lanes) && ip.lanes.length > 1 ? ip.lanes : ip ? [ip] : [];
    const word = account => account === true ? 'есть' : account === false ? 'нет' : 'не определён';
    const pairs = lanes.flatMap(lane => { const p = lanes.length > 1 ? `Линия ${lane.n}: ` : ''; return [[`${p}Авито видит`, lane.ip], [p ? `${p}прокси` : 'Прокси', lane.proxy], [p ? `${p}вход в аккаунт` : 'Вход в аккаунт Авито', word(lane.account)]]; });
    const rows = ip ? `<div class="detail-list">${pairs.map(([title, value]) => `<div class="row detail-row"><span>${P.e(title)}</span><strong>${P.e(value)}</strong></div>`).join('')}</div>` : note(P, 'Какой IP видит Авито и есть ли вход в аккаунт.', 0);
    const rotate = d.owner ? P.actionButton('Сменить IP', 'ops-rotate', '', 'button secondary') : '';
    return `<section class="card">${head(P, 'IP и вход в Авито')}${rows}<div class="actions">${P.actionButton('Проверить IP', 'ops-ip', '', 'button secondary')}${rotate}</div>${d.owner ? note(P, 'Смена IP выполнится перед следующей проверкой, итог придёт в чат') : ''}</section>`;
  }
  function browserCard(d, P) {
    if (!d.owner) return '';
    const b = d.browser_until && d.browser;
    const urls = b && Array.isArray(b.urls) ? b.urls : [];
    const opened = b ? `<div class="tg-text" style="margin-top:12px">${urls.map(url => link(P, url)).join('<br>')}</div>${b.hint ? P.tgHtml(b.hint) : ''}${note(P, `Ссылка открывается на одном устройстве и действует до ${clock(d.browser_until)}. Войдите в Авито или решите капчу, потом нажмите кнопку ниже.`)}`
      : d.browser_until ? note(P, `Поиск на паузе для входа через браузер до ${clock(d.browser_until)}.`) : '';
    const done = d.browser_until ? `<div class="actions">${P.actionButton('Я вошёл — запустить поиск', 'ops-resume', 'data-done="1"', 'button block')}</div>` : '';
    const enter = d.remote ? P.actionButton('Войти в Авито', 'ops-browser', '', 'button secondary') : '';
    return `<section class="card">${head(P, 'Браузер бота')}${enter ? `<div class="actions" style="margin-top:0">${enter}</div>` : ''}${d.remote ? '' : note(P, 'Страница браузера выключена: REMOTE_ENABLED=false или занят REMOTE_PORT.')}${opened}${done}</section>`;
  }
  function logCard(d, P) {
    const l = d.log;
    return `<section class="card wide">${head(P, 'Лог', '<span class="pill">строк</span>')}${segmented(P, 'ops-log', 'lines', LOG_SIZES.map(n => [n, String(n)]), l ? l.count : null)}${l ? pre(P, l.lines) : note(P, 'Выберите, сколько последних строк показать.', 0)}${d.finance ? `<div class="actions">${P.actionButton('Файл лога в чат', 'ops-logfile', '', 'button secondary block')}</div>` : ''}</section>`;
  }
  function errorsCard(d, P) {
    const r = d.errors;
    const span = r ? (ERROR_SPANS.find(([minutes]) => minutes === r.minutes) || [r.minutes, `${r.minutes} мин`])[1] : '';
    const kinds = r && r.kinds.length ? `<div class="detail-list" style="margin-top:12px">${r.kinds.map(item => `<div class="row detail-row"><span style="min-width:0;overflow-wrap:anywhere">${P.e(P.neutral(item.text))}</span><strong>${P.e(item.count)}×</strong></div>`).join('')}</div>` : '';
    const body = r ? `<div class="market-number">${P.e(P.number(r.count))}</div>${note(P, `предупреждений и ошибок за ${span}`, 2)}${r.partial && dayTime(r.from) ? note(P, `В логе есть записи только с ${dayTime(r.from)}`, 2) : ''}${kinds}${r.lines.length ? `<span class="section-label">Последние</span>${pre(P, r.lines)}` : ''}` : note(P, 'Предупреждения и ошибки из лога: сколько, какие чаще, последние строки.', 0);
    return `<section class="card wide">${head(P, 'Ошибки')}${segmented(P, 'ops-errors', 'minutes', ERROR_SPANS, r ? r.minutes : null)}${body}</section>`;
  }
  function liveCard(d, P) {
    const live = d.live;
    const where = !live ? 'Выключен' : live.mine ? 'У вас в личке с ботом' : live.group ? `В группе ${live.chat}${live.thread ? `, тема ${live.thread}` : ''}` : `В личке админа ${live.chat}`;
    const buttons = [live ? P.actionButton('Выключить', 'ops-live-off', '', 'button secondary') : '', live && live.mine ? '' : P.actionButton('Включить у меня', 'ops-live-here', '', 'button secondary')].join('');
    return `<section class="card">${head(P, 'Живой статус', `<span class="pill">${live ? 'включён' : 'выключен'}</span>`)}<div class="detail-list"><div class="row detail-row"><span>Где</span><strong>${P.e(where)}</strong></div></div><div class="actions">${buttons}</div>${note(P, 'Закреплённое сообщение со статусом и скоростью, обновляется само. Выключить можно здесь же.')}</section>`;
  }
  function restartCard(d, P) {
    if (!d.owner) return '';
    return `<section class="card">${head(P, 'Перезапуск')}<div class="tiny">Поиск остановится примерно на 30 секунд, потом бот вернётся сам.</div><div class="actions">${P.actionButton('Перезапустить бота', 'ops-restart', '', 'button secondary block')}</div></section>`;
  }
  function helpCard(d, P) {
    return `<section class="card wide">${head(P, 'Команды в чате')}<div class="detail-list" style="margin-bottom:12px"><div class="row detail-row"><span>Ваш ID</span><strong>${P.e(d.uid)}</strong></div></div>${P.tgHtml(d.debug)}</section>`;
  }

  async function showCaptcha(data, P) {
    const c = await P.request(`${root}/captcha`, { timeout: 75000 });
    if (!c.waiting) { P.toast('Капчу уже решили'); return { ...data, captcha_wait: false, captcha: null }; }
    return { ...data, captcha_wait: true, captcha: c };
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
  function demoHealth(s) {
    if (s.browserUntil && s.browserUntil > Date.now()) return ['browser', `🖥 Вход через браузер до ${clock(new Date(s.browserUntil).toISOString())}`];
    if (s.paused) return ['paused', '⏸ На паузе'];
    if (s.captcha) return ['captcha', '🧩 Ждёт капчу — картинка у админов в личке, решить можно в приложении: Админ → Состояние'];
    return ['ok', '🟢 Мониторинг работает'];
  }
  function demoStatus(s) {
    const now = new Date();
    const time = now.toLocaleTimeString('ru-RU');
    return [`<b>📊 Статус</b>`, demoHealth(s)[1], `🕒 Последняя проверка: ${time} (4 с назад)`, '🏙 Краснодар: 4 с назад · Москва: нет поисков', '⏱ Ритм: проверка раз в ~6 с',
      '⛔ Блокировок: 2 (последняя: 05.11 09:14)', '⚠️ Ошибка: нет', '🎯 Постов: за час 3, за сутки 41', '👥 Пользователей: 128, с подпиской 37',
      '📣 Каналов для находок: 1 (/channels)', '🌐 Соединение: socks5://***@mobile-proxy:1080', '💰 Рынок: 312 оценок, обновлено сегодня',
      '👤 Аккаунт Авито: вход есть', '📱 Моделей: 18 · 🤖 ИИ: deepseek (сбоев: 0)'].join('\n');
  }
  function demoOwner() {
    const P = window.ParserApp;
    return !!(P && P.state.me && P.state.me.owner);
  }
  function demoFinance() {
    const P = window.ParserApp;
    return !!(P && P.state.me && P.state.me.finance);
  }
  function demoSnapshot(s) {
    const [key, title] = demoHealth(s);
    return {
      status: demoStatus(s), health: { key, title },
      speed: '<b>⚡ За последний час</b>\n🔍 Проверок: 588 (раз в ~6.1 с), полной загрузкой страницы: 12\n⛔ Блоков: 1 · 🔄 смен IP по запросу: 0\n🎯 Постов: 3 · 🗑 снято после проверки: 1 · ⌛ пропущено поздних (> 30 мин): 0\n⏱ Свежесть (опубликовано → бот увидел): медиана 41 с, лучшая 9 с (по 7 новым)\n<b>Последние посты</b>\n• 14:02 iPhone 13 Pro 128 ГБ — 38 500 ₽ <a href="https://www.avito.ru/">↗</a>\n• 13:37 iPhone 12 64 ГБ — 19 900 ₽',
      paused: s.paused, maintenance: s.maintenance, maintenance_all: !!(s.maintenance && s.maintenanceAll), browser_until: s.browserUntil && s.browserUntil > Date.now() ? new Date(s.browserUntil).toISOString() : null,
      captcha_wait: s.captcha, remote: true, live: s.live, uid: 99, at: new Date().toISOString(), owner: demoOwner(), finance: demoFinance(),
      announce: [{ minutes: 15, title: '15 мин' }, { minutes: 30, title: '30 мин' }, { minutes: 60, title: '1 час' }, { minutes: 120, title: '2 часа' }],
      debug: [['<b>🛠 Отладка и управление</b>'], ['/status_here — живой статус в этом чате/теме, /status_off — выключить'], ['/speed — проверки, блоки, посты, свежесть за час'],
        ['/log 50 — последние строки лога · /errors 60 — ошибки за N минут'], ['/logfile — файл лога', 'finance'], ['/ip — какой IP видит Авито'],
        ['/rotate — сменить IP · /screen — скриншот браузера бота · /browser — войти в Авито', true], ['/restart — перезапустить бота', true],
        ['/myid — узнать свой ID (работает у всех)']].filter(([, only]) => !only || (only === 'finance' ? demoFinance() : demoOwner())).map(([line]) => line).join('\n')
    };
  }
  const demoLines = ['14:02:11 Пост: iPhone 13 Pro 128 ГБ — 38 500 ₽', '14:01:57 Проверка: 50 объявлений, новых 1', '14:01:20 Авито ответил 429, пауза 30 с', '14:00:43 Проверка: 50 объявлений, новых 0', '13:59:02 Калькулятор Авито: таймаут', '13:58:40 Смена IP мобильного прокси: HTTP 200'];
  function demo(path, method, body, store) {
    const [route, query] = path.slice(root.length).split('?');
    const params = new URLSearchParams(query || '');
    if (route === '/logfile' && !demoFinance()) return new Error('Только для главного владельца');
    if (!demoOwner() && ['/logfile', '/rotate', '/restart', '/browser', '/captcha', '/captcha/new'].includes(route)) return new Error('Только для владельцев из .env');
    if (!store.ready) Object.assign(store, { ready: true, paused: false, maintenance: false, browserUntil: 0, captcha: true, live: { chat: -1001234567890, message: 77, thread: 12, mine: false, group: true } });
    const snap = () => demoSnapshot(store);
    if (route === '/status') return snap();
    if (route === '/log') { const n = Number(params.get('lines')) || 30; if (n < 1 || n > 200) return new Error('Строк: от 1 до 200'); return { count: n, lines: Array.from({ length: Math.min(n, 18) }, (_, i) => demoLines[i % demoLines.length]) }; }
    if (route === '/errors') { const minutes = Number(params.get('minutes')) || 60; return { minutes, count: minutes >= 180 ? 14 : 3, kinds: [{ text: 'Авито ответил #, пауза # с', count: 2 }, { text: 'Калькулятор Авито: таймаут', count: 1 }], lines: [demoLines[2], demoLines[4]], from: new Date(Date.now() - 9 * 3600000).toISOString(), partial: minutes > 540 }; }
    if (route === '/logfile') return { ok: true };
    if (route === '/ip') return { ip: 'RU PJSC MegaFon 203.0.113.7', proxy: 'socks5://***@mobile-proxy:1080', account: true };
    if (route === '/rotate') return { started: true };
    if (route === '/restart') return { message: '♻️ Перезапускаю бота — вернусь через ~30 с.' };
    if (route === '/pause') {
      const minutes = body.minutes; const everyone = body.everyone === undefined ? false : body.everyone;
      if (![15, 30, 60, 120, 0, -1].includes(minutes)) return new Error('Выберите, сколько примерно займут работы');
      if (typeof everyone !== 'boolean') return new Error('«Всем пользователям»: да или нет');
      if (everyone && !demoOwner()) return new Error('Рассылать всем пользователям могут только владельцы');
      Object.assign(store, { paused: true, browserUntil: 0 });
      if (minutes >= 0) Object.assign(store, { maintenance: true, maintenanceAll: everyone });
      return { ...snap(), message: minutes < 0 ? '🔕 Пауза без объявления.' : `📢 Сообщил о технических работах: админам 2.${everyone ? '\n📢 Рассылка всем пользователям запущена: 125 человек.' : ''} При запуске сообщу о возобновлении.` };
    }
    if (route === '/resume') {
      const announced = store.maintenance; const everyone = announced && store.maintenanceAll;
      Object.assign(store, { paused: false, maintenance: false, maintenanceAll: false, browserUntil: 0 });
      return { ...snap(), message: `▶️ Мониторинг запущен.${announced ? ' 📢 Сообщил о возобновлении работы: админам 2.' : ''}${everyone ? '\n📢 Рассылка всем пользователям запущена: 125 человек.' : ''}` };
    }
    if (route === '/browser') {
      Object.assign(store, { paused: true, browserUntil: Date.now() + 15 * 60000 });
      return { ...snap(), browser: { urls: ['https://bot.example.ru/c/demo-link'], hint: '' } };
    }
    if (route === '/captcha' && method === 'GET') return store.captcha ? { waiting: true, kind: 'text', image: demoShot('x7k2m9') } : { waiting: false };
    if (route === '/captcha') {
      if (!store.captcha) return new Error('Капчу сейчас не ждём — её уже решили или время вышло');
      if (!CAPTCHA_TEXT.test(String(body.text || '').trim())) return new Error('Введите символы с картинки: буквы и цифры');
      store.captcha = false;
      return { message: '⏳ Ввожу символы на Авито… Итог придёт в чат.' };
    }
    if (route === '/captcha/new') return store.captcha ? { message: 'Запрашиваю другую картинку…' } : new Error('Капчу сейчас не ждём — её уже решили или время вышло');
    if (route === '/live/off') { store.live = null; return { ...snap(), message: '⏹ Живой статус больше не обновляется.' }; }
    if (route === '/live/here') { store.live = { chat: 99, message: 501, thread: null, mine: true, group: false }; return { ...snap(), message: '📌 Живой статус теперь у вас в личке с ботом.' }; }
    return new Error('Не найдено');
  }

  (window.ParserAdminSections = window.ParserAdminSections || []).push({
    key: 'ops',
    owner: true,
    title: 'Состояние и отладка',
    hint: owner => owner ? 'статус, лог, IP, браузер, капча' : 'статус, лог, ошибки, пауза',
    badge: overview => overview.search && overview.search.captcha ? 'Ждёт капчу' : '',
    order: 10,
    load: P => P.request(`${root}/status`),
    render: (d, P) => [captchaCard(d, P), statusCard(d, P), `<div class="col">${speedCard(d, P)}${pauseCard(d, P)}</div>`, ipCard(d, P), browserCard(d, P), liveCard(d, P), restartCard(d, P), logCard(d, P), errorsCard(d, P), helpCard(d, P)].join(''),
    actions: {
      'ops-refresh': async (button, data, P) => fresh(data, await P.request(`${root}/status`)),
      'ops-pause': async (button, data, P) => {
        const minutes = Number(button.dataset.minutes); const title = button.textContent.trim(); const everyone = !!(data.owner && data.everyone && minutes >= 0);
        const question = minutes < 0 ? 'Поставить поиск на паузу без объявления? Новые объявления перестанут приходить всем.'
          : `${data.paused ? 'Сообщить' : 'Поставить поиск на паузу и сообщить'} ${everyone ? 'админам и всем пользователям' : 'админам'} о технических работах${minutes ? ` (примерно ${title})` : ' без срока'}?`;
        if (!await P.confirmBox(question)) return undefined;
        const next = await post(P, '/pause', { minutes, everyone }, 60000);
        P.toast(next.message); return fresh({ ...data, everyone: false }, next);
      },
      'ops-resume': async (button, data, P) => {
        if (data.browser_until && !button.dataset.done && !await P.confirmBox(LOGIN_RESUME)) return undefined;
        const next = await post(P, '/resume', {}, 60000);
        P.toast(next.message); return fresh(data, next);
      },
      'ops-captcha-show': async (button, data, P) => showCaptcha(data, P),
      'ops-captcha-new': async (button, data, P) => {
        const result = await post(P, '/captcha/new', {}, 45000);
        P.toast(`${result.message} Она придёт в чат и появится здесь.`);
        await new Promise(resolve => setTimeout(resolve, 5000));
        return showCaptcha(data, P);
      },
      'ops-ip': async (button, data, P) => ({ ...data, ip: await P.request(`${root}/ip`, { timeout: 45000 }) }),
      'ops-rotate': async (button, data, P) => {
        if (!await P.confirmBox('Сменить IP? Выполнится перед следующей проверкой, итог придёт в чат.')) return undefined;
        const result = await post(P, '/rotate');
        P.toast(result.started ? '🔄 Меняю IP — итог придёт в чат' : 'Смена IP уже идёт — итог придёт в чат');
        return undefined;
      },
      'ops-browser': async (button, data, P) => {
        if (!await P.confirmBox('Открыть браузер бота на 15 минут? Поиск встанет на паузу, пока вы входите в Авито.')) return undefined;
        const next = await post(P, '/browser', {}, 75000);
        P.toast('Ссылка на браузер готова'); return fresh(data, next);
      },
      'ops-log': async (button, data, P) => ({ ...data, log: await P.request(`${root}/log?lines=${encodeURIComponent(button.dataset.lines)}`, { timeout: 30000 }) }),
      'ops-logfile': async (button, data, P) => { await post(P, '/logfile', {}, 120000); P.toast('Файл лога отправлен в чат'); return undefined; },
      'ops-errors': async (button, data, P) => ({ ...data, errors: await P.request(`${root}/errors?minutes=${encodeURIComponent(button.dataset.minutes)}`, { timeout: 30000 }) }),
      'ops-live-off': async (button, data, P) => {
        if (!await P.confirmBox('Выключить живой статус? Закреплённое сообщение перестанет обновляться.')) return undefined;
        const next = await post(P, '/live/off'); P.toast(next.message); return fresh(data, next);
      },
      'ops-live-here': async (button, data, P) => {
        if (data.live && !await P.confirmBox('Перенести живой статус к вам в личку? В старом месте он перестанет обновляться.')) return undefined;
        const next = await post(P, '/live/here', {}, 30000); P.toast(next.message); return fresh(data, next);
      },
      'ops-restart': async (button, data, P) => {
        if (!await P.confirmBox('Перезапустить бота? Поиск остановится примерно на 30 секунд.')) return undefined;
        const result = await post(P, '/restart'); P.toast(result.message); return undefined;
      }
    },
    change: {
      'ops-everyone': async (input, data) => ({ ...data, everyone: input.checked })
    },
    submit: {
      'ops-captcha-form': async (form, data, P) => {
        const text = form.querySelector('#ops-captcha-text').value.trim();
        if (!CAPTCHA_TEXT.test(text)) { P.toast('Введите символы с картинки: буквы и цифры'); return undefined; }
        const result = await post(P, '/captcha', { text }, 45000);
        P.toast(result.message); return { ...data, captcha: null };
      }
    },
    demo
  });
})();
