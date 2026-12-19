// CRM works on the same owner-scoped contact as «Контакты»; no second client copy.
let crmClient = null;
let crmClientEpoch = 0;
const CRM_CLIENT_FIELDS = [
  ['first_name', 'Имя', 120], ['last_name', 'Фамилия', 120], ['username', 'Имя в Telegram', 64],
  ['company', 'Компания', 160], ['position', 'Должность', 160],
  ['phones', 'Телефоны (через запятую)', 500], ['emails', 'Почта (через запятую)', 500],
  ['tags', 'Теги (через запятую)', 500], ['notes', 'Заметка', 4000],
];

function crmClientIsVisible() {
  return document.getElementById('s-crm-client')?.classList.contains('show');
}

function crmClientName(c) {
  return [c.first_name, c.last_name].filter(Boolean).join(' ') ||
    (c.username ? '@'+c.username : Array.isArray(c.phones) && c.phones[0]) || 'Без имени';
}

function crmClientField(c, key) {
  return Array.isArray(c[key]) ? c[key].join(', ') : c[key] || '';
}

async function openCrmClient(id) {
  if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)) {
    toast('⚠️ Обновите список клиентов и откройте карточку снова');
    return;
  }
  const epoch = ++crmClientEpoch;
  crmClient = null;
  push('s-crm-client');
  txt('crmClientBody','<div class="spin-wrap" role="status" aria-label="Загрузка"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/uch/contacts/'+id+'?view=crm-card');
    if (epoch !== crmClientEpoch) return;
    if (!d.contact) throw new Error('Карточка клиента не получена');
    crmClient = {id, contact:d.contact, saving:false, deal:null, dealBusy:false};
    renderCrmClient();
    // Сделка грузится отдельно и НЕ держит карточку: имя и контакты видны сразу,
    // а сбой сделки не прячет карточку целиком.
    loadCrmClientDeal(crmClient);
  } catch (e) {
    if (epoch === crmClientEpoch) {
      txt('crmClientBody', errHtml(errRu(e), retryCall('openCrmClient', id)));
    }
  }
}

