// Темы уведомлений: каждое уведомление — в свою вкладку. Торговля и лиды,
// операции, сбои, статистика, советы, сервис — отдельными темами, а у каждого
// проекта (магазина) — своя ветка. Где вести темы — выбирает владелец:
// в личке с ботом (нужен Threaded Mode у бота) или в своей группе с темами.
// Выключено — всё как раньше, одной лентой.
//
// Сервер: /api/miniapp/notify_topics (services/mini_app_notify_topics.py).

let _ntData = null, _ntSeq = 0, _ntBusy = false, _ntDraft = null;

// Строка входа в «Настройки» ставится отсюда, рядом с «Каналами уведомлений»,
// при открытии настроек (app_settings.js): index.html — монолит, который только
// худеет (deploy/miniapp_budget.json), а правка DOM на старте страницы ломала
// проверку куратора сообществ (check_curator_single_action_dom.mjs).
function ntEntryRow() {
  const anchor = document.querySelector('[onclick="openNotifyRoutes()"]');
  if (!anchor || document.getElementById('ntEntry')) return;
  const row = document.createElement('div');
  row.id = 'ntEntry';
  row.setAttribute('role', 'button');
  row.tabIndex = 0;
  row.style.cssText = anchor.style.cssText;
  row.innerHTML = '<span style="font-size:var(--fs-base)">🗂 Темы уведомлений<div style="font-size:var(--fs-sm);color:var(--hint);line-height:1.35">Торговля, операции, сбои, статистика — каждое в свою вкладку, у проекта своя ветка</div></span><span class="chev">›</span>';
  row.addEventListener('click', () => openNotifyTopics());
  row.addEventListener('keydown', ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); openNotifyTopics(); } });
  anchor.after(row);
}

function _ntModal(inner) {
  let el = document.getElementById('ntMbg');
  if (!el) {
    el = document.createElement('div');
    el.className = 'mbg';
    el.id = 'ntMbg';
    el.addEventListener('click', ev => { if (ev.target === el) closeModal('ntMbg'); });
    document.body.appendChild(el);
  }
  el.innerHTML = '<div class="modal" role="dialog" aria-label="Темы уведомлений">' +
    `<button class="modal-x" onclick="closeModal('ntMbg')" aria-label="Закрыть">✕</button>` +
    inner + '</div>';
}

function _ntCurrent(seq) { return seq === _ntSeq && !!document.getElementById('ntMbg')?.classList.contains('show'); }

async function openNotifyTopics() {
  _ntData = null;
  _ntDraft = null;
  _ntModal('<div class="modal-title">🗂 Темы уведомлений</div><div class="spin-wrap"><div class="spin"></div></div>');
  showModal('ntMbg');
  await _ntLoad();
}

async function _ntLoad() {
  const seq = ++_ntSeq;
  try {
    const d = await api('/api/miniapp/notify_topics');
    if (!_ntCurrent(seq)) return;
    _ntData = d;
    _ntDraft = {mode: d.mode || 'off', group_chat_id: d.group_chat_id || null, per_project: d.per_project !== false,
      categories: (d.categories || []).filter(c => c.on !== false).map(c => c.key)};
    _ntRender();
  } catch (e) {
    if (!_ntCurrent(seq)) return;
    _ntModal('<div class="modal-title">🗂 Темы уведомлений</div>' +
      `<div style="color:var(--red);font-size:var(--fs-base);padding:8px 0">${esc(errRu(e, 'Не удалось загрузить'))}</div>` +
      '<button class="btn btn-s" style="width:100%;min-height:44px" onclick="_ntLoad()">Повторить</button>');
  }
}

