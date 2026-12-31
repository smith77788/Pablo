// Управление каналами до конца: удалить канал в самом Telegram, очистить посты,
// выйти из чужого канала, отвязать от Infragram и быстро завести автопостинг —
// для одного канала (карточка) и для выбранных (режим выбора в списке).
//
// Раньше «🗑 Убрать» только стирало запись в Infragram: канал оставался в
// Telegram со всеми постами, и удалить его совсем было нечем.
//
// Сервер: POST /api/miniapp/channel/{id}/manage, POST /api/miniapp/channels/mass,
// POST /api/miniapp/mass_publish (с повтором), GET /api/miniapp/channels/autoposts.
// Убрать из системы без действий в Telegram — прежние removeChannel/bulkDeleteChannels.
// Удаление и очистку сервер принимает только с набранным словом подтверждения.

const CM_CONFIRM_WORD = 'УДАЛИТЬ';
let _cmIds = [];
let _cmOp = null;

function _cmModal(id, inner) {
  let el = document.getElementById(id);
  if (!el) {
    el = document.createElement('div');
    el.className = 'mbg';
    el.id = id;
    el.addEventListener('click', ev => { if (ev.target === el) closeModal(id); });
    document.body.appendChild(el);
  }
  el.innerHTML = '<div class="modal">' +
    `<div class="modal-x" onclick="closeModal('${id}')" role="button" tabindex="0" aria-label="Закрыть">✕</div>` +
    inner + '</div>';
  return el;
}

function _cmIdsNorm(ids) {
  return [...new Set((ids || []).map(Number).filter(n => Number.isFinite(n) && n !== 0))];
}

function _cmName(id) {
  const c = (typeof CUR_CHANNELS !== 'undefined' ? CUR_CHANNELS : []).find(x => String(x.channel_id) === String(id));
  if (!c) return 'Канал #' + id;
  return c.title || (c.username ? '@' + c.username : 'Канал #' + id);
}

// «канал «Новости»» для одного, «5 каналов» для многих — в заголовках и тостах.
function _cmWhat(ids) {
  if (ids.length === 1) return '«' + _cmName(ids[0]) + '»';
  return num(ids.length) + ' ' + plural(ids.length, 'канал', 'канала', 'каналов');
}

// Список названий, чтобы владелец видел, ЧТО именно уйдёт, а не только число.
function _cmNamesHtml(ids) {
  const shown = ids.slice(0, 6).map(id => '• ' + esc(_cmName(id))).join('<br>');
  const more = ids.length > 6 ? `<br>…и ещё ${num(ids.length - 6)}` : '';
  return `<div style="font-size:var(--fs-md);line-height:1.5;background:var(--bg3);border-radius:var(--radius);padding:8px 10px;margin-bottom:10px;max-height:140px;overflow:auto">${shown}${more}</div>`;
}

function _cmAfterBulk() {
  if (typeof CH_SEL_MODE !== 'undefined' && CH_SEL_MODE) toggleChSelMode();
}

// Запоздалый итог не должен закрыть другую карточку или сбросить новый выбор.
function _cmCaptureView() {
  const sid = STACK[STACK.length - 1], nav = STACK_REV, auth = _editorAuth();
  const card = _chCardSeq, generation = CH_GENERATION;
  let selection = CH_SELECTION_REV;
  const current = () => auth === _editorAuth() && nav === STACK_REV
    && STACK[STACK.length - 1] === sid && document.getElementById(sid)?.classList.contains('show')
    && (sid === 's-chdetail' ? card === _chCardSeq :
      sid === 's-channels' && generation === CH_GENERATION && selection === CH_SELECTION_REV);
  return {
    current,
    clearSelection() {
      if (sid !== 's-channels' || !current()) return;
      _cmAfterBulk();
      selection = CH_SELECTION_REV;
    },
    refresh(leaveCard) {
      return () => {
        if (!current() || document.querySelector('dialog[open], .mbg.show')) return;
        if (leaveCard && sid === 's-chdetail') back();
        if (STACK[STACK.length - 1] === 's-channels') openChannels();
      };
    },
  };
}

async function _cmSubmit(op, ids, extra) {
  const body = Object.assign({op}, extra || {});
  if (ids.length === 1 && typeof STACK !== 'undefined' && STACK[STACK.length - 1] === 's-chdetail') {
    return api('/api/miniapp/channel/' + ids[0] + '/manage', {method: 'POST', body: JSON.stringify(body)});
  }
  body.channel_ids = ids;
  return api('/api/miniapp/channels/mass', {method: 'POST', body: JSON.stringify(body)});
}

// ── Удаление в Telegram и очистка постов (необратимо) ─────────────────────
function openChDestructive(op, ids) {
  ids = _cmIdsNorm(ids);
  if (!ids.length) { toast('Выберите хотя бы один канал'); return; }
  _cmIds = ids; _cmOp = op;
  const isDel = op === 'delete';
  const title = isDel ? '💥 Удалить в Telegram' : '🧹 Очистить посты';
  const warn = isDel
    ? `${ids.length > 1 ? esc(_cmWhat(ids)) + ' будут <b>удалены' : 'Канал ' + esc(_cmWhat(ids)) + ' будет <b>удалён'} в самом Telegram</b> вместе со всеми постами и подписчиками — для всех, навсегда. Восстановить нельзя. Удалить может только аккаунт-создатель канала. Из Infragram канал тоже исчезнет вместе с автопостингом и администратором.`
    : `Посты в ${esc(_cmWhat(ids))} будут <b>удалены для всех подписчиков</b>. Восстановить нельзя. Сам канал и подписчики останутся. Аккаунту нужны права администратора на удаление сообщений.`;
  const clearOpts = isDel ? '' : `
    <div class="field">
      <label style="font-size:var(--fs-md);color:var(--hint)">Что удалить</label>
      <select id="cmClearMode" class="sel" onchange="_cmClearModeChanged()">
        <option value="0">Все посты</option>
        <option value="10">Последние 10</option>
        <option value="50">Последние 50</option>
        <option value="100">Последние 100</option>
        <option value="500">Последние 500</option>
        <option value="custom">Своё число…</option>
      </select>
      <input id="cmClearN" type="number" min="1" max="100000" placeholder="Сколько последних постов" style="display:none;margin-top:6px;width:100%;box-sizing:border-box;padding:10px;border-radius:var(--radius);background:var(--bg3);color:var(--text);border:1px solid var(--border-input);font-size:var(--fs-base)">
    </div>`;
  _cmModal('mo-ch-destructive', `
    <div class="modal-title">${title}</div>
    <div style="font-size:var(--fs-md);line-height:1.5;color:var(--red);margin-bottom:10px">⚠️ ${warn}</div>
    ${_cmNamesHtml(ids)}
    ${clearOpts}
    <div class="field">
      <label style="font-size:var(--fs-md);color:var(--hint)">Для подтверждения введите слово <b>${CM_CONFIRM_WORD}</b></label>
      <input id="cmConfirm" autocomplete="off" oninput="_cmWordInput()" placeholder="Слово подтверждения" style="width:100%;box-sizing:border-box;padding:10px;border-radius:var(--radius);background:var(--bg3);color:var(--text);border:1px solid var(--border-input);font-size:var(--fs-base)">
    </div>
    <div id="cmErr" style="color:var(--red);font-size:var(--fs-md);margin-top:6px;min-height:16px"></div>
    <button class="btn btn-d" id="cmBtn" onclick="submitChDestructive()" style="width:100%;margin-top:8px" disabled>${isDel ? '💥 Удалить навсегда' : '🧹 Удалить посты'}</button>
    <button class="btn btn-s" onclick="closeModal('mo-ch-destructive')" style="width:100%;margin-top:8px">Отмена</button>`);
  showModal('mo-ch-destructive');
}

function _cmClearModeChanged() {
  const sel = document.getElementById('cmClearMode');
  const n = document.getElementById('cmClearN');
  if (sel && n) n.style.display = sel.value === 'custom' ? '' : 'none';
}

function _cmWordInput() {
  const v = (document.getElementById('cmConfirm')?.value || '').trim().toUpperCase();
  const btn = document.getElementById('cmBtn');
  if (btn) btn.disabled = v !== CM_CONFIRM_WORD;
}

