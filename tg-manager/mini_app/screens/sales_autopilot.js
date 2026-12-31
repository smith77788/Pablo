// «Сделки на автопилоте» (services/sales_autopilot.py): одно место для
// договорённостей, тайной цены, профиля клиента, репутации и адреса
// представителя — вместо четырёх разных мест. Все тексты экрана фиксированы,
// из данных — только числа, строки состояния сервера и ссылки адресов.
async function openAutopilot() {
  // Вкладка модуля «CRM» (SCREEN_MODULES.crm): всё — в мини-аппе, рядом с клиентами.
  if (!document.getElementById('s-autopilot')) {
    const el = document.createElement('div');
    el.className = 'screen';
    el.id = 's-autopilot';
    el.innerHTML = '<div class="hdr"><button class="back" onclick="back()" aria-label="Назад">←</button>' +
      '<div class="hdr-title">👤 CRM</div>' +
      '<button class="icon-btn" aria-label="Обновить" onclick="openAutopilot()">🔄</button></div>' +
      '<div class="filter-chips mod-tabs" data-module="crm" data-tab="autopilot" role="tablist" aria-label="Вкладки модуля «CRM»"></div>' +
      '<div class="sb"><div id="s-autopilot-body"></div></div>';
    document.body.appendChild(el);
    if (typeof _renderModuleTabs === 'function') _renderModuleTabs();
  }
  if (STACK[STACK.length - 1] !== 's-autopilot') push('s-autopilot');
  try { crmAct('look', 's-autopilot'); } catch (e) { /* облик CRM — украшение, экран работает и без него */ }
  const body = document.getElementById('s-autopilot-body');
  if (!body) return;
  const proof = _editorProof();
  const read = {};
  body._apRead = read;
  const current = () => !!TK && proof === _editorProof() && body._apRead === read &&
    body === document.getElementById('s-autopilot-body');
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const data = await api('/api/miniapp/sales/autopilot');
    if (current()) _autopilotRender(data);
  } catch (e) {
    if (current()) body.innerHTML = empty('⚠️', 'Не удалось загрузить', 'Проверьте связь.', {label: 'Повторить', fn: 'openAutopilot()'});
  }
}

// Группы ленты «Сегодня», которые владелец скрыл (⚙️) — запоминаются на устройстве.
function _apHidden() { return (loadFormPrefs('crm_today').hidden || []); }

