// «Хранилище» как список диалогов Telegram: аватар с инициалами, имя, время,
// превью последнего сообщения, счётчик непрочитанных, закреплённые сверху,
// папки (Все / Непрочитанные / Ждут ответа / Удалённые / Архив), долгое
// нажатие — меню действий, тап по шапке переписки — карточка диалога с
// аналитикой. Решение «ждёт ли ответа» принимает сервер
// (services/vault_dialogs.py) — тот же, что шлёт напоминание в бот, поэтому
// число в уведомлении и список здесь совпадают.
//
// Классический скрипт: глобальные переменные (VAULT_FOLDER, _VAULT_COUNTS,
// _VAULT_CHATS, VAULT_INFO) объявлены в index.html, здесь только функции.

const _VAULT_FOLDER_TITLES = [
  ['all', 'Все'], ['unread', 'Непрочитанные'], ['waiting', 'Ждут ответа'],
  ['deleted', 'Удалённые'], ['archived', 'Архив'],
];

// Цвет аватара — по id, как в Telegram: один человек всегда одного цвета.
const _VAULT_AVA_COLORS = ['#e17076', '#7bc862', '#65aadd', '#a695e7', '#ee7aae', '#6ec9cb', '#faa774'];
function vaultAvatar(name, chatId, size) {
  const s = size || 48;
  const parts = String(name || '?').replace(/^@/, '').trim().split(/\s+/);
  const ini = ((parts[0] || '?')[0] + (parts[1] ? parts[1][0] : '')).toUpperCase();
  const col = _VAULT_AVA_COLORS[Math.abs(Number(chatId) || 0) % _VAULT_AVA_COLORS.length];
  return `<div class="vava" style="width:${s}px;height:${s}px;background:${col};font-size:${Math.round(s * 0.38)}px">${esc(ini)}</div>`;
}

// Время в списке — как в Telegram: сегодня часы, на этой неделе день, дальше дата.
function vaultListTime(iso) {
  if (!iso) return '';
  const d = new Date(iso), now = new Date();
  if (d.toDateString() === now.toDateString())
    return d.toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'});
  if (now - d < 6 * 86400000) return d.toLocaleDateString('ru-RU', {weekday: 'short'});
  return d.toLocaleDateString('ru-RU', {day: '2-digit', month: '2-digit', year: '2-digit'});
}

function renderVaultFolders() {
  const el = document.getElementById('vaultFolders');
  if (!el) return;
  const c = _VAULT_COUNTS || {};
  el.innerHTML = _VAULT_FOLDER_TITLES.map(([f, t]) => {
    const n = f === 'all' ? 0 : (c[f] || 0);
    if (n === 0 && (f === 'deleted' || f === 'archived') && VAULT_FOLDER !== f) return '';
    const badge = n ? ` <span class="vfold-n">${n}</span>` : '';
    return `<span class="vfold${VAULT_FOLDER === f ? ' on' : ''}" role="tab" tabindex="0" onclick="setVaultInbox('${f}')">${t}${badge}</span>`;
  }).join('');
}

function vaultRowHtml(c) {
  const time = vaultListTime(c.last_date);
  let prev = esc(c.last_preview || '');
  if (c.last_direction === 'out' && prev) prev = `<span class="vrow-you">Вы:</span> ${prev}`;
  if (c.last_deleted) prev = '🗑 ' + prev;
  const marks = (c.purchased ? '<span title="Купил">💰</span>' : '')
              + (c.muted ? '<span title="Без напоминаний">🔕</span>' : '');
  let right = '';
  if (c.unread) right = `<span class="vrow-unread${c.muted ? ' muted' : ''}">${c.unread}</span>`;
  else if (c.awaiting_reply) right = '<span class="vrow-wait" title="Ждёт ответа">⏳</span>';
  else if (c.pinned) right = '<span class="vrow-pin">📌</span>';
  const tick = c.last_direction === 'out' ? '<span class="vrow-tick">✓</span>' : '';
  return `<div class="vrow tap" data-cid="${c.chat_id}" onclick="openVaultChat(${c.chat_id})"
      oncontextmenu="event.preventDefault();openVaultRowMenu(${c.chat_id})">
    ${vaultAvatar(c.peer_name, c.chat_id)}
    <div class="vrow-body">
      <div class="vrow-top"><div class="vrow-name">${esc(c.peer_name)} ${marks}</div>
        <div class="vrow-time">${tick}${esc(time)}</div></div>
      <div class="vrow-bot"><div class="vrow-prev">${prev || '—'}</div>${right}</div>
    </div></div>`;
}

