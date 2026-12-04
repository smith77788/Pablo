// Independent panels: a failed CRM read must not hide workspace or service status.
const WORK_CENTER_BUCKETS = {overdue:'Просрочено', today:'До конца дня', upcoming:'Далее'};
let workCenterState = {epoch:0, queueEpoch:0, bucket:'overdue', tasks:[], counts:null, hasMore:false};
let workCenterBusy = new Set();

function workCenterShown() {
  return document.getElementById('s-work-center')?.classList.contains('show');
}
function workCenterZone() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; }
  catch (_) { return 'UTC'; }
}
function workCenterTime(raw) {
  const date = new Date(raw);
  return Number.isFinite(date.getTime())
    ? date.toLocaleString('ru-RU', {day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})
    : 'Дата не указана';
}

function openWorkCenter() {
  push('s-work-center');
  workCenterState.bucket = 'overdue';
  loadWorkCenter();
}

function loadWorkCenter() {
  const epoch = ++workCenterState.epoch;
  txt('workCenterNotice','');
  loadWorkCenterTasks(false);
  loadWorkCenterSpaces(epoch);
  loadWorkCenterHealth(epoch);
  if (document.getElementById("workCenterFleet")?.open) loadWorkCenterFleet();
  if (document.getElementById("workCenterReceipts")?.open) loadWorkCenterReceipts();
}

function setWorkCenterBucket(bucket) {
  if (!Object.prototype.hasOwnProperty.call(WORK_CENTER_BUCKETS, bucket)) return;
  workCenterState.bucket = bucket;
  txt('workCenterNotice','');
  loadWorkCenterTasks(false);
}

function renderWorkCenterBuckets() {
  const counts = workCenterState.counts || {};
  txt('workCenterBuckets', Object.entries(WORK_CENTER_BUCKETS).map(([key,label]) =>
    `<button type="button" class="btn btn-s" aria-pressed="${key===workCenterState.bucket}"
       onclick="setWorkCenterBucket('${key}')">${label}<strong>${counts[key] == null ? '·' : num(counts[key])}</strong></button>`
  ).join(''));
}

async function loadWorkCenterTasks(append = false) {
  const state = workCenterState;
  if (append && (state.loading || !state.hasMore)) return;
  const seq = ++state.queueEpoch;
  const offset = append ? state.tasks.length : 0;
  const oldButton = document.getElementById('workCenterMore');
  if (oldButton) oldButton.disabled = true;
  state.loading = true;
  if (!append) {
    state.tasks = [];
    state.hasMore = false;
    renderWorkCenterBuckets();
    txt('workCenterTasks','<p role="status">Загружаю напоминания…</p>');
  }
  try {
    const query = new URLSearchParams({tz:workCenterZone(), bucket:state.bucket, offset:String(offset)});
    const data = await api('/api/miniapp/crm/workbench?'+query);
    if (seq !== state.queueEpoch || !workCenterShown()) return;
    state.counts = data.counts;
    const rows = Array.isArray(data.tasks) ? data.tasks : [];
    state.tasks = append ? state.tasks.concat(rows) : rows;
    state.hasMore = !!data.has_more && rows.length > 0;
    renderWorkCenterBuckets();
    renderWorkCenterTasks();
  } catch (e) {
    if (seq !== state.queueEpoch || !workCenterShown()) return;
    if (append) txt('workCenterNotice', esc(errRu(e)));
    else txt('workCenterTasks', errHtml(errRu(e),'loadWorkCenterTasks(false)'));
  } finally {
    if (seq === state.queueEpoch) state.loading = false;
    if (oldButton?.isConnected) oldButton.disabled = false;
  }
}