async function submitChDestructive() {
  const errEl = document.getElementById('cmErr'); if (errEl) errEl.textContent = '';
  const confirmWord = (document.getElementById('cmConfirm')?.value || '').trim();
  if (confirmWord.toUpperCase() !== CM_CONFIRM_WORD) {
    if (errEl) errEl.textContent = 'Введите слово ' + CM_CONFIRM_WORD; return;
  }
  const extra = {confirm: confirmWord};
  if (_cmOp === 'clear') {
    const mode = document.getElementById('cmClearMode')?.value || '0';
    let n = mode === 'custom' ? parseInt(document.getElementById('cmClearN')?.value || '', 10) : parseInt(mode, 10);
    if (mode === 'custom' && !(n > 0)) { if (errEl) errEl.textContent = 'Укажите, сколько последних постов удалить'; return; }
    extra.clear_limit = n || 0;
  }
  const ids = _cmIds.slice(), op = _cmOp, view = _cmCaptureView();
  const btn = document.getElementById('cmBtn'); if (btn) { btn.disabled = true; btn.textContent = 'Ставлю в очередь…'; }
  try {
    const r = await _cmSubmit(op, ids, extra);
    if (view.current() && document.getElementById('cmBtn') === btn) closeModal('mo-ch-destructive');
    const label = op === 'delete' ? 'Удаление в Telegram' : 'Очистка постов';
    toast(`⏳ ${label}: ${_cmWhat(ids)} — в очереди`);
    view.clearSelection();
    if (r && r.op_id) pollOpResult(r.op_id, label, view.refresh(op === 'delete'));
  } catch (e) {
    if (errEl) errEl.textContent = errRu(e, 'Ошибка');
    if (btn) { btn.disabled = false; btn.textContent = op === 'delete' ? '💥 Удалить навсегда' : '🧹 Удалить посты'; }
  }
}

// ── Выход аккаунта из канала и отвязка ────────────────────────────────────
async function runChLeave(ids) {
  ids = _cmIdsNorm(ids);
  if (!ids.length) { toast('Выберите хотя бы один канал'); return; }
  const view = _cmCaptureView();
  if (!await askConfirm(`Выйти аккаунтом из ${_cmWhat(ids)}?\n\nСам канал в Telegram продолжит жить, но управлять им отсюда будет нельзя — из Infragram он тоже уйдёт. Если аккаунт — создатель, канал останется без владельца в списке; чтобы удалить его совсем, используйте «💥 Удалить в Telegram».`)) return;
  try {
    const r = await _cmSubmit('leave', ids, {});
    toast(`⏳ Выход из ${_cmWhat(ids)} — в очереди`);
    view.clearSelection();
    if (r && r.op_id) pollOpResult(r.op_id, 'Выход из каналов', view.refresh(true));
  } catch (e) { toast('⚠️ ' + (errRu(e, 'Ошибка'))); }
}

// ── Быстрый автопостинг ───────────────────────────────────────────────────
function openChAutopost(ids) {
  ids = _cmIdsNorm(ids);
  if (!ids.length) { toast('Выберите хотя бы один канал'); return; }
  _cmIds = ids;
  _cmModal('mo-ch-autopost', `
    <div class="modal-title">🔁 Автопостинг</div>
    <div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:10px">Пост будет публиковаться в ${esc(_cmWhat(ids))} по расписанию. Spintax {A|B} даёт каждому каналу и каждому кругу свой вариант текста.</div>
    <textarea id="capText" rows="5" oninput="_capOnInput()" placeholder="Текст поста… Spintax: {Привет|Здравствуйте}!" style="width:100%;box-sizing:border-box;padding:10px;border-radius:var(--radius);background:var(--bg3);color:var(--text);border:1px solid var(--border-input);font-size:var(--fs-base);resize:vertical"></textarea>
    <div style="font-size:var(--fs-sm);margin-top:2px;display:flex;justify-content:space-between;align-items:center;gap:8px">
      <a href="#" onclick="_capSpinPreview();return false" style="color:var(--accent)">🎲 Показать вариант</a>
      <span id="capLen" style="color:var(--hint)"></span>
    </div>
    <div id="capSpinPreview" style="display:none;font-size:var(--fs-md);line-height:1.4;background:var(--bg3);border-radius:var(--radius);padding:8px 10px;margin-top:6px;white-space:pre-wrap;word-break:break-word"></div>
    <div class="field">
      <label style="font-size:var(--fs-md);color:var(--hint)">Как часто</label>
      <select id="capEvery" class="sel">
        <option value="60">Каждый час</option>
        <option value="180">Каждые 3 часа</option>
        <option value="360">Каждые 6 часов</option>
        <option value="720">Каждые 12 часов</option>
        <option value="1440" selected>Каждый день</option>
        <option value="4320">Раз в 3 дня</option>
        <option value="10080">Каждую неделю</option>
      </select>
    </div>
    <div class="field">
      <label style="font-size:var(--fs-md);color:var(--hint)">Первая публикация</label>
      <select id="capStart" class="sel">
        <option value="0">Сразу</option>
        <option value="60">Через 1 час</option>
        <option value="180">Через 3 часа</option>
        <option value="720">Через 12 часов</option>
        <option value="1440">Через сутки</option>
      </select>
    </div>
    <div class="field">
      <label style="font-size:var(--fs-md);color:var(--hint)">Сколько раз</label>
      <select id="capCount" class="sel">
        <option value="">Пока не остановлю</option>
        <option value="3">3 публикации</option>
        <option value="7">7 публикаций</option>
        <option value="14">14 публикаций</option>
        <option value="30">30 публикаций</option>
      </select>
    </div>
    <div id="capErr" style="color:var(--red);font-size:var(--fs-md);margin-top:6px;min-height:16px"></div>
    <button class="btn btn-p" id="capBtn" onclick="submitChAutopost()" style="width:100%;margin-top:8px">🔁 Запустить автопостинг</button>
    <button class="btn btn-s" onclick="closeModal('mo-ch-autopost');openChScheduled(_cmIds)" style="width:100%;margin-top:8px">🗓 Или сразу на период — отложенными публикациями</button>
    <div id="capActive" style="margin-top:12px"></div>`);
  showModal('mo-ch-autopost');
  // Ритм и черновик — с прошлого раза: обычно ставят одно и то же расписание,
  // а случайно закрытое окно не должно стирать набранный текст.
  applyFormPrefs('ch_autopost', {every: 'capEvery', start: 'capStart', count: 'capCount'});
  const ta = document.getElementById('capText');
  if (ta && !ta.value) ta.value = loadDraft('ch_autopost');
  _capOnInput();
  loadChAutoposts(ids.length === 1 ? ids[0] : null, 'capActive');
}

// Локальный предпросмотр Spintax: тот же {A|B}, что движок разворачивает на
// отправке. У постов в каналы нет персонализации {name}, поэтому раскрываем
// только скобки вариантов — показываем один случайный вариант.
function _capSpinPreview() {
  const raw = (document.getElementById('capText') || {}).value || '';
  const el = document.getElementById('capSpinPreview');
  if (!el) return;
  if (!raw.trim()) { el.style.display = 'none'; return; }
  let t = raw, guard = 0;
  while (t.indexOf('{') >= 0 && t.indexOf('}') >= 0 && guard++ < 50) {
    t = t.replace(/\{([^{}]+)\}/g, function (m, g) { const p = g.split('|'); return p[Math.floor(Math.random() * p.length)]; });
  }
  el.textContent = '🎲 ' + t;
  el.style.display = 'block';
}

const _CAP_MAX = 4096;
function _capOnInput() {
  const ta = document.getElementById('capText');
  const v = ta ? ta.value : '';
  saveDraft('ch_autopost', v);
  const el = document.getElementById('capLen');
  if (!el) return;
  el.textContent = v.length ? `${v.length} / ${_CAP_MAX}` : '';
  el.style.color = v.length > _CAP_MAX ? 'var(--red)' : 'var(--hint)';
}

function _cmSelLabel(id) {
  const e = document.getElementById(id);
  return e && e.selectedIndex >= 0 ? (e.options[e.selectedIndex].textContent || '').trim() : '';
}