// Долгое нажатие на строке открывает меню (на телефоне contextmenu не всегда
// приходит, поэтому ещё и таймер на касании).
let _vaultPressTimer = null;
function vaultBindLongPress(root) {
  if (!root || root.dataset.lp) return;
  root.dataset.lp = '1';
  root.addEventListener('touchstart', e => {
    const row = e.target.closest('.vrow');
    if (!row) return;
    clearTimeout(_vaultPressTimer);
    _vaultPressTimer = setTimeout(() => {
      _vaultPressTimer = 'fired';
      openVaultRowMenu(Number(row.dataset.cid));
    }, 550);
  }, {passive: true});
  const cancel = () => { if (_vaultPressTimer !== 'fired') clearTimeout(_vaultPressTimer); };
  root.addEventListener('touchmove', cancel, {passive: true});
  root.addEventListener('touchend', e => {
    if (_vaultPressTimer === 'fired') { e.preventDefault(); _vaultPressTimer = null; }
    else cancel();
  });
}

function _vaultChatById(cid) {
  return (_VAULT_CHATS || []).find(c => Number(c.chat_id) === Number(cid)) || null;
}

function openVaultRowMenu(cid) {
  if (VAULT_READ_ONLY) { toast('Чужое хранилище доступно только для просмотра'); return; }
  const c = _vaultChatById(cid) || VAULT_INFO || {};
  const items = [
    [c.pinned ? '📌 Открепить' : '📌 Закрепить', `vaultChatAction(${cid},{pinned:${!c.pinned}})`],
    [c.unread ? '👁 Отметить прочитанным' : '', `vaultChatAction(${cid},{read:true})`],
    [c.awaiting_reply ? '✅ Отвечено (ответил другим путём)' : (c.handled ? '↩️ Снять «отвечено»' : ''),
     `vaultChatAction(${cid},{handled:${!c.handled}})`],
    [c.purchased ? '💰 Снять «купил»' : '💰 Купил / воспользовался услугой', `vaultChatAction(${cid},{purchased:${!c.purchased}})`],
    [c.muted ? '🔔 Напоминать о нём' : '🔕 Не напоминать о нём', `vaultChatAction(${cid},{muted:${!c.muted}})`],
    [c.archived ? '🗂 Вернуть из архива' : '🗄 В архив', `vaultChatAction(${cid},{archived:${!c.archived}})`],
    ['ℹ️ О диалоге', `openVaultDialogInfo(${cid})`],
  ].filter(i => i[0]);
  const box = document.getElementById('vaultMenuBody');
  if (!box) return;
  document.getElementById('vaultMenuTitle').textContent = c.peer_name || 'Диалог';
  box.innerHTML = items.map(([t, fn]) =>
    `<div class="vmenu-i tap" role="button" tabindex="0" onclick="closeModal('mo-vault-menu');${fn}">${t}</div>`).join('');
  showModal('mo-vault-menu');
}