function renderWorkCenterTasks() {
  const state = workCenterState;
  if (!state.tasks.length) {
    txt('workCenterTasks', empty('✓','Нет напоминаний в этом разделе',
      'Чтобы добавить следующее действие, откройте клиента и задайте напоминание в карточке сделки.',
      {label:'Открыть CRM',fn:"openCrmHub('clients')"}));
    return;
  }
  const stages = {lead:'Лид',contact:'Контакт',proposal:'Предложение',negotiation:'Переговоры',won:'Выиграно',lost:'Проиграно'};
  txt('workCenterTasks', state.tasks.map((t,i)=>{
    const id = String(t.contact_id);
    const pending = workCenterBusy.has(id);
    return `<article class="work-center-task">
      <h3>${esc(t.contact_name)}</h3>
      <p>${esc(workCenterTime(t.due))}${stages[t.stage] ? ' · '+esc(stages[t.stage]) : ''}</p>
      ${t.note ? '<p>'+esc(t.note)+'</p>' : ''}
      <div class="work-center-task-actions">
        <button type="button" class="btn btn-p" onclick="workCenterAction(${i},'complete')" ${pending?'disabled':''}>Готово</button>
        ${state.bucket!=='upcoming'? `<button type="button" class="btn btn-s" onclick="workCenterAction(${i},'tomorrow')" ${pending?'disabled':''}>На завтра</button>` : ''}
        <button type="button" class="btn btn-s" onclick="openCrmClient('${escJs(id)}')">Карточка</button>
      </div>
    </article>`;
  }).join('')+(state.hasMore
    ? '<button type="button" class="btn btn-s" id="workCenterMore" onclick="loadWorkCenterTasks(true)">Показать ещё</button>' : ''));
}

async function workCenterAction(index, action) {
  const task = workCenterState.tasks[index];
  if (!task || workCenterBusy.has(String(task.contact_id))) return;
  const id = String(task.contact_id);
  const epoch = workCenterState.epoch;
  workCenterBusy.add(id);
  renderWorkCenterTasks();
  txt('workCenterNotice','Сохраняю…');
  try {
    await api('/api/miniapp/crm/workbench/'+encodeURIComponent(id)+'/reminder', {
      method:'POST', body:JSON.stringify({action,due:task.due,version:task.version,tz:workCenterZone()}),
    });
    if (epoch === workCenterState.epoch && workCenterShown()) {
      await loadWorkCenterTasks(false);
      txt('workCenterNotice',action==='complete'?'Напоминание завершено':'Перенесено на завтра, 09:00');
    }
  } catch (e) {
    if (epoch === workCenterState.epoch && workCenterShown()) {
      if (e?.status === 409) await loadWorkCenterTasks(false);
      txt('workCenterNotice',esc(errRu(e)));
    }
  } finally {
    workCenterBusy.delete(id);
    if (epoch === workCenterState.epoch && workCenterShown() && !workCenterState.loading) {
      const disabled = document.querySelectorAll('#workCenterTasks button[disabled]');
      if (disabled.length) renderWorkCenterTasks();
    }
  }
}

async function loadWorkCenterSpaces(epoch = workCenterState.epoch) {
  txt('workCenterSpaces','<p role="status">Загружаю пространства…</p>');
  try {
    const data = await api('/api/miniapp/workspaces');
    if (epoch !== workCenterState.epoch || !workCenterShown()) return;
    const list = Array.isArray(data.workspaces) ? data.workspaces : [];
    txt('workCenterSpaces', list.length ? list.slice(0,4).map(w =>
      `<button type="button" class="btn btn-s work-center-space" onclick="openWsDetail(${Number(w.id)})">${esc(w.name || 'Без названия')}</button>`
    ).join('') : '<p>У вас пока нет рабочих пространств.</p>');
  } catch (e) {
    if (epoch === workCenterState.epoch && workCenterShown()) {
      txt('workCenterSpaces',errHtml(errRu(e),'loadWorkCenterSpaces()'));
    }
  }
}

