// ── «Журнал действий»: что именно делалось в аккаунте ──────────────────────
// РАЗРЫВ. Журнал шагов операций (operation_log) писался всегда: каждая цель,
// каждый отказ, каждая пауза. Ручка /api/miniapp/audit отдавала его страницами
// ещё с прошлых итераций — и её НИКТО не звал: во всём мини-аппе не было ни
// одной кнопки. Владелец видел итог операции («приглашено 12 из 20»), но не
// мог ответить на вопрос «а кого именно не пригласило и почему», и шёл
// спрашивать это у поддержки.
//
// Экран отвечает ровно на него: строка на шаг, с целью, итогом и причиной,
// страницами (общая дверь UI.more + _page_meta), с отбором по исходу и
// поиском по цели. Плюс состав команды (/api/miniapp/team/members): кто ещё
// работает в этом рабочем пространстве и когда был активен.
'use strict';

let AL_ROWS = [], AL_PAGE = null, AL_OFFSET = 0, AL_LOADING = false,
    AL_VERDICT = '', AL_QUERY = '', AL_MEMBERS = null, AL_MEMBERS_TOTAL = null;
// Окно журнала. Уборка держит строки завершённых операций 30 суток, а экран
// брал только неделю: двухнедельная операция в базе ЕСТЬ, а на экране её нет,
// и владелец думает, что журнал стёрся.
let AL_DAYS = 7;
const AL_LIMIT = 50;

const AL_VERDICTS = [
  ['', 'Все шаги'],
  ['ok', '✅ Удалось'],
  ['failed', '❌ Не удалось'],
  ['skipped', '⏭ Пропущено'],
];

