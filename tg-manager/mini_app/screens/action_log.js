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
const AL_LIMIT = 50;

const AL_VERDICTS = [
  ['', 'Все шаги'],
  ['ok', '✅ Удалось'],
  ['failed', '❌ Не удалось'],
  ['skipped', '⏭ Пропущено'],
];

async function openActionLog() {
  push('s-actionlog');
  AL_ROWS = []; AL_OFFSET = 0; AL_PAGE = null;
  txt('alList', '<div class="spin-wrap"><div class="spin"></div></div>');
  await loadActionLog();
}

async function loadActionLog(more) {
  if (AL_LOADING) return;
  AL_LOADING = true;
  try {
    if (!more) { AL_OFFSET = 0; AL_ROWS = []; }
    const p = new URLSearchParams();
    p.set('limit', AL_LIMIT);
    p.set('offset', AL_OFFSET);
    const d = await api('/api/miniapp/audit?' + p.toString());
    const rows = listOf(d, 'entries');
    AL_ROWS = AL_ROWS.concat(rows);
    AL_OFFSET += rows.length;
    AL_PAGE = d.page || null;
    _alRender();
    // Состав команды спрашиваем один раз: он не меняется от листания
    // журнала, а лишний запрос на каждую страницу — это трафик владельца.
    if (AL_MEMBERS === null) await loadActionLogTeam();
  } catch (e) {
    if (more) toast('⚠️ ' + errRu(e, 'Не удалось подгрузить журнал'));
    else txt('alList', errHtml(errRu(e, 'Не удалось загрузить журнал действий'),
                               retryCall('loadActionLog')));
  } finally { AL_LOADING = false; }
}

async function loadActionLogTeam() {
  try {
    const d = await api('/api/miniapp/team/members?limit=200');
    AL_MEMBERS = listOf(d, 'members');
    AL_MEMBERS_TOTAL = (d && d.total != null) ? Number(d.total) : AL_MEMBERS.length;
  } catch (e) {
    // Команда — дополнение к журналу, а не он сам: её сбой не должен
    // стирать уже показанные строки. Пустой список и молчание.
    AL_MEMBERS = [];
    AL_MEMBERS_TOTAL = 0;
  }
  _alRenderTeam();
}

function alMore() { AL_OFFSET = AL_ROWS.length; loadActionLog(true); }

function alSetVerdict(v) {
  AL_VERDICT = (AL_VERDICT === v) ? '' : v;
  _alRender();
}

function alSearch(q) {
  AL_QUERY = String(q || '').trim();
  _alRender();
}

function alResetFilters() {
  AL_VERDICT = ''; AL_QUERY = '';
  const el = document.getElementById('alSearch');
  if (el) el.value = '';
  _alRender();
}

// Отбор держим НА ФРОНТЕ по уже полученным страницам и говорим об этом
// честной подписью: ручка журнала не принимает ни исход, ни строку поиска, и
// «нашлось 3» по тридцати загруженным строкам из двухсот — это не ответ на
// вопрос «сколько всего не удалось».
function _alVisible() {
  return AL_ROWS.filter(r => {
    if (AL_VERDICT && String(r.status || '') !== AL_VERDICT) return false;
    if (!AL_QUERY) return true;
    // Регистр приводим ЗДЕСЬ, у самого сравнения, а не в обработчике ввода:
    // сравнение — это свойство отбора, и запрос сюда приходит не только из
    // поля (экран перерисовывается и после «Загрузить ещё»).
    const needle = String(AL_QUERY).toLocaleLowerCase('ru-RU');
    const hay = [r.target, r.label, r.op_type, r.message]
      .map(x => String(x == null ? '' : x).toLocaleLowerCase('ru-RU')).join(' ');
    return hay.includes(needle);
  });
}

function _alVerdictIcon(st) {
  const s = String(st || '');
  if (s === 'ok' || s === 'done' || s === 'success') return '✅';
  if (s === 'failed' || s === 'error') return '❌';
  if (s === 'skipped' || s === 'deferred') return '⏭';
  return '•';
}

function _alRender() {
  txt('alChips', AL_VERDICTS.map(([k, label]) =>
    `<span class="chip${AL_VERDICT === k ? ' on' : ''}" role="button" tabindex="0" ` +
    `onclick="alSetVerdict('${escJs(k)}')">${esc(label)}</span>`).join(''));

  const rows = _alVisible();
  if (!rows.length) {
    txt('alList', (AL_VERDICT || AL_QUERY)
      ? empty('🔍', 'Ничего не найдено',
              'Среди загруженных шагов нет подходящих. Загрузите ещё страницу или снимите отбор.',
              { label: '✖️ Сбросить отбор', fn: 'alResetFilters()' })
      : empty('🧾', 'Журнал пуст',
              'Здесь появится каждый шаг ваших операций: кого обработали, что получилось и почему не получилось. Журнал хранится неделю.'));
    txt('alMore', _alMoreHtml());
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
        ${r.op_id ? `<button class="btn btn-s" style="padding:6px 10px;font-size:12px" onclick="openOpDetail(${Number(r.op_id)})">Операция →</button>` : ''}
      </div>
      ${r.message ? `<div style="font-size:12px;color:var(--hint);margin-top:6px;white-space:pre-line">${esc(r.message)}</div>` : ''}
    </div>`;
  }).join(''));
  txt('alMore', _alMoreHtml());
}

function _alMoreHtml() {
  const shown = AL_ROWS.length;
  const filtered = (AL_VERDICT || AL_QUERY) ? _alVisible().length : null;
  const note = filtered === null ? '' :
    `<div class="ui-more-note">По отбору: ${num(filtered)} из ${num(shown)} загруженных</div>`;
  return note + UI.more({
    shown: shown,
    total: AL_PAGE ? AL_PAGE.total : null,
    maybeMore: !!(AL_PAGE && AL_PAGE.has_more),
    fn: 'alMore()',
    allLabel: 'Показан весь журнал за неделю',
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
    ? `<div style="padding:2px 16px 8px;font-size:11px;color:var(--hint)">Показано ${num(m.length)} из ${num(total)} — остальных видно в настройках пространства</div>`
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
