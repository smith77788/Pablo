// Управление настройками канала/группы. Один живой снимок на открытие
// диалога и не больше одной записи за раз; Telegram определяет итог.
let _csActive = null;
const _csWrites = new Map();
const CS_TTL = [[0, 'Выкл.'], [86400, '1 день'], [604800, '1 неделя'], [2592000, '1 месяц']];
const CS_SLOW = [[0, 'Выкл.'], [10, '10 сек'], [30, '30 сек'], [60, '1 мин'], [300, '5 мин'], [900, '15 мин'], [3600, '1 час']];

function _csModal(inner) {
  let el = document.getElementById('csMbg');
  if (!el) {
    el = document.createElement('div');
    el.className = 'mbg';
    el.id = 'csMbg';
    el.addEventListener('click', ev => { if (ev.target === el) closeModal('csMbg'); });
    document.body.appendChild(el);
  }
  el.innerHTML = '<div class="modal cs-sheet" role="dialog" aria-modal="true" aria-labelledby="csTitle">' +
    '<button type="button" class="modal-x" onclick="closeModal(\x27csMbg\x27)" aria-label="Закрыть">✕</button>' +
    inner + '</div>';
  return el;
}

function _csSessionChanged() {
  _csModal('<div id="csTitle" class="modal-title">Настройки</div><p role="alert">Сеанс изменился. Откройте настройки заново.</p>');
}

function channelSettingsScopeChanged(scope) {
  // Та же смена владельца отзывает уже показанные отложенные публикации.
  const scheduled = document.getElementById('csUpcoming');
  if (scheduled?._chScheduledScope && scheduled._chScheduledScope !== scope) {
    scheduled.replaceChildren();
    closeModal('mo-ch-sched');
  }
  if (!_csActive || _csActive.scope === scope) return;
  _csActive = null;
  const modal = document.getElementById('csMbg');
  if (modal?.classList.contains('show')) {
    const restoreFocus = modal.contains(document.activeElement);
    _csSessionChanged();
    if (restoreFocus) modal.querySelector('.modal-x')?.focus();
  } else {
    modal?.replaceChildren();
  }
}

function _csOwnsScope(scope) {
  return typeof TK === 'string' && TK.length > 0 && scope?.token === TK &&
    !!scope.proof && scope.proof === _deviceProof && scope === _editorAuth();
}

function _csCurrent(state) {
  return _csActive === state && _csOwnsScope(state.scope) &&
    document.getElementById('csMbg')?.classList.contains('show');
}

function _csRetry(state, message, label) {
  const modal = _csModal('<div id="csTitle" class="modal-title">Настройки</div>' +
    `<p role="alert" class="field-note">${esc(message)}</p><button type="button" class="btn btn-s" data-cs-retry>${label}</button>`);
  const retry = modal.querySelector('[data-cs-retry]');
  retry.onclick = () => { if (_csCurrent(state)) openChSettings(state.id); };
  retry.focus({preventScroll:true});
}

async function openChSettings(chId) {
  const id = String(chId);
  const scope = _editorAuth();
  const state = {id, scope, pane:'main', data:null, draft:null, saving:false, confirming:false};
  const visible = () => _csActive === state && document.getElementById('csMbg')?.classList.contains('show');
  const active = () => visible() && _csOwnsScope(scope);
  _csActive = state;
  _csModal('<div id="csTitle" class="modal-title">Настройки</div><p role="status">Загружаем настройки…</p>');
  showModal('csMbg');
  try {
    if (!active()) throw new Error('Сеанс изменился');
    // Если диалог этого же ресурса открыли, пока старый POST ещё в полёте,
    // читаем Telegram после записи, а не показываем снимок до записи.
    const oldWrite = _csWrites.get(id);
    // The same signed owner can renew the bearer while that write is pending.
    if (oldWrite?.scope === scope) await oldWrite.done;
    if (!active()) throw new Error('Сеанс изменился');
    const d = await api('/api/miniapp/channel/' + encodeURIComponent(id) + '/settings',
      {editorScope:scope, editorActive:active});
    if (!active()) throw new Error('Сеанс изменился');
    if (!d?.settings || typeof d.settings.is_group !== 'boolean') throw new Error('Нет снимка настроек');
    state.data = d;
    _csRender(state);
  } catch (e) {
    if (!visible()) return;
    if (!active()) {
      _csSessionChanged();
      return;
    }
    _csRetry(state, errRu(e, 'Не удалось прочитать настройки'), 'Повторить');
  }
}