async function submitChAutopost() {
  const errEl = document.getElementById('capErr'); if (errEl) errEl.textContent = '';
  const text = (document.getElementById('capText')?.value || '').trim();
  if (!text) { if (errEl) errEl.textContent = 'Введите текст поста'; return; }
  if (text.length > _CAP_MAX) { if (errEl) errEl.textContent = 'Текст длиннее 4096 символов'; return; }
  const every = parseInt(document.getElementById('capEvery')?.value || '0', 10) || 0;
  const start = parseInt(document.getElementById('capStart')?.value || '0', 10) || 0;
  const count = parseInt(document.getElementById('capCount')?.value || '', 10) || 0;
  const ids = _cmIds.slice();
  // Публикацию подписчики видят сразу — масштаб и ритм называем до нажатия.
  if (!await askConfirm(`Запустить автопостинг в ${_cmWhat(ids)}?\n${_cmSelLabel('capEvery')}, первая публикация: ${_cmSelLabel('capStart').toLowerCase()}, ${count ? count + ' раз' : 'пока не остановите'}.`)) return;
  const payload = {text, channel_ids: ids, repeat_interval_min: every, target: 'all'};
  if (start > 0) payload.scheduled_for = new Date(Date.now() + start * 60000).toISOString();
  if (count > 0) payload.repeat_count = count;
  const btn = document.getElementById('capBtn'); if (btn) { btn.disabled = true; btn.textContent = 'Запускаю…'; }
  try {
    await api('/api/miniapp/mass_publish', {method: 'POST', body: JSON.stringify(payload)});
    toast('🔁 Автопостинг запущен');
    saveFormPrefs('ch_autopost', {every: String(every), start: String(start), count: count ? String(count) : ''});
    clearDraft('ch_autopost');
    closeModal('mo-ch-autopost');
    _cmAfterBulk();
    if (ids.length === 1 && document.getElementById('chdAutoposts')) loadChAutoposts(ids[0], 'chdAutoposts');
  } catch (e) {
    if (errEl) errEl.textContent = errRu(e, 'Ошибка');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔁 Запустить автопостинг'; }
  }
}

// ── Отложенные публикации Telegram ─────────────────────────────────────────
// Владелец задаёт срок и число постов в день, сервер одним входом в аккаунт
// ставит все посты периода в «Отправить позже» — дальше Telegram выпускает их
// сам (POST /api/miniapp/channels/scheduled_fill, список —
// GET /api/miniapp/channels/scheduled_posts).
function _csF(lbl, inner, flex) {
  return `<div class="field"${flex ? ' style="flex:1"' : ''}><label style="font-size:var(--fs-md);color:var(--hint)">${lbl}</label>${inner}</div>`;
}
function openChScheduled(ids) {
  ids = _cmIdsNorm(ids);
  if (!ids.length) { toast('Выберите хотя бы один канал'); return; }
  _cmIds = ids;
  const tz = -Math.round(new Date().getTimezoneOffset() / 60);
  _cmModal('mo-ch-sched', `
    <div class="modal-title">🗓 Отложенные публикации</div>
    <div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:10px">Посты для ${esc(_cmWhat(ids))} встанут в «Отправить позже» Telegram на весь срок. Аккаунт заходит один раз, а выпускает посты сам Telegram. В одном канале может стоять не больше 100 отложенных, поэтому ставим не больше 90.</div>
    <div style="display:flex;gap:8px">${_csF('На сколько дней', '<input id="csDays" type="number" min="1" max="60" value="14" class="inp" oninput="_csTotal()">', 1)}${_csF('Публикаций в день', '<input id="csPerDay" type="number" min="1" max="12" value="2" class="inp" oninput="_csTotal()">', 1)}</div>
    <div style="display:flex;gap:8px">${_csF('Выходят с (час)', '<input id="csFrom" type="number" min="0" max="23" value="9" class="inp">', 1)}${_csF('до (час)', '<input id="csTo" type="number" min="1" max="24" value="21" class="inp">', 1)}</div>
    <input type="hidden" id="csTz" value="${tz}">
    ${_csF('Свои тексты через строку ---, варианты {а|б}. Пусто — посты напишет ИИ по теме.', '<textarea id="csTexts" rows="5" class="inp" style="width:100%;box-sizing:border-box" placeholder="Первый пост&#10;---&#10;Второй пост"></textarea>')}
    ${_csF('Тема и тон для ИИ', '<input id="csTopic" class="inp" placeholder="Например: новости фитнеса, коротко">')}
    <div id="csTotal" style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px"></div>
    <div id="cschErr" style="color:var(--red);font-size:var(--fs-md);margin-top:6px;min-height:16px"></div>
    <button class="btn btn-p" id="csBtn" onclick="submitChScheduled()" style="width:100%;margin-top:8px">🗓 Поставить в отложенные</button>
    <div id="csUpcoming" style="margin-top:12px"></div>
    <div id="csProblems" style="margin-top:4px"></div>`);
  showModal('mo-ch-sched');
  _csTotal();
  loadChScheduled(ids.length === 1 ? ids[0] : null, 'csUpcoming');
  loadChSchedProblems(ids.length === 1 ? ids[0] : null, 7);
}

// Что НЕ встало в отложенные: отказы Telegram и зависшие слоты. Раньше экран
// показывал только будущие посты, и непоставленные были не видны совсем —
// тишина читалась как успех (GET /api/miniapp/channels/scheduled_problems).
function csProbDays(days) { loadChSchedProblems(window._CSP_CH, parseInt(days, 10)); }

async function loadChSchedProblems(chId, days) {
  const box = document.getElementById('csProblems'); if (!box) return;
  window._CSP_CH = chId;
  days = Number.isSafeInteger(days) && days > 0 && days <= 365 ? days : 7;
  box.innerHTML = _spinnerHtml;
  let d;
  try {
    d = await api('/api/miniapp/channels/scheduled_problems?days=' + days
      + (chId ? '&channel_id=' + encodeURIComponent(chId) : ''));
    if (d?.ok !== true || !Array.isArray(d.items) || !Number.isSafeInteger(d.total))
      throw new Error('Непоставленные посты не загрузились');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Непоставленные посты не загрузились'),
      retryCall('loadChSchedProblems', chId, days));
    return;
  }
  window._CSP = {rows: d.items, total: d.total, days: d.days, note: d.note,
                 failed: d.failed, stuck: d.stuck, stuck_after_min: d.stuck_after_min};
  _csProbPaint();
}

async function csProbMore() {
  const st = window._CSP, box = document.getElementById('csProblems');
  if (!st || !box) return;
  const chId = window._CSP_CH;
  const d = await api('/api/miniapp/channels/scheduled_problems?days=' + st.days
    + '&offset=' + st.rows.length + (chId ? '&channel_id=' + encodeURIComponent(chId) : ''))
    .catch(e => { toast('Не дочитал список: ' + errRu(e, 'ошибка')); throw e; });
  if (d?.ok !== true || !Array.isArray(d.items)) { toast('Не дочитал список'); return; }
  st.rows = st.rows.concat(d.items);
  st.total = Number.isSafeInteger(d.total) ? d.total : st.total;
  _csProbPaint();
}

function _csProbPaint() {
  const st = window._CSP, box = document.getElementById('csProblems');
  if (!st || !box) return;
  const head = '<div class="sec">⚠️ Что не встало в отложенные</div>'
    + UI.segmented([{value: '7', label: '7 дней'}, {value: '30', label: '30 дней'},
                    {value: '90', label: '90 дней'}], String(st.days || 7), 'csProbDays');
  if (!st.total) {
    box.innerHTML = head + '<div class="lst-more-note">За ' + num(st.days)
      + ' дн. непоставленных постов нет. Это не «всё вышло»: вышедшие посты Telegram '
      + 'выпускает сам, здесь только отказы и зависшие слоты.</div>';
    return;
  }
  const h = head
    + '<div style="padding:2px 14px 6px;font-size:var(--fs-sm);color:var(--hint)">Отказов: '
    + num(st.failed) + ' · зависших слотов: ' + num(st.stuck) + ' (дольше '
    + num(st.stuck_after_min) + ' мин. без отправки)</div>'
    + '<div class="lst">' + st.rows.map(r => `<div class="li">
      <div class="ava ava-red">${r.status === 'failed' ? '✖' : '⏳'}</div>
      <div class="li-body"><div class="li-name">${esc((r.text || 'Пост').slice(0, 60))}</div>
      <div class="li-sub">${esc(r.title || '')} · ${esc(_cmWhen(r.slot_at))}</div>
      <div class="li-sub">${esc(r.words || '')}</div></div></div>`).join('') + '</div>'
    + UI.more({shown: st.rows.length, total: st.total, fn: 'csProbMore'})
    + '<div class="lst-more-note">' + esc(st.note || '') + '</div>';
  box.innerHTML = h;
}

