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
  const side = document.querySelector('#s-work-center .work-center-sidebar');
  const fleet = document.getElementById('workCenterFleet');
  if (side && fleet && fleet.parentNode !== side) {
    side.prepend(fleet, document.getElementById('workCenterReceipts'));
    document.getElementById('workCenterTasksTitle').textContent = 'Что требует внимания';
    document.querySelector('#workCenterTasksTitle + p').textContent = 'Напоминания по клиентам';
    document.querySelector('#workCenterTasksTitle').parentNode.parentNode.insertAdjacentHTML('beforeend',
      '<button class="btn btn-s" type="button" onclick="openWorkCenterFleetIssues()">Проблемы парка</button>');
  }
  push('s-work-center');
  workCenterState.manual = false;
  workCenterState.counts = null;
  loadWorkCenter();
}

function openWorkCenterFleetIssues() {
  const fleet = document.getElementById('workCenterFleet');
  if (!fleet) return;
  document.getElementById('workCenterFleetViews').value = '';
  setRegistryInputs({attention:'1'});
  fleet.open = true;
  const summary = fleet.querySelector('summary');
  summary?.focus();
  summary?.scrollIntoView({block:'nearest'});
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
  workCenterState.manual = true;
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
  const seq = ++state.queueEpoch, session = TK;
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
    const bucket = append || state.manual ? state.bucket : 'attention';
    const query = new URLSearchParams({tz:workCenterZone(), bucket, offset:String(offset)});
    const data = await api('/api/miniapp/crm/workbench?'+query);
    if (seq !== state.queueEpoch || session !== TK || !workCenterShown()) return;
    if (!append && Object.hasOwn(WORK_CENTER_BUCKETS, data.bucket)) state.bucket = data.bucket;
    state.counts = data.counts;
    const rows = Array.isArray(data.tasks) ? data.tasks : [];
    state.tasks = append ? state.tasks.concat(rows) : rows;
    state.hasMore = !!data.has_more && rows.length > 0;
    renderWorkCenterBuckets();
    renderWorkCenterTasks();
  } catch (e) {
    if (seq !== state.queueEpoch || session !== TK || !workCenterShown()) return;
    if (append) txt('workCenterNotice', esc(errRu(e)));
    else {
      state.counts = null;
      renderWorkCenterBuckets();
      txt('workCenterTasks', errHtml(errRu(e),'loadWorkCenterTasks(false)'));
    }
  } finally {
    if (seq === state.queueEpoch) state.loading = false;
    if (oldButton?.isConnected) oldButton.disabled = false;
  }
}