function _csToggle(key, label, on, hint, perm = '') {
  return `<label class="chk-row cs-row">
    <span><span class="cs-label">${esc(label)}</span>${hint ? `<span class="cs-hint">${esc(hint)}</span>` : ''}</span>
    <input type="checkbox" aria-label="${esc(label)}" ${on ? 'checked' : ''}
      data-cs-setting="${esc(key)}" data-cs-control="${esc(perm || key)}"${perm ? ` data-cs-perm="${esc(perm)}"` : ''}>
  </label>`;
}

function _csSelect(key, label, value, opts, hint) {
  const known = opts.some(([v]) => String(v) === String(value));
  const unit = key === 'ttl' || key === 'slowmode' ? ' сек.' : '';
  const current = known ? '' : `<option disabled selected>Текущее: ${esc(String(value))}${unit}</option>`;
  const options = opts.map(([v,t]) => `<option value="${esc(String(v))}"${String(v) === String(value) ? ' selected' : ''}>${esc(t)}</option>`).join('');
  return `<label class="cs-row">
    <span><span class="cs-label">${esc(label)}</span>${hint ? `<span class="cs-hint">${esc(hint)}</span>` : ''}</span>
    <select aria-label="${esc(label)}" data-cs-setting="${esc(key)}" data-cs-control="${esc(key)}">${current}${options}</select>
  </label>`;
}

function _csSetPane(state, modal, pane) {
  if (!_csCurrent(state) || !modal.querySelector(`[data-cs-pane="${pane}"]`)) return;
  state.pane = pane;
  for (const section of modal.querySelectorAll('[data-cs-pane]')) section.hidden = section.dataset.csPane !== pane;
  for (const button of modal.querySelectorAll('[data-cs-tab]')) {
    button.setAttribute('aria-pressed', String(button.dataset.csTab === pane));
  }
}

function _csValidUsername(value) {
  return typeof value === 'string' && /^[A-Za-z][A-Za-z0-9_]{3,31}$/.test(value);
}

