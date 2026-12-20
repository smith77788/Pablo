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
  const body = document.getElementById('s-autopilot-body');
  if (body) body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    _autopilotRender(await api('/api/miniapp/sales/autopilot'));
  } catch (e) {
    if (body) body.innerHTML = empty('⚠️', 'Не удалось загрузить', 'Проверьте связь.', {label: 'Повторить', fn: 'openAutopilot()'});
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
  const _AP_SW_ICO = {pacts: '🤝', blind: '🤫', profile: '👤'};
  const hidden = _apHidden();
  const today = (d.today || []).filter(g => !hidden.includes(g.key));
  const row = (ico, bg, name, val, right, onclick) =>
    `<div class="row"${onclick ? ` role="button" tabindex="0" onclick="${onclick}"` : ''}>` +
    `<div class="row-ico" style="background:${bg}">${ico}</div>` +
    `<div class="row-body"><div class="row-name">${name}</div>${val ? `<div class="row-val">${val}</div>` : ''}</div>` +
    (right ? `<div class="row-right">${right}</div>` : '') + '</div>';

  // Цифры: подтверждённые договорённости и «держит слово».
  let h = '<div style="padding:0 12px 4px">' + UI.stats([
    {ico: '🤝', label: 'Подтвердили клиенты', value: Number(d.agreed || 0), sub: 'договорённостей'},
    {ico: '⭐', label: 'Держит слово', value: d.word_shown ? `${Number(d.word_kept)} из ${Number(d.word_closed)}` : null,
     sub: d.word_shown ? 'вовремя' : 'после 5 закрытых'},
  ]) + '</div>';

  // Что сделать сейчас.
  h += `<div class="sec" style="justify-content:space-between">☀️ Что сделать сейчас` +
    `<span role="button" tabindex="0" onclick="apTodayCfg()" aria-label="Настроить ленту" style="cursor:pointer">⚙️</span></div>` +
    '<div id="apTodayCfg" style="display:none"></div>';
  if (today.length) {
    h += today.map(g => {
      const [ico, bg] = _AP_ICO[g.key] || ['•', 'var(--bg-blue-16)'];
      return `<div class="sec" style="padding-top:6px">${esc(g.label)} · ${Number(g.n)}</div><div class="lst" style="margin:0 12px 6px">` +
        g.items.map(i => row(ico, bg, esc(i.name), esc(i.what), '›', `openCrmClient('${escJs(i.contact_id)}')`)).join('') +
        (g.n > g.items.length ? `<div class="row"><div class="row-val">и ещё ${Number(g.n) - g.items.length}</div></div>` : '') + '</div>';
    }).join('');
  } else {
    h += '<div style="padding:0 12px 6px">' + UI.ok('Срочного нет: обещания в срок, договорённости подтверждены') + '</div>';
  }

  // Автопилот: переключатели.
  h += '<div class="sec">🤖 Бот делает сам</div>';
  if (!d.has_persona) {
    h += `<div style="padding:0 12px 6px"><button type="button" class="btn btn-p" style="width:100%" onclick="openSalesManager()">Создать бота-продавца</button></div>`;
  }
  h += '<div class="lst" style="margin:0 12px 6px">' + (d.switches || []).map(s => row(
    _AP_SW_ICO[s.key] || '•', 'var(--bg-blue-16)', esc(s.title),
    esc(s.hint) + (s.note ? `<div style="color:var(--orange,#c80);margin-top:2px">${esc(s.note)}</div>` : ''),
    `<button type="button" class="toggle ${s.on ? 'on' : 'off'}" role="switch" aria-checked="${!!s.on}" aria-label="${esc(s.title)}"` +
    `${d.has_persona ? '' : ' disabled'} onclick="apSet('${escJs(s.key)}',this)"></button>`)).join('') + '</div>';

  // Адрес представителя.
  h += '<div class="sec">🔗 Адрес представителя</div>';
  const addrs = d.addresses || [];
  if (addrs.length) {
    h += '<div class="lst" style="margin:0 12px 6px">' + addrs.map(a => row('🔗', 'var(--bg-green-16)',
      `${esc(a.name)} <span class="row-val" style="display:inline">· ${esc(a.status_label || '')}</span>`,
      esc(a.link || 'Ссылка появится, когда будет готов бот-хозяин'),
      (a.link ? `<button type="button" class="btn btn-s" onclick="copyToClipboard('${escJs(a.link)}','Ссылка скопирована')">Копировать</button>` : '') +
      (a.status === 'active' || a.status === 'paused'
        ? `<button type="button" class="toggle ${a.status === 'active' ? 'on' : 'off'}" role="switch" aria-checked="${a.status === 'active'}" aria-label="Адрес работает" onclick="apPause(${Number(a.id)},${a.status === 'active'})"></button>` : ''))).join('') + '</div>' +
      `<div style="padding:0 12px 10px"><span class="ui-link" role="button" tabindex="0" onclick="apAgentForm()">+ Ещё адрес</span></div>` +
      `<div id="apAgentForm" style="display:none">${_apAgentForm(d)}</div>`;
  } else {
    h += '<div class="hint" style="padding:0 16px 6px">Ссылка, где за вас отвечает ИИ по вашим правилам и зовёт вас на решения.</div>' +
      `<div id="apAgentForm">${_apAgentForm(d)}</div>`;
  }
  body.innerHTML = h;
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
  box.innerHTML = '<div class="lst" style="margin:0 12px 8px">' + groups.map(([k, t]) =>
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

function _apAgentForm(d) {
  const opt = (d.agent_purposes || []).map(p => `<label style="display:flex;gap:8px;margin:6px 0">
    <input type="checkbox" class="ap-purpose" value="${esc(p.key)}">
    <span>${esc(p.text)}${p.required ? ' <b>(обязательно)</b>' : ''}</span></label>`).join('');
  return `<div style="margin:0 12px 10px">
    <div class="field"><label>Как вас представлять</label><input id="apName" maxlength="60" placeholder="Кофейня Анны"></div>
    <div class="field"><label>Чем занимаетесь, одной строкой</label><input id="apAbout" maxlength="120" placeholder="Свежий кофе с доставкой"></div>
    <div class="field"><label>Что ИИ может без вас</label>
      <label style="display:flex;gap:8px;margin:6px 0"><input type="radio" name="apPreset" value="collect" checked> Отвечать и собирать заявки</label>
      <label style="display:flex;gap:8px;margin:6px 0"><input type="radio" name="apPreset" value="prices"> Называть цены из прайса бота-продавца</label></div>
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
      body: JSON.stringify({ name: val('apName'), about: val('apAbout'), preset: preset, purposes: purposes }) });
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