function _autopilotRender(d) {
  const body = document.getElementById('s-autopilot-body');
  if (!body) return;
  // Код экрана целиком уходит в ленивый кусок: константы — внутри функции,
  // последние данные — на window (для перерисовки после ⚙️).
  window._apData = d;
  const _AP_ICO = {ours_late: ['🔴', 'var(--bg-red-16)'], ours_today: ['📅', 'var(--bg-blue-16)'],
    pact_fix: ['✋', 'var(--bg-yellow-16)'], pact_wait: ['⏳', 'var(--bg-purple-16)'],
    theirs_late: ['💸', 'var(--bg-red-16)']};
  const _AP_SW_ICO = {pacts: '🤝', blind: '🤫', sealed: '🔏', group: '👥', wallet: '💰', agents: '🤖', profile: '👤'};
  const hidden = _apHidden();
  const today = (d.today || []).filter(g => !hidden.includes(g.key));
  const row = (ico, bg, name, val, right, onclick) =>
    `<div class="row"${onclick ? ` role="button" tabindex="0" onclick="${onclick}"` : ''}>` +
    `<div class="row-ico" style="background:${bg}">${ico}</div>` +
    `<div class="row-body"><div class="row-name">${name}</div>${val ? `<div class="row-val">${val}</div>` : ''}</div>` +
    (right ? `<div class="row-right">${right}</div>` : '') + '</div>';

  // Экран собран из блоков: владелец сам решает, какие видеть и в каком порядке
  // («Настроить экран» внизу, хранится на устройстве).
  const parts = {};
  // Цифры: подтверждённые договорённости и «держит слово».
  let h = '<div style="padding:0 16px 4px">' + UI.stats([
    {ico: '🤝', label: 'Подтвердили клиенты', value: Number(d.agreed || 0), sub: 'договорённостей'},
    {ico: '⭐', label: 'Держит слово', value: d.word_shown ? `${Number(d.word_kept)} из ${Number(d.word_closed)}` : null,
     sub: d.word_shown ? 'вовремя' : 'после 5 закрытых'},
  ]) + '</div>';
  parts.stats = h;

  // Что сделать сейчас.
  h = `<div class="sec" style="justify-content:space-between">☀️ Что сделать сейчас` +
    `<span class="icon-tap" role="button" tabindex="0" onclick="apTodayCfg()" aria-label="Настроить ленту">⚙️</span></div>` +
    '<div id="apTodayCfg" style="display:none"></div>';
  if (today.length) {
    h += today.map(g => {
      const [ico, bg] = _AP_ICO[g.key] || ['•', 'var(--bg-blue-16)'];
      return `<div class="sec" style="padding-top:6px">${esc(g.label)} · ${Number(g.n)}</div><div class="lst ap-today" style="margin:0 16px 6px">` +
        g.items.map(i => row(ico, bg, esc(i.name), esc(i.what), '›', `openCrmClient('${escJs(i.contact_id)}')`)).join('') +
        (g.n > g.items.length ? `<div class="row"><div class="row-val">и ещё ${Number(g.n) - g.items.length}</div></div>` : '') + '</div>';
    }).join('');
  } else {
    h += '<div style="padding:0 16px 6px">' + UI.ok('Срочного нет: обещания в срок, договорённости подтверждены') + '</div>';
  }
  parts.today = h;

  // Автопилот: переключатели.
  h = '<div class="sec">🤖 Бот делает сам</div>';
  if (!d.has_persona) {
    h += `<div style="padding:0 16px 6px"><button type="button" class="btn btn-p" style="width:100%" onclick="openSalesManager()">Создать бота-продавца</button></div>`;
  }
  h += '<div class="lst" style="margin:0 16px 6px">' + (d.switches || []).map(s => row(
    _AP_SW_ICO[s.key] || '•', 'var(--bg-blue-16)', esc(s.title),
    esc(s.hint) + (s.link ? `<div style="margin-top:2px;word-break:break-all">Адрес для помощников: ${esc(s.link)}</div>` : '') + (s.stat ? `<div style="margin-top:2px">${esc(s.stat)}</div>` : '') + (s.on ? (s.fields || []).map(f => `<label style="display:flex;gap:8px;align-items:center;margin-top:6px"><span style="flex:1">${esc(f.label)}</span>` +
      `<input class="inp" type="number" style="width:72px" min="${Number(f.min)}" max="${Number(f.max)}" value="${Number(f.value)}" onchange="apField('${escJs(f.k)}',this)"></label>`).join('') : '') +
      (s.note ? `<div style="color:var(--orange,#c80);margin-top:2px">${esc(s.note)}</div>` : ''),
    `<button type="button" class="toggle ${s.on ? 'on' : 'off'}" role="switch" aria-checked="${!!s.on}" aria-label="${esc(s.title)}"` +
    `${d.has_persona ? '' : ' disabled'} onclick="apSet('${escJs(s.key)}',this)"></button>`)).join('') + '</div>';
  // Администратору платформы — общие рубильники: без них функции выше не пишут
  // клиентам ни у кого. Раньше включались только на сервере.
  if ((d.platform || []).length) {
    h += '<div class="sec" style="padding-top:6px">🛡 Для всей платформы</div><div class="lst" style="margin:0 16px 6px">' +
      d.platform.map(p => row('🛡', 'var(--bg-yellow-16)', esc(p.title), esc(p.hint),
        `<button type="button" class="toggle ${p.on ? 'on' : 'off'}" role="switch" aria-checked="${!!p.on}" aria-label="${esc(p.title)}" ` +
        `onclick="apPlatform('${escJs(p.key)}',this)"></button>`)).join('') + '</div>';
  }
  parts.auto = h;

  // Адрес представителя.
  h = '<div class="sec">🔗 Адрес представителя</div>';
  const addrs = d.addresses || [];
  if (addrs.length) {
    h += '<div class="lst" style="margin:0 16px 6px">' + addrs.map(a => row('🔗', 'var(--bg-green-16)',
      `${esc(a.name)} <span class="row-val" style="display:inline">· ${esc(a.status_label || '')}</span>`,
      esc(a.link || 'Ссылка появится, когда будет готов бот-хозяин'),
      (a.link ? `<button type="button" class="btn btn-s" onclick="copyToClipboard('${escJs(a.link)}','Ссылка скопирована')">Копировать</button>` : '') +
      (a.status === 'active' || a.status === 'paused'
        ? `<button type="button" class="toggle ${a.status === 'active' ? 'on' : 'off'}" role="switch" aria-checked="${a.status === 'active'}" aria-label="Адрес работает" onclick="apPause(${Number(a.id)},${a.status === 'active'})"></button>` : ''))).join('') + '</div>' +
      `<div style="padding:0 16px 10px"><span class="ui-link" role="button" tabindex="0" onclick="apAgentForm()">+ Ещё адрес</span></div>` +
      `<div id="apAgentForm" style="display:none">${_apAgentForm(d)}</div>`;
  } else {
    h += '<div class="hint" style="padding:0 16px 6px">Ссылка, где за вас отвечает ИИ по вашим правилам и зовёт вас на решения.</div>' +
      `<div id="apAgentForm">${_apAgentForm(d)}</div>`;
  }
  parts.addr = h;
  parts.chat = _apChat(d);

  const order = _apOrder(Object.keys(parts));
  const off = loadFormPrefs('crm_screen').off || [];
  const shown = order.filter(k => !off.includes(k));
  body.innerHTML = (shown.length ? shown.map(k => parts[k]).join('')
    : '<div style="padding:12px">' + UI.ok('Все блоки скрыты — верните нужные ниже') + '</div>') +
    '<div id="apAgentDeals"></div>' +
    '<div style="padding:4px 12px 14px;text-align:center"><span class="ui-link" role="button" tabindex="0" onclick="apScreenCfg()">⚙️ Настроить экран</span></div>' +
    '<div id="apScreenCfg" style="display:none"></div>';
  loadAgentDeals(Number(window._AD_DAYS) || 30);
}

