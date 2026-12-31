// Оживление своих каналов, групп и ботов.
//
// `services/activity_engine` — движок органической активности в СОБСТВЕННЫХ
// ресурсах владельца: несколько его аккаунтов день за днём читают его каналы,
// отмечают прочитанным, ставят реакции, голосуют и комментируют, чтобы канал
// не выглядел мёртвым. Это обратное «Прогреву» (`account_warmer`), который
// ходит по ЧУЖИМ публичным каналам. У движка фоновый цикл, профили с весами
// действий, адаптивный пейсинг на FloodWait и аренда аккаунтов у арбитра — а
// дверь была одна, раздел в боте.
//
// Подписи профиля, статуса и действия приходят С СЕРВЕРА одним списком с
// ботом: собери их экран у себя, и на новом профиле два интерфейса сказали бы
// разное — а раньше в движке лежала английская копия этого списка.
let RACT_ROWS = [], RACT_TOTAL = 0, RACT_OPTS = null;
let RACT_LOG = {};   // id сессии -> { rows, total }

async function openResourceActivity() {
  push('s-ract');
  RACT_ROWS = []; RACT_TOTAL = 0; RACT_LOG = {};
  await loadResourceActivity();
}

async function loadResourceActivity() {
  const box = document.getElementById('ractList');
  if (!box) return;
  if (!RACT_ROWS.length) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/resource_activity?limit=30&offset=' + RACT_ROWS.length);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Сессии не загрузились'), 'loadResourceActivity()');
    return;
  }
  RACT_ROWS = RACT_ROWS.concat(listOf(d, 'items'));
  RACT_TOTAL = totalOf(d, RACT_ROWS);
  if (!RACT_ROWS.length) {
    box.innerHTML = empty('🫀', 'Оживления ещё не было',
      'Запустите сессию — ваши аккаунты начнут читать и реагировать в ваших каналах.',
      { label: '▶️ Запустить', fn: 'openRactModal()' });
    return;
  }
  box.innerHTML = RACT_ROWS.map((...a) => _ractRow(...a)).join('')
    + moreBtn(RACT_ROWS.length, RACT_TOTAL, 'loadResourceActivity()');
}

function _ractRow(s) {
  const done = Number(s.actions_ok || 0), fail = Number(s.actions_fail || 0);
  // Кнопки по состоянию: «Пауза» у работающей, «Продолжить» у остановленной.
  // Завершённой и отменённой состояние не меняют — им остаётся только
  // «Удалить» (вместе с журналом), как в боте.
  let acts = '';
  if (s.status === 'active') {
    acts = '<button class="btn btn-s" onclick="ractSetStatus(' + Number(s.id) + ",'paused')\">⏸ Пауза</button>"
      + '<button class="btn btn-s" onclick="ractCancel(' + Number(s.id) + ')">🚫 Отменить</button>';
  } else if (s.status === 'paused') {
    acts = '<button class="btn btn-s" onclick="ractSetStatus(' + Number(s.id) + ",'active')\">▶️ Продолжить</button>"
      + '<button class="btn btn-s" onclick="ractCancel(' + Number(s.id) + ')">🚫 Отменить</button>';
  } else if (s.status === 'cancelled' || s.status === 'completed') {
    acts = '<button class="btn btn-s" onclick="ractDelete(' + Number(s.id) + ')">🗑 Удалить</button>';
  }
  return '<div class="card" style="padding:12px;margin:0 0 8px">'
    + '<div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline">'
    + '<div style="font-weight:600">' + esc(s.name || ('Сессия #' + s.id)) + '</div>'
    + '<div style="font-size:var(--fs-sm)">' + esc(s.status_label || '') + '</div></div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px">' + esc(s.profile_label || '') + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px">День '
    + num(s.current_day) + ' из ' + num(s.target_days) + ' · '
    + num(s.daily_actions) + ' ' + plural(s.daily_actions, 'действие', 'действия', 'действий') + ' в день · '
    + num(s.accounts_count) + ' ' + plural(s.accounts_count, 'аккаунт', 'аккаунта', 'аккаунтов') + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px">Сделано: ' + num(done)
    + (fail ? ' · не вышло: ' + num(fail) : '')
    + (s.last_run_at ? ' · последний прогон ' + ago(s.last_run_at) : '') + '</div>'
    + '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">' + acts
    + '<button class="btn btn-s" onclick="ractLog(' + Number(s.id) + ')">📜 Журнал</button></div>'
    + '<div id="ractLog' + Number(s.id) + '"></div>'
    + '</div>';
}

