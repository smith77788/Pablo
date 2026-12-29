// ── Итог проверки аккаунтов по группам (R8) ─────────────────────────────
// Массовая проверка из списка писала «Результат — в боте»: раскладку
// («живые», «спам-блок», «заморожены»…) владелец видел только текстом в боте и
// не мог тут же взять, скажем, всех со спам-блоком в работу. Теперь над списком
// — плашка проверки: пока идёт, сколько проверено; когда закончилась, группы со
// счётом и «Выбрать» — режим выбора с этими аккаунтами, дальше обычная панель
// «Действия с выбранными». Группы считает сервер по статусу в базе
// (/operation/{id}/check_groups), тот же, по которому работают срезы списка.

// Состояние плашки — свойство окна, а не `let` верхнего уровня: так весь модуль
// уходит в ленивый кусок и не добавляет байт первому открытию.

function accCheckStarted(opId, n) {
  if (window.__accCheck && window.__accCheck.timer) clearTimeout(window.__accCheck.timer);
  window.__accCheck = {op_id: opId, n: n, data: null, err: '', since: Date.now(), timer: 0};
  renderAccCheck();
  accCheckPoll();
}

async function accCheckPoll() {
  const st = window.__accCheck;
  if (!st) return;
  st.timer = 0;
  try {
    const d = await api('/api/miniapp/operation/' + encodeURIComponent(st.op_id) + '/check_groups');
    if (window.__accCheck !== st) return;
    st.data = d; st.err = '';
  } catch (e) {
    if (window.__accCheck !== st) return;
    st.err = errRu(e, 'Не удалось прочитать итог проверки');
  }
  renderAccCheck();
  // Опрос — пока проверка идёт, но не дольше получаса: дальше «Обновить».
  if (!(st.data && st.data.done) && !st.err && Date.now() - st.since < 30 * 60 * 1000)
    st.timer = setTimeout(() => accCheckPoll(), 4000);
}

function accCheckClose() {
  if (window.__accCheck && window.__accCheck.timer) clearTimeout(window.__accCheck.timer);
  window.__accCheck = null;
  renderAccCheck();
}

function accCheckRefresh() {
  if (!window.__accCheck) return;
  if (window.__accCheck.timer) clearTimeout(window.__accCheck.timer);
  window.__accCheck.since = Date.now();
  accCheckPoll();
}

function _accCheckBox() {
  let box = document.getElementById('accCheckBox');
  if (!box) {
    const list = document.getElementById('accList');
    if (!list) return null;
    list.insertAdjacentHTML('beforebegin', '<div id="accCheckBox" class="card" style="margin:0 0 8px;padding:10px 12px"></div>');
    box = document.getElementById('accCheckBox');
  }
  return box;
}

function renderAccCheck() {
  const box = _accCheckBox();
  if (!box) return;
  const st = window.__accCheck;
  if (!st) { box.hidden = true; box.innerHTML = ''; return; }
  box.hidden = false;
  const d = st.data || {};
  const close = '<button type="button" class="btn btn-s" aria-label="Скрыть итог проверки" '
    + 'style="flex:0 0 auto;padding:2px 10px" onclick="accCheckClose()">✕</button>';
  const head = (title) => '<div style="display:flex;align-items:center;gap:8px;margin:0 0 4px">'
    + '<b style="flex:1;min-width:0">' + esc(title) + '</b>' + close + '</div>';
  if (st.err) {
    box.innerHTML = head('Итог проверки') + '<div style="display:flex;align-items:center;gap:8px">'
      + '<span style="flex:1;min-width:0;color:var(--hint)">' + esc(st.err) + '</span>'
      + '<button type="button" class="btn btn-s" style="flex:0 0 auto;padding:4px 10px" onclick="accCheckRefresh()">Обновить</button></div>';
    return;
  }
  if (!d.done) {
    const total = Number(d.total) || st.n || 0;
    const line = total ? 'Проверено ' + num(Number(d.checked) || 0) + ' из ' + num(total) : 'Проверка в очереди';
    box.innerHTML = head('🔍 Идёт проверка: ' + num(st.n) + ' акк.')
      + '<div style="display:flex;align-items:center;gap:8px"><span style="flex:1;min-width:0;color:var(--hint)">'
      + esc(line) + '</span>' + (st.timer ? '' : '<button type="button" class="btn btn-s" style="flex:0 0 auto;padding:4px 10px" onclick="accCheckRefresh()">Обновить</button>')
      + '</div>';
    return;
  }
  const groups = (Array.isArray(d.groups) ? d.groups : []).filter(g => g && Number(g.n) > 0);
  const note = d.status === 'cancelled' ? 'Проверка отменена — статус показан на сейчас'
    : d.status === 'failed' ? 'Проверка не прошла — статус показан на сейчас' : '';
  box.innerHTML = head('Итог проверки: ' + num(Number(d.accounts) || 0) + ' акк.')
    + (note ? '<div style="font-size:var(--fs-xs);color:var(--hint);margin:0 0 4px">' + esc(note) + '</div>' : '')
    + (groups.length ? groups.map(g =>
      '<div style="display:flex;align-items:center;gap:8px;min-height:32px;border-top:1px solid var(--sep)">'
      + '<span style="flex:1;min-width:0">' + esc(g.label || g.code) + '</span>'
      + '<b style="font-variant-numeric:tabular-nums">' + num(Number(g.n)) + '</b>'
      + '<button type="button" class="btn btn-s" style="flex:0 0 auto;padding:4px 10px;font-size:var(--fs-sm)" '
      + 'onclick="accCheckPick(\'' + escJs(g.code) + '\')">Выбрать</button></div>').join('')
      : '<div style="color:var(--hint)">Проверенных аккаунтов больше нет в списке</div>');
}

// «Выбрать» — режим выбора ровно с аккаунтами группы; действие с ними — в
// обычной панели снизу, со всеми её подтверждениями.
function accCheckPick(code) {
  const d = window.__accCheck && window.__accCheck.data;
  const g = d && (d.groups || []).find(x => x && x.code === code);
  if (!g || !Array.isArray(g.ids) || !g.ids.length) return;
  if (!ACC_SEL_MODE) toggleAccSelMode();
  ACC_SEL.clear();
  ACC_SEL_ALL_FILTERED = false;
  g.ids.forEach(id => ACC_SEL.add(Number(id)));
  renderAccounts(_accFiltered());
  updateAccSelBar();
  toast('Выбрано: ' + num(g.ids.length) + ' · ' + (g.label || '') + '. Действия — в панели снизу');
}