// ── Витрина для ИИ-помощников: отчёт ───────────────────────────────────────
// Точка включала посредника и не узнавала о нём ничего: обращения агентов
// ложились в базу, а экран не показывал ни одного числа — ни сколько агентов
// приходило, ни сколько сделок сошлось, ни сколько людей дошло до бота.
// GET /api/miniapp/sales/agent-deals
async function loadAgentDeals(days) {
  const box = document.getElementById('apAgentDeals'); if (!box) return;
  days = Number.isSafeInteger(days) && days > 0 && days <= 365 ? days : 30;
  window._AD_DAYS = days;
  box.innerHTML = _spinnerHtml;
  let d;
  try {
    d = await api('/api/miniapp/sales/agent-deals?days=' + days);
    if (d?.ok !== true || !Number.isSafeInteger(d.asks))
      throw new Error('Отчёт по сделкам с агентами не загрузился');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Отчёт по сделкам с агентами не загрузился'),
                            retryCall('loadAgentDeals', days));
    return;
  }
  let h = '<div class="sec">🤖 Сделки с ИИ-помощниками · ' + num(d.days) + ' дн.</div>'
    + UI.segmented([{value: '7', label: '7 дней'}, {value: '30', label: '30 дней'},
                    {value: '90', label: '90 дней'}], String(d.days), 'adDays');
  if (!d.asks) {
    h += '<div class="lst-more-note">За это окно помощники клиентов не приходили. '
      + 'Это не «витрина не работает»: пока включён переключатель 🤖, адрес '
      + 'представителя открыт, а обращений просто не было.</div>';
    box.innerHTML = h; return;
  }
  h += '<div class="lst" style="margin:0 16px 6px"><div class="row"><div class="row-ico" '
    + 'style="background:var(--bg-blue-16)">🤖</div><div class="row-body">'
    + '<div class="row-name">' + esc(d.words || '') + '</div>'
    + (d.by_status || []).map(s => '<div class="row-val">' + esc(s.status_ru)
        + ' · ' + num(s.count) + '</div>').join('')
    + (d.confirmed_money || []).map(m => '<div class="row-val">Подтверждено на '
        + esc(m.sealed) + ' (по прайсу ' + esc(m.list) + ')</div>').join('')
    + '</div></div></div>';
  h += '<div class="lst-more-note">' + esc(d.note || '') + '</div>';
  box.innerHTML = h;
}