function renderWorkCenterTasks() {
  const state = workCenterState;
  if (!state.tasks.length) {
    const allEmpty = Object.values(state.counts || {}).every(count => count === 0);
    txt('workCenterTasks', '<p>'+(allEmpty ? 'Напоминаний нет. Новые можно добавить в карточке клиента.'
      : 'В этом разделе нет напоминаний. Выберите другой срок выше.')+'</p>');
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
  const epoch = workCenterState.epoch, session = TK;
  workCenterBusy.add(id);
  renderWorkCenterTasks();
  txt('workCenterNotice','Сохраняю…');
  try {
    await api('/api/miniapp/crm/workbench/'+encodeURIComponent(id)+'/reminder', {
      method:'POST', body:JSON.stringify({action,due:task.due,version:task.version,tz:workCenterZone()}),
    });
    if (epoch === workCenterState.epoch && session === TK && workCenterShown()) {
      await loadWorkCenterTasks(false);
      txt('workCenterNotice',action==='complete'?'Напоминание завершено':'Перенесено на завтра, 09:00');
    }
  } catch (e) {
    if (epoch === workCenterState.epoch && session === TK && workCenterShown()) {
      if (e?.status === 409) await loadWorkCenterTasks(false);
      txt('workCenterNotice',esc(errRu(e)));
    }
  } finally {
    workCenterBusy.delete(id);
    if (epoch === workCenterState.epoch && session === TK && workCenterShown() && !workCenterState.loading) {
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
  const id = 'workCenterHealth';
  txt(id,'<p>Проверяю доступность…</p>');
  let msg = 'Не удалось проверить готовность', ready = false;
  try {
    const r = await fetchT('/health/ready',{cache:'no-store',credentials:'same-origin'},4500);
    const status = await r.json();
    ready = r.ok && status.ok === true;
    if (r.status === 503 && status.ok === false) msg = 'Сервис временно не готов';
  } catch (_) {}
  if (epoch !== workCenterState.epoch || !workCenterShown()) return;
  txt(id,ready ? '<p>Сервис доступен</p><p>Проверены приложение и база, не Telegram.</p>'
    : '<p>'+msg+'</p><button type="button" class="btn btn-s" onclick="loadWorkCenterHealth()">Проверить снова</button>');
}

const WORK_CENTER_FLEET_KINDS = new Map([
  ['account','Аккаунт'], ['channel','Канал'], ['group','Группа'], ['bot','Бот'], ['unknown','Тип не определён']
]);
const WORK_CENTER_FLEET_ROLES = new Map([['owner','владелец'], ['admin','администратор'], ['member','участник']]);
const WORK_CENTER_FLEET_PAGE = 50;
let registrySeq = 0;
let registryTimer;
let registrySnapshot = null;
let registryOffset = 0;
let registryViews = [];
let registryViewsSeq = 0;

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
  const epoch = ++registryViewsSeq;
  select.disabled = true;
  select.replaceChildren(new Option('Выбрать',''));
  registryViews = [];
  txt('workCenterFleetViewStatus','');
  try {
    const data = await api('/api/miniapp/views?kind=registry');
    if (epoch !== registryViewsSeq || !workCenterShown()) return;
    registryViews = Array.isArray(data.views) ? data.views : [];
    registryViews.forEach(v => select.add(new Option(String(v.name),String(v.id))));
  } catch (_) {
    if (epoch === registryViewsSeq) txt('workCenterFleetViewStatus','Не удалось загрузить сохранённые виды.');
  } finally {
    if (epoch === registryViewsSeq) select.disabled = false;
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
  const view = registryViews.find(v => String(v.id) === id);
  if (!view || !/^[0-9]+$/.test(id)) { toast('Выберите сохранённый вид'); return; }
  if (!await askConfirm('Удалить вид «'+view.name+'»? Ресурсы не изменятся.')) return;
  try {
    await api('/api/miniapp/views/'+id, {method:'DELETE'});
    await loadWorkCenterFleetViews();
    toast('Вид удалён');
  } catch(e) { toast(errRu(e,'Не удалось удалить вид')); }
}

function applyWorkCenterFleetView(id) {
  const view = registryViews.find(v => String(v.id) === id);
  if (view) setRegistryInputs(view.params || {});
}

function setRegistryInputs(p) {
  document.getElementById('workCenterFleetQuery').value = String(p.q || '').slice(0,120);
  document.getElementById('workCenterFleetKind').value = WORK_CENTER_FLEET_KINDS.has(p.kind) ? p.kind : 'all';
  document.getElementById('workCenterFleetRole').value = WORK_CENTER_FLEET_ROLES.has(p.role) || p.role==='unknown' ? p.role : 'all';
  document.getElementById('workCenterFleetAttention').checked = p.attention === '1';
  setWorkCenterFleetFilters();
}

function findWorkCenterFleetAccount(ref) {
  if (!/^account:[0-9]+$/.test(ref)) return;
  document.getElementById('workCenterFleetViews').value = '';
  setRegistryInputs({q:ref,kind:'account'});
}


function workCenterFleetOpened() {
  if (!workCenterShown()) return;
  if (document.getElementById('workCenterFleet')?.open) {
    loadWorkCenterFleet();
    loadWorkCenterFleetViews();
  } else {
    clearTimeout(registryTimer);
    // A request from a closed panel must not modify a later view.
    ++registrySeq;
    ++registryViewsSeq;
  }
}

function setWorkCenterFleetFilters(debounce = false) {
  clearTimeout(registryTimer);
  ++registrySeq;
  registryOffset = 0;
  registrySnapshot = null;
  txt('workCenterFleetBody','');
  txt('workCenterFleetCoverage','');
  txt('workCenterFleetStatus','Обновляю результаты…');
  if (debounce) registryTimer = setTimeout(loadWorkCenterFleet, 250);
  else loadWorkCenterFleet();
}

async function loadWorkCenterFleet(offset = registryOffset, moveToResults = false) {
  clearTimeout(registryTimer);
  const panel = document.getElementById('workCenterFleet');
  if (!panel?.open || !workCenterShown()) return;
  const body = document.getElementById('workCenterFleetBody');
  const {q,kind,attention,role} = workCenterFleetFilters();
  const session = TK, key = JSON.stringify([session,q,kind,attention,offset,role]);
  const seq = ++registrySeq;
  registryOffset = offset;
  const previous = registrySnapshot?.key === key ? registrySnapshot : null;
  txt('workCenterFleetStatus','Загружаю реестр…');
  if (!previous) { txt('workCenterFleetBody',''); txt('workCenterFleetCoverage',''); }
  for (const button of body.querySelectorAll('button')) button.disabled = true;
  body.setAttribute('aria-busy','true');
  try {
    const [data,{renderWorkCenterFleet}] = await Promise.all([
      api('/api/miniapp/fleet/registry?'+new URLSearchParams({q,kind,attention,offset:String(offset),role})),
      import('/miniapp/work_center_fleet_rows.js')
    ]);
    if (seq !== registrySeq || session !== TK || !workCenterShown() || !panel.open) return;
    if (!Array.isArray(data?.items) || !Number.isSafeInteger(data.total) || data.total < 0 ||
        data.offset !== offset || data.items.length > WORK_CENTER_FLEET_PAGE || typeof data.has_more !== 'boolean') {
      throw new Error('Некорректный ответ реестра');
    }
    // The filtered set can shrink between visits; never strand users past its end.
    if (offset && data.items.length === 0 && data.total <= offset) {
      return await loadWorkCenterFleet(0, moveToResults);
    }
    const date = new Date();
    registrySnapshot = {key,data,time:date.toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'})};
    renderWorkCenterFleet(registrySnapshot, {txt,num,esc,body,findWorkCenterFleetAccount,WORK_CENTER_FLEET_KINDS,WORK_CENTER_FLEET_ROLES,WORK_CENTER_FLEET_PAGE});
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
    if (seq !== registrySeq || session !== TK || !workCenterShown() || !panel.open) return;
    const keepSnapshot = previous && ![401,403,404].includes(e?.status);
    if (!keepSnapshot) { registrySnapshot = null; txt('workCenterFleetCoverage',''); }
    txt('workCenterFleetStatus',keepSnapshot
      ? 'Сбой обновления, данные могут устареть.'
      : 'Не удалось загрузить реестр.');
    const retry = '<button type="button" class="btn btn-s" id="workCenterFleetRetry" onclick="loadWorkCenterFleet()">Повторить</button>';
    document.getElementById('workCenterFleetRetry')?.remove();
    if (keepSnapshot) body.insertAdjacentHTML('afterbegin', retry);
    else txt('workCenterFleetBody', retry);
  } finally {
    if (seq === registrySeq) body.setAttribute('aria-busy','false');
  }
}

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
    const [data,{renderWorkCenterReceiptRows}] = await Promise.all([
      api('/api/miniapp/uch/bulk/results'), import('/miniapp/work_center_receipt_rows.js')
    ]);
    if (epoch !== workCenterReceiptEpoch || !panel.open || !workCenterShown()) return;
    if (!Array.isArray(data.results) || data.results.length > 20) throw new Error('Неверный ответ');
    if (!data.results.length) {
      txt('workCenterReceiptList','<p>Подтверждённых правок в новой истории пока нет.</p>');
      return;
    }
    txt('workCenterReceiptList', renderWorkCenterReceiptRows(data.results, {esc,num,workCenterTime}));
  } catch (_) {
    if (epoch !== workCenterReceiptEpoch || !panel.open || !workCenterShown()) return;
    txt('workCenterReceiptList','<p>Не удалось загрузить историю.</p><button type="button" class="btn btn-s" onclick="loadWorkCenterReceipts()">Повторить</button>');
  }
}