function _csNum(id, d) { const v = parseInt((document.getElementById(id) || {}).value || '', 10); return Number.isFinite(v) ? v : d; }

function _csTotal() {
  const el = document.getElementById('csTotal'); if (!el) return;
  const per = _csNum('csDays', 0) * _csNum('csPerDay', 0);
  const n = Math.min(per, 90);
  el.textContent = per > 0
    ? `В каждый канал: ${num(n)} ${plural(n, 'пост', 'поста', 'постов')}` + (per > 90 ? ` (из ${num(per)}: больше не позволит Telegram)` : '')
    : '';
}

async function submitChScheduled() {
  const errEl = document.getElementById('cschErr'); if (errEl) errEl.textContent = '';
  const texts = ((document.getElementById('csTexts') || {}).value || '').split(/\n-{3,}\n/).map(x => x.trim()).filter(Boolean);
  const payload = {
    channel_ids: _cmIds.slice(), days: _csNum('csDays', 0), per_day: _csNum('csPerDay', 0),
    window: [_csNum('csFrom', 9), _csNum('csTo', 21)], tz_offset: _csNum('csTz', 3),
    texts, topic: ((document.getElementById('csTopic') || {}).value || '').trim(),
  };
  const per = Math.min(payload.days * payload.per_day, 90);
  if (!await askConfirm(`Поставить ${num(per)} ${plural(per, 'пост', 'поста', 'постов')} в отложенные в ${_cmWhat(payload.channel_ids)}?\nПосты выйдут сами, с ${payload.window[0]}:00 до ${payload.window[1]}:00. Снять ещё не вышедшие можно здесь же.`)) return;
  const btn = document.getElementById('csBtn'); if (btn) { btn.disabled = true; btn.textContent = 'Ставлю…'; }
  try {
    const r = await api('/api/miniapp/channels/scheduled_fill', {method: 'POST', body: JSON.stringify(payload)});
    toast('🗓 Операция поставлена' + (r && r.note ? '. ' + r.note : ''));
    closeModal('mo-ch-sched');
    _cmAfterBulk();
  } catch (e) {
    if (errEl) errEl.textContent = errRu(e, 'Ошибка');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🗓 Поставить в отложенные'; }
  }
}

function _chSchedCurrent(box, scope, id) {
  return box && scope === _editorAuth() && document.getElementById(id) === box && box.closest('.mbg')?.classList.contains('show');
}

async function loadChScheduled(chId, boxId) {
  const box = document.getElementById(boxId); if (!box) return;
  const selected = box._chScheduledIds || (box._chScheduledIds = _cmIds.slice());
  const scope = box._chScheduledScope || (box._chScheduledScope = _editorAuth());
  const read = box._chScheduledRead = {};
  const current = () => _chSchedCurrent(box, scope, boxId) && box._chScheduledRead === read;
  if (!current()) return;
  box._chScheduledClearIds = [];
  let d;
  try {
    if (chId != null && (!Number.isSafeInteger(chId) || !chId || !selected.includes(chId)))
      throw new Error('Отложенные публикации не загрузились');
    d = await api('/api/miniapp/channels/scheduled_posts?limit=200' + (chId ? '&channel_id=' + encodeURIComponent(chId) : ''), {editorScope: scope, editorActive: current});
    // Страница согласована с итогом, каждая строка подтверждает точный канал.
    if (d?.ok !== true || !Array.isArray(d.items) || !Number.isSafeInteger(d.total) ||
        d.total < 0 || d.items.length !== Math.min(d.total, 200) ||
        d.items.some(r => !Number.isSafeInteger(r?.id) || r.id <= 0 ||
          !Number.isSafeInteger(r.channel_id) || !r.channel_id || (chId != null && r.channel_id !== chId) ||
          typeof r.text !== 'string' || typeof r.title !== 'string' ||
          typeof r.slot_at !== 'string' || !Number.isFinite(Date.parse(r.slot_at))) ||
        new Set(d.items.map(r => r.id)).size !== d.items.length)
      throw new Error('Отложенные публикации не загрузились');
  } catch (e) {
    if (!current()) return;
    box.innerHTML = errHtml(errRu(e, 'Отложенные публикации не загрузились'),
                            retryCall('loadChScheduled', chId, boxId));
    return;
  }
  if (!current()) return;
  const rows = d.items, total = d.total;
  const head = `<div class="sec" style="margin-top:8px">Стоит в отложенных${chId == null ? ' · все каналы' : ''}${total ? ' · ' + num(total) : ''}</div>`;
  if (!rows.length) { box.innerHTML = head + '<div class="lst" style="padding:12px 14px;font-size:var(--fs-md);color:var(--hint)">Пока ничего не стоит.</div>'; return; }
  const chs = box._chScheduledClearIds = [...new Set(rows.map(r => r.channel_id))].filter(id => selected.includes(id));
  box.innerHTML = head + '<div class="lst">' + rows.slice(0, 30).map(r => `<div class="li">
      <div class="ava ava-purple">🗓</div>
      <div class="li-body"><div class="li-name">${esc((r.text || 'Пост').slice(0, 60))}</div>
      <div class="li-sub">${esc(_cmWhen(r.slot_at))}${chId ? '' : ' · ' + esc(r.title || '')}</div></div></div>`).join('') + '</div>'
    + (total > 30 ? `<div style="padding:2px 14px 6px;font-size:var(--fs-xs);color:var(--hint)">Показаны ближайшие 30 из ${num(total)}</div>` : '')
    + (chs.length ? `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="clearChScheduled([${chs.join(',')}])">✖ Снять ещё не вышедшие${chId == null ? ' в выбранных из списка' : ''}</button>` : '');
}

