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

function workCenterFleetOpened() {
  if (!workCenterShown()) return;
  if (document.getElementById('workCenterFleet')?.open) loadWorkCenterFleet();
  else {
    clearTimeout(workCenterFleetTimer);
    // A request from a closed panel must not modify a later view.
    ++workCenterFleetRequest;
  }
}

function setWorkCenterFleetFilters(debounce = false) {
  clearTimeout(workCenterFleetTimer);
  ++workCenterFleetRequest;
  workCenterFleetPendingOffset = 0;
  workCenterFleetSnapshot = null;
  txt('workCenterFleetBody','');
  txt('workCenterFleetStatus','Обновляю результаты…');
  if (debounce) workCenterFleetTimer = setTimeout(loadWorkCenterFleet, 250);
  else loadWorkCenterFleet();
}

function workCenterFleetPage(offset) {
  if (!Number.isSafeInteger(offset) || offset < 0) return;
  loadWorkCenterFleet(offset);
}

async function loadWorkCenterFleet(offset = workCenterFleetPendingOffset) {
  clearTimeout(workCenterFleetTimer);
  const panel = document.getElementById('workCenterFleet');
  if (!panel?.open || !workCenterShown()) return;
  const body = document.getElementById('workCenterFleetBody');
  const q = document.getElementById('workCenterFleetQuery').value.trim().slice(0,120);
  const kind = document.getElementById('workCenterFleetKind').value;
  const attention = document.getElementById('workCenterFleetAttention').checked ? '1' : '0';
  const role = document.getElementById('workCenterFleetRole').value;
  const key = JSON.stringify([q,kind,attention,offset,role]);
  const seq = ++workCenterFleetRequest;
  workCenterFleetPendingOffset = offset;
  const previous = workCenterFleetSnapshot?.key === key ? workCenterFleetSnapshot : null;
  txt('workCenterFleetStatus',previous ? 'Обновляю реестр. Ниже показана предыдущая загрузка.' : 'Загружаю реестр…');
  if (!previous) txt('workCenterFleetBody','');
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
      return await loadWorkCenterFleet(0);
    }
    const date = new Date();
    workCenterFleetSnapshot = {key,data,time:date.toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'})};
    renderWorkCenterFleet(workCenterFleetSnapshot);
  } catch (e) {
    if (seq !== workCenterFleetRequest || !workCenterShown() || !panel.open) return;
    const keepSnapshot = previous && ![401,403,404].includes(e?.status);
    if (!keepSnapshot) workCenterFleetSnapshot = null;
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
  if (!items.length) {
    txt('workCenterFleetBody','<p>Под эти фильтры ничего не найдено.</p>');
    return;
  }
  const rows = items.map(item => {
    const kind = WORK_CENTER_FLEET_KINDS.get(item.kind) || 'Тип не определён';
    const state = WORK_CENTER_FLEET_STATES.get(item.state) || 'Состояние в реестре не определено';
    const username = item.username ? '@'+String(item.username).replace(/^@/, '') : '';
    const account = item.kind !== 'account' && item.account_id != null
      ? `<p>Аккаунт: ${esc(item.account_title || 'ID '+item.account_id)}</p>` : '';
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
      <p>${username ? esc(username)+' · ' : ''}ID ${esc(String(item.id ?? 'не указан'))}</p>${account}${access}</li>`;
  }).join('');
  const prev = offset ? `<button type="button" class="btn btn-s" onclick="workCenterFleetPage(${Math.max(0,offset-WORK_CENTER_FLEET_PAGE)})">Предыдущие</button>` : '';
  const next = hasMore && items.length ? `<button type="button" class="btn btn-s" onclick="workCenterFleetPage(${offset+items.length})">Следующие</button>` : '';
  txt('workCenterFleetBody',`<ul class="fleet-registry-results">${rows}</ul><div class="fleet-registry-pager">${prev}${next}</div>`);
}