function renderCrmClient() {
  if (!crmClient) return;
  const {id, contact:c} = crmClient;
  const fields = CRM_CLIENT_FIELDS.filter(([key]) => !['first_name','last_name'].includes(key))
    .map(([key,label])=>[label,crmClientField(c,key)]).filter(([,value])=>value);
  txt('crmClientBody', `<div class="crm-client-card">
    <h2>${esc(crmClientName(c))}</h2>
    <div class="crm-client-actions">
      ${c.username ? `<button class="btn btn-p" type="button" onclick="crmOpenChat()">Написать в Telegram</button>` : ''}
      ${crmClientPhone(c) ? `<a class="btn btn-s" href="tel:${esc(crmClientPhone(c))}">Позвонить</a>` : ''}
      <button class="btn ${c.username ? 'btn-s' : 'btn-p'}" type="button" onclick="editCrmClient()">Редактировать</button>
    </div>
    <div id="crmClientDeal" class="crm-deal">${crmClient.deal ? crmDealHtml(crmClient.deal) : (crmClient.dealError
      ? '<p style="color:var(--hint)">'+esc(crmClient.dealError)+'</p><button type="button" class="btn btn-s" onclick="loadCrmClientDeal(crmClient)">Повторить</button>'
      : '<p style="color:var(--hint)">Загружаю сделку…</p>')}</div>
    ${fields.length ? '<dl>'+fields.map(([label,value])=>`<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join('')+'</dl>'
      : '<p style="color:var(--hint)">Добавьте контакты, теги или заметки в настройках клиента.</p>'}
    <div id="crmClientStatus" role="status" aria-live="polite"></div>
    <details><summary style="min-height:44px;padding:10px 0">Другие действия</summary>
      <button type="button" class="btn btn-s" onclick="deleteCrmClient(this, this)">Удалить клиентскую карточку</button>
    </details>
  </div>`);
}

function editCrmClient() {
  if (!crmClient || crmClient.saving) return;
  const c = crmClient.contact;
  txt('crmClientBody', `<form class="crm-client-card" onsubmit="saveCrmClient(event)">
    <h2>Настройки клиента</h2>
    ${CRM_CLIENT_FIELDS.map(([key,label,max])=>{
      const id = 'crm-client-'+key;
      const v = esc(crmClientField(c,key));
      return `<div class="field"><label for="${id}">${esc(label)}</label>${key==='notes'
        ? `<textarea id="${id}" maxlength="${max}" rows="4">${v}</textarea>`
        : `<input id="${id}" maxlength="${max}" value="${v}">`}</div>`;
    }).join('')}
    <div id="crmClientStatus" style="color:var(--red);white-space:pre-wrap;overflow-wrap:anywhere"
      role="status" aria-live="polite"></div>
    <button type="button" class="btn btn-s" id="crmClientReviewBtn"
      onclick="reviewCrmClient()" style="display:none;margin-top:8px">Сверить с актуальной карточкой</button>
    <div class="crm-client-actions">
      <button type="submit" id="crmClientSaveBtn" class="btn btn-p">Сохранить</button>
      <button type="button" id="crmClientCancelBtn" class="btn btn-s" onclick="renderCrmClient()">Отмена</button>
    </div>
  </form>`);
}

async function saveCrmClient(event) {
  event.preventDefault();
  const state = crmClient;
  if (!state || state.saving || !crmClientIsVisible()) return;
  const status = document.getElementById('crmClientStatus');
  const save = document.getElementById('crmClientSaveBtn');
  const cancel = document.getElementById('crmClientCancelBtn');
  if (!status || !save || !cancel) return;
  const inputs = CRM_CLIENT_FIELDS.map(([key]) => [key, document.getElementById('crm-client-'+key)]);
  const changes = {};
  for (const [key, input] of inputs) {
    const val = input.value.trim();
    if (val === crmClientField(state.contact,key).trim()) continue;
    if (['phones','emails','tags'].includes(key)) {
      changes[key] = [...new Set(val.split(',').map(v=>v.trim()).filter(Boolean))];
    } else {
      changes[key] = (key==='username' ? val.replace(/^@+/, '') : val) || null;
    }
  }
  if (!Object.keys(changes).length) { renderCrmClient(); return; }
  state.saving = true;
  save.disabled = cancel.disabled = true;
  inputs.forEach(([,input]) => input.readOnly = true);
  status.textContent = 'Сохраняю…';
  try {
    const body = {...changes};
    if (Object.prototype.hasOwnProperty.call(state.contact, 'updated_at')) body.expected_updated_at = state.contact.updated_at;
    const saved = await api('/api/miniapp/uch/contacts/'+state.id, {method:'POST', body:JSON.stringify(body)});
    if (state === crmClient) {
      state.contact = {...state.contact, ...changes,
        ...(Object.prototype.hasOwnProperty.call(saved, 'updated_at') ? {updated_at:saved.updated_at} : {})};
      // Same card and same edit: Back should show the saved state rather
      // than the old form even if the reply arrives while it is hidden.
      renderCrmClient();
      document.getElementById('crmClientStatus').textContent = 'Изменения сохранены';
    }
    loadCRM(false, true);
  } catch (e) {
    if (state === crmClient && crmClientIsVisible()) {
      status.textContent = e?.status === 409
        ? 'Карточка изменилась. Ваш черновик на месте. Сверьте его перед сохранением.'
        : errRu(e);
      if (e?.status === 409) document.getElementById('crmClientReviewBtn').style.display = '';
    }
  } finally {
    state.saving = false;
    save.disabled = cancel.disabled = false;
    inputs.forEach(([,input]) => input.readOnly = false);
  }
}

async function reviewCrmClient() {
  const state = crmClient;
  if (!state || state.saving || !crmClientIsVisible()) return;
  const status = document.getElementById('crmClientStatus');
  const buttons = ['crmClientReviewBtn','crmClientSaveBtn','crmClientCancelBtn']
    .map(id => document.getElementById(id));
  if (!status || buttons.some(btn => !btn)) return;
  const original = state.contact;
  const fields = CRM_CLIENT_FIELDS.map(([key,label]) => [key,label,document.getElementById('crm-client-'+key)]);
  const draft = fields.map(([key,label,input])=>({
    key,label,value:input.value,
  })).filter(row=>row.value.trim()!==crmClientField(original,row.key).trim());
  state.saving = true;
  buttons.forEach(btn=>btn.disabled=true);
  fields.forEach(([, , input]) => input.readOnly = true);
  try {
    const data = await api('/api/miniapp/uch/contacts/'+state.id+'?view=crm-card', {cache:'no-store'});
    if (crmClient!==state || !crmClientIsVisible()) return;
    if (!data.contact) throw new Error('Актуальная карточка не получена');
    const overlap = draft.filter(row=>crmClientField(original,row.key)!==crmClientField(data.contact,row.key));
    state.contact = data.contact;
    state.saving = false;
    editCrmClient();
    for (const row of draft) document.getElementById('crm-client-'+row.key).value = row.value;
    document.getElementById('crmClientStatus').textContent = overlap.length
      ? 'На сервере уже изменены эти поля:\n'+overlap.map(row=>row.label+': '+(crmClientField(data.contact,row.key)||'пусто')).join('\n')+
        '\nВаши правки оставлены в форме. Проверьте их и сохраните только если хотите заменить эти значения.'
      : 'Карточка обновлена. Ваши правки оставлены в форме; можно проверить и сохранить.';
  } catch(e) {
    if (crmClient===state && crmClientIsVisible()) status.textContent = errRu(e);
  } finally {
    state.saving = false;
    buttons.forEach(btn=>btn.disabled=false);
    fields.forEach(([, , input]) => input.readOnly = false);
  }
}

async function deleteCrmClient(button, rowEl) {
  const state = crmClient;
  const el = rowEl || button;
  if (!state || state.saving || !await confirmDelete('Удалить клиента из CRM и Контактов', el)) return;
  if (state !== crmClient || state.saving || !crmClientIsVisible()) return;
  state.saving = true;
  button.disabled = true;
  try {
    await api('/api/miniapp/crm/contact/'+state.id, {method:'DELETE'});
    if (state === crmClient && crmClientIsVisible()) back();
    toast('Клиент удалён');
    loadCRM(false, true);
  } catch (e) {
    if (state === crmClient && crmClientIsVisible()) {
      document.getElementById('crmClientStatus').textContent = errRu(e);
    }
  } finally { state.saving = false; button.disabled = false; }
}

// ── Сделка прямо в карточке клиента ─────────────────────────────────────────
// Раньше этап, сумма, напоминание и журнал касаний жили на отдельном экране
// за кнопкой «Сделка и напоминания», а после каждого сохранения экран
// перерисовывался целиком. Теперь всё это в карточке, и каждое действие
// обновляет только блок сделки. Ручки те же: /uch/contacts/{id}/crm*.
const CRM_CARD_STAGES = [
  ['lead','Лид'], ['contact','Контакт'], ['proposal','Предложение'],
  ['negotiation','Переговоры'], ['won','Выиграно'], ['lost','Проиграно'],
];
const CRM_CARD_STAGE_TONE = {lead:'b-bl', contact:'b-pu', proposal:'b-or', negotiation:'b-or', won:'b-gr', lost:'b-rd'};

// Строка сделки в списке: этап, сумма, напоминание, последнее касание.
// Пустая строка — человек не в воронке.
function crmRowHtml(crm) {
  if (!crm) return '';
  const parts = [`<span class="badge ${CRM_CARD_STAGE_TONE[crm.stage]||'b-gy'}">${esc(crm.stage_label||crm.stage||'')}</span>`];
  const v = Number(crm.deal_value||0);
  if (v > 0) parts.push(esc(v.toLocaleString('ru-RU',{maximumFractionDigits:2})+' '+(crm.currency||'')));
  if (crm.next_reminder_at) {
    const d = new Date(crm.next_reminder_at);
    if (!isNaN(d)) {
      const late = d < new Date();
      parts.push(`<span style="color:${late?'var(--red)':'var(--hint)'}">⏰ ${late?'просрочено, ':''}${esc(d.toLocaleDateString('ru-RU',{day:'numeric',month:'short'}))}</span>`);
    }
  }
  if (crm.last_interaction_at) parts.push('касание '+esc(ago(crm.last_interaction_at)));
  return parts.join(' · ');
}

function crmCardOk(state) { return state && state === crmClient && crmClientIsVisible(); }

async function loadCrmClientDeal(state) {
  if (!state || state !== crmClient) return;
  state.dealError = null;
  try {
    const d = await api('/api/miniapp/uch/contacts/'+state.id+'/crm');
    if (state !== crmClient) return;
    state.deal = {crm: d.crm || null, activity: d.activity || [], currency: d.currency_default || null};
  } catch (e) {
    if (state !== crmClient) return;
    state.dealError = errRu(e);
  }
  crmPaintDeal(state);
}

function crmPaintDeal(state) {
  if (state !== crmClient) return;
  const el = document.getElementById('crmClientDeal');
  if (!el) return;   // открыта форма правки: блок нарисуется при возврате к карточке
  el.innerHTML = state.deal ? crmDealHtml(state.deal) : (state.dealError
    ? '<p style="color:var(--hint)">'+esc(state.dealError)+'</p><button type="button" class="btn btn-s" onclick="loadCrmClientDeal(crmClient)">Повторить</button>'
    : '<p style="color:var(--hint)">Загружаю сделку…</p>');
}

function crmDealHtml(deal) {
  const crm = deal.crm;
  const stage = crm && crm.stage;
  const cur = (crm && crm.currency) || deal.currency || 'RUB';
  const curOpts = (typeof CRM_CURRENCIES !== 'undefined' ? CRM_CURRENCIES : ['RUB','USD','EUR','UAH'])
    .map(c => `<option value="${esc(c)}"${c===cur?' selected':''}>${esc(c)}</option>`).join('');
  const rem = crm && crm.next_reminder_at ? new Date(crm.next_reminder_at) : null;
  const remOk = rem && !isNaN(rem);
  const late = remOk && rem < new Date();
  const acts = (deal.activity || []).slice(0, 5);
  return `<h3 style="margin:14px 0 6px;font-size:var(--fs-lg)">Сделка</h3>
    ${crm ? '' : '<p style="color:var(--hint);margin:0 0 8px">Клиента ещё нет в воронке. Выберите этап, чтобы добавить.</p>'}
    <div role="group" aria-label="Этап воронки" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
      ${CRM_CARD_STAGES.map(([k,v]) => `<button type="button" class="btn btn-s" style="min-height:40px;padding:6px 12px;${stage===k?'background:var(--btn-solid);color:var(--btn-text);border-color:var(--btn-solid)':''}"
        aria-pressed="${stage===k}" onclick="crmCardStage('${k}', this)">${v}</button>`).join('')}
    </div>
    <label for="crmCardValue" style="font-size:var(--fs-sm);color:var(--hint)">Сумма сделки</label>
    <div style="display:flex;gap:6px;margin:4px 0 12px">
      <input id="crmCardValue" type="number" inputmode="decimal" min="0" step="any" value="${crm ? Number(crm.deal_value||0) : ''}" placeholder="0" class="inp" style="flex:1;min-width:0">
      <select id="crmCardCurrency" aria-label="Валюта" class="inp" style="flex:0 0 auto;width:auto">${curOpts}</select>
      <button type="button" class="btn btn-s" onclick="crmCardValue(this)">Сохранить</button>
    </div>
    <div style="font-size:var(--fs-sm);color:var(--hint)">Напоминание · в срок придёт сообщением от бота</div>
    ${remOk ? `<div style="margin:4px 0 6px;padding:8px 12px;border-radius:8px;background:${late?'rgba(239,68,68,.12)':'rgba(251,191,36,.1)'}">⏰ ${late?'Просрочено: ':''}${esc(rem.toLocaleString('ru-RU',{day:'numeric',month:'long',hour:'2-digit',minute:'2-digit'}))}${crm.next_reminder_text?' · '+esc(crm.next_reminder_text):''}</div>` : ''}
    <div class="preset-row" style="margin:6px 0">
      <span class="chip" role="button" tabindex="0" onclick="crmCardRemindQuick(1)">Завтра 10:00</span>
      <span class="chip" role="button" tabindex="0" onclick="crmCardRemindQuick(3)">Через 3 дня</span>
      <span class="chip" role="button" tabindex="0" onclick="crmCardRemindQuick(7)">Через неделю</span>
    </div>
    <input id="crmCardRemindAt" type="datetime-local" class="inp" aria-label="Дата и время напоминания" style="margin-bottom:6px">
    <input id="crmCardRemindText" class="inp" placeholder="О чём напомнить" maxlength="300" value="${esc((crm && crm.next_reminder_text)||'')}" style="margin-bottom:6px">
    <div class="crm-client-actions" style="margin-top:4px">
      <button type="button" class="btn btn-s" onclick="crmCardRemind(this)">Поставить напоминание</button>
      ${remOk ? '<button type="button" class="btn btn-s" onclick="crmCardRemindClear(this)">Снять напоминание</button>' : ''}
    </div>
    <h3 style="margin:14px 0 6px;font-size:var(--fs-lg)">Касания</h3>
    <button type="button" class="btn btn-s" style="width:100%;min-height:44px" onclick="crmCardTouch(this)">Отметить касание</button>
    ${acts.length ? '<ul style="list-style:none;padding:0;margin:8px 0 0">'+acts.map(a => `<li style="padding:8px 0;border-bottom:1px solid var(--sep)">
      <b>${esc(a.activity_label||a.activity_type||'')}</b>${a.description?' · '+esc(a.description):''}
      <div style="color:var(--hint);font-size:var(--fs-xs)">${a.created_at?esc(new Date(a.created_at).toLocaleString('ru-RU',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})):''}</div></li>`).join('')+'</ul>'
      : '<p style="color:var(--hint);margin:8px 0 0">Касаний пока нет. Отмечайте звонки и встречи, чтобы помнить, о чём договорились.</p>'}`;
}

// Одно действие над сделкой за раз: двойной тап не шлёт два запроса, а ответ
// для карточки, с которой уже ушли, ничего не перерисовывает.
async function crmCardSend(path, body, button, done) {
  const state = crmClient;
  if (!state || state.dealBusy) return;
  state.dealBusy = true;
  if (button) button.disabled = true;
  try {
    const r = await api('/api/miniapp/uch/contacts/'+state.id+path, {method:'POST', body:JSON.stringify(body)});
    if (done) toast(done);
    if (state === crmClient) { state.dealBusy = false; await loadCrmClientDeal(state); }
    loadCRM(false);
    refreshCRMStageCounts();
    return r;
  } catch (e) {
    if (crmCardOk(state)) toast('⚠️ '+errRu(e));
  } finally {
    state.dealBusy = false;
    if (button && button.isConnected) button.disabled = false;
  }
}

function crmCardStage(stage, button) {
  if (!CRM_CARD_STAGES.some(([k]) => k === stage)) return;
  const label = CRM_CARD_STAGES.find(([k]) => k === stage)[1];
  return crmCardSend('/crm', {stage}, button, 'Этап: '+label);
}

function crmCardValue(button) {
  const v = parseFloat(document.getElementById('crmCardValue')?.value);
  if (!isFinite(v) || v < 0) { toast('⚠️ Введите сумму числом'); return; }
  const currency = document.getElementById('crmCardCurrency')?.value || 'RUB';
  return crmCardSend('/crm', {deal_value:v, currency}, button, 'Сумма сохранена');
}

function crmCardRemindQuick(days) {
  const d = new Date();
  d.setDate(d.getDate() + Number(days||1));
  d.setHours(10, 0, 0, 0);
  const el = document.getElementById('crmCardRemindAt');
  const pad = n => String(n).padStart(2, '0');
  if (el) el.value = d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())+'T'+pad(d.getHours())+':'+pad(d.getMinutes());
}

function crmCardRemind(button) {
  const raw = document.getElementById('crmCardRemindAt')?.value;
  if (!raw) { toast('⚠️ Выберите дату или нажмите «Завтра 10:00»'); return; }
  const at = new Date(raw);
  if (isNaN(at)) { toast('⚠️ Некорректная дата'); return; }
  const text = (document.getElementById('crmCardRemindText')?.value || '').trim();
  // Время с телефона — местное; на сервер уходит UTC, иначе напоминание
  // сдвинулось бы на часовой пояс владельца.
  return crmCardSend('/crm/reminder', {remind_at: at.toISOString(), text}, button, 'Напоминание поставлено');
}

function crmCardRemindClear(button) {
  return crmCardSend('/crm/reminder', {remind_at: null, text: ''}, button, 'Напоминание снято');
}

async function crmCardTouch(button) {
  const state = crmClient;
  if (!state || state.dealBusy) return;
  const kind = await askChoice('Что было?', [
    {value:'call', label:'📞 Звонок'}, {value:'message', label:'✉️ Сообщение'},
    {value:'meeting', label:'🤝 Встреча'}, {value:'note', label:'📝 Заметка'},
    {value:'deal', label:'💼 Сделка'}, {value:'task', label:'✅ Задача'},
  ]);
  if (!kind || state !== crmClient) return;
  const desc = await askPrompt('О чём коротко?', {placeholder:'например, договорились созвониться в пятницу'});
  if (desc === null || state !== crmClient) return;
  return crmCardSend('/crm/activity', {type:kind, description:(desc||'').trim()}, button, 'Касание отмечено');
}

// ── Срез «Клиентов» по воронке ──────────────────────────────────────────────
// Вкладка показывала весь справочник подряд: клиенты с этапом тонули среди
// людей без сделки, и нельзя было открыть, например, только «Переговоры».
let CRM_STAGE_COUNTS = null;

function renderCRMStageBar() {
  const bar = document.getElementById('crmStageBar');
  if (!bar) return;
  const n = key => {
    if (!CRM_STAGE_COUNTS) return '';
    const v = key === '*' ? Object.entries(CRM_STAGE_COUNTS).filter(([k]) => k !== '__due').reduce((a, [, b]) => a + b, 0)
      : key === 'due' ? CRM_STAGE_COUNTS.__due : CRM_STAGE_COUNTS[key];
    return v == null ? '' : ' ' + num(v);
  };
  const due = CRM_STAGE_COUNTS && CRM_STAGE_COUNTS.__due;
  const chips = [['', 'Все'], ['*', 'В воронке'], ...(due || CRM_STAGE === 'due' ? [['due', '⏰ Просрочено']] : []), ...CRM_CARD_STAGES];
  bar.innerHTML = chips.map(([key, label]) =>
    `<button type="button" class="btn btn-s" style="white-space:nowrap;${CRM_STAGE===key?'background:var(--btn-solid);color:var(--btn-text);border-color:var(--btn-solid)':''}"
      aria-pressed="${CRM_STAGE===key}" onclick="setCRMStage('${key}')">${esc(label + (key ? n(key) : ''))}</button>`).join('');
}

async function refreshCRMStageCounts() {
  try {
    const d = await api('/api/miniapp/uch/crm/pipeline');
    const by = {};
    (d.stages || []).forEach(s => { by[s.stage] = Number(s.count || 0); });
    by.__due = Number(d.overdue_now || 0);
    CRM_STAGE_COUNTS = by;
    renderCRMSummary(d.stages || [], by.__due);
  } catch (e) { return; }   // числа — подсказка у чипов, а не сам фильтр
  renderCRMStageBar();
}

function setCRMStage(key) {
  if (key !== '' && key !== '*' && key !== 'due' && !CRM_CARD_STAGES.some(([k]) => k === key)) return;
  clearTimeout(_crmTimer);
  CRM_STAGE = key;
  renderCRMStageBar();
  loadCRM(false);
}

function setCRMSort(v) {
  if (!['new', 'reminder', 'touched'].includes(v)) return;
  clearTimeout(_crmTimer);
  CRM_SORT = v;
  loadCRM(false);
}

// Срез «Клиентов» в параметры запроса — один разбор на список и на выгрузку:
// «вижу одно, выгружаю другое» появилось бы на первой же правке фильтра.
// stageKey — имя параметра этапа: у списка 'stage', у выгрузки 'crm_stage'.
function crmSliceParams(query, stageKey) {
  if (CRM_STAGE === '*') query.set('in_crm', '1');
  else if (CRM_STAGE === 'due') query.set('due', '1');
  else if (CRM_STAGE) query.set(stageKey, CRM_STAGE);
  return query;
}

// Выгрузка в таблицу ровно того среза клиентов, что на экране: этап, поиск,
// тег. В файле есть колонки сделки (этап, сумма, валюта, напоминание).
async function exportCRMSlice() {
  const query = crmSliceParams(new URLSearchParams(), 'crm_stage');
  if (CRM_QUERY) query.set('search', CRM_QUERY);
  if (CRM_TAG) query.set('tag', CRM_TAG);
  if (typeof UCH_EXPORT_CAP !== 'undefined' && CRM_TOTAL > UCH_EXPORT_CAP) {
    toast('⚠️ В срезе ' + num(CRM_TOTAL) + ' клиентов, за раз выгружается ' + num(UCH_EXPORT_CAP) + '. Сузьте фильтр.');
    return;
  }
  await openTicketLink('/api/miniapp/uch/export/csv?' + query.toString());
}

// Написать и позвонить — со своего телефона и своего Telegram: чат открывает
// сам Telegram по ссылке t.me, звонок — номеронабиратель. Ничего не уходит от
// имени чужих аккаунтов.
function crmClientPhone(c) {
  const p = Array.isArray(c.phones) ? c.phones[0] : (c.phone || '');
  const clean = String(p || '').replace(/[^\d+]/g, '');
  return clean.length >= 5 ? clean : '';
}

function crmOpenChat() {
  const u = String(crmClient?.contact?.username || '').replace(/^@+/, '');
  if (!/^[A-Za-z0-9_]{4,32}$/.test(u)) { toast('⚠️ У клиента нет ника в Telegram'); return; }
  const url = 'https://t.me/' + u;
  try { if (typeof tg !== 'undefined' && tg.openTelegramLink) { tg.openTelegramLink(url); return; } } catch (_) {}
  window.open(url, '_blank', 'noopener');
}

// Сводка воронки над списком: «сколько у меня в работе и на какие деньги».
// Суммы — по валютам: гривны с долларами в одно число не складываются.
// В работе — все этапы, кроме «Выиграно» и «Проиграно».
function crmMoney(byCur) {
  const parts = Object.entries(byCur || {}).filter(([, v]) => Number(v) > 0)
    .sort((a, b) => b[1] - a[1])
    .map(([c, v]) => Number(v).toLocaleString('ru-RU', {maximumFractionDigits: 0}) + ' ' + c);
  return parts.length ? parts.join(' + ') : '—';
}

function renderCRMSummary(stages, due) {
  const el = document.getElementById('crmSummary');
  if (!el) return;
  const open = {}, won = {};
  let openN = 0, wonN = 0;
  for (const s of stages) {
    const target = s.stage === 'won' ? won : (s.stage === 'lost' ? null : open);
    if (!target) continue;
    if (s.stage === 'won') wonN += Number(s.count || 0); else openN += Number(s.count || 0);
    for (const [c, v] of Object.entries(s.by_currency || {})) target[c] = (target[c] || 0) + Number(v || 0);
  }
  if (!openN && !wonN && !due) { el.innerHTML = ''; return; }
  const cell = (label, value, sub, tap) => `<button type="button" class="btn btn-s" style="flex:1 1 0;min-width:0;display:block;text-align:left;padding:8px 10px;white-space:normal" onclick="${tap}">
      <span style="display:block;font-size:var(--fs-xs);color:var(--hint)">${esc(label)}</span>
      <span style="display:block;font-weight:700;overflow-wrap:anywhere">${esc(value)}</span>
      <span style="display:block;font-size:var(--fs-xs);color:var(--hint);overflow-wrap:anywhere">${esc(sub)}</span></button>`;
  el.innerHTML = `<div style="display:flex;gap:6px">
    ${cell('В работе', num(openN) + ' сделок', crmMoney(open), "setCRMStage('*')")}
    ${cell('Выиграно', num(wonN), crmMoney(won), "setCRMStage('won')")}
    ${due ? cell('Просрочено', num(due), 'напоминаний', "setCRMStage('due')") : ''}
  </div>`;
}
