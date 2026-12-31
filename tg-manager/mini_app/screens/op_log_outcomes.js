// ── Журнал операции: срезы по статусу и итоги по кодам (R4) ───────────────
// Срезы по статусу жили в index.html. Сервер с R3 отдаёт и сводку по кодам
// итога (`outcomes` в /operation/{id}/log: код, подпись, сколько целей,
// можно ли повторить; последним — «без итога», цели, до которых операция не
// дошла) и принимает повтор только выбранных кодов (`retry_targets` с
// {"outcomes": [...]}), но экран это не читал: повторить можно было только все
// упавшие цели разом, а «пустить остаток» — никак. Здесь — строка итогов под
// срезами: каждый код со счётом, у повторяемых — «↺ Повторить N», у «без итога»
// — «▶ Пустить остаток N». Повтор — новая операция только по этим целям.

// Запрос страницы журнала со всеми срезами; код итога (R4) — `outcome`.
function _opLogQuery(offset) {
  let u = '/api/miniapp/operation/' + OPLOG_ID + '/log?limit=' + OPLOG_PAGE + '&offset=' + offset;
  if (OPLOG_FILTER) u += '&status=' + encodeURIComponent(OPLOG_FILTER);
  if (OPLOG_Q) u += '&q=' + encodeURIComponent(OPLOG_Q);
  if (OPLOG_ACC) u += '&acc=' + OPLOG_ACC;
  if (OPLOG_OUTC) u += '&outcome=' + encodeURIComponent(OPLOG_OUTC);
  return u;
}

// Нажатие на код итога — список целей только с этим кодом; второе нажатие или
// «Все коды» снимает отбор. «Без итога» строк журнала не имеет — не отбирается.
function filterOpLogOutcome(code) {
  OPLOG_OUTC = !code || OPLOG_OUTC === code ? '' : String(code);
  return filterOpLog(OPLOG_FILTER);
}

function renderOpLogChips() {
  renderOpLogOutcomes();
  const box = document.getElementById('oplogChips');
  if (!box) return;
  box.hidden = false;
  const c = OPLOG_COUNTS || {};
  const bad = Object.keys(c).filter(k => k !== 'ok');
  // OPLOG_TOTAL приходит с сервера уже с учётом поиска — чип «Все» и список
  // считают один и тот же набор.
  const defs = [['', 'Все', OPLOG_TOTAL], ['ok', box.hasAttribute('data-geo-creation')?'Результат записан':'🟢 Успешно', c.ok || 0]];
  bad.forEach(k => defs.push([k, (k === 'started' ? '🔵 ' : (k === 'skipped' || k === 'skip') ? '⚪ ' : '🔴 ') + _opLogStRu(k), c[k] || 0]));
  // Срез, за которым никого нет, не показываем: обещание без содержания.
  const vis = defs.filter(([k,,n]) => k === '' || n > 0);
  const accChip = OPLOG_ACC
    ? `<span class="lf-chip on" role="button" tabindex="0" aria-label="Показать все аккаунты" onclick="filterOpLogAcc(0)">Аккаунт ${esc(OPLOG_ACC_NAME || '#' + OPLOG_ACC)} ✕</span>`
    : '';
  if (vis.length <= 1 && !accChip) { box.style.display='none'; box.innerHTML=''; return; }
  box.style.display = 'flex';
  box.innerHTML = accChip + vis.map(([k,lbl,n]) =>
    `<span class="lf-chip${OPLOG_FILTER===k?' on':''}" role="button" tabindex="0" aria-pressed="${OPLOG_FILTER===k}" onclick="filterOpLog('${k}')">${esc(lbl)} ${_opLogNum(n)}</span>`).join('');
}