async function loadWorkCenterHealth(epoch = workCenterState.epoch) {
  txt('workCenterHealth','<p>Проверяю доступность…</p>');
  try {
    const response = await fetchT('/health/ready',{cache:'no-store',credentials:'same-origin'},4500);
    const status = await response.json();
    if (epoch !== workCenterState.epoch || !workCenterShown()) return;
    if (response.ok && status.ok === true) {
      txt('workCenterHealth','<p>Сервис доступен</p><p>Это проверка приложения и базы, не статуса Telegram.</p>');
    } else if (response.status === 503 && status.ok === false) {
      txt('workCenterHealth','<p>Сервис временно не готов</p><button type="button" class="btn btn-s" onclick="loadWorkCenterHealth()">Проверить снова</button>');
    } else {
      throw new Error('Статус недоступен');
    }
  } catch (_) {
    if (epoch === workCenterState.epoch && workCenterShown()) {
      txt('workCenterHealth','<p>Не удалось проверить готовность</p><button type="button" class="btn btn-s" onclick="loadWorkCenterHealth()">Проверить снова</button>');
    }
  }
}

const WORK_CENTER_FLEET_KINDS = new Map([
  ['account','Аккаунт'], ['channel','Канал'], ['group','Группа'], ['bot','Бот'], ['unknown','Тип не определён']
]);
const WORK_CENTER_FLEET_STATES = new Map([
  ['registered','В реестре'],
  ['disabled','Отключён в Infragram'],
  ['missing_account','Привязанный аккаунт отсутствует в реестре'],
  ['disabled_account','Привязанный аккаунт отключён в Infragram'],
  ['unknown_account','Привязка к аккаунту не подтверждена'],
  ['unknown','Состояние в реестре не определено']
]);
const WORK_CENTER_FLEET_ROLES = new Map([['owner','владелец'], ['admin','администратор'], ['member','участник']]);
const WORK_CENTER_FLEET_PAGE = 50;
let workCenterFleetRequest = 0;
let workCenterFleetTimer;
let workCenterFleetSnapshot = null;
let workCenterFleetPendingOffset = 0;
let workCenterFleetViewList = [];
let workCenterFleetViewEpoch = 0;

function workCenterFleetFilters() {
  return {
    q: document.getElementById('workCenterFleetQuery').value.trim().slice(0,120),
    kind: document.getElementById('workCenterFleetKind').value,
    role: document.getElementById('workCenterFleetRole').value,
    attention: document.getElementById('workCenterFleetAttention').checked ? '1' : '0'
  };
}

async function loadWorkCenterFleetViews() {
  const select = document.getElementById('workCenterFleetViews');
  const epoch = ++workCenterFleetViewEpoch;
  select.disabled = true;
  select.replaceChildren(new Option('Выбрать вид',''));
  workCenterFleetViewList = [];
  txt('workCenterFleetViewStatus','');
  try {
    const data = await api('/api/miniapp/views?kind=registry');
    if (epoch !== workCenterFleetViewEpoch || !workCenterShown()) return;
    workCenterFleetViewList = Array.isArray(data.views) ? data.views : [];
    workCenterFleetViewList.forEach(v => select.add(new Option(String(v.name),String(v.id))));
  } catch (_) {
    if (epoch === workCenterFleetViewEpoch) txt('workCenterFleetViewStatus','Не удалось загрузить сохранённые виды.');
  } finally {
    if (epoch === workCenterFleetViewEpoch) select.disabled = false;
  }
}

async function saveWorkCenterFleetView() {
  const params = workCenterFleetFilters();
  const name = await askPrompt('Название вида парка', {placeholder:'Например: Каналы без роли'});
  if (!name || !name.trim() || !workCenterShown()) return;
  try {
    await api('/api/miniapp/views', {method:'POST', body:JSON.stringify({
      kind:'registry',name:name.trim().slice(0,40),params
    })});
    await loadWorkCenterFleetViews();
    if (workCenterShown()) toast('Вид сохранён');
  } catch (e) { toast(errRu(e,'Не удалось сохранить вид')); }
}