function _ntModeRow(mode, title, sub, disabled) {
  const on = _ntDraft.mode === mode;
  return `<label class="chk-row" style="display:flex;align-items:flex-start;gap:8px;min-height:44px;padding:6px 0;border-bottom:1px solid var(--sep);${disabled ? 'opacity:.55' : ''}">
    <input type="radio" name="ntMode" value="${mode}" ${on ? 'checked' : ''} ${disabled ? 'disabled' : ''} onchange="ntSetMode('${mode}')" style="margin-top:3px">
    <span><span style="font-size:var(--fs-base)">${title}</span><div class="li-sub" style="white-space:normal">${sub}</div></span></label>`;
}

function _ntRender() {
  const d = _ntData || {}, r = _ntDraft;
  const field = 'width:100%;min-height:44px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:var(--radius);padding:6px 8px;font-size:var(--fs-base);box-sizing:border-box';
  // Какие виды раскладывать по темам: снятый вид остаётся в общей ленте.
  const on = new Set(r.categories || []);
  const cats = (d.categories || []).map(c => `<label class="chk-row" style="display:flex;align-items:flex-start;gap:8px;min-height:44px;padding:4px 0;border-bottom:1px solid var(--sep)">
    <input type="checkbox" ${on.has(c.key) ? 'checked' : ''} onchange="ntToggleCat('${escJs(c.key)}',this.checked)" style="margin-top:3px">
    <span><span style="font-size:var(--fs-base)">${esc(c.title)}</span><div class="li-sub" style="white-space:normal">${esc(c.hint)}</div></span></label>`).join('');
  const dmOff = d.dm_available === false;
  const dmSub = dmOff
    ? 'Сейчас выключено у бота. Включают в @BotFather → Bot Settings → Threaded Mode, после этого вариант станет доступен.'
    : 'Вкладки прямо в чате с ботом. Видите только вы.';
  const groups = d.groups || [];
  const hasGroup = groups.some(g => String(g.chat_id) === String(r.group_chat_id));
  const groupSel = r.mode !== 'group' ? '' : (groups.length
    ? `<select aria-label="Группа для тем" style="${field};margin-top:6px" onchange="_ntDraft.group_chat_id=Number(this.value)||null">
        ${hasGroup ? '' : '<option value="">Выберите группу</option>'}
        ${groups.map(g => `<option value="${esc(String(g.chat_id))}" ${String(g.chat_id) === String(r.group_chat_id) ? 'selected' : ''}>${esc(g.title)}</option>`).join('')}
      </select>`
    : '<div class="li-sub" style="color:var(--red);white-space:normal;margin-top:6px">Подключённых групп нет.</div>') +
    `<p class="li-sub" style="white-space:normal">Создайте группу, включите в ней «Темы» и добавьте ${d.bot_username ? '@' + esc(d.bot_username) : 'бота'} кнопкой ниже: права выдадутся сразу, а группа подключится сама. Уже добавили — отправьте в группе /topics.
      ${d.add_url ? `<a href="${esc(d.add_url)}" onclick="try{tg.openTelegramLink('${escJs(d.add_url)}');return false}catch(_){return true}" style="color:var(--accent)">➕ Добавить бота в группу</a> · <button class="btn btn-s" onclick="_ntLoad()">Обновить</button>` : ''}
      Группу видят все её участники, а кнопки «Открыть приложение» Telegram в группах не показывает.</p>`;
  const projects = d.projects || [];
  const projHint = projects.length
    ? 'Ветки появятся по мере уведомлений: ' + projects.map(esc).join(', ') + (Number(d.projects_total) > projects.length ? ' и ещё ' + (Number(d.projects_total) - projects.length) : '') + '.'
    : 'Проектов пока нет: проект ставится в карточке аккаунта или собирается в «Проекты».';
  // Готовые темы: ссылка, сколько пришло за сутки и режим (звук, тихо, сводка).
  const modes = d.topic_modes || [];
  const made = (d.topics || []).map(t => {
    const name = t.url
      ? `<a href="${esc(t.url)}" onclick="try{tg.openTelegramLink('${escJs(t.url)}');return false}catch(_){return true}" style="color:var(--accent)">${esc(t.title)}</a>`
      : esc(t.title);
    const opts = modes.map(m => `<option value="${esc(m.key)}" ${m.key === (t.mode || 'loud') ? 'selected' : ''}>${esc(m.title)}</option>`).join('');
    return `<div style="display:flex;align-items:center;gap:8px;min-height:44px;padding:4px 0;border-bottom:1px solid var(--sep)">
      <span style="flex:1;min-width:0"><span style="font-size:var(--fs-base)">${name}</span><div class="li-sub">${Number(t.count_24h) || 0} за сутки</div></span>
      <select aria-label="Режим темы ${esc(t.title)}" style="${field};width:auto;max-width:52%" onchange="ntTopicMode('${escJs(t.key)}',this)">${opts}</select></div>`;
  }).join('');
  const saved = d.mode && d.mode !== 'off';
  _ntModal(`<div class="modal-title">🗂 Темы уведомлений</div>
    <p class="li-sub" style="white-space:normal">Уведомления раскладываются по вкладкам, каждое — в свою. В каждой новой теме бот закрепляет подсказку, что в ней будет.</p>
    <fieldset id="ntFields" style="border:0;padding:0;margin:8px 0 0;min-width:0">
    <div class="sec" style="margin:6px 0 4px">Где вести темы</div>
    ${_ntModeRow('off', 'Одной лентой в личке', 'Как сейчас, без вкладок.', false)}
    ${_ntModeRow('dm', 'Темы в личке с ботом', dmSub, dmOff && r.mode !== 'dm')}
    ${_ntModeRow('group', 'Отдельная группа с темами', 'Своя группа-форум, где бот создаёт вкладки.', false)}
    ${groupSel}
    <div class="sec" style="margin:10px 0 4px">Какие виды раскладывать</div>
    ${cats}
    <div class="li-sub" style="white-space:normal;padding:2px 0 6px">Снятые виды приходят в личку одной лентой, как раньше.</div>
    <label class="chk-row" style="display:flex;align-items:flex-start;gap:8px;min-height:44px;padding:6px 0;border-bottom:1px solid var(--sep)">
      <input type="checkbox" ${r.per_project ? 'checked' : ''} onchange="_ntDraft.per_project=this.checked" style="margin-top:3px">
      <span><span style="font-size:var(--fs-base)">Своя ветка у каждого проекта и магазина</span>
      <div class="li-sub" style="white-space:normal">Уведомления проекта приходят только в его ветку, с пометкой вида. ${projHint}</div></span></label>
    ${d.last_error ? `<div class="li-sub" style="color:var(--red);white-space:normal;padding:6px 0">⚠️ ${esc(d.last_error)}</div>` : ''}
    ${made ? `<div class="sec" style="margin:10px 0 4px">Темы</div>${made}<div class="li-sub" style="white-space:normal;padding:2px 0 6px">«Без звука» — приходит тихо. «Сводкой раз в час» — уведомления без кнопок собираются в одно сообщение. То же меняется кнопками в самой теме или командами /loud, /quiet, /batch.</div>` : ''}
    <div role="status" id="ntErr" style="color:var(--red);font-size:var(--fs-md);min-height:16px"></div>
    <button class="btn btn-p" style="width:100%;min-height:44px" onclick="ntSave()">Сохранить</button>
    ${saved ? '<button class="btn btn-s" id="ntCheckBtn" style="width:100%;min-height:44px;margin-top:8px" onclick="ntCheck(this)">Создать темы и проверить</button>' : ''}
    ${saved && (d.topics || []).length ? '<button class="btn btn-s" style="width:100%;min-height:44px;margin-top:8px" onclick="ntReset(this)">Пересоздать темы</button><div class="li-sub" style="white-space:normal">Если тему удалили руками или нужен порядок заново: бот забудет темы и создаст их со следующими уведомлениями.</div>' : ''}
    </fieldset>`);
}