function _csRender(state, message = '', failed = false, focusKey = '') {
  if (!_csCurrent(state)) return;
  const d = state.data, s = d.settings, g = s.is_group;
  const publicUsername = _csValidUsername(s.username) ? s.username : '';
  const noPublicAddress = s.username == null || s.username === '';
  const what = g ? 'группы' : 'канала';
  const stats = [['Участники',s.members],['Администраторы',s.admins],['В чёрном списке',s.banned],
    ...(s.requests_pending ? [['Заявки',s.requests_pending]] : [])];
  const tabs = g ? [['main','Основное'],['group','Группа'],['permissions','Разрешения']]
    : [['main','Основное'],['discussion','Обсуждение']];
  const scope = d.groups || [];
  const discussion = [[0, s.linked_chat_id ? 'Отвязать' : 'Нет'],
    ...scope.map(x => [x.channel_id, x.title])];
  if (s.linked_chat_id && !scope.some(x => String(x.channel_id) === String(s.linked_chat_id))) {
    discussion.unshift([s.linked_chat_id, 'Привязанная группа #' + s.linked_chat_id]);
  }
  const labels = d.perm_labels || {}, perms = s.permissions || {};
  const entries = Object.entries(labels);
  const allowed = entries.filter(([key]) => perms[key] !== false).length;
  const modal = _csModal(`
    <style>
      #csMbg .cs-sheet {box-sizing:border-box;overflow-wrap:anywhere}
      #csMbg .modal-x {border:0;min-width:44px;min-height:44px}
      #csMbg .cs-resource-title {color:var(--hint);margin:0 0 8px}
      #csMbg .cs-tabs {display:grid;grid-auto-columns:minmax(0,1fr);grid-auto-flow:column;gap:4px;margin:8px 0}
      #csMbg .cs-tabs button {min-height:44px;padding:5px;white-space:normal}
      #csMbg .cs-tabs button[aria-pressed="true"] {border-color:var(--accent);color:var(--accent)}
      #csMbg .cs-fields {padding:0;margin:0;border:0;min-width:0}
      #csMbg .cs-stats {display:flex;flex-wrap:wrap;gap:4px 10px;color:var(--hint);font-size:var(--fs-xs)}
      #csMbg .cs-row {display:grid;grid-template-columns:minmax(0,1fr) minmax(0,42%);align-items:center;
        gap:8px;min-height:48px;padding:6px 0;border-bottom:1px solid var(--sep)}
      #csMbg .cs-row input {justify-self:end;width:18px;height:18px;accent-color:var(--accent)}
      #csMbg .cs-row select,#csMbg .cs-address input {min-width:0;width:100%;box-sizing:border-box;min-height:44px;
        border:1px solid var(--border);border-radius:var(--radius);padding:6px 8px;background:var(--bg);color:var(--text)}
      #csMbg .cs-label {display:block;font-size:var(--fs-base);font-weight:600}
      #csMbg .cs-hint {display:block;font-size:var(--fs-sm);color:var(--hint);line-height:1.35}
      #csMbg .cs-address {display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px;align-items:end}
      #csMbg .cs-address .btn {min-height:44px;padding-inline:10px}
      #csMbg .cs-open-public {min-height:44px;padding:0 4px;border:0;color:var(--accent);background:none}
      #csMbg .cs-status {position:sticky;bottom:0;background:var(--bg);z-index:1;margin:4px 0 0;font-size:var(--fs-md)}
      #csMbg .cs-status:not(:empty) {padding:8px 0}
      #csMbg .cs-status[data-failed] {color:var(--red)}
      #csMbg [hidden] {display:none!important}
    </style>
    <div id="csTitle" class="modal-title">Настройки ${what}</div>
    <div class="cs-resource-title">${esc(s.title || 'Ресурс #' + state.id)}</div>
    <div class="cs-stats">${stats.map(([label,value])=>`<span>${label}: ${num(value)}</span>`).join('')}</div>
    <nav class="cs-tabs" aria-label="Разделы настроек">${tabs.map(([key,label])=>`
      <button type="button" class="btn btn-s" data-cs-tab="${key}" aria-pressed="false">${label}</button>`).join('')}</nav>
    <fieldset class="cs-fields" aria-label="Настройки ${what}" ${state.saving ? 'disabled' : ''}>
      <section data-cs-pane="main" hidden>
        <div class="cs-address">
          <label><span class="cs-label">Публичный адрес</span>
            <input id="csUsername" data-cs-control="address" value="${esc(state.draft ?? s.username ?? '')}"
              placeholder="имя или t.me/имя" autocapitalize="none" spellcheck="false">
          </label>
          <button type="button" class="btn btn-s" data-cs-control="save-address" aria-label="Сохранить адрес">Сохранить</button>
        </div>
        <div class="cs-hint">${publicUsername ? `Публичный: <button type="button" class="cs-open-public" data-cs-public>t.me/${esc(publicUsername)} ↗</button>`
          : noPublicAddress ? 'Частный: доступ по приглашению' : 'Публичный адрес не подтверждён'}</div>
        ${_csToggle('noforwards','Запретить копирование',s.noforwards)}
        ${_csSelect('reactions','Реакции',s.reactions || 'all',
          [['all','Все'],['none','Выключены'],...(s.reactions === 'some' ? [['some','Выборочно (в Telegram)']] : [])])}
        ${_csSelect('ttl','Автоудаление сообщений',s.ttl || 0,CS_TTL)}
        ${_csToggle('join_request','Вступление по заявке',s.join_request,'Новых участников одобряет администратор')}
        <button type="button" class="btn btn-s" data-cs-welcome style="width:100%;margin-top:8px">👋 Приветствие новым подписчикам</button>
      </section>
      ${g ? `<section data-cs-pane="group" hidden>
        ${_csSelect('slowmode','Медленный режим',s.slowmode || 0,CS_SLOW)}
        ${_csToggle('forum','Темы',s.forum,'Чат делится на темы')}
        ${_csToggle('hidden_prehistory','Скрыть историю от новичков',s.hidden_prehistory)}
        ${_csToggle('join_to_send','Писать только вступившим',s.join_to_send)}
      </section>
      <section data-cs-pane="permissions" hidden>
        <p class="cs-hint">Разрешено: ${allowed} из ${entries.length}</p>
        ${entries.length ? entries.map(([key,label]) => _csToggle('permissions',label,perms[key] !== false,'',key)).join('') : '<p>Нет данных о разрешениях.</p>'}
      </section>` : `<section data-cs-pane="discussion" hidden>
        ${_csSelect('discussion','Группа для комментариев',s.linked_chat_id||0,discussion,
          scope.length ? '' : 'Нет групп под тем же аккаунтом')}
        ${_csToggle('signatures','Подписывать сообщения',s.signatures)}
      </section>`}
    </fieldset>
    <p id="csErr" class="cs-status" role="status" tabindex="-1"${failed ? ' data-failed' : ''}>${esc(message)}</p>
    <p class="cs-hint">Изменения применяются сразу через аккаунт-владельца ${what}.</p>
  `);
  _csSetPane(state, modal, state.pane);
  const welcome = modal.querySelector('[data-cs-welcome]');
  if (welcome) welcome.onclick = () => { closeModal('csMbg'); openChWelcome([state.id]); };
  for (const button of modal.querySelectorAll('[data-cs-tab]')) {
    button.onclick = () => _csSetPane(state, modal, button.dataset.csTab);
  }
  for (const field of modal.querySelectorAll('[data-cs-setting]')) {
    field.onchange = () => {
      const key = field.dataset.csSetting;
      const value = key === 'permissions' ? {[field.dataset.csPerm]:field.checked}
        : field.type === 'checkbox' ? field.checked : field.value;
      csSet(key, value, field, state);
    };
  }
  const publicLink = modal.querySelector('[data-cs-public]');
  if (publicLink) publicLink.onclick = () => {
    if (publicLink.isConnected && _csCurrent(state)) openTgUser(publicUsername);
  };
  modal.querySelector('#csUsername').oninput = event => { if (_csCurrent(state)) state.draft = event.target.value; };
  modal.querySelector('[data-cs-control="save-address"]').onclick = event => csSaveUsername(event.currentTarget, state);
  if (focusKey) {
    const field = [...modal.querySelectorAll('[data-cs-control]')].find(el =>
      el.dataset.csControl === focusKey && !el.closest('[hidden]'));
    (field || modal.querySelector('#csErr'))?.focus({preventScroll:true});
  }
}