function adDays(days) { loadAgentDeals(parseInt(days, 10)); }

// Порядок блоков: сохранённый владельцем, новые блоки — в конце.
function _apOrder(keys) {
  const saved = (loadFormPrefs('crm_screen').order || []).filter(k => keys.includes(k));
  return saved.concat(keys.filter(k => !saved.includes(k)));
}

// «Настроить экран»: показать/скрыть блок и поднять его выше.
function apScreenCfg(keepOpen) {
  const box = document.getElementById('apScreenCfg');
  if (!box) return;
  if (!keepOpen && box.style.display !== 'none') { box.style.display = 'none'; return; }
  const titles = {stats: '📊 Цифры', today: '☀️ Что сделать сейчас', auto: '🤖 Бот делает сам',
    addr: '🔗 Адрес представителя', chat: '💬 В переписке'};
  const order = _apOrder(Object.keys(titles).filter(k => k !== 'chat' || typeof _apChat === 'function'));
  const off = loadFormPrefs('crm_screen').off || [];
  box.innerHTML = '<div class="lst" style="margin:0 16px 14px">' + order.map((k, i) =>
    `<div class="row"><div class="row-body"><div class="row-name">${esc(titles[k])}</div></div><div class="row-right">` +
    (i ? `<span class="icon-tap" role="button" tabindex="0" aria-label="Выше" onclick="apScreenMove('${escJs(k)}')">↑</span>` : '') +
    `<button type="button" class="toggle ${off.includes(k) ? 'off' : 'on'}" role="switch" aria-checked="${!off.includes(k)}" ` +
    `aria-label="${esc(titles[k])}" onclick="apScreenToggle('${escJs(k)}')"></button></div></div>`).join('') + '</div>';
  box.style.display = '';
}

function _apScreenSave(obj) {
  saveFormPrefs('crm_screen', obj);
  if (window._apData) _autopilotRender(window._apData);
  apScreenCfg(true);
}

function apScreenToggle(key) {
  const off = loadFormPrefs('crm_screen').off || [];
  _apScreenSave({off: off.includes(key) ? off.filter(k => k !== key) : off.concat([key])});
}

function apScreenMove(key) {
  const order = _apOrder(['stats', 'today', 'auto', 'addr', 'chat']);
  const i = order.indexOf(key);
  if (i > 0) { order.splice(i, 1); order.splice(i - 1, 0, key); }
  _apScreenSave({order: order});
}

// ⚙️ у ленты: какие группы показывать. Скрытая группа не пропадает из данных —
// её можно вернуть здесь же.
function apTodayCfg() {
  const box = document.getElementById('apTodayCfg');
  if (!box) return;
  if (box.style.display !== 'none') { box.style.display = 'none'; return; }
  const hidden = _apHidden();
  const groups = [['ours_late', '🔴 Мы обещали, срок прошёл'], ['ours_today', '📅 Обещали на сегодня'],
    ['pact_fix', '✋ Зафиксировать договорённость'], ['pact_wait', '⏳ Ждут подтверждения клиента'],
    ['theirs_late', '💸 Клиент обещал и не сделал']];
  box.innerHTML = '<div class="lst" style="margin:0 16px 8px">' + groups.map(([k, t]) =>
    `<div class="row"><div class="row-body"><div class="row-name">${esc(t)}</div></div><div class="row-right">` +
    `<button type="button" class="toggle ${hidden.includes(k) ? 'off' : 'on'}" role="switch" aria-checked="${!hidden.includes(k)}" ` +
    `aria-label="${esc(t)}" onclick="apTodayHide('${escJs(k)}')"></button></div></div>`).join('') + '</div>';
  box.style.display = '';
}

function apTodayHide(key) {
  const hidden = _apHidden();
  const next = hidden.includes(key) ? hidden.filter(k => k !== key) : hidden.concat([key]);
  saveFormPrefs('crm_today', {hidden: next});
  if (window._apData) _autopilotRender(window._apData);
  apTodayCfg();
}

async function apField(field, el) {
  try {
    _autopilotRender(await api('/api/miniapp/sales/autopilot',
      { method: 'POST', body: JSON.stringify({ field: field, value: el.value }) }));
    toast('Сохранено');
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не сохранилось, попробуйте ещё раз'));
  }
}

