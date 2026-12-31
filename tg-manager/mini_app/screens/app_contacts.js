'use strict';
/* Контакты: единый хаб, действия по контакту, сохранённые сегменты, сегмент из фразы, сенсор намерений, типы связей.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Unified Contacts Hub ────────────────────────────────────────
function toggleGenderFilter(g, el) {
  CONTACT_GENDER = (CONTACT_GENDER === g) ? null : g;
  document.querySelectorAll('.contact-gender').forEach(x=>x.classList.toggle('on', x.dataset.g===CONTACT_GENDER));
  loadContacts();
}

function toggleStageFilter(s, el) {
  CONTACT_STAGE = (CONTACT_STAGE === s) ? null : s;
  document.querySelectorAll('.contact-stage').forEach(x=>x.classList.toggle('on', x.dataset.s===CONTACT_STAGE));
  loadContacts();
}

function toggleSegmentWhole() {
  SEGMENT_WHOLE = !SEGMENT_WHOLE;
  const el = document.getElementById('contactWholeToggle');
  if (el) { el.textContent = SEGMENT_WHOLE ? '✓ весь срез' : 'весь срез'; el.style.fontWeight = SEGMENT_WHOLE?'700':'400'; }
}

// Фильтры текущего среза — ОДИН источник правды для списка и действия по срезу.
function _currentSegmentFilters() {
  // Один сборщик на список и на действие: собственный перечень осей здесь
  // отставал от списка молча. Он не знал про «📱 Телефон», «С ником», группу и
  // аккаунт — и действие по «всему срезу» уходило по ВСЕМУ справочнику, хотя на
  // экране был виден узкий срез. Имена ключей — те же, что разбирает сервер
  // (services/contacts_hub/segments.segment_filters).
  const f = Object.fromEntries(contactFilterParams());
  // «Личные» в срез массового действия не превращаются НИКОГДА: смысл пометки
  // в том, что человек вне рассылок и инвайтов. Этот срез — для просмотра и
  // снятия пометки, и действие по нему отбивается явно (_segmentTargetInit).
  delete f.excluded_only;
  return f;
}

function openContacts() { CONTACT_SEGMENT = null; push('s-contacts'); txt('contactsList',_spinnerHtml); loadContacts(); loadContactStats(); }

async function changeVaultOwner(select) {
  const ownerId = Number(select && select.value);
  if (!Number.isSafeInteger(ownerId) || ownerId <= 0 || ownerId === VAULT_OWNER_ID) return;
  VAULT_OWNER_ID = ownerId;
  VAULT_NAMES = {};
  _VAULT_CHATS = [];
  VAULT_CHAT = VAULT_INFO = null;
  VAULT_CAN_REPLY = false;
  await openVault(true);
}

async function setVaultInbox(f) {
  VAULT_FOLDER = f;
  renderVaultFolders();
  txt('vaultList',_spinnerHtml);
  try { await reloadVaultDialogs(); }
  catch(e) { txt('vaultList', errHtml(errRu(e), "setVaultInbox('"+f+"')")); }
}

// Список диалогов как в Telegram (строки — vaultRowHtml в screens/vault_dialogs.js).
// Порядок и «ждёт ли ответа» решает сервер: закреплённые сверху, дальше по
// свежести; в папке «Ждут ответа» — дольше всех ждущий первым.
function renderVaultChats(list) {
  _VAULT_CHATS = list || [];
  renderVaultFolders();
  { const cntEl = document.getElementById('vaultCnt'); if (cntEl) cntEl.textContent = _VAULT_COUNTS.all ? (_VAULT_COUNTS.all+' чат.') : ''; }
  _VAULT_CHATS.forEach(c => { VAULT_NAMES[c.chat_id] = c.peer_name; });
  if (!_VAULT_CHATS.length) {
    const q = ((document.getElementById('vaultSearch')||{}).value||'').trim();
    const msg = q ? ['🔍','Диалогов не найдено','Ищем и по тексту сообщений — смотрите ниже']
      : VAULT_FOLDER === 'waiting' ? ['✅','Все отвечено','Нет диалогов, ждущих ответа']
      : VAULT_FOLDER === 'unread' ? ['👁','Всё прочитано','Новых входящих нет']
      : VAULT_FOLDER === 'archived' ? ['🗄','Архив пуст','Удерживайте диалог, чтобы убрать его в архив']
      : VAULT_FOLDER === 'deleted' ? ['🗑','Удалённых нет','Здесь появятся чаты, где собеседник что-то удалил']
      : ['🗄','Архив пуст','Подключите бота к бизнес-аккаунту — и переписка начнёт сохраняться'];
    txt('vaultList', empty(msg[0], msg[1], msg[2]));
    return;
  }
  txt('vaultList', vaultReadAllBar(_VAULT_CHATS) + _VAULT_CHATS.map(vaultRowHtml).join(''));
  vaultBindLongPress(document.getElementById('vaultList'));
}

function fmtBytes(n) {
  n = Number(n)||0;
  if (n < 1024) return n + ' Б';
  if (n < 1024*1024) return Math.round(n/1024) + ' КБ';
  return (n/1024/1024).toFixed(1).replace('.',',') + ' МБ';
}

// Файл тянем авторизованным запросом и показываем прямо в приложении: прямая
// ссылка Telegram содержит токен бота, а наш эндпоинт требует Bearer — простой
// ссылкой его не открыть. Картинки/видео/голосовые смотрим на месте, остальное
// отдаём файлом.
// Строка вложения вынесена из vaultBubble: та должна оставаться компактной,
// иначе теряется из виду экранирование текста сообщения. Вложение теперь
// кликабельно — раньше была только подпись «📷 Фото», а файла не отдавал ни
// один экран, и для удалённых собеседником сообщений хранилище было пустым.
function vaultMediaLine(m) {
  if (!m.media_label) return '';
  const size = m.media_size ? ' · ' + fmtBytes(m.media_size) : '';
  const label = esc(m.media_label) + (m.media_name ? ' · ' + esc(m.media_name) : '') + size;
  return m.has_media
    ? `<div class="tap link-tap" onclick="openVaultMedia(${m.msg_id})" style="opacity:.95;font-size:var(--fs-sm);margin-bottom:2px;text-decoration:underline">${label} ↗</div>`
    : `<div style="opacity:.85;font-size:var(--fs-sm);margin-bottom:2px">${label}</div>`;
}

function vaultBubble(m) {
  const out = m.direction === 'out';
  const media = vaultMediaLine(m);
  const text = m.text ? `<div style="white-space:pre-wrap;word-break:break-word${m.deleted?';text-decoration:line-through;opacity:.6':''}">${esc(m.text)}</div>` : '';
  const time = m.date ? dt(m.date, {hour:'2-digit', minute:'2-digit'}) : '';
  const marks = [m.edited?'✏️ изменено':'', m.deleted?'🗑 удалено':''].filter(Boolean).join(' · ');
  const markHtml = marks ? `<div style="font-size:var(--fs-xs);color:${m.deleted?'var(--red)':'var(--hint)'};margin-top:2px">${marks}</div>` : '';
  return `<div style="display:flex;${out?'justify-content:flex-end':''}">
    <div style="max-width:82%;padding:8px 12px;border-radius:14px;font-size:var(--fs-base);${out?'background:var(--bubble-out);color:var(--text);border-bottom-right-radius:4px':'background:var(--bubble-in);color:var(--text);border-bottom-left-radius:4px'}">
      ${media}${text||(m.media_label?'':'<i style="opacity:.5">пустое</i>')}${markHtml}
      <div style="font-size:var(--fs-xs);opacity:.5;margin-top:3px;text-align:right">${m.edited?'изм. ':''}${time}${out?' ✓':''}</div>
    </div></div>`;
}

function vaultSearchDebounced() {
  clearTimeout(_vaultSearchTimer);
  _vaultSearchTimer = setTimeout(vaultDoSearch, 350);
}

async function vaultDoSearch() {
  const q = (document.getElementById('vaultSearch').value||'').trim();
  if (q.length < 2) { await reloadVaultDialogs(); return; }
  txt('vaultList',_spinnerHtml);
  try {
    // Сначала диалоги по имени/нику/заметке — как поиск чатов в Telegram,
    // ниже — совпадения в тексте сообщений.
    const dd = await api(vaultPath('/api/miniapp/vault/dialogs?folder=all&q='+encodeURIComponent(q)));
    const dlg = dd.chats || [];
    const dlgHtml = dlg.length
      ? '<div class="field-note" style="padding:6px 2px">Диалоги</div>' + dlg.slice(0, 20).map(vaultRowHtml).join('')
        + '<div class="field-note" style="padding:10px 2px 6px">Сообщения</div>'
      : '';
    dlg.forEach(c => { VAULT_NAMES[c.chat_id] = c.peer_name; });
    const d = await api(vaultPath('/api/miniapp/vault/search?q='+encodeURIComponent(q)));
    const res = d.results || [];
    // Архив мог быть просмотрен не до конца — тогда «ничего не найдено» неправда.
    const partial = d.complete === false;
    const scanNote = partial
      ? `<div class="field-note" style="padding:6px 2px">Просмотрено ${num(d.scanned||0)} из ${num(d.archive_total||0)} сообщений — архив большой. Уточните запрос или ищите внутри нужного чата.</div>`
      : '';
    if (!res.length) {
      txt('vaultList', dlgHtml + scanNote + empty('🔍', dlg.length ? 'В тексте сообщений не найдено' : 'Ничего не найдено',
        partial ? 'Поиск не дошёл до конца архива' : 'Искали и в тексте, и в имени собеседника'));
      return;
    }
    res.forEach(m => { VAULT_NAMES[m.chat_id] = m.peer_name; });
    txt('vaultList', dlgHtml + scanNote + res.map(m => {
      const del = m.deleted ? '<span class="badge b-rd" style="margin-left:6px">🗑</span>' : '';
      return `<div class="li tap" onclick="openVaultChat(${m.chat_id})">
        <div class="row-ico" style="background:var(--bg-blue-16)">💬</div>
        <div class="li-body"><div class="li-name">${esc(m.peer_name)}${del}</div>
          <div class="li-sub">${esc(m.text||m.media_label||'')}</div></div>
        <div class="li-right"><span class="chev">›</span></div></div>`;
    }).join(''));
  } catch(e) { txt('vaultList', errHtml(errRu(e),'vaultDoSearch()')); }
}

async function openVaultRecent(kind, more) {
  if (!more) {
    push('s-vaultrecent');
    txt('vrecent-title', kind === 'edited' ? '✏️ Изменённые' : '🗑 Удалённые собеседником');
    txt('vaultRecentList',_spinnerHtml);
    VREC_ROWS = []; VREC_TOTAL = 0; VREC_KIND = kind;
  }
  try {
    const _off = more ? VREC_ROWS.length : 0;
    const d = await api(vaultPath('/api/miniapp/vault/recent?type='+kind+'&limit=100&offset='+_off));
    const items = _off ? VREC_ROWS.concat(listOf(d, 'items')) : listOf(d, 'items');
    VREC_ROWS = items; VREC_TOTAL = totalOf(d, items);
    if (!items.length) { txt('vaultRecentList', empty(kind==='edited'?'✏️':'🗑', 'Пока пусто', kind==='edited'?'Изменённые собеседником сообщения появятся здесь':'Удалённые собеседником сообщения появятся здесь')); return; }
    items.forEach(m => { VAULT_NAMES[m.chat_id] = m.peer_name; });
    txt('vaultRecentList', items.map(m => {
      const when = m.when ? dt(m.when) : '';
      let bodyHtml;
      if (kind === 'edited') {
        bodyHtml = `<div style="font-size:var(--fs-sm);color:var(--hint);text-decoration:line-through">${esc(m.was||'')}</div><div style="font-size:var(--fs-md)">${esc(m.text||m.media_label||'')}</div>`;
      } else {
        bodyHtml = `<div style="font-size:var(--fs-md)${m.deleted?';text-decoration:line-through;opacity:.75':''}">${esc(m.text||m.media_label||'—')}</div>`;
      }
      return `<div class="li tap" onclick="openVaultChat(${m.chat_id})">
        <div class="row-ico" style="background:var(--bg-blue-16)">${kind==='edited'?'✏️':'🗑'}</div>
        <div class="li-body"><div class="li-name">${esc(m.peer_name)}</div>${bodyHtml}
          <div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">${when}</div></div>
        <div class="li-right"><span class="chev">›</span></div></div>`;
    }).join('') + moreBtn(items.length, VREC_TOTAL, "openVaultRecent('"+escJs(kind)+"', 1)"));
  } catch(e) { txt('vaultRecentList', errHtml(errRu(e),"openVaultRecent('"+kind+"')")); }
}

async function openVaultSettings() {
  if (VAULT_READ_ONLY) { toast('Чужое хранилище доступно только для просмотра'); return; }
  // Тумблеры остаются ЗАБЛОКИРОВАНЫ, пока не пришло состояние с сервера. Иначе
  // упавший запрос оставлял оба в «выключено», а любое касание вызывало
  // saveVaultSettings(), который пишет ОБА значения разом — то есть выключал на
  // сервере то, что там было включено. Провал чтения превращался в неверную
  // запись, молча.
  const del = document.getElementById('vsetDel');
  const edit = document.getElementById('vsetEdit');
  const err = document.getElementById('vsetErr');
  del.disabled = edit.disabled = true;
  del.dataset.loaded = edit.dataset.loaded = '';
  if (err) err.innerHTML = '';
  showModal('mo-vault-settings');
  const owner = VAULT_OWNER_ID, token = vaultSession();
  try {
    const st = await api(vaultPath('/api/miniapp/vault/status'));
    if (owner !== VAULT_OWNER_ID || token !== TK) return;
    del.checked = !!st.notify_deleted;
    edit.checked = !!st.notify_edited;
    del.disabled = edit.disabled = false;
    del.dataset.loaded = edit.dataset.loaded = '1';
  } catch(e) {
    if (err) err.innerHTML =
      '<div style="font-size:var(--fs-sm);color:var(--red);padding:6px 0">⚠️ Не удалось загрузить настройки: '
      + esc(errRu(e,'ошибка связи'))
      + '. Переключатели отключены, чтобы не затереть то, что стоит на сервере.'
      + '</div><button class="btn btn-s" style="font-size:var(--fs-sm)" onclick="openVaultSettings()">↺ Повторить</button>';
  }
}

async function saveVaultSettings() {
  const del = document.getElementById('vsetDel');
  const edit = document.getElementById('vsetEdit');
  if (!del.dataset.loaded || !edit.dataset.loaded) {
    toast('⚠️ Настройки ещё не загрузились — сохранение затёрло бы серверные');
    return;
  }
  const notify_deleted = del.checked;
  const notify_edited = edit.checked;
  try {
    await api(vaultPath('/api/miniapp/vault/settings'), {method:'POST', body: JSON.stringify({notify_deleted, notify_edited})});
    toast('✅ Сохранено');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Экспорт: эндпоинт под Bearer-токеном → качаем через fetch+blob (window.open не шлёт заголовок).
async function downloadVaultExport(fmt, chatId) {
  toast('⬇️ Готовлю экспорт…');
  const path = vaultPath('/api/miniapp/vault/export?format='+fmt + (chatId!=null ? '&chat_id='+chatId : ''));
  try {
    let r = await fetch(path, {headers:{'Authorization':'Bearer '+TK}});
    if (r.status === 401) { await _reAuth(); r = await fetch(path, {headers:{'Authorization':'Bearer '+TK}}); }
    // Было «Экспорт 500» — номер кода человеку ничего не говорит.
    if (!r.ok) throw new Error(_errText(r, null, 'Не удалось выгрузить файл — попробуйте позже'));
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = 'vault_export.'+fmt;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(()=>URL.revokeObjectURL(url), 4000);
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось')); }
}

// Поиск по мере набора. Раньше КАЖДАЯ буква сразу слала запрос списка и
// запрос воронки: на «Иван» уходило восемь запросов, ответы по 1–2,5 секунды
// приходили в любом порядке, и последним мог лечь ответ на «Ив» — владелец
// видел не то, что набрал. Теперь запрос уходит через паузу в наборе, а
// ответ, который уже не последний, в список не попадает (CONTACT_LOAD_SEQ).
// Обе переменные объявлены в index.html рядом с CONTACT_OFFSET.
function searchContacts() {
  clearTimeout(_contactSearchTimer);
  _contactSearchTimer = setTimeout(() => loadContacts(false, {fromSearch:true}), 300);
}

function filterContacts(filter, btn) {
  CONTACT_FILTER = filter;
  document.querySelectorAll('#contactFilterSeg .seg-opt').forEach(el=>el.classList.remove('on'));
  if (btn) btn.classList.add('on');
  const hint = document.getElementById('contactFilterHint');
  if (hint) {
    const txtHint = CONTACT_FILTER_HINTS[filter];
    hint.textContent = txtHint || '';
    hint.style.display = txtHint ? 'block' : 'none';
  }
  loadContacts();
}

function toggleContactSelect() {
  CONTACT_SELECT_MODE = !CONTACT_SELECT_MODE;
  CONTACT_SELECTED.clear();
  document.getElementById('contactBulkBar').style.display = CONTACT_SELECT_MODE ? 'block' : 'none';
  document.getElementById('contactSelectBtn').style.opacity = CONTACT_SELECT_MODE ? '1' : '.7';
  document.getElementById('contactSelCount').textContent = '0';
  loadContacts();
}

function toggleContactCheck(id, el) {
  if (CONTACT_SELECTED.has(id)) { CONTACT_SELECTED.delete(id); el.style.borderColor = 'transparent'; }
  else { CONTACT_SELECTED.add(id); el.style.borderColor = 'var(--accent)'; }
  document.getElementById('contactSelCount').textContent = CONTACT_SELECTED.size;
}

async function bulkTagSelected() {
  const tag = await askPrompt('Тег', {placeholder:'название тега'});
  if (!tag) return;
  try {
    await api('/api/miniapp/uch/bulk/tag', {method:'POST', body:JSON.stringify({contact_ids:[...CONTACT_SELECTED], tag})});
    toast('✅ Тег добавлен');
    CONTACT_SELECTED.clear(); CONTACT_SELECT_MODE = false;
    document.getElementById('contactBulkBar').style.display = 'none';
    loadContacts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function bulkFavSelected() {
  try {
    const r = await submitUchBulkField('/api/miniapp/uch/bulk/favorite', {contact_ids:[...CONTACT_SELECTED], is_favorite:true});
    if (!r) return;
    _uchBulkFieldDone(r);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function bulkDeleteSelected() {
  if (!await askConfirm('Удалить '+CONTACT_SELECTED.size+' '+plural(CONTACT_SELECTED.size,'контакт','контакта','контактов')+'?')) return;
  try {
    await api('/api/miniapp/uch/bulk/delete', {method:'POST', body:JSON.stringify({contact_ids:[...CONTACT_SELECTED]})});
    toast('🗑 Удалено');
    CONTACT_SELECTED.clear(); CONTACT_SELECT_MODE = false;
    document.getElementById('contactBulkBar').style.display = 'none';
    loadContacts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Плитка-счётчик открывает ровно свой срез: тапнул «📱 Телефон · 812» — в
// списке ниже эти 812. До этого шесть чисел были просто текстом, хотя срез под
// каждым уже существовал на сервере.
function contactsSlice(filter) {
  const chip = document.querySelector('#contactFilterSeg .seg-opt[data-f="' + (filter || 'all') + '"]');
  filterContacts(filter, chip);
  chip?.scrollIntoView({behavior: 'smooth', block: 'nearest', inline: 'center'});
}

function contactsKpiCard(val, lbl, color, filter, hint) {
  // Счётчик и срез считают по одному условию на сервере (HAS_PHONE_SQL и т.д.),
  // поэтому число на плитке и длина открытого списка не разойдутся.
  return `<div class="kpi-card tap-card" style="min-width:60px;text-align:center"`
    + (hint ? ` title="${hint}"` : '')
    + ` onclick="contactsSlice(${filter === null ? 'null' : "'" + filter + "'"})">`
    + `<div class="kpi-val"${color ? ` style="color:var(--${color})"` : ''}>${num(val || 0)}</div>`
    + `<div class="kpi-lbl">${lbl} ›</div></div>`;
}

async function loadContactStats() {
  try {
    const d = await api('/api/miniapp/uch/stats');
    txt('contactsKpi',
      contactsKpiCard(d.total, 'Всего', null, null)
      + contactsKpiCard(d.favorites, '⭐ Избр.', 'green', 'favorite')
      + contactsKpiCard(d.premium, '💎 Premium', 'purple', 'premium')
      + contactsKpiCard(d.with_phone, '📱 Телефон', null, 'phone',
          'Сохранён номер: пригласить может любой аккаунт флота')
      + contactsKpiCard(d.with_username, 'С ником', null, 'username',
          'Есть @ник — самый надёжный адрес для сообщения и приглашения')
      + contactsKpiCard(d.mutual, '↔ Взаимные', null, 'mutual',
          'Двусторонняя связь: аккаунт и собеседник добавили друг друга в контакты')
      + contactsKpiCard(d.excluded, '🙈 Личные', null, 'excluded',
          'Помечены личными: не попадают в рассылки и инвайты. Отсюда пометку можно снять')
    );
  } catch(e) {
    // Нули вместо цифр — это утверждение, которого мы не проверяли. Пустая
    // полоса — тоже: непонятно, считается она или сломалась.
    txt('contactsKpi', errHtml(errRu(e), 'loadContactStats()'));
  }
}

async function cdToggleExclude(excluded) {
  const origin = currentContactRefresh();
  if (!origin) return;
  try {
    await api('/api/miniapp/uch/bulk/exclude', { method: 'POST',
      body: JSON.stringify({ contact_ids: [origin.id], excluded: excluded }) });
    if (!origin.live()) return;
    toast(excluded ? 'Помечен личным — вне рассылок/инвайтов' : 'Возвращён в работу');
    openContactDetail(origin.id);
  } catch (e) { if (origin.live()) toast(errRu(e,'Ошибка')); }
}

async function openContactDetail(id) {
  const scope = _editorAuth();
  clearContactDetailContext();
  push('s-contactdetail');
  txt('cdTitle','Контакт');
  txt('cdBody',_spinnerHtml);
  const body = document.getElementById('cdBody'), loading = body.firstElementChild;
  const read = contactDetailRead = {nav:STACK_REV,scope,id,content:loading};
  // Other contact subviews reuse this same DOM screen, even without a push.
  const attached = () => contactDetailRead === read && read.nav === STACK_REV &&
    body.firstElementChild === loading && body.closest('.screen').classList.contains('show');
  const active = () => attached() && !!TK && _editorAuth() === scope &&
    scope.proof === _deviceProof;
  const settle = () => {
    if (active()) return true;
    if (attached()) txt('cdBody',errHtml('Сеанс изменился. Откройте контакт заново.',null));
    return false;
  };
  try {
    const d = await api('/api/miniapp/uch/contacts/'+id,{editorScope:scope,editorActive:active});
    if (!settle()) return;
    const c = d.contact;
    const sources = d.sources||[];
    const groups = d.groups||[];
    const enr = d.enriched||{};
    const name = [c.first_name,c.last_name].filter(Boolean).join(' ')||c.username||'';
    document.getElementById('cdFavBtn').style.opacity = c.is_favorite ? '1' : '.4';
    let html = `<div class="lst" style="margin:12px 16px 0">
      <div class="row"><div class="row-body"><div class="row-name">Имя</div><div class="row-val">${esc(name)}</div></div></div>
      ${c.username?`<div class="row" data-copy="@${esc(c.username)}" data-copy-what="Ник скопирован" title="Удерживайте, чтобы скопировать"><div class="row-body"><div class="row-name">Имя в Telegram</div><div class="row-val">@${esc(c.username)}</div></div></div>`:''}
      ${c.telegram_user_id?`<div class="row" data-copy="${c.telegram_user_id}" data-copy-what="Telegram ID скопирован" title="Удерживайте, чтобы скопировать"><div class="row-body"><div class="row-name">Telegram ID</div><div class="row-val">${c.telegram_user_id}</div></div></div>`:''}
      ${c.is_premium?`<div class="row"><div class="row-body"><div class="row-name">Premium</div><div class="row-val">💎 Да</div></div></div>`:''}
      ${c.registered_estimate?`<div class="row"><div class="row-body"><div class="row-name">Регистрация (оценка)</div><div class="row-val">📅 ≈ ${esc(c.registered_estimate)}</div></div></div>`:''}
      ${lastSeenLabel(c.last_seen_type, c.last_seen_at)?`<div class="row"><div class="row-body"><div class="row-name">Был в сети</div><div class="row-val">${esc(lastSeenLabel(c.last_seen_type, c.last_seen_at))}${c.last_seen_at?' · '+esc(String(c.last_seen_at).slice(0,16).replace('T',' ')):''}</div></div></div>`:''}
      ${c.is_verified?`<div class="row"><div class="row-body"><div class="row-name">Верификация</div><div class="row-val">✅ Подтверждён</div></div></div>`:''}
      ${c.is_mutual?`<div class="row"><div class="row-body"><div class="row-name">Взаимный</div><div class="row-val">↔ Да</div></div></div>`:''}
      ${enr.activity&&enr.activity.level!=='unknown'?`<div class="row"><div class="row-body"><div class="row-name">Активность</div><div class="row-val">${enr.activity.level==='hot'?'🔥':enr.activity.level==='warm'?'🌤':'❄️'} ${esc(enr.activity.label)}</div></div></div>`:''}
      ${enr.language&&enr.language.code?`<div class="row"><div class="row-body"><div class="row-name">Язык (оценка)</div><div class="row-val">${esc(({ru:'🇷🇺 Русский',en:'🌐 Латиница',cjk:'🀄 Иероглифы',ar:'☪ Арабский'})[enr.language.code]||enr.language.code)} · ${Math.round((enr.language.confidence||0)*100)}%</div></div></div>`:''}
      ${Array.isArray(c.phones)&&c.phones.length?`<div class="row" data-copy="${esc(c.phones.join(', '))}" data-copy-what="Телефон скопирован" title="Удерживайте, чтобы скопировать"><div class="row-body"><div class="row-name">Телефон</div><div class="row-val">${esc(c.phones.join(', '))}</div></div></div>`:''}
      ${Array.isArray(c.emails)&&c.emails.length?`<div class="row" data-copy="${esc(c.emails.join(', '))}" data-copy-what="Почта скопирована" title="Удерживайте, чтобы скопировать"><div class="row-body"><div class="row-name">Почта</div><div class="row-val">${esc(c.emails.join(', '))}</div></div></div>`:''}
      ${c.company?`<div class="row"><div class="row-body"><div class="row-name">Компания</div><div class="row-val">${esc(c.company)}</div></div></div>`:''}
      ${c.position?`<div class="row"><div class="row-body"><div class="row-name">Должность</div><div class="row-val">${esc(c.position)}</div></div></div>`:''}
      ${c.websites&&c.websites.length?`<div class="row"><div class="row-body"><div class="row-name">Сайты</div><div class="row-val">${c.websites.map(w=>'<a href="'+esc(w)+'" target="_blank" style="color:var(--accent)">'+esc(w)+'</a>').join(', ')}</div></div></div>`:''}
      ${c.birthday?`<div class="row"><div class="row-body"><div class="row-name">День рождения</div><div class="row-val">🎂 ${esc(c.birthday)}</div></div></div>`:''}
      ${c.notes?`<div class="row"><div class="row-body"><div class="row-name">Заметки</div><div class="row-val">${esc(c.notes)}</div></div></div>`:''}
      ${c.tags&&c.tags.length?`<div class="row"><div class="row-body"><div class="row-name">Теги</div><div class="row-val">${c.tags.map(t=>'<span class="badge b-bl">'+esc(t)+'</span>').join(' ')}</div></div></div>`:''}
      ${c.trust_score?`<div class="row"><div class="row-body"><div class="row-name">Доверие</div><div class="row-val">${Math.round((c.trust_score||0)*100)}%</div></div></div>`:''}
    </div>`;
    html += `<div style="padding:8px 16px;display:flex;gap:6px;flex-wrap:wrap">
      <button class="btn btn-s" onclick="copyText('${escJs(c.username||'')}')" style="flex:0 0 auto">📋 Юзернейм</button>
      <button class="btn btn-s" onclick="copyText('${c.telegram_user_id||''}')" style="flex:0 0 auto">📋 ID</button>
      ${c.phones&&c.phones.length?`<button class="btn btn-s" onclick="copyText('${escJs(c.phones[0])}')" style="flex:0 0 auto">📋 Тел.</button>`:''}
      ${c.emails&&c.emails.length?`<button class="btn btn-s" onclick="copyText('${escJs(c.emails[0])}')" style="flex:0 0 auto">📋 Почта</button>`:''}
      <button class="btn btn-s" id="cdExclBtn" onclick="cdToggleExclude(${c.excluded?'false':'true'})" style="flex:0 0 auto">${c.excluded?'↩️ Вернуть в работу':'🙈 Личный (вне работы)'}</button>
    </div>`;
    html += `<div style="padding:4px 16px 8px;display:flex;gap:6px;flex-wrap:wrap">
      <button class="btn btn-p" onclick="openContactWrite()" style="flex:0 0 auto">✍️ Написать</button>
      <button class="btn btn-s" onclick="openContactInvite()" style="flex:0 0 auto">➕ Пригласить</button>
      ${c.telegram_user_id?`<button class="btn btn-s" onclick="openContactHistory()" style="flex:0 0 auto">🕓 История</button>`:''}
      ${c.username?`<a class="btn btn-s" href="https://t.me/${esc(c.username)}" target="_blank" style="flex:0 0 auto;text-decoration:none">↗ В Telegram</a>`:''}
      ${c.telegram_user_id||c.username?`<button class="btn btn-s" onclick="openContactProfile()" style="flex:0 0 auto">👤 Профиль</button>`:''}
      ${c.telegram_user_id?`<button class="btn btn-s" onclick="openContactTgAdd()" style="flex:0 0 auto">📇 В контакты TG</button>`:''}
    </div>`;
    if (sources.length) {
      html += `<div class="sec" style="margin-top:4px">📡 Найден в (${sources.length})</div><div class="lst" style="margin:0 16px">`;
      sources.forEach(s=>{ html += `<div class="row"><div class="row-body"><div class="row-name">Аккаунт #${s.account_id}</div><div class="row-val">${esc(s.local_name||'')} · ${s.status||'active'}</div></div></div>`; });
      html += '</div>';
    }
    if (groups.length) {
      html += `<div class="sec" style="margin-top:8px">📂 Группы (${groups.length})</div><div class="lst" style="margin:0 16px">`;
      groups.forEach(g=>{ html += `<div class="row"><div class="row-body"><div class="row-name">${esc(g.name)}</div></div></div>`; });
      html += '</div>';
    }
    html += `<div class="sec" style="margin-top:8px">Действия</div><div style="padding:4px 16px 12px;display:flex;gap:6px;flex-wrap:wrap">
      <button class="btn btn-s" onclick="openContactTimeline('${id}')" style="flex:0 0 auto">🧭 Путь клиента</button>
      <button class="btn btn-s" onclick="openContactVersions('${id}')" style="flex:0 0 auto">📜 Версии</button>
      <button class="btn btn-s" onclick="openContactRelationships('${id}')" style="flex:0 0 auto">🕸 Связи</button>
      <button class="btn btn-s" onclick="openContactIdentity('${id}')" style="flex:0 0 auto">🔑 Личность</button>
      <button class="btn btn-s" onclick="openContactCRM('${id}')" style="flex:0 0 auto">💼 CRM</button>
      <button class="btn btn-s" onclick="cdEditGroups()" style="flex:0 0 auto">📂 Группы</button>
      <button class="btn btn-s" onclick="cdExportVcard()" style="flex:0 0 auto">📇 Визитка</button>
    </div>`;
    txt('cdBody', html);
    read.content = body.firstElementChild;
    CURRENT_CONTACT_ID = id;
    window._cdContact = c; window._cdSources = sources; window._cdGroups = groups;
    document.getElementById('cdActions').style.display = 'flex';
    if (c.telegram_user_id || c.username || (c.phones && c.phones.length)) {
      renderContactInviteLink(id);  // screens/contact_invite_link.js — своя секция
    }
  } catch(e) { if (settle()) txt('cdBody', errHtml(errRu(e), retryCall('openContactDetail', id))); }
}

// Группы ОДНОГО контакта — из его карточки, а не только через выбор в списке.
// Состав группы менялся лишь массовым действием: чтобы переложить одного
// человека, владелец уходил из карточки в список, включал выбор, искал там же
// открытый контакт и отмечал его. Отдельные ручки на один контакт в API были,
// но их не звал никто, и владельца в их запросах не было вообще — они удалены.
// Здесь зовётся тот же /uch/bulk/group списком из одного контакта: одна
// реализация, хозяйская проверка в самом запросе.
async function cdEditGroups() {
  const id = CURRENT_CONTACT_ID;
  if (!id) return;
  let groups = [];
  try {
    const d = await api('/api/miniapp/uch/groups');
    groups = d.groups || [];
    CONTACT_GROUPS = groups;
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); return; }
  if (!groups.length) {
    toast('⚠️ Групп ещё нет — создайте первую');
    openContactGroups();
    return;
  }
  const mine = new Set((window._cdGroups||[]).map(g => String(g.id)));
  const pick = await askChoice('Группы контакта', groups.map(g => ({
    value: String(g.id),
    label: (mine.has(String(g.id)) ? '✅ ' : '◻️ ') + (g.name||'Без названия'),
    sub: mine.has(String(g.id)) ? 'нажмите, чтобы убрать из группы' : 'нажмите, чтобы добавить',
  })));
  if (!pick) return;
  const remove = mine.has(String(pick));
  try {
    const r = await api('/api/miniapp/uch/bulk/group', {method:'POST',
      body:JSON.stringify({contact_ids:[id], group_id:Number(pick),
                           action: remove ? 'remove' : 'add'})});
    // Сервер отвечает числом ИЗМЕНЁННЫХ строк: ноль — значит контакт уже был
    // (или уже не был) в группе. Молчать нельзя, иначе кажется, что кнопка не
    // сработала.
    const n = Number(remove ? (r.removed||0) : (r.added||0));
    toast(n ? (remove ? '📂 Убран из группы' : '📁 Добавлен в группу')
            : (remove ? 'Контакт и так не был в этой группе' : 'Контакт уже в этой группе'));
    openContactDetail(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Действия по контакту: написать в ЛС / пригласить в чат ──────
function _retryContactAccPicker() {
  if (_CD_ACC_PICKER_ARGS) _renderContactAccPicker(_CD_ACC_PICKER_ARGS[0], _CD_ACC_PICKER_ARGS[1], _CD_ACC_PICKER_ARGS[2]);
}

function _contactPickedAccs() {
  return [...document.querySelectorAll('.ca-acc-cb:checked')].map(cb=>+cb.value);
}

function openContactWrite() {
  SEGMENT_TARGET = null;
  const c = window._cdContact || {};
  if (!c.username && !c.telegram_user_id) { toast('✅ У контакта нет @username или Telegram ID — писать некуда'); return; }
  const t = document.getElementById('ccwText'); if (t) t.value = '';
  const e = document.getElementById('ccwErr'); if (e) e.textContent = '';
  const ttl = document.getElementById('ccwTitle'); if (ttl) ttl.textContent = '✍️ Написать контакту';
  const pv = document.getElementById('ccwPreview'); if (pv) pv.style.display = 'none';
  _resetAb(false);   // A/B — только для сегмента, не для одного контакта
  _renderContactAccPicker('ccwAccts', (window._cdSources||[]).map(s=>s.account_id));
  showModal('mo-contact-write');
}

// Показать/сбросить блок A/B (виден только при рассылке сегменту).
function _resetAb(visible) {
  const wrap = document.getElementById('ccwAbWrap');
  if (wrap) wrap.style.display = visible ? 'block' : 'none';
  const on = document.getElementById('ccwAbOn'); if (on) on.checked = false;
  const box = document.getElementById('ccwAbBox'); if (box) box.style.display = 'none';
  ['ccwVarB','ccwVarC'].forEach(id=>{ const el=document.getElementById(id); if(el) el.value=''; });
}

function toggleAb(el) {
  const box = document.getElementById('ccwAbBox');
  if (box) box.style.display = el.checked ? 'block' : 'none';
}

function toggleWelcomeAb(el) {
  const box = document.getElementById('miWelcomeAbBox');
  if (box) box.style.display = el.checked ? 'block' : 'none';
}

// Что за цель у сегментного действия: весь срез (фильтры) или отмеченные id.
function _segmentTargetInit() {
  // Смотрим состав сохранённого сегмента — действие идёт ровно по нему,
  // тем же путём, что и кнопки на карточке сегмента.
  if (CONTACT_SEGMENT) return {mode:'saved', id: CONTACT_SEGMENT.id};
  if (SEGMENT_WHOLE && CONTACT_FILTER === 'excluded') {
    toast('🙈 Это личные контакты — они вне рассылок и инвайтов. Снимите пометку или отметьте нужных вручную');
    return null;
  }
  if (SEGMENT_WHOLE) return {mode:'whole', filters:_currentSegmentFilters()};
  const ids = [...CONTACT_SELECTED];
  return ids.length ? {mode:'ids', ids} : null;
}

// Тело запроса из цели сегмента (общее для preview/message/media/invite).
function _segmentBody(seg) {
  if (!seg) return {};
  if (seg.mode==='saved') return {saved_segment_id: seg.id};
  if (seg.mode==='whole') return seg.filters;
  return {contact_ids: seg.ids};
}

// ── Сохранённые сегменты ────────────────────────────────────────
// Сохранение среза предлагает ПЕРЕПИСАТЬ существующий сегмент, а не только
// завести ещё один: отбор устаревает, и единственным способом его поправить
// было «удалить и сохранить заново» — сегмент терялся везде, где на него уже
// ссылались, а список обрастал одноимёнными копиями.
async function saveCurrentSegment() {
  const filters = _currentSegmentFilters();
  let segs = [];
  try { segs = (await api('/api/miniapp/uch/segments')).segments || []; }
  catch(_) { segs = []; }
  let target = null;
  if (segs.length) {
    const pick = await askChoice('Куда сохранить срез', [{value:'new', label:'➕ Новый сегмент'}]
      .concat(segs.map(s=>({value:String(s.id), label:'🔄 ' + s.name,
        sub:'Переписать отбор' + (s.count!=null ? ' · сейчас ' + num(s.count) + ' контактов' : '')}))));
    if (!pick) return;
    if (pick !== 'new') target = segs.find(s=>String(s.id) === pick) || null;
  }
  if (target) {
    if (!await askConfirm('Переписать отбор сегмента «' + target.name + '»?\n\n'
        + 'Контакты не трогаются, меняется только условие отбора. '
        + 'Прежний отбор: ' + ((target.filters_ru && target.filters_ru.length)
            ? target.filters_ru.join(' · ') : 'весь справочник'))) return;
    try {
      const d = await api('/api/miniapp/uch/segments/' + target.id + '/update',
        {method:'POST', body: JSON.stringify({filters})});
      toast('🔄 Отбор сегмента «' + d.name + '» обновлён');
    } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
    return;
  }
  const name = await askPrompt('Название сегмента');
  if (!name || !name.trim()) return;
  try {
    await api('/api/miniapp/uch/segments/save', {method:'POST',
      body: JSON.stringify({name: name.trim(), filters})});
    toast('💾 Сегмент сохранён');
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Переименование сегмента: опечатка в названии массовой аудитории — это
// риск написать не тем, а исправить её было нечем.
async function renameSavedSegment(id, current) {
  const name = await askPrompt('Новое название сегмента', {value: current || ''});
  if (!name || !name.trim() || name.trim() === (current || '')) return;
  try {
    const d = await api('/api/miniapp/uch/segments/' + id + '/update',
      {method:'POST', body: JSON.stringify({name: name.trim()})});
    toast('✏️ Теперь «' + d.name + '»');
    openSavedSegments();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openSavedSegments() {
  push('s-segments');
  const box = document.getElementById('segmentsList');
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/uch/segments');
    const segs = d.segments || [];
    if (!segs.length) { box.innerHTML = empty('📂','Сегментов пока нет','Настройте фильтры на экране Контактов и нажмите «💾 Сохранить срез»'); return; }
    box.innerHTML = segs.map(s=>`<div class="li" style="flex-direction:column;align-items:stretch;gap:8px">
      <div style="display:flex;align-items:center;gap:8px">
        <div class="li-body"><div class="li-name">${esc(s.name)}</div>
          <div class="li-sub">${s.count!=null?('👥 '+num(s.count)+' контактов'):'—'}</div>
          <!-- Что именно отбирает сегмент. Имя и число его не описывают, а
               «Написать» по не тому сегменту — это массовая отправка не той
               аудитории. Подписи приходят с сервера (describe_filters). -->
          <div class="li-sub" style="color:var(--hint);white-space:normal">${
            (s.filters_ru && s.filters_ru.length)
              ? esc(s.filters_ru.join(' · '))
              : 'Весь справочник — без отбора'}</div></div>
        <span class="icon-tap" style="font-size:var(--fs-base)" onclick="renameSavedSegment(${s.id}, '${escJs(s.name||'')}')" role="button" tabindex="0" aria-label="Переименовать">✏️</span>
        <span class="icon-tap" style="color:var(--red);font-size:var(--fs-base)" onclick="deleteSavedSegment(${s.id}, this)" role="button" tabindex="0" aria-label="Удалить">🗑</span>
      </div>
      <div style="display:flex;gap:6px">
        <button class="btn btn-s" style="flex:1 1 auto;font-size:var(--fs-sm)" onclick="viewSavedSegment(${s.id}, '${escJs(s.name||'')}')">👁 Кто внутри</button>
        <button class="btn btn-p" style="flex:1 1 auto;font-size:var(--fs-sm)" onclick="segmentActFromSaved(${s.id},'write')">✍️ Написать</button>
        <button class="btn btn-s" style="flex:1 1 auto;font-size:var(--fs-sm)" onclick="segmentActFromSaved(${s.id},'invite')">➕ Пригласить</button>
      </div>
    </div>`).join('');
  } catch(e){ box.innerHTML = errHtml(errRu(e),'openSavedSegments()'); }
}

async function deleteSavedSegment(id, _el) {
  if (!await confirmDelete('Удалить сегмент', _el, '(контакты не трогаются)')) return;
  try { await api('/api/miniapp/uch/segments/'+id, {method:'DELETE'}); openSavedSegments(); }
  catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Сегмент из фразы: модель переводит описание в фильтры контактов ───
async function segmentFromText() {
  const el = document.getElementById('segAiText');
  const out = document.getElementById('segAiOut');
  const text = (el && el.value || '').trim();
  if (!out) return;
  if (!text) { toast('Опишите, кого выбрать'); return; }
  SEG_AI_FILTERS = null;
  out.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 0">⏳ Подбираю фильтры…</div>';
  try {
    const d = await api('/api/miniapp/ai/segment-from-text', {method:'POST', body: JSON.stringify({text})});
    let h = '';
    if (d.filters) {
      SEG_AI_FILTERS = d.filters;
      h += '<div style="font-size:var(--fs-md);padding:8px 0 4px">Условия: ' + esc((d.explained||[]).join(', ')) + '</div>' +
        '<div style="font-size:var(--fs-md);font-weight:600;padding:2px 0 6px">В сегменте: ' + num(d.total||0) + '</div>';
    } else {
      h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 0 4px">' + esc(d.reason || 'Фильтры не подобрались') + '</div>';
    }
    if (d.unsupported) h += '<div style="font-size:var(--fs-sm);color:var(--warn,#c90);padding:2px 0">⚠️ Не учтено (фильтров таких нет): ' + esc(d.unsupported) + '</div>';
    if ((d.dropped||[]).length) h += '<div style="font-size:var(--fs-sm);color:var(--warn,#c90);padding:2px 0">⚠️ Отброшено: ' + esc(d.dropped.join('; ')) + '</div>';
    if (d.filters) {
      h += '<div style="display:flex;gap:8px;margin-top:6px">' +
        '<button class="btn btn-s" style="flex:1" onclick="segmentAiSave()">💾 Сохранить</button>' +
        '<button class="btn btn-s" style="flex:1" onclick="segmentAiWrite()">✍️ Написать</button></div>';
    }
    out.innerHTML = h;
  } catch (e) {
    out.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 0">⚠️ ' + esc(errRu(e, 'Не получилось')) + '</div>';
  }
}

async function segmentAiSave() {
  if (!SEG_AI_FILTERS) return;
  const name = await askPrompt('Название сегмента');
  if (!name || !name.trim()) return;
  try {
    await api('/api/miniapp/uch/segments/save', {method:'POST',
      body: JSON.stringify({name: name.trim(), filters: SEG_AI_FILTERS})});
    toast('💾 Сегмент сохранён');
    openSavedSegments();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

function segmentAiWrite() {
  if (!SEG_AI_FILTERS) return;
  SEGMENT_TARGET = {mode:'whole', filters: SEG_AI_FILTERS};
  const t=document.getElementById('ccwText'); if(t)t.value='';
  const e=document.getElementById('ccwErr'); if(e)e.textContent='';
  const ttl=document.getElementById('ccwTitle'); if(ttl)ttl.textContent='✍️ Написать сегменту';
  _renderContactAccPicker('ccwAccts','all');
  showModal('mo-contact-write');
  _loadSegmentPreview('ccwPreview');
}

function segmentActFromSaved(id, kind) {
  SEGMENT_TARGET = {mode:'saved', id};
  if (kind==='write') {
    const t=document.getElementById('ccwText'); if(t)t.value='';
    const e=document.getElementById('ccwErr'); if(e)e.textContent='';
    const f=document.getElementById('ccwFile'); if(f)f.value='';
    const ttl=document.getElementById('ccwTitle'); if(ttl)ttl.textContent='✍️ Написать сегменту';
    _renderContactAccPicker('ccwAccts','all');
    showModal('mo-contact-write');
    _loadSegmentPreview('ccwPreview');
  } else {
    const g=document.getElementById('cciGroup'); if(g)g.value='';
    const e=document.getElementById('cciErr'); if(e)e.textContent='';
    const ttl=document.getElementById('cciTitle'); if(ttl)ttl.textContent='➕ Пригласить сегмент';
    _renderContactAccPicker('cciAccts','all');
    showModal('mo-contact-invite');
    _loadSegmentPreview('cciPreview');
  }
}

async function _loadSegmentPreview(previewElId) {
  const el = document.getElementById(previewElId);
  if (!el || !SEGMENT_TARGET) return;
  const forInvite = previewElId === 'cciPreview';
  el.style.display = 'block';
  el.innerHTML = '<span style="color:var(--hint)">Считаю сегмент…</span>';
  try {
    const p = await api('/api/miniapp/uch/segment/preview', {method:'POST', body:JSON.stringify(_segmentBody(SEGMENT_TARGET))});
    // Сколько человек реально получит ЛС — для подтверждения отправки: оно
    // спрашивало «отправить СЕГМЕНТУ с N аккаунтов», то есть называло число
    // отправителей и ни одного получателя.
    const able = Number(forInvite ? p.addressable_invite : p.addressable_dm);
    if (forInvite) SEG_INVITABLE = able; else SEG_ADDRESSABLE = able;
    el.innerHTML = `🎯 В сегменте: <b>${p.total}</b> · `
      + (forInvite ? `можно пригласить: <b>${num(able)}</b>` : `адресуемых в ЛС: <b>${num(able)}</b>`)
      + (!forInvite && p.skipped_dm?` · без @username/ID: ${p.skipped_dm}`:'')
      + (forInvite && p.resolved > able ? ` · без @username, ID и телефона: ${num(p.resolved - able)}`:'')
      // Срез больше потолка одного запуска: раньше здесь печаталась длина
      // ОБРЕЗАННОЙ выдачи как размер сегмента, и остаток исчезал молча.
      + (p.omitted>0?`<br><span style="color:var(--orange)">⚠️ За один запуск возьму первые <b>${p.resolved}</b> — остальные <b>${p.omitted}</b> в эту отправку не попадут, повторите после неё</span>`:'')
      + `<br>активных аккаунтов: <b>${p.accounts_active}</b>`
      + (p.dm_chunks>1?` · разобью на ${p.dm_chunks} операц.`:'');
  } catch(e){ el.innerHTML = '<span style="color:var(--red)">Не удалось посчитать сегмент</span>'; }
}

function openSegmentWrite() {
  SEG_ADDRESSABLE = null;
  SEGMENT_TARGET = _segmentTargetInit();
  if (!SEGMENT_TARGET) { toast('❗ Выберите контакты или включите «весь срез»'); return; }
  const t = document.getElementById('ccwText'); if (t) t.value = '';
  const e = document.getElementById('ccwErr'); if (e) e.textContent = '';
  const f = document.getElementById('ccwFile'); if (f) f.value = '';
  const ttl = document.getElementById('ccwTitle'); if (ttl) ttl.textContent = '✍️ Написать сегменту';
  _resetAb(true);   // сегмент — A/B доступен
  _renderContactAccPicker('ccwAccts', 'all');   // консервативно: со всех активных (round-robin)
  showModal('mo-contact-write');
  _loadSegmentPreview('ccwPreview');
}

function openSegmentInvite() {
  SEG_INVITABLE = null;
  SEGMENT_TARGET = _segmentTargetInit();
  if (!SEGMENT_TARGET) { toast('❗ Выберите контакты или включите «весь срез»'); return; }
  const g = document.getElementById('cciGroup'); if (g) g.value = '';
  const e = document.getElementById('cciErr'); if (e) e.textContent = '';
  const ttl = document.getElementById('cciTitle'); if (ttl) ttl.textContent = '➕ Пригласить сегмент';
  _renderContactAccPicker('cciAccts', 'all');
  showModal('mo-contact-invite');
  _loadSegmentPreview('cciPreview');
}

async function submitContactWrite() {
  const text = (document.getElementById('ccwText').value||'').trim();
  const err = document.getElementById('ccwErr');
  const fileEl = document.getElementById('ccwFile');
  const file = fileEl && fileEl.files && fileEl.files[0];
  if (!text && !file) { err.textContent = 'Введите текст или прикрепите файл'; return; }
  const accIds = _contactPickedAccs();
  if (!accIds.length) { err.textContent = 'Выберите хотя бы один аккаунт'; return; }
  const seg = SEGMENT_TARGET;
  const who = seg
    ? (Number.isFinite(SEG_ADDRESSABLE)
        ? `${num(SEG_ADDRESSABLE)} ${plural(SEG_ADDRESSABLE,'человеку','людям','людям')} из сегмента`
        : 'СЕГМЕНТУ (число получателей уточняется)')
    : 'контакту';
  if (seg && SEG_ADDRESSABLE === 0) { err.textContent = 'В сегменте некому написать: ни у кого нет @username или ID'; return; }
  if (!await askConfirm(`Отправить ${file?'медиа':'сообщение'} ${who} с ${accIds.length} ${plural(accIds.length,'аккаунта','аккаунтов','аккаунтов')}?\nУйдёт реальным людям — отменить нельзя.`)) return;
  try {
    let r;
    if (seg) {
      // Сегментное действие: весь срез (filters) или отмеченные (contact_ids).
      if (file) {
        const fd = new FormData();
        fd.append('file', file); fd.append('text', text); fd.append('account_ids', accIds.join(','));
        if (seg.mode==='saved') fd.append('filters', JSON.stringify({saved_segment_id: seg.id}));
        else if (seg.mode==='whole') fd.append('filters', JSON.stringify(seg.filters));
        else fd.append('contact_ids', JSON.stringify(seg.ids));
        r = await api('/api/miniapp/uch/segment/media', {method:'POST', body: fd});
      } else {
        const body = Object.assign({text, account_ids: accIds}, _segmentBody(seg));
        const abOn = document.getElementById('ccwAbOn');
        if (abOn && abOn.checked) {
          const vars = [text,
            (document.getElementById('ccwVarB').value||'').trim(),
            (document.getElementById('ccwVarC').value||'').trim()].filter(Boolean);
          if (vars.length >= 2) body.variants = vars;
        }
        r = await api('/api/miniapp/uch/segment/message', {method:'POST', body: JSON.stringify(body)});
      }
      closeModal('mo-contact-write');
      if (fileEl) fileEl.value = '';
      SEGMENT_TARGET = null;
      SEG_ADDRESSABLE = null;
      toast(`✉️ Запущено: ${r.recipients} получателей${r.chunks>1?` · ${r.chunks} операц.`:` · #${r.op_ids&&r.op_ids[0]}`}${r.omitted>0?` · не попали: ${r.omitted}`:''}`);
      return;
    }
    if (file) {
      const fd = new FormData();
      fd.append('file', file);
      fd.append('text', text);
      fd.append('account_ids', accIds.join(','));
      r = await api('/api/miniapp/uch/contacts/'+CURRENT_CONTACT_ID+'/media', {method:'POST', body: fd});
    } else {
      r = await api('/api/miniapp/uch/contacts/'+CURRENT_CONTACT_ID+'/message',
        {method:'POST', body:JSON.stringify({text, account_ids: accIds})});
    }
    closeModal('mo-contact-write');
    if (fileEl) fileEl.value = '';
    toast(`✉️ Отправка запущена (операция #${r.op_id}) — ${r.accounts} акк.`);
  } catch(e) { err.textContent = errRu(e,'Ошибка'); }
}

// ── Сенсор намерений (Vault → CRM) ──────────────────────────────
// Правка правила переиспользует форму добавления: раньше опечатку во фразе
// чинили удалением и пересозданием — вместе со счётчиком срабатываний и
// журналом, то есть теряя ровно ту историю, по которой правило и настраивают.
async function loadIntentRules() {
  const box = document.getElementById('intentRules');
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/uch/intent/rules');
    const rules = d.rules || [];
    CUR_INTENT_RULES = rules;   // правка берёт правило отсюда, а не из атрибута
    document.getElementById('intentSeedBox').style.display = rules.length ? 'none' : 'block';
    if (!rules.length) { box.innerHTML = empty('🎯','Правил пока нет','Добавьте своё или включите рекомендованные'); return; }
    box.innerHTML = rules.map(r=>{
      const act = [r.stage?('→ '+(INTENT_STAGE_LABELS[r.stage]||r.stage)):'', r.tag?('🏷 '+esc(r.tag)):''].filter(Boolean).join(' · ');
      return `<div class="li" style="opacity:${r.is_active?'1':'.5'}">
        <div class="li-body">
          <div class="li-name">«${esc(r.phrase)}» ${r.notify?'🔔':''}</div>
          <div class="li-sub">${act||'— без действия —'} · сработ.: ${r.hits||0}</div>
        </div>
        <div class="li-right" style="display:flex;gap:8px;align-items:center">
          ${r.hits ? `<span class="icon-tap" style="font-size:var(--fs-lg)" onclick="openIntentHits(${r.id})" title="Показать, на что сработало" role="button" tabindex="0" aria-label="Показать, на что сработало">📜</span>` : ''}
          <span class="icon-tap" style="font-size:var(--fs-lg)" onclick="editIntentRule(${r.id})" title="Изменить" role="button" tabindex="0" aria-label="Изменить">✏️</span>
          <span class="icon-tap" style="font-size:var(--fs-lg)" onclick="toggleIntentRule(${r.id})" title="Вкл/выкл" role="button" tabindex="0" aria-label="Включить или выключить">${r.is_active?'⏸':'▶️'}</span>
          <span class="icon-tap" style="font-size:var(--fs-lg);color:var(--red)" onclick="deleteIntentRule(${r.id}, this)" title="Удалить" role="button" tabindex="0" aria-label="Удалить">🗑</span>
        </div>
      </div>`;
    }).join('');
  } catch(e){ box.innerHTML = errHtml(errRu(e),'loadIntentRules()'); }
}

function editIntentRule(id) {
  const r = (CUR_INTENT_RULES||[]).find(x=>String(x.id)===String(id));
  if (!r) { toast('⚠️ Правило не найдено — обновите экран'); return; }
  INTENT_EDIT_ID = r.id;
  document.getElementById('intPhrase').value = r.phrase || '';
  document.getElementById('intStage').value = r.stage || '';
  document.getElementById('intTag').value = r.tag || '';
  document.getElementById('intNotify').checked = !!r.notify;
  const b = document.getElementById('intAddBtn');
  if (b) { b.textContent = '💾 Сохранить правило'; }
  const c = document.getElementById('intCancelEdit');
  if (c) c.style.display = 'block';
  document.getElementById('intErr').textContent = '';
}

function cancelIntentEdit() {
  INTENT_EDIT_ID = null;
  document.getElementById('intPhrase').value = '';
  document.getElementById('intTag').value = '';
  const b = document.getElementById('intAddBtn');
  if (b) b.textContent = '➕ Добавить правило';
  const c = document.getElementById('intCancelEdit');
  if (c) c.style.display = 'none';
  document.getElementById('intErr').textContent = '';
}

// Журнал: голый счётчик срабатываний не давал понять, НА ЧТО сработало
// правило, поэтому ложные срабатывания оставались невидимыми.
async function openIntentHits(ruleId) {
  const box = document.getElementById('intentRules');
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api(`/api/miniapp/uch/intent/hits?rule_id=${ruleId ? Number(ruleId) : ''}`);
    const hits = d.hits || [];
    const back = `<div style="padding:6px 2px"><span class="sec-btn" onclick="loadIntentRules()">← К правилам</span></div>`;
    if (!hits.length) {
      box.innerHTML = back + empty('📜','Срабатываний пока нет','Журнал заполнится, когда правило поймает сообщение');
      return;
    }
    box.innerHTML = back + hits.map(h=>{
      const when = h.created_at ? dt(h.created_at) : '';
      const act = [h.stage_to?('→ '+(INTENT_STAGE_LABELS[h.stage_to]||h.stage_to)):'',
                   (h.tags_added||[]).length?('🏷 '+h.tags_added.map(esc).join(', ')):''].filter(Boolean).join(' · ');
      return `<div class="li"><div class="li-body">
          <div class="li-name">«${esc(h.phrase||'')}» · ${esc(h.peer_name||('#'+(h.chat_id||'')))}</div>
          <div class="li-sub" style="white-space:pre-wrap">${esc((h.text_preview||'').slice(0,160))}</div>
          <div class="li-sub" style="opacity:.7">${when}${act?' · '+act:''}</div>
        </div></div>`;
    }).join('');
  } catch(e){ box.innerHTML = errHtml(errRu(e),'openIntentHits()'); }
}

async function addIntentRule() {
  const phrase = (document.getElementById('intPhrase').value||'').trim();
  const stage = document.getElementById('intStage').value || null;
  const tag = (document.getElementById('intTag').value||'').trim() || null;
  const notify = document.getElementById('intNotify').checked;
  const err = document.getElementById('intErr');
  if (!phrase) { err.textContent = 'Введите фразу'; return; }
  if (!stage && !tag) { err.textContent = 'Укажите стадию или тег — иначе правило ничего не делает'; return; }
  try {
    if (INTENT_EDIT_ID) {
      await api('/api/miniapp/uch/intent/rule/'+INTENT_EDIT_ID,
                {method:'PATCH', body:JSON.stringify({phrase, stage, tag, notify})});
      cancelIntentEdit();
    } else {
      await api('/api/miniapp/uch/intent/rule', {method:'POST', body:JSON.stringify({phrase, stage, tag, notify})});
      document.getElementById('intPhrase').value = ''; document.getElementById('intTag').value = '';
    }
    err.textContent = '';
    loadIntentRules();
  } catch(e){ err.textContent = errRu(e,'Ошибка'); }
}

async function toggleIntentRule(id) {
  try { await api('/api/miniapp/uch/intent/rule/'+id+'/toggle', {method:'POST'}); loadIntentRules(); }
  catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteIntentRule(id, _el) {
  if (!await confirmDelete('Удалить правило', _el)) return;
  try { await api('/api/miniapp/uch/intent/rule/'+id, {method:'DELETE'}); loadIntentRules(); }
  catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function seedIntentDefaults() {
  try {
    const r = await api('/api/miniapp/uch/intent/seed', {method:'POST'});
    toast(`✨ Добавлено правил: ${r.added||0}`);
    loadIntentRules();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

// История переписки контакта — из «Хранилища» (диалог = telegram_user_id).
function openContactHistory() {
  const c = window._cdContact || {};
  if (!c.telegram_user_id) { toast('⚠️ У контакта нет Telegram ID — история недоступна'); return; }
  const name = [c.first_name,c.last_name].filter(Boolean).join(' ') || c.username || ('#'+c.telegram_user_id);
  VAULT_NAMES[c.telegram_user_id] = name;   // VAULT_NAMES — глобальная (let), инициализирована {}
  openVaultChat(c.telegram_user_id);
}

// Профиль контакта. Раньше кнопка была ссылкой tg://user?id=…: из мини-аппа
// она не открывается, а Telegram владельца показывает профиль только тех, кого
// сам уже видел, — у контакта без @username и телефона профиль не открывался
// никак. Есть ник — открываем t.me; нет — профиль читает аккаунт флота,
// который человека видел (ручка /tg_profile), и найденный ник дописывается.
async function openContactProfile() {
  const c = window._cdContact || {};
  if (c.username) { openTgUser(c.username); return; }
  if (!c.telegram_user_id) { toast('⚠️ У контакта нет ни @username, ни Telegram ID'); return; }
  toast('⏳ Открываю профиль через ваш аккаунт…');
  let d;
  try {
    d = await api('/api/miniapp/uch/contacts/'+CURRENT_CONTACT_ID+'/tg_profile');
  } catch(e) { await showInfo(errRu(e,'Не удалось открыть профиль')); return; }
  const p = (d && d.profile) || {};
  if (p.username && !c.username) { c.username = p.username; }
  // Номера может не быть вовсе: «ID undefined» читается как поломка.
  const name = [p.first_name,p.last_name].filter(Boolean).join(' ')
    || (Number(p.id||0) ? 'ID '+Number(p.id) : 'Без имени');
  const row = (k,v) => v ? '<div class="row"><div class="row-body"><div class="row-name">'+esc(k)+'</div><div class="row-val">'+esc(String(v))+'</div></div></div>' : '';
  const marks = [p.premium?'⭐ Premium':'', p.verified?'✔️ Верифицирован':'', p.bot?'🤖 Бот':'',
                 p.scam?'⚠️ Помечен как мошенник':'', p.deleted?'🗑 Аккаунт удалён':'',
                 p.mutual_contact?'🤝 Взаимный контакт':''].filter(Boolean).join(' · ');
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal"><div class="modal-title">👤 '+esc(name)+'</div>'
    + '<div class="lst" style="margin:8px 0">'
    + row('Telegram ID', p.id) + row('Юзернейм', p.username ? '@'+p.username : 'нет')
    + row('Телефон', p.phone ? '+'+String(p.phone).replace(/^\+/,'') : '')
    + row('О себе', p.bio) + row('Статус', p.status)
    + row('Общих чатов с аккаунтом', p.common_chats) + row('Отметки', marks)
    + '</div>'
    + (p.username ? '' : '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:8px">У человека нет @username, поэтому ссылки t.me нет. Написать можно аккаунтом флота — кнопка «Написать». Открыть в вашем Telegram получится, только если ваш Telegram уже видел этого человека.</div>')
    + '<div style="display:flex;gap:8px;flex-wrap:wrap">'
    + '<button class="btn btn-p" id="_cpw" style="flex:1 1 auto">✍️ Написать</button>'
    + '<button class="btn btn-s" id="_cpo" style="flex:1 1 auto">↗ В Telegram</button>'
    + '<button class="btn btn-s" id="_cpa" style="flex:1 1 auto">📇 В контакты TG</button>'
    + '<button class="btn btn-d" id="_cpc" style="flex:1 1 100%">Закрыть</button>'
    + '</div></div>';
  document.body.appendChild(bg);
  const done = () => { try { document.body.removeChild(bg); } catch(_) {} };
  bg.querySelector('#_cpc').onclick = done;
  bg.onclick = e => { if (e.target === bg) done(); };
  bg.querySelector('#_cpw').onclick = () => { done(); openContactWrite(); };
  bg.querySelector('#_cpa').onclick = () => { done(); openContactTgAdd(); };
  bg.querySelector('#_cpo').onclick = () => {
    if (p.username) { openTgUser(p.username); return; }
    try { window.location.href = 'tg://user?id=' + encodeURIComponent(String(p.id)); }
    catch(_) { copyText(String(p.id)); }
  };
}

// Добавить человека в адресную книгу аккаунтов флота по одному Telegram ID
// (+ лид в CRM). Из адресной книги аккаунт резолвит его по ID в любой сессии,
// значит писать можно даже тому, с кем переписки не было.
function openContactTgAdd() {
  const c = window._cdContact || {};
  if (!c.telegram_user_id) { toast('⚠️ У контакта нет Telegram ID'); return; }
  const e = document.getElementById('ctaErr'); if (e) e.textContent = '';
  _renderContactAccPicker('ctaAccts', (window._cdSources||[]).map(s=>s.account_id));
  showModal('mo-contact-tgadd');
}

async function submitContactTgAdd() {
  const origin = currentContactRefresh();
  if (!origin) return;
  const err = document.getElementById('ctaErr');
  const btn = document.getElementById('ctaBtn');
  const accIds = [...document.querySelectorAll('#ctaAccts .ca-acc-cb:checked')].map(cb=>+cb.value);
  if (!accIds.length) { err.textContent = 'Выберите хотя бы один аккаунт'; return; }
  if (accIds.length > 5) { err.textContent = 'Не больше пяти аккаунтов за раз'; return; }
  const crm = !!(document.getElementById('ctaCrm')||{}).checked;
  btn.disabled = true; btn.textContent = '⏳ Ищу и добавляю… (до пары минут)';
  try {
    const r = await api('/api/miniapp/uch/contacts/'+origin.id+'/tg_add',
      {method:'POST', body: JSON.stringify({account_ids: accIds, crm})});
    if (!origin.live()) return;
    const fails = (r.results||[]).filter(x=>!x.ok);
    if (r.added) {
      closeModal('mo-contact-tgadd');
      toast(`📇 Добавлен в контакты ${r.added} из ${r.total} акк.` + (r.crm_created ? ' · 💼 лид в CRM' : ''));
      if (fails.length) await showInfo('Не добавили:\n' + fails.map(x=>'#'+x.account_id+': '+(x.error||'ошибка')).join('\n'));
      if (origin.live()) openContactDetail(origin.id);
    } else {
      err.textContent = fails.map(x=>'#'+x.account_id+': '+(x.error||'ошибка')).join(' · ')
        + (r.crm_created ? ' · в CRM лид заведён' : '');
    }
  } catch(e) { if (origin.live()) err.textContent = errRu(e,'Ошибка'); }
  finally { btn.disabled = false; btn.textContent = '📇 Добавить'; }
}

function openContactInvite() {
  SEGMENT_TARGET = null;
  const c = window._cdContact || {};
  if (!c.username && !c.telegram_user_id && !(Array.isArray(c.phones)&&c.phones.length)) {
    toast('✅ У контакта нет @username, ID или телефона — некого приглашать'); return; }
  const g = document.getElementById('cciGroup'); if (g) g.value = '';
  const e = document.getElementById('cciErr'); if (e) e.textContent = '';
  const ttl = document.getElementById('cciTitle'); if (ttl) ttl.textContent = '➕ Пригласить контакт';
  const pv = document.getElementById('cciPreview'); if (pv) pv.style.display = 'none';
  _renderContactAccPicker('cciAccts', (window._cdSources||[]).map(s=>s.account_id));
  showModal('mo-contact-invite');
}

async function submitContactInvite() {
  const group = (document.getElementById('cciGroup').value||'').trim();
  const method = document.getElementById('cciMethod').value || 'direct';
  const err = document.getElementById('cciErr');
  if (!group) { err.textContent = 'Укажите канал/чат'; return; }
  const accIds = _contactPickedAccs();
  if (!accIds.length) { err.textContent = 'Выберите хотя бы один аккаунт'; return; }
  const seg = SEGMENT_TARGET;
  if (seg && SEG_INVITABLE === 0) {
    err.textContent = 'В сегменте некого приглашать: ни у кого нет @username, ID или телефона';
    return;
  }
  const whom = Number.isFinite(SEG_INVITABLE)
    ? `${num(SEG_INVITABLE)} ${plural(SEG_INVITABLE,'человека','человек','человек')} из сегмента`
    : 'весь сегмент (число уточняется)';
  if (seg && !await askConfirm(`Пригласить ${whom} в «${group}» с ${accIds.length} ${plural(accIds.length,'аккаунта','аккаунтов','аккаунтов')}?\nИнвайт — самая баноопасная операция, приглашения увидят реальные люди.`)) return;
  try {
    let r;
    if (seg) {
      const body = Object.assign({group, invite_method: method, account_ids: accIds}, _segmentBody(seg));
      r = await api('/api/miniapp/uch/segment/invite', {method:'POST', body: JSON.stringify(body)});
      closeModal('mo-contact-invite');
      SEGMENT_TARGET = null;
      SEG_INVITABLE = null;
      toast(`➕ Инвайт сегмента запущен (операция #${r.op_id}) — ${r.targets} целей × ${r.accounts} акк.${r.omitted>0?` · не попали: ${r.omitted}`:''}`);
      return;
    }
    r = await api('/api/miniapp/uch/contacts/'+CURRENT_CONTACT_ID+'/invite',
      {method:'POST', body:JSON.stringify({group, invite_method: method, account_ids: accIds})});
    closeModal('mo-contact-invite');
    toast(`➕ Инвайт запущен (операция #${r.op_id}) — ${r.accounts} акк.`);
  } catch(e) { err.textContent = errRu(e,'Ошибка'); }
}

function editContact() {
  if (!CURRENT_CONTACT_ID) return;
  push('s-contactedit');
  txt('ceBody',_spinnerHtml);
  loadEditForm(CURRENT_CONTACT_ID);
}

async function loadEditForm(id) {
  try {
    const d = await api('/api/miniapp/uch/contacts/'+id);
    const c = d.contact;
    let html = `<div style="padding:12px 16px">
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Имя</label><input id="ef-first" value="${esc(c.first_name||'')}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Фамилия</label><input id="ef-last" value="${esc(c.last_name||'')}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Имя в Telegram</label><input id="ef-username" value="${esc(c.username||'')}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Компания</label><input id="ef-company" value="${esc(c.company||'')}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Должность</label><input id="ef-position" value="${esc(c.position||'')}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Телефоны (через запятую)</label><input id="ef-phones" value="${esc((Array.isArray(c.phones)?c.phones:[]).join(', '))}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Email (через запятую)</label><input id="ef-emails" value="${esc((Array.isArray(c.emails)?c.emails:[]).join(', '))}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Сайты (через запятую)</label><input id="ef-websites" value="${esc((c.websites||[]).join(', '))}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">День рождения</label><input id="ef-birthday" type="date" value="${esc(c.birthday||'')}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Теги (через запятую)</label><input id="ef-tags" value="${esc((c.tags||[]).join(', '))}" class="ff-control ff-gap"></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Заметки</label><textarea id="ef-notes" rows="3" style="width:100%;padding:10px;border-radius:var(--radius);border:1.5px solid var(--border-input);background:var(--bg-input);color:var(--text);font-size:var(--fs-base);margin-top:4px;resize:vertical">${esc(c.notes||'')}</textarea></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Цветовая метка</label>
        <div style="display:flex;gap:8px;margin-top:4px">
          ${['#3b82f6','#10b981','#f59e0b','#ef4444','#8b5cf6','#ec4899','#06b6d4',''].map(cl=>`<div onclick="document.getElementById('ef-color').value='${cl}';document.querySelectorAll('.color-pick').forEach(e=>e.style.outline='none');this.style.outline='2px solid #fff'" class="color-pick" style="width:32px;height:32px;border-radius:8px;background:${cl||'rgba(var(--fg-rgb),.1)'};cursor:pointer;${c.color_label===cl?'outline:2px solid #fff':''}"></div>`).join('')}
        </div>
        <input id="ef-color" type="hidden" value="${esc(c.color_label||'')}">
      </div>
      <div style="display:flex;gap:8px;margin-top:12px">
        <button class="btn btn-p" onclick="saveContactEdit('${id}')" style="flex:1 1 auto">💾 Сохранить</button>
        <button class="btn" onclick="back()" style="flex:1 1 auto;background:var(--bg2)">Отмена</button>
      </div>
      <div style="margin-top:12px"><button class="btn" style="width:100%;background:rgba(248,113,113,.15);color:var(--red)" onclick="deleteContact('${id}', this)">🗑 Удалить контакт</button></div>
    </div>`;
    txt('ceBody', html);
  } catch(e) { txt('ceBody', errHtml(errRu(e), retryCall('loadEditForm', id))); }
}

async function saveContactEdit(id) {
  const data = {
    first_name: document.getElementById('ef-first').value.trim(),
    last_name: document.getElementById('ef-last').value.trim(),
    username: document.getElementById('ef-username').value.trim() || null,
    company: document.getElementById('ef-company').value.trim() || null,
    position: document.getElementById('ef-position').value.trim() || null,
    phones: document.getElementById('ef-phones').value.split(',').map(s=>s.trim()).filter(Boolean),
    emails: document.getElementById('ef-emails').value.split(',').map(s=>s.trim()).filter(Boolean),
    websites: document.getElementById('ef-websites').value.split(',').map(s=>s.trim()).filter(Boolean),
    birthday: document.getElementById('ef-birthday').value || null,
    tags: document.getElementById('ef-tags').value.split(',').map(s=>s.trim()).filter(Boolean),
    notes: document.getElementById('ef-notes').value.trim() || null,
    color_label: document.getElementById('ef-color').value || null,
  };
  try {
    await api('/api/miniapp/uch/contacts/'+id, {method:'POST', body:JSON.stringify(data)});
    toast('✅ Контакт обновлён');
    back();
    if (CURRENT_CONTACT_ID === id) openContactDetail(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteContact(id, _el) {
  if (!await confirmDelete('Удалить контакт', _el)) return;
  try {
    await api('/api/miniapp/uch/contacts/'+id, {method:'DELETE'});
    toast('🗑 Контакт удалён');
    back(); back();
    loadContacts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function toggleContactFavorite() {
  if (!CURRENT_CONTACT_ID) return;
  try {
    const d = await api('/api/miniapp/uch/contacts/'+CURRENT_CONTACT_ID+'/favorite', {method:'POST'});
    document.getElementById('cdFavBtn').style.opacity = d.is_favorite ? '1' : '.4';
    toast(d.is_favorite ? '⭐ Добавлено в избранное' : 'Убрано из избранного');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openContactTimeline(id) {
  push('s-contactdetail');
  txt('cdTitle','📅 Хронология');
  txt('cdBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/uch/contacts/'+id+'/timeline');
    const items = d.timeline||[];
    const jr = contactJourneyHtml(d.journey);
    if (!items.length) { txt('cdBody', jr + empty('📅','Нет событий','Касания появятся здесь: правки, источники, рассылки, ответы и заказы')); return; }
    let html = jr + '<div style="padding:12px 16px">';
    items.forEach(t=>{
      const date = t.ts ? dt(t.ts) : '';
      html += `<div style="display:flex;gap:10px;margin-bottom:12px;align-items:flex-start">
        <div style="min-width:20px;text-align:center;font-size:var(--fs-lg)">${t.icon||'•'}</div>
        <div style="flex:1"><div style="font-size:var(--fs-md);color:var(--hint)">${esc(date)}</div><div style="font-size:var(--fs-base);margin-top:2px">${esc(t.title||t.kind||'')}</div>
        ${t.detail?`<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px;white-space:normal">${esc(String(t.detail).substring(0,120))}</div>`:''}
        </div></div>`;
    });
    // Лента склеена из нескольких источников, поэтому «сколько всего» для неё
    // не существует как одно число. Но молчать о срезе нельзя: более ранние
    // касания в ленту просто не попали.
    if (d && d.truncated) {
      html += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 2px">'
            + 'Показаны последние касания — более ранние в ленту не вошли.</div>';
    }
    html += '</div>';
    txt('cdBody', html);
  } catch(e) { txt('cdBody', errHtml(errRu(e), retryCall('openContactTimeline', id))); }
}

// Путь клиента — четыре вопроса карточки одной сводкой над лентой: откуда
// пришёл, что получил, что ответил, что купил. Считает сервер
// (contacts_hub.timeline.build_journey); здесь только вывод.
function contactJourneyHtml(j) {
  if (!j) return '';
  const cell = (ico, lbl, val, sub) =>
    `<div style="flex:1 1 45%;background:var(--bg2);border-radius:10px;padding:8px 10px">
      <div style="font-size:var(--fs-xs);color:var(--hint)">${ico} ${lbl}</div>
      <div style="font-size:var(--fs-base);margin-top:2px">${val}</div>
      ${sub?`<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px;white-space:normal">${sub}</div>`:''}
    </div>`;
  const src = j.source ? esc(j.source.label||'—') : '—';
  const srcSub = j.source && j.source.at ? esc(dt(j.source.at,'d')) : '';
  const rc = j.received||{}, rp = j.replied||{}, bt = j.bought||{};
  const camps = (rc.campaigns||[]).slice(0,3).map(esc).join(', ');
  const rev = (bt.revenue||[]).map(r=>esc(r.text)).join(' + ');
  const fn = j.funnel ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">Стадия воронки: ${esc(j.funnel.label||j.funnel.value||'')}</div>` : '';
  return `<div style="padding:12px 16px 0"><div class="sec" style="margin:0 0 6px">🧭 Путь клиента</div>
    <div style="display:flex;flex-wrap:wrap;gap:6px">
      ${cell('📍','Откуда пришёл', src, srcSub)}
      ${cell('📨','Что получил', rc.count ? num(rc.count)+' сообщ.' : 'ничего', camps)}
      ${cell('💬','Что ответил', rp.count ? num(rp.count)+' сообщ.' : 'молчит', rp.last_text ? '«'+esc(rp.last_text)+'»' : '')}
      ${cell('🛒','Что купил', bt.orders ? num(bt.orders)+' заказ.' : 'пока ничего', rev)}
    </div>${fn}</div>`;
}

async function openContactVersions(id) {
  push('s-contactdetail');
  txt('cdTitle','📜 Версии');
  txt('cdBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/uch/contacts/'+id+'/versions');
    const vers = d.versions||[];
    if (!vers.length) { txt('cdBody', empty('📜','Нет версий','Версии создаются при изменениях')); return; }
    let html = '<div style="padding:12px 16px">';
    vers.forEach(v=>{
      const date = v.created_at ? dt(v.created_at) : '';
      html += `<div class="li"><div class="li-body"><div class="li-name">v${v.version_num} · ${esc(v.changed_by||'sync')}</div><div class="li-sub">${esc(date)}${v.change_summary?' · '+esc(v.change_summary):''}</div></div>
        <div class="li-right"><button class="btn btn-s" style="padding:4px 10px;font-size:var(--fs-sm)" onclick="rollbackVersion('${id}',${v.version_num})">Откат</button></div></div>`;
    });
    html += '</div>';
    txt('cdBody', html);
  } catch(e) { txt('cdBody', errHtml(errRu(e), retryCall('openContactVersions', id))); }
}

async function rollbackVersion(id, vnum) {
  const list=document.getElementById('cdBody'), view=list.firstElementChild;
  const here=()=>view===list.firstElementChild && STACK.at(-1)==='s-contactdetail';
  if (!view || restorePending.has(view)) return;
  restorePending.add(view);
  const path='/api/miniapp/uch/contacts/'+id+'/rollback/'+vnum;
  try {
    const prev=await api(path);
    if (!here()) return;
    if (!prev.rollback_revision) { toast('Обновите Mini App перед откатом'); return; }
    const ch=prev.changes || [];
    if (!ch.length) { toast('ℹ️ Версия v'+vnum+' совпадает с текущей карточкой'); return; }
    if (!await reviewContactRestore(vnum, ch.length, ch)) return;
    if (!here()) return;
    await api(path, {method:'POST',headers:{'If-Match':prev.rollback_revision}});
    toast('✅ Контакт восстановлен до v'+vnum);
    if (here()) openContactDetail(id);
  } catch(e) { if (here()) toast('⚠️ '+errRu(e,'Ошибка')); }
  finally { restorePending.delete(view); }
}

function reviewContactRestore(vnum, count, changes) {
  return new Promise(resolve => {
    const d=document.createElement('dialog');
    d.id='contactReview';
    d.className='resource-actions';
    d.setAttribute('aria-labelledby','contactReviewTitle');
    const value=v=>v==null || v==='' || (Array.isArray(v) && !v.length) ? 'пусто'
      : typeof v==='object' ? JSON.stringify(v,null,2) : String(v);
    d.innerHTML=`<h2 id="contactReviewTitle">Восстановить v${esc(vnum)}?</h2>
      <p>${num(count)} ${plural(count,'поле изменится','поля изменятся','полей изменятся')}. Текущая версия сохранится.</p>
      <section aria-label="Изменения" tabindex="0">${changes.map(c=>`<article class="li"><div class="li-body">
        <strong>${esc(c.label)}</strong><dl><dt>Сейчас</dt><dd>${esc(value(c.from))}</dd>
        <dt>После восстановления</dt><dd>${esc(value(c.to))}</dd></dl></div></article>`).join('')}</section>
      <footer><button class="btn btn-s" autofocus>Отмена</button><button class="btn btn-p">Восстановить</button></footer>`;
    const [cancel,confirm]=d.querySelectorAll('button');
    let accepted=false;
    cancel.onclick=()=>d.close();
    confirm.onclick=()=>{ accepted=d.open; d.close(); };
    d.onclose=()=>{ d.remove(); resolve(accepted); };
    document.body.append(d);
    try { d.showModal(); }
    catch(e) { d.remove(); throw e; }
  });
}

// ── Типы связи между контактами: подписи и пояснения ────────────
function uchRelRu(t) { return UCH_REL_RU[t] || String(t || '').replace(/_/g, ' '); }

function uchRelHint(t) { return UCH_REL_HINT[t] || ''; }

async function openContactRelationships(id) {
  push('s-contactdetail');
  txt('cdTitle','🕸 Связи');
  txt('cdBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/uch/contacts/'+id+'/relationships');
    const rels = d.relationships||[];
    if (!rels.length) {
      txt('cdBody', empty('🕸','Связей не нашлось',
        'Связи ищутся по пересечениям карточек: один номер, одинаковое имя в Telegram, одна компания, один аккаунт-источник. Пересчитать можно по всем контактам сразу.',
        {label:'🔄 Рассчитать связи', fn:'computeGraph()'}));
      return;
    }
    let html = '<div style="padding:12px 16px">';
    rels.forEach(r=>{
      // Вторая сторона пары: таблица хранит a/b, «другой» — тот, кто не этот контакт.
      const other = (String(r.contact_a_id)===String(id)) ? r.contact_b_id : r.contact_a_id;
      const open = other ? ` onclick="openContactDetail('${escJs(other)}')" role="button" tabindex="0"` : '';
      html += `<div class="li${other?' tap':''}"${open}><div class="li-body"><div class="li-name">${esc(r.related_contact_name||'Без имени')}${r.related_is_premium?' 💎':''}</div><div class="li-sub wrap">${esc(uchRelRu(r.relationship_type))} · уверенность ${Math.round((r.strength||0)*100)}%${uchRelHint(r.relationship_type)?' · '+esc(uchRelHint(r.relationship_type)):''}</div></div>${other?'<span class="chev">›</span>':''}</div>`;
    });
    html += `<div class="sec" style="margin-top:12px">Весь граф</div>
      <button class="btn btn-s" style="width:100%" onclick="openUchGraph()">🕸 Открыть граф связей</button></div>`;
    txt('cdBody', html);
  } catch(e) { txt('cdBody', errHtml(errRu(e), 'openContactRelationships(\''+id+'\')')); }
}

async function openContactIdentity(id) {
  push('s-contactdetail');
  txt('cdTitle','🔑 Граф личности');
  txt('cdBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/uch/contacts/'+id+'/identity');
    const ids = d.identities||[];
    // Без идентификаторов граф рисовать не из чего, и экран оставался пустым
    // целиком — ни одного знака. Пустота без объяснения читается как поломка
    // приложения, а не как «связей пока нет».
    if (!ids.length) {
      txt('cdBody', empty('🔑','Связей не найдено',
        'У контакта нет ни телефона, ни ника, ни почты — связывать нечего'));
      return;
    }
    let html = '<div style="padding:12px 16px">';
    if (d.last_active) html += `<div style="padding:8px 12px;background:rgba(96,165,250,.1);border-radius:8px;margin-bottom:8px;font-size:var(--fs-md)">🕐 ${esc(d.last_active)}</div>`;
    const grouped = {};
    ids.forEach(i=>{ grouped[i.identity_type] = grouped[i.identity_type]||[]; grouped[i.identity_type].push(i); });
    const typeEmoji = {'telegram_id':'🆔','username':'📛','phone':'📱','email':'📧','website':'🌐','tg_account':'🤖'};
    Object.entries(grouped).forEach(([type, items])=>{
      html += `<div class="sec">${typeEmoji[type]||'🔗'} ${esc(type)}</div>`;
      items.forEach(i=>{
        html += `<div class="li"><div class="li-body"><div class="li-name">${esc(i.identity_value)}</div><div class="li-sub">${i.is_primary?'⭐ Primary':''} · ${Math.round((i.confidence||0)*100)}% · ${esc(i.source||'')}</div></div></div>`;
      });
    });
    html += '</div>';
    txt('cdBody', html);
  } catch(e) { txt('cdBody', errHtml(errRu(e), retryCall('openContactIdentity', id))); }
}

async function openContactCRM(id) {
  push('s-contactdetail');
  // При входе из CRM глобальный CURRENT_CONTACT_ID мог указывать на другого
  // человека. Здесь не показываем кнопки, работающие с карточкой контакта.
  document.getElementById('cdActions').style.display = 'none';
  txt('cdTitle','💼 CRM');
  txt('cdBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/uch/contacts/'+id+'/crm');
    const crm = d.crm||{};
    const activity = d.activity||[];
    const stageLabels = {'lead':'Лид','contact':'Контакт','proposal':'Предложение','negotiation':'Переговоры','won':'Выиграно','lost':'Проиграно'};
    let html = `<div style="padding:12px 16px">
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">
        ${Object.entries(stageLabels).map(([k,v])=>`<button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);${crm.stage===k?'background:var(--btn-solid);color:var(--btn-text);border-color:var(--btn-solid)':''}" onclick="setCrmStage('${id}','${k}')">${v}</button>`).join('')}
      </div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Сумма сделки</label>
        <div style="display:flex;gap:6px;margin-top:4px">
          <input id="crm-value" type="number" value="${crm.deal_value||0}" onchange="saveCrmValue('${id}')" style="flex:1;min-width:0;padding:10px;border-radius:var(--radius);border:1.5px solid var(--border-input);background:var(--bg-input);color:var(--text);font-size:var(--fs-base)">
          <select id="crm-currency" onchange="saveCrmValue('${id}')" style="flex:0 0 auto;padding:10px;border-radius:var(--radius);border:1.5px solid var(--border-input);background:var(--bg-input);color:var(--text);font-size:var(--fs-base)">${crmCurrencyOptions(crm.currency)}</select>
        </div>
        <div style="font-size:var(--fs-xs);color:var(--hint);margin-top:3px">Сумма и валюта сохраняются, когда уводите фокус. Валюта у каждой сделки своя — итоги считаются по валютам отдельно.</div></div>
      <div style="margin-bottom:10px"><label style="font-size:var(--fs-sm);color:var(--hint)">Напоминание</label><input id="crm-remind" type="datetime-local" value="${crm.next_reminder_at ? toLocalInput(new Date(crm.next_reminder_at)) : ''}" class="ff-control ff-gap">
        <div class="preset-row" style="margin-top:6px">
          <span class="chip" role="button" tabindex="0" onclick="crmRemindQuick('tom')">Завтра 10:00</span>
          <span class="chip" role="button" tabindex="0" onclick="crmRemindQuick('d3')">Через 3 дня</span>
          <span class="chip" role="button" tabindex="0" onclick="crmRemindQuick('w1')">Через неделю</span>
          <span class="chip" role="button" tabindex="0" onclick="crmRemindQuick('w2')">Через 2 недели</span>
        </div></div>
      <div style="margin-bottom:10px"><input id="crm-remind-text" placeholder="Текст напоминания" class="inp" value="${esc(crm.next_reminder_text||'')}"></div>
      <button class="btn btn-p" data-main onclick="saveCrmReminder('${id}')" style="width:100%;margin-bottom:12px">⏰ Сохранить напоминание</button>
    </div>`;
    if (crm.next_reminder_at) {
      html += `<div style="padding:0 16px 8px"><div style="padding:8px 12px;background:rgba(251,191,36,.1);border-radius:8px;font-size:var(--fs-md)">⏰ ${dt(crm.next_reminder_at)}${crm.next_reminder_text?' · '+esc(crm.next_reminder_text):''}</div></div>`;
    }
    // Журнал касаний: кнопка стоит ВСЕГДА, а не только когда журнал непуст.
    // Записывать в него было нечем — ручка POST .../crm/activity была, но её
    // не звал ни один экран, поэтому у всех контактов журнал был пуст всегда,
    // и секция «Активность» не показывалась ни разу.
    html += `<div class="sec" style="margin:0 16px">📝 Журнал касаний</div>
      <div style="padding:4px 16px 8px"><button class="btn btn-s" style="width:100%" onclick="addCrmTouch('${id}')">➕ Отметить касание</button></div>`;
    if (activity.length) {
      html += `<div class="lst" style="margin:0 16px">`;
      activity.forEach(a=>{
        // Подпись считает сервер (ACTIVITY_LABELS): раньше здесь стояло
        // `activity_type`, то есть владелец читал «call» и «meeting».
        html += `<div class="li"><div class="li-body"><div class="li-name">${esc(a.activity_label||a.activity_type)}</div><div class="li-sub">${esc(a.description||'')} · ${a.created_at?dt(a.created_at):''}</div></div></div>`;
      });
      html += '</div>';
    } else {
      html += `<div style="padding:0 16px 8px;font-size:var(--fs-md);color:var(--hint)">Пока ничего не отмечено. Звонок, встреча, сообщение — чтобы через месяц помнить, о чём договорились.</div>`;
    }
    txt('cdBody', html);
  } catch(e) { txt('cdBody', errHtml(errRu(e), retryCall('openContactCRM', id))); }
}

async function addCrmTouch(id) {
  const kinds = [
    {value:'call',    label:'📞 Звонок'},
    {value:'message', label:'✉️ Сообщение'},
    {value:'meeting', label:'🤝 Встреча'},
    {value:'note',    label:'📝 Заметка'},
    {value:'deal',    label:'💼 Сделка'},
    {value:'task',    label:'✅ Задача'},
  ];
  const kind = await askChoice('Что было?', kinds);
  if (!kind) return;
  const desc = await askPrompt('О чём коротко?', {placeholder:'например, договорились созвониться в пятницу'});
  if (desc === null) return;   // отмена, а не пустая запись
  try {
    const r = await api('/api/miniapp/uch/contacts/'+id+'/crm/activity', {method:'POST',
      body:JSON.stringify({type:kind, description:(desc||'').trim()})});
    toast('📝 Отмечено: '+(r.label||''));
    openContactCRM(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function setCrmStage(id, stage) {
  try {
    await api('/api/miniapp/uch/contacts/'+id+'/crm', {method:'POST', body:JSON.stringify({stage})});
    toast('✅ Стадия обновлена');
    openContactCRM(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function crmCurrencyOptions(sel) {
  const cur = (sel || 'RUB').toUpperCase();
  return CRM_CURRENCIES.map(c => `<option value="${c}"${c===cur?' selected':''}>${c}</option>`).join('');
}

async function saveCrmValue(id) {
  // Поле «Сумма сделки» раньше рисовалось, но не сохранялось нигде: setCrmStage
  // слал только {stage}, saveCrmReminder — только {remind_at,text}, и введённая
  // сумма терялась при первом же перерисовывании экрана. Сервер её принимает
  // (upsert_crm, поля deal_value — REAL, currency). Шлём на blur, чтобы сумма
  // и валюта легли до любой смены стадии или перехода. Валюта обязательна:
  // «$» в подписи раньше был зашит, и рубли читались как доллары.
  const el = document.getElementById('crm-value');
  if (!el) return;
  const v = parseFloat(el.value);
  const deal_value = isFinite(v) && v >= 0 ? v : 0;
  const curEl = document.getElementById('crm-currency');
  const currency = curEl && CRM_CURRENCIES.indexOf(curEl.value) >= 0 ? curEl.value : 'RUB';
  try {
    await api('/api/miniapp/uch/contacts/'+id+'/crm', {method:'POST', body:JSON.stringify({deal_value, currency})});
    toast('💰 Сумма сохранена');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Быстрые пресеты срока напоминания о контакте: follow-up по сделке почти
// всегда ставят «на завтра», «через несколько дней» или «через неделю-две», а
// datetime-local на телефоне набирать муторно. Заполняют то же поле локальным
// временем устройства; утро по умолчанию — 10:00.
function crmRemindQuick(kind) {
  const d = new Date();
  if (kind === 'tom') { d.setDate(d.getDate() + 1); d.setHours(10, 0, 0, 0); }
  else if (kind === 'd3') { d.setDate(d.getDate() + 3); d.setHours(10, 0, 0, 0); }
  else if (kind === 'w1') { d.setDate(d.getDate() + 7); d.setHours(10, 0, 0, 0); }
  else if (kind === 'w2') { d.setDate(d.getDate() + 14); d.setHours(10, 0, 0, 0); }
  else return;
  const el = document.getElementById('crm-remind');
  if (el) el.value = toLocalInput(d);
}

async function saveCrmReminder(id) {
  const remindAt = document.getElementById('crm-remind').value;
  const text = document.getElementById('crm-remind-text').value.trim();
  if (!remindAt) { toast('⚠️ Укажите дату'); return; }
  try {
    // next_reminder_at — TIMESTAMPTZ и сравнивается с NOW(): наивная локальная
    // строка легла бы как UTC, и напоминание считалось бы «предстоящим» лишние
    // часы (сдвиг на пояс пользователя). Шлём UTC-ISO.
    await api('/api/miniapp/uch/contacts/'+id+'/crm/reminder', {method:'POST', body:JSON.stringify({remind_at: localToUtcIso(remindAt), text})});
    toast('⏰ Напоминание установлено');
    openContactCRM(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function syncContacts() {
  toast('🔄 Запускаю синхронизацию...');
  try {
    const d = await api('/api/miniapp/uch/sync', {method:'POST'});
    if (d.queued) {
      // Фоновая операция: 20+ аккаунтов инлайн не укладывались в таймаут запроса
      // и обрывались. Теперь контакты подтягиваются по мере обработки — обновляем
      // список несколько раз, пока op_worker проходит флот.
      toast(`🔄 Синхронизация ${d.accounts||''} аккаунтов запущена — контакты появятся по мере обработки`);
      [6000, 15000, 30000, 60000, 90000].forEach(ms => setTimeout(() => {
        loadContacts(); loadContactStats();
        // Класс видимого экрана — show (его ставит push), а не active: с
        // 'active' это условие не срабатывало никогда, и центр синхронизации
        // всё время сбора показывал цифры, снятые до его начала.
        if (document.getElementById('s-uchsynccenter')?.classList.contains('show')) loadSyncCenter();
      }, ms));
      return;
    }
    // Ручка /uch/sync отвечает либо отказом (его поймает catch и переведёт
    // errRu), либо успехом с queued: true. Поля message в ответе нет — на
    // этой ветке условие было ложным всегда, и владелец, нажав «Синхронизи-
    // ровать», после «🔄 Запускаю…» не получал НИ слова. Теперь ветка
    // говорит, что операция не встала в очередь.
    toast('⚠️ Синхронизация не запустилась — попробуйте ещё раз');
    loadContacts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Загрузка документа с базой контактов: файл → хранилище (дедуп по телефону) →
// предложение разложить по книгам всего флота (тот же синк). Скрытый input
// создаётся на лету, чтобы не держать разметку ради одной кнопки.
function importContactsFile() {
  let inp = document.getElementById('_contactsImportInput');
  if (!inp) {
    inp = document.createElement('input');
    inp.type = 'file'; inp.id = '_contactsImportInput';
    inp.accept = '.csv,.tsv,.txt,.xlsx,.xlsm,.xls,.ods,.vcf,.docx,.odt,.pdf,.json,.html,.htm,.rtf,.zip,.db,.sqlite,.sqlite3';
    inp.style.display = 'none';
    inp.onchange = () => _doImportContacts(inp);
    document.body.appendChild(inp);
  }
  inp.value = '';
  inp.click();
}

async function _doImportContacts(inp) {
  const file = inp && inp.files && inp.files[0];
  if (!file) return;
  // Импорт потом раскладывает контакты по книгам всего флота — спрашиваем до.
  const kb = Math.max(1, Math.round((file.size || 0) / 1024));
  if (!await askConfirm('Импортировать базу «' + file.name + '» (' + kb + ' КБ)?\n\n'
      + 'Контакты попадут в хранилище, а затем — в книги контактов всех аккаунтов флота.')) return;
  toast('📥 Загружаю файл…');
  try {
    const fd = new FormData();
    fd.append('file', file);
    const d = await api('/api/miniapp/uch/import', {method:'POST', body: fd});
    if (d.queued) {
      // Разбор и запись идут ФОНОВОЙ операцией (большая база не укладывается в
      // таймаут запроса). По готовности воркер сам выгрузит контакты в книги
      // флота. Подтягиваем список несколько раз, пока операция идёт.
      toast('📥 База принята — разбираю и добавляю в хранилище в фоне. Контакты появятся по мере обработки, затем уйдут в книги флота.');
      [8000, 20000, 45000, 90000].forEach(ms => setTimeout(() => {
        loadContacts(); loadContactStats();
      }, ms));
      return;
    }
    toast('⚠️ Не удалось принять файл — попробуйте ещё раз');
  } catch(e) {
    toast('⚠️ ' + errRu(e, 'Не удалось загрузить базу'));
  } finally {
    if (inp) inp.value = '';
  }
}

// Наполнить книги всего флота контактами из хранилища (хранилище → книги,
// op contacts_push). Обратное к syncContacts (книги → хранилище). Раньше это
// происходило только при подключении аккаунта — ручной двери не было.
async function pushContactsToFleet() {
  try {
    const d = await launchWithPreview('/api/miniapp/uch/push', {method:'POST'},
      'Разложить контакты из хранилища по книгам ВСЕХ аккаунтов флота?');
    if (!d) return;
    if (d.queued) {
      toast(`📲 Выгрузка ${d.contacts||''} контактов в книги ${d.accounts||''} аккаунтов запущена — идёт в фоне`);
      return;
    }
    toast('⚠️ Не удалось запустить выгрузку — попробуйте ещё раз');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function mergeAllDuplicates() {
  const sure = DUP_PAIRS.filter(p => Number(p.confidence) >= DUP_SURE);
  if (!sure.length) {
    toast('Надёжных дублей нет — объедините оставшиеся по одной паре');
    return;
  }
  const n = sure.length;
  if (!await askConfirm('Объединить ' + num(n) + ' ' + plural(n,'надёжную пару','надёжные пары','надёжных пар')
      + ' (уверенность ' + Math.round(DUP_SURE*100) + '% и выше)?\n\nВ каждой паре вторая запись будет '
      + 'удалена, её данные перенесутся в первую: пустые поля заполнятся, телефоны и почты объединятся, '
      + 'заполненные поля первой записи не изменятся.\n\nСостояние каждой первой записи сохранится '
      + 'версией — слияние видно и откатываемо в «Версиях» контакта.\n\nПары с меньшей уверенностью '
      + 'останутся — их видно в списке и можно объединить по одной.')) return;
  try {
    const d = await api('/api/miniapp/uch/bulk/merge', {method:'POST',
      body:JSON.stringify({pairs: sure.map(p => ({primary_id: p.contact_a.id, secondary_id: p.contact_b.id}))})});
    // Движок пропускает пару, если контакт уже слит или не принадлежит
    // владельцу. Промолчать о пропущенных значит соврать, что слилось всё.
    const skipped = Number(d.skipped || 0);
    toast(skipped
      ? `✅ Объединено пар: ${num(d.merged||0)} · пропущено: ${num(skipped)}`
      : `✅ Объединено пар: ${num(d.merged||0)}`);
    detectDuplicates();
  } catch(e) { toast('⚠️ ' + errRu(e,'Ошибка')); }
}

// Доверие контакта показано в его карточке («Доверие: N%»), но писал его
// только update_trust_scores — а зваться он мог лишь через ручку
// /api/miniapp/uch/trust/update, которую не звал никто. То есть показатель был
// пуст у всех контактов всегда, и строка в карточке не появлялась ни разу.
async function recomputeContactTrust() {
  toast('🛡 Считаю доверие…');
  try {
    const d = await api('/api/miniapp/uch/trust/update', {method:'POST', body:'{}'});
    const n = Number(d.updated || 0);
    toast(n
      ? `✅ Доверие пересчитано · ${num(n)} ${plural(n,'контакт','контакта','контактов')}`
      : 'Контактов пока нет — считать нечего');
    // Карточка открытого контакта показывает старое значение, пока список не
    // перечитан: пересчёт без обновления выглядел бы как «ничего не произошло».
    if (typeof loadContacts === 'function') loadContacts();
  } catch(e) { toast('⚠️ ' + errRu(e,'Не удалось пересчитать доверие')); }
}

async function detectDuplicates() {
  // Экран открывается ЗДЕСЬ, а не в вызывающем: функция служит и входом с плитки
  // «🔍 Дубликаты», и кнопкой «🔄 Проверить» внутри самого экрана. Без push плитка
  // была немой: запрос уходил, HTML писался в скрытый экран, пользователь не видел
  // ничего. Соседние плитки (openUchConflicts/openUchGraph/openUchSmartTags) push
  // делают — эта одна выпадала из ряда. push на уже открытый экран идемпотентен.
  push('s-uchduplicates');
  txt('dupBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/uch/duplicates');
    const dupes = d.duplicates||[];
    DUP_PAIRS = dupes;
    if (!dupes.length) {
      txt('dupBody', d.skipped_groups
        ? empty('⚠️','Сравнение неполное','Группы контактов с одинаковым номером или ником слишком велики — в них дубли не искались')
        : empty('✅','Дубликатов нет','Все контакты уникальны'));
      return;
    }
    let html = `<div style="padding:12px 16px;font-size:var(--fs-md);color:var(--hint)">Найдено ${dupes.length} ${plural(dupes.length,'возможный дубликат','возможных дубликата','возможных дубликатов')}</div>`;
    // Несравнённые группы называем вслух: срезанный список дублей читается как
    // «больше дублей нет», и владелец закрывает экран с этим выводом.
    if (d.skipped_groups) {
      html += `<div class="field-note" style="padding:0 16px 8px">Не сравнивались ${num(d.skipped_groups)} ${plural(d.skipped_groups,'группа','группы','групп')} контактов с одинаковым номером или ником — слишком много записей с одним значением. Почистите такие значения, и пары из них появятся здесь.</div>`;
    }
    // Пакетное объединение показываем только когда оно что-то сделает.
    const sure = dupes.filter(x => Number(x.confidence) >= DUP_SURE).length;
    if (sure > 1) {
      html += `<div style="padding:0 16px 10px"><button class="btn btn-p" style="width:100%" onclick="mergeAllDuplicates()">🔀 Объединить ${num(sure)} ${plural(sure,'надёжную пару','надёжные пары','надёжных пар')} (≥${Math.round(DUP_SURE*100)}%)</button>
        <div class="field-note" style="padding:6px 2px 0">Остальные останутся в списке — их видно по одной</div></div>`;
    }
    dupes.forEach(dp=>{
      html += `<div class="li" style="margin:0 16px 8px">
        <div class="li-body"><div class="li-name">${esc(dp.contact_a.name)} ↔ ${esc(dp.contact_b.name)}</div><div class="li-sub">${Math.round(dp.confidence*100)}% · ${esc((dp.reason_labels||dp.reasons||[]).join(', '))}</div></div>
        <div class="li-right"><button class="btn btn-s" style="padding:4px 10px;font-size:var(--fs-sm)" onclick="mergeContacts('${dp.contact_a.id}','${dp.contact_b.id}')">Объединить</button></div></div>`;
    });
    txt('dupBody', html);
  } catch(e) { txt('dupBody', errHtml(errRu(e), retryCall('detectDuplicates'))); }
}

async function mergeContacts(primary, secondary) {
  // Подтверждение обязано говорить, ЧТО произойдёт: «Объединить контакты?»
  // не отвечало на главный вопрос — какой из двух останется.
  //
  // Обещание «данные перенесутся» тут стояло и РАНЬШЕ, а движок при этом
  // просто удалял вторую запись, не перенося ни одного поля: телефон, почта
  // и заметки второго контакта исчезали. Теперь перенос настоящий, и после
  // слияния можно сказать, что именно переехало.
  // Что именно переедет, спрашиваем у сервера теми же правилами, которыми
  // слияние и работает: «данные перенесутся» без перечисления — это опять
  // обещание, которое нечем проверить.
  let prev = null;
  try {
    prev = await api('/api/miniapp/uch/merge?primary_id=' + encodeURIComponent(primary)
      + '&secondary_id=' + encodeURIComponent(secondary));
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось посмотреть, что переедет')); return; }
  const moving = (prev && prev.taken) || [];
  const what = moving.length
    ? 'Переедет ' + num(moving.length) + ' ' + plural(moving.length,'поле','поля','полей') + ':\n\n'
      + moving.map(c => '• ' + c.label + ': ' + verVal(c.to)).join('\n')
    : 'Переносить нечего: всё, что есть во второй записи, уже есть в первой.';
  // Кроме полей на второй записи висят сделка, касания и группы. Раньше
  // слияние их молча удаляло; теперь они переезжают — и об этом надо сказать.
  const at = (prev && prev.attached) || {};
  const extra = [];
  if (at.deal) extra.push('сделка CRM');
  if (at.touches) extra.push('касаний: ' + num(at.touches));
  if (at.groups) extra.push('групп: ' + num(at.groups));
  const extraTxt = extra.length ? '\n\nТакже переедет: ' + extra.join(', ') + '.' : '';
  if (!await askConfirm('Объединить два контакта в один?\n\n' + what + extraTxt
      + '\n\nВторая запись будет удалена. Заполненные поля первой не изменятся.'
      + '\n\nСостояние первой записи сохранится версией — слияние можно откатить в «Версиях».')) return;
  try {
    const d = await api('/api/miniapp/uch/merge', {method:'POST', body:JSON.stringify({primary_id:primary, secondary_id:secondary})});
    const got = (d && d.absorbed_fields) || [];
    toast(got.length
      ? '✅ Объединены · перенесено полей: ' + num(got.length)
      : '✅ Объединены · переносить было нечего');
    detectDuplicates();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openUchConflicts() {
  push('s-uchconflicts');
  txt('confBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/uch/conflicts');
    const conflicts = d.conflicts||[];
    if (!conflicts.length) { txt('confBody', empty('✅','Расхождений нет',
      'Конфликт появляется, когда один и тот же контакт пришёл из двух источников с разными данными',
      {label:'📇 К контактам', fn:'openContacts()'})); return; }
    let html = '';
    conflicts.forEach(c=>{
      html += `<div class="li" style="margin:0 16px 8px"><div class="li-body"><div class="li-name">${esc(c.first_name||'')} ${esc(c.last_name||'')} · ${esc(c.field_name)}</div><div class="li-sub">A: ${esc(c.value_a||'')} vs B: ${esc(c.value_b||'')}</div></div>
        <div class="li-right col" style="gap:4px">
          <button class="btn btn-s" style="padding:3px 8px;font-size:var(--fs-xs)" onclick="resolveConflict(${c.id},'accepted','${escJs(c.value_a||'')}')">A</button>
          <button class="btn btn-s" style="padding:3px 8px;font-size:var(--fs-xs)" onclick="resolveConflict(${c.id},'accepted','${escJs(c.value_b||'')}')">B</button>
        </div></div>`;
    });
    txt('confBody', html);
  } catch(e) { txt('confBody', errHtml(errRu(e), 'openUchConflicts()')); }
}

async function resolveConflict(id, resolution, value) {
  try {
    await api('/api/miniapp/uch/conflicts/'+id+'/resolve', {method:'POST', body:JSON.stringify({resolution, value})});
    toast('✅ Конфликт разрешён');
    openUchConflicts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function clearContactDetailContext() {
  contactDetailRead = CURRENT_CONTACT_ID = null;
  window._cdContact = window._cdSources = window._cdGroups = null;
  document.getElementById('cdActions').style.display = 'none';
}

function resumeContactDetail() {
  const card = contactDetailRead;
  if (!card || document.getElementById('cdBody').firstElementChild !== card.content) return;
  if (card.scope !== _editorAuth() || card.scope.proof !== _deviceProof) {
    clearContactDetailContext();
    txt('cdBody',errHtml('Сеанс изменился. Откройте контакт заново.',null));
  } else if (card.nav !== STACK_REV && !CURRENT_CONTACT_ID) {
    txt('cdBody',errHtml('Загрузка прервана.',retryCall('openContactDetail',card.id)));
  }
}

function currentContactRefresh() {
  const id = CURRENT_CONTACT_ID, card = contactDetailRead;
  const valid = () => CURRENT_CONTACT_ID === id && contactDetailRead === card &&
    card.scope === _editorAuth() && card.scope.proof === _deviceProof &&
    document.getElementById('cdBody').firstElementChild === card.content &&
    STACK.includes('s-contactdetail') && document.getElementById('cdActions').style.display === 'flex';
  const live = () => valid() && document.getElementById('s-contactdetail').classList.contains('show');
  return id && card && live() ? {id,scope:card.scope,valid,live} : null;
}

async function loadContacts(append=false, opts=null) {
  opts = opts || {};
  cgRenderBanner();           // фильтр по группе виден всегда, пока он включён
  // Числа на чипах стадий от поиска не зависят: при наборе их не перечитываем.
  if (!append && !opts.fromSearch) refreshStageCounts();
  if (!append) { clearTimeout(_contactSearchTimer); CONTACT_OFFSET = 0; }
  const seq = ++CONTACT_LOAD_SEQ;
  // Единый путь: поиск КОМБИНИРУЕТСЯ с фильтрами (пол/стадия/…) и совпадает с
  // резолвером сегмента — «вижу одно, действую по тому же». Одна пагинация.
  const params = contactFilterParams();
  params.set('limit', CONTACT_PAGE);
  params.set('offset', CONTACT_OFFSET);
  const url = '/api/miniapp/uch/contacts?' + params.toString();
  const paged = true;
  try {
    const d = await api(url);
    if (seq !== CONTACT_LOAD_SEQ) return;   // пришёл ответ на устаревший запрос
    const contacts = d.results||d.contacts||[];
    const total = (d.total!=null) ? d.total : contacts.length;
    CONTACT_SLICE_TOTAL = total;   // для выгрузки: «сколько выгружу» = «сколько вижу»
    if (!append && !contacts.length) {
      // Пустой список врал: на любом пустом ответе он предлагал
      // «Синхронизируйте аккаунты» — в том числе владельцу с тысячами
      // контактов, который просто набрал запрос с опечаткой или сузил фильтр.
      // Теперь причина называется та, которая есть.
      const q = (document.getElementById('contactSearch')?.value||'').trim();
      const other = contactFilterParams(); other.delete('search');
      if (q) {
        txt('contactsList', empty('🔍','Ничего не найдено',
          'Поиск понимает @ник, #тег, company: и phone:'));
        contactSuggest(q);
      } else if ([...other.keys()].length) {
        txt('contactsList', empty('🔍','В этом срезе нет контактов',
          'Снимите фильтр или выберите другой'));
      } else {
        txt('contactsList', empty('📇','Нет контактов','Синхронизируйте аккаунты для загрузки'));
      }
      return;
    }
    const rowsHtml = contacts.map(c=>{
      const name = [c.first_name,c.last_name].filter(Boolean).join(' ')||c.username||'#'+c.telegram_user_id;
      const sub = [c.username?'@'+c.username:'', c.phones&&c.phones.length?c.phones[0]:'', c.company||''].filter(Boolean).join(' · ');
      const meta = [
        c.registered_estimate ? '📅 ≈'+String(c.registered_estimate).slice(0,7) : '',
        c.is_verified ? '✅ verified' : '',
        c.is_mutual ? '↔ взаимный' : '',
        lastSeenLabel(c.last_seen_type, c.last_seen_at),
      ].filter(Boolean).join(' · ');
      const sel = CONTACT_SELECT_MODE ? `onclick="event.stopPropagation();toggleContactCheck('${escJs(c.id)}',this)" style="border:2px solid transparent;border-radius:14px"` : '';
      return `<div class="li tap" ${sel} onclick="${CONTACT_SELECT_MODE?'':'openContactDetail(\''+esc(c.id)+'\')'}">
        <div class="ava" style="background:${c.color_label||'rgba(96,165,250,.16)'};color:var(--text)">${c.is_premium?'💎':'👤'}</div>
        <div class="li-body">
          <div class="li-name">${esc(name)} ${c.is_favorite?'⭐':''}</div>
          <div class="li-sub">${esc(sub)}</div>
          ${meta?`<div class="li-sub" style="opacity:.7;font-size:var(--fs-xs)">${esc(meta)}</div>`:''}
          ${c.crm?`<div class="li-sub">${crmAct('row',c.crm)}</div>`:''}
        </div>
        ${CONTACT_SELECT_MODE?'':`<div class="li-right"><span class="chev">›</span></div>`}
      </div>`;
    }).join('');
    const listEl = document.getElementById('contactsList');
    document.getElementById('contactsMore')?.remove();
    if (append) { listEl.insertAdjacentHTML('beforeend', rowsHtml); }
    else { listEl.innerHTML = rowsHtml; }
    if (paged) {
      CONTACT_OFFSET += contacts.length;
      // «Показать ещё» — иначе список молча обрывался на первой странице (видно
      // «лишь десятки» при тысячах контактов).
      if (CONTACT_OFFSET < total) {
        listEl.insertAdjacentHTML('beforeend',
          `<button id="contactsMore" class="btn btn-s" style="width:100%;margin:8px 0" onclick="uxMoreGuard(this,()=>(loadContacts(true)))">Показать ещё · ${num(CONTACT_OFFSET)} из ${num(total)}</button>`);
      }
    }
  } catch(e) {
    if (seq !== CONTACT_LOAD_SEQ) return;
    if(!append) txt('contactsList', errHtml(errRu(e),'loadContacts()')); else toast('⚠️ '+errRu(e,'Ошибка'));
  }
}

// Открыть состав сохранённого сегмента в обычном списке контактов. Имя и число
// не говорят, КТО внутри, а «Написать» по сегменту — массовая отправка: увидеть
// людей до отправки важнее, чем доверять подписи.
function viewSavedSegment(id, name) {
  CONTACT_SEGMENT = {id, name: name || 'Сегмент'};
  CONTACT_FILTER = null; CONTACT_GENDER = null; CONTACT_STAGE = null;
  CONTACT_GROUP = null; CONTACT_ACCOUNT = null;
  CONTACT_SELECTED.clear();
  const q = document.getElementById('contactSearch'); if (q) q.value = '';
  document.querySelectorAll('#contactFilterSeg [data-f]').forEach(b => b.classList.remove('on'));
  push('s-contacts');
  txt('contactsList',_spinnerHtml);
  loadContacts();
}

// Выйти из просмотра состава сегмента обратно в обычный список.
function contactClearSegment() {
  CONTACT_SEGMENT = null;
  cgRenderBanner();
  loadContacts();
  loadContactStats();
}