function _csStatus(message, failed = false) {
  const el = document.getElementById('csErr');
  if (!el) return;
  el.textContent = message;
  el.toggleAttribute('data-failed', failed);
}

async function csSet(key, value, el, state = _csActive) {
  if (!state?.data || !_csCurrent(state) || state.saving || state.confirming ||
      (el && !el.isConnected)) return;
  if (['discussion','ttl','slowmode'].includes(key)) {
    const n = Number(value);
    const options = key === 'ttl' ? CS_TTL : CS_SLOW;
    if (!Number.isSafeInteger(n) || (key !== 'discussion' && !options.some(([v])=>v === n))) {
      _csRender(state, 'Недопустимое значение', true, el?.dataset.csControl);
      return;
    }
    value = n;
  }
  if (key === 'reactions' && value === 'some') return;
  const focusKey = el?.dataset.csControl;
  if (_csWrites.has(state.id)) {
    _csRender(state,'Пока не удаётся сохранить. Откройте настройки заново.',true,focusKey);
    return;
  }
  state.saving = true;
  document.querySelector('#csMbg .cs-fields').disabled = true;
  _csStatus('Сохраняем…');
  const request = api('/api/miniapp/channel/' + encodeURIComponent(state.id) + '/settings', {
    method:'POST', body:JSON.stringify({key,value,is_group:state.data.settings.is_group}),
    editorScope:state.scope, editorActive:()=>_csCurrent(state)});
  const write = {scope:state.scope, done:request.then(()=>{},()=>{})};
  _csWrites.set(state.id, write);
  let message, failed = false;
  try {
    const r = await request;
    if (!_csCurrent(state)) return;
    if (!r?.settings || typeof r.settings.is_group !== 'boolean') throw new Error('Нет нового снимка настроек');
    state.data = {...state.data,settings:r.settings};
    if (key === 'username') state.draft = null;
    message = 'Изменение применено';
  } catch (e) {
    if (!_csCurrent(state)) return;
    if (!e?.cancelled && !e?.paywall &&
        (!Number.isInteger(e?.status) || e.status >= 500 || e.status === 408)) {
      state.data = null;
      _csRetry(state, 'Результат изменения неизвестен. Сверьте текущие настройки перед правками.', 'Сверить настройки');
      return;
    }
    failed = true;
    message = errRu(e, 'Не удалось подтвердить изменение. Закройте и откройте настройки для сверки.');
  } finally {
    if (_csWrites.get(state.id) === write) _csWrites.delete(state.id);
    state.saving = false;
    if (message && _csCurrent(state)) _csRender(state,message,failed,focusKey);
  }
}

