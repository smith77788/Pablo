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
    crmClient = {id, contact:d.contact, saving:false};
    renderCrmClient();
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
      <button class="btn btn-p" type="button" onclick="editCrmClient()">Редактировать</button>
      <button class="btn btn-s" type="button" onclick="openContactCRM('${escJs(id)}')">Сделка и напоминания</button>
    </div>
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