async function clearChScheduled(ids) {
  const box = document.getElementById('csUpcoming'), scope = box?._chScheduledScope, receipt = box?._chScheduledClearIds;
  const current = () => scope && _chSchedCurrent(box, scope, 'csUpcoming') && box._chScheduledClearIds === receipt;
  if (!current()) return;
  ids = _cmIdsNorm(ids);
  if (!ids.length || ids.some(id => !receipt?.includes(id))) return;
  if (!await askConfirm(`Снять все ещё не вышедшие отложенные посты в ${_cmWhat(ids)}? Уже вышедшие останутся.`) || !current()) return;
  try {
    await api('/api/miniapp/channels/scheduled_fill', {method: 'POST', body: JSON.stringify({action: 'clear', channel_ids: ids}), editorScope: scope, editorActive: current, noAuthReplay: true});
    if (!current()) return;
    toast('✖ Снятие поставлено в работу');
    closeModal('mo-ch-sched');
  } catch (e) { if (current()) toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

function _cmEvery(min) {
  const m = Number(min) || 0;
  if (m % 10080 === 0) return m === 10080 ? 'каждую неделю' : `раз в ${m / 10080} нед.`;
  if (m % 1440 === 0) return m === 1440 ? 'каждый день' : `раз в ${m / 1440} дн.`;
  if (m % 60 === 0) return m === 60 ? 'каждый час' : `каждые ${m / 60} ч`;
  return `каждые ${m} мин`;
}

function _cmWhen(iso) {
  if (!iso) return 'скоро';
  try {
    return dt(iso, {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'});
  } catch (_) { return 'скоро'; }
}

// Действующие цепочки автопостинга: видно, что публикуется и когда следующий
// круг, и любую можно остановить. chId=null — все цепочки владельца.
const _chAutopostCards = new WeakMap();
// Накопленные страницы по боксу: ручка отдаёт страницу, а не весь список, и
// потолок у неё 500 — то есть «попросить побольше» упирается в стену, за
// которой цепочки владельцу не видно вовсе. Долистываем смещением.
//
// `more` — ЧЕТВЁРТЫЙ довод, а не третий: третий занят `origin` (снимок скоупа
// редактора, по которому проверяется, что экран всё ещё тот же). Две ветки
// заняли один и тот же слот, и сложить их в один довод нельзя: один про
// право читать, другой про то, какую страницу читать.
var _CM_AP_ROWS = {};
async function loadChAutoposts(chId, boxId, origin, more) {
  const box = document.getElementById(boxId);
  if (!box) return;
  let card;
  if (boxId === 'chdAutoposts') {
    if (origin) {
      if (!origin.active()) return;
      _chAutopostCards.set(box, {id: String(chId), ...origin});
    }
    card = _chAutopostCards.get(box);
    if (!card || card.id !== String(chId)) return;
  }
  const current = () => !card || (box.isConnected && card.matches());
  if (!current() || (card && !card.active())) return;
  if (!more) _CM_AP_ROWS[boxId] = [];
  const got = _CM_AP_ROWS[boxId] || (_CM_AP_ROWS[boxId] = []);
  let d;
  try {
    d = await api('/api/miniapp/channels/autoposts?limit=100&offset=' + got.length
                  + (chId ? '&channel_id=' + encodeURIComponent(chId) : ''),
      card ? {editorScope: card.session, editorActive: current} : undefined);
  } catch (e) {
    if (!current()) return;
    // Пустое место читалось как «автопостинг не настроен» — а это ровно та
    // мысль, из-за которой владелец настроил бы цепочку второй раз.
    box.innerHTML = errHtml(errRu(e, 'Автопостинг канала не загрузился'),
                            card ? 'return false' : retryCall('loadChAutoposts', chId ? Number(chId) : null, boxId));
    if (card) box.querySelector('.err-retry').onclick = () => {
      if (current() && card.active()) loadChAutoposts(card.id, boxId);
    };
    return;
  }
  if (!current()) return;
  _CM_AP_ROWS[boxId] = got.concat(d.autoposts || []);
  const rows = _CM_AP_ROWS[boxId];
  const total = (d && d.total != null) ? Number(d.total) : rows.length;
  const head = `<div class="sec" style="margin-top:8px">Автопостинг${chId ? ' канала' : ''}${total ? ' · ' + num(total) : ''}</div>`
    + (total > rows.length
        ? `<div style="padding:2px 14px 6px;font-size:var(--fs-xs);color:var(--hint)">Показано ${num(rows.length)} из ${num(total)} — остальные цепочки видно в «Операциях»</div>`
        : '');
  if (!rows.length) {
    box.innerHTML = head + `<div class="lst" style="padding:12px 14px;font-size:var(--fs-md);color:var(--hint)">Не настроен. ${boxId === 'chdAutoposts' ? `<a href="#" onclick="openChAutopost([${Number(chId)}]);return false" style="color:var(--accent)">Настроить за минуту →</a>` : ''}</div>`;
    return;
  }
  box.innerHTML = head + '<div class="lst">' + rows.map(r => {
    const left = r.repeat_count != null && r.repeat_count !== '' ? ` · осталось ${esc(String(r.repeat_count))}` : '';
    const chs = Number(r.channels || 1);
    const st = r.status === 'paused' ? ' · ⏸ на паузе' : r.status === 'running' ? ' · публикуется' : '';
    // Пауза, «опубликовать сейчас» и переход к журналу: раньше у автопостинга
    // была одна кнопка — «Стоп», то есть пропустить праздники или выложить
    // пост вне очереди можно было только удалив его и настроив заново.
    const id = Number(r.id), ch = chId ? Number(chId) : 'null';
    const sb = 'flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm);min-width:0';
    const pauseBtn = r.status === 'paused'
      ? `<button class="btn btn-p" style="${sb}" title="Возобновить" onclick="event.stopPropagation();chAutopostAct(${id}, 'resume', ${ch}, '${boxId}')">▶</button>`
      : r.status === 'pending'
        ? `<button class="btn btn-s" style="${sb}" title="Пауза — расписание сохранится" onclick="event.stopPropagation();chAutopostAct(${id}, 'pause', ${ch}, '${boxId}')">⏸</button>`
        : '';
    const nowBtn = r.status === 'pending'
      ? `<button class="btn btn-s" style="${sb}" title="Опубликовать сейчас, не дожидаясь срока" onclick="event.stopPropagation();chAutopostAct(${id}, 'run_now', ${ch}, '${boxId}')">⚡</button>`
      : '';
    return `<div class="li tap" onclick="openOpDetail(${id})" role="button" tabindex="0">
      <div class="ava ava-purple">🔁</div>
      <div class="li-body">
        <div class="li-name">${esc((r.text || r.label || 'Пост').slice(0, 60))}</div>
        <div class="li-sub">${_cmEvery(r.repeat_interval_min)} · след.: ${esc(_cmWhen(r.scheduled_for))}${chs > 1 ? ' · каналов: ' + num(chs) : ''}${left}${st}</div>
      </div>
      <div style="display:flex;gap:6px;flex:0 0 auto">${nowBtn}${pauseBtn}
      <button class="btn btn-s" style="${sb}" title="Остановить совсем" onclick="event.stopPropagation();stopChAutopost(${id}, ${ch}, '${boxId}')">⏹</button></div>
    </div>`;
  }).join('') + '</div>'
    + moreBtn(rows.length, total,
              'loadChAutoposts(' + (chId ? Number(chId) : 'null') + ', '
              + "'" + escJs(String(boxId)) + "', null, true)");
}

const _CH_AP_ACT = {
  pause:   {ask: 'Поставить автопостинг на паузу? Расписание сохранится, возобновить можно одной кнопкой.', ok: '⏸ На паузе'},
  resume:  {ask: '', ok: '▶ Возобновлено'},
  run_now: {ask: 'Опубликовать этот пост сейчас, не дожидаясь срока? Публикацию в канале не отменить.', ok: '⚡ Пост поставлен в работу'},
};
async function chAutopostAct(opId, act, chId, boxId) {
  const a = _CH_AP_ACT[act]; if (!a) return;
  if (a.ask && !await askConfirm(a.ask)) return;
  try {
    await api('/api/miniapp/operation/' + Number(opId) + '/' + act, {method: 'POST', body: '{}'});
    toast(a.ok);
  } catch (e) { toast('⚠️ ' + (errRu(e, 'Ошибка'))); }
  loadChAutoposts(chId, boxId);
}

async function stopChAutopost(opId, chId, boxId) {
  if (!await askConfirm('Остановить этот автопостинг? Уже опубликованные посты останутся.')) return;
  try {
    await api('/api/miniapp/operation/' + opId + '/cancel', {method: 'POST', body: '{}'});
    toast('⏹ Автопостинг остановлен');
  } catch (e) { toast('⚠️ ' + (errRu(e, 'Ошибка'))); }
  loadChAutoposts(chId, boxId);
}

// Description proposal from the signed-in user's Infragram inventory.
// This dialog never applies or verifies a Telegram change.
function openChannelDescriptionPlan() {
  const dialogId = 'channelDescriptionPlanDialog';
  if (document.getElementById(dialogId)?.open) return;
  const dialog = document.createElement('dialog');
  dialog.id = dialogId;
  dialog.className = 'resource-actions';
  dialog.setAttribute('aria-labelledby', 'channelDescriptionPlanTitle');
  dialog.innerHTML = `
    <style>
      #${dialogId} {width:min(720px,calc(100% - 24px));overflow-wrap:anywhere}
      #${dialogId} form {display:grid;gap:12px}
      #${dialogId} [hidden] {display:none!important}
      #${dialogId} fieldset {margin:0;min-width:0;padding:8px;border:1px solid var(--border);border-radius:var(--radius)}
      #${dialogId} p {margin:6px 0}
      #${dialogId} .channel-plan-list {list-style:none;padding:0;margin:0;max-height:16rem;overflow:auto;overscroll-behavior:contain}
      #${dialogId} .channel-plan-list label {display:flex;gap:8px;align-items:center;min-height:44px;cursor:pointer}
      #${dialogId} select {max-width:100%}
      #${dialogId} textarea {resize:vertical;margin:4px 0 0;white-space:pre-wrap}
      #${dialogId} dl,#${dialogId} dd {margin:4px 0;white-space:pre-wrap}
      #${dialogId} article {border-top:1px solid var(--border);padding:8px 0}
      #${dialogId} .channel-plan-pager {display:flex;gap:8px;flex-wrap:wrap}
      #${dialogId} :focus-visible {outline:2px solid var(--accent);outline-offset:2px}
    </style>
    <div class="resource-actions-head">
      <h2 id="channelDescriptionPlanTitle">План изменений описаний каналов</h2>
      <button type="button" class="btn btn-s" data-plan="close">Закрыть</button>
    </div>
    <p>Это предпросмотр записей Infragram. Telegram не проверяется, ничего в нём не меняется.</p>
    <form>
      <fieldset>
        <legend>Каналы из вашего реестра</legend>
        <label>Поиск по названию, @username или ID
          <input data-plan="query" class="resource-actions-search" type="search" maxlength="120" autocomplete="off" autofocus>
        </label>
        <p data-plan="source-status" role="status" tabindex="-1"></p>
        <button type="button" class="btn btn-s" data-plan="source-retry" hidden>Повторить загрузку реестра</button>
        <ul data-plan="list" class="channel-plan-list"></ul>
        <div class="channel-plan-pager">
          <button type="button" class="btn btn-s" data-plan="prev" hidden>Предыдущие каналы</button>
          <button type="button" class="btn btn-s" data-plan="next" hidden>Следующие каналы</button>
        </div>
        <details>
          <summary data-plan="selected-count">Выбрано 0 из 50</summary>
          <ul data-plan="selected" class="channel-plan-list"></ul>
        </details>
      </fieldset>
      <label>Новое описание
        <textarea data-plan="desired" class="resource-actions-search" rows="4" aria-describedby="channelPlanLength"></textarea>
      </label>
      <p id="channelPlanLength">До 255 символов. Пустое поле означает пустое описание.</p>
      <button type="submit" class="btn btn-p" data-plan="submit" disabled>Показать план</button>
      <p data-plan="status" role="status" tabindex="-1"></p>
      <section data-plan="result" aria-label="Результат предпросмотра"></section>
    </form>`;

  const find = key => dialog.querySelector(`[data-plan="${key}"]`);
  const chosen = new Map();
  const query = find('query'), list = find('list'), selection = find('selected');
  const desired = find('desired'), submit = find('submit'), result = find('result'), status = find('status');
  const sourceStatus = find('source-status'), sourceRetry = find('source-retry');
  const next = find('next'), prev = find('prev');
  const idPattern = /^-?[1-9][0-9]{0,18}$/;
  const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const reasons = new Map([
    ['not_in_owned_inventory','Канал не найден в вашем реестре'],
    ['not_a_channel','Запись не является каналом'],
    ['channel_type_unknown','Тип записи не подтверждён'],
    ['account_not_linked','Нет привязанного аккаунта'],
    ['account_state_unknown','Состояние аккаунта неизвестно'],
    ['account_inactive','Привязанный аккаунт неактивен'],
    ['recorded_owner_on_active_account','В реестре указан владелец с активным аккаунтом'],
    ['recorded_owner_unconfirmed','Роль владельца не подтверждена записью реестра'],
  ]);
  const states = new Map([['candidate','Подходит по данным реестра'],['manual_check','Нужна ручная проверка'],['unavailable','Недоступен для плана']]);
  const comparisons = new Map([['same','Совпадает со снимком'],['different','Отличается от снимка'],['unknown','Сравнение недоступно']]);
  let browseSequence = 0, planSequence = 0, timer, offset = 0, pageLength = 0, busy = false;
  let rows = new Map();
  function syncSubmit() {
    submit.disabled = busy || chosen.size === 0 || [...desired.value].length > 255;
  }
  function invalidatePlan() {
    ++planSequence;
    busy = false;
    result.textContent = '';
    status.textContent = [...desired.value].length > 255 ? 'Описание длиннее 255 символов.' : '';
    syncSubmit();
  }
  function syncSelection() {
    find('selected-count').textContent = `Выбрано ${chosen.size} из 50`;
    selection.innerHTML = chosen.size ? [...chosen].map(([id, title]) =>
      `<li><label class="chk-row tap-label"><input type="checkbox" checked value="${id}"><span>${esc(title)} · ${id}</span></label></li>`).join('')
      : '<li>Ничего не выбрано.</li>';
    for (const input of list.querySelectorAll('input')) {
      input.checked = chosen.has(input.value);
      input.disabled = !input.checked && chosen.size >= 50;
    }
  }
  function restoreFocusAfterMove(el) {
    if (dialog.open && (document.activeElement === el || document.activeElement === document.body || document.activeElement === dialog)) {
      sourceStatus.focus();
    }
  }
  async function browse(newOffset, source = null) {
    clearTimeout(timer);
    const seq = ++browseSequence;
    offset = newOffset;
    list.replaceChildren();
    rows = new Map();
    prev.hidden = next.hidden = sourceRetry.hidden = true;
    sourceStatus.textContent = 'Загружаем ваш реестр…';
    try {
      const url = '/api/miniapp/fleet/registry?' + new URLSearchParams({
        kind:'channel', role:'all', attention:'0', q:query.value.trim(), offset:String(offset),
      });
      const data = await api(url);
      if (seq !== browseSequence || !dialog.open) return;
      if (!Array.isArray(data?.items) || data.offset !== offset) throw new Error('bad registry response');
      for (const item of data.items) {
        if (item.kind !== 'channel' || typeof item.id !== 'string' || !idPattern.test(item.id)) continue;
        rows.set(item.id, String(item.title || item.username || 'Канал без названия'));
      }
      pageLength = data.items.length;
      list.innerHTML = [...rows].map(([id,title]) =>
        `<li><label class="chk-row tap-label"><input type="checkbox" value="${id}"><span>${esc(title)} · ${id}</span></label></li>`).join('');
      syncSelection();
      sourceStatus.textContent = rows.size ? `На странице: ${rows.size}. Выбор сохраняется при поиске.` : 'Каналы по этому запросу не найдены.';
      prev.hidden = offset === 0;
      next.hidden = !(data.has_more && pageLength);
    } catch {
      if (seq !== browseSequence || !dialog.open) return;
      sourceStatus.textContent = 'Не удалось загрузить ваш реестр.';
      sourceRetry.hidden = false;
    }
    if (source) restoreFocusAfterMove(source);
  }

  function showCanaryProbe(area, planId, seq) {
    const panel = document.createElement('section');
    panel.setAttribute('aria-label', 'Проверка пробного канала');
    panel.innerHTML = `
      <h3>Проверка пробного канала в Telegram</h3>
      <p>Только чтение: проверяем права выбранного бота и сравниваем доступное описание с целью. Ничего не меняем.</p>
      <label>Проверяющий бот из реестра
        <select class="sel" data-probe="picker" disabled><option value="">Выбрать бота</option></select>
      </label>
      <button type="button" class="btn btn-s" data-probe="bots">Загрузить список ботов</button>
      <p data-probe="list-status" role="status"></p>
      <label>ID бота (можно ввести вручную)
        <input type="text" maxlength="19" inputmode="numeric" class="resource-actions-search" data-probe="id" autocomplete="off">
      </label>
      <button type="button" class="btn btn-s" data-probe="submit" disabled>Проверить в Telegram (только чтение)</button>
      <p data-probe="status" role="status"></p>`;
    area.after(panel);
    const control = key => panel.querySelector(`[data-probe="${key}"]`);
    const picker = control('picker'), input = control('id'), button = control('submit');
    const listButton = control('bots'), listStatus = control('list-status'), status = control('status');
    const active = () => dialog.open && seq === planSequence && panel.isConnected;
    const botId = () => input.value.trim();
    const validId = () => /^[1-9][0-9]{0,18}$/.test(botId());
    let revision = 0, checking = false, waitUntil = 0, cooldownMessage = '';
    const sync = () => { button.disabled = !validId() || checking || Date.now() < waitUntil; };
    const reset = () => {
      ++revision;
      status.textContent = Date.now() < waitUntil ? cooldownMessage + ' Подождите перед новой проверкой.' : '';
      sync();
    };
    picker.addEventListener('change', () => { input.value = picker.value; reset(); });
    input.addEventListener('input', () => {
      if (picker.value !== botId()) picker.value = '';
      reset();
    });
    input.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });
    listButton.addEventListener('click', async () => {
      listButton.disabled = true;
      listStatus.textContent = 'Загружаем ботов из вашего реестра…';
      try {
        const data = await api('/api/miniapp/fleet/registry?kind=bot&q=&attention=0&offset=0&role=all');
        if (!active()) return;
        if (!Array.isArray(data?.items)) throw new Error('bad bot list');
        picker.options.length = 1;
        for (const row of data.items) {
          if (row.kind !== 'bot' || typeof row.id !== 'string' || !/^[1-9][0-9]{0,18}$/.test(row.id)) continue;
          picker.append(new Option(`${row.title || row.username || 'Бот'} · ${row.id}`, row.id));
        }
        picker.value = botId();
        if (picker.selectedIndex < 0) picker.selectedIndex = 0;
        picker.disabled = picker.length === 1;
        listStatus.textContent = picker.disabled ? 'Боты в реестре не найдены. Можно ввести ID вручную.'
          : data.has_more ? 'Показана первая страница. Если нужного бота нет, введите его ID вручную.'
          : 'Выберите бота или введите ID вручную.';
      } catch {
        if (active()) listStatus.textContent = 'Не удалось загрузить список. Повторите вручную или введите ID.';
      } finally {
        if (active()) listButton.disabled = false;
      }
    });
    button.addEventListener('click', async () => {
      if (!active() || button.disabled || checking || !validId()) return;
      const current = ++revision;
      checking = true;
      sync();
      status.textContent = 'Проверяем в Telegram без изменений…';
      try {
        const data = await api('/api/miniapp/channels/description_plan/' + planId + '/probe',
          {method:'POST', body:JSON.stringify({bot_id:botId()})});
        if (!active() || current !== revision) return;
        const states = new Map([
          ['verified','Права на редактирование подтверждены этой проверкой.'],
          ['denied','У выбранного бота нет подтверждённых прав на редактирование.'],
          ['unknown','Не удалось определить права выбранного бота.'],
          ['rate_limited','Telegram ограничил частоту проверок.'],
        ]);
        const comparison = new Map([
          ['same','Прочитанное описание совпадает с целью.'],
          ['different','Прочитанное описание отличается от цели.'],
          [null,'Сравнение описаний недоступно.'],
        ]);
        const date = data?.checked_at == null ? null : new Date(data.checked_at);
        const seconds = data?.retry_after;
        const recognized = data?.status === 'verified'
          ? data.reason === 'right_confirmed' && date !== null && typeof data.checked_at === 'string' &&
            Number.isFinite(date.getTime()) && data.comparison !== null && seconds === null
          : date === null && data?.checked_at === null && data.comparison === null && (
            (data.status === 'denied' && data.reason === 'right_not_confirmed' && seconds === null) ||
            (data.status === 'unknown' && ['scope_changed','probe_unavailable'].includes(data.reason) && seconds === null) ||
            (data.status === 'rate_limited' && ['local_cooldown','telegram_cooldown'].includes(data.reason) &&
              Number.isSafeInteger(seconds) && seconds > 0 && seconds <= 2147483647));
        if (data?.telegram_changed !== false || !states.has(data.status) || !comparison.has(data.comparison) ||
            !recognized) throw new Error('bad probe response');
        let wait = '';
        if (data.status === 'rate_limited' && seconds) {
          cooldownMessage = data.reason === 'local_cooldown'
            ? 'Infragram ограничил частоту проверок.' : 'Telegram ограничил частоту проверок.';
          states.set(data.status, cooldownMessage);
          waitUntil = Date.now() + seconds * 1000;
          wait = ` Следующую проверку можно запустить вручную через ${seconds} сек.`;
          const unlock = () => {
            if (!active()) return;
            const left = waitUntil - Date.now();
            if (left > 0) setTimeout(unlock, Math.min(left, 2147483647));
            else sync();
          };
          unlock();
        }
        const when = date ? ' Проверено: ' + date.toLocaleString('ru-RU') + '.' : '';
        status.textContent = states.get(data.status) + ' ' + comparison.get(data.comparison) + when + wait +
          ' Telegram не изменён.';
      } catch (error) {
        if (!active() || current !== revision) return;
        status.textContent = error?.status === 429 ? 'Слишком частые запросы. Повторите вручную позже.'
          : [404,409,410].includes(error?.status) ? 'Проверка недоступна: план или сохранённая цель устарели.'
          : 'Не удалось подтвердить результат проверки. Повторите вручную позже.';
      } finally {
        if (active()) { checking = false; sync(); }
      }
    });
  }

  function showSaveControls(planId, canary, remaining, seq) {
    if (typeof planId !== 'string' || !uuidPattern.test(planId) || !canary) return;
    const area = document.createElement('section');
    area.setAttribute('aria-label', 'Сохранение цели в Infragram');
    area.innerHTML = `
      <h3>Сохранить цель отдельно от Telegram</h3>
      <p data-plan-save="scope"></p>
      <label class="chk-row tap-label"><input type="checkbox" data-plan-save="confirm"> Подтверждаю сохранение только в Infragram</label>
      <button type="button" class="btn btn-s" data-plan-save="button" disabled>Сохранить цель в Infragram (не менять Telegram)</button>
      <p data-plan-save="receipt" role="status" tabindex="-1"></p>`;
    result.append(area);
    const scope = area.querySelector('[data-plan-save=scope]');
    const confirm = area.querySelector('[data-plan-save=confirm]');
    const button = area.querySelector('[data-plan-save=button]');
    const receipt = area.querySelector('[data-plan-save=receipt]');
    const receipts = [];
    let stage = 'canary', saving = false;
    function render() {
      scope.textContent = stage === 'canary' ? 'Сначала один канал: ' + (canary.title || canary.id)
        : stage === 'remaining' ? `Далее оставшаяся группа: ${remaining}.` : '';
      confirm.parentElement.hidden = button.hidden = !stage;
      button.disabled = saving || !confirm.checked || !stage;
    }
    confirm.addEventListener('change', render);
    button.addEventListener('click', async () => {
      if (!stage || saving || !confirm.checked || seq !== planSequence) return;
      const current = stage;
      saving = true;
      busy = true;
      syncSubmit();
      desired.disabled = dialog.querySelector('fieldset').disabled = true;
      confirm.checked = false;
      confirm.disabled = true;
      // Keep confirmed receipts visible even if a later stage fails.
      const report = message => { receipt.textContent = [...receipts, message].filter(Boolean).join(' '); };
      report('Сохраняем цель…');
      render();
      try {
        const r = await api('/api/miniapp/channels/description_plan/' + planId + '/save',
          {method:'POST', body:JSON.stringify({stage:current})});
        if (!dialog.open || seq !== planSequence) return;
        const expected = current === 'canary' ? 1 : remaining;
        if (r?.stage !== current || r.saved !== expected || r.telegram_changed !== false || typeof r.replayed !== 'boolean') {
          throw new Error('bad save receipt');
        }
        const label = current === 'canary' ? 'Пробный канал' : 'Оставшаяся группа';
        receipts.push(`${label}: сохранено ${r.saved}${r.replayed ? ' (по существующей квитанции)' : ''}. Telegram не изменён.`);
        if (current === 'canary') showCanaryProbe(area, planId, seq);
        stage = current === 'canary' && remaining ? 'remaining' : null;
        report('');
      } catch (error) {
        if (!dialog.open || seq !== planSequence) return;
        if ([404,409,410].includes(error?.status)) {
          stage = null;
          report('План истёк, недоступен или данные изменились. Постройте новый план.');
        } else {
          report('Не удалось подтвердить сохранение. Повторите этот шаг; подтверждённая запись не дублируется.');
        }
      } finally {
        if (dialog.open && seq === planSequence) {
          saving = busy = false;
          desired.disabled = dialog.querySelector('fieldset').disabled = false;
          confirm.disabled = false;
          syncSubmit();
          render();
          if (document.activeElement === button || document.activeElement === document.body || document.activeElement === dialog) receipt.focus();
        }
      }
    });
    render();
  }

  find('close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    clearTimeout(timer);
    ++browseSequence;
    ++planSequence;
    dialog.remove();
  }, {once:true});
  query.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); browse(0); } });
  query.addEventListener('input', () => {
    clearTimeout(timer);
    ++browseSequence;
    list.replaceChildren();
    prev.hidden = next.hidden = sourceRetry.hidden = true;
    sourceStatus.textContent = 'Обновляем поиск…';
    timer = setTimeout(() => browse(0), 220);
  });
  prev.addEventListener('click', () => browse(Math.max(0, offset - 50), prev));
  next.addEventListener('click', () => browse(offset + pageLength, next));
  sourceRetry.addEventListener('click', () => browse(offset, sourceRetry));
  list.addEventListener('change', e => {
    const input = e.target;
    if (!input.matches('input[type="checkbox"]') || !rows.has(input.value)) return;
    if (input.checked && chosen.size < 50) chosen.set(input.value, rows.get(input.value));
    else if (!input.checked) chosen.delete(input.value);
    syncSelection();
    invalidatePlan();
  });
  selection.addEventListener('change', e => {
    if (!e.target.matches('input[type="checkbox"]')) return;
    if (!e.target.checked) chosen.delete(e.target.value);
    syncSelection();
    find('selected-count').focus({preventScroll:true});
    invalidatePlan();
  });
  desired.addEventListener('input', invalidatePlan);
  dialog.querySelector('form').addEventListener('submit', async e => {
    e.preventDefault();
    if (submit.disabled) return;
    const seq = ++planSequence;
    const ids = [...chosen.keys()], value = desired.value;
    busy = true;
    result.textContent = '';
    status.textContent = 'Собираем предпросмотр…';
    syncSubmit();
    try {
      const data = await api('/api/miniapp/channels/description_plan',
        {method:'POST', body:JSON.stringify({channel_ids:ids, value})});
      if (!dialog.open || seq !== planSequence) return;
      if (data?.mode !== 'preview' || data.applied !== false || data.telegram_verified !== false ||
          data.desired !== value || !Array.isArray(data.items) || data.items.length !== ids.length ||
          !ids.every(id => data.items.some(item => item?.id === id))) {
        throw new Error('bad preview response');
      }
      const canary = data.items.find(item => item.id === data.canary_id && item.status === 'candidate');
      const totals = data.totals || {};
      const count = key => Number.isSafeInteger(totals[key]) ? totals[key] : 0;
      status.textContent = 'Предпросмотр готов. Изменения не применены.';
      result.innerHTML = `<h3 tabindex="-1">План: ${esc(ids.length)} каналов</h3>
        <p>По реестру подходят: ${count('candidate')} · Нужна ручная проверка: ${count('manual_check')} · Недоступны: ${count('unavailable')}.</p>
        <p>${canary ? 'Предложен первый пробный канал: ' + esc(canary.title || canary.id) + '. Проба не запускалась.'
                     : 'Пробный канал не предложен.'}</p>
        ${data.items.map(item => `<article>
          <h3>${esc(item.title || 'Канал')} · ${esc(item.id)}</h3>
          <p>${esc(states.get(item.status) || 'Статус не определён')} · ${esc(comparisons.get(item.snapshot_comparison) || 'Сравнение недоступно')}</p>
          <p>${esc(reasons.get(item.reason) || 'Причина не определена')}. Права в Telegram не проверены.</p>
          <dl><dt>Старое по снимку Infragram</dt><dd>${item.snapshot_about == null ? 'Снимок отсутствует' : esc(item.snapshot_about || 'Пустое описание')}</dd>
              <dt>Предложенное описание</dt><dd>${esc(value || 'Пустое описание')}</dd></dl>
        </article>`).join('')}`;
      const remaining = data.items.filter(item => item.id !== canary?.id && item.status === 'candidate' &&
        item.snapshot_comparison !== 'same').length;
      showSaveControls(data.plan_id, canary, remaining, seq);
      const active = document.activeElement;
      if (active === dialog || active === document.body || active === submit) result.querySelector('h3').focus();
    } catch {
      if (!dialog.open || seq !== planSequence) return;
      status.textContent = 'Не удалось построить план. Проверьте соединение и нажмите «Показать план» ещё раз.';
      if (document.activeElement === document.body || document.activeElement === submit) status.focus();
    } finally {
      if (seq === planSequence) { busy = false; syncSubmit(); }
    }
  });
  document.body.appendChild(dialog);
  dialog.showModal();
  syncSelection();
  browse(0);
}