let alSeq=0, alTimer, alTeamSeq=0, alPageSession, alFilterSession;
function alShown() { return !!document.getElementById('s-actionlog')?.classList.contains('show'); }
function openActionLog() {
  push('s-actionlog');
  loadActionLog();
  loadActionLogTeam();
}
async function loadActionLog(more=false) {
  // A debounced search may fire after Back; don't query or reset a hidden view.
  if(!alShown()) return;
  if(_alSyncFilterSession()) more=false;
  if(more && (AL_LOADING || !AL_PAGE?.has_more)) return;
  if(more && alPageSession!==_editorAuth()) return loadActionLog(false);
  clearTimeout(alTimer);
  const seq=++alSeq, session=_editorAuth(), offset=more?AL_OFFSET:0;
  const visible=()=>seq===alSeq && alShown();
  const current=()=>visible() && session===_editorAuth() && TK!==false;
  const sessionChanged=()=>{ if(visible()) _alInvalidateSession(); };
  AL_LOADING=true;
  txt('alMore','Загрузка…');
  if(!more) {
    _alClearRows();
    _alFilters();
    txt('alDaysSeg', _alDaysSeg());
  }
  try {
    const p=new URLSearchParams({q:AL_QUERY,verdict:AL_VERDICT,days:AL_DAYS});
    p.set('limit', AL_LIMIT); p.set('offset', offset);
    const d=await api('/api/miniapp/audit?'+p,{editorScope:session,editorActive:visible});
    if(!current()) { sessionChanged(); return; }
    if(!_alValidPage(d,offset)) throw new Error('invalid audit page');
    const rows=d.entries;
    AL_OFFSET=offset+rows.length;
    AL_PAGE=d.page;
    alPageSession=session;
    const seen=new Set(AL_ROWS.map(r=>String(r.entry_id)));
    for(const row of rows) {
      const id=String(row.entry_id);
      if(seen.has(id)) continue;
      seen.add(id);
      AL_ROWS.push(row);
    }
    _alRender();
  } catch(e) {
    if(!current()) { sessionChanged(); return; }
    const denied=e?.status===401 || e?.status===403;
    if(denied) _alClearRows();
    const message=denied?'Нет доступа к журналу. Откройте его заново.':
      more?'Не удалось загрузить следующую страницу. Уже загруженные строки сохранены.':
      'Не удалось подтвердить данные журнала. Повторите загрузку.';
    txt('alMore',errHtml(message,retryCall('loadActionLog',more&&!denied)));
  } finally {
    if(seq===alSeq) AL_LOADING=false;
  }
}
function _alClearRows() {
  AL_ROWS=[]; AL_OFFSET=0; AL_PAGE=null; alPageSession=undefined;
  txt('alList','');
}
function _alResetSessionData() {
  AL_VERDICT=AL_QUERY='';
  const input=document.getElementById('alSearch');
  if(input) input.value='';
  _alClearRows();
  ++alTeamSeq;
  AL_MEMBERS=AL_MEMBERS_TOTAL=null;
  txt('alTeam','');
}
function _alInvalidateSession() {
  ++alSeq;
  clearTimeout(alTimer);
  AL_LOADING=false;
  alFilterSession=_editorAuth();
  _alResetSessionData();
  txt('alMore',errHtml('Сеанс изменился. Откройте журнал заново.','back()'));
}
function _alSyncFilterSession() {
  const session=_editorAuth();
  const changed=alFilterSession!==undefined&&alFilterSession!==session;
  alFilterSession=session;
  if(changed) _alResetSessionData();
  return changed;
}
function _alValidPage(d, offset) {
  const p=d?.page, rows=d?.entries;
  return Array.isArray(rows)&&!!p&&p.offset===offset&&p.limit===AL_LIMIT&&p.shown===rows.length&&
    rows.length<=AL_LIMIT&&rows.every(r=>r&&/^[1-9][0-9]*$/.test(String(r.entry_id)))&&
    typeof p.has_more==='boolean'&&
    (p.total==null||(Number.isSafeInteger(p.total)&&p.total>=0&&(!rows.length||offset+rows.length<=p.total)&&
      p.has_more===(offset+rows.length<p.total)))&&
    (!p.has_more||rows.length>0);
}
async function loadActionLogTeam() {
  const seq=++alTeamSeq, session=_editorAuth();
  const visible=()=>seq===alTeamSeq && alShown();
  const current=()=>visible() && session===_editorAuth() && TK!==false;
  txt('alTeam','');
  try {
    const d=await api('/api/miniapp/team/members?limit=200',{editorScope:session,editorActive:visible});
    if(!current()) { if(visible()) _alInvalidateSession(); return; }
    AL_MEMBERS=listOf(d,'members');
    AL_MEMBERS_TOTAL=d.total ?? AL_MEMBERS.length;
    _alRenderTeam();
  } catch(e) {
    if(!current()) { if(visible()) _alInvalidateSession(); return; }
    txt('alTeam',errHtml(errRu(e,'Не удалось загрузить команду'),'loadActionLogTeam()'));
  }
}
function loadMoreActionLog() { loadActionLog(true); }
function _alFilters() {
  const box=document.getElementById('alChips');
  if(!box.children.length) box.innerHTML=AL_VERDICTS.map(([k,label])=>
    `<button type="button" class="chip" style="min-height:44px" data-v="${k}" onclick="alSetVerdict('${k}')">${label}</button>`).join('');
  for(const btn of box.children) {
    const on=btn.dataset.v===AL_VERDICT;
    btn.classList.toggle('on',on);
    btn.setAttribute('aria-pressed',on);
  }
}
function alSetVerdict(v) {
  if (!AL_VERDICTS.some(([key])=>v===key)) return;
  _alSyncFilterSession();
  AL_VERDICT=v;
  loadActionLog();
}
function alSearch(q) {
  _alSyncFilterSession();
  AL_QUERY=q.trim().slice(0,120);
  ++alSeq;
  clearTimeout(alTimer);
  _alClearRows();
  AL_LOADING=false;
  txt('alMore','Поиск…');
  alTimer=setTimeout(()=>loadActionLog(),250);
}
function alResetFilters() {
  AL_VERDICT=AL_QUERY=document.getElementById('alSearch').value='';
  loadActionLog();   // окно не трогаем: это не отбор, а глубина журнала
}
// Журнал без выгрузки — не журнал: разобраться, почему вчера сорвалась
// рассылка, листая по двести строк в телефоне, нельзя, а приложить это к
// разбору с напарником — тем более. Отбор в файле ТОТ ЖЕ, что на экране, и
// стоит всегда на одном месте запроса, даже пустой.
function alCsv() {
  return openTicketLink('/api/miniapp/audit.csv?q=' + encodeURIComponent(AL_QUERY)
    + '&verdict=' + encodeURIComponent(AL_VERDICT)
    + '&days=' + encodeURIComponent(AL_DAYS),
  '✅ Файл журнала открывается…');
}

// Окно журнала переключает СЕРВЕР: месяц — это другие строки, а не другой
// отбор показанных. Дольше месяца показывать нечего: уборка держит журнал
// завершённых операций 30 суток, и обещать больше значило бы врать.
function alDays(d) {
  const want = (Number(d) === 30) ? 30 : 7;
  if (want === AL_DAYS) return;
  _alSyncFilterSession();
  AL_DAYS = want;
  loadActionLog();
}

function _alDaysSeg() {
  return '<div class="seg" style="margin:0 16px 8px">'
    + [[7, 'Неделя'], [30, 'Месяц']].map(function (o) {
      return '<div class="seg-opt' + (AL_DAYS === o[0] ? ' on' : '') + '" role="button" '
        + 'tabindex="0" onclick="alDays(' + o[0] + ')">' + o[1] + '</div>';
    }).join('')
    + '</div>';
}

