'use strict';
/* Родное «Приветствие» Telegram для каналов и групп: один текст сразу в один
   или несколько каналов (services/channel_welcome.py). Ставит аккаунт, который
   ведёт канал; подписчик видит приветствие сам, остальным оно не видно.
   Каналы выбираются в выпадающем списке с поиском; если в списке каналов уже
   отмечены каналы («☑️ Выбрать»), они приходят сюда отмеченными. */
let _cwState = null;

function _cwModal() {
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

async function openChWelcome(ids) {
  const pre = (ids && ids.length ? ids : (typeof CH_SEL_MODE !== 'undefined' && CH_SEL_MODE ? [...CH_SEL] : []))
    .map(String);
  const state = {items: [], sel: new Set(pre), q: '', open: !pre.length, supported: true, busy: false};
  _cwState = state;
  const el = _cwModal();
  el.innerHTML = '<div class="modal" role="dialog" aria-modal="true"><div class="modal-title">👋 Приветствие</div>' +
    '<p role="status">Загружаем каналы…</p></div>';
  showModal('cwMbg');
  try {
    const d = await api('/api/miniapp/channels/welcome');
    if (_cwState !== state) return;
    state.items = listOf(d, 'items');
    state.supported = d?.supported !== false;
    const known = new Set(state.items.map(c => c.channel_id_text));
    for (const id of [...state.sel]) if (!known.has(id)) state.sel.delete(id);
    const texts = new Set(state.items.filter(c => state.sel.has(c.channel_id_text) && c.welcome_text)
      .map(c => c.welcome_text));
    state.text = texts.size === 1 ? [...texts][0] : '';
    _cwRender(state);
  } catch (e) {
    if (_cwState !== state) return;
    el.innerHTML = '<div class="modal" role="dialog" aria-modal="true">' +
      '<div class="modal-x" onclick="closeModal(\'cwMbg\')" role="button" tabindex="0" aria-label="Закрыть">✕</div>' +
      `<div class="modal-title">👋 Приветствие</div><p role="alert">${esc(errRu(e, 'Не удалось загрузить каналы'))}</p></div>`;
  }
}

function _cwShown(state) {
  const q = state.q.trim().toLowerCase();
  return state.items.filter(c => !q || (c.title || '').toLowerCase().includes(q) ||
    (c.username || '').toLowerCase().includes(q.replace(/^@/, '')));
}

function _cwRender(state) {
  const el = _cwModal();
  const n = state.sel.size;
  const on = state.items.filter(c => c.welcome_on).length;
  const rows = _cwShown(state).map(c => {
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
  el.querySelector('[data-cw-toggle]').onclick = () => { state.open = !state.open; _cwRender(state); };
  const q = el.querySelector('[data-cw-q]');
  if (q) q.addEventListener('input', () => {
    state.q = q.value;
    const pos = q.selectionStart;
    _cwRender(state);
    const nq = _cwModal().querySelector('[data-cw-q]');
    nq.focus(); nq.setSelectionRange(pos, pos);
  });
  el.querySelectorAll('[data-cw-id]').forEach(box => box.addEventListener('change', () => {
    if (box.checked) state.sel.add(box.dataset.cwId); else state.sel.delete(box.dataset.cwId);
    _cwRender(state);
  }));
  const pick = (sel, fn) => { const b = el.querySelector(sel); if (b) b.onclick = () => { fn(); _cwRender(state); }; };
  pick('[data-cw-all]', () => _cwShown(state).forEach(c => state.sel.add(c.channel_id_text)));
  pick('[data-cw-none]', () => state.sel.clear());
  pick('[data-cw-on]', () => { state.sel.clear(); state.items.filter(c => c.welcome_on).forEach(c => state.sel.add(c.channel_id_text)); });
  el.querySelector('[data-cw-save]').onclick = () => _cwSubmit(state, 'welcome');
  el.querySelector('[data-cw-off]').onclick = () => _cwSubmit(state, 'welcome_off');
}

async function _cwSubmit(state, op) {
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
  if (_cwState !== state) return;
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