// Catalogue thumbnails stay out of the catalogue request and out of selection mode.
function _watchChannelAvatarRows() {
  const host = document.getElementById('chList');
  if (!host || typeof IntersectionObserver !== 'function' || typeof MutationObserver !== 'function') return;
  const queue = [], source = new WeakMap(), painted = new Map();
  let running = false;
  const currentProof = scope => !!scope?.proof && !!TK && scope.proof === _deviceProof && scope === _editorAuth();
  function prunePaint() {
    for (const [node, record] of painted) {
      if (node.isConnected && currentProof(record.scope) && painted.size <= 64) continue;
      if (node.isConnected && node.contains(record.image)) node.replaceChildren(...record.fallback);
      painted.delete(node);
    }
  }
  for (const name of ['focus','pageshow','storage']) window.addEventListener(name,prunePaint);
  document.addEventListener('visibilitychange',prunePaint);
  async function drain() {
    if (running) return;
    running = true;
    try {
      while (queue.length) {
        const [node,id,scope] = queue.shift();
        const current = () => node.isConnected && node.dataset.channelAvatar === id &&
          currentProof(scope) && node.closest('.screen.show') && !document.hidden;
        if (!current()) continue;
        try {
          const r = await api('/api/miniapp/channel/'+id+'/avatar',
            {editorScope:scope,editorActive:current,timeoutMs:6500});
          if (!current() || typeof r?.avatar !== 'string' || r.avatar.length > 87400 ||
              !/^[A-Za-z0-9+/]+={0,2}$/.test(r.avatar)) continue;
          const image = new Image();
          image.alt = '';
          image.style.cssText = 'width:100%;height:100%;object-fit:cover;border-radius:inherit;display:block';
          image.onload = () => {
            if (!current()) return;
            painted.set(node,{scope,image,fallback:[...node.childNodes]});
            node.replaceChildren(image);
            prunePaint();
          };
          image.src = 'data:image/jpeg;base64,'+r.avatar;
        } catch (_) { /* The list already has a usable fallback. */ }
      }
    } finally {
      running = false;
    }
  }
  const done = new WeakSet();
  const visible = new IntersectionObserver(entries => {
    for (const e of entries) {
      if (!e.target.isConnected || e.isIntersecting) {
        visible.unobserve(e.target);
        const scope = source.get(e.target);
        if (!e.target.isConnected || !e.isIntersecting || !currentProof(scope) ||
            done.has(e.target) || queue.length >= 24) continue;
        done.add(e.target);
        queue.push([e.target,e.target.dataset.channelAvatar,scope]);
        void drain();
      }
    }
  });
  const scan = () => {
    visible.disconnect();
    prunePaint();
    const scope = _editorAuth();
    if (!currentProof(scope) || typeof CUR_CHANNELS === 'undefined') return;
    const managed = new Set(CUR_CHANNELS.filter(c=>c.role==='owner'||c.role==='admin')
      .map(c=>catalogResourceId(c,'channel')));
    for (const row of host.children) {
      const node = row.querySelector(':scope > .ava');
      if (!node || done.has(node)) continue;
      // Use the exact canonical text from the existing card navigation path.
      const id = /^openChannel\('(-?[1-9]\d{0,15})'\)$/.exec(row.getAttribute('onclick')||'')?.[1];
      if (!id || !managed.has(id) || (source.has(node) && source.get(node) !== scope)) continue;
      source.set(node,scope);
      node.dataset.channelAvatar = id;
      visible.observe(node);
    }
  };
  new MutationObserver(scan).observe(host,{childList:true});
  scan();
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded',_watchChannelAvatarRows,{once:true});
else _watchChannelAvatarRows();