async function vaultChatAction(cid, change) {
  try {
    await api(vaultPath('/api/miniapp/vault/chat/' + cid + '/state'),
              {method: 'POST', body: JSON.stringify(change)});
    const msg = change.purchased ? '💰 Отмечено: купил — напоминаний о нём не будет'
              : change.handled ? '✅ Отмечено отвеченным'
              : change.archived ? '🗄 В архиве' : change.archived === false ? '🗂 Возвращён из архива'
              : change.pinned ? '📌 Закреплён' : change.muted ? '🔕 Без напоминаний' : 'Готово';
    if (!change.read) toast(msg);
    await reloadVaultDialogs();
    if (VAULT_CHAT === cid && document.getElementById('s-vaultchat').classList.contains('active')) {
      vaultChatSubtitle();
    }
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось')); }
}

let _vaultDialogRequest = null;
function vaultDialogQuery() {
  return (document.getElementById('vaultSearch')?.value || '').trim();
}

async function reloadVaultDialogs() {
  const list = document.getElementById('vaultList');
  if (!list) return;
  const request = _vaultDialogRequest = {};
  const owner = VAULT_OWNER_ID, token = vaultSession(), folder = VAULT_FOLDER, q = vaultDialogQuery();
  const current = () => request === _vaultDialogRequest && owner === VAULT_OWNER_ID &&
    token === vaultSession() && folder === VAULT_FOLDER && q === vaultDialogQuery() &&
    list === document.getElementById('vaultList');
  try {
    const d = await api(vaultPath('/api/miniapp/vault/dialogs?folder=' + encodeURIComponent(folder)
                                  + (q.length >= 2 ? '&q=' + encodeURIComponent(q) : '')));
    if (!current()) return;
    _VAULT_COUNTS = d.counts || {};
    renderVaultChats(d.chats || []);
    return d;
  } catch (e) {
    // Existing callers show a retry option for a failed current view.
    // An older request must not replace that view with its own failure.
    if (current()) throw e;
  }
}

// Подзаголовок шапки переписки: как «был(а) недавно» в Telegram, только про дело.
function vaultChatSubtitle() {
  const el = document.getElementById('vchat-sub');
  if (!el) return;
  const c = _vaultChatById(VAULT_CHAT) || VAULT_INFO;
  if (!c) { el.textContent = ''; return; }
  const bits = [];
  if (c.awaiting_reply) bits.push('⏳ ждёт ответа');
  if (c.purchased) bits.push('💰 купил');
  if (c.archived) bits.push('в архиве');
  bits.push((c.total || 0) + ' сообщ.');
  el.textContent = bits.join(' · ');
}

function _vaultDur(mins) {
  if (mins == null) return '—';
  if (mins < 1) return 'меньше минуты';
  if (mins < 60) return Math.round(mins) + ' мин';
  if (mins < 1440) return (mins / 60).toFixed(1).replace('.', ',') + ' ч';
  return (mins / 1440).toFixed(1).replace('.', ',') + ' дн';
}

let _vaultInfoRequest = null;
function vaultInfoCurrent(request, cid) {
  return !!request && request === _vaultInfoRequest && request.cid === String(cid) &&
    request.owner === VAULT_OWNER_ID && request.token === vaultSession() &&
    request.box === document.getElementById('vaultInfoBody') &&
    !!document.getElementById('mo-vault-info')?.classList.contains('show');
}
async function openVaultDialogInfo(cid) {
  cid = cid || VAULT_CHAT;
  const box = document.getElementById('vaultInfoBody');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  showModal('mo-vault-info');
  const request = _vaultInfoRequest = {owner:VAULT_OWNER_ID, token:vaultSession(),
                                       cid:String(cid), box, ready:false};
  const current = () => vaultInfoCurrent(request, cid);
  try {
    const i = await api(vaultPath('/api/miniapp/vault/chat/' + cid + '/info'));
    if (!current()) return;
    if (String(VAULT_CHAT) === String(cid)) VAULT_INFO = i;
    const when = s => dt(s, '', '—');
    const cell = (v, l) => `<div class="vinfo-c"><div class="vinfo-v">${v}</div><div class="vinfo-l">${l}</div></div>`;
    const media = (i.media_by_type || []).map(m => `${esc(m.label)} ${m.count}`).join(' · ');
    const ct = i.contact;
    const crm = ct ? [ct.funnel_label ? 'воронка: ' + esc(ct.funnel_label) : '',
                      ct.orders_paid ? 'оплаченных заказов: ' + ct.orders_paid : ''].filter(Boolean).join(' · ') : '';
    const ro = VAULT_READ_ONLY;
    const act = (on, t, ch) => ro ? '' :
      `<button class="btn btn-s${on ? ' on' : ''}" style="font-size:var(--fs-sm);padding:8px 6px" onclick="vaultInfoAction(${cid},${ch})">${t}</button>`;
    box.innerHTML = `
      <div style="display:flex;align-items:center;gap:12px;margin-bottom:12px">
        ${vaultAvatar(i.peer_name, i.chat_id || cid, 56)}
        <div><div style="font-size:17px;font-weight:700">${esc(i.peer_name || 'Диалог')}</div>
          <div style="font-size:var(--fs-md);color:var(--hint)">${i.peer_username ? '@' + esc(i.peer_username)
            : 'id ' + (i.chat_id || cid)}</div></div>
      </div>
      <div class="vinfo-grid">
        ${cell(num(i.total), 'сообщений')}${cell(num(i.incoming), 'от собеседника')}
        ${cell(num(i.outgoing), 'ваших')}${cell(num(i.active_days), 'активных дней')}
        ${cell(_vaultDur(i.owner_reply_median_min), 'ваш ответ, медиана')}
        ${cell(_vaultDur(i.peer_reply_median_min), 'ответ собеседника')}
        ${cell(num(i.last_7d), 'за 7 дней')}${cell(num(i.last_30d), 'за 30 дней')}
      </div>
      <div class="vinfo-rows">
        <div><span>Начало диалога</span><b>${when(i.first_date)}</b></div>
        <div><span>Последнее сообщение</span><b>${when(i.last_date)}</b></div>
        <div><span>Последний ваш ответ</span><b>${when(i.last_out)}</b></div>
        ${i.deleted_by_peer ? `<div><span>Удалено собеседником</span><b>${i.deleted_by_peer}</b></div>` : ''}
        ${i.edited ? `<div><span>Изменено</span><b>${i.edited}</b></div>` : ''}
        ${media ? `<div><span>Вложения</span><b>${media}</b></div>` : ''}
        ${crm ? `<div><span>Контакт</span><b>${crm}</b></div>` : ''}
      </div>
      ${ro ? '' : `<div class="vinfo-acts">
        ${act(i.handled, i.handled ? '↩️ Снять «отвечено»' : '✅ Отвечено', `{handled:${!i.handled}}`)}
        ${act(i.purchased, i.purchased ? '💰 Не купил' : '💰 Купил', `{purchased:${!i.purchased}}`)}
        ${act(i.pinned, i.pinned ? '📌 Открепить' : '📌 Закрепить', `{pinned:${!i.pinned}}`)}
        ${act(i.muted, i.muted ? '🔔 Напоминать' : '🔕 Не напоминать', `{muted:${!i.muted}}`)}
        ${act(i.archived, i.archived ? '🗂 Из архива' : '🗄 В архив', `{archived:${!i.archived}}`)}
        <button class="btn btn-s" style="font-size:var(--fs-sm);padding:8px 6px" onclick="downloadVaultExport('html', ${cid})">⬇️ Экспорт</button>
      </div>
      <label style="display:block;font-size:var(--fs-sm);color:var(--hint);margin:12px 0 4px">📝 Заметка к диалогу</label>
      <textarea id="vaultNote" class="inp" rows="2" style="margin:0" placeholder="Что важно помнить про этого человека">${esc(i.note || '')}</textarea>
      <button class="btn btn-s" style="width:100%;margin-top:6px;font-size:var(--fs-sm)" onclick="saveVaultNote(${cid})">Сохранить заметку</button>`}
      ${i.peer_username ? `<a class="btn btn-s" style="display:block;width:100%;margin-top:10px;font-size:var(--fs-sm);text-align:center;text-decoration:none" href="https://t.me/${esc(i.peer_username)}" target="_blank">✈️ Открыть в Telegram</a>` : ''}
      <div style="font-size:var(--fs-xs);color:var(--hint);margin-top:10px">${i.awaiting_reply ? '⏳ Ждёт вашего ответа с ' + when(i.waiting_since) : 'Ответа не ждёт'}</div>`;
    request.ready = true;
  } catch (e) { if (current()) box.innerHTML = errHtml(errRu(e), 'openVaultDialogInfo(' + cid + ')'); }
}

async function vaultInfoAction(cid, change) {
  const request = _vaultInfoRequest;
  if (!request?.ready || VAULT_READ_ONLY || !vaultInfoCurrent(request, cid)) return;
  await vaultChatAction(cid, change);
  if (vaultInfoCurrent(request, cid)) openVaultDialogInfo(cid);
}

async function saveVaultNote(cid) {
  const request = _vaultInfoRequest;
  const field = document.getElementById('vaultNote');
  if (!field || !request?.ready || VAULT_READ_ONLY || !vaultInfoCurrent(request, cid)) return;
  const value = field.value;
  const current = () => vaultInfoCurrent(request, cid) && !VAULT_READ_ONLY &&
    document.getElementById('vaultNote') === field && field.value === value;
  try {
    await api(vaultPath('/api/miniapp/vault/chat/' + cid + '/state'),
              {method: 'POST', body: JSON.stringify({note: value})});
    if (current()) toast('📝 Заметка сохранена');
  } catch (e) {
    if (current()) toast('⚠️ ' + errRu(e, 'Не сохранено'));
  }
}

// Разделитель дат между сообщениями — «9 ноября», как в Telegram.
function vaultDaySep(iso) {
  if (!iso) return '';
  const d = new Date(iso), now = new Date();
  const t = d.toDateString() === now.toDateString() ? 'Сегодня'
          : d.toLocaleDateString('ru-RU', {day: 'numeric', month: 'long',
              year: d.getFullYear() === now.getFullYear() ? undefined : 'numeric'});
  return `<div class="vday"><span>${esc(t)}</span></div>`;
}

function vaultBubblesHtml(msgs, prevIso) {
  let last = prevIso ? new Date(prevIso).toDateString() : null;
  return msgs.map(m => {
    const day = m.date ? new Date(m.date).toDateString() : null;
    const sep = day && day !== last ? vaultDaySep(m.date) : '';
    if (day) last = day;
    return sep + vaultBubble(m);
  }).join('');
}

// Папка «Непрочитанные»: одна кнопка вместо долгого нажатия на каждом чате.
// Отмечаем по одному тем же запросом, что и меню строки, — сервер ничего
// нового не знает, а если часть не прошла, остальные уже прочитаны.
function vaultReadAllBar(chats) {
  if (VAULT_READ_ONLY) return '';
  // «Ждут ответа»: ответили другим путём (звонок, другой чат) — разом снять
  // всех, а не долгим нажатием на каждом. Обратимо: «Снять отвечено» в меню.
  if (VAULT_FOLDER === 'waiting') {
    const w = (chats || []).filter(c => c.awaiting_reply).length;
    return w ? `<div class="vread-all"><button class="btn btn-s" onclick="vaultHandleAll()">✅ Отметить все отвеченными (${w})</button></div>` : '';
  }
  if (VAULT_FOLDER !== 'unread') return '';
  const n = (chats || []).filter(c => c.unread).length;
  if (!n) return '';
  return `<div class="vread-all"><button class="btn btn-s" onclick="vaultReadAll()">👁 Прочитать все (${n})</button></div>`;
}

async function vaultReadAll() {
  const ids = (_VAULT_CHATS || []).filter(c => c.unread).map(c => c.chat_id);
  if (!ids.length) return;
  let ok = 0, bad = 0;
  for (const cid of ids) {
    try {
      await api(vaultPath('/api/miniapp/vault/chat/' + cid + '/state'),
                {method: 'POST', body: JSON.stringify({read: true})});
      ok++;
    } catch (e) { bad++; }
  }
  toast(bad ? `👁 Прочитано: ${ok}, не получилось: ${bad}` : `👁 Прочитано: ${ok}`);
  try { await reloadVaultDialogs(); } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось обновить список')); }
}

async function vaultHandleAll() {
  const ids = (_VAULT_CHATS || []).filter(c => c.awaiting_reply).map(c => c.chat_id);
  if (!ids.length) return;
  if (!await askConfirm(`Отметить отвеченными ${ids.length} ${plural(ids.length, 'диалог', 'диалога', 'диалогов')}? Напоминаний о них не будет, пока человек не напишет снова. Снять отметку можно в меню диалога.`)) return;
  let ok = 0, bad = 0;
  for (const cid of ids) {
    try {
      await api(vaultPath('/api/miniapp/vault/chat/' + cid + '/state'),
                {method: 'POST', body: JSON.stringify({handled: true})});
      ok++;
    } catch (e) { bad++; }
  }
  toast(bad ? `✅ Отмечено: ${ok}, не получилось: ${bad}` : `✅ Отмечено отвеченными: ${ok}`);
  try { await reloadVaultDialogs(); } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось обновить список')); }
}

// Telegram-native inference is external. Retain an honest entry point without
// reading a draft, invoking the backend or offering a synthetic preview.
function telegramAiControls(context) {
  return `<div id="${context}TgAi"><button class="btn btn-s" onclick="telegramAiOpen('${context}')">✨ Telegram ИИ</button></div>`;
}
function telegramAiOpen(context) {
  if (context !== 'vault' && context !== 'inbox') return;
  if (context === 'vault' && VAULT_READ_ONLY) { toast('Чужое хранилище доступно только для просмотра'); return; }
  const host = context === 'vault' ? document.getElementById('vaultTgAi') : _ibEl('inboxTgAi');
  if (!host) return;
  host.innerHTML = '<div role="status" style="font-size:var(--fs-sm);color:var(--hint);padding:6px">Telegram ИИ недоступен: локальная модель не подключена. Внешняя передача запрещена. Черновик можно редактировать вручную.</div>';
}

// Вызывается после показа существующего редактора ответа в Хранилище.
function liveDictationMountVault() {
  const editor = document.getElementById('vchatInput');
  const old = document.getElementById('vaultDictation');
  if (old) old.remove();
  if (!editor || VAULT_READ_ONLY || !VAULT_CAN_REPLY || typeof liveDictationControls !== 'function') return;
  const composer = document.getElementById('vchatComposer');
  if (composer) composer.insertAdjacentHTML('beforebegin', liveDictationControls('vault'));
}

// Drafts live in this Mini App tab only. Never put private text in localStorage.
let _vaultChatView = null, _vaultDraftToken = null;
const _vaultDrafts = new Map(), _vaultSending = new Set();
function vaultSession() { return tg.initData || TK; }
function vaultViewCurrent(view) {
  return !!view && view === _vaultChatView && view.owner === VAULT_OWNER_ID &&
    view.token === vaultSession() && view.chat === String(VAULT_CHAT) &&
    !!document.getElementById('s-vaultchat')?.classList.contains('show');
}
function vaultDraftKey(view) {
  if (_vaultDraftToken !== vaultSession()) {
    _vaultDraftToken = vaultSession();
    _vaultDrafts.clear();
    _vaultSending.clear();
  }
  return vaultViewCurrent(view) && VAULT_CAN_REPLY && !VAULT_READ_ONLY
    ? JSON.stringify([view.owner, view.chat]) : null;
}
function vaultRememberDraft(key, value) {
  if (!value) { _vaultDrafts.delete(key); return; }
  let draft = _vaultDrafts.get(key);
  if (draft?.value !== value) {
    draft = {value};
    _vaultDrafts.set(key, draft);
  }
  return draft;
}

async function openVaultChat(chatId) {
  if (typeof liveDictationCancel === 'function') liveDictationCancel();
  closeVaultMedia();
  VAULT_CHAT = chatId;
  const view = _vaultChatView = {owner:VAULT_OWNER_ID, token:vaultSession(), chat:String(chatId)};
  VAULT_FILTER = 'all';
  document.querySelectorAll('#s-vaultchat .vfilter').forEach(e => e.classList.toggle('on', e.dataset.f === 'all'));
  txt('vchat-title', esc(VAULT_NAMES[chatId] || 'Диалог'));
  { const av = document.getElementById('vchat-ava'); if (av) av.innerHTML = vaultAvatar(VAULT_NAMES[chatId] || '?', chatId, 34); }
  VAULT_INFO = null;
  vaultChatSubtitle();
  push('s-vaultchat');
  const key = vaultDraftKey(view);
  const input = document.getElementById('vchatInput');
  input.value = key ? _vaultDrafts.get(key)?.value || '' : '';
  input.disabled = !!key && _vaultSending.has(key);
  input.oninput = () => { if (key && vaultViewCurrent(view)) vaultRememberDraft(key, input.value); autoGrowInput(input); };
  autoGrowInput(input);
  // Открыли — значит прочитали: счётчик непрочитанных гаснет, как в Telegram.
  // Чужое хранилище администратор смотрит без отметок.
  if (!VAULT_READ_ONLY) {
    api(vaultPath('/api/miniapp/vault/chat/'+chatId+'/state'), {method:'POST', body: JSON.stringify({read:true})})
      .then(() => { if (!vaultViewCurrent(view)) return; const c = _vaultChatById(chatId); if (c) { c.unread = 0; renderVaultChats(_VAULT_CHATS); } })
      .catch(() => {});
  }
  const aiPanel = document.getElementById('vaultTgAi');
  if (aiPanel) { aiPanel.innerHTML = VAULT_READ_ONLY ? '' : '<button class="btn btn-s" onclick="telegramAiOpen(\'vault\')">✨ Telegram ИИ</button>'; }
  const comp = document.getElementById('vchatComposer');
  comp.style.display = key ? 'flex' : 'none';
  if (typeof liveDictationMountVault === 'function') liveDictationMountVault();
  if (typeof vaultQuickReplies === 'function') vaultQuickReplies();
  await reloadVaultChat();
}

// Хвост запроса среза. Срезы «только медиа/удалённые/изменённые» —
// булевы (`media_only=1`), а направление у сервера принимает ЗНАЧЕНИЕ
// (`direction=in|out`): собранный одной формулой `f+'=1'` он дал бы
// `in=1`, то есть параметр, которого ручка не знает, и срез молча
// показывал бы всё подряд.
function vaultFilterQS() {
  if (VAULT_FILTER === 'all') return '';
  if (VAULT_FILTER === 'in' || VAULT_FILTER === 'out') return 'direction=' + VAULT_FILTER;
  return VAULT_FILTER + '=1';
}

function setVaultFilter(f) {
  VAULT_FILTER = f;
  document.querySelectorAll('#s-vaultchat .vfilter').forEach(e => e.classList.toggle('on', e.dataset.f === f));
  reloadVaultChat();
}

// Сколько последних сообщений уже показано: offset = шаг назад по истории.
// Раньше грузились ПЕРВЫЕ 200 с начала архива и прокручивались в конец — в
// длинном чате это выглядело как весь чат, а свежие сообщения были недоступны.
let VAULT_CHAT_OFFSET = 0, _vaultHistory = null, _vaultOlder = null;

async function reloadVaultChat() {
  const view = _vaultChatView;
  if (!vaultViewCurrent(view)) return;
  const request = _vaultHistory = {};
  _vaultOlder = null;
  VAULT_CHAT_OFFSET = 0;
  const body = document.getElementById('vchatBody');
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const qs = vaultFilterQS() ? ('?' + vaultFilterQS()) : '';
    const d = await api(vaultPath('/api/miniapp/vault/chat/'+VAULT_CHAT+'/messages'+qs));
    if (request !== _vaultHistory || !vaultViewCurrent(view)) return;
    const msgs = d.messages || [];
    if (!msgs.length) {
      // Под срезом «пусто» и «в чате ничего нет» — разные вещи: человек включил
      // «только избранное», увидел «нет сохранённых сообщений» и решил, что
      // архив пуст, хотя в нём тысяча сообщений без звёздочки.
      body.innerHTML = VAULT_FILTER !== 'all'
        ? empty('🔍','По этому срезу пусто','Сообщения в чате есть — снимите срез, чтобы их увидеть',
                {label:'Показать все', fn:"setVaultFilter('all')"})
        : empty('💾','Нет сохранённых сообщений','Сообщения появятся здесь, когда бот их сохранит');
      return;
    }
    VAULT_CHAT_OFFSET = msgs.length;
    const older = d.has_more
      ? `<div id="vchatMore" style="text-align:center;padding:8px"><button class="btn btn-s" style="font-size:var(--fs-sm)" onclick="loadOlderVaultMessages()">↑ Показать более ранние</button></div>`
      : '';
    body.innerHTML = older + vaultBubblesHtml(msgs);
    body.scrollTop = body.scrollHeight;
  } catch(e) { if (request === _vaultHistory && vaultViewCurrent(view)) body.innerHTML = errHtml(errRu(e),'reloadVaultChat()'); }
}