async function apSet(key, el) {
  if (el.disabled) return;
  el.disabled = true;
  const on = !el.classList.contains('on');
  el.className = 'toggle ' + (on ? 'on' : 'off');
  try {
    _autopilotRender(await api('/api/miniapp/sales/autopilot',
      { method: 'POST', body: JSON.stringify({ key: key, on: on }) }));
  } catch (e) {
    el.className = 'toggle ' + (on ? 'off' : 'on');
    el.disabled = false;
    toast('⚠️ ' + errRu(e, 'Не сохранилось, попробуйте ещё раз'));
  }
}

// Нет бота-хозяина с местом: администратор выбирает своего бота прямо здесь,
// остальные видят честное «недоступно», а не форму, которая всё равно упадёт.
function _apHosts(d) {
  const h = d.agent_hosts || {};
  if (h.free !== false) return '';
  if (!h.admin) return '<div class="hint" style="padding:0 16px 6px">Адреса сейчас недоступны: администратор ещё не назначил ботов, на которых они работают.</div>';
  const c = h.candidates || [];
  if (!c.length) return '<div class="hint" style="padding:0 16px 6px">Адресам нужен бот-хозяин: добавьте своего бота в разделе «Боты», и он появится здесь.</div>';
  return `<div style="margin:0 16px 10px"><div class="hint" style="margin-bottom:6px">Адресам нужен бот-хозяин: на нём работают ссылки представителей. Выберите своего бота.</div>
    <div class="field"><select id="apHostBot">${c.map(b => `<option value="${Number(b.bot_id)}">@${esc(b.username || String(b.bot_id))}</option>`).join('')}</select></div>
    <button type="button" class="btn btn-p" style="width:100%" onclick="apHostAdd(this)">Сделать хозяином адресов</button></div>`;
}

async function apHostAdd(btn) {
  const id = Number((document.getElementById('apHostBot') || {}).value || 0);
  if (!id) return;
  btn.disabled = true;
  try {
    await api('/api/miniapp/sales/agent-hosts', { method: 'POST', body: JSON.stringify({ bot_id: id }) });
    toast('✅ Бот стал хозяином адресов');
    _autopilotRender(await api('/api/miniapp/sales/autopilot'));
  } catch (e) {
    btn.disabled = false;
    toast('⚠️ ' + errRu(e, 'Не получилось'));
  }
}

function _apAgentForm(d) {
  if ((d.agent_hosts || {}).free === false) return _apHosts(d);
  const opt = (d.agent_purposes || []).map(p => `<label class="chk-row">
    <input type="checkbox" class="ap-purpose" value="${esc(p.key)}">
    <span>${esc(p.text)}${p.required ? ' <b>(обязательно)</b>' : ''}</span></label>`).join('');
  return `<div style="margin:0 16px 10px">
    <div class="field"><label>Как вас представлять</label><input id="apName" maxlength="60" placeholder="Кофейня Анны"></div>
    <!-- spaAbout, не apAbout: тот id занят полем «Bio / О себе» в окне профиля
     аккаунта, и при обоих в разметке getElementById отдавал ЧУЖОЕ поле —
     мастер автопилота читал bio аккаунта вместо того, что ввели здесь.
     Нашлось обходом вёрстки (ДВА УЗЛА С ОДНИМ id). -->
    <div class="field"><label>Чем занимаетесь, одной строкой</label><input id="spaAbout" maxlength="120" placeholder="Свежий кофе с доставкой"></div>
    <div class="field"><label>Что ИИ может без вас</label>
      <label class="chk-row"><input type="radio" name="apPreset" value="collect" checked> Отвечать и собирать заявки</label>
      <label class="chk-row"><input type="radio" name="apPreset" value="prices"> Называть цены из прайса бота-продавца</label></div>
    <div class="field"><label>Согласие</label>${opt}</div>
    <button type="button" class="btn btn-p" style="width:100%" onclick="apAgentCreate(this)">Получить адрес</button></div>`;
}

function apAgentForm() {
  const f = document.getElementById('apAgentForm');
  if (f) f.style.display = f.style.display === 'none' ? '' : 'none';
}