async function csSaveUsername(btn, state = _csActive) {
  if (!state?.data || !_csCurrent(state) || state.saving || state.confirming || !btn?.isConnected) return;
  const raw = (state.draft ?? state.data.settings.username ?? '').trim();
  const link = raw.match(/^(?:https?:\/\/)?t\.me\/([A-Za-z][A-Za-z0-9_]{3,31})\/?$/i);
  const v = link ? link[1] : raw.replace(/^@/,'');
  if (raw && !_csValidUsername(v)) {
    _csStatus('Адрес начинается с латинской буквы, 4–32 символа: буквы, цифры и «_».',true);
    document.getElementById('csUsername')?.focus();
    return;
  }
  const was = state.data.settings.username || '';
  if (v === was) { _csStatus('Адрес не изменился'); return; }
  if (!v && was) {
    state.confirming = true;
    const fields = document.querySelector('#csMbg .cs-fields');
    fields.disabled = true;
    try {
      if (!await askConfirm(`Сделать частным «${state.data.settings.title || state.id}»? Адрес @${was} освободится, и его может занять кто угодно.`)) return;
    } finally {
      state.confirming = false;
      if (_csCurrent(state)) fields.disabled = false;
    }
    if (!_csCurrent(state) || !btn.isConnected) return;
  }
  await csSet('username',v,btn,state);
}

/* Родное «Приветствие» Telegram для каналов и групп: один текст сразу в один
   или несколько каналов (services/channel_welcome.py). Ставит аккаунт, который
   ведёт канал; подписчик видит приветствие сам, остальным оно не видно.
   Каналы выбираются в выпадающем списке с поиском; если в списке каналов уже
   отмечены каналы («☑️ Выбрать»), они приходят сюда отмеченными.
   Одна функция верхнего уровня: бюджет первого открытия (tests/test_miniapp_lazy.py)
   платит за каждое имя ленивой функции. */