function _alVerdictIcon(st) {
  const s = String(st || '');
  if (s === 'ok' || s === 'done' || s === 'success') return '✅';
  if (s === 'failed' || s === 'error') return '❌';
  if (s === 'skipped' || s === 'deferred') return '⏭';
  return '•';
}

function _alRender() {
  const rows=AL_ROWS;
  if (!rows.length) {
    // Пустота называет ОКНО: «за неделю нет совпадений» под отбором месяца
    // было бы неправдой, а ещё оно прячет подсказку, что месяц доступен.
    txt('alList',empty('🔍', AL_DAYS === 30 ? 'За месяц нет совпадений' : 'За неделю нет совпадений',
      AL_DAYS === 30 ? 'Измените запрос или исход. Дольше месяца журнал не хранится.'
                     : 'Измените запрос или исход — или посмотрите за месяц.',
      {label: AL_DAYS === 30 ? 'Сбросить' : 'Показать за месяц',
       fn: AL_DAYS === 30 ? 'alResetFilters()' : 'alDays(30)'}));
    txt('alMore','');
    return;
  }
  let _day = '';
  txt('alList', rows.map(r => {
    const day = nfDayLabel(r.created_at);
    const sep = day && day !== _day ? `<div class="nav-cat">${esc(day)}</div>` : '';
    _day = day || _day;
    const when = r.created_at ? ago(r.created_at) : '';
    const title = String(r.target || r.label || ('Операция #' + (r.op_id || '')));
    const sub = [r.op_type ? opRu(r.op_type) : '', r.op_id ? '#' + r.op_id : '', when]
      .filter(Boolean).join(' · ');
    return sep + `<div class="li" style="display:block;padding:11px 14px">
      <div style="display:flex;align-items:center;gap:10px">
        <div class="ava">${esc(_alVerdictIcon(r.status))}</div>
        <div class="li-body">
          <div class="li-name">${esc(title)}</div>
          <div class="li-sub">${esc(sub)}</div>
        </div>
        ${r.op_id ? `<button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="openOpDetail(${Number(r.op_id)})">Операция →</button>` : ''}
      </div>
      ${r.message ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px;white-space:pre-line">${esc(r.message)}</div>` : ''}
    </div>`;
  }).join(''));
  txt('alMore', _alMoreHtml()
    + '<div style="margin:8px 0"><button type="button" class="btn btn-s" style="width:100%" '
    + 'onclick="alCsv()">⬇️ Журнал файлом (CSV)</button></div>');
}

function _alMoreHtml() {
  const shown = AL_ROWS.length;
  if (AL_PAGE && !AL_PAGE.has_more && AL_PAGE.total!=null && AL_PAGE.total!==shown) {
    // При вставках/удалениях между страницами OFFSET может дать повтор или
    // пропуск. Конец страницы подтверждён, полнота списка — нет.
    return `<div class="ui-more-note">Показано ${num(shown)} уникальных строк. Журнал изменился при просмотре.</div>
      <button type="button" class="ui-more-btn" onclick="loadActionLog()">Обновить список</button>`;
  }
  return UI.more({
    shown: shown,
    total: AL_PAGE ? AL_PAGE.total : null,
    maybeMore: !!(AL_PAGE && AL_PAGE.has_more),
    fn: 'loadMoreActionLog',
    allLabel: AL_DAYS === 30 ? 'Совпадений за месяц' : 'Совпадений за неделю',
  });
}

function _alRenderTeam() {
  const box = document.getElementById('alTeam');
  if (!box) return;
  const m = AL_MEMBERS || [];
  if (!m.length) { box.innerHTML = ''; return; }
  // Состав команды — это управление доступом: участник, не попавший в
  // ответ, доступ сохраняет, а владелец его не видит. Потолок назван.
  const total = (AL_MEMBERS_TOTAL != null) ? AL_MEMBERS_TOTAL : m.length;
  const cut = total > m.length
    ? `<div style="padding:2px 16px 8px;font-size:var(--fs-xs);color:var(--hint)">Показано ${num(m.length)} из ${num(total)} — остальных видно в настройках пространства</div>`
    : '';
  box.innerHTML = `<div class="sec">👥 Кто работает в пространстве · ${num(total)}</div>` + cut + `<div class="lst">` +
    m.map(p => {
      const name = String(p.display_name || p.username || p.user_id || '');
      const role = String(p.role || '');
      const seen = p.last_active_at ? ago(p.last_active_at) : 'не заходил';
      return `<div class="li"><div class="ava">${esc((name[0] || '?').toUpperCase())}</div>
        <div class="li-body"><div class="li-name">${esc(name)}</div>
        <div class="li-sub">${esc([role, seen].filter(Boolean).join(' · '))}</div></div></div>`;
    }).join('') + '</div>';
}