async function deleteWorkCenterFleetView() {
  const id = document.getElementById('workCenterFleetViews').value;
  const view = workCenterFleetViewList.find(v => String(v.id) === id);
  if (!view || !/^[0-9]+$/.test(id)) { toast('Выберите сохранённый вид'); return; }
  if (!await askConfirm('Удалить вид «'+view.name+'»? Ресурсы не изменятся.')) return;
  try {
    await api('/api/miniapp/views/'+id, {method:'DELETE'});
    await loadWorkCenterFleetViews();
    toast('Вид удалён');
  } catch(e) { toast(errRu(e,'Не удалось удалить вид')); }
}

function applyWorkCenterFleetView(id) {
  const view = workCenterFleetViewList.find(v => String(v.id) === id);
  if (!view) return;
  const p = view.params || {};
  document.getElementById('workCenterFleetQuery').value = String(p.q || '').slice(0,120);
  document.getElementById('workCenterFleetKind').value = WORK_CENTER_FLEET_KINDS.has(p.kind) ? p.kind : 'all';
  document.getElementById('workCenterFleetRole').value = WORK_CENTER_FLEET_ROLES.has(p.role) || p.role==='unknown' ? p.role : 'all';
  document.getElementById('workCenterFleetAttention').checked = p.attention === '1';
  setWorkCenterFleetFilters();
}

function findWorkCenterFleetAccount(ref) {
  if (!/^account:[0-9]+$/.test(ref)) return;
  document.getElementById('workCenterFleetViews').value = '';
  document.getElementById('workCenterFleetQuery').value = ref;
  document.getElementById('workCenterFleetKind').value = 'account';
  document.getElementById('workCenterFleetRole').value = 'all';
  document.getElementById('workCenterFleetAttention').checked = false;
  setWorkCenterFleetFilters();
}


function workCenterFleetOpened() {
  if (!workCenterShown()) return;
  if (document.getElementById('workCenterFleet')?.open) {
    loadWorkCenterFleet();
    loadWorkCenterFleetViews();
  } else {
    clearTimeout(workCenterFleetTimer);
    // A request from a closed panel must not modify a later view.
    ++workCenterFleetRequest;
    ++workCenterFleetViewEpoch;
  }
}

function setWorkCenterFleetFilters(debounce = false) {
  clearTimeout(workCenterFleetTimer);
  ++workCenterFleetRequest;
  workCenterFleetPendingOffset = 0;
  workCenterFleetSnapshot = null;
  txt('workCenterFleetBody','');
  txt('workCenterFleetCoverage','');
  txt('workCenterFleetStatus','Обновляю результаты…');
  if (debounce) workCenterFleetTimer = setTimeout(loadWorkCenterFleet, 250);
  else loadWorkCenterFleet();
}

function workCenterFleetPage(offset) {
  if (!Number.isSafeInteger(offset) || offset < 0) return;
  loadWorkCenterFleet(offset, true);
}