async function loadOlderVaultMessages() {
  const view = _vaultChatView, history = _vaultHistory;
  if (_vaultOlder || !vaultViewCurrent(view)) return;
  const body = document.getElementById('vchatBody');
  const more = document.getElementById('vchatMore');
  if (!more) return;
  const request = _vaultOlder = {};
  more.innerHTML = 'Загружаю…';
  try {
    const base = vaultFilterQS() ? ('?' + vaultFilterQS() + '&') : '?';
    const d = await api(vaultPath('/api/miniapp/vault/chat/'+VAULT_CHAT+'/messages'+base+'offset='+VAULT_CHAT_OFFSET));
    if (history !== _vaultHistory || !vaultViewCurrent(view)) return;
    const msgs = d.messages || [];
    VAULT_CHAT_OFFSET += msgs.length;
    // Сохраняем позицию прокрутки: иначе дозагрузка «прыгает» под пальцем.
    const before = body.scrollHeight;
    const olderBtn = d.has_more
      ? `<div id="vchatMore" style="text-align:center;padding:8px"><button class="btn btn-s" style="font-size:var(--fs-sm)" onclick="loadOlderVaultMessages()">↑ Показать более ранние</button></div>`
      : '<div style="text-align:center;padding:8px;font-size:var(--fs-sm);color:var(--hint)">Начало переписки</div>';
    if (more) more.outerHTML = olderBtn + vaultBubblesHtml(msgs);
    body.scrollTop += body.scrollHeight - before;
  } catch(e) {
    if (history === _vaultHistory && vaultViewCurrent(view)) more.innerHTML = errHtml(errRu(e), 'loadOlderVaultMessages()');
  } finally { if (_vaultOlder === request) _vaultOlder = null; }
}