// Итоги по кодам. Кнопка — только где сервер говорит, что код повторяем, и сама
// операция допускает точечный повтор (тот же флаг и правило, что у
// «Повторить упавшие»): кнопка с ответом «не поддержано» — тупик.
function renderOpLogOutcomes() {
  const chips = document.getElementById('oplogChips');
  if (!chips) return;
  let box = document.getElementById('oplogOutcomes');
  if (!box) {
    chips.insertAdjacentHTML('afterend', '<div id="oplogOutcomes" style="padding:0 16px 8px"></div>');
    box = document.getElementById('oplogOutcomes');
  }
  const list = (Array.isArray(OPLOG_OUT) ? OPLOG_OUT : []).filter(x => x && x.code && Number(x.n) > 0);
  if (!list.length) { box.innerHTML = ''; return; }
  const op = OPLOG_OP;
  // Со срезом, поиском или аккаунтом сервер считает коды по отобранным строкам,
  // а повтор берёт все цели кода: кнопка с числом среза обещала бы не то.
  const whole = !OPLOG_FILTER && !OPLOG_Q && !OPLOG_ACC && !OPLOG_OUTC;
  const canRetry = whole && !!(op && String(op.id) === String(OPLOG_ID) && op.retry_targets_ok && opCanRetry(op));
  const reset = OPLOG_OUTC
    ? ' · <span class="sel-bar-link" role="button" tabindex="0" onclick="filterOpLogOutcome(\'\')">✕ Все коды</span>' : '';
  box.innerHTML = '<div style="font-size:var(--fs-xs);color:var(--hint);margin:0 0 4px">Итог по целям' + reset + '</div>' +
    list.map(x => {
      const n = Number(x.n), rest = x.code === 'untouched';
      const btn = canRetry && x.retryable
        ? '<button type="button" class="btn btn-s" style="flex:0 0 auto;padding:4px 10px;font-size:var(--fs-sm)" '
          + 'onclick="opLogRetryOutcome(\'' + escJs(x.code) + '\',' + n + ',this)">'
          + (rest ? '▶ Пустить остаток ' : '↺ Повторить ') + _opLogNum(n) + '</button>' : '';
      return '<div style="display:flex;align-items:center;gap:8px;min-height:32px;border-top:1px solid var(--sep)">'
        + (rest ? '<span style="flex:1;min-width:0">' + esc(x.label || x.code) + '</span>'
          : '<span role="button" tabindex="0" aria-pressed="' + (OPLOG_OUTC === x.code) + '" style="flex:1;min-width:0;cursor:pointer'
            + (OPLOG_OUTC === x.code ? ';font-weight:600;color:var(--accent)' : '') + '" onclick="filterOpLogOutcome(\'' + escJs(x.code) + '\')">'
            + esc(x.label || x.code) + '</span>')
        + '<b style="font-variant-numeric:tabular-nums">' + _opLogNum(n) + '</b>' + btn + '</div>';
    }).join('');
}

async function opLogRetryOutcome(code, n, btn) {
  const op = OPLOG_OP;
  if (!op || String(op.id) !== String(OPLOG_ID) || (btn && btn.disabled)) return;
  const x = (OPLOG_OUT || []).find(o => o && o.code === code);
  if (!x) return;
  const what = _opLogNum(n) + ' ' + plural(n, 'цель', 'цели', 'целей');
  const ask = code === 'untouched'
    ? 'Пустить остаток: ' + what + ', до которых операция не дошла?\nЭто новая операция только по этим целям.'
    : 'Повторить ' + what + ' с итогом «' + (x.label || code) + '»?\nЭто новая операция только по этим целям; остальные не трогаются.';
  if (!await askConfirm(ask)) return;
  if (btn) btn.disabled = true;
  try {
    const d = await api('/api/miniapp/operation/' + op.id + '/retry_targets',
      {method: 'POST', body: JSON.stringify({outcomes: [code]})});
    const c = Number(d && d.count || 0);
    toast(d && d.duplicate
      ? '↺ Такой повтор уже идёт' + (d.op_id ? ': операция #' + d.op_id : '')
      : '↺ Поставлено: ' + _opLogNum(c) + ' ' + plural(c, 'цель', 'цели', 'целей')
        + (d && d.op_id ? ' · операция #' + d.op_id : ''));
    if (typeof loadOps === 'function') loadOps();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось поставить повтор').substring(0, 120));
    if (btn) btn.disabled = false;
  }
}