async function ntTopicMode(key, sel) {
  const seq = _ntSeq, prev = (_ntData?.topics || []).find(t => t.key === key)?.mode || 'loud';
  sel.disabled = true;
  try {
    await api('/api/miniapp/notify_topics/mode', {method: 'POST', body: JSON.stringify({key, mode: sel.value})});
    const t = (_ntData?.topics || []).find(x => x.key === key);
    if (t) t.mode = sel.value;
    toast(sel.options[sel.selectedIndex]?.text || 'Режим сохранён');
  } catch (e) {
    sel.value = prev;
    if (_ntCurrent(seq)) toast(errRu(e, 'Не удалось сменить режим'));
  } finally {
    sel.disabled = false;
  }
}

function ntToggleCat(key, on) {
  if (!_ntDraft) return;
  const s = new Set(_ntDraft.categories || []);
  if (on) s.add(key); else s.delete(key);
  _ntDraft.categories = (_ntData?.categories || []).map(c => c.key).filter(k => s.has(k));
}

async function ntReset(btn) {
  if (_ntBusy || !await askConfirm('Пересоздать темы? Старые вкладки останутся в Telegram, новые уведомления пойдут в заново созданные.')) return;
  const seq = _ntSeq, err = document.getElementById('ntErr');
  _ntBusy = true;
  if (btn) btn.disabled = true;
  try {
    await api('/api/miniapp/notify_topics/reset', {method: 'POST', body: '{}'});
    toast('🗂 Темы создадутся заново');
    if (_ntCurrent(seq)) await _ntLoad();
  } catch (e) {
    if (_ntCurrent(seq) && err) err.textContent = errRu(e, 'Не удалось сбросить темы');
  } finally { _ntBusy = false; if (btn) btn.disabled = false; }
}