async function ractSetStatus(id, status) {
  try {
    await api('/api/miniapp/resource_activity/' + Number(id) + '/status',
      { method: 'POST', body: JSON.stringify({ status: status }) });
  } catch (e) { toast(errRu(e, 'Не удалось изменить состояние')); return; }
  toast(status === 'active' ? '▶️ Продолжаем' : '⏸ Пауза');
  RACT_ROWS = []; RACT_TOTAL = 0;
  await loadResourceActivity();
}

async function ractCancel(id) {
  // Отмена не удаляет сессию и её журнал — так и говорим, иначе человек
  // решает, не зная, что теряет.
  if (!await askConfirm('Остановить это оживление навсегда?\nСессия останется в списке с пометкой «Отменена», журнал действий сохранится.')) return;
  await ractSetStatus(id, 'cancelled');
}

async function ractDelete(id) {
  if (!await askConfirm('Удалить сессию вместе с журналом действий? Вернуть её будет нельзя.')) return;
  try {
    await api('/api/miniapp/resource_activity/' + Number(id), { method: 'DELETE' });
  } catch (e) { toast(errRu(e, 'Не удалось удалить')); return; }
  toast('🗑 Сессия удалена');
  RACT_ROWS = []; RACT_TOTAL = 0;
  await loadResourceActivity();
}

async function ractLog(id) {
  const box = document.getElementById('ractLog' + Number(id));
  if (!box) return;
  const st = RACT_LOG[id] || { rows: [], total: 0 };
  if (!st.rows.length) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/resource_activity/' + Number(id)
      + '/log?limit=20&offset=' + st.rows.length);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Журнал не загрузился'), 'ractLog(' + Number(id) + ')');
    return;
  }
  st.rows = st.rows.concat(listOf(d, 'items'));
  st.total = totalOf(d, st.rows);
  RACT_LOG[id] = st;
  if (!st.rows.length) {
    box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:8px">Действий пока не было — первый прогон идёт раз в сутки.</div>';
    return;
  }
  box.innerHTML = '<div style="margin-top:8px;border-top:1px solid var(--border);padding-top:8px">'
    + st.rows.map(l => '<div style="font-size:var(--fs-sm);margin-bottom:4px">'
      + (l.success ? '✅ ' : '⚠️ ') + esc(l.action_label || '')
      + (l.resource_ref ? ' · ' + esc(l.resource_ref) : '')
      + (l.account_name ? ' · ' + esc(l.account_name) : '')
      + (l.performed_at ? ' · ' + ago(l.performed_at) : '')
      + (!l.success && l.error ? '<div style="color:var(--orange)">' + esc(String(l.error).slice(0, 160)) + '</div>' : '')
      + '</div>').join('')
    + moreBtn(st.rows.length, st.total, 'ractLog(' + Number(id) + ')')
    + '</div>';
}

