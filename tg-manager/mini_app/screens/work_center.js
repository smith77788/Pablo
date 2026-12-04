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
