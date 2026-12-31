'use strict';
/* Операции: лаунчер, экран и журнал операции, аналитика, воронки, конкуренты, сетевая рассылка, CRM, аудитория, разогрев, расписание и шаблоны.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Создать операцию: категорийный лаунчер ──────────────────────
function openOpCreate() {
  push('s-opcreate');
  const html = OP_CREATE_CATS.map(cat=>`
    <div class="sec">${cat.title}</div>
    <div class="lst">${cat.items.map(it=>`
      <div class="row tap" onclick="closeOpCreateAnd('${it.fn}')">
        <div class="row-ico" style="background:var(--bg-blue-16)">${it.ico}</div>
        <div class="row-body">
          <div class="row-name">${it.name}</div>
          <div class="row-val" style="color:var(--hint)">${it.sub}</div>
        </div>
        <span class="chev">›</span>
      </div>`).join('')}</div>
  `).join('');
  txt('opCreateList', html);
}

function closeOpCreateAnd(fn) {
  // Уходим с экрана создания и открываем выбранный лаунчер
  if (STACK[STACK.length-1]==='s-opcreate') back();
  const f = window[fn];
  if (typeof f === 'function') f();
  else toast('⚠️ Модуль недоступен');
}

function _opsReload() {
  OPS_ROWS = []; OPS_OFFSET = 0; OPS_TOTAL = 0;
  const box = document.getElementById('opsLoadMore'); if (box) box.innerHTML = '';
  txt('opsList', '<div class="spin-wrap"><div class="spin"></div></div>');
  loadOps();
}

function onOpsType(v) { OPS_TYPE = v || ''; _opsReload(); }

function onOpsDays(v) { OPS_DAYS = v || ''; _opsReload(); }

function toggleOpsSelect() {
  OPS_SEL_MODE = !OPS_SEL_MODE;
  OPS_SEL.clear();
  const b = document.getElementById('opsSelBtn');
  if (b) b.textContent = OPS_SEL_MODE ? '✖️ Готово' : '☑️ Выбрать';
  renderOps();
}

function toggleOpSel(id) {
  if (OPS_SEL.has(id)) OPS_SEL.delete(id); else OPS_SEL.add(id);
  renderOps();
}

function selectAllOps() { OPS_ROWS.forEach(o => OPS_SEL.add(o.id)); renderOps(); }

async function cancelSelectedOps() {
  const ids = OPS_ROWS.filter(o => OPS_SEL.has(o.id) && ['pending','running','paused'].includes(o.status)).map(o => o.id);
  if (!ids.length) return;
  if (!(await askConfirm(`Отменить ${ids.length} ${plural(ids.length,'операцию','операции','операций')}? Вернуть их в очередь будет нельзя — только повторить заново.`))) return;
  let ok = 0, lastErr = null;
  for (const id of ids) {
    try { await api('/api/miniapp/operation/'+id+'/cancel', {method:'POST'}); ok++; _opProgressMarkCancelled(id); } catch(e) { lastErr = e; }
  }
  // Недошедшие видны в итоге («N из M») вместе с причиной последнего отказа.
  toast(ok === ids.length ? `⚠️ Отменено: ${ok}` : `⚠️ Отменено ${ok} из ${ids.length}${lastErr ? ': ' + errRu(lastErr, 'ошибка') : ''}`);
  OPS_SEL.clear(); loadOps();
}

async function retrySelectedOps() {
  const ids = OPS_ROWS.filter(o => OPS_SEL.has(o.id) && opCanRetry(o)).map(o => o.id);
  if (!ids.length) return;
  if (!(await askConfirm(`Повторить ${ids.length} ${plural(ids.length,'операцию','операции','операций')}? Уже обработанные цели заново не берутся.`))) return;
  let ok = 0, lastErr = null;
  for (const id of ids) {
    try { await api('/api/miniapp/operation/'+id+'/retry', {method:'POST'}); ok++; } catch(e) { lastErr = e; }
  }
  toast(ok === ids.length ? `✅ Поставлено повторно: ${ok}` : `⚠️ Поставлено ${ok} из ${ids.length}${lastErr ? ': ' + errRu(lastErr, 'ошибка') : ''}`);
  OPS_SEL.clear(); loadOps();
}

function onOpsSearch(v) {
  const next = (v || '').trim();
  if (next === OPS_SEARCH) return;
  OPS_SEARCH = next;
  clearTimeout(_opsSearchT);
  // Устаревший срез нельзя догружать или использовать для действий даже
  // в течение задержки перед поиском.
  const revision = ++OPS_LOAD_REVISION;
  OPS_SEARCH_UNVERIFIED = true;
  OPS_LOADING = false;
  OPS_LAST_COUNTS = null;
  OPS_SEL.clear();
  OPS_ROWS = []; OPS_OFFSET = 0; OPS_TOTAL = 0;
  txt('opsLoadMore', '');
  txt('opsSelBar', '');
  txt('opsKpi', '');
  txt('opsList', '<div class="spin-wrap"><div class="spin"></div></div>');
  _opsSearchT = setTimeout(() => {
    _opsSearchT = null;
    if (revision === OPS_LOAD_REVISION && STACK.at(-1) === 's-ops') loadOps();
  }, 350);
}

// ── «Время от запуска до результата» (перенесено из index.html) ──
function _resetOpsTiming() {
  ++OPS_TIMING_RUN;
  OPS_TIMING_TARGET = null;
  const section = document.getElementById('opsTiming');
  section.open = false;
  section.hidden = OPS_PROJECT_ID !== null;
  elOpsTiming('Read').disabled = false;
  elOpsTiming('Report').replaceChildren();
  elOpsTiming('Message').textContent = '';
  import(new URL('operation_health_view.js', document.baseURI)).then(m => m.mount(section, '/api/miniapp/operations/health')).catch(() => {});
}
function elOpsTiming(suffix) { return document.getElementById('opsTiming' + suffix); }
// Обработчики висят на разметке (onchange/onclick), а не вешаются при старте:
// addEventListener на старте делал экран операций «нужным сразу», и ленивая
// страница тащила его разметку в первое открытие.
function _opsTimingPeriodChanged() {
  ++OPS_TIMING_RUN;
  OPS_TIMING_TARGET = null;
  elOpsTiming('Read').disabled = false;
  elOpsTiming('Report').replaceChildren();
  elOpsTiming('Message').textContent = 'Период изменён. Нажмите «Рассчитать».';
}
async function _readOpsTiming(target) {
  const token = TK, button = elOpsTiming('Read'), section = elOpsTiming('');
  if (button.disabled || !section.open || OPS_PROJECT_ID !== null || STACK.at(-1) !== 's-ops') return;
  const host = elOpsTiming('Report'), message = elOpsTiming('Message');
  host.replaceChildren();
  if (!token) { message.textContent = 'Откройте Mini App заново для доступа к отчёту.'; return; }
  const days = Number(elOpsTiming('Days').value);
  if (![1, 7, 30].includes(days)) return;
  OPS_TIMING_TARGET = target;
  const run = ++OPS_TIMING_RUN;
  const current = () => run === OPS_TIMING_RUN && TK === token
    && OPS_PROJECT_ID === null && STACK.at(-1) === 's-ops';
  const goBack = target?.parent ? () => {
    if (current()) void _readOpsTiming(target.parent);
  } : null;
  button.disabled = true;
  message.textContent = 'Считаем время по журналу…';
  try {
    const { renderOwnerOperationTiming } = await import(new URL('operation_timing_view.js', document.baseURI));
    if (!current()) return;
    const params = target ? {start:target.start,end:target.end} : {days:String(days)};
    const r = await fetchT('/api/miniapp/operation_timing?' +
      new URLSearchParams({...params,limit:'1000'}), {
        method:'GET',headers:{Authorization:'Bearer '+token},cache:'no-store',
      },5000);
    if (!r.ok) throw Object.assign(new Error('timing unavailable'),{status:r.status});
    const body = await r.json();
    if (!current()) return;
    renderOwnerOperationTiming(host,body,{
      days,window:target,label:opRu,
      onSlice: interval => {
        if (!current()) return;
        const parent = target || {
          start:body.sample.window_start,end:body.sample.window_end,parent:null,
        };
        void _readOpsTiming({...interval,parent});
      },
      onBack: goBack,
    });
    message.textContent = 'Расчёт завершён.';
  } catch (e) {
    if (!current()) return;
    message.textContent = e?.status === 401 ? 'Нет доступа. Откройте Mini App заново.'
      : e?.status === 400 ? 'Сервер отклонил период. Выберите другой период или обновите Mini App.'
      : 'Отчёт недоступен. Нажмите «Рассчитать», чтобы повторить.';
    if (goBack) {
      const back = document.createElement('button');
      back.type = 'button';
      back.className = 'btn btn-s';
      back.style.minHeight = '44px';
      back.textContent = 'К предыдущему интервалу';
      back.addEventListener('click',goBack);
      host.append(back);
    }
  } finally {
    if (run === OPS_TIMING_RUN) {
      button.disabled = false;
      if (!current()) message.textContent = '';
    }
  }
}

// Открыть очередь операций сразу на нужном срезе. Нужно, чтобы число в
// Пульс-отчёте («Ошибок за 24ч: 7») вело ровно к тем строкам, которые его дали,
// а не на общий список, где этот срез надо искать руками.
function opsGo(status) {
  if (OPS_PROJECT_ID !== null) { OPS_SEL.clear(); OPS_EXPORT_EPOCH++; }
  OPS_PROJECT_ID = null;
  _resetOpsTiming();
  document.getElementById('opsTitle').textContent = '⚙️ Операции';
  OPS_SEARCH = ''; OPS_FILTER = status || null;
  const i = document.getElementById('opsSearch'); if (i) i.value = '';
  if (status === 'active') {
    // В значок входят все ожидающие и выполняемые задачи владельца,
    // независимо от фильтра, выбранного при прошлом посещении журнала.
    clearTimeout(_opsSearchT);
    _opsSearchT = null;
    OPS_TYPE = ''; OPS_DAYS = ''; OPS_ERRORS_ONLY = false;
    const type = document.getElementById('opsType'); if (type) type.value = '';
    const days = document.getElementById('opsDays'); if (days) days.value = '';
    _opsErrBtnState();
    OPS_LAST_COUNTS = null;
    OPS_SEL_MODE = false;
    OPS_SEL.clear();
    const select = document.getElementById('opsSelBtn'); if (select) select.textContent = '☑️ Выбрать';
    _renderOpsSelBar();
    txt('opsKpi', '');
  }
  const want = status ? ("filterOps('" + status + "'") : 'filterOps(null';
  document.querySelectorAll('#ops-seg .seg-opt').forEach(o => {
    o.classList.toggle('on', (o.getAttribute('onclick') || '').indexOf(want) === 0);
  });
  OPS_ROWS = []; OPS_OFFSET = 0; OPS_TOTAL = 0;
  const box = document.getElementById('opsLoadMore'); if (box) box.innerHTML = '';
  push('s-ops');
  txt('opsList', '<div class="spin-wrap"><div class="spin"></div></div>');
  loadOps();
}

function toggleOpsErrorsOnly() {
  OPS_ERRORS_ONLY = !OPS_ERRORS_ONLY;
  _opsErrBtnState();
  OPS_ROWS = []; OPS_OFFSET = 0; OPS_TOTAL = 0;
  const box = document.getElementById('opsLoadMore'); if (box) box.innerHTML = '';
  txt('opsList', '<div class="spin-wrap"><div class="spin"></div></div>');
  loadOps();
}

async function loadMoreOps() {
  if (OPS_LOADING || OPS_ROWS.length >= OPS_TOTAL) return;
  OPS_LOADING = true;
  const box = document.getElementById('opsLoadMore');
  if (box) box.innerHTML = '<div class="spin-wrap" style="padding:8px"><div class="spin"></div></div>';
  const revision = OPS_LOAD_REVISION;
  const query = _opsQuery(OPS_OFFSET, OPS_PAGE);
  try {
    const d = await api(query);
    if (revision !== OPS_LOAD_REVISION || query !== _opsQuery(OPS_OFFSET, OPS_PAGE)) return;
    const more = d.operations||[];
    if (!more.length) { OPS_TOTAL = OPS_ROWS.length; }
    else {
      const known = new Set(OPS_ROWS.map(o=>String(o.id)));
      more.forEach(o => { if (!known.has(String(o.id))) OPS_ROWS.push(o); });
      OPS_OFFSET += more.length;
      if (d.total != null) OPS_TOTAL = d.total;
    }
    renderOps();
  } catch(e) {
    if (revision !== OPS_LOAD_REVISION || query !== _opsQuery(OPS_OFFSET, OPS_PAGE)) return;
    toast('⚠️ '+(errRu(e,'Ошибка')));
    if (box) box.innerHTML = '<button class="btn btn-s" onclick="loadMoreOps()" style="width:100%;font-size:var(--fs-md);padding:10px">↺ Повторить загрузку</button>';
  } finally { if (revision === OPS_LOAD_REVISION) OPS_LOADING = false; }
}

function opCopyReport() {
  if (!OPDET_REPORT) { toast('⚠️ Отчёт пуст'); return; }
  copyToClipboard(OPDET_REPORT, 'Отчёт скопирован');
}

// ── Экран операции: честное состояние, управление, исполнители ───
function opDetShowTargets(filter) {
  if (typeof opDetTab === 'function') opDetTab('targets');
  filterOpLog(filter);
  const sec = document.getElementById('oplogSec');
  if (sec && sec.scrollIntoView) { try { sec.scrollIntoView({behavior:'smooth', block:'start'}); } catch(_) {} }
}

// Живая карточка операции (перенесена из index.html). Строка «нет
// подтверждения в журнале» не кликается: отобрать такие цели журнал не может.
function _opLivePaint(host, snapshot) {
  if (!host) return;
  const active = document.activeElement;
  const key = host.contains(active) ? active.dataset?.opFocus : null;
  host.innerHTML = _opDetLiveHtml(snapshot);
  if (!key) return;
  const match = Array.from(host.querySelectorAll('[data-op-focus]')).find(el => el.dataset.opFocus === key);
  match?.focus({preventScroll:true});
}

function _opDetLiveHtml(o) {
  // Проверка каталога считает попытки по аккаунтам, а не итоги по каналам.
  const scan = o.op_type === 'reclassify_channels';
  // Срок хранения журнала истёк: остаток строк не описывает итог целиком.
  const t = scan || o.journal_unavailable === true || o.journal_pruned === true ? null : o.targets;
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n : null;
  const states = _opDetProgressStates(t);
  const queueTotal = count(o.total_items);
  // Journal totals can be only a count of observed rows when the queue
  // has no admitted size. Those rows are evidence, not a denominator.
  const total = queueTotal > 0 ? (t ? count(t.total) : queueTotal) : null;
  const journalDone = states?.find(x => x?.key === 'done');
  const rawDone = t ? (states ? (journalDone ? journalDone.n : 0) : null) : o.done_items;
  const knownDone = count(rawDone);
  const doneN = total > 0 && knownDone !== null ? Math.min(knownDone, total) : knownDone;
  // Единицы очереди и записи журнала без повторов не обязаны совпадать: пока
  // журнал не подтвердил часть очереди, доля выполнения была бы выдумкой.
  const gap = states?.find(x => x.key === 'unlogged')?.n || 0;
  const hasRatio = total > 0 && doneN !== null && !gap;
  const pct = hasRatio ? Math.min(99, Math.round(doneN / total * 100)) : 0;
  const now = _opNowLine(o);
  const timing = _opSnapshotTiming(o);
  let h = `<div class="lst" style="margin:12px 16px 0;padding:14px">
    <div style="font-size:var(--fs-sm);color:var(--hint)">${scan ? 'Обработано аккаунтов' : t ? 'По журналу завершено' : 'Обработано'}</div>`;
  if (doneN !== null) h += `<div style="font-size:24px;font-weight:700;line-height:1.2"><span data-op-read-count>${num(doneN)}</span>${hasRatio ?
    ` <span style="font-size:var(--fs-lg);font-weight:500;color:var(--hint)">из ${num(total)}</span>` : ''}</div>`;
  else h += '<div class="field-note">Счётчик не подтверждён.</div>';
  if (hasRatio) h += `<div class="prog" style="margin:8px 0 2px" aria-hidden="true"><div class="prog-fill"${t ? '' : ' data-op-bar="' + o.id + '"'} style="width:${pct}%"></div></div>
    <div class="field-note">${scan ? 'Счётчик попыток по очереди, не число успешных проверок или обновлённых карточек.' : (t ? 'По журналу целей' : 'По счётчику очереди') + ', не доля исходного плана.'}</div>`;
  else if (gap) h += `<div data-op-evidence-gap class="field-note">Счётчик очереди выше на ${num(gap)}. Журнал не подтверждает исход для этой разницы. Это не означает ни успеха, ни ошибки.</div>`;
  else if (!(total > 0)) h += '<div class="field-note">Объём не подтверждён.</div>';
  if (now) h += `<div id="opdetNow" style="font-size:var(--fs-md);margin-top:8px;white-space:pre-line">${esc(now)}</div>`;
  if (timing.cancellation !== null) h += `<div data-op-cancellation class="field-note">Отметка об отмене: ${esc(dt(timing.cancellation))}</div>`;
  const wallLabel = timing.stopping ? 'Прошло с создания к обновлению' : 'Всего с создания';
  const wallText = timing.cancelled && !timing.stopping ? 'Время окончательной остановки не записано.'
    : wallLabel + ': ' + (timing.wall === null ? 'не подтверждено' : _opDuration(timing.wall) + ' · включая ожидание');
  h += `<div data-op-wall class="field-note">${esc(wallText)}</div>`;
  if (timing.attempt) h += `<div data-op-attempt class="field-note">Текущая попытка: ${esc(_opDuration(timing.attempt.elapsed))}
    · с ${esc(_opClock(timing.attempt.started))}</div>`;
  if (timing.settledAttempt !== null) h += `<div data-op-settled-attempt class="field-note">От последнего запуска до итога: ${esc(_opDuration(timing.settledAttempt))}</div>`;
  if (o.journal_pruned === true) h += '<div class="field-note">Срок хранения журнала истёк. Показан счётчик очереди.</div>';
  else if (o.journal_unavailable === true) h += '<div class="field-note">Журнал временно недоступен. Показан счётчик очереди, без данных журнала.</div>';
  h += _opLastEventHtml(o);
  h += `<div id="opdetFresh" style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px">Обновлено в ${esc(_opClock(new Date().toISOString()))}</div></div>`;
  // Честные счётчики по целям: каждая цель ровно в одном состоянии.
  // Нажатие открывает журнал этих целей, если журнал умеет их отобрать.
  const st = states || [];
  if (st.length) {
    h += `<div class="lf-chips" style="padding:8px 16px 0;flex-wrap:wrap">` + st.map(x => {
      const dot = {done:'🟢', failed:'🔴', needs_check:'🟣', running:'🔵', waiting:'⏳',
                   deferred:'🟠', skipped:'⚪', cancelled:'⚫', untouched:'⚫', other:'⚪',
                   unlogged:'⚪'}[x.key] || '';
      const missing = x.key === 'unlogged';
      const label = missing ? 'Нет подтверждения в журнале' : x.label;
      const act = !missing && x.filter ? ` role="button" tabindex="0" data-op-focus="${esc(JSON.stringify([x.key,x.filter]))}" onclick="opDetShowTargets('${escJs(x.filter)}')"` : '';
      return `<span class="lf-chip"${act} title="${esc(label)}">${dot} ${esc(label)} ${_opLogNum(x.n)}</span>`;
    }).join('') + `</div>`;
  }
  return h;
}

// Действие с экрана операции: экран остаётся открытым и перечитывается,
// чтобы человек сразу увидел, что изменилось («Приостанавливается»,
// «Остановка запрошена»), а не возвращался в список гадать.
async function opDetAct(kind, id, run) {
  // «Остановить» спрашивает с точными целями и последствиями (services/op_screen.stop_confirm).
  const _sc = OPDET_SCREEN && String(OPDET_SCREEN.id) === String(id) && OPDET_SCREEN.screen && OPDET_SCREEN.screen.stop_confirm;
  if (kind === 'cancel') { if (await (_sc ? cancelOp(id, _sc) : cancelOp(id, true)) === false) return; }
  else if (kind === 'pause') await pauseOp(id);
  else if (kind === 'resume') await resumeOp(id);
  else if (kind === 'run_now') return runNowOp(id, run);
  if (String(OPLOG_ID) === String(id)) { try { await openOpDetail(id); } catch(_) {} }
}

async function opDetStopAccounts(opId) {
  const panel = document.getElementById('opdetExec'), scope = OPDET_SCREEN?.stopScope;
  const run = OPDET_RUN, rev = STACK_REV;
  const current = () => !!scope?.token && !!scope.proof && scope.proof === _deviceProof && scope === _editorAuth()
    && rev === STACK_REV && _opDetailCurrent(run) && String(OPLOG_ID) === String(opId)
    && panel?.isConnected && !panel.closest('[hidden]') && !document.hidden;
  if (!current() || panel.dataset.stopPending) return;
  const selected = () => Array.from(panel.querySelectorAll('.opdet-ex:checked'),
    input => Number(input.value)).filter(id => Number.isSafeInteger(id) && id > 0);
  const ids = selected();
  if (!ids.length) { toast('Отметьте аккаунты, которые снять'); return; }
  const active = () => current() && selected().join() === ids.join();
  panel.dataset.stopPending = '1';
  try {
    if (!(await askConfirm('Снять аккаунты ('+ids.length+')? Если снять всех, операция остановится.')) || !active()) return;
    const d = await api('/api/miniapp/operation/' + opId + '/stop_accounts',
      {method:'POST', body: JSON.stringify({account_ids:ids}), editorScope:scope, editorActive:active, noAuthReplay:true});
    if (!active()) return;
    if (d?.ok !== true) { toast('Снятие аккаунтов не подтверждено. Обновите карточку.'); return; }
    toast(d.message || 'Аккаунты сняты с операции');
    try { await openOpDetail(opId); } catch(_) {}
  } catch(e) {
    if (active()) toast('⚠️ ' + errRu(e, 'Не удалось снять аккаунты'));
  } finally { delete panel.dataset.stopPending; }
}

// ── Лог операции: кто именно и почему ───────────────────────────
function onOpLogSearch(v) {
  const run = OPDET_RUN, panel = document.getElementById('opdetJournal');
  if (!_opJournalRetained(run, panel)) return;
  const next = (v || '').trim();
  if (OPLOG_Q === next) return;
  const rev = ++OPLOG_REV;
  OPLOG_Q = next;
  clearTimeout(OPLOG_T);
  _opLogPendingSlice(document.getElementById('oplogList'));
  OPLOG_T = setTimeout(() => {
    if (_opJournalRetained(run, panel) && rev === OPLOG_REV) filterOpLog(OPLOG_FILTER);
  }, 350);
}

// Строка лога открывается целиком. Раньше строку нельзя было нажать, а текст
// обрезался на 160 символах: «что именно поменялось у этого бота» (было →
// стало) или полная причина ошибки оставались недоступны.
async function openOpLogRow(i) {
  const l = OPLOG_ROWS[i], run = OPDET_RUN;
  if (!l) return;
  try {
    const {showOperationLogRow} = await import(new URL('operation_log_row.js', document.baseURI));
    if (_opDetailCurrent(run) && OPLOG_ROWS[i] === l) showOperationLogRow(l, i, OPLOG_ROWS, _opLogBadge, _opLogStRu);
  } catch(e) { if (_opDetailCurrent(run)) toast(errRu(e)); }
}

// Строки одного аккаунта: из итога исполнителя («ошибок 40») к самим целям
// и причинам. 0 снимает срез.
function filterOpLogAcc(id, name) {
  OPLOG_ACC = Number(id) || 0;
  OPLOG_ACC_NAME = OPLOG_ACC ? String(name || '') : '';
  const sec = document.getElementById('oplogSec');
  if (sec && OPLOG_ACC) { try { sec.scrollIntoView({behavior:'smooth', block:'start'}); } catch(_) {} }
  return filterOpLog(OPLOG_FILTER);
}

// A ticket response cannot reopen an export from a retired journal.
function _opJournalExports(panel, scope) {
  const run = OPDET_RUN, path = '/api/miniapp/operation/'+OPLOG_ID+'/log.csv';
  for (const b of panel.querySelectorAll('[data-journal-csv]')) {
    b.onclick = () => {
      const rev = STACK_REV;
      const active = () => !!scope?.token && !!scope.proof && scope.proof === _deviceProof && scope === _editorAuth()
        && rev === STACK_REV && _opDetailCurrent(run) && b.isConnected && !b.closest('[hidden]');
      // PDF — тот же отчёт документом: итог, счётчики целей, неудачи с причинами.
      const kind = b.dataset.journalCsv;
      const url = kind === 'pdf' ? '/api/miniapp/operation/'+OPLOG_ID+'/report.pdf'
        : path+(kind==='errors'?'?status=error':'');
      if (active()) exportCSV(url, {editorScope:scope, editorActive:active});
    };
  }
}

function _opLogPrune(panel) {
  const notice = panel.cloneNode(false), active = document.activeElement;
  const inside = panel.contains(active), dialog = active?.closest('dialog.oplog-review[open]');
  const focus = () => {
    if (notice.isConnected && notice.closest('.screen.show') && !notice.closest('[hidden]')) {
      notice.firstElementChild.focus();
    }
  };
  dialog?.addEventListener('close', focus, {once:true});
  ++OPLOG_REV;
  clearTimeout(OPLOG_T);
  OPLOG_ROWS = []; OPLOG_COUNTS = {};
  OPLOG_TOTAL = OPLOG_ACC = 0;
  OPLOG_Q = OPLOG_FILTER = OPLOG_ACC_NAME = '';
  OPLOG_LOADING = false;
  OPLOG_READ_INITIAL.delete(panel);
  notice.innerHTML = '<div class="field-note" role="status" tabindex="-1">Срок хранения журнала истёк.</div>';
  panel.replaceWith(notice);
  const review = document.getElementById('opdetReview');
  if (review) {
    review.textContent = 'Причины больше недоступны: срок хранения журнала истёк.';
    review.hidden = false;
  }
  if (!dialog && inside) focus();
}

async function loadMoreOpLog() {
  if (OPLOG_LOADING || !OPLOG_ROWS.length || OPLOG_ROWS.length >= _opLogShownTotal()) return;
  const run = OPDET_RUN, rev = OPLOG_REV;
  const panel = document.getElementById('opdetJournal');
  const retained = () => _opJournalRetained(run, panel) && rev === OPLOG_REV;
  if (!retained()) return;
  OPLOG_LOADING = true;
  const box = document.getElementById('oplogMore');
  if (box) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const offset = OPLOG_ROWS.length;
    const d = await api(_opLogQuery(offset));
    if (!retained()) return;
    _checkOpLogPacket(d, offset);
    if (d.journal_pruned === true) return _opLogPrune(panel);
    d.logs.forEach(r => OPLOG_ROWS.push(r));
    if (d.total != null) OPLOG_TOTAL = d.total;
    if (d.counts) OPLOG_COUNTS = d.counts;
    if (Array.isArray(d.outcomes)) OPLOG_OUT = d.outcomes;
    renderOpLog();
  } catch(e) {
    if (!retained()) return;
    txt('oplogMore', '<div class="field-note" role="status">Не удалось загрузить страницу. Уже показанные записи сохранены.</div>'
      + '<button class="btn btn-s" onclick="loadMoreOpLog()">Повторить загрузку страницы</button>');
  } finally {
    if (retained()) OPLOG_LOADING = false;
  }
}

// Отмена необратима: возобновить отменённую операцию нечем, остаётся только
// повтор с нуля. С экрана деталей спрашиваем подтверждение (confirm=true) —
// в списке действие точечное и подпись уже говорит «Отмена».
// Живой прогресс приходит по SSE раз в 15 секунд. Отменённая операция всё это
// время оставалась в панели «⏳ Выполняется» с работающей кнопкой «Отмена»:
// повторное нажатие приносило ошибку, а полоска продолжала идти, будто ничего
// не случилось. Сервер отмену уже подтвердил — говорим об этом сразу, не
// выдумывая состояния: следующее событие SSE строку всё равно уберёт.
function _opProgressMarkCancelled(id) {
  gpRefresh = true;
  const row = document.getElementById('op-prog-' + Number(id));
  if (!row) return;
  row.style.opacity = '.55';
  const stop = row.querySelector('.op-progress-stop');
  if (stop) { stop.removeAttribute('onclick'); stop.style.color = 'var(--hint)'; stop.textContent = 'Остановка запрошена'; }
}

async function cancelOp(id, confirm = true) {
  // Отмена необратима, поэтому спрашиваем ВСЕГДА, если вызывающий не сказал
  // явно обратного. Раньше подтверждение было по флагу, и два входа его не
  // передавали: мелкая ссылка «Отмена» в строке списка операций (рядом с
  // «▶ Возобновить» — промах пальцем) и «отменить» у запланированной
  // публикации. Оба отменяли операцию с одного касания.
  // confirm может быть описанием {title, targets, consequences, button} —
  // тогда спрашиваем с целями и последствиями (экран операции).
  const _ask = (confirm && typeof confirm === 'object' && typeof opDetConfirm === 'function')
    ? () => opDetConfirm(confirm)
    : () => askConfirm('Отменить операцию? Вернуть её в очередь будет нельзя — только повторить заново.');
  if (confirm !== false && !(await _ask())) return false;
  try {
    await api('/api/miniapp/operation/'+id+'/cancel', {method:'POST'});
    // Идущая операция останавливается после текущего действия — «отменена»
    // здесь было бы обещанием, которого исполнитель ещё не подтвердил.
    toast('⏹ Отмена принята. Если операция уже шла, она остановится после текущего действия');
    _opProgressMarkCancelled(id);
    loadOps();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function pauseOp(id) {
  try {
    // Идущую операцию сервер не рвёт (пере-прогон = дубли реальных действий):
    // он запоминает намерение и говорит словами, что будет дальше. Свой текст
    // в этом случае соврал бы «приостановлена», пока она ещё работает.
    const d = await api('/api/miniapp/operation/'+id+'/pause', {method:'POST'});
    toast(d && d.message ? ('⏸ '+d.message)
                         : '⏸ Операция приостановлена — воркер её не возьмёт');
    loadOps();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function resumeOp(id) {
  try {
    const d = await api('/api/miniapp/operation/'+id+'/resume', {method:'POST'});
    toast(d && d.message ? ('▶ '+d.message) : '▶ Операция возвращена в очередь');
    loadOps();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Опрос статуса операции после enqueue — показывает РЕАЛЬНЫЙ итог (успех/ошибка),
// а не только «поставлено в очередь». Для единичных действий: устраняет ощущение
// «ничего не происходит» при тихом фоновом провале (мёртвый аккаунт/прокси).
async function pollOpResult(opId, label, onDone, scope){
  const active = () => !scope || (scope.editorActive() && scope.editorScope === _editorAuth());
  if ((typeof opId !== 'string' && !Number.isSafeInteger(opId))
      || !/^[1-9][0-9]{0,9}$/.test(String(opId)) || Number(opId) > 2147483647) return;
  opId = String(opId);
  const waiting = {
    pending:{waiting:'в очереди'}, scheduled:{waiting:'отложена'},
    waiting_approval:{needs_review:'ждёт подтверждения'},
    paused:{paused:'на паузе'}, running:{running:'выполнялась',pausing:'приостановка запрошена'},
    cancelled:{stopping:'остановка запрошена'},
  };
  let lastKnown = '', lastReadConfirmed = false;
  for(let i=0;i<24;i++){            // ~24 × 2.5с ≈ 60с, без времени запросов
    await new Promise(r=>setTimeout(r,2500));
    if (!active()) return;
    lastReadConfirmed = false;
    let d;
    try { d = await api('/api/miniapp/operation/'+opId, {cache:'no-store',...scope}); } catch(_){ continue; }
    if (!active()) return;
    if (!d || Array.isArray(d) || typeof d !== 'object'
        || d.operation_id !== opId || (d.id != null && String(d.id) !== opId)
        || typeof d.status !== 'string' || typeof d.lifecycle !== 'string') continue;
    if(d.status==='done' && d.lifecycle==='done'){ toast('✅ '+(label||'Готово')+': '+(d.summary||'выполнено')); if(typeof onDone==='function'){ try{ onDone(); }catch(_){} } return; }
    if(d.status==='partial' && d.lifecycle==='partial'){ toast('⚠️ '+(label||'Частично')+': '+(d.summary||'выполнено не полностью')); if(typeof onDone==='function'){ try{ onDone(); }catch(_){} } return; }
    if(d.status==='failed' && d.lifecycle==='failed'){ toast('❌ '+(label||'Ошибка')+': '+(d.error_msg||d.summary||'не выполнено')); return; }
    if(d.status==='cancelled' && d.lifecycle==='stopped'){ toast('⏹ '+(label||'Операция')+': остановлена'); return; }
    const states = Object.hasOwn(waiting,d.status) ? waiting[d.status] : null;
    if (!states || !Object.hasOwn(states,d.lifecycle)) continue;
    lastKnown = states[d.lifecycle];
    lastReadConfirmed = true;
  }
  if (!active()) return;
  const name = label || 'Операция';
  if (!lastKnown) toast('⚠️ '+name+': не удалось проверить статус. См. «Очередь операций».');
  else if (!lastReadConfirmed) toast('⚠️ '+name+': статус не обновился. Последний известный: '+lastKnown+'. См. «Очередь операций».');
  else toast('⏳ '+name+': на последней проверке '+lastKnown+'. См. «Очередь операций».');
}

async function retryOpTargets(id, errCnt) {
  const n = +errCnt || 0;
  const what = n ? (num(n) + ' ' + plural(n, 'цель', 'цели', 'целей')) : 'упавшие цели';
  if (!await askConfirm('Повторить только ' + what + '?\nУспешные цели заново не берутся — повтор целиком тратил бы лимиты аккаунтов и дал бы дубли.')) return;
  try {
    const d = await api('/api/miniapp/operation/' + id + '/retry_targets', {method:'POST'});
    toast('↺ Повтор поставлен: ' + num(d.count||0) + ' '
      + plural(d.count||0, 'цель', 'цели', 'целей'));
    loadOps();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось поставить повтор').substring(0,120)); }
}

// Подтверждение массового повтора — ОДНА дверь на экран «Операции» и на
// вкладку «Флот»: формулировка и предпросмотр числа обязаны совпадать, а
// раньше это были две копии одного текста, расходившиеся при правке.
async function confirmRetryAllFailed() {
  // Кнопка говорит «все», а за нажатие ставится не больше потолка сервера:
  // владелец соглашался на «все», получал двадцать пять и узнавал об остатке
  // из ответа. Предпросмотр считает ТЕМ ЖЕ отбором, что и сам повтор.
  let _rf = null;
  try { _rf = await api('/api/miniapp/operations/retry_failed/preview'); } catch(e) { _rf = null; }
  if (_rf && !_rf.candidates) { toast('↺ Недоведённых операций за неделю нет'); return false; }
  const _rc = _rf ? Number(_rf.candidates||0) : null, _rcap = _rf ? Number(_rf.cap||0) : 0;
  if (!await askConfirm((_rc!=null
      ? `Перезапустить недоведённые операции за неделю: ${num(_rc)} ${plural(_rc,'операция','операции','операций')}?`
      : 'Перезапустить все недоведённые операции за последнюю неделю?')
    + (_rc!=null && _rcap && _rc > _rcap
        ? `\nЗа одно нажатие поставим ${num(_rcap)}, остальные ${num(_rc-_rcap)} — следующим нажатием.` : '')
    + '\nПовтор уважает дедуп: уже обработанные цели заново не берутся.')) return false;
  return true;
}

async function retryAllFailed() {
  if (!await confirmRetryAllFailed()) return;
  try {
    const d = await api('/api/miniapp/operations/retry_failed', {method:'POST'});
    toast(d.retried ? ('↺ ' + (d.note||('Перезапущено: '+d.retried))) : (d.note||'Нечего перезапускать'));
    loadOps();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

async function retryOp(id) {
  try {
    const d = await api('/api/miniapp/operation/'+id+'/retry', {method:'POST'});
    toast('✅ Операция поставлена в очередь повторно'); loadOps();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function pauseAllOps() {
  try {
    const d = await api('/api/miniapp/operations/pause', {method:'POST'});
    const n = d.paused||0, m = d.pause_requested||0;
    // pause_requested counts updated flags, not running operations.
    toast([n && 'На паузе в очереди: '+n, m && 'Запросов паузы сохранено: '+m]
      .filter(Boolean).join('; ') || 'Нет операций, которые можно приостановить');
    loadOps();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function resumeAllOps() {
  try {
    const d = await api('/api/miniapp/operations/resume', {method:'POST'});
    const n = d.resumed||0, m = d.unmarked||0;
    toast([n && 'Возвращено в очередь: '+n, m && 'Запросов паузы снято: '+m]
      .filter(Boolean).join('; ') || 'Нет приостановленных операций');
    loadOps();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function clearDoneOps() {
  // Раньше слали cancel по каждой done-операции — cancel работает только для
  // pending/running, поэтому завершённые НЕ удалялись, а тост врал числом
  // выбранных. Теперь реальный DELETE терминальных (готово/ошибки/отменённые).
  const c = OPS_LAST_COUNTS;
  const fin = c ? ['done','failed','cancelled'].reduce((a,k)=>a+(Number(c[k])||0),0) : null;
  const what = fin ? (num(fin)+' '+plural(fin,'завершённую операцию','завершённые операции','завершённых операций')) : 'все завершённые операции';
  if (!(await askConfirm('Удалить из очереди '+what+' (готово, ошибки, отменённые)? Активные не тронем.'))) return;
  try {
    const d = await api('/api/miniapp/operations/clear', {method:'POST'});
    const n = d.deleted||0;
    toast(n ? ('🗑 Удалено: '+n) : 'Нет завершённых операций для удаления');
    loadOps();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось очистить очередь')); }
}

function filterOps(status, btn) {
  OPS_FILTER=status;
  document.querySelectorAll('#ops-seg .seg-opt').forEach(x=>x.classList.remove('on'));
  btn.classList.add('on');
  // Новый срез — новая страница: иначе остаток считался бы от прошлого фильтра.
  OPS_ROWS = []; OPS_OFFSET = 0; OPS_TOTAL = 0;
  const box = document.getElementById('opsLoadMore'); if (box) box.innerHTML = '';
  txt('opsList','<div class="spin-wrap"><div class="spin"></div></div>');
  loadOps();
}

// ── Analytics ───────────────────────────────────────────────────
// ── Поведенческая аналитика: внимание, привычка, экосистема ───
// Блок строится из JS: странице первого открытия расти нельзя. Состояние —
// в `window._BH`, а не в переменной модуля (tests/test_miniapp_lazy.py).
function bhMount() {
  const box = document.querySelector('#s-analytics .sub-sb');
  if (!box || document.getElementById('bhBox')) return;
  const d = document.createElement('div');
  d.id = 'bhBox';
  d.innerHTML = '<div class="sec">🧠 Поведение</div>'
    + '<div id="bhSeg" style="display:flex;gap:6px;padding:0 16px 6px;flex-wrap:wrap"></div>'
    + '<div id="bhList" style="padding:0 16px 8px"></div>'
    + '<div id="bhAnom" style="padding:0 16px 8px"></div>'
    + '<div id="bhKw" style="padding:0 16px 12px"></div>';
  box.appendChild(d);
}

async function bhLoad(score) {
  bhMount();
  const list = document.getElementById('bhList');
  if (list) list.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/behavior' + (score ? '?score=' + encodeURIComponent(score) : ''));
    window._BH = d;
    bhRender();
  } catch(e) {
    if (list) list.innerHTML = errHtml(errRu(e,'Поведение не прочиталось'), 'bhLoad()');
  }
}

function bhRender() {
  const d = window._BH || {};
  const seg = document.getElementById('bhSeg');
  if (seg) seg.innerHTML = (d.scores || []).map(s =>
    '<button class="btn' + (s.key === d.score ? ' btn-p' : '') + '" style="padding:6px 12px;font-size:var(--fs-sm)"'
    + ' onclick="bhLoad(' + JSON.stringify(s.key) + ')">' + esc(s.title) + '</button>').join('');
  const list = document.getElementById('bhList');
  if (!list) return;
  const rows = d.entities || [];
  if (!rows.length) {
    list.innerHTML = empty('🧠','Баллов ещё нет',
      'Поведение считается по вашим действиям — загляните через несколько дней');
    return;
  }
  const key = d.score === 'habit' ? 'habit' : d.score === 'ecosystem' ? 'ecosystem' : 'attention';
  list.innerHTML = rows.map(r => {
    const v = Number(r[key] || 0);
    const col = v >= 70 ? 'var(--green)' : v >= 40 ? 'var(--accent)' : 'var(--hint)';
    return '<div class="row"><div class="row-ico" style="background:var(--bg2);color:' + col
      + ';font-weight:700">' + Math.round(v) + '</div>'
      + '<div class="row-body"><div class="row-name">'
      + esc(r.label || (r.entity_type_ru + ' ' + r.entity_id)) + '</div>'
      + '<div class="row-sub">' + esc(r.entity_type_ru)
      + ' · внимание ' + Math.round(r.attention) + ', привычка ' + Math.round(r.habit)
      + ', экосистема ' + Math.round(r.ecosystem) + '</div></div></div>';
  }).join('');
}

async function bhAnomalies() {
  bhMount();
  const box = document.getElementById('bhAnom');
  if (!box) return;
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/behavior/anomalies');
    const rows = d.anomalies || [];
    box.innerHTML = '<div class="sec">Что выбилось из привычного</div>' + (rows.length
      ? rows.map(r => '<div class="row"><div class="row-ico" style="background:var(--bg-red-16)">⚠️</div>'
        + '<div class="row-body"><div class="row-name">'
        + esc(r.label || (r.entity_type_ru + ' ' + r.entity_id)) + '</div>'
        + '<div class="row-sub">' + esc(dt(r.occurred_at)) + '</div></div></div>').join('')
      : '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">'
        + 'Аномалий нет. Проверка идёт каждые 15 минут.</div>');
  } catch(e) {
    box.innerHTML = errHtml(errRu(e,'Аномалии не прочитались'), 'bhAnomalies()');
  }
}

async function bhKeywords() {
  bhMount();
  const box = document.getElementById('bhKw');
  if (!box) return;
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/behavior/keywords');
    const rows = d.keywords || [];
    box.innerHTML = '<div class="sec">Память поиска</div>' + (rows.length
      ? rows.map(r => '<div class="row"><div class="row-ico" style="background:var(--bg-blue-16)">🔍</div>'
        + '<div class="row-body"><div class="row-name">' + esc(r.keyword) + '</div>'
        + '<div class="row-sub">' + [
            'искали ' + num(r.count) + ' ' + plural(Number(r.count) || 0, 'раз', 'раза', 'раз'),
            esc(r.affinity_words || ''), esc(r.when_words || '')
          ].filter(Boolean).join(' · ') + '</div></div></div>').join('')
      : '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">'
        + 'Поиском ещё не пользовались.</div>');
  } catch(e) {
    box.innerHTML = errHtml(errRu(e,'Память поиска не прочиталась'), 'bhKeywords()');
  }
}

function openAnalytics() {
  push('s-analytics');
  loadAnalytics();
  // Через `window`, а не голой ссылкой: см. урок о карте кусков.
  try {
    window['bhLoad'] && window['bhLoad']();
    window['bhAnomalies'] && window['bhAnomalies']();
    window['bhKeywords'] && window['bhKeywords']();
  } catch(_) {}
}

// Сервер отдаёт «топ-5» ботов и последние 10 слов. Экран об этом молчал, и
// подпись «N ключей отслеживается» показывала 10 при сотне слов.
function anCap(shown, total, one, few, many) {
  const t = Number(total || 0);
  if (!t || t <= shown) return '';
  return `<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 14px">Показаны ${num(shown)} из ${num(t)} ${plural(t, one, few, many)}.</div>`;
}

async function loadAnalytics() {
  txt('topBots','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('kwList','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('growthChart','');
  try {
    const d = await api('/api/miniapp/analytics');
    // Growth chart
    const growth = d.growth||[];
    if (growth.length) {
      const max = Math.max(...growth.map(g=>g.new_users||0), 1);
      const total = growth.reduce((s,g)=>s+(g.new_users||0),0);
      const labels = ['Пн','Вт','Ср','Чт','Пт','Сб','Вс'];
      document.getElementById('growthChart').innerHTML = growth.map((g,i)=>{
        const h = Math.max(4, Math.round((g.new_users||0)/max*50));
        const day = new Date(g.day);
        const lbl = day.toLocaleDateString('ru-RU',{weekday:'short'});
        return `<div class="bar-wrap"><div class="bar" style="height:${h}px" title="${g.new_users} за ${g.day}"></div><div class="bar-lbl">${lbl}</div></div>`;
      }).join('');
      document.getElementById('growthTotal').textContent = `+${total} новых за 7 дней`;
    } else {
      // «Нет данных» не отличало «ботов нет» от «за неделю никто не пришёл».
      document.getElementById('growthChart').innerHTML =
        `<div class="empty-txt" style="width:100%;text-align:center;color:var(--hint);align-self:center">${
          (d.bots_total||0) ? 'За семь дней новых подписчиков не было' : 'Ботов пока нет — считать некого'}</div>`;
      document.getElementById('growthTotal').textContent = '';
    }
    // Top bots
    const tb = d.top_bots||[];
    // Раньше строки были помечены cursor:default: экран честно сообщал, что
    // это тупик. Бот открывается своей карточкой, слово — экраном позиций.
    txt('topBots', tb.length ? tb.map(b=>{
      const name = b.username?'@'+b.username:(b.first_name||'Бот #'+b.bot_id);
      return `<div class="li tap" onclick="openBot(${Number(b.bot_id)})" role="button" tabindex="0">
        <div class="ava ava-blue">🤖</div>
        <div class="li-body"><div class="li-name">${esc(name)}</div><div class="li-sub">${num(b.active_subs||0)} активных подписчиков</div></div>
        <span class="badge b-bl">${num(b.active_subs||0)}</span>
      </div>`;
    }).join('') + anCap(tb.length, d.bots_total, 'бот', 'бота', 'ботов')
      : empty('🤖','Ботов пока нет','Подключите бота — и здесь появится, кто приводит подписчиков',
              {label:'🤖 К ботам', fn:"goTab('bots')"}));
    // Keywords
    const kws = d.keywords||[];
    txt('kwList', kws.length ? kws.map(k=>{
      const pos = k.last_position;
      const posStr = pos!=null?'#'+pos:'ещё не мерили';
      const pc = pos!=null?(pos<=3?'b-gr':pos<=10?'b-bl':pos<=30?'b-or':'b-gy'):'b-gy';
      return `<div class="li tap" onclick="openRanking()" role="button" tabindex="0">
        <div class="ava ava-green">🔍</div>
        <div class="li-body"><div class="li-name">${esc(k.keyword)}</div><div class="li-sub">${k.bot_username?'@'+esc(k.bot_username):''}</div></div>
        <span class="badge ${pc}">${posStr}</span>
      </div>`;
    }).join('') + anCap(kws.length, d.keywords_total, 'слово', 'слова', 'слов')
      : empty('🔍','Слова не отслеживаются','Добавьте слово — и увидите, на каком месте бот находится в поиске Telegram',
              {label:'🔍 К позициям', fn:'openRanking()'}));
    const kwTot = Number(d.keywords_total || kws.length);
    txt('kw-val', kwTot ? kwTot+' '+plural(kwTot,'ключ','ключа','ключей')+' отслеживается' : '—');
  } catch(e) {
    // Экран ставит ДВА спиннера, а ошибка снимала один: список ключевых слов
    // оставался крутиться навсегда. И повтор звал loadPromoData() — функции с
    // таким именем в приложении нет, то есть кнопка бросала ReferenceError.
    txt('topBots', errHtml(errRu(e),'loadAnalytics()'));
    txt('kwList', empty('🔍','Не загрузилось',''));
    txt('growthChart', '');
  }
}

// ── Funnel Detail ───────────────────────────────────────────────
async function openFunnelDetail(funnelId, funnelName) {
  const id = typeof funnelId === 'string' && /^[1-9]\d{0,9}$/.test(funnelId) ? Number(funnelId) : funnelId;
  const title = document.getElementById('fd-name');
  const scope = _editorAuth(), read = _funnelDetailRead = {scope};
  const current = () => _funnelDetailRead === read && STACK.includes('s-funneldetail');
  const active = () => current() && TK !== false && scope === _editorAuth();
  CUR_FUNNEL_ID = null;
  CUR_FUNNEL_STEPS = [];
  FS_EDIT_ID = null;
  title.textContent = funnelName || 'Воронка';
  document.getElementById('fd-toggle-head').disabled=true;
  txt('fd-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  push('s-funneldetail');
  if (!Number.isInteger(id) || id < 1 || id > 2147483647) { closeFunnelDetailView(); return; }
  try {
    const d = await api('/api/miniapp/funnel/'+id+'/steps', {editorScope:scope, editorActive:active});
    if (!current()) return;
    if (!active()) throw new Error('Сеанс изменился');
    if (d?.funnel?.id !== id || !Array.isArray(d.steps))
      throw new Error('Ответ не совпал с выбранной воронкой.');
    const html = buildFunnelDetail(d);
    title.textContent = d.funnel.name || funnelName || 'Воронка';
    CUR_FUNNEL_ID = id;
    txt('fd-body', html);
    const unknown='funnel-check:'+id;
    if(typeof d.funnel.is_active!=='boolean')scope.pending.set(unknown,true);
    paintFunnelToggle(scope.pending.has(unknown)?null:d.funnel.is_active);
    document.getElementById('fd-toggle-head').disabled=false;
  } catch(e) {
    if (!current()) return;
    if (!active()) { closeFunnelDetailView('Сеанс изменился. '); return; }
    CUR_FUNNEL_ID = null;
    CUR_FUNNEL_STEPS = [];
    txt('fd-body', errHtml(errRu(e), retryCall('openFunnelDetail', id, funnelName)));
  }
}

function buildFunnelDetail(d) {
  const f = d.funnel||{};
  const steps = d.steps||[];
  CUR_FUNNEL_STEPS = steps;   // кэш для правки шага (см. editFunnelStep)
  const trig = f.trigger_type==='keyword'?`🔑 ${esc(f.keyword||'?')}`:'🚀 /start';

  // Отвал по шагам: где именно люди уходят из цепочки — главный вопрос к любой
  // воронке. Данные копились в current_step с самого начала, но не показывались.
  const stats = d.step_stats||[];
  // «Отвал дальше» на шаге i — это ровно те, у кого доставлено i шагов:
  // current_step=i. Срез по шагу считает то же число, что здесь нарисовано.
  const _fdId = Number((d.funnel||{}).id||0);
  const statFor = i => stats[i] || null;

  const stepsHtml = steps.length
    ? `<div class="funnel-flow">${steps.map((s,i)=>{
        const isLast = i===steps.length-1;
        const delayLbl = s.delay_minutes
          ? (s.delay_minutes>=60 ? Math.round(s.delay_minutes/60)+' ч' : s.delay_minutes+' мин')
          : 'сразу';
        const st = statFor(i);
        const statLine = st
          ? `<div class="ffstep-delay">📊 дошли: <b>${num(st.delivered)}</b> (${pctRu(st.conversion_pct)}%)${
               st.lost_after ? ` · <span style="color:var(--red);cursor:pointer" role="button" tabindex="0" onclick="openFunnelPeople('classic',${_fdId},'Отвал после шага ${i+1}','step=${i+1}')">отвал дальше: ${num(st.lost_after)} ›</span>` : ''}</div>`
          : '';
        return `<div class="ffstep">
          <div class="ffstep-line">
            <div class="ffstep-dot">${i+1}</div>
            ${isLast?'':'<div class="ffstep-tail"></div>'}
          </div>
          <div class="ffstep-body">
            <div class="ffstep-delay">⏱ ${delayLbl}${i>0?' после предыдущего':''} <span style="color:var(--accent);cursor:pointer;margin-left:8px;display:inline-flex;align-items:center;min-height:28px" onclick="editFunnelStep(${s.id})">✏️ изменить</span>${s.step_order>1?` <span style="color:var(--red);cursor:pointer;margin-left:8px" onclick="deleteFunnelStep(${s.id}, this)">🗑 удалить</span>`:''}${i>0?` <span style="color:var(--accent);cursor:pointer;margin-left:8px;display:inline-flex;align-items:center;min-height:32px" onclick="moveFunnelStep(${s.id},'up')">⬆️</span>`:''}${isLast?'':` <span style="color:var(--accent);cursor:pointer;margin-left:8px;display:inline-flex;align-items:center;min-height:32px" onclick="moveFunnelStep(${s.id},'down')">⬇️</span>`}</div>
            ${statLine}
            <div class="ffstep-text">${esc((s.message_text||'').substring(0,120))}${(s.message_text||'').length>120?'…':''}</div>
            ${s.button_text?`<div style="margin-top:6px"><span class="badge b-bl">🔗 ${esc(s.button_text)}</span></div>`:''}
          </div>
        </div>`;
      }).join('')}</div>`
      + `<div class="lst" style="margin-top:8px"><div class="row"><div class="row-body">
           <div class="row-name">Итог цепочки</div>
           <div class="row-val">✅ прошли: ${num(d.completed_total||0)} · 🚪 ушли: ${num(d.dropped_total||0)} · ▶️ идут: ${num(d.subs_active||0)}</div>
         </div></div></div>`
    : `<div class="lst"><div class="empty-inline">Шагов пока нет</div></div>`;

  const addStepForm = `
    <div class="sec" style="margin-top:12px" id="fsTitle">➕ Добавить шаг</div>
    <div class="lst" style="margin:0 16px">
      <div class="field"><textarea id="fsText" rows="3" maxlength="4096" placeholder="Текст следующего сообщения…"></textarea></div>
      <div class="field">
        <label>Задержка после предыдущего шага</label>
        <select id="fsDelay">
          <option value="0">Сразу</option>
          <option value="60">Через 1 час</option>
          <option value="360">Через 6 часов</option>
          <option value="1440" selected>Через 1 день</option>
          <option value="4320">Через 3 дня</option>
          <option value="10080">Через 7 дней</option>
        </select>
      </div>
      <button class="btn btn-p" style="width:100%" id="fsBtn" onclick="addFunnelStep()">➕ Добавить шаг</button>
      <div id="fsCancel" style="display:none;text-align:center;padding:8px;color:var(--hint);cursor:pointer;font-size:var(--fs-md)" onclick="cancelEditFunnelStep()">Отменить правку</div>
    </div>`;

  return `
    <div class="kpi-bar" style="grid-template-columns:1fr 1fr 1fr">
      <div class="kpi-col"><div class="kpi-val" style="color:var(--blue)">${steps.length}</div><div class="kpi-lbl">Шагов</div></div>
      <div class="kpi-col"><div class="kpi-val" style="color:var(--green)">${num(d.subs_active||0)}</div><div class="kpi-lbl">В воронке</div></div>
      <div class="kpi-col"><div class="kpi-val">${num(d.subs_total||0)}</div><div class="kpi-lbl">Прошло</div></div>
    </div>
    <div class="lst" style="margin:8px 16px 4px">
      <div class="row">
        <div class="row-ico" style="background:var(--bg-yellow-16)">🎯</div>
        <div class="row-body"><div class="row-name">Триггер</div><div class="row-val">${trig}</div></div>
      </div>
      <div class="row">
        <div class="row-ico" style="background:var(--bg-blue-16)">📡</div>
        <div class="row-body"><div class="row-name">Статус воронки</div><div class="row-val" id="fd-toggle-state" aria-live="polite"></div></div>
        <div class="row-right"><button type="button" class="toggle" id="fd-toggle" onclick="toggleFunnelFromDetail(this)"></button></div>
      </div>
    </div>
    <div class="sec" style="margin-top:8px">🔀 Цепочка сообщений</div>
    ${stepsHtml}
    ${addStepForm}
    <div style="margin:12px 16px 0;display:grid;gap:8px"><button class="btn btn-s" onclick="copyFunnelToBot()">📋 Копировать воронку в бота…</button><button class="btn btn-d" onclick="deleteFunnel(this)">🗑 Удалить воронку</button></div>
    <div style="height:16px"></div>`;
}

// Одинаковую цепочку на нескольких ботах собирали руками, шаг за шагом.
// Копия приходит ВЫКЛЮЧЕННОЙ: на другом боте другая аудитория, и писать людям
// она начнёт только после того, как владелец её посмотрит и включит.
async function copyFunnelToBot() {
  const ctx=funnelDetailAction();
  if(!ctx||ctx.view.busy)return;
  const {view,id,scope,active}=ctx;
  const path='/api/miniapp/funnel/'+id+'/copy', key='funnel-step:'+id;
  if(scope.pending.has(key)){toast('Копирование уже выполняется');return;}
  if(FS_EDIT_ID!==null||document.getElementById('fsText').value.trim()) {
    toast('Сначала сохраните или очистите черновик');return;
  }
  const unlock=lockFunnelEditor(view);
  try {
    const d=await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT, {editorScope:scope,editorActive:active});
    if(!active()||document.querySelector('.mbg.show,dialog[open]'))return;
    const list=Array.isArray(d?.bots)?d.bots:[];
    const options=list.flatMap(bot=>{
      if(bot?.is_owned!==true)return [];
      const value=bot.bot_id_text??(Number.isSafeInteger(bot.bot_id)?String(bot.bot_id):bot.bot_id);
      if(typeof value!=='string'||!/^[1-9]\d{0,18}$/.test(value)||
         value.length===19&&value>'9223372036854775807')return [];
      return [{value,label:'@'+(bot.username||bot.first_name||value)}];
    });
    if(!options.length){toast('В загруженном списке нет ботов для копирования');return;}
    const botId=await askChoice('В какого бота скопировать воронку?',options,{dismissOnNavigation:true});
    if(!active()||!options.some(option=>option.value===botId)||scope.pending.has(key))return;
    const pending=_apiRaw(path,{method:'POST',body:JSON.stringify({bot_id:botId}),
      editorScope:scope,editorActive:active});
    scope.pending.set(key,pending);
    let receipt;
    try{receipt=await pending;}finally{scope.pending.delete(key);}
    if(!active()||document.querySelector('.mbg.show,dialog[open]'))return;
    if(receipt?.ok!==true||!Number.isInteger(receipt.funnel_id)||receipt.funnel_id<1||
       receipt.funnel_id>2147483647||receipt.funnel_id===id)
      throw Error('Копирование не подтверждено. Обновите список.');
    toast(`📋 Скопировано шагов: ${num(receipt.steps||0)}. Копия выключена — проверьте и включите`);
    return openFunnelDetail(receipt.funnel_id,'Копия воронки');
  }catch(e){if(active())toast('⚠️ '+errRu(e,'Не удалось скопировать'));}
  finally{unlock();}
}

function addFunnelStep() { return writeFunnelStep('POST'); }

function editFunnelStep(stepId) {
  const ctx=funnelDetailAction();
  if(!ctx||ctx.view.busy)return;
  // Шаг берём из кэша: его текст почти наверняка содержит апострофы и кавычки,
  // а встроенный в onclick JSON рвал бы атрибут.
  const step = (CUR_FUNNEL_STEPS||[]).find(x=>String(x.id)===String(stepId));
  if (!step) { toast('⚠️ Шаг не найден — обновите экран'); return; }
  FS_EDIT_ID = step.id;
  const t = document.getElementById('fsText');
  if (t) { t.value = step.message_text || ''; t.focus(); }
  const d = document.getElementById('fsDelay');
  if (d) {
    const v = String(step.delay_minutes ?? 0);
    // Задержка могла быть выставлена из бота значением не из списка —
    // добавляем его как вариант, иначе правка молча сменила бы задержку.
    if (!Array.from(d.options).some(o=>o.value===v)) {
      d.add(new Option(v+' мин', v));
    }
    d.value = v;
  }
  const ti = document.getElementById('fsTitle'); if (ti) ti.textContent = '✏️ Изменить шаг';
  const b = document.getElementById('fsBtn');
  if (b) { b.textContent = '💾 Сохранить шаг'; b.setAttribute('onclick','saveFunnelStep()'); }
  const c = document.getElementById('fsCancel'); if (c) c.style.display = 'block';
}

function cancelEditFunnelStep() {
  const ctx=funnelDetailAction();
  if(!ctx||ctx.view.busy)return;
  FS_EDIT_ID = null;
  const t = document.getElementById('fsText'); if (t) t.value = '';
  const ti = document.getElementById('fsTitle'); if (ti) ti.textContent = '➕ Добавить шаг';
  const b = document.getElementById('fsBtn');
  if (b) { b.textContent = '➕ Добавить шаг'; b.setAttribute('onclick','addFunnelStep()'); }
  const c = document.getElementById('fsCancel'); if (c) c.style.display = 'none';
}

function saveFunnelStep() { return writeFunnelStep('PATCH',FS_EDIT_ID); }

function deleteFunnelStep(stepId, el) { return writeFunnelStep('DELETE',stepId,el); }

async function toggleFunnelFromDetail(el=document.getElementById('fd-toggle')) {
  const ctx=funnelDetailAction(), head=document.getElementById('fd-toggle-head');
  if(!ctx||ctx.view.busy||!el||el!==document.getElementById('fd-toggle')||el.disabled)return;
  const {view,id,scope,active}=ctx;
  const retained=()=>_funnelDetailRead===view&&el.isConnected&&TK!==false&&scope===_editorAuth();
  const list=BOT_FUNNEL_VIEW;
  return changeFunnelStatus(id,scope,active,retained,on=>paintFunnelToggle(on),
    busy=>el.disabled=head.disabled=busy,false,
    ()=>{if(list?.scope===scope&&list===BOT_FUNNEL_VIEW)list.uncertain?.(id);});
}

function openFunnelModal() {
  const view = BOT_FUNNEL_VIEW;
  if (!view?.ready || !view.active()) {
    toast('Откройте список воронок бота заново.');
    return;
  }
  const path = '/api/miniapp/bot/'+view.botId+'/funnel';
  if (view.scope.pending.has('POST '+path)) {
    toast('Создание уже выполняется. Дождитесь результата и обновите список.');
    return;
  }
  FUNNEL_EDITOR = {view, path, saving:false};
  document.getElementById('fnName').value='';
  document.getElementById('fnTrigger').value='start';
  document.getElementById('fnKw').value='';
  document.getElementById('fnMsg').value='';
  document.getElementById('fnErr').style.display='none';
  const btn = document.getElementById('fnBtn');
  btn.disabled=false; btn.textContent='🔄 Создать';
  toggleFnKw();
  document.getElementById('funnelMbg').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function closeFunnelModal() {
  FUNNEL_EDITOR = null;
  document.getElementById('funnelMbg').classList.remove('show');
  for (const field of ['fnName','fnKw','fnMsg']) document.getElementById(field).value='';
  document.getElementById('fnErr').textContent='';
}

function toggleFnKw() {
  document.getElementById('fnKwField').style.display =
    document.getElementById('fnTrigger').value==='keyword'?'block':'none';
}

async function saveFunnel() {
  const editor = FUNNEL_EDITOR;
  const modal = document.getElementById('funnelMbg');
  const shown = () => FUNNEL_EDITOR === editor && modal.classList.contains('show');
  const active = () => shown() && editor.view === BOT_FUNNEL_VIEW && editor.view.active();
  if (!editor || editor.saving || !shown()) return;
  if (!active()) { closeFunnelModal(); toast('Сеанс изменился. Откройте воронки заново.'); return; }
  const name = document.getElementById('fnName').value.trim();
  const trigger_type = document.getElementById('fnTrigger').value;
  const keyword = document.getElementById('fnKw').value.trim();
  const first_message = document.getElementById('fnMsg').value.trim();
  const errEl = document.getElementById('fnErr');
  errEl.style.display='none';
  if (!name) { errEl.textContent='Введите название'; errEl.style.display='block'; return; }
  if (!first_message) { errEl.textContent='Введите первое сообщение'; errEl.style.display='block'; return; }
  if (trigger_type==='keyword' && !keyword) { errEl.textContent='Введите ключевое слово'; errEl.style.display='block'; return; }
  const btn = document.getElementById('fnBtn');
  editor.saving=true; btn.disabled=true; btn.textContent='⏳ Создание...';
  const {scope} = editor.view, key = 'POST '+editor.path;
  if (scope.pending.has(key)) { editor.saving=false; btn.disabled=false; btn.textContent='🔄 Создать'; return; }
  try {
    // A response from a prior identity must never satisfy the new draft.
    const pending = _apiRaw(editor.path, {
      method:'POST', body: JSON.stringify({name, trigger_type, keyword:keyword||null, first_message}),
      editorScope:scope, editorActive:active
    });
    scope.pending.set(key,pending);
    const saved = await pending;
    if (!active()) return;
    if (saved?.ok !== true || !Number.isSafeInteger(saved.funnel_id) || saved.funnel_id < 1)
      throw new Error('Создание не подтверждено. Обновите список перед повтором.');
    closeFunnelModal();
    tg.HapticFeedback?.notificationOccurred?.('success');
    toast('✅ Воронка создана');
    await openBotFunnels(editor.view.botId, editor.view.botName);
  } catch(e) {
    if (!shown()) return;
    if (!active()) { closeFunnelModal(); toast('Сеанс изменился. Проверьте список воронок.'); return; }
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
    tg.HapticFeedback?.notificationOccurred?.('error');
  } finally {
    scope.pending.delete(key);
    if (shown()) { editor.saving=false; btn.disabled=false; btn.textContent='🔄 Создать'; }
  }
}

// ── Competitors ─────────────────────────────────────────────────
// ── Разбор открытого канала: что мешает расти и три поста в его стиле ───
// Блок строится из JS: странице первого открытия расти нельзя. Состояние
// лежит в `window._CK`, а не в переменной модуля — объявление верхнего
// уровня ленивой нарезке не поддаётся (tests/test_miniapp_lazy.py).
function ckMount() {
  const box = document.querySelector('#s-competitors .sub-sb');
  if (!box || document.getElementById('ckBox')) return;
  const d = document.createElement('div');
  d.id = 'ckBox';
  d.innerHTML = '<div class="sec">🔎 Разбор открытого канала</div>'
    + '<div style="display:flex;gap:6px;padding:0 0 6px">'
    + '<input type="text" id="ckName" class="inp" placeholder="@канал или ссылка" style="flex:1;min-width:0">'
    + '<button class="btn btn-p" onclick="ckRun()">Разобрать</button></div>'
    + '<div id="ckMsg" style="font-size:var(--fs-sm);color:var(--hint);padding:0 0 4px"></div>'
    + '<div id="ckOut" style="padding:0 0 8px"></div>'
    + '<div id="ckPast" style="padding:0 0 12px"></div>';
  box.insertBefore(d, box.firstChild);
}

async function ckLoad() {
  ckMount();
  try {
    const d = await api('/api/miniapp/checkups');
    window._CK = d;
    ckPastRender();
  } catch(e) {
    const past = document.getElementById('ckPast');
    if (past) past.innerHTML = errHtml(errRu(e,'Не удалось прочитать прошлые разборы'), 'ckLoad()');
  }
}

function ckPastRender() {
  const past = document.getElementById('ckPast');
  if (!past) return;
  const rows = ((window._CK || {}).checkups) || [];
  if (!rows.length) { past.innerHTML = ''; return; }
  past.innerHTML = '<div class="sec">Прошлые разборы</div>' + rows.map(r =>
    '<div class="row tap" onclick="ckOpen(' + Number(r.id) + ')">'
    + '<div class="row-ico" style="background:var(--bg-blue-16)">📊</div>'
    + '<div class="row-body"><div class="row-name">@' + esc(r.username) + '</div>'
    + '<div class="row-sub">' + esc(dt(r.created_at))
    + (r.installed ? ' · ведём сами' : (r.wants_admin ? ' · ищем канал' : '')) + '</div></div></div>').join('');
}

function ckReportHtml(d) {
  const r = d.report || {};
  const line = (t, v) => v == null || v === '' ? ''
    : '<div class="row"><div class="row-body"><div class="row-name">' + t
      + '</div><div class="row-sub">' + esc(String(v)) + '</div></div></div>';
  let h = '<div class="sec">@' + esc(d.username) + ' · ' + esc(r.title || '') + '</div>'
    + line('Подписчиков', r.members ? num(r.members) : null)
    + line('Просмотров у обычного поста', r.views ? num(r.views) : null)
    + line('Постов в день', r.per_day)
    + line('Охват', r.reach_pct == null ? null : r.reach_pct + '%')
    + line('Читают лучше всего', r.best_hour == null ? null : r.best_hour + ':00');
  if (r.top) h += '<div class="sec">Лучший пост</div>'
    + '<div class="row"><div class="row-ico" style="background:var(--bg-green-16)">🏆</div>'
    + '<div class="row-body"><div class="row-name">×' + esc(String(r.top.times))
    + ' к обычному</div><div class="row-sub" style="white-space:normal">' + esc(r.top.text || '')
    + '</div><a href="' + esc(r.top.url) + '" target="_blank" rel="noopener"'
    + ' style="font-size:var(--fs-sm)">открыть пост</a></div></div>';
  if ((r.good || []).length) h += '<div class="sec">Что уже хорошо</div>'
    + r.good.map(g => '<div class="row"><div class="row-ico" style="background:var(--bg-green-16)">✅</div>'
      + '<div class="row-body"><div class="row-name" style="white-space:normal;font-size:var(--fs-md)">'
      + esc(g) + '</div></div></div>').join('');
  if ((r.fix || []).length) h += '<div class="sec">Что мешает расти</div>'
    + r.fix.map(f => '<div class="row"><div class="row-ico" style="background:var(--bg-red-16)">⚠️</div>'
      + '<div class="row-body"><div class="row-name" style="white-space:normal;font-size:var(--fs-md)">'
      + esc(f) + '</div></div></div>').join('');
  h += '<div style="display:flex;gap:6px;padding:8px 0;flex-wrap:wrap">'
    + '<button class="btn" onclick="ckPosts(' + Number(d.id) + ')">✍️ Три поста в его стиле</button>'
    + '<button class="btn" onclick="ckAdmin(' + Number(d.id) + ')">🤖 Веди канал сам</button></div>'
    + '<div id="ckPosts">' + ckPostsHtml(d) + '</div>';
  return h;
}

function ckPostsHtml(d) {
  const texts = d.posts || [];
  if (texts.length) return '<div class="sec">Готовые посты</div>' + texts.map(t =>
    '<div class="row"><div class="row-body"><div class="row-name" style="white-space:pre-wrap;font-size:var(--fs-md)">'
    + esc(t) + '</div></div></div>').join('');
  if (d.posts_status === 'pending') return '';
  if (d.posts_status === 'failed') return '<div style="font-size:var(--fs-sm);color:var(--hint);padding:4px 0">'
    + 'Посты написать не удалось. Разбор от этого не меняется.</div>';
  if (d.posts_status === 'none') return '<div style="font-size:var(--fs-sm);color:var(--hint);padding:4px 0">'
    + 'По этому каналу постов не вышло.</div>';
  return '';
}

function ckNote(text, bad) {
  const el = document.getElementById('ckMsg');
  if (!el) return;
  el.style.color = bad ? 'var(--red)' : 'var(--hint)';
  el.textContent = text;
}

async function ckRun() {
  const name = (document.getElementById('ckName') || {}).value || '';
  if (!name.trim()) { ckNote('Впишите @имя открытого канала', true); return; }
  ckNote('Читаю канал…', false);
  const out = document.getElementById('ckOut');
  if (out) out.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/checkup', {method:'POST',
      body:JSON.stringify({username: name.trim()})});
    window._CKONE = d;
    ckNote('', false);
    if (out) out.innerHTML = ckReportHtml(d);
    await ckLoad();
  } catch(e) {
    if (out) out.innerHTML = '';
    // Причина подсистемы («пришлите имя открытого канала», «за сутки
    // можно разобрать до 10») — это ответ человеку, а не сбой.
    ckNote('⚠️ ' + errRu(e,'Разобрать не удалось'), true);
  }
}

async function ckOpen(cid) {
  const out = document.getElementById('ckOut');
  if (out) out.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/checkup/' + Number(cid));
    window._CKONE = d;
    if (out) out.innerHTML = ckReportHtml(d);
  } catch(e) {
    if (out) out.innerHTML = errHtml(errRu(e,'Разбор не открылся'), 'ckOpen(' + Number(cid) + ')');
  }
}

async function ckPosts(cid) {
  ckNote('Пишу посты…', false);
  try {
    const r = await api('/api/miniapp/checkup/' + Number(cid) + '/posts', {method:'POST'});
    const box = document.getElementById('ckPosts');
    if (r.posts_status === 'pending') {
      ckNote('ИИ сейчас занят. Посты допишутся сами — загляните позже.', false);
    } else if (r.posts_status === 'taken') {
      ckNote('', false);
      await ckOpen(cid);
      return;
    } else {
      ckNote('', false);
    }
    if (box) box.innerHTML = ckPostsHtml({posts: r.posts || [], posts_status: r.posts_status});
  } catch(e) {
    ckNote('⚠️ ' + errRu(e,'Посты не написались'), true);
  }
}

async function ckAdmin(cid) {
  if (!await askConfirm('Пусть администратор ведёт этот канал? Если канала ещё нет '
      + 'среди ваших, мы поищем его у ваших аккаунтов.')) return;
  ckNote('…', false);
  try {
    const r = await api('/api/miniapp/checkup/' + Number(cid) + '/admin', {method:'POST'});
    ckNote(r.state === 'working' ? '✅ Администратор взялся за канал'
      : r.state === 'searching' ? 'Ищем канал среди ваших аккаунтов — напишем, как найдём'
      : 'Сначала подключите аккаунт: без него канал не найти', r.state === 'need_account');
    await ckLoad();
  } catch(e) {
    ckNote('⚠️ ' + errRu(e,'Не получилось'), true);
  }
}

function openCompetitors() {
  push('s-competitors');
  txt('compList','<div class="spin-wrap"><div class="spin"></div></div>');
  loadCompetitors();
  // Через `window`, а не голой ссылкой: см. урок о карте кусков.
  try { window['ckLoad'] && window['ckLoad'](); } catch(_) {}
}

// Сортировку считает СЕРВЕР. Раньше выбор «по размеру / по росту»
// переупорядочивал загруженную страницу (50 строк): «самый большой» был самым
// большим среди первых пятидесяти, а не среди всех конкурентов, и при листании
// порядок смешивался со следующей страницей. Ключ уходит в `?sort=`, и из
// адреса в SQL попадает только ключ из белого списка (services/list_sort.py).
async function loadCompetitors(more) {
  const sort = (document.getElementById('compSort')||{}).value || 'new';
  // Смена порядка — это новый список, а не продолжение прежнего: иначе в
  // начале остались бы строки, отобранные прошлым порядком.
  if (!more || sort !== CMPT_SORT) { CMPT_ROWS = []; CMPT_OFFSET = 0; }
  else { CMPT_OFFSET = CMPT_ROWS.length; }
  CMPT_SORT = sort;
  try {
    const d = await api('/api/miniapp/competitors?limit=50&offset='+CMPT_OFFSET
                        + '&sort=' + encodeURIComponent(sort));
    const page = listOf(d,'competitors');
    CMPT_ROWS = CMPT_OFFSET ? CMPT_ROWS.concat(page) : page;
    const items = CMPT_ROWS;
    const total = totalOf(d, items);
    // Плитка называет ВСЁ число, а не длину показанной страницы.
    txt('m-comp-cnt', total ? total+' конкурентов' : 'Нет');
    if (!items.length) { txt('compList', empty('📈','Нет конкурентов','Добавьте канал для мониторинга', {label:'➕ Добавить канал', fn:'openCompModal()'})); return; }
    txt('compList', items.map(c=>{
      const members = c.last_members!=null?num(c.last_members)+' участников':'не проверен — нажмите «Обновить»';
      const dlt = (c.last_members!=null && c.prev_members!=null) ? c.last_members - c.prev_members : 0;
      const trend = dlt ? `<span style="color:${dlt>0?'var(--green)':'var(--red)'}">${dlt>0?'↗ +':'↘ '}${num(dlt)}</span>` : '';
      const checked = c.last_checked ? ago(c.last_checked) : 'никогда';
      return `<div class="li">
        <div class="ava ava-orange">📈</div>
        <div class="li-body">
          <div class="li-name">${c.label?esc(c.label):'@'+esc(c.username)}</div>
          <div class="li-sub">@${esc(c.username)} · ${members} ${trend} · ${checked}</div>
        </div>
        <div class="li-right">
          ${c.last_members!=null?`<span class="badge b-bl">${num(c.last_members)}</span>`:''}
          <span class="icon-btn sm" role="button" tabindex="0" aria-label="Собрать аудиторию" title="Собрать аудиторию в Парсере" onclick="compToParser(${c.id})">🔭</span>
          <span class="icon-btn sm" role="button" tabindex="0" aria-label="Изменить метку" title="Изменить метку" onclick="openCompEdit(${c.id})">✏️</span>
          <span class="icon-btn sm danger" role="button" tabindex="0" aria-label="Удалить конкурента" onclick="deleteComp(${c.id}, this)">🗑</span>
        </div>
      </div>`;
    }).join('') + moreBtn(items.length, total, 'loadCompetitors(1)'));
  } catch(e) {
    txt('compList', errHtml(errRu(e),'loadCompetitors()'));
  }
}

// Правка метки — та же ручка добавления: она обновляет метку по @нику.
function openCompEdit(id) {
  const c = (CMPT_ROWS||[]).find(x => x.id===id); if (!c) return;
  openCompModal();
  const u = document.getElementById('compUsername');
  u.value = '@'+c.username; u.readOnly = true;
  document.getElementById('compLabel').value = c.label || '';
  document.getElementById('compBtn').textContent='💾 Сохранить';
}

async function refreshComps() {
  try {
    const r = await api('/api/miniapp/competitors/refresh', {method:'POST', body:'{}'});
    toast(`🔄 Обновляю подписчиков: ${r.queued}. Через минуту обновите список.`);
    setTimeout(() => loadCompetitors(), Math.min(90000, 3000 + r.queued*1700));
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Собрать аудиторию конкурента: форма парсера с этим источником.
function compToParser(id) {
  const c = (CMPT_ROWS||[]).find(x => x.id===id); if (!c) return;
  openParser();
  openParserModal();
  document.getElementById('parserSrc').value = c.username;
}

function openCompModal() {
  document.getElementById('compUsername').value='';
  document.getElementById('compUsername').readOnly=false;
  document.getElementById('compLabel').value='';
  document.getElementById('compErr').style.display='none';
  document.getElementById('compBtn').disabled=false;
  document.getElementById('compBtn').textContent='➕ Добавить';
  document.getElementById('compMbg').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function closeCompModal() { document.getElementById('compMbg').classList.remove('show'); }

async function saveComp() {
  const names = [...new Set(document.getElementById('compUsername').value.split(/[\s,;]+/)
    .map(x => x.trim().replace(/^@/,'').replace(/.*t\.me\//,'').replace(/\/+$/,'')).filter(Boolean))].slice(0,50);
  const label = document.getElementById('compLabel').value.trim();
  const errEl = document.getElementById('compErr');
  errEl.style.display='none';
  if (!names.length) { errEl.textContent='Введите username'; errEl.style.display='block'; return; }
  const btn = document.getElementById('compBtn');
  const btnText = btn.textContent;
  btn.disabled=true; btn.textContent='⏳ Сохраняю...';
  let ok = 0; const fails = [];
  try {
    for (const username of names) {
      try { await api('/api/miniapp/competitor', {method:'POST', body:JSON.stringify({username, label:label||null})}); ok++; }
      catch(e) { fails.push('@'+username+': '+errRu(e)); }
    }
    if (!ok) { errEl.textContent='Ошибка: '+fails[0]; errEl.style.display='block'; tg.HapticFeedback?.notificationOccurred('error'); return; }
    closeCompModal();
    tg.HapticFeedback?.notificationOccurred('success');
    toast(names.length===1 ? '✅ Сохранено' : `✅ Добавлено ${ok} из ${names.length}` + (fails.length?` · ${fails[0]}`:''));
    loadCompetitors();
  } finally { btn.disabled=false; btn.textContent=btnText; }
}

async function deleteComp(id, _el) {
  if (!await confirmDelete('Убрать конкурента из наблюдения', _el, 'Собранная по нему история пропадёт.')) return;
  try {
    await api('/api/miniapp/competitor/'+id, {method:'DELETE'});
    toast('✅ Удалено'); loadCompetitors();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Network Broadcast ───────────────────────────────────────────
function openNetBcModal() {
  document.getElementById('netbcText').value='';
  document.getElementById('netbcLen').textContent='0';
  document.getElementById('netbcErr').style.display='none';
  document.getElementById('netbcBtn').disabled=false;
  document.getElementById('netbcBtn').textContent='📣 Разослать';
  document.getElementById('netbcMbg').classList.add('show');
  _netbcLoadBots();
  tg.HapticFeedback?.impactOccurred('medium');
}

function closeNetBc() { document.getElementById('netbcMbg').classList.remove('show'); }

// Активные боты владельца — галочками, по умолчанию отмечены все: как и
// раньше, одно касание «Разослать» уходит всем, но теперь это видно и
// любого бота можно снять.
async function _netbcLoadBots() {
  const box = document.getElementById('netbcBots');
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  txt('netbcTotal', '0'); txt('netbcSelCount', '0');
  try {
    const d = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
    const bots = (d.bots || []).filter(b => b.is_active);
    box.innerHTML = bots.length
      ? bots.map(b => `<label class="chk-row" style="display:flex;align-items:center;gap:8px;padding:6px 0;font-size:var(--fs-base)">
          <input type="checkbox" class="netbc-cb" value="${esc(b.bot_id)}" checked onchange="netbcCount()">
          <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis">@${esc(b.username || b.first_name || b.bot_id)}</span>
          <span style="color:var(--hint);font-size:var(--fs-sm)">${esc(num(b.subscriber_count || 0))} подп.</span></label>`).join('')
      : '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">Нет активных ботов</div>';
    txt('netbcTotal', String(bots.length));
  } catch(e) {
    box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить ботов'), '_netbcLoadBots()');
  }
  netbcCount();
}

function _netbcChecked() {
  return [...document.querySelectorAll('#netbcBots .netbc-cb')];
}

function netbcCount() {
  txt('netbcSelCount', String(_netbcChecked().filter(c => c.checked).length));
}

function netbcPickAll(on) {
  for (const c of _netbcChecked()) c.checked = !!on;
  netbcCount();
}

async function sendNetBc() {
  const text = document.getElementById('netbcText').value.trim();
  const errEl = document.getElementById('netbcErr');
  errEl.style.display='none';
  if (!text) { errEl.textContent='Введите текст'; errEl.style.display='block'; return; }
  const boxes = _netbcChecked();
  const picked = boxes.filter(c => c.checked).map(c => parseInt(c.value, 10));
  if (!boxes.length) { errEl.textContent='Нет активных ботов для рассылки'; errEl.style.display='block'; return; }
  if (!picked.length) { errEl.textContent='Отметьте хотя бы одного бота'; errEl.style.display='block'; return; }
  const all = picked.length === boxes.length;
  // Рассылка по сети — массовая операция, которую не отменить одной кнопкой:
  // она создаёт по рассылке на каждого бота, и останавливать их пришлось бы
  // по одной. Поэтому спрашиваем до запуска, а не после.
  if (!await askConfirm((all
        ? `Сообщение уйдёт подписчикам ВСЕХ ваших активных ботов (${picked.length}). `
        : `Сообщение уйдёт подписчикам выбранных ботов: ${picked.length} из ${boxes.length}. `)
      + 'Запустится по одной рассылке на каждого бота, останавливать их придётся '
      + 'по отдельности. Запустить?')) return;
  const btn = document.getElementById('netbcBtn');
  btn.disabled=true; btn.textContent='⏳ Запуск...';
  // Все отмечены — без списка: сервер возьмёт всех активных на момент запуска.
  const body = all ? {text} : {text, bot_ids: picked};
  try {
    const d = await api('/api/miniapp/network_broadcast', {method:'POST', body:JSON.stringify(body)});
    closeNetBc();
    tg.HapticFeedback?.notificationOccurred('success');
    toast(`✅ Запущено ${d.broadcasts_created} рассылок · ${num(d.total_recipients)} получателей`);
    LOADED['broadcasts']=false; if (CUR==='broadcasts') { LOADED['broadcasts']=true; loadBroadcasts(); }
  } catch(e) {
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled=false; btn.textContent='📣 Разослать'; }
}

// ── CRM ─────────────────────────────────────────────────────────
async function loadMoreCRM() { await loadCRM(true); }

function filterCRM(q) {
  clearTimeout(_crmTimer);
  ++CRM_LIST_SEQ;
  CRM_QUERY = q.trim(); CRM_TAG='';
  document.getElementById('crm-more').style.display = 'none';
  _crmTimer = setTimeout(()=>loadCRM(false), 300);
}

function setCRMTag(t) {
  clearTimeout(_crmTimer);
  CRM_TAG=t; CRM_QUERY='';
  document.getElementById('crmSearch').value='';
  loadCRM(false);
}

// ── Audience ────────────────────────────────────────────────────
function bcastFromAudience() {
  if (!AUD_BOT) { toast('⚠️ Сначала откройте аудиторию бота'); return; }
  openBcastForBot(AUD_BOT, AUD_NAME, AUD_ACTIVE);
}

async function openAudience(botId, botName) {
  push('s-audience');
  await loadAudience(botId, botName);
  audScanMount(botId, botName);
}

// Кнопка сбора аудитории создаётся из JS: монолиту index.html расти нельзя.
// Экран только ПОКАЗЫВАЛ базу — пополнить её теми, кто уже написал боту,
// было нечем, хотя бот это умеет.
function audScanMount(botId, botName) {
  const body = document.getElementById('aud-body');
  if (!body || document.getElementById('audScanBox')) return;
  const d = document.createElement('div');
  d.id = 'audScanBox';
  d.style.cssText = 'padding:8px 16px 4px';
  d.innerHTML = '<button class="btn" onclick="audScan(' + Number(botId) + ','
    + JSON.stringify(String(botName || '')) + ')">🔄 Собрать аудиторию из обновлений</button>'
    + '<div id="audScanMsg" style="font-size:var(--fs-sm);color:var(--hint);padding:4px 0"></div>';
  body.parentNode.insertBefore(d, body);
}

async function audScan(botId, botName) {
  const msg = document.getElementById('audScanMsg');
  if (msg) { msg.style.color = 'var(--hint)'; msg.textContent = 'Читаю обновления…'; }
  try {
    const r = await api('/api/miniapp/bot/' + Number(botId) + '/audience/scan', {method:'POST'});
    if (!r.scanned) {
      if (msg) { msg.style.color = 'var(--red)'; msg.textContent = '⚠️ ' + (r.reason || 'Сбор недоступен'); }
      return;
    }
    if (msg) msg.textContent = 'Просмотрено людей: ' + num(r.seen)
      + ' · новых: +' + num(r.added) + ' · всего активных: ' + num(r.total);
    tg.HapticFeedback?.notificationOccurred?.('success');
    await loadAudience(botId, botName);
    audScanMount(botId, botName);
  } catch(e) {
    if (msg) { msg.style.color = 'var(--red)'; msg.textContent = '⚠️ ' + errRu(e,'Сбор не удался'); }
  }
}

// Повтор после сбоя вызывает ЗАГРУЗКУ, а не открытие: push() ещё раз положил
// бы тот же экран в стек, и «назад» пришлось бы жать дважды.
async function loadAudience(botId, botName) {
  AUD_BOT = botId; AUD_NAME = botName || ''; AUD_ACTIVE = 0;
  txt('aud-name', 'Аудитория · '+esc(botName));
  txt('aud-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/bot/'+botId+'/audience');
    AUD_ACTIVE = Number(d.total) || 0;
    // Теги — отдельной ручкой и ЦЕЛИКОМ: в сводке аудитории их десять самых
    // частых, и тега, которым помечены пятеро, на экране не было вовсе —
    // ни посмотреть людей, ни переименовать, ни снять. Сводку этим не
    // перегружаем: сбой тегов оставляет экран с её собственным списком.
    try {
      const t = await api('/api/miniapp/bot/'+botId+'/tags');
      if (t && Array.isArray(t.tags)) {
        d.tags = t.tags.map(x => ({tag: x.tag, cnt: x.count}));
      }
    } catch(_) {}
    txt('aud-body', buildAudience(d, botId, botName));
  } catch(e) {
    txt('aud-body', errHtml(errRu(e), `loadAudience(${botId},'${escJs(botName)}')`));
  }
}

function buildAudience(d, botId, botName) {
  const growth = d.growth||[];
  let chartHtml = '';
  if (growth.length) {
    const max = Math.max(...growth.map(g=>g.new_users||0), 1);
    chartHtml = `<div class="sec">Рост за 14 дней</div>
    <div class="lst" style="padding:14px 14px 10px;margin:0 16px">
      <div class="chart" style="height:70px">${growth.map(g=>{
        const h = Math.max(3, Math.round((g.new_users||0)/max*60));
        const lbl = dt(g.day, {day:'2-digit',month:'2-digit'});
        return `<div class="bar-wrap"><div class="bar" style="height:${h}px"></div><div class="bar-lbl">${lbl}</div></div>`;
      }).join('')}</div>
    </div>`;
  }
  // Экран был пятью числами, диаграммой и тегами с cursor:default: ни одной
  // двери. Числа здесь — это люди, и каждое ведёт туда, где с этими людьми
  // можно работать: список подписчиков, когорты по активности (оттуда уходит
  // рассылка), срез по тегу.
  const bnJs = escJs(botName);
  const tags = d.tags||[];
  const tagsHtml = tags.length ? `
    <div class="sec" style="margin-top:8px">Теги подписчиков · нажмите, чтобы увидеть людей</div>
    <div class="lst">${tags.map(t=>`<div class="li" style="cursor:pointer" role="button" tabindex="0"
      onclick="openBotSubs(${botId},'${bnJs}','${escJs(t.tag||'')}')">
      <div class="ava ava-orange">🏷</div>
      <div class="li-body"><div class="li-name">#${esc(t.tag||'')}</div>
        <div class="li-sub">показать подписчиков с этим тегом</div></div>
      <span class="badge b-bl">${num(t.cnt||0)}</span>
      <span class="icon-btn" role="button" tabindex="0" title="Переименовать или снять тег у всех"
        onclick="event.stopPropagation();botTagMenu(${botId},'${escJs(t.tag||'')}',${Number(t.cnt||0)})">⚙️</span>
    </div>`).join('')}</div>` : '';
  const tile = (val, lbl, fn, hint) => `<div class="s2col" role="button" tabindex="0"
      style="cursor:pointer" onclick="${fn}">
      <div class="s2val">${val}</div><div class="s2lbl">${lbl}</div>
      <div class="s2lbl" style="opacity:.65">${hint}</div></div>`;
  return `
    <div class="stats2" style="grid-template-columns:1fr 1fr 1fr">
      ${tile(num(d.total), 'Всего', `openBotSubs(${botId},'${bnJs}')`, 'список')}
      ${tile(num(d.active), 'Активных', `openEngagement(${botId})`, 'когорты')}
      ${tile(num(d.new_7d), 'За 7 дней', `openNewUsers()`, 'кто пришёл')}
    </div>
    <div class="stats2" style="grid-template-columns:1fr 1fr;margin-top:8px">
      ${tile('+'+num(d.new_today), 'Сегодня', `openNewUsers()`, 'кто пришёл')}
      ${tile('+'+num(d.new_30d), 'За 30 дней', `openNewUsers()`, 'кто пришёл')}
    </div>
    ${chartHtml}
    ${tagsHtml}
    <div style="height:16px"></div>`;
}

// ── Account Warmup control ──────────────────────────────────────
async function startWarmup(accId, planType) {
  try {
    const d = await api('/api/miniapp/account/'+accId+'/warmup/start', {
      method:'POST', body: JSON.stringify({plan_type: planType})
    });
    tg.HapticFeedback?.notificationOccurred('success');
    toast('🔥 Прогрев запущен · '+d.target_days+' дней');
    openAccount(accId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,160)); }
}

async function pauseWarmup(accId) {
  try {
    await api('/api/miniapp/account/'+accId+'/warmup/pause', {method:'POST'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('⏸ Прогрев поставлен на паузу');
    openAccount(accId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Возобновить приостановленный план (не начинать заново с дня 0 — продолжить прогресс).
async function resumeWarmup(accId, planId) {
  try {
    await api('/api/miniapp/warmup/'+planId+'/resume', {method:'POST'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('▶ Прогрев возобновлён');
    openAccount(accId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Schedule ────────────────────────────────────────────────────
async function openSchedule(botId, botName) {
  SCH_BOT_ID = botId;
  SCH_BOT_NAME = botName;
  txt('sch-name', 'Расписание · '+esc(botName));
  txt('schList', '<div class="spin-wrap"><div class="spin"></div></div>');
  push('s-schedule');
  await loadSchedules();
}

async function loadSchedules(more) {
  // Расписание листается: было жёсткое LIMIT 20 по времени отправки, то есть у
  // бота с регулярной рассылкой экран показывал последние двадцать строк как
  // всё расписание — и отменить двадцать первую было нельзя.
  if (!more) { SCH_ROWS = []; SCH_PAGE = null; }
  try {
    const d = await api('/api/miniapp/bot/'+SCH_BOT_ID+'/schedules?limit=20&offset=' + SCH_ROWS.length);
    SCH_ROWS = SCH_ROWS.concat(d.schedules||[]);
    SCH_PAGE = d.page||null;
    schRender();
  } catch(e) {
    if (SCH_ROWS.length) { toast('⚠️ ' + errRu(e, 'Не удалось подгрузить')); return; }
    txt('schList', errHtml(errRu(e), retryCall('loadSchedules')));
  }
}

function schMore() { loadSchedules(true); }

function schRender() {
  if (!SCH_ROWS.length) {
    txt('schList', empty('⏰','Нет запланированных рассылок','Нажмите + Запланировать'));
    return;
  }
    const statIco = {pending:'⏳',done:'✅',cancelled:'❌',missed:'⚠️'};
    // Время печатается в часовом поясе устройства (toLocaleString), а подпись
    // рядом утверждала «UTC»: в Киеве рассылка на 12:00 выглядела как
    // назначенная на 12:00 по Гринвичу, то есть на два часа позже.
    txt('schList', SCH_ROWS.map(s=>{
      // Пустое или битое время печаталось как «Invalid Date» — по-английски и
      // без смысла. Без даты строка честно говорит «время не задано».
      const _at = new Date(s.execute_at);
      const dt = (s.execute_at && !isNaN(_at)) ? _at.toLocaleString('ru-RU',{dateStyle:'short',timeStyle:'short'}) : 'Время не задано';
      const [bc,bl] = stb(s.status);
      const preview = (s.message_text||'').substring(0,60);
      const canCancel = s.status==='pending';
      return `<div class="li" style="display:block;cursor:default;padding:11px 14px">
        <div style="display:flex;align-items:center;gap:10px">
          <div class="ava ava-orange">${statIco[s.status]||'⏰'}</div>
          <div class="li-body">
            <div class="li-name">${dt}${schRepeatLabel(s.repeat_interval_min) ? ' · 🔁 ' + schRepeatLabel(s.repeat_interval_min) : ''}</div>
            <div class="li-sub">${esc(preview)}${preview.length===60?'…':''}</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px">
            <span class="badge ${bc}">${bl}</span>
            ${canCancel?`<span style="font-size:var(--fs-md);color:var(--red);cursor:pointer;font-weight:500" onclick="cancelSchedule(${s.id})">Отмена</span>`:''}
          </div>
        </div>
      </div>`;
    }).join('')
      + UI.more({shown: SCH_ROWS.length, total: SCH_PAGE ? SCH_PAGE.total : null,
                 maybeMore: !!(SCH_PAGE && SCH_PAGE.has_more), fn: 'schMore',
                 allLabel: 'Показано всё расписание'}));
}

function openSchModal() {
  document.getElementById('schText').value='';
  { const _r=document.getElementById('schRepeat'); if(_r) _r.value='none'; }
  document.getElementById('schErr').style.display='none';
  document.getElementById('schBtn').disabled=false;
  document.getElementById('schBtn').textContent='⏰ Запланировать';
  // Default: завтра 10:00 ЛОКАЛЬНОГО времени (поле datetime-local показывает локальное;
  // submit конвертирует local→UTC). Раньше подставлялось UTC → рассинхрон с submit.
  const d = new Date(); d.setDate(d.getDate()+1); d.setHours(10,0,0,0);
  document.getElementById('schDate').value = toLocalInput(d);
  document.getElementById('schMbg').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function closeSchModal() { document.getElementById('schMbg').classList.remove('show'); }

async function saveSchedule() {
  const text = document.getElementById('schText').value.trim();
  const dateVal = document.getElementById('schDate').value;
  const errEl = document.getElementById('schErr');
  errEl.style.display='none';
  if (!text) { errEl.textContent='Введите текст'; errEl.style.display='block'; return; }
  if (!dateVal) { errEl.textContent='Выберите дату'; errEl.style.display='block'; return; }
  const dt = new Date(dateVal);  // datetime-local — ЛОКАЛЬНОЕ время (без +'Z')
  if (isNaN(dt.getTime()) || dt < new Date()) { errEl.textContent='Дата должна быть в будущем'; errEl.style.display='block'; return; }
  const btn = document.getElementById('schBtn');
  btn.disabled=true; btn.textContent='⏳ Сохранение...';
  try {
    const repeat = document.getElementById('schRepeat')?.value || 'none';
    await api('/api/miniapp/bot/'+SCH_BOT_ID+'/schedule', {
      method:'POST', body: JSON.stringify({text, execute_at: dt.toISOString(), repeat})
    });
    closeSchModal();
    tg.HapticFeedback?.notificationOccurred('success');
    toast(repeat==='none'?'✅ Рассылка запланирована':'✅ Повторяемая рассылка создана');
    await loadSchedules();
  } catch(e) {
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled=false; btn.textContent='⏰ Запланировать'; }
}

// Повтор виден в списке: повторяемая рассылка без пометки выглядела разовой,
// и отмена «одной» снимала всю цепочку будущих отправок.
function schRepeatLabel(min) {
  const m = Number(min) || 0;
  if (m <= 0) return '';
  if (m === 1440) return 'ежедневно';
  if (m === 10080) return 'еженедельно';
  if (m % 1440 === 0) return 'каждые ' + (m / 1440) + ' дн.';
  if (m % 60 === 0) return 'каждые ' + (m / 60) + ' ч';
  return 'каждые ' + m + ' мин';
}

async function cancelSchedule(id) {
  if (!await askConfirm('Отменить эту запланированную рассылку? Вернуть её нельзя — только запланировать заново.')) return;
  try {
    await api('/api/miniapp/schedule/'+id+'/cancel', {method:'POST'});
    toast('⚠️ Отменено'); await loadSchedules();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Templates ───────────────────────────────────────────────────
function _tplSearchDebounced() { clearTimeout(_TPL_T); _TPL_T=setTimeout(()=>loadTemplates(),350); }

function useTplById(id) {
  const t = TPL_ROWS.find(x => x.id===id); if (!t) return;
  useTpl(t.id, t.name||'', t.template?.text||'');
}

function openTplEdit(id, copy) {
  const t = TPL_ROWS.find(x => x.id===id); if (!t) return;
  openTplModal();
  TPL_EDIT_ID=copy?null:id; TPL_REV=t.revision;
  document.getElementById('tplName').value = (t.name||'') + (copy ? ' (копия)' : '');
  document.getElementById('tplText').value = t.template?.text || '';
  document.getElementById('tplLen').textContent = (t.template?.text||'').length;
  txt('tplModalTitle', copy ? '⧉ Копия шаблона' : '✏️ Изменить шаблон');
}

// Тот же разбор, что у предпросмотра рассылки: подстановки, затем варианты.
function previewTpl() {
  const raw = document.getElementById('tplText').value;
  const el = document.getElementById('tplPreview');
  if (!raw.trim()) { el.style.display='none'; return; }
  const t = tplFill(raw, {name: 'Иван Петров', username: 'ivan'});
  el.textContent=t+'\n(пример)';
  el.style.display = 'block';
}

function useTpl(id, name, text) {
  // Вставить шаблон в тот композер, откуда пришли (TPL_TARGET), а не только в рассылку.
  const ta = document.getElementById(TPL_TARGET) || document.getElementById('bcastText');
  if (ta) {
    ta.value = text;
    // Обновить счётчик длины: у mpText/cmpText/bcastText свои input-слушатели.
    ta.dispatchEvent(new Event('input', {bubbles:true}));
    const lenId = {bcastText:'bcastLen', mpText:'mpLen', cmpText:'cmpLen', netbcText:'netbcLen', chPostText:'chPostLen'}[TPL_TARGET];
    const lenEl = lenId && document.getElementById(lenId);
    if (lenEl) lenEl.textContent = text.length;
  }
  if (typeof tplNoteUse === 'function') tplNoteUse(id);
  back();
  toast('📝 Шаблон «'+name+'» вставлен');
}

async function deleteTpl(id, _el) {
  if (!await confirmDelete('Удалить шаблон', _el, 'Его текст не восстановить.')) return;
  try {
    await api('/api/miniapp/template/'+id, {method:'DELETE'});
    toast('✅ Удалено'); loadTemplates();
    if (typeof tplCachesReset === 'function') tplCachesReset();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function openTplModal() {
  ++TPL_FORM; TPL_EDIT_ID=TPL_REV=null;
  txt('tplModalTitle', '📝 Новый шаблон');
  const pv = document.getElementById('tplPreview'); if (pv) pv.style.display='none';
  document.getElementById('tplName').value='';
  document.getElementById('tplText').value='';
  document.getElementById('tplLen').textContent='0';
  document.getElementById('tplErr').style.display='none';
  document.getElementById('tplBtn').disabled=false;
  document.getElementById('tplMbg').classList.add('show');
  if (typeof tplRenderVarsBar === 'function') tplRenderVarsBar();
  tg.HapticFeedback?.impactOccurred('medium');
}

function closeTplModal() { document.getElementById('tplMbg').classList.remove('show'); }

async function saveTpl() {
  const btn=document.getElementById('tplBtn'), err=document.getElementById('tplErr');
  if(btn.disabled) return;
  const name=document.getElementById('tplName').value.trim(),text=document.getElementById('tplText').value.trim();
  if(!name||!text) {err.textContent='Введите название и текст';err.style.display='block';return;}
  const id=TPL_EDIT_ID, form=TPL_FORM;
  btn.disabled=true;
  err.style.display='none';
  try {
    const body=JSON.stringify({name,text,expected_revision:TPL_REV});
    if(id) await api('/api/miniapp/template/'+id,{method:'PUT',body});
    else await api('/api/miniapp/template',{method:'POST',body});
    if(form!==TPL_FORM) return;
    closeTplModal();
    toast('Шаблон сохранён');
    tplCachesReset();
    loadTemplates();
  } catch(e) {
    if(form!==TPL_FORM) return;
    err.style.display='block';
    err.textContent=errRu(e);
    if(e.status===409) {
      err.insertAdjacentHTML('beforeend',` <button class="btn btn-s" onclick="TPL_EDIT_ID=null;saveTpl()">Сохранить копию</button>`);
    }
  } finally {if(form===TPL_FORM)btn.disabled=false;}
}

function closeFunnelDetailView(prefix = '') {
  _funnelDetailRead = null;
  CUR_FUNNEL_ID = null;
  CUR_FUNNEL_STEPS = [];
  FS_EDIT_ID = null;
  document.getElementById('fd-name').textContent = 'Воронка';
  txt('fd-body', errHtml(prefix+'Откройте воронку заново из списка.', null));
}

function funnelDetailAction() {
  const view=_funnelDetailRead, id=CUR_FUNNEL_ID, scope=view?.scope, nav=STACK_REV;
  const active=()=>_funnelDetailRead===view&&CUR_FUNNEL_ID===id&&TK!==false&&
    nav===STACK_REV&&STACK.at(-1)==='s-funneldetail'&&scope===_editorAuth();
  return id&&view&&active()?{view,id,scope,active}:null;
}

function lockFunnelEditor(view) {
  const input=document.getElementById('fsText'), delay=document.getElementById('fsDelay');
  const btn=document.getElementById('fsBtn');
  view.busy=input.readOnly=delay.disabled=btn.disabled=true;
  return ()=>{view.busy=input.readOnly=delay.disabled=btn.disabled=false;};
}

async function writeFunnelStep(method, stepId, el) {
  const ctx=funnelDetailAction();
  if(!ctx||ctx.view.busy)return;
  const {view,id,scope,active}=ctx, key='funnel-step:'+id;
  if(scope.pending.has(key))return;
  const input=document.getElementById('fsText'), delay=document.getElementById('fsDelay');
  const title=document.getElementById('fd-name').textContent;
  const add=method==='POST', remove=method==='DELETE', text=input.value.trim();
  const step=CUR_FUNNEL_STEPS.find(s=>s.id===stepId);
  if(!add&&!step||add&&FS_EDIT_ID!==null)return;
  if(remove) {
    if(step.step_order<=1||!document.getElementById('fd-body').contains(el))return;
    if(text||FS_EDIT_ID!==null){toast('Сначала сохраните или очистите черновик');return;}
  } else if(!text){toast('❗ Введите текст шага');return;}
  const path=add?'/api/miniapp/funnel/'+id+'/step':'/api/miniapp/funnel/step/'+stepId;
  const body=remove?undefined:JSON.stringify({message_text:text,delay_minutes:parseInt(delay.value)||0});
  const unlock=lockFunnelEditor(view);
  try {
    if(remove&&!await confirmDelete('Удалить шаг',el))return;
    if(!active()||scope.pending.has(key))return;
    const request=_apiRaw(path,{method,body,editorScope:scope,editorActive:active});
    scope.pending.set(key,request);
    let r;
    try{r=await request;}finally{scope.pending.delete(key);}
    if(!active())return;
    if(r?.ok!==true||add&&(!Number.isInteger(r.step_id)||r.step_id<1))
      throw Error('Изменение не подтверждено. Проверьте список шагов.');
    toast(add?'✅ Шаг добавлен':remove?'✅ Шаг удалён':'💾 Шаг изменён');
    return openFunnelDetail(id,title);
  } catch(e){if(active())toast('⚠️ '+errRu(e,'Ошибка'));}
  finally{unlock();}
}

function paintFunnelToggle(on) {
  const el=document.getElementById('fd-toggle'), head=document.getElementById('fd-toggle-head');
  const known=typeof on==='boolean';
  const label=known?(on?'Воронка включена':'Воронка выключена'):'Статус не подтверждён';
  document.getElementById('fd-toggle-state').textContent=label;
  el.classList.toggle('on',on===true);el.classList.toggle('off',on===false);
  el.setAttribute('aria-label',known?'Статус воронки':'Проверить статус');
  if(known){el.setAttribute('role','switch');el.setAttribute('aria-checked',String(on));}
  else{el.removeAttribute('role');el.removeAttribute('aria-checked');}
  head.textContent=known?'Вкл/Выкл':'Проверить статус';
}

async function changeFunnelStatus(id,scope,active,retained,paint,disable,checkFirst,invalidate) {
  const key='funnel-step:'+id, unknown='funnel-check:'+id;
  if(!active()||scope.pending.has(key))return;
  const check=checkFirst||scope.pending.has(unknown);
  scope.pending.set(unknown,true);
  invalidate?.();
  disable(true);
  const request=_apiRaw('/api/miniapp/funnel/'+id+(check?'/steps':'/toggle'),
    {method:check?'GET':'PUT',editorScope:scope,editorActive:active});
  scope.pending.set(key,request);
  try {
    const r=await request;
    if(!active())return;
    const state=check?(r?.funnel?.id===id?r.funnel:null):(r?.ok===true?r:null);
    if(typeof state?.is_active!=='boolean')throw Error('Статус не подтверждён');
    scope.pending.delete(unknown);
    paint(state.is_active);
  } catch(e) {
    if(active())paint(null);
  } finally {
    scope.pending.delete(key);
    if(retained()){
      if(!active())paint(null);
      disable(false);
    }
  }
}

async function filterOpLog(status) {
  const run = OPDET_RUN, panel = document.getElementById('opdetJournal');
  if (!_opJournalRetained(run, panel)) return;
  clearTimeout(OPLOG_T);
  OPLOG_FILTER = status || '';
  const el = document.getElementById('oplogList');
  // Target/executor shortcuts exist before the journal's first page.
  // Let the selected query mount the panel; the older page cannot own it.
  if (!el) return OPLOG_READ_INITIAL.get(panel)?.();
  const rev = ++OPLOG_REV;
  const retained = () => _opJournalRetained(run, panel) && rev === OPLOG_REV;
  // Срез — НОВЫЙ запрос с первой страницы: старые строки не остаются на экране.
  OPLOG_ROWS = [];
  _opLogPendingSlice(el);
  try {
    const d = await api(_opLogQuery(0));
    if (!retained()) return;
    _checkOpLogPacket(d, 0);
    if (d.journal_pruned === true) return _opLogPrune(panel);
    OPLOG_ROWS = d.logs;
    OPLOG_TOTAL = d.total ?? OPLOG_ROWS.length;
    OPLOG_COUNTS = d.counts || {}; OPLOG_OUT = d.outcomes || [];
    renderOpLog();
  } catch(e) {
    if (retained()) {
      txt('oplogSec','📋 Журнал · срез не подтверждён');
      el.innerHTML = errHtml(errRu(e, 'Не удалось загрузить журнал'), 'filterOpLog(OPLOG_FILTER)');
    }
  } finally {
    if (retained()) OPLOG_LOADING = false;
  }
}

// Счётчик живёт в отдельной стабильной функции: сам загрузчик сводки
// остаётся ленивым и вызывается только при открытии блока.
function _opsFailuresGeneration(advance=false) {
  if (advance) _opsFailuresGeneration.value = (_opsFailuresGeneration.value || 0) + 1;
  return _opsFailuresGeneration.value;
}

// Сводка «что чаще всего срывается». Группы (вид операции + причина без
// номеров и имён) считает services/error_digest — тот же код, которым это
// печатает админка, но в срезе владельца. Открывается по раскрытию блока,
// а не на каждом входе в журнал: лишний запрос на каждом открытии экрана.
async function loadOpsFailures() {
  const host = document.getElementById('opsFailBody'), period = document.getElementById('opsFailDays');
  if (!host || !period) return;
  const days = Number(period.value), scope = _editorAuth(), rev = STACK_REV;
  const run = _opsFailuresGeneration(true);
  const current = () => run === _opsFailuresGeneration() && rev === STACK_REV && STACK.at(-1) === 's-ops' &&
    host.isConnected && host.closest('details')?.open && Number(period.value) === days &&
    !!scope.token && scope.proof === _deviceProof && scope === _editorAuth();
  if (!current()) return;
  host.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/operations/failures?days=' + days,{editorScope:scope,editorActive:current});
    if (!current()) return;
    const groups = d?.groups, failed = d?.failed, fin = d?.finished, gt = d?.groups_total;
    const count = n => Number.isSafeInteger(n) && n >= 0;
    // Counts and rows are read separately; an inconsistent receipt isn't a healthy empty digest.
    const sampled = Math.min(failed,20000); // error_digest: row cap, then 10000 groups, then page of 15
    if (d?.days !== days || ![failed,fin,gt].every(count) || failed > fin || !Array.isArray(groups) ||
        groups.length !== Math.min(gt,15) || gt > Math.min(sampled,10000) || d.has_more !== (gt > groups.length) ||
        (failed === 0) !== (groups.length === 0) ||
        !groups.every(g=>count(g?.count) && g.count > 0 && typeof g.op_type === 'string' && typeof g.error === 'string' && typeof g.last_at === 'string' && dtOf(g.last_at))) throw Error('Сводка сбоев не подтверждена');
    const shown = groups.reduce((n,g)=>n+g.count,0), omitted = gt-groups.length;
    if (omitted ? shown+omitted > sampled : shown !== sampled) throw Error('Сводка сбоев не подтверждена');
    if (!groups.length) {
      // Собираем в переменную и присваиваем одной строкой — так же, как
      // остальные экраны: подстановки в строке с innerHTML считает сторож
      // tests/test_innerhtml_interpolations_are_escaped.py.
      const none = fin
        ? `<p>За период сорвавшихся операций нет — завершилось ${num(fin)} ${plural(fin,'операция','операции','операций')}.</p>`
        : '<p>За период не завершилось ни одной операции, считать нечего.</p>';
      host.innerHTML = none;
      return;
    }
    // Доля от завершившихся: «120 сбоев» без неё не прочитать — это процент
    // или половина.
    const share = fin ? ' · ' + Math.round(failed * 100 / fin) + '% от завершившихся' : '';
    // Причин бывает больше, чем приехало: без этой подписи обрезанный список
    // читается как «вот все мои беды», и чинят не ту причину.
    const cut = gt > groups.length
      ? `<p style="color:var(--hint);font-size:var(--fs-sm)">Показаны ${num(groups.length)} частых причин из ${num(gt)}</p>`
      : '';
    const capped = failed > 20000 || gt === 10000 ? '<p>Причины по ограниченной выборке сбоев.</p>' : '';
    const head = `<p>Сорвалось ${num(failed)} из ${num(fin)}${share}</p>` + capped + cut;
    host.innerHTML = head + groups.map(g => `
      <div class="row">
        <div class="row-body">
          <div class="row-name">${esc(opRu(g.op_type) || 'операция')} · ${num(g.count)} ${plural(Number(g.count)||0,'сбой','сбоя','сбоев')}</div>
          <div class="row-val" style="white-space:normal;line-height:1.35">${esc(g.error || 'без текста ошибки')}</div>
          <div class="row-val" style="color:var(--hint)">последний раз ${ago(g.last_at)}</div>
          <div style="margin-top:6px"><button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="opsFailOpen('${escJs(String(g.op_type||''))}')">Показать такие операции</button></div>
        </div>
      </div>`).join('');
  } catch(e) { if (current()) host.innerHTML = errHtml(errRu(e,'Сводка сбоев недоступна'), 'loadOpsFailures()'); }
}

// Из группы — в журнал по этому типу и статусу «ошибки»: раньше причину
// читали в карточке, а вернуться к «всем таким» было нечем.
function opsFailOpen(type) {
  // opsGo сам снимает поиск, проект и подсвечивает нужный сегмент — своим
  // querySelector по номеру чипа это ломалось бы от любой перестановки.
  opsGo('failed');
  const sel = document.getElementById('opsType');
  if (sel && type) { sel.value = type; onOpsType(type); }
}
