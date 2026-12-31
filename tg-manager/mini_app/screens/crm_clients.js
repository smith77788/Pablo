// CRM works on the same owner-scoped contact as «Контакты»; no second client copy.
let crmClient = null;
let crmClientEpoch = 0;
const CRM_CLIENT_FIELDS = [
  ['first_name', 'Имя', 120], ['last_name', 'Фамилия', 120], ['username', 'Имя в Telegram', 64],
  ['company', 'Компания', 160], ['position', 'Должность', 160],
  ['phones', 'Телефоны (через запятую)', 500], ['emails', 'Почта (через запятую)', 500],
  ['tags', 'Теги (через запятую)', 500], ['notes', 'Заметка', 4000],
];

const crmEl = id => document.getElementById(id);

function crmClientIsVisible() {
  return crmEl('s-crm-client')?.classList.contains('show');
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
    toast('⚠️ Обновите список и откройте карточку снова');
    return;
  }
  const epoch = ++crmClientEpoch;
  crmClient = null;
  crmAct('look', 's-crm-client');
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
    crmAct('deal', crmClient);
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
  const at = [c.company, c.position].filter(Boolean).join(' · ') || (c.username ? '@'+c.username : '');
  txt('crmClientBody', `<div class="crm-client-card">
    <div class="crm-card-hero">${crmAct('ava', crmClientName(c), id)}
      <h2>${esc(crmClientName(c))}</h2>${at ? `<div class="crm-card-at">${esc(at)}</div>` : ''}
      <div id="crmCardSteps" style="width:100%">${crmAct('steps', crmClient.deal?.crm)}</div></div>
    <div class="crm-client-actions">
      ${c.username ? `<button class="btn btn-p" type="button" onclick="crmAct('chat')">Написать в Telegram</button>` : ''}
      ${crmAct('phone', c) ? `<a class="btn btn-s" href="tel:${esc(crmAct('phone', c))}">Позвонить</a>` : ''}
      <button class="btn ${c.username ? 'btn-s' : 'btn-p'}" type="button" onclick="editCrmClient()">Редактировать</button>
    </div>
    <div id="crmClientDeal" class="crm-deal">${crmAct('dealBlock', crmClient)}</div>
    ${fields.length ? '<dl>'+fields.map(([label,value])=>`<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join('')+'</dl>'
      : '<p style="color:var(--hint)">Контакты, теги и заметки — в настройках.</p>'}
    <div id="crmClientStatus" role="status" aria-live="polite"></div> <details><summary style="min-height:44px;padding:10px 0">Другие действия</summary> <button type="button" class="btn btn-s" onclick="crmAct('promiseAdd')">Добавить обещание</button> <button type="button" class="btn btn-s" onclick="crmAct('wishAdd')">Записать, что просил</button> <button type="button" class="btn btn-s" onclick="crmAct('promiseScan',this)">Найти обещания в переписке</button> <button type="button" class="btn btn-s" onclick="deleteCrmClient(this, this)">Удалить клиентскую карточку</button> </details> </div>`);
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
      role="status" aria-live="polite"></div> <button type="button" class="btn btn-s" id="crmClientReviewBtn"
      onclick="reviewCrmClient()" style="display:none;margin-top:8px">Сверить с актуальной карточкой</button>
    <div class="crm-client-actions"> <button type="submit" id="crmClientSaveBtn" class="btn btn-p">Сохранить</button> <button type="button" id="crmClientCancelBtn" class="btn btn-s" onclick="renderCrmClient()">Отмена</button> </div> </form>`);
}

async function saveCrmClient(event) {
  event.preventDefault();
  const state = crmClient;
  if (!state || state.saving || !crmClientIsVisible()) return;
  const status = crmEl('crmClientStatus');
  const save = crmEl('crmClientSaveBtn');
  const cancel = crmEl('crmClientCancelBtn');
  if (!status || !save || !cancel) return;
  const inputs = CRM_CLIENT_FIELDS.map(([key]) => [key, crmEl('crm-client-'+key)]);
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
      crmEl('crmClientStatus').textContent = 'Изменения сохранены';
    }
    loadCRM(false, true);
  } catch (e) {
    if (state === crmClient && crmClientIsVisible()) {
      status.textContent = e?.status === 409
        ? 'Ваш черновик на месте. Сверьте данные.'
        : errRu(e);
      if (e?.status === 409) crmEl('crmClientReviewBtn').style.display = '';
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
  const status = crmEl('crmClientStatus');
  const buttons = ['crmClientReviewBtn','crmClientSaveBtn','crmClientCancelBtn']
    .map(id => crmEl(id));
  if (!status || buttons.some(btn => !btn)) return;
  const original = state.contact;
  const fields = CRM_CLIENT_FIELDS.map(([key,label]) => [key,label,crmEl('crm-client-'+key)]);
  const draft = fields.map(([key,label,input])=>({
    key,label,value:input.value,
  })).filter(row=>row.value.trim()!==crmClientField(original,row.key).trim());
  state.saving = true;
  buttons.forEach(btn=>btn.disabled=true);
  fields.forEach(([, , input]) => input.readOnly = true);
  try {
    const data = await api('/api/miniapp/uch/contacts/'+state.id+'?view=crm-card', {cache:'no-store'});
    if (crmClient!==state || !crmClientIsVisible()) return;
    if (!data.contact) throw new Error('Карточка не обновилась');
    const overlap = draft.filter(row=>crmClientField(original,row.key)!==crmClientField(data.contact,row.key));
    state.contact = data.contact;
    state.saving = false;
    editCrmClient();
    for (const row of draft) crmEl('crm-client-'+row.key).value = row.value;
    crmEl('crmClientStatus').textContent = overlap.length
      ? 'Изменённые поля:\n'+overlap.map(row=>row.label+': '+(crmClientField(data.contact,row.key)||'пусто')).join('\n')+
        '\nСохранение заменит их.'
      : 'Проверьте правки в форме.';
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
      crmEl('crmClientStatus').textContent = errRu(e);
    }
  } finally { state.saving = false; button.disabled = false; }
}