async function apAgentCreate(btn) {
  const val = id => ((document.getElementById(id) || {}).value || '').trim();
  const preset = (document.querySelector('input[name="apPreset"]:checked') || {}).value || 'collect';
  const purposes = Array.from(document.querySelectorAll('.ap-purpose:checked')).map(x => x.value);
  if (val('apName').length < 2) { toast('Напишите, как вас представлять'); return; }
  if (!purposes.includes('serve')) { toast('Без обязательного согласия адрес не может отвечать за вас'); return; }
  btn.disabled = true;
  try {
    await api('/api/miniapp/sales/agent-address', { method: 'POST',
      body: JSON.stringify({ name: val('apName'), about: val('spaAbout'), preset: preset, purposes: purposes }) });
    toast('✅ Адрес готов');
    _autopilotRender(await api('/api/miniapp/sales/autopilot'));
  } catch (e) {
    btn.disabled = false;
    toast('⚠️ ' + errRu(e, 'Не получилось создать адрес'));
  }
}

async function apPause(id, pause) {
  try {
    await api('/api/miniapp/sales/agent-address/' + Number(id) + '/pause',
      { method: 'POST', body: JSON.stringify({ paused: !!pause }) });
    _autopilotRender(await api('/api/miniapp/sales/autopilot'));
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось')); }
}

// «💬 В переписке»: CRM прямо в чате с клиентом через @бота. Сервер присылает
// только те примеры, что у владельца сейчас сработают; нажатие открывает
// выбор чата и подставляет «@бот пример» в поле ввода — ничего не отправляет.
function _apChat(d) {
  const ex = d.inline || [];
  if (!ex.length) return '';
  const bot = window._botUsername ? '@' + esc(window._botUsername) : '@бот';
  return '<div class="sec">💬 В переписке</div>' +
    '<div class="hint" style="padding:0 16px 6px">Наберите в любом чате @бота и пробел — CRM прямо там.</div>' +
    '<div class="lst" style="margin:0 16px 6px">' + ex.map((x, i) =>
      `<div class="row" role="button" tabindex="0" onclick="apInline(${i})">` +
      `<div class="row-ico" style="background:var(--bg-blue-16)">${esc((x.title || '').split(' ')[0])}</div>` +
      `<div class="row-body"><div class="row-name">${esc((x.title || '').split(' ').slice(1).join(' '))}</div>` +
      `<div class="row-val">${x.q ? bot + ' ' + esc(x.q) + ' · ' : ''}${esc(x.hint || '')}</div></div>` +
      '<div class="row-right">›</div></div>').join('') + '</div>';
}

function apInline(i) {
  const x = ((window._apData || {}).inline || [])[i];
  if (!x) return;
  const tg = window.Telegram && Telegram.WebApp;
  if (tg && tg.switchInlineQuery && tg.isVersionAtLeast && tg.isVersionAtLeast('6.7')) {
    try {
      if (x.self) tg.switchInlineQuery(x.q || '');
      else tg.switchInlineQuery(x.q || '', ['users', 'groups', 'supergroups']);
      return;
    } catch (e) { /* старый клиент — ниже копируем текст */ }
  }
  const bot = window._botUsername ? '@' + window._botUsername : '@бот';
  copyToClipboard(bot + ' ' + (x.q || ''), 'Скопировано — вставьте в чат');
}

// Общий рубильник: включение пишет реальным клиентам всех владельцев, поэтому
// сначала вопрос; выключение — сразу.
async function apPlatform(key, el) {
  if (el.disabled) return;
  const p = ((window._apData || {}).platform || []).find(x => x.key === key);
  const on = !el.classList.contains('on');
  if (on && !(await askConfirm(`Включить «${p ? p.title : key}» для всей платформы? ${p ? p.hint : ''} Это увидят реальные клиенты.`))) return;
  el.disabled = true;
  try {
    const r = await api('/api/miniapp/sales/platform-switch', { method: 'POST', body: JSON.stringify({ key: key, on: on }) });
    toast(on ? '✅ Включено для всех' : 'Выключено для всех');
    _autopilotRender(Object.assign({}, window._apData || {}, await api('/api/miniapp/sales/autopilot'), r));
  } catch (e) {
    el.disabled = false;
    toast('⚠️ ' + errRu(e, 'Не сохранилось, попробуйте ещё раз'));
  }
}