async function openVaultMedia(msgId) {
  const ov = document.getElementById('vmediaOverlay');
  const view = _vaultChatView;
  if (!ov || !vaultViewCurrent(view)) return;
  closeVaultMedia();
  const id = ++_vaultMediaRequest;
  const current = () => id === _vaultMediaRequest && vaultViewCurrent(view);
  ov.style.display = 'flex';
  ov.onclick = e => { if (e.target === ov) closeVaultMedia(); };
  ov.innerHTML = '<div style="color:#fff;font-size:var(--fs-base)">⏳ Загружаю вложение…</div>';
  try {
    const r = await fetchT(vaultPath('/api/miniapp/vault/media/' + VAULT_CHAT + '/' + msgId),
                           { headers: { 'Authorization': 'Bearer ' + TK } });
    if (!current()) return;
    if (!r.ok) {
      let msg = 'Не удалось получить файл';
      try { const j = await r.json(); msg = j.message || j.error || msg; } catch(_) {}
      if (!current()) return;
      ov.innerHTML = `<div style="color:#fff;font-size:var(--fs-base);text-align:center;max-width:80%">
          ${esc(msg)}<div style="margin-top:14px"><button class="btn btn-s" onclick="closeVaultMedia()">Закрыть</button></div></div>`;
      return;
    }
    const type = (r.headers.get('Content-Type') || '').split(';')[0];
    const blob = await r.blob();
    if (!current()) return;
    const url = URL.createObjectURL(blob);
    VAULT_MEDIA_URL = url;
    let view;
    if (type.startsWith('image/')) {
      view = `<img src="${url}" alt="Вложение из переписки" style="max-width:100%;max-height:78vh;border-radius:10px">`;
    } else if (type.startsWith('video/')) {
      view = `<video src="${url}" controls autoplay style="max-width:100%;max-height:78vh;border-radius:10px"></video>`;
    } else if (type.startsWith('audio/')) {
      view = `<audio src="${url}" controls autoplay style="width:100%"></audio>`;
    } else {
      view = `<div style="color:#fff;font-size:var(--fs-base);text-align:center">Файл готов к сохранению</div>`;
    }
    ov.innerHTML = `<div style="max-width:100%;text-align:center">
        ${view}
        <div style="margin-top:12px;display:flex;gap:8px;justify-content:center">
          <a class="btn btn-p" style="padding:8px 16px;font-size:var(--fs-md);text-decoration:none" href="${url}" download>⬇️ Сохранить</a>
          <button class="btn btn-s" style="padding:8px 16px;font-size:var(--fs-md)" onclick="closeVaultMedia()">Закрыть</button>
        </div></div>`;
  } catch(e) {
    if (!current()) return;
    ov.innerHTML = `<div style="color:#fff;font-size:var(--fs-base);text-align:center">${esc(errRu(e,'Ошибка загрузки'))}
        <div style="margin-top:14px"><button class="btn btn-s" onclick="closeVaultMedia()">Закрыть</button></div></div>`;
  }
}
let VAULT_MEDIA_URL = null, _vaultMediaRequest = 0;
function closeVaultMedia() {
  _vaultMediaRequest++;
  const ov = document.getElementById('vmediaOverlay');
  if (ov) { ov.style.display = 'none'; ov.innerHTML = ''; }
  // Освобождаем blob: иначе каждый просмотр держит файл в памяти вкладки.
  if (VAULT_MEDIA_URL) { try { URL.revokeObjectURL(VAULT_MEDIA_URL); } catch(_) {} VAULT_MEDIA_URL = null; }
}