async function loadWorkCenterFleet(offset = workCenterFleetPendingOffset, moveToResults = false) {
  clearTimeout(workCenterFleetTimer);
  const panel = document.getElementById('workCenterFleet');
  if (!panel?.open || !workCenterShown()) return;
  const body = document.getElementById('workCenterFleetBody');
  const {q,kind,attention,role} = workCenterFleetFilters();
  const key = JSON.stringify([q,kind,attention,offset,role]);
  const seq = ++workCenterFleetRequest;
  workCenterFleetPendingOffset = offset;
  const previous = workCenterFleetSnapshot?.key === key ? workCenterFleetSnapshot : null;
  txt('workCenterFleetStatus',previous ? 'Обновляю реестр. Ниже показана предыдущая загрузка.' : 'Загружаю реестр…');
  if (!previous) { txt('workCenterFleetBody',''); txt('workCenterFleetCoverage',''); }
  for (const button of body.querySelectorAll('button')) button.disabled = true;
  body.setAttribute('aria-busy','true');
  try {
    const data = await api('/api/miniapp/fleet/registry?'+new URLSearchParams({q,kind,attention,offset:String(offset),role}));
    if (seq !== workCenterFleetRequest || !workCenterShown() || !panel.open) return;
    if (!Array.isArray(data?.items) || !Number.isSafeInteger(data.total) || data.total < 0 ||
        data.offset !== offset || data.items.length > WORK_CENTER_FLEET_PAGE || typeof data.has_more !== 'boolean') {
      throw new Error('Некорректный ответ реестра');
    }
    // The filtered set can shrink between visits; never strand users past its end.
    if (offset && data.items.length === 0 && data.total <= offset) {
      return await loadWorkCenterFleet(0, moveToResults);
    }
    const date = new Date();
    workCenterFleetSnapshot = {key,data,time:date.toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'})};
    renderWorkCenterFleet(workCenterFleetSnapshot);
    if (moveToResults) {
      // Paging starts at the bottom of the old page. Bring the first new
      // result into view and re-establish focus after replacing the buttons.
      // Do not move focus during passive refreshes or while typing a filter.
      const result = body.querySelector('.fleet-registry-results h3')
        || document.getElementById('workCenterFleetStatus');
      result.tabIndex = -1;
      result.focus({preventScroll:true});
      result.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});
    }
  } catch (e) {
    if (seq !== workCenterFleetRequest || !workCenterShown() || !panel.open) return;
    const keepSnapshot = previous && ![401,403,404].includes(e?.status);
    if (!keepSnapshot) { workCenterFleetSnapshot = null; txt('workCenterFleetCoverage',''); }
    txt('workCenterFleetStatus',keepSnapshot
      ? 'Не удалось обновить реестр. Ниже показана предыдущая загрузка; данные могут устареть.'
      : 'Не удалось загрузить реестр.');
    if (!keepSnapshot) txt('workCenterFleetBody','<button type="button" class="btn btn-s" onclick="loadWorkCenterFleet()">Повторить</button>');
    else {
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'btn btn-s';
      retry.textContent = 'Повторить';
      retry.id = 'workCenterFleetRetry';
      retry.addEventListener('click', () => loadWorkCenterFleet());
      document.getElementById(retry.id)?.remove();
      body.prepend(retry);
    }
  } finally {
    if (seq === workCenterFleetRequest) body.setAttribute('aria-busy','false');
  }
}

