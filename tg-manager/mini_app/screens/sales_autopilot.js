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

function _autopilotRender(d) {
  const body = document.getElementById('s-autopilot-body');
  if (!body) return;
  const card = 'padding:12px;border:1px solid var(--border);border-radius:var(--radius);margin:0 4px 10px';
  const today = d.today || [];
  let h = '<div class="sec">☀️ Что сделать сейчас</div>';
  h += today.length ? today.map(g => `<div style="${card}"><div style="font-weight:700;margin-bottom:4px">${esc(g.label)} · ${Number(g.n)}</div>` +
    g.items.map(i => `<button type="button" class="btn btn-s" style="display:block;width:100%;text-align:left;margin:4px 0;white-space:normal"
      onclick="openCrmClient('${escJs(i.contact_id)}')"><b>${esc(i.name)}</b>${i.what ? `<span class="hint"> · ${esc(i.what)}</span>` : ''}</button>`).join('') +
    (g.n > g.items.length ? `<div class="hint">и ещё ${Number(g.n) - g.items.length}</div>` : '') + '</div>').join('')
    : '<div class="hint" style="padding:0 8px 10px">✅ Срочного нет: обещания в срок, договорённости подтверждены.</div>';
  h += '<div class="sec">🤝 Автопилот</div>' +
    '<div class="hint" style="padding:0 8px 8px">Бот доводит сделку сам: фиксирует договорённость, напоминает, копит репутацию.</div>';
  if (!d.has_persona) {
    h += `<button type="button" class="btn btn-p" style="width:calc(100% - 8px);margin:0 4px 10px" onclick="openSalesManager()">Создать бота-продавца</button>`;
  }
  for (const s of d.switches || []) {
    h += `<label style="${card};display:flex;gap:12px;align-items:flex-start">
      <div style="flex:1"><div style="font-weight:700">${esc(s.title)}</div>
        <div class="hint" style="margin-top:4px">${esc(s.hint)}</div>
        ${s.note ? `<div class="hint" style="margin-top:6px;color:var(--warn,#c80)">${esc(s.note)}</div>` : ''}</div>
      <input type="checkbox" style="width:22px;height:22px;margin-top:2px" ${s.on ? 'checked' : ''}
        ${d.has_persona ? '' : 'disabled'} onchange="apSet('${escJs(s.key)}',this)"></label>`;
  }
  h += `<div style="${card}"><b>${Number(d.agreed || 0)}</b> договорённостей подтвердили клиенты` +
    `<div class="hint" style="margin-top:4px">🤝 ${esc(d.word || d.word_need || '')}</div></div>`;
  h += '<div class="sec">🔗 Адрес представителя</div>' +
    '<div class="hint" style="padding:0 8px 8px">Ссылка, где за вас отвечает ИИ по вашим правилам и зовёт вас на решения.</div>';
  const addrs = d.addresses || [];
  h += addrs.map(a => `<div style="${card}"><div style="font-weight:700">${esc(a.name)} · <span class="hint">${esc(a.status_label || '')}</span></div>
    <div class="hint" style="word-break:break-all;margin:4px 0 8px">${esc(a.link || 'Ссылка появится, когда будет готов бот-хозяин.')}</div>
    <div style="display:flex;gap:8px">
      ${a.link ? `<button type="button" class="btn btn-s" style="flex:1" onclick="copyToClipboard('${escJs(a.link)}','Ссылка скопирована')">Скопировать</button>` : ''}
      ${a.status === 'active' || a.status === 'paused' ? `<button type="button" class="btn btn-s" style="flex:1" onclick="apPause(${Number(a.id)},${a.status === 'active'})">${a.status === 'active' ? 'Пауза' : 'Включить'}</button>` : ''}
    </div></div>`).join('');
  h += addrs.length ? `<button type="button" class="btn btn-s" style="margin:0 4px 12px" onclick="apAgentForm()">+ Ещё адрес</button>
    <div id="apAgentForm" style="display:none">${_apAgentForm(d, card)}</div>`
    : `<div id="apAgentForm">${_apAgentForm(d, card)}</div>`;
  body.innerHTML = h;
}

async function apSet(key, el) {
  el.disabled = true;
  try {
    _autopilotRender(await api('/api/miniapp/sales/autopilot',
      { method: 'POST', body: JSON.stringify({ key: key, on: !!el.checked }) }));
  } catch (e) {
    el.checked = !el.checked;
    el.disabled = false;
    toast('Не сохранилось, попробуйте ещё раз');
  }
}

function _apAgentForm(d, card) {
  const opt = (d.agent_purposes || []).map(p => `<label style="display:flex;gap:8px;margin:6px 0">
    <input type="checkbox" class="ap-purpose" value="${esc(p.key)}">
    <span>${esc(p.text)}${p.required ? ' <b>(обязательно)</b>' : ''}</span></label>`).join('');
  return `<div style="${card}">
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