async function sendVaultReply() {
  const view = _vaultChatView, key = vaultDraftKey(view);
  const inp = document.getElementById('vchatInput');
  const text = inp.value.trim();
  if (!key || !text || _vaultSending.has(key)) return;
  const draft = vaultRememberDraft(key, inp.value);
  _vaultSending.add(key);
  inp.disabled = true;
  try {
    await api(vaultPath('/api/miniapp/vault/chat/'+view.chat+'/reply'), {method:'POST', body:JSON.stringify({text})});
    if (view.token !== vaultSession()) return;
    if (_vaultDrafts.get(key) === draft) {
      _vaultDrafts.delete(key);
      if (vaultDraftKey(_vaultChatView) === key && inp.value === draft.value) {
        inp.value = '';
        autoGrowInput(inp);
      }
    }
    if (vaultDraftKey(_vaultChatView) === key) {
      reloadVaultChat();
      reloadVaultDialogs().then(() => { if (vaultViewCurrent(view)) vaultChatSubtitle(); }).catch(() => {});
    }
  } catch(e) {
    if (view.token === vaultSession()) toast('⚠️ '+errRu(e,'Не отправлено'));
  } finally {
    if (view.token === vaultSession()) {
      _vaultSending.delete(key);
      if (vaultDraftKey(_vaultChatView) === key) inp.disabled = false;
    }
  }
}