function renderWorkCenterFleet(snapshot) {
  const {data,time} = snapshot;
  const {items,total,offset,has_more:hasMore} = data;
  const numRange = items.length ? `Показано ${num(offset+1)}–${num(offset+items.length)} из ${num(total)}. ` : '';
  txt('workCenterFleetStatus',numRange+'Загружено из реестра в '+time+'.');
  const {unknown_role: unknown, broken_link: broken} = data.coverage || {};
  const coverage = Number.isSafeInteger(unknown) && Number.isSafeInteger(broken)
    ? 'В этом срезе: неизвестная роль '+num(unknown)+' · проблемы привязки '+num(broken)+'.'
    : '';
  txt('workCenterFleetCoverage',coverage);

  if (!items.length) {
    txt('workCenterFleetBody','<p>Под эти фильтры ничего не найдено.</p>');
    return;
  }
  const rows = items.map(item => {
    const kind = WORK_CENTER_FLEET_KINDS.get(item.kind) || 'Тип не определён';
    const state = WORK_CENTER_FLEET_STATES.get(item.state) || 'Состояние в реестре не определено';
    const username = item.username ? '@'+String(item.username).replace(/^@/, '') : '';
    const accountId = String(item.account_id ?? '');
    const account = item.kind !== 'account' && /^[0-9]+$/.test(accountId)
      ? `<p>Привязка: <button type="button" class="btn btn-s"
           onclick="findWorkCenterFleetAccount('account:${accountId}')">${esc(item.account_title || 'Аккаунт '+accountId)}</button></p>` : '';
    const ecosystems = (Array.isArray(item.ecosystems) ? item.ecosystems : []).slice(0,3)
      .filter(e => /^[0-9]+$/.test(String(e.id)))
      .map(e => `<button type="button" class="btn btn-s" onclick="openEcoDetail('${e.id}')">${esc(e.name || 'Экосистема')}</button>`).join(' ');
    const eco = ecosystems ? `<p>Экосистемы (до 3): ${ecosystems}</p>` : '';
    const id = String(item.id ?? '');
    const ref = WORK_CENTER_FLEET_KINDS.has(item.kind) && /^-?[0-9]+$/.test(id) ? item.kind+':'+id : '';

    const isChat = ['channel','group','unknown'].includes(item.kind);
    const roleLabel = WORK_CENTER_FLEET_ROLES.get(item.recorded_role) || 'неизвестно';
    const publicName = username.slice(1);
    const verify = isChat && /^[A-Za-z][A-Za-z0-9_]{3,31}$/.test(publicName)
      ? ` <a class="btn btn-s" href="https://t.me/${publicName}" target="_blank" rel="noopener noreferrer">Открыть в Telegram</a>`
      : '';
    const access = isChat
      ? `<p>Роль в реестре: ${roleLabel}. Права на изменение настроек не проверены.</p>${verify}` : '';
    return `<li><h3>${esc(item.title || username || kind)}</h3>
      <p>${esc(kind)} · ${esc(state)}</p>
      <p>${username ? esc(username)+' · ' : ''}${ref ? '<code>'+esc(ref)+'</code>' : 'ID не указан'}</p>${account}${eco}${access}</li>`;
  }).join('');
  const prev = offset ? `<button type="button" class="btn btn-s" onclick="workCenterFleetPage(${Math.max(0,offset-WORK_CENTER_FLEET_PAGE)})">Предыдущие</button>` : '';
  const next = hasMore && items.length ? `<button type="button" class="btn btn-s" onclick="workCenterFleetPage(${offset+items.length})">Следующие</button>` : '';
  txt('workCenterFleetBody',`<ul class="fleet-registry-results">${rows}</ul><div class="fleet-registry-pager">${prev}${next}</div>`);
}

const WORK_CENTER_RECEIPT_LABELS = new Map([
  ['favorite','Избранное'], ['importance','Важность'], ['rating','Оценка']
]);
let workCenterReceiptEpoch = 0;

function workCenterReceiptsOpened() {
  if (document.getElementById('workCenterReceipts')?.open) loadWorkCenterReceipts();
  else {
    ++workCenterReceiptEpoch;
    txt('workCenterReceiptList','');
  }
}

async function loadWorkCenterReceipts() {
  const panel = document.getElementById('workCenterReceipts');
  if (!panel?.open || !workCenterShown()) return;
  const epoch = ++workCenterReceiptEpoch;
  txt('workCenterReceiptList','<p role="status">Загружаю результаты…</p>');
  try {
    const data = await api('/api/miniapp/uch/bulk/results');
    if (epoch !== workCenterReceiptEpoch || !panel.open || !workCenterShown()) return;
    if (!Array.isArray(data.results) || data.results.length > 20) throw new Error('Неверный ответ');
    if (!data.results.length) {
      txt('workCenterReceiptList','<p>Подтверждённых правок в новой истории пока нет.</p>');
      return;
    }
    const rows = data.results.map(r => {
      const title = WORK_CENTER_RECEIPT_LABELS.get(r.operation) || 'Правка контактов';
      const count = n => Number.isSafeInteger(n) && n >= 0 ? num(n) : '—';
      return `<li><h3>${title}</h3><p>${esc(workCenterTime(r.completed_at))}</p>
        <p>Изменено: ${count(r.updated)} · уже так: ${count(r.unchanged)} · недоступно: ${count(r.unavailable)}</p></li>`;
    }).join('');
    txt('workCenterReceiptList',`<ul class="fleet-registry-results">${rows}</ul>`);
  } catch (_) {
    if (epoch !== workCenterReceiptEpoch || !panel.open || !workCenterShown()) return;
    txt('workCenterReceiptList','<p>Не удалось загрузить историю.</p><button type="button" class="btn btn-s" onclick="loadWorkCenterReceipts()">Повторить</button>');
  }
}