async function openChWelcome(ids) {
  // Помощники внутри: каждое имя верхнего уровня — строка в карте первого открытия.
  function cwModal() {
    let el = document.getElementById('cwMbg');
    if (!el) {
      el = document.createElement('div');
      el.className = 'mbg';
      el.id = 'cwMbg';
      el.addEventListener('click', ev => { if (ev.target === el) closeModal('cwMbg'); });
      document.body.appendChild(el);
    }
    return el;
  }


  function cwShown(state) {
    const q = state.q.trim().toLowerCase();
    return state.items.filter(c => !q || (c.title || '').toLowerCase().includes(q) ||
      (c.username || '').toLowerCase().includes(q.replace(/^@/, '')));
  }


  function cwRender(state) {
    const el = cwModal();
    const n = state.sel.size;
    const on = state.items.filter(c => c.welcome_on).length;
    const rows = cwShown(state).map(c => {
      const id = esc(c.channel_id_text);
      const noRights = c.role === 'member';
      const sub = [c.username ? '@' + c.username : '', c.welcome_on ? '👋 приветствие есть' : '',
        noRights ? 'аккаунт не админ' : ''].filter(Boolean).join(' · ');
      return `<label class="li chk-row" style="gap:10px;cursor:pointer"><input type="checkbox" data-cw-id="${id}"` +
        `${state.sel.has(c.channel_id_text) ? ' checked' : ''}><span class="li-body"><span class="li-name">` +
        `${esc(c.title || 'Канал ' + c.channel_id_text)}</span>${sub ? `<span class="li-sub">${esc(sub)}</span>` : ''}</span></label>`;
    }).join('') || '<p class="hint">Ничего не найдено</p>';
    el.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="cwTitle">' +
      '<div class="modal-x" onclick="closeModal(\'cwMbg\')" role="button" tabindex="0" aria-label="Закрыть">✕</div>' +
      '<div class="modal-title" id="cwTitle">👋 Приветствие новым подписчикам</div>' +
      '<p class="hint">Родное приветствие Telegram: каждый новый подписчик видит его сам, другим оно не видно. ' +
      'Ставит аккаунт, который ведёт канал, ему нужны права владельца или админа.' +
      (on ? ` Сейчас приветствие стоит в ${on} ${plural(on, 'канале', 'каналах', 'каналах')}.` : '') + '</p>' +
      (state.supported ? '' : '<p role="alert" class="field-note">Сервер ещё не умеет приветствия: нужна новая версия ' +
        'библиотеки Telegram. После обновления кнопка заработает.</p>') +
      `<button type="button" class="inp" data-cw-toggle aria-expanded="${state.open}" style="width:100%;text-align:left">` +
      `${n ? `Каналы: выбрано ${n}` : 'Выберите каналы'} ${state.open ? '▴' : '▾'}</button>` +
      (state.open ? '<div style="border:1px solid var(--border-input);border-radius:var(--radius);padding:8px;margin-top:6px">' +
        `<input type="text" class="inp lst-search" data-cw-q placeholder="🔍 Название или @username" value="${esc(state.q)}">` +
        '<div style="display:flex;gap:12px;padding:6px 0;font-size:var(--fs-md)">' +
        '<span class="sel-bar-link" data-cw-all>Все найденные</span><span class="sel-bar-link" data-cw-none>Снять</span>' +
        '<span class="sel-bar-link" data-cw-on>Где есть 👋</span></div>' +
        `<div class="lst" style="max-height:40vh;overflow:auto">${rows}</div></div>` : '') +
      '<textarea id="cwText" rows="5" placeholder="Привет! Подпишитесь на … [ссылка](https://t.me/...)" ' +
      'style="width:100%;box-sizing:border-box;margin-top:10px;padding:10px;border-radius:var(--radius);background:var(--bg3);' +
      'color:var(--text);border:1px solid var(--border-input);font-size:var(--fs-base);resize:vertical"></textarea>' +
      '<p class="hint">Разметка: **жирный** __курсив__ [подпись](https://ссылка). Спинтакс {Привет|Здравствуйте} даст ' +
      'свой вариант в каждом канале.</p><div id="cwErr" role="alert" style="color:var(--red);font-size:var(--fs-md);min-height:16px"></div>' +
      `<button type="button" class="btn btn-p" data-main data-cw-save style="width:100%">` +
      `${n > 1 ? `Сохранить в ${n} ${plural(n, 'канале', 'каналах', 'каналах')}` : 'Сохранить приветствие'}</button>` +
      '<button type="button" class="btn btn-s" data-cw-off style="width:100%;margin-top:8px">Выключить в выбранных</button></div>';
    const ta = el.querySelector('#cwText');
    ta.value = state.text || '';
    ta.addEventListener('input', () => { state.text = ta.value; });
    el.querySelector('[data-cw-toggle]').onclick = () => { state.open = !state.open; cwRender(state); };
    const q = el.querySelector('[data-cw-q]');
    if (q) q.addEventListener('input', () => {
      state.q = q.value;
      const pos = q.selectionStart;
      cwRender(state);
      const nq = cwModal().querySelector('[data-cw-q]');
      nq.focus(); nq.setSelectionRange(pos, pos);
    });
    el.querySelectorAll('[data-cw-id]').forEach(box => box.addEventListener('change', () => {
      if (box.checked) state.sel.add(box.dataset.cwId); else state.sel.delete(box.dataset.cwId);
      cwRender(state);
    }));
    const pick = (sel, fn) => { const b = el.querySelector(sel); if (b) b.onclick = () => { fn(); cwRender(state); }; };
    pick('[data-cw-all]', () => cwShown(state).forEach(c => state.sel.add(c.channel_id_text)));
    pick('[data-cw-none]', () => state.sel.clear());
    pick('[data-cw-on]', () => { state.sel.clear(); state.items.filter(c => c.welcome_on).forEach(c => state.sel.add(c.channel_id_text)); });
    el.querySelector('[data-cw-save]').onclick = () => cwSubmit(state, 'welcome');
    el.querySelector('[data-cw-off]').onclick = () => cwSubmit(state, 'welcome_off');
  }


  async function cwSubmit(state, op) {
    const err = document.getElementById('cwErr');
    err.textContent = '';
    const ids = [...state.sel];
    const n = ids.length;
    const text = (state.text || '').trim();
    if (!n) { err.textContent = 'Выберите хотя бы один канал'; return; }
    if (op === 'welcome' && !text) { err.textContent = 'Введите текст приветствия'; return; }
    if (state.busy) return;
    const where = `${n} ${plural(n, 'канале', 'каналах', 'каналах')}`;
    if (op === 'welcome_off' && !await askConfirm(`Выключить приветствие в ${where}? Новые подписчики перестанут его видеть.`)) return;
    if (op === 'welcome' && n > 1 && !await askConfirm(`Поставить это приветствие в ${where}? Прежнее приветствие в них заменится.`)) return;
    if (window._cwOpen !== state) return;
    state.busy = true;
    try {
      const body = {op, channel_ids: ids};
      if (op === 'welcome') body.text = text;
      const r = await api('/api/miniapp/channels/mass', {method: 'POST', body: JSON.stringify(body)});
      const k = r?.count ?? n;
      toast(op === 'welcome' ? `✅ Ставлю приветствие в ${k} ${plural(k, 'канале', 'каналах', 'каналах')}. Итог — в «Операциях»`
        : `✅ Выключаю приветствие в ${k} ${plural(k, 'канале', 'каналах', 'каналах')}`);
      closeModal('cwMbg');
    } catch (e) {
      err.textContent = errRu(e, 'Не удалось сохранить');
    } finally { state.busy = false; }
  }

  const pre = (ids && ids.length ? ids : (typeof CH_SEL_MODE !== 'undefined' && CH_SEL_MODE ? [...CH_SEL] : []))
    .map(String);
  const state = {items: [], sel: new Set(pre), q: '', open: !pre.length, supported: true, busy: false};
  window._cwOpen = state;
  const el = cwModal();
  el.innerHTML = '<div class="modal" role="dialog" aria-modal="true"><div class="modal-title">👋 Приветствие</div>' +
    '<p role="status">Загружаем каналы…</p></div>';
  showModal('cwMbg');
  try {
    const d = await api('/api/miniapp/channels/welcome');
    if (window._cwOpen !== state) return;
    state.items = listOf(d, 'items');
    state.supported = d?.supported !== false;
    const known = new Set(state.items.map(c => c.channel_id_text));
    for (const id of [...state.sel]) if (!known.has(id)) state.sel.delete(id);
    const texts = new Set(state.items.filter(c => state.sel.has(c.channel_id_text) && c.welcome_text)
      .map(c => c.welcome_text));
    state.text = texts.size === 1 ? [...texts][0] : '';
    cwRender(state);
  } catch (e) {
    if (window._cwOpen !== state) return;
    el.innerHTML = '<div class="modal" role="dialog" aria-modal="true">' +
      '<div class="modal-x" onclick="closeModal(\'cwMbg\')" role="button" tabindex="0" aria-label="Закрыть">✕</div>' +
      `<div class="modal-title">👋 Приветствие</div><p role="alert">${esc(errRu(e, 'Не удалось загрузить каналы'))}</p></div>`;
  }
}