function ntSetMode(mode) {
  if (_ntBusy || !_ntDraft) return;
  _ntDraft.mode = mode;
  if (mode === 'group' && !_ntDraft.group_chat_id && (_ntData?.groups || []).length === 1)
    _ntDraft.group_chat_id = _ntData.groups[0].chat_id;
  _ntRender();
}

async function ntSave() {
  const err = document.getElementById('ntErr');
  if (_ntBusy || !_ntDraft) return;
  const r = _ntDraft, seq = _ntSeq;
  if (r.mode === 'group' && !(_ntData.groups || []).some(g => String(g.chat_id) === String(r.group_chat_id))) {
    err.textContent = 'Выберите группу для тем';
    return;
  }
  if (r.mode !== 'off' && !(r.categories || []).length) {
    err.textContent = 'Отметьте хотя бы один вид или выберите «Одной лентой в личке»';
    return;
  }
  err.textContent = '';
  const fields = document.getElementById('ntFields');
  _ntBusy = fields.disabled = true;
  try {
    await api('/api/miniapp/notify_topics', {method: 'POST', body: JSON.stringify(r)});
    toast(r.mode === 'off' ? 'Уведомления снова одной лентой' : '🗂 Темы включены');
    if (_ntCurrent(seq)) await _ntLoad();
  } catch (e) {
    if (_ntCurrent(seq)) err.textContent = errRu(e, 'Не удалось сохранить');
  } finally { _ntBusy = false; if (fields) fields.disabled = false; }
}

async function ntCheck(btn) {
  if (_ntBusy) return;
  const seq = _ntSeq, err = document.getElementById('ntErr');
  _ntBusy = true;
  if (btn) btn.disabled = true;
  try {
    const d = await api('/api/miniapp/notify_topics/check', {method: 'POST', body: '{}'});
    toast('🔔 Темы готовы: ' + Number(d?.sent || 0));
    if (_ntCurrent(seq)) await _ntLoad();
  } catch (e) {
    if (_ntCurrent(seq) && err) err.textContent = errRu(e, 'Темы создать не удалось');
  } finally { _ntBusy = false; if (btn) btn.disabled = false; }
}