function vaultAnalyticsBound(view) {
  return !!TK && view?.owner === VAULT_OWNER_ID && view.scope === _editorScope &&
    view.scope.token === TK && view.scope.proof &&
    view.scope.proof === _deviceProof && view.scope.proof === _editorProof();
}
function vaultAnalyticsRetire() {
  const el = document.getElementById('vaultAnalytics');
  if (el && !vaultAnalyticsBound(el._vaultView)) {
    el._vaultView = null;
    el.innerHTML = '';
  }
}
function vaultAnalyticsCurrent(el, view) {
  return vaultAnalyticsBound(view) && el?._vaultView === view &&
    el === document.getElementById('vaultAnalytics') &&
    !!document.getElementById('s-vault')?.classList.contains('show');
}
function vaultAnalyticsOpenChat(cid) {
  const el = document.getElementById('vaultAnalytics');
  if (vaultAnalyticsCurrent(el, el?._vaultView)) openVaultChat(cid);
  else vaultAnalyticsRetire();
}
document.addEventListener('visibilitychange', vaultAnalyticsRetire);
for (const event of ['storage','focus','pageshow']) window.addEventListener(event,vaultAnalyticsRetire);
try { tg.onEvent('activated', vaultAnalyticsRetire); } catch (_) {}

// Аналитика диалогов Хранилища — вспомогательная, fail-open (не мешает списку).
async function loadVaultAnalytics() {
  const el = document.getElementById('vaultAnalytics'), view = el?._vaultView;
  if (!view?.ready || !vaultAnalyticsCurrent(el, view)) return;
  const read = view.read = {};
  const current = () => vaultAnalyticsCurrent(el, view) && view.read === read;
  el.innerHTML = '';
  try {
    const a = await api(vaultPath('/api/miniapp/vault/analytics'), {editorScope:view.scope,editorActive:current});
    if (!current()) return;
    if (!a || !a.total) { el.innerHTML = ''; return; }
    const rr = a.reply_rate_pct != null ? a.reply_rate_pct + '%' : '—';
    const mr = a.median_response_min != null
      ? (a.median_response_min < 60 ? Math.round(a.median_response_min) + ' мин'
          : (a.median_response_min / 60).toFixed(1).replace('.',',') + ' ч')
      : '—';
    const bh = a.busiest_hour != null ? a.busiest_hour + ':00' : '—';
    const cell = (v, l) => `<div style="flex:1;text-align:center">
        <div style="font-size:16px;font-weight:700">${v}</div>
        <div style="font-size:var(--fs-xs);color:var(--hint)">${l}</div></div>`;
    const un = a.unanswered_dialogs || 0;
    const unRow = un > 0
      ? `<div style="margin-top:6px;font-size:var(--fs-sm);color:var(--amber,#f59e0b);text-align:center">⚠ ${un} ${plural(un,'диалог','диалога','диалогов')} без ответа</div>`
      : '';
    const peers = (a.top_peers || []).slice(0, 3);
    const peersRow = peers.length
      ? `<div style="margin-top:6px;font-size:var(--fs-xs);color:var(--hint)">Активные собеседники:</div>`
        + peers.map(p => `<div class="row tap" style="padding:6px 8px" onclick="vaultAnalyticsOpenChat(${p.chat_id})">
             <div style="flex:1;font-size:var(--fs-md)">${esc(p.name || ('#'+p.chat_id))}</div>
             <div style="font-size:var(--fs-sm);color:var(--hint)">${p.count} сообщ.</div></div>`).join('')
      : '';
    el.innerHTML = `<div style="display:flex;gap:6px;background:var(--bg2);border-radius:12px;padding:10px 6px">
        ${cell(a.dialogs || 0, 'диалогов')}
        ${cell(rr, 'ответили')}
        ${cell(mr, 'медиана ответа')}
        ${cell(bh, 'час пик')}
      </div>${unRow}${peersRow}`;
  } catch (e) {
    if (current()) el.innerHTML = errHtml(errRu(e, 'Сводка переписок не загрузилась'),
                                          retryCall('loadVaultAnalytics'));
  }
}