// ── CRM: сделка в карточке, срез «Клиентов», сводка воронки ─────────────────
// ОДНА функция-диспетчер crmAct(действие, …) вместо двух десятков отдельных.
// Причина — первое открытие мини-аппа: каждое имя функции модуля попадает в
// карту ленивых кусков страницы, а верхнеуровневые const/let — в саму
// страницу. Бюджет первого открытия (tests/test_miniapp_lazy.py) стоял
// впритык, и 24 имени этого модуля вывели его за потолок. Помощники живут
// внутри замыкания и создаются при первом вызове.
//
// Что умеет:
// * сделка в карточке клиента: этап, сумма, напоминание, журнал касаний
//   (раньше — отдельный экран за кнопкой «Сделка и напоминания»);
// * строка сделки в списках «Клиентов» и «Контактов» ('row');
// * срез «Клиентов»: все / в воронке / просрочено / этап, порядок, выгрузка;
// * сводка воронки: в работе, выиграно, просрочено — суммы по валютам;
// * «Написать в Telegram» (ссылка t.me в своём Telegram) и «Позвонить».
function crmAct(op, a, b) {
  // Набор помощников живёт в window, а не в let модуля: верхнеуровневое
  // объявление легло бы в страницу первого открытия.
  const kit = window.crmKitV || (window.crmKitV = build());
  return kit[op](a, b);

  function build() {
  const STAGES = [['lead','Лид'], ['contact','Контакт'], ['proposal','Предложение'],
    ['negotiation','Переговоры'], ['won','Выиграно'], ['lost','Проиграно']];
  const TONE = {lead:'b-bl', contact:'b-pu', proposal:'b-or', negotiation:'b-or', won:'b-gr', lost:'b-rd'};
  const st = {stage:'', sort:'new', counts:null};   // срез «Клиентов»
  const label = k => (STAGES.find(([x]) => x === k) || [k, k])[1];
  const isStage = k => STAGES.some(([x]) => x === k);
  const hint = t => '<p style="color:var(--hint)">' + esc(t) + '</p>';
  const visible = state => state && state === crmClient && crmClientIsVisible();
  const exactMoney = v => (typeof v==='number' || typeof v==='string') && /^\d{1,12}(?:\.\d{1,2})?$/.test(v);
  const dealUrl = state => '/api/miniapp/uch/contacts/'+state.id+'/crm';

  // Строка сделки в списке. Пустая строка — человек не в воронке.
  function row(crm) {
    if (!crm) return '';
    const parts = [`<span class="badge ${TONE[crm.stage]||'b-gy'}">${esc(crm.stage_label||crm.stage||'')}</span>`];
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

  // ── Сделка в карточке клиента ──
  // Грузится отдельно и НЕ держит карточку: имя и контакты видны сразу.
  const accepted = scope => !!scope?.proof && scope.proof===_deviceProof &&
    !!scope.token && scope===_editorAuth();

  async function deal(state, isCurrent) {
    if (!state || state!==crmClient) return;
    const origin=state.dealScope ||= _editorAuth();
    const live=()=>visible(state) && accepted(origin) && (!isCurrent || isCurrent());
    if (!live()) return;
    state.dealError = null;
    try {
      const d = await api(dealUrl(state),{editorScope:origin,editorActive:live});
      if (!live()) return;
      state.deal = {crm: d.crm || null, activity: d.activity || [], history: d.history || [],
        promises: d.promises || [], wishes: d.wishes || [], economics: d.economics || null, currency: d.currency_default || null,
        pacts: d.pacts || [], pactSend: !!d.pact_send, pactWord: d.pact_word || '', profile: d.shared_profile || null,
        fromChat: d.from_chat || null, showcase: d.showcase_url || null};
    } catch (e) {
      if (!live()) return;
      state.dealError = errRu(e);
    }
    const el = crmEl('crmClientDeal');
    if (el) el.innerHTML = dealBlock(state);   // нет блока — открыта форма правки
    const path = crmEl('crmCardSteps');
    if (path) path.innerHTML = steps(state.deal?.crm);
  }

  // Применить подсказку «Из переписки»: этап и сумма одной записью, причина
  // проигрыша — заметкой в журнал, «вернуться позже» — напоминанием. Клиенту
  // ничего не уходит.
  async function applyChat(btn) {
    const state = crmClient, evidence = state?.deal?.fromChat, s = evidence?.suggestion;
    const scope = state?.dealScope, nav = STACK_REV;
    const current = () => nextActive(state,scope,nav);
    const active = () => current() && state.deal?.fromChat===evidence && btn?.isConnected;
    if (!s || !active() || state.dealBusy) return;
    // NUMERIC(14,2) must be able to store the exact proposed amount.
    const {stage, deal_value:value, currency} = s;
    if (value && !exactMoney(value)) return toast('Укажите сумму вручную.');
    const body = {stage};
    if (value) body.deal_value=value;
    if (value && currency) body.currency=currency;
    const write = async (path, data) => {
      if (!active()) throw Error();
      const receipt = await api(dealUrl(state)+path,{method:'POST',body:JSON.stringify(data),
        editorScope:scope,editorActive:active,noAuthReplay:true});
      if (!active() || receipt?.ok!==true) throw Error('Нет подтверждения');
      return receipt;
    };
    let followup;
    state.dealBusy = btn.disabled = true;
    try {
      const {crm:row} = await write('',body);
      if (!active()) return;
      if (!row || row.contact_id!==state.id || row.stage!==stage ||
          (value && (!exactMoney(row.deal_value) || +row.deal_value!==+value)) ||
          (body.currency && row.currency!==body.currency)) {
        throw Error('Данные сделки не совпали');
      }
      followup='дальнейшее действие';
      if (stage==='lost' && s.reason) {
        followup='заметка';
        await write('/activity',{type:'note',description:'Проиграно: '+s.reason});
        // Та же причина — в колонку сделки, а не только в журнал касаний.
        // Недельная сводка и разбор на доске читают колонку: причина,
        // живущая лишь строкой в журнале, в них не попадёт, и два места
        // ответят на один вопрос по-разному.
        followup='причина проигрыша';
        await api('/api/miniapp/uch/contacts/'+state.id+'/crm/lost_reason',
          {method:'PUT', body:JSON.stringify({reason:s.reason}),
           editorScope:scope, editorActive:active, noAuthReplay:true});
      }
      if (s.remind_days && active()) {
        followup='напоминание';
        await write('/reminder',{remind_at:reminderAt(s.remind_days).toISOString(),text:'Вернуться к клиенту: расстались на хорошей ноте'});
      }
      if (active()) toast('Этап: '+oneOf(s.stage_label, label(stage), 'сохранён'));
    } catch(e) {
      if (active()) toast(followup ? 'Этап сохранён. Не подтверждено: '+followup : 'Сделка не подтверждена: '+errRu(e));
    } finally {
      try {
        if (followup && current()) {
          // Consume only this advice; keep other evidence visible on a refresh failure.
          if (active()) evidence.suggestion=null;
          await deal(state,current);
          if (current()) {loadCRM(false); counts();}
        }
      } finally {
        state.dealBusy=false;
        if (btn.isConnected) btn.disabled=false;
      }
    }
  }

  function dealHtml(deal) {
    const crm = deal.crm;
    const stage = crm && crm.stage;
    const cur = (crm && crm.currency) || deal.currency || 'RUB';
    const curOpts = (typeof CRM_CURRENCIES !== 'undefined' ? CRM_CURRENCIES : ['RUB','USD','EUR','UAH'])
      .map(c => `<option value="${esc(c)}"${c===cur?' selected':''}>${esc(c)}</option>`).join('');
    const rem = crm && crm.next_reminder_at ? new Date(crm.next_reminder_at) : null;
    const remOk = rem && !isNaN(rem);
    const late = remOk && rem < new Date();
    // Лента ограничена сервером и десятью видимыми строками. Отсутствие
    // даты не означает Unix epoch; неизвестные события не образуют паузу.
    const when = x => {
      const raw = x.created_at ?? x.changed_at;
      if (typeof raw !== 'string' || !/^\d{4}-\d{2}-\d{2}[T ](?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(raw)) return null;
      const day = raw.slice(0,10), ms = Date.parse(raw.replace(' ','T'));
      if (!Number.isFinite(ms) || !Number.isFinite(Date.parse(day)) ||
          new Date(day+'T00:00:00Z').toISOString().slice(0,10)!==day) return null;
      return ms;
    };
    const acts = [...(deal.activity || []),
      ...(deal.history || []).map(h => ({activity_label: 'Этап: ' + (h.from_label ? h.from_label + ' → ' : '')
        + oneOf(h.to_label, h.to_stage, 'этап не назван'),
        created_at: h.changed_at}))]
      .map(x=>({...x,ts:when(x)}))
      .sort((x,y)=>x.ts===null?(y.ts===null?0:1):y.ts===null?-1:y.ts-x.ts);
    const shown=acts.slice(0, 10), unknown=acts.some(x=>x.ts===null);
    const DAY=864e5, gap=i=>(shown[i].ts-shown[i+1].ts)/DAY;
    let top=-1;
    if (!unknown) for(let i=0;i<shown.length-1;i++) if(gap(i)>=3&&(top<0||gap(i)>gap(top))) top=i;
    const detail=unknown?'Недостаточно дат для расчёта интервалов.':shown.length>1
      ? `По показанным событиям: ${Math.round((shown[0].ts-shown[shown.length-1].ts)/DAY)} дн., шагов: ${shown.length}`+
        (top>=0?`. Самый длинный интервал: ${Math.round(gap(top))} дн. после «${esc(shown[top+1].activity_label||shown[top+1].activity_type||'')}»`:''):'';
    const path=detail?`<p class="crm-path" style="color:var(--hint);margin:8px 0 0">${detail}</p>`:'';
    const pause=i=>!unknown&&i<shown.length-1&&gap(i)>=3?`<li class="crm-pause${i===top?' crm-pause-top':''}" style="padding:4px 0;color:var(--hint);font-size:var(--fs-xs)">⏸ интервал ${Math.round(gap(i))} дн.</li>`:'';
    return `${chatHtml(deal.fromChat)}
      <div id="crmNextStep" style="margin:12px 0 4px"> <button type="button" class="btn btn-s" style="width:100%;min-height:44px" onclick="crmAct('next',this)">✨ Что сделать дальше</button> </div>
      ${profileHtml(deal.profile)}
      ${pactsHtml(deal.pacts || [], deal.pactSend, deal.pactWord)}
      ${promisesHtml(deal.promises || [])}
      ${wishesHtml(deal.wishes || [])}
      <div id="crmOffer"><button type="button" class="btn btn-s" style="width:100%;min-height:44px;margin-top:10px" onclick="crmAct('offer',this)">📄 Сравнить с чужим КП</button></div>
      ${deal.showcase ? `<button type="button" class="btn btn-s" style="width:100%;min-height:44px;margin-top:10px" onclick="copyText('${escJs(deal.showcase)}')">🛍 Скопировать витрину для клиента</button>` : ''}
      <h3 style="margin:14px 0 6px;font-size:var(--fs-lg)">Сделка</h3>
      ${econ(deal.economics)}
      ${crm ? '' : '<p style="color:var(--hint);margin:0 0 8px">Выберите этап воронки для клиента.</p>'}
      <div role="group" aria-label="Этап воронки" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
        ${STAGES.map(([k,v]) => `<button type="button" class="btn btn-s" style="min-height:40px;padding:6px 12px;${stage===k?'background:var(--btn-solid);color:var(--btn-text);border-color:var(--btn-solid)':''}"
          aria-pressed="${stage===k}" onclick="crmAct('stage','${k}',this)">${v}</button>`).join('')}
      </div> <label for="crmCardValue" style="font-size:var(--fs-sm);color:var(--hint)">Сумма сделки</label>
      <div style="display:flex;gap:6px;margin:4px 0 12px"> <input id="crmCardValue" type="number" inputmode="decimal" min="0" step="any" value="${crm ? Number(crm.deal_value||0) : ''}" placeholder="0" class="inp" style="flex:1;min-width:0"> <select id="crmCardCurrency" aria-label="Валюта" class="inp" style="flex:0 0 auto;width:auto">${curOpts}</select> <button type="button" class="btn btn-s" onclick="crmAct('value',this)">Сохранить</button> </div> <div style="font-size:var(--fs-sm);color:var(--hint)">Напоминание</div>
      ${remOk ? `<div style="margin:4px 0 6px;padding:8px 12px;border-radius:8px;background:${late?'rgba(239,68,68,.12)':'rgba(251,191,36,.1)'}">⏰ ${late?'Просрочено: ':''}${esc(rem.toLocaleString('ru-RU',{day:'numeric',month:'long',hour:'2-digit',minute:'2-digit'}))}${crm.next_reminder_text?' · '+esc(crm.next_reminder_text):''}</div>` : ''}
      <div class="preset-row" style="margin:6px 0"> <span class="chip" role="button" tabindex="0" onclick="crmAct('quick',1)">Завтра 10:00</span> <span class="chip" role="button" tabindex="0" onclick="crmAct('quick',3)">Через 3 дня</span> <span class="chip" role="button" tabindex="0" onclick="crmAct('quick',7)">Через неделю</span> </div> <input id="crmCardRemindAt" type="datetime-local" class="inp" aria-label="Дата и время напоминания" style="margin-bottom:6px"> <input id="crmCardRemindText" class="inp" placeholder="О чём напомнить" maxlength="300" value="${esc((crm && crm.next_reminder_text)||'')}" style="margin-bottom:6px"> <div class="crm-client-actions" style="margin-top:4px"> <button type="button" class="btn btn-s" onclick="crmAct('remind',this)">Поставить напоминание</button>
        ${remOk ? '<button type="button" class="btn btn-s" onclick="crmAct(\'unremind\',this)">Снять напоминание</button>' : ''}
      </div> <h3 style="margin:14px 0 6px;font-size:var(--fs-lg)">История</h3> <button type="button" class="btn btn-s" style="width:100%;min-height:44px" onclick="crmAct('touch',this)">Отметить касание</button>
      ${acts.length ? path + '<ul style="list-style:none;padding:0;margin:8px 0 0">'+shown.map((x, i) => `<li style="padding:8px 0;border-bottom:1px solid var(--sep)"> <b>${esc(x.activity_label||x.activity_type||'')}</b>${x.description?' · '+esc(x.description):''}
        <div style="color:var(--hint);font-size:var(--fs-xs)">${x.ts===null?'Дата неизвестна':esc(dt(new Date(x.ts).toISOString(), {day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}))}</div></li>` + pause(i)).join('')+'</ul>'
        : '<p style="color:var(--hint);margin:8px 0 0">Касаний пока нет.</p>'}`;
  }

  // Договорённости (services/deal_pacts): фраза из чата → условия с цитатой.
  // «Зафиксировать» делает из неё обещания с напоминаниями; «Отправить
  // клиенту» — кнопки «Верно / Не так» от бота, только если включено.
  // Профиль, который клиент сам открыл этому бизнесу (services/client_profile).
  function profileHtml(pr) {
    if (!pr || !(pr.fields || []).length) return '';
    return `<h3 style="margin:14px 0 6px;font-size:var(--fs-lg)">Профиль клиента</h3>
      <div class="hint" style="margin:0 0 6px">Клиент открыл его вам сам и может закрыть в любой момент.</div>` +
      pr.fields.map(f => `<div><span class="hint">${esc(f.label)}:</span> ${esc(f.value)}</div>`).join('');
  }

  function pactsHtml(list, canSend, word) {
    // Подтверждённая обеими сторонами уже стоит в обещаниях ниже — без дубля.
    list = list.filter(p => p.status !== 'agreed');
    if (!list.length) return word ? `<div class="hint" style="margin:14px 0 0">🤝 ${esc(word)}</div>` : '';
    const ST = {proposed: 'Похоже, договорились', confirmed: 'Зафиксировано', sent: 'Ждёт подтверждения клиента',
      agreed: 'Подтверждено обеими сторонами', declined: 'Клиент пишет, что не так'};
    const TONE = {agreed: 'b-gr', declined: 'b-rd', sent: 'b-or', confirmed: 'b-bl', proposed: 'b-gy'};
    return `<h3 style="margin:14px 0 6px;font-size:var(--fs-lg)">Договорённости</h3>` +
      (word ? `<div class="hint" style="margin:0 0 8px">🤝 ${esc(word)}</div>` : '') + list.map(p => `
      <div style="padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius);margin-bottom:8px">
        <span class="badge ${TONE[p.status] || 'b-gy'}">${esc(ST[p.status] || p.status)}</span>
        <div style="font-weight:700;margin:6px 0 2px">${esc(p.summary || 'Условия не распознаны')}</div>
        <div style="padding:4px 8px;border-left:3px solid var(--border);color:var(--hint);font-size:var(--fs-sm)">«${esc(p.quote || '')}»</div>
        ${p.status === 'proposed' ? `<div class="crm-client-actions" style="margin:8px 0 0">
          <button type="button" class="btn btn-p" onclick="crmAct('pact','${Number(p.id)}:confirm',this)">Зафиксировать</button>
          <button type="button" class="btn btn-s" onclick="crmAct('pact','${Number(p.id)}:dismiss',this)">Не то</button></div>` : ''}
        ${p.status === 'confirmed' && canSend ? `<div class="crm-client-actions" style="margin:8px 0 0">
          <button type="button" class="btn btn-s" onclick="crmAct('pact','${Number(p.id)}:send',this)">Отправить клиенту на подтверждение</button></div>` : ''}
      </div>`).join('');
  }

  async function pact(arg, btn) {
    const [id, action] = String(arg || '').split(':');
    if (!/^\d+$/.test(id) || !['confirm', 'dismiss', 'send'].includes(action)) return;
    if (action === 'send' && !(await askConfirm('Отправить клиенту условия с кнопками «Верно» и «Не так»?'))) return;
    const done = {confirm: 'Зафиксировано, напоминания поставлены', dismiss: 'Убрано', send: 'Отправлено клиенту'}[action];
    return send('/crm/pacts/' + id, {action}, btn, done);
  }

  // «Из переписки» (services/crm_evidence): что следует для сделки и факты,
  // каждый с цитатой и временем. Нет цитаты — нет вывода. Применяет владелец.
  function chatHtml(e) {
    if (!e) return '';
    const who = w => w === 'client' ? 'Клиент' : 'Мы';
    const at = x => { const d = new Date(x); return isNaN(d) ? '' : d.toLocaleString('ru-RU', {day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'}); };
    const quote = q => `<div style="margin:4px 0 0;padding:4px 8px;border-left:3px solid var(--border);color:var(--hint);font-size:var(--fs-sm)">
        ${esc(who(q.who))}, ${esc(at(q.at))}: «${esc(q.quote)}»</div>`;
    const s = e.suggestion;
    const money = s && s.deal_value ? ', ' + esc(Number(s.deal_value).toLocaleString('ru-RU', {maximumFractionDigits: 2}) + (s.currency ? ' ' + s.currency : '')) : '';
    const sug = s ? `<div style="font-size:var(--fs-xs);color:var(--hint)">Похоже по переписке</div> <div style="font-weight:700;margin:2px 0">${esc(s.stage_label || '')}${s.reason ? ': ' + esc(s.reason) : ''}${money}</div>
        ${s.why ? `<div style="color:var(--hint);font-size:var(--fs-sm)">${esc(s.why)}</div>` : ''}
        ${(s.evidence || []).map(quote).join('')}
        <div class="crm-client-actions" style="margin:8px 0 4px"> <button type="button" class="btn btn-p" onclick="crmAct('applyChat',this)">Применить${s.remind_days ? ' и напомнить через ' + num(s.remind_days) + ' дн.' : ''}</button> </div>` : '';
    const facts = (e.facts || []).map(f => `<li style="padding:6px 0;border-bottom:1px solid var(--sep)"> <b>${esc(f.label)}</b>${quote(f)}</li>`).join('');
    return `<div style="margin:12px 0 4px;padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius)"> <div style="font-weight:700;margin-bottom:4px">Из переписки</div>
        ${sug}
        ${facts ? `<details${s ? '' : ' open'}><summary style="cursor:pointer;color:var(--hint);font-size:var(--fs-sm)">Факты с цитатами</summary> <ul style="list-style:none;padding:0;margin:4px 0 0">${facts}</ul></details>` : ''}
      </div>`;
  }

  // Клиент в минусе: время команды дороже, чем он принёс или может принести.
  // Строка есть, только когда это так и задана цена минуты (настройки CRM).
  function econ(e) {
    if (!e || !e.losing) return '';
    const m = v => Number(v || 0).toLocaleString('ru-RU', {maximumFractionDigits: 0}) + ' ' + (e.currency || '');
    const tail = !e.stage ? ', а сделки нет' : e.stage === 'lost' ? ', а сделка проиграна'
      : e.stage === 'won' ? ', а принёс ' + m(e.revenue) : ' — больше суммы сделки ' + m(e.revenue);
    return `<div style="margin:0 0 8px;padding:8px 12px;border-radius:8px;background:rgba(239,68,68,.1);font-size:var(--fs-sm)">
      Клиент обходится ≈ ${esc(m(e.cost))}${esc(tail)}. ${num(e.replies)} ответов команды за ${num(e.days)} дн.</div>`;
  }

  function dealBlock(state) {
    const d=state.deal;
    if (state.dealError) return errHtml(state.dealError,"crmAct('deal',crmClient)") +
      (d?.fromChat && accepted(state.dealScope) ? chatHtml({facts:d.fromChat.facts}) : '');
    return d ? dealHtml(d) : hint('Загрузка сделки…');
  }

  // ── Обещания ──
  // Блок появляется, только когда обещания есть: пустой не рисуется.
  // Нарушенные — сверху и красным; «проверьте» — ИИ не уверен в разборе.
  // Одна кнопка на строку, остальные действия — в её меню.
  function promisesHtml(list) {
    const open = list.filter(p => p.status === 'open' || p.status === 'check');
    const closed = list.filter(p => p.status === 'done').slice(0, 3);
    if (!open.length && !closed.length) return '';
    const fmt = iso => {
      const d = iso ? new Date(iso) : null;
      return d && !isNaN(d) ? d.toLocaleDateString('ru-RU', {weekday:'short', day:'numeric', month:'short'}) : '';
    };
    const line = p => {
      const due = fmt(p.due_at);
      const tone = p.broken ? (p.who === 'us' ? 'var(--red)' : 'var(--orange, #f59e0b)') : 'var(--hint)';
      const tail = p.status === 'check' ? 'проверьте' : p.broken ? 'срок прошёл' + (due ? ', ' + due : '')
        : due ? 'до ' + due : 'без срока';
      return `<li style="display:flex;gap:8px;align-items:center;padding:6px 0;border-bottom:1px solid var(--sep)"> <div style="flex:1;min-width:0"><b>${esc(p.who_label)}:</b> ${esc(p.text)}
          <div style="font-size:var(--fs-xs);color:${tone}"${p.quote ? ' title="' + esc(p.quote) + '"' : ''}>${esc(tail)}</div></div> <button type="button" class="btn btn-s" style="min-height:40px;padding:6px 10px" aria-label="Действия с обещанием"
          onclick="crmAct('promise',${Number(p.id)},this)">${p.status === 'check' ? 'Проверить' : '⋯'}</button></li>`;
    };
    return `<h3 style="margin:14px 0 6px;font-size:var(--fs-lg)">Обещания</h3> <ul style="list-style:none;padding:0;margin:0">${open.map(line).join('')}</ul>
      ${closed.length ? '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:4px">Выполнено: ' + closed.map(p => esc(p.text)).join('; ') + '</div>' : ''}`;
  }

  // Просил, а у вас нет: строка на желание, только если они есть. «Ждёт
  // сообщения» — клиент сам просил сообщить; написать можно из чата клиента.
  function wishesHtml(list) {
    if (!list.length) return '';
    return `<h3 style="margin:14px 0 6px;font-size:var(--fs-lg)">Просил, а у вас нет</h3> <ul style="list-style:none;padding:0;margin:0">${list.map(w => `<li style="display:flex;gap:8px;align-items:center;padding:6px 0;border-bottom:1px solid var(--sep)"> <div style="flex:1;min-width:0">${esc(w.item)}${w.want_price ? ' · хочет за ' + esc(exactNum(w.want_price)) : ''}
          <div style="font-size:var(--fs-xs);color:var(--hint)">${esc(w.kind_label)}${w.notify ? ' · ждёт сообщения' : ''}</div></div> <button type="button" class="btn btn-s" style="min-height:40px;padding:6px 10px" aria-label="Действия с желанием"
          onclick="crmAct('wish',${Number(w.id)},this)">⋯</button></li>`).join('')}</ul>`;
  }

  // «Появилось»: одно сообщение всем, кто ждёт товар и просил сообщить, через
  // бота, которому клиент писал (services/crm_wish_notify). Уходит только после
  // «Отправить» с числом получателей.
  async function wishTell(item, state) {
    const u = '/api/miniapp/uch/crm/wish-notify';
    try {
      const p = await api(u + '?item=' + encodeURIComponent(item));
      // Три разных «никому не уйдёт»: нечем писать, никто не просил, или
      // товар уже закрыт. Один общий ответ на все три врал бы владельцу.
      // Не «ещё трое», а кто именно: догонять их владельцу придётся руками
      // из своего Telegram, и для этого нужны имена.
      const lost = p.unreachable
        ? '. Писать нечем (' + p.unreachable + '): ' + (p.unreachable_who || 'без имени')
        : '';
      if (!p.recipients) return toast(p.unreachable
        ? 'Писать нечем: ' + (p.unreachable_who || 'эти клиенты не писали вашему боту')
        : 'Сообщить об этом товаре никто не просил');
      const text = await askPrompt('Сообщение для ' + p.recipients + ' — ждут «' + item + '»'
        + lost, {multiline: true, value: p.draft});
      if (!text || !text.trim()) return;
      let n = p.recipients;
      if (n > 1) { n = parseInt(await askPrompt('Сколько штук? Напишем первым по очереди', {value: String(n)}), 10); if (!(n > 0)) return; n = Math.min(n, p.recipients); }
      if (await askChoice('Отправить ' + n + ' клиентам?', [{value: '1', label: 'Отправить'}]) !== '1') return;
      const r = await api(u, {method: 'POST', body: JSON.stringify({item, text, places: n})});
      toast('Отправлено: ' + r.sent + (r.failed ? ', не дошло: ' + r.failed : '') + (r.waiting ? ', ждут дальше: ' + r.waiting : ''));
      if (state === crmClient) await deal(state);
      if (state) counts();
    } catch (e) { toast('⚠️ ' + errRu(e)); }
  }

  async function wish(id, btn) {
    const state = crmClient;
    const w = (state?.deal?.wishes || []).find(x => x.id === id);
    if (!w || state.dealBusy) return;
    const v = await askChoice(w.item, [...(w.notify ? [{value: 'tell', label: '📣 Появилось: написать всем, кто ждёт'}] : []),
      {value: 'done', label: '✅ Сообщили или купил'}, {value: 'dropped', label: 'Убрать: неактуально'}]);
    if (v === 'tell') return wishTell(w.item, state);
    if (!v || state !== crmClient) return;
    state.dealBusy = true;
    if (btn) btn.disabled = true;
    try {
      await api('/api/miniapp/uch/crm/wishes/' + id, {method: 'POST', body: JSON.stringify({status: v})});
      toast(v === 'done' ? 'Отмечено' : 'Убрано');
      if (state === crmClient) { state.dealBusy = false; await deal(state); }
      counts();
    } catch (e) {
      if (visible(state)) toast('⚠️ ' + errRu(e));
    } finally {
      state.dealBusy = false;
      if (btn && btn.isConnected) btn.disabled = false;
    }
  }

  async function promise(id, btn) {
    const state = crmClient;
    const p = (state?.deal?.promises || []).find(x => x.id === id);
    if (!p || state.dealBusy) return;
    const opts = [
      ...(p.status === 'check' ? [{value:'open', label:'Следить за сроком'}] : []),
      {value:'done', label:'✅ Выполнено'}, {value:'cancelled', label:'Убрать: не обещание или отменено'},
    ];
    const v = await askChoice(p.who_label + ': ' + p.text, opts);
    if (!v || state !== crmClient) return;
    if (state.dealBusy) return;
    state.dealBusy = true;
    if (btn) btn.disabled = true;
    try {
      await api('/api/miniapp/uch/crm/promises/' + id, {method:'POST', body:JSON.stringify({status:v})});
      toast(v === 'done' ? 'Отмечено выполненным' : v === 'open' ? 'Слежу за сроком' : 'Обещание убрано');
      if (state === crmClient) { state.dealBusy = false; await deal(state); }
      loadCRM(false);
      counts();
    } catch (e) {
      if (visible(state)) toast('⚠️ ' + errRu(e));
    } finally {
      state.dealBusy = false;
      if (btn && btn.isConnected) btn.disabled = false;
    }
  }

  async function promiseAdd() {
    const state = crmClient;
    if (!state || state.dealBusy) return;
    const who = await askChoice('Кто обещал?', [{value:'us', label:'Мы'}, {value:'client', label:'Клиент'}]);
    if (!who || state !== crmClient) return;
    const text = await askPrompt('Что обещано?', {placeholder: who === 'us' ? 'например, прислать счёт' : 'например, оплатить заказ'});
    if (!text || !text.trim() || state !== crmClient) return;
    const days = await askChoice('К какому сроку?', [
      {value:'0', label:'Сегодня'}, {value:'1', label:'Завтра'}, {value:'3', label:'Через 3 дня'},
      {value:'7', label:'Через неделю'}, {value:'-', label:'Без срока'},
    ]);
    if (!days || state !== crmClient) return;
    let due = null;
    if (days !== '-') {
      const d = new Date();
      d.setDate(d.getDate() + Number(days));
      d.setHours(23, 59, 0, 0);
      due = d.toISOString();
    }
    return send('/crm/promises', {who, text: text.trim(), due_at: due}, null, 'Обещание добавлено');
  }

  // Желание руками: товар, названный в звонке или на встрече, разбор
  // переписки не увидит никогда. Товар приводится к тому же виду, что и у
  // разбора (services/crm_promises.wish_item), иначе спрос разошёлся бы на
  // две строки, а «Появилось» нашло бы половину ждущих.
  async function wishAdd() {
    const state = crmClient;
    if (!state || state.dealBusy) return;
    const item = await askPrompt('Что просил клиент?', {placeholder: 'например, синее платье M'});
    if (!item || item.trim().length < 2 || state !== crmClient) return;
    const kind = await askChoice('Почему не продали?', [
      {value: 'missing', label: 'Нет в наличии'}, {value: 'variant', label: 'Нет такого варианта'},
      {value: 'price', label: 'Дорого'}, {value: 'other', label: 'Другое'},
    ]);
    if (!kind || state !== crmClient) return;
    let price = null;
    if (kind === 'price') {
      const p = await askPrompt('За сколько готов купить? Можно пропустить', {placeholder: 'например, 4500'});
      if (state !== crmClient) return;
      if (p && p.trim()) {
        price = parseFloat(p.replace(',', '.'));
        if (!isFinite(price) || price <= 0) { toast('⚠️ Введите сумму числом'); return; }
      }
    }
    const tell = await askChoice('Сообщить ему, когда появится?', [
      {value: 'yes', label: 'Да, просил сообщить'}, {value: 'no', label: 'Не просил'},
    ]);
    if (!tell || state !== crmClient) return;
    return send('/crm/wishes', {item: item.trim(), kind, want_price: price, notify: tell === 'yes'},
      null, 'Записано');
  }

  // Разбор переписки с ботом, релеем и Хранилищем за 7 дней — по просьбе
  // владельца. Фон делает то же для свежих диалогов бота сам.
  async function promiseScan(btn) {
    const state = crmClient;
    if (!state || state.dealBusy) return;
    state.dealBusy = true;
    if (btn) { btn.disabled = true; btn.textContent = 'Поиск…'; }
    try {
      const r = await api('/api/miniapp/uch/contacts/' + state.id + '/crm/promises/scan', {method:'POST', body:'{}'});
      toast(r.added ? 'Новых обещаний: ' + num(r.added) : (r.note || 'Новых обещаний не нашлось'));
      if (state === crmClient) { state.dealBusy = false; await deal(state); }
      counts();
    } catch (e) {
      if (visible(state)) toast('⚠️ ' + errRu(e));
    } finally {
      state.dealBusy = false;
      if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = 'Найти обещания в переписке'; }
    }
  }

  // Одно действие над сделкой за раз: двойной тап не шлёт два запроса, а ответ
  // для карточки, с которой уже ушли, ничего не перерисовывает.
  async function send(path, body, button, done) {
    const state = crmClient;
    if (!state || state.dealBusy) return;
    state.dealBusy = true;
    if (button) button.disabled = true;
    try {
      await api('/api/miniapp/uch/contacts/'+state.id+path, {method:'POST', body:JSON.stringify(body)});
      if (done) toast(done);
      if (state === crmClient) { state.dealBusy = false; await deal(state); }
      loadCRM(false);
      counts();
    } catch (e) {
      if (visible(state)) toast('⚠️ '+errRu(e));
    } finally {
      state.dealBusy = false;
      if (button && button.isConnected) button.disabled = false;
    }
  }

  function remind(button) {
    const raw = crmEl('crmCardRemindAt')?.value;
    if (!raw) { toast('⚠️ Выберите дату или время из подсказок'); return; }
    const at = new Date(raw);
    if (isNaN(at)) { toast('⚠️ Некорректная дата'); return; }
    const text = (crmEl('crmCardRemindText')?.value || '').trim();
    // Время с телефона — местное; на сервер уходит UTC, иначе напоминание
    // сдвинулось бы на часовой пояс владельца.
    return send('/crm/reminder', {remind_at: at.toISOString(), text}, button, 'Напоминание поставлено');
  }

  async function touch(button) {
    const state = crmClient;
    if (!state || state.dealBusy) return;
    const kind = await askChoice('Что было?', [
      {value:'call', label:'📞 Звонок'}, {value:'message', label:'✉️ Сообщение'},
      {value:'meeting', label:'🤝 Встреча'}, {value:'note', label:'📝 Заметка'},
      {value:'deal', label:'💼 Сделка'}, {value:'task', label:'✅ Задача'},
    ]);
    if (!kind || state !== crmClient) return;
    const desc = await askPrompt('О чём коротко?', {placeholder:'Например, созвон в пятницу'});
    if (desc === null || state !== crmClient) return;
    return send('/crm/activity', {type:kind, description:(desc||'').trim()}, button, 'Касание отмечено');
  }

  // «Проиграно» — с причиной: без неё через месяц не понять, что чинить —
  // цену, скорость ответа или самих клиентов. Причина ложится заметкой в
  // журнал касаний, рядом со сменой этапа.
  async function lost(btn) {
    const state = crmClient;
    if (!state || state.dealBusy) return;
    const why = await askChoice('Почему проиграно?', [
      'Дорого', 'Выбрал другого', 'Не отвечает', 'Неактуально', 'Другое',
    ].map(v => ({value: v, label: v})));
    if (!why || state !== crmClient) return;
    let reason = why;
    if (why === 'Другое') {
      const t = await askPrompt('Причина коротко', {placeholder: 'Например, выбрал конкурента'});
      if (t === null || state !== crmClient) return;
      reason = (t || '').trim() || why;
    }
    await send('/crm', {stage: 'lost'}, btn, null);
    if (state === crmClient && state.deal?.crm?.stage === 'lost') {
      await send('/crm/activity', {type: 'note', description: 'Проиграно: ' + reason}, null, 'Этап: Проиграно');
      // И в колонку: по ней считают недельная сводка и разбор на доске.
      try {
        await api('/api/miniapp/uch/contacts/' + state.id + '/crm/lost_reason',
          {method: 'PUT', body: JSON.stringify({reason: reason})});
      } catch (e) {
        // Этап и заметка уже сохранены — молчать о половине нельзя.
        if (visible(state)) toast('⚠️ Причина не попала в разбор: ' + errRu(e));
      }
    }
  }

  // «Что сделать дальше»: ИИ читает этап, касания, историю и переписку с ботом
  // и предлагает одно действие с готовым текстом. Клиенту ничего не уходит:
  // текст можно скопировать или открыть чат в своём Telegram.
  const nextActive = (state, scope, nav) => visible(state) && nav===STACK_REV &&
    STACK.at(-1)==='s-crm-client' && accepted(scope);

  // Что подсказка прочитала, по источникам: основной аккаунт (Хранилище),
  // аккаунты флота (с «Столом лидов») и боты. Ноль — честно сказать, что
  // судили только по карточке.
  // Разбор чужого КП (services/crm_offer_compare): без ИИ, текст не сохраняется.
  async function offer(btn) {
    const text = await askPrompt('Вставьте текст чужого предложения: строки «товар — цена»', {multiline: true});
    if (!text || !text.trim()) return;
    btn.disabled = true;
    try {
      const r = await api('/api/miniapp/crm/tools/offer', {method: 'POST', body: JSON.stringify({text})});
      const box = crmEl('crmOffer');
      if (!box) return;
      const items = (r.rows || []).map(x =>
        `<li style="padding:6px 0;border-bottom:1px solid var(--sep)">${esc(x.theirs)}: у них ${esc(exactNum(x.their_price))}` +
        (x.ours ? `, у нас «${esc(x.ours)}» ${esc(exactNum(x.our_price))} ${x.cheaper ? '✅' : '⚠️'}` : ' · у нас не нашли') + '</li>').join('');
      box.innerHTML = r.found ? '<ul class="crm-offer" style="list-style:none;padding:0;margin:10px 0 0;font-size:var(--fs-sm)">' + items + '</ul>' +
        (r.draft ? `<button type="button" class="btn btn-s" style="width:100%;margin-top:8px" onclick="copyText('${escJs(r.draft)}')">📋 Черновик: где мы дешевле</button>` : '')
        : '<p style="color:var(--hint)">Не нашёл строк «товар — цена». Вставьте список из предложения.</p>';
    } catch (e) {
      toast(errRu(e));
    } finally { btn.disabled = false; }
  }

  function nextReadLine(r) {
    const main = Number(r.vault || 0), fleet = Number(r.fleet || 0) + Number(r.desk || 0),
      bots = Number(r.bot || 0) + Number(r.relay || 0);
    if (!main && !fleet && !bots) return 'Переписки с клиентом не нашёл: подсказка только по карточке. Проверьте, что Хранилище подключено.';
    return 'Прочитано сообщений: основной аккаунт — ' + num(main) + ', флот — ' + num(fleet) + ', боты — ' + num(bots);
  }

  async function next(btn, fresh) {
    const state = crmClient, scope = _editorAuth(), nav = STACK_REV;
    const box = crmEl('crmNextStep');
    const current = () => nextActive(state, scope, nav) && box?.isConnected;
    if (!current() || state.nextBusy) return;
    state.nextBusy = true;
    const label = btn?.textContent;
    if (btn) { btn.disabled = true; btn.textContent = 'Думаю…'; }
    try {
      const s = await api('/api/miniapp/uch/contacts/'+state.id+'/crm/next-step', {
        method:'POST', body: fresh ? '{"fresh":1}' : '{}', editorScope:scope, editorActive:current, noAuthReplay:true});
      if (!current()) return;
      state.next = s;
      state.nextScope = scope;
      box.innerHTML = `<div style="padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius)">
        ${(s.brief || []).length ? `<div style="font-size:var(--fs-xs);color:var(--hint)">Перед разговором</div> <ul style="margin:2px 0 8px;padding-left:18px;font-size:var(--fs-sm)">${s.brief.map(x => '<li>' + esc(x) + '</li>').join('')}</ul>` : ''}
        <div style="font-size:var(--fs-xs);color:var(--hint)">Следующий шаг${s.by === 'model' ? ' · подсказка ИИ' : s.by === 'template' ? ' · ваш шаблон' : ''}</div> <div style="font-weight:700;margin:2px 0">${esc(s.action || '')}</div>
        ${s.why ? `<div style="color:var(--hint);font-size:var(--fs-sm)">${esc(s.why)}</div>` : ''}
        ${s.note ? `<div style="color:var(--hint);font-size:var(--fs-xs)">${esc(s.note)}</div>` : ''}
        ${s.read ? `<div style="color:var(--hint);font-size:var(--fs-xs)">${esc(nextReadLine(s.read))}</div>` : ''}
        ${s.message ? `<textarea id="crmNextText" class="inp" rows="3" style="margin-top:8px">${esc(s.message)}</textarea>` : ''}
        <div class="crm-client-actions" style="margin:8px 0 0">
          ${s.message ? `<button type="button" class="btn btn-s" onclick="crmAct('nextCopy',this)">Скопировать</button>` : ''}
          ${s.message && state.contact.username ? `<button type="button" class="btn btn-p" onclick="crmAct('nextChat',this)">Открыть чат</button>` : ''}
          ${s.remind_days ? `<button type="button" class="btn btn-s" onclick="crmAct('nextRemind',this)">Напомнить через ${num(s.remind_days)} дн.</button>` : ''}
          <button type="button" class="btn btn-s" onclick="crmAct('nextFresh',this)">Другой вариант</button> </div></div>`;
    } catch (e) {
      if (current()) toast('⚠️ ' + errRu(e));
    } finally {
      state.nextBusy = false;
      // Restore only the button that is still in the same view, not a newer card.
      if (state===crmClient && btn?.isConnected && box.contains(btn)) {
        btn.disabled = false;
        btn.textContent = label;
      }
    }
  }

  async function copyNext(btn, openChat) {
    const state = crmClient, suggestion = state?.next, scope = state?.nextScope, nav = STACK_REV;
    const field = crmEl('crmNextText'), box = crmEl('crmNextStep');
    const username = state?.contact?.username;
    const current = () => nextActive(state, scope, nav) && suggestion === state.next && !state.nextBusy &&
      username === state.contact.username && field?.isConnected && btn?.isConnected && box?.contains(btn);
    if (!current() || state.nextCopyBusy) return;
    const text = field.value.trim();
    state.nextCopyBusy = true;
    try {
      const copied = text && await copyToClipboard(text,
        openChat ? 'Вставьте текст в чат' : 'Текст скопирован', current);
      if (!current()) return;
      if (copied && suggestion?.situation) api('/api/miniapp/uch/contacts/'+state.id+'/crm/next-step/used',
        {method:'POST', body:JSON.stringify({situation:suggestion.situation, action:suggestion.action, message:text}),
          editorScope:scope, editorActive:current, noAuthReplay:true}).catch(() => {});
      if (openChat) chat();
    } finally { state.nextCopyBusy = false; }
  }
  function nextRemind(btn) {
    const s = crmClient?.next;
    if (!s || !s.remind_days) return;
    return send('/crm/reminder', {remind_at: reminderAt(s.remind_days).toISOString(), text: String(s.action || '').slice(0, 300)}, btn,
      'Напоминание поставлено');
  }

  function reminderAt(days) {
    const d = new Date();
    d.setDate(d.getDate() + Number(days));
    d.setHours(10, 0, 0, 0);
    return d;
  }

  function quick(days) {
    const d = reminderAt(days || 1);
    const pad = n => String(n).padStart(2, '0');
    const el = crmEl('crmCardRemindAt');
    if (el) el.value = d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())+'T'+pad(d.getHours())+':'+pad(d.getMinutes());
  }

  // Написать и позвонить — со своего телефона и своего Telegram: чат
  // открывает сам Telegram по ссылке t.me, звонок — номеронабиратель.
  function phone(c) {
    const p = Array.isArray(c.phones) ? c.phones[0] : (c.phone || '');
    const clean = String(p || '').replace(/[^\d+]/g, '');
    return clean.length >= 5 ? clean : '';
  }

  function chat() {
    const u = String(crmClient?.contact?.username || '').replace(/^@+/, '');
    if (!/^[A-Za-z0-9_]{4,32}$/.test(u)) { toast('⚠️ Нет ника в Telegram'); return; }
    const url = 'https://t.me/' + u;
    try { if (typeof tg !== 'undefined' && tg.openTelegramLink) { tg.openTelegramLink(url); return; } } catch (_) {}
    window.open(url, '_blank', 'noopener');
  }

  // ── Срез «Клиентов» ──
  // Сводка, чипы этапов, порядок и выгрузка рисуются отсюда, а не разметкой
  // страницы: страница входит в первое открытие, а этот модуль — нет.
  function tools() {
    look('s-crm');
    const box = crmEl('crmTools');
    if (box && !crmEl('crmStageBar')) {
      box.innerHTML = `<div id="crmSummary" style="padding:4px 16px 0"></div> <div id="crmStageBar" role="group" aria-label="Этап воронки" style="display:flex;gap:6px;padding:4px 16px;overflow-x:auto;flex-wrap:nowrap;-webkit-overflow-scrolling:touch"></div> <div style="display:flex;align-items:center;gap:8px;padding:4px 16px;flex-wrap:wrap"> <label for="crmSort" style="font-size:var(--fs-sm);color:var(--hint);white-space:nowrap">Порядок</label> <select id="crmSort" class="inp" style="flex:1;min-width:0" onchange="crmAct('sort',this.value)"> <option value="new">Сначала новые</option> <option value="reminder">Ближайшее напоминание</option> <option value="touched">Последнее касание</option> </select> <button type="button" class="btn btn-s" style="white-space:nowrap" onclick="openInbox()">📥 Входящие</button> <button type="button" class="btn btn-s" style="white-space:nowrap" aria-label="Ещё: выгрузка и настройки CRM" onclick="crmAct('more')">⋯</button> </div>`;
    }
    const sort = crmEl('crmSort');
    if (sort) sort.value = st.sort;
    bar();
    counts();
  }

  function bar() {
    const el = crmEl('crmStageBar');
    if (!el) return;
    const c = st.counts;
    const n = key => {
      if (!c) return '';
      const v = key === '*' ? STAGES.reduce((acc, [k]) => acc + (c[k] || 0), 0) : c[key];
      return v == null ? '' : ' ' + num(v);
    };
    const chips = [['', 'Все'], ['*', 'В воронке'],
      ...(st.stage === '__open__' ? [['__open__', 'В работе']] : []),
      ...(c && c.due || st.stage === 'due' ? [['due', '⏰ Просрочено']] : []),
      ...(c && c.cold || st.stage === 'cold' ? [['cold', '🧊 Остывают']] : []),
      ...(c && c.promises || st.stage === 'promises' ? [['promises', '🤝 Обещания']] : []),
      ...(c && c.wishes || st.stage === 'wishes' ? [['wishes', '🛍 Ждут товар']] : []), ...STAGES];
    el.innerHTML = chips.map(([key, lbl]) =>
      `<button type="button" class="btn btn-s" style="white-space:nowrap;${st.stage===key?'background:var(--btn-solid);color:var(--btn-text);border-color:var(--btn-solid)':''}"
        aria-pressed="${st.stage===key}" onclick="crmAct('slice','${key}')">${esc(lbl + (key ? n(key) : ''))}</button>`).join('');
  }

  async function counts() {
    try {
      const d = await api('/api/miniapp/uch/crm/pipeline');
      const by = {};
      (d.stages || []).forEach(s => { by[s.stage] = Number(s.count || 0); });
      by.due = Number(d.overdue_now || 0);
      by.cold = Number(d.cold_now || 0);
      by.promises = Number(d.promises_broken || 0);
      by.wishes = Number(d.wishes_waiting || 0);
      by.bot = Number(d.won_by_bot_30d?.bot || 0);
      st.counts = by;
      summary(d.stages || [], by);
      forecast();
    } catch (e) { return; }   // числа — подсказка у чипов, а не сам фильтр
    bar();
  }

  function slice(key) {
    if (!['', '*', 'due', 'cold', 'promises', 'wishes', '__open__'].includes(key) && !isStage(key)) return;
    clearTimeout(_crmTimer);
    st.stage = key;
    bar();
    if (st.sum) summary(...st.sum);
    loadCRM(false);
  }

  function sort(v) {
    if (!['new', 'reminder', 'touched'].includes(v)) return;
    clearTimeout(_crmTimer);
    st.sort = v;
    loadCRM(false);
  }

  // Срез в параметры запроса — один разбор на список и на выгрузку.
  // stageKey — имя параметра этапа: у списка 'stage', у выгрузки 'crm_stage'.
  function params(query, stageKey) {
    if (st.stage === '*') query.set('in_crm', '1');
    else if (st.stage === 'due') query.set('due', '1');
    else if (st.stage === 'cold') query.set('cold', '1');
    else if (st.stage === 'promises') query.set('promises', '1');
    else if (st.stage === 'wishes') query.set('wishes', '1');
    else if (st.stage) query.set(stageKey || 'stage', st.stage);
    if (st.stage === '__open__') query.set('open', '1');
    if (stageKey !== 'crm_stage' && st.sort !== 'new') query.set('sort', st.sort);
    return query;
  }

  function exportOrigin() {
    const scope = _editorAuth(), rev = STACK_REV;
    return {editorScope:scope, editorActive:() => !!scope.token && !!scope.proof &&
      scope.proof === _deviceProof && STACK.at(-1) === 's-crm' && rev === STACK_REV && scope === _editorAuth()};
  }
  async function exportSlice(origin = exportOrigin()) {
    if (!origin.editorActive()) return;
    const query = params(new URLSearchParams(), 'crm_stage');
    if (CRM_QUERY) query.set('search', CRM_QUERY);
    if (CRM_TAG) query.set('tag', CRM_TAG);
    if (typeof UCH_EXPORT_CAP !== 'undefined' && CRM_TOTAL > UCH_EXPORT_CAP) {
      toast('⚠️ Найдено ' + num(CRM_TOTAL) + ' клиентов, за раз выгружается ' + num(UCH_EXPORT_CAP) + '. Сузьте фильтр.');
      return;
    }
    await openTicketLink('/api/miniapp/uch/export/csv?' + query.toString(), null, origin);
  }

  const settingsPath = '/api/miniapp/uch/crm/settings';
  async function moreMenu() {
    const origin = exportOrigin(), active = origin.editorActive;
    const v = await askChoice('Клиенты', [{value: 'export', label: 'Выгрузить CSV'},
      {value: 'effect', label: '📊 Польза подсказок CRM'}, {value: 'settings', label: '⚙️ Настройки CRM'},
      {value: 'zero', label: '📥 Загрузить старые переписки'}, {value: 'tools', label: '🧰 Сводка, файлы, QR и сайт'}]);
    if (!active()) return;
    // Сводка, книга продаж, паспорт, архив, QR и сайт — ES-модуль crm_tools.js.
    if (v === 'tools' || v === 'zero') { try { const m = await import(new URL('crm_tools.js', document.baseURI)); v === 'zero' ? m.openZeroImport() : m.openCrmTools(); } catch (e) { toast('⚠️ ' + errRu(e)); } return; }
    if (v === 'export') return exportSlice(origin);
    if (v === 'settings') return settings(origin);
    // Контрольная группа (services/crm_holdout): выигрывают ли клиенты чаще,
    // когда подсказка CRM срабатывает, чем те, по кому она молчит.
    if (v === 'effect') {
      try {
        const e = (await api(settingsPath, origin))?.effect || [];
        if (active()) await askChoice(e.length ? e.join('\n\n') : 'Пока мало данных (до 30 дней)',
          [{value: '1', label: 'Понятно'}]);
      } catch (x) { if (active()) toast('⚠️ ' + errRu(x)); }
    }
  }

  async function settings(origin) {
    const active = origin.editorActive, valid = v => v != null && active();
    if (!active()) return;
    try {
      const cur = await api(settingsPath, origin);
      if (!valid(cur)) return;
      const plan = await askChoice('Утренний план в 9:00', [
        {value: '1', label: (cur.morning_plan ? '✓ ' : '') + 'Присылать'},
        {value: '0', label: (cur.morning_plan ? '' : '✓ ') + 'Не присылать'}]);
      if (!valid(plan)) return;
      const nudge = await askChoice('Напоминать до срока ответа?', [
        {value: '1', label: (cur.reply_nudge !== false ? '✓ ' : '') + 'Напоминать'},
        {value: '0', label: (cur.reply_nudge !== false ? '' : '✓ ') + 'Не напоминать'}]);
      if (!valid(nudge)) return;
      const hold = await askChoice('Проверять подсказки: 10% клиентов без них', [
        {value: '10', label: (cur.holdout_pct ? '✓ ' : '') + 'Проверять'},
        {value: '0', label: (cur.holdout_pct ? '' : '✓ ') + 'Не проверять'}]);
      if (!valid(hold)) return;
      const target = await askPrompt('Срок ответа клиенту, мин', {type: 'number', value: String(cur.reply_target_min || 15)});
      if (!valid(target)) return;
      const money = cur.minute_cost_currency || cur.owner_currency || '';
      const price = await askPrompt('Цена минуты (' + (money || 'валюта CRM') + '). Пусто — без расчёта убыточности',
        {type: 'number', value: cur.minute_cost == null ? '' : String(cur.minute_cost)});
      if (!valid(price)) return;
      await api(settingsPath, {...origin, noAuthReplay:true, method: 'POST', body: JSON.stringify({
        morning_plan: plan === '1', reply_nudge: nudge === '1', holdout_pct: Number(hold), reply_target_min: Number(target) || 15,
        minute_cost: String(price).trim() === '' ? null : Number(price), minute_cost_currency: money || null})});
      if (active()) toast('Настройки сохранены');
    } catch (e) { if (active()) toast('⚠️ ' + errRu(e)); }
  }

  // Сводка воронки: «В работе» — все этапы, кроме «Выиграно» и «Проиграно».
  // Суммы по валютам: гривны с долларами в одно число не складываются.
  function money(byCur) {
    const parts = Object.entries(byCur || {}).filter(([, v]) => Number(v) > 0)
      .sort((x, y) => y[1] - x[1])
      .map(([c, v]) => Number(v).toLocaleString('ru-RU', {maximumFractionDigits: 0}) + ' ' + c);
    return parts.length ? parts.join(' + ') : '—';
  }

  // Прогноз: сумма сделок в работе, взвешенная вероятностью выигрыша на их
  // этапе по истории этого же владельца (crm_funnel_analytics). Не «сколько в
  // воронке», а «сколько из этого, скорее всего, придёт».
  async function forecast() {
    try {
      const d = await api('/api/miniapp/crm/funnel_analytics');
      st.forecast = d.forecast_by_currency || null;
      st.risk = d.cold_at_risk_by_currency || null;
      const el = crmEl('crmForecast');
      if (el && st.forecast) el.textContent = ' · прогноз ≈ ' + money(st.forecast);
      const cold = crmEl('crmColdSub');
      if (cold && st.risk && Object.keys(st.risk).length) cold.textContent = '≈ ' + money(st.risk) + ' под угрозой';
    } catch (e) { /* прогноз — подсказка, без него сводка остаётся */ }
  }

  // Кабина «Клиентов»: деньги в работе крупно, рядом выигрыш и конверсия,
  // плитки того, что требует внимания, и воронка одной полосой. Каждый блок —
  // кнопка среза, а не картинка: нажатие показывает этих клиентов.
  function summary(stages, c) {
    const due = c.due, cold = c.cold, prom = c.promises, wish = c.wishes;
    const el = crmEl('crmSummary');
    if (!el) return;
    st.sum = [stages, c];
    const open = {}, won = {};
    let openN = 0, wonN = 0, lostN = 0;
    for (const s of stages) {
      if (s.stage === 'lost') { lostN += Number(s.count || 0); continue; }
      const target = s.stage === 'won' ? won : open;
      if (s.stage === 'won') wonN += Number(s.count || 0); else openN += Number(s.count || 0);
      for (const [c, v] of Object.entries(s.by_currency || {})) target[c] = (target[c] || 0) + Number(v || 0);
    }
    if (!openN && !wonN && !due && !cold && !prom) { el.innerHTML = ''; return; }
    const on = key => `aria-pressed="${st.stage === key}" onclick="crmAct('slice','${st.stage === key ? '' : key}')"`;
    const openMoney = money(open);
    const rate = wonN + lostN ? Math.round(wonN * 100 / (wonN + lostN)) + '%' : '—';
    const fc = st.forecast ? 'прогноз ≈ ' + money(st.forecast) : '';
    const hero = `<button type="button" class="crm-hero" ${on('__open__')}>
      <span class="crm-hero-lbl" style="display:block">В работе</span>
      <span class="crm-hero-val" style="display:block">${esc(openMoney === '—' ? num(openN) + ' сделок' : openMoney)}</span>
      <span class="crm-hero-sub" style="display:block">${esc(num(openN) + ' сделок')}<span id="crmForecast">${fc ? ' · ' + esc(fc) : ''}</span></span>
      <span class="crm-hero-row">
        <span class="crm-hero-cell"><b>${esc(num(wonN))}</b><span>выиграно · ${esc(money(won))}</span></span>
        <span class="crm-hero-cell"><b>${esc(rate)}</b><span>доля выигрышей</span></span>
        <span class="crm-hero-cell"><b>${esc(num(c.bot || 0))}</b><span>${c.bot ? 'бот закрыл ' + esc(num(c.bot)) + ' за 30 дн.' : 'закрыл бот за 30 дн.'}</span></span>
      </span></button>`;
    const tile = (cls, ico, n, sub, key, subId) => `<button type="button" class="crm-tile ${cls}" ${on(key)}>
      <span class="crm-tile-ico" aria-hidden="true">${ico}</span><span class="crm-tile-txt"><b>${esc(num(n))}</b>
      <span${subId ? ' id="' + subId + '"' : ''}>${esc(sub)}</span></span></button>`;
    const tiles = [
      due ? tile('crm-t-due', '⏰', due, 'просрочено', 'due') : '',
      cold ? tile('crm-t-cold', '🧊', cold, st.risk && Object.keys(st.risk).length ? '≈ ' + money(st.risk) + ' под угрозой' : 'остывают', 'cold', 'crmColdSub') : '',
      prom ? tile('crm-t-prom', '🤝', prom, 'обещания: срок прошёл', 'promises') : '',
      wish ? tile('crm-t-wish', '🛍', wish, 'ждут товар', 'wishes') : '',
      tile('crm-t-won', '🏆', wonN, 'выиграно', 'won'),
    ].filter(Boolean);
    const shown = STAGES.map(([k, l]) => [k, l, Number((stages.find(x => x.stage === k) || {}).count || 0)]);
    const total = shown.reduce((acc, x) => acc + x[2], 0);
    const funnel = total ? `<div class="crm-funnel"><div class="crm-funnel-hdr"><span>Воронка</span><b>${esc(num(total))}</b></div>
      <div class="crm-funnel-bar">${shown.filter(x => x[2]).map(([k, l, n]) =>
        `<button type="button" class="crm-s-${k}" style="flex:${n} 1 0" aria-label="${esc(l + ': ' + num(n))}" ${on(k)}></button>`).join('')}</div>
      <div class="crm-funnel-legend">${shown.map(([k, l, n]) =>
        `<button type="button" class="crm-s-${k}" ${on(k)}><span class="crm-dot" aria-hidden="true"></span>${esc(l)} <b>${esc(num(n))}</b></button>`).join('')}</div></div>` : '';
    el.innerHTML = hero + `<div class="crm-tiles">${tiles.join('')}</div>` + funnel;
  }

  // Облик CRM: стили модуля грузятся при первом открытии, экран получает .crm-x.
  function look(sid) {
    if (!document.getElementById('crmLookCss')) {
      const l = document.createElement('link');
      l.id = 'crmLookCss'; l.rel = 'stylesheet'; l.href = 'crm_look.css';
      document.head.appendChild(l);
    }
    crmEl(sid)?.classList.add('crm-x');
  }

  // Аватар с инициалами: цвет постоянный для человека (по id), не случайный.
  function ava(name, key) {
    const w = String(name || '').replace(/^@/, '').split(/\s+/).filter(Boolean);
    const ini = ((w[0] || '?')[0] + (w[1] ? w[1][0] : '')).toUpperCase();
    let h = 0;
    for (const ch of String(key || name || '')) h = (h * 31 + ch.codePointAt(0)) >>> 0;
    return `<span class="crm-ava crm-ava-${h % 6}" aria-hidden="true">${esc(ini)}</span>`;
  }

  // Путь сделки в шапке карточки: пять шагов до «Выиграно».
  function steps(crm) {
    if (!crm || !isStage(crm.stage)) return '';
    const order = ['lead', 'contact', 'proposal', 'negotiation', 'won'];
    const i = order.indexOf(crm.stage);
    return `<div class="crm-steps crm-s-${crm.stage}" role="img" aria-label="${esc('Этап: ' + label(crm.stage))}">${
      order.map((k, j) => `<span class="${crm.stage === 'lost' || j <= i ? 'on' : ''}"></span>`).join('')}</div>
      <span class="crm-pill crm-s-${crm.stage}">${esc(label(crm.stage))}</span>`;
  }

  // Строка клиента в списке: аватар, имя, контакт и касание; справа сумма,
  // этап и напоминание. Цвет края — этап сделки.
  function card(c) {
    const name = [c.first_name, c.last_name].filter(Boolean).join(' ') || (c.username ? '@' + c.username : (c.phone || (c.tg_user_id ? 'Пользователь ' + c.tg_user_id : 'Без имени')));
    const crm = c.crm, stage = crm && isStage(crm.stage) ? crm.stage : '';
    const sub = [c.username && name !== '@' + c.username ? '@' + c.username : '', c.phone || ''].filter(Boolean);
    if (crm && crm.last_interaction_at) sub.push('касание ' + ago(crm.last_interaction_at));
    if (!sub.length) sub.push(crm ? 'в воронке' : 'не в воронке');
    const tags = (c.tags || []).slice(0, 3).map(t => `<span>#${esc(t)}</span>`).join('');
    let side = '';
    if (crm) {
      const v = Number(crm.deal_value || 0);
      if (v > 0) side += `<span class="crm-row-sum">${esc(v.toLocaleString('ru-RU', {maximumFractionDigits: 0}) + ' ' + (crm.currency || ''))}</span>`;
      side += `<span class="crm-pill">${esc(crm.stage_label || label(crm.stage) || '')}</span>`;
      const d = crm.next_reminder_at ? new Date(crm.next_reminder_at) : null;
      if (d && !isNaN(d)) side += d < new Date() ? '<span class="crm-row-late">⏰ просрочено</span>'
        : `<span class="crm-row-sub">⏰ ${esc(d.toLocaleDateString('ru-RU', {day: 'numeric', month: 'short'}))}</span>`;
    }
    return `<button class="li crm-client-row${stage ? ' crm-s-' + stage : ''}" type="button" onclick="openCrmClient('${escJs(String(c.id))}')">${ava(name, c.id)}
      <span class="crm-row-main"><span class="crm-row-name">${esc(name)}</span><span class="crm-row-sub">${esc(sub.join(' · '))}</span>${tags ? `<span class="crm-row-tags">${tags}</span>` : ''}</span>${side ? `<span class="crm-row-side">${side}</span>` : ''}</button>`;
  }

  return {
    row, deal, dealBlock, phone, chat, quick, touch, remind, next, nextFresh: btn => next(btn, true), nextCopy: btn => copyNext(btn, false), nextChat: btn => copyNext(btn, true), nextRemind,
    promise, promiseAdd, promiseScan, wish, wishAdd, pact, applyChat,
    // «Появилось» зовут и из вкладки желаний: отправка одна на весь продукт,
    // второй копии этого пути нет.
    tell: item => wishTell(item, null),
    stage: (k, btn) => k === 'lost' ? lost(btn) : isStage(k) && send('/crm', {stage:k}, btn, 'Этап: ' + label(k)),
    value: btn => {
      const v = parseFloat(crmEl('crmCardValue')?.value);
      if (!isFinite(v) || v < 0) { toast('⚠️ Введите сумму числом'); return; }
      const currency = crmEl('crmCardCurrency')?.value || 'RUB';
      return send('/crm', {deal_value:v, currency}, btn, 'Сумма сохранена');
    },
    unremind: btn => send('/crm/reminder', {remind_at: null, text: ''}, btn, 'Напоминание снято'),
    tools, slice, sort, params, export: exportSlice, more: moreMenu, look, ava, steps, card, offer,
    active: () => !!st.stage,
  };
}
}