async function openRactModal() {
  document.getElementById('ractErr').textContent = '';
  document.getElementById('ractName').value = '';
  showModal('ractMbg');
  if (!RACT_OPTS) {
    try {
      RACT_OPTS = await api('/api/miniapp/resource_activity/options');
    } catch (e) {
      document.getElementById('ractErr').textContent = errRu(e, 'Не удалось загрузить список аккаунтов');
      return;
    }
  }
  const profiles = listOf(RACT_OPTS, 'profiles');
  const plans = listOf(RACT_OPTS, 'plans');
  const accs = listOf(RACT_OPTS, 'accounts');
  const res = listOf(RACT_OPTS, 'resources');
  document.getElementById('ractProfile').innerHTML = profiles.map(p =>
    '<option value="' + esc(p.key) + '">' + esc(p.label) + '</option>').join('');
  document.getElementById('ractPlan').innerHTML = plans.map(p =>
    '<option value="' + esc(p.key) + '"' + (p.key === 'standard' ? ' selected' : '') + '>'
    + esc(p.label) + '</option>').join('');
  // Аккаунт без живой сессии сервер всё равно не возьмёт, поэтому таких в
  // списке нет вовсе: предложить и молча потерять — хуже, чем не предложить.
  const accsTotal = Number(RACT_OPTS && RACT_OPTS.accounts_total || accs.length);
  // Поиск по списку: на флоте в сотни аккаунтов пролистать галочки глазами
  // нельзя, а пропущенный аккаунт — это аккаунт, который не оживляют.
  const accsHead = accs.length > 12
    ? '<input type="text" class="inp" id="ractAccQ" placeholder="🔍 Найти аккаунт"'
      + ' aria-label="Поиск по аккаунтам" autocomplete="off"'
      + ' oninput="ractFilterAccs(this.value)" style="margin:0 0 6px">'
      + '<div id="ractAccNone" style="display:none;font-size:var(--fs-sm);color:var(--hint);padding:4px 0">Ничего не найдено</div>'
    : '';
  // Остаток называем вслух: обрезанный список выбора молча лишает владельца
  // аккаунтов, которых он в нём не видит.
  const accsTail = accsTotal > accs.length
    ? '<div style="font-size:var(--fs-sm);color:var(--orange);padding:6px 0">Показаны первые '
      + num(accs.length) + ' из ' + num(accsTotal) + ' аккаунтов — уточните поиск.</div>'
    : '';
  document.getElementById('ractAccs').innerHTML = accs.length
    ? accsHead + accs.map(a => '<label class="ract-acc-row" data-name="' + esc(String(a.name || ('Аккаунт ' + a.id)).toLowerCase()) + '" style="display:flex;gap:8px;align-items:center;font-size:var(--fs-md);padding:4px 0">'
        + '<input type="checkbox" class="ract-acc" value="' + Number(a.id) + '">'
        + '<span>' + esc(a.name || ('Аккаунт ' + a.id)) + '</span></label>').join('') + accsTail
    : '<div style="font-size:var(--fs-sm);color:var(--orange)">Нет аккаунтов с живой сессией — подключите аккаунт в разделе «Аккаунты».</div>';
  document.getElementById('ractRes').innerHTML = res.length
    ? res.map(r => '<label style="display:flex;gap:8px;align-items:center;font-size:var(--fs-md);padding:4px 0">'
        + '<input type="checkbox" class="ract-res" value="' + esc(r.ref) + '">'
        + '<span>' + esc(r.label || r.ref) + '</span></label>').join('')
    : '<div style="font-size:var(--fs-sm);color:var(--hint)">Своих каналов и ботов не найдено — оживлять пока нечего.</div>';
}

// Фильтр прячет строки, а НЕ снимает галочки: выбранный и отфильтрованный
// аккаунт обязан уехать в запуск, иначе поиск молча сужал бы выбор.
function ractFilterAccs(v) {
  const q = String(v || '').trim().toLowerCase();
  let shown = 0;
  document.querySelectorAll('#ractAccs .ract-acc-row').forEach(row => {
    const box = row.querySelector('.ract-acc');
    const hit = !q || (row.dataset.name || '').indexOf(q) >= 0 || (box && box.checked);
    row.style.display = hit ? 'flex' : 'none';
    if (hit) shown++;
  });
  const none = document.getElementById('ractAccNone');
  if (none) none.style.display = shown ? 'none' : 'block';
}

function closeRactModal() { closeModal('ractMbg'); }

async function submitRact() {
  const errEl = document.getElementById('ractErr');
  const btn = document.getElementById('ractBtn');
  const ids = Array.from(document.querySelectorAll('.ract-acc:checked')).map(c => Number(c.value));
  if (!ids.length) { errEl.textContent = 'Выберите хотя бы один аккаунт'; return; }
  const refs = Array.from(document.querySelectorAll('.ract-res:checked')).map(c => c.value);
  errEl.textContent = '';
  btn.disabled = true; btn.textContent = 'Запускаю…';
  let r;
  try {
    r = await api('/api/miniapp/resource_activity', {
      method: 'POST',
      body: JSON.stringify({
        name: document.getElementById('ractName').value.trim(),
        profile: document.getElementById('ractProfile').value,
        plan: document.getElementById('ractPlan').value,
        account_ids: ids,
        resource_refs: refs,
      }),
    });
  } catch (e) {
    errEl.textContent = errRu(e, 'Не удалось запустить');
    return;
  } finally {
    btn.disabled = false; btn.textContent = '▶️ Запустить';
  }
  // Сервер берёт только СВОИ аккаунты с живой сессией. Если он взял меньше,
  // чем прислали, говорим это вслух: молчаливая потеря выглядела бы работой.
  const taken = Number(r && r.accounts_taken || 0), sent = Number(r && r.accounts_sent || 0);
  toast(taken && sent > taken
    ? '🫀 Запущено, аккаунтов взято ' + num(taken) + ' из ' + num(sent)
    : '🫀 Оживление запущено');
  closeRactModal();
  RACT_ROWS = []; RACT_TOTAL = 0;
  await loadResourceActivity();
}
