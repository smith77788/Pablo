'use strict';
/* Каналы и рассылки: список и массовые действия по каналам, закреп последнего поста, статистика роста, окно рассылки.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Channels ────────────────────────────────────────────────────
async function loadMoreChannels() {
  const generation = CH_GENERATION, scope = _chQuery(0), offset = CH_OFFSET;
  if (CH_LOADED_SCOPE !== scope || CH_LOADING || CH_PAGING_INCOMPLETE || offset >= CH_TOTAL) return;
  CH_LOADING = true;
  const box = document.getElementById('chLoadMore');
  if (box) box.innerHTML = '<div class="spin-wrap" style="padding:8px"><div class="spin"></div></div>';
  try {
    const d = await api(_chQuery(offset));
    if (!_chCurrent(generation, scope)) return;
    const more = d.channels||[];
    if (d.counts) CH_COUNTS = d.counts;
    // Страница могла вернуться пустой (каналы удалили между запросами) — тогда
    // дальше идти некуда, иначе кнопка «загрузить ещё» осталась бы вечной.
    if (!more.length) {
      // The snapshot changed between requests; do not certify completeness.
      CH_PAGING_INCOMPLETE = true;
      CH_TOTAL = CUR_CHANNELS.length;
    }
    else {
      const known = new Set(CUR_CHANNELS.map(c=>String(c.channel_id)));
      for (const c of more) {
        const id = String(c.channel_id);
        if (known.has(id)) CH_PAGING_INCOMPLETE = true;
        else { known.add(id); CUR_CHANNELS.push(c); }
      }
      CH_OFFSET += more.length;
      if (d.total!=null) {
        // A changed count proves drift even when the next offset never overlaps.
        if (d.total!==CH_TOTAL) CH_PAGING_INCOMPLETE = true;
        CH_TOTAL = d.total;
      }
    }
    txt('ch-cnt', 'Найдено: '+CH_TOTAL);
    renderChFilterChips();
    renderChannels();
    if (CH_SEL_MODE) updateChSelBar();
  } catch(e) {
    if (!_chCurrent(generation, scope)) return;
    toast('⚠️ '+(errRu(e,'Ошибка')));
    if (box) box.innerHTML = '<button class="btn btn-s" onclick="loadMoreChannels()" style="width:100%;font-size:var(--fs-md);padding:10px">↺ Повторить загрузку</button>';
  } finally { if (_chCurrent(generation, scope)) CH_LOADING = false; }
}

function onChSearch(v) {
  const value = (v||'').trim().toLowerCase();
  if (value === CH_SEARCH) return;
  CH_SEARCH = value;
  _chInvalidate();
  _chSearchT = setTimeout(reloadChannels, 300);
}

function filterChannels(mode) {
  CH_FILTER = mode;
  try { tg.HapticFeedback?.selectionChanged(); } catch(_) {}
  reloadChannels();
}

function resetChFilters() {
  CH_SEARCH = ''; CH_FILTER = 'all';
  const i = document.getElementById('chSearch'); if (i) i.value = '';
  reloadChannels();
}

// Аргумент больше не нужен: срез всегда считается от CUR_CHANNELS, чтобы поиск,
// фильтр и «Выбрать все» не могли разойтись между собой.
// Замена заблокированного канала — только по нажатию владельца. Сервер ставит
// операцию создания канала с тем же названием и описанием, а после создания
// передаёт новому каналу ведение старого. Создание необратимо — спрашиваем.
async function replaceBlockedChannel(chId, btn) {
  if (!await askConfirm('Создать новый канал на замену заблокированному?\n\nНазвание и описание будут те же, автопостинг перейдёт к новому каналу. Подписчики не переносятся — Telegram этого не позволяет. Отменить создание нельзя.')) return;
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/miniapp/channel/'+chId+'/replace', {method:'POST', body:JSON.stringify({confirm:true})});
    toast(r.already ? '⏳ Замена уже в очереди' : '✅ Замена поставлена в очередь — новый канал появится в списке');
  } catch(e) {
    toast('⚠️ '+errRu(e,'Не удалось поставить замену'));
    if (btn) btn.disabled = false;
  }
}

// ── Режим выбора каналов и массовые действия ────────────────────
function toggleChSelMode() {
  CH_SEL_MODE = !CH_SEL_MODE;
  CH_SELECTION_REV++;
  delete FX_LAST.channels;
  CH_SEL.clear();
  const btn = document.getElementById('chSelToggle');
  if (btn) btn.textContent = CH_SEL_MODE ? '✖️ Отмена' : '☑️ Выбрать';
  document.getElementById('chSelBar').style.display = CH_SEL_MODE ? '' : 'none';
  syncSelBarGap('chSelBar');
  renderChannels();
  updateChSelBar();
}

function toggleChSel(id, ev) {
  if (!CH_SEL_MODE || CH_LOADED_SCOPE !== _chQuery(0)) return;
  id = Number(id);
  CH_SELECTION_REV++;
  if (!fleetRangePick('channels', _chFiltered().map(c=>Number(c.channel_id)), CH_SEL, id, ev)) {
    if (CH_SEL.has(id)) CH_SEL.delete(id); else CH_SEL.add(id);
  }
  renderChannels();
  updateChSelBar();
}

// «Все» — это все, кто сейчас в списке после поиска и среза. Раньше сюда
// попадала вся ЗАГРУЖЕННАЯ страница, тогда как в шапке стояло полное число: при
// 700 каналах и странице в 500 массовое действие молча уходило по неполному
// набору, а подтверждение обещало «в 500 каналах».
function chSelAll() {
  if (!CH_SEL_MODE || CH_LOADED_SCOPE !== _chQuery(0)) return;
  CH_SELECTION_REV++;
  const list = _chFiltered();
  list.forEach(c=>CH_SEL.add(Number(c.channel_id)));
  renderChannels(); updateChSelBar();
  if (CH_OFFSET < CH_TOTAL) {
    toast(`Выбрано ${list.length} · загружено ${CUR_CHANNELS.length} из ${CH_TOTAL}`);
  }
}

function chSelClear() { CH_SELECTION_REV++; delete FX_LAST.channels; CH_SEL.clear(); renderChannels(); updateChSelBar(); }

function openChMass(op) {
  if (!CH_SEL.size) { toast('❗ Выберите хотя бы один канал'); return; }
  CHM_OP = op;
  CHM_TARGETS = [...CH_SEL];
  const cfg = {
    post:{t:'📤 Пост в каналы', h:`Текст будет опубликован в ${CH_SEL.size} каналах. Разметка: **жирный** __курсив__ ~~зачёркнутый~~ ||спойлер|| \`код\` [подпись](https://ссылка), строка с «> » — цитата. Спинтакс {A|B} — свой вариант на канал (меньше палева).`, ph:'Текст поста… **важное**, [ссылка](https://t.me/...), спинтакс {Привет|Здравствуйте}!'},
    title:{t:'📛 Новое название', h:`Название изменится в ${CH_SEL.size} каналах.`, ph:'Новое название…'},
    about:{t:'✏️ Новое описание', h:`Описание изменится в ${CH_SEL.size} каналах.`, ph:'Новое описание…'},
    username:{t:'🔗 Новый username', h:'Без @. Применяется по одному каналу (username уникален).', ph:'newusername'},
  }[op];
  document.getElementById('chmTitle').textContent = cfg.t;
  document.getElementById('chmHint').textContent = cfg.h;
  const ta = document.getElementById('chmValue');
  ta.placeholder = cfg.ph; ta.value=''; ta.rows = op==='post'?5:2;
  document.getElementById('chmErr').textContent='';
  showModal('mo-chan-mass');
}

async function submitChMass() {
  const errEl = document.getElementById('chmErr'); errEl.textContent='';
  const val = document.getElementById('chmValue').value.trim();
  if (!val) { errEl.textContent='Введите значение'; return; }
  // Публикация в N каналов необратима → осознанное подтверждение (как mass_publish/
  // invite). Правки метаданных (title/about/username) обратимы — без подтверждения.
  const body = {op:CHM_OP, channel_ids:CHM_TARGETS};
  const count = body.channel_ids.length;
  if (!count) { errEl.textContent='Выберите каналы заново'; return; }
  if (body.op==='post' && !await askConfirm(`Опубликовать пост в ${count} ${plural(count,'канал','канала','каналов')}? После публикации отменить нельзя.\n\nСовет: каждый канал получит свой вариант, если использовать Spintax {A|B}.`)) return;
  if (body.op==='post') body.text = val; else body.value = val.replace(/^@/,'');
  const btn=document.getElementById('chmBtn'); btn.disabled=true; btn.textContent='Применяю…';
  try {
    const r = await api('/api/miniapp/channels/mass', {method:'POST', body:JSON.stringify(body)});
    toast(`✅ Поставлено в очередь для ${r.count??count} каналов`);
    closeModal('mo-chan-mass'); toggleChSelMode();
  } catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='Применить'; }
}

// Убрать из управления несколько каналов разом (Infragram-side: сам канал в
// Telegram не трогаем). Паритет с одиночным «убрать канал».
async function bulkDeleteChannels() {
  const ids = [...CH_SEL];
  if (!ids.length) { toast('❗ Выберите хотя бы один канал'); return; }
  if (!await askConfirm(`Убрать ${ids.length} ${plural(ids.length,'канал','канала','каналов')} из управления?\n\nСам канал в Telegram не трогаем — Infragram просто перестаёт им управлять. Вернуть можно повторным добавлением.`)) return;
  try {
    const r = await api('/api/miniapp/channels/bulk_delete', {method:'POST', body:JSON.stringify({channel_ids:ids})});
    toast(`🗑 Убрано из управления: ${r.deleted||0} из ${r.requested||ids.length}`);
    toggleChSelMode();
    loadChannels();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function runChMass(op) {
  const ids = [...CH_SEL];
  if (!ids.length) { toast('❗ Выберите хотя бы один канал'); return; }
  if (op==='promote' && !await askConfirm(`Назначить аккаунты администраторами в ${ids.length} ${plural(ids.length,'канале','каналах','каналах')}?`)) return;
  try {
    const r = await api('/api/miniapp/channels/mass', {method:'POST', body:JSON.stringify({op, channel_ids:ids})});
    toast(`✅ Поставлено в очередь для ${r.count??ids.length} каналов`);
    toggleChSelMode();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openChannel(chId) {
  const seq = ++_chCardSeq, session = _editorAuth();
  const matches = () => seq === _chCardSeq && session === _editorAuth();
  const visible = () => seq === _chCardSeq && document.getElementById('s-chdetail')?.classList.contains('show');
  const active = () => visible() && matches();
  const expected = typeof chId === 'string' ? chId
    : Number.isSafeInteger(chId) ? String(chId) : '';
  // Compare decimal text to the PostgreSQL bigint endpoints without rounding.
  const negative = expected[0] === '-';
  const magnitude = negative ? expected.slice(1) : expected;
  const validId = /^[1-9]\d{0,18}$/.test(magnitude)
    && (magnitude.length < 19 || magnitude <= (negative ? '9223372036854775808' : '9223372036854775807'));
  const resourceMenu = prepareResourceCardMenu('chd-resource-menu', 'channel', chId);
  const c = validId && CUR_CHANNELS.find(x => catalogResourceId(x, 'channel') === expected);
  const name = c?(c.title||(c.username?'@'+c.username:'Канал #'+chId)):'Канал';
  txt('chd-name', esc(name));
  txt('chd-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  push('s-chdetail');
  const cardDepth = STACK.length;
  if (!validId) {
    txt('chd-body', invalidResourceNotice('Не удалось определить точный ID. Откройте карточку из списка.'));
    return;
  }
  try {
    const primaryDepth = STACK.length;
    const retained = () => STACK[primaryDepth - 1] === 's-chdetail' && matches();
    const d = await api('/api/miniapp/channel/'+expected, {editorScope:session, editorActive:retained});
    if (!visible()) return;
    if (!matches()) throw new Error('Сеанс изменился');

    // Не смешиваем данные другой карточки с действиями по запрошенному ID.
    const returned = d?.channel;
    const numericId = returned?.channel_id;
    if (numericId !== Number(expected) || !Number.isInteger(numericId)
        || ('channel_id_text' in returned ? returned.channel_id_text : Number.isSafeInteger(numericId) && String(numericId)) !== expected) {
      throw new Error('Ответ не совпал с выбранным каналом или чатом.');
    }
    const html = buildChDetail(d);
    if (returned.title) txt('chd-name', esc(returned.title));
    txt('chd-body', html);
    resourceMenu(returned);
    loadChAutoposts(expected, 'chdAutoposts', {session,matches,active});  // screens/channel_manage.js
    bindChNames(expected, matches, active, session, cardDepth);
  } catch(e) {
    if (!visible()) return;
    if (!matches()) {
      txt('chd-name', 'Канал');
      // Do not retry an old resource automatically after authorization changed.
      txt('chd-body', errHtml('Сеанс изменился. Откройте карточку заново из списка.', null));
      return;
    }
    txt('chd-body', errHtml(errRu(e), retryCall('openChannel', chId)));
  }
}

// История названий канала. Таблицу `channel_identity_history` исполнитель
// переименования писал всегда, а читать её было нечем: прежнее название канала
// не хранилось больше НИГДЕ (`managed_channels.title` переписывает тот же
// исполнитель), поэтому после массового переименования сети владелец не мог
// узнать, как каналы назывались до него.
// Состояние живёт у конкретного DOM-элемента: ни переход на другой ресурс,
// ни поздний ответ, ни открытое окно подтверждения не меняют цель запроса.
function bindChNames(chId, matches, isVisible, session, cardDepth) {
  const box = document.getElementById('chdNames');
  if (!box) return;
  const fold = box.closest('details');
  if (!fold) return;
  const isCurrent = () => box.isConnected && matches();
  const canRead = () => STACK[cardDepth-1] === 's-chdetail' && isCurrent();
  const state = {chId, box, isCurrent, isVisible, session, canRead,
    rows: [], offset: 0, total: null, pending: false, attempted: false, error: ''};
  const loadWhenOpen = () => {
    if (fold.open && !state.attempted) loadChNames(state);
  };
  fold.addEventListener('toggle', loadWhenOpen);
  loadWhenOpen();
}

async function loadChNames(state) {
  if (state.pending || !state.canRead() || !state.isVisible()) return;
  state.pending = true;
  state.attempted = true;
  state.error = '';
  _chNamesRender(state);
  try {
    const d = await api(`/api/miniapp/channel/${encodeURIComponent(state.chId)}/identity_history?offset=${state.offset}`,
      {editorScope:state.session, editorActive:state.canRead});
    if (!state.canRead()) return;
    if (!Array.isArray(d) && !Array.isArray(d?.items)) {
      throw new Error('Некорректный ответ сервера');
    }
    const page = listOf(d, 'items');
    const seen = new Set(state.rows.map(r => String(r.id)));
    for (const row of page) {
      if (row?.id == null || seen.has(String(row.id))) continue;
      state.rows.push(row);
      seen.add(String(row.id));
    }
    // Смещение относится к выдаче сервера, а не к числу строк после дедупа.
    state.offset += page.length;
    state.total = page.length ? totalOf(d, state.rows) : state.offset;
  } catch (e) {
    if (state.canRead()) state.error = errRu(e, 'Не удалось загрузить историю');
  } finally {
    state.pending = false;
    if (state.canRead()) _chNamesRender(state);
  }
}

function _chNamesRender(state) {
  const {box, rows, pending, error} = state;
  const oldFocused = box.contains(document.activeElement) ? document.activeElement.dataset.historyAction : '';
  box.innerHTML = rows.length ? '<div class="lst">' + rows.map((r, i) => {
    const src = r.source === 'revert' ? '↩ возврат'
              : r.source === 'manual' ? 'вручную' : esc(String(r.source||''));
    const reverted = r.reverted_at ? `<div class="li-sub">Отменено ${ago(r.reverted_at)}</div>` : '';
    return `<div class="li">
      <div class="li-body">
        <div class="li-name">${esc(r.old_title||'—')} → ${esc(r.new_title||'—')}</div>
        <div class="li-sub">${src} · ${ago(r.created_at)}</div>
        ${reverted}
      </div>
      ${!r.reverted_at && r.old_title
        ? `<button type="button" class="btn btn-s ui-resource-operation" data-history-action="revert-${i}">Вернуть</button>`
        : ''}
    </div>`;
  }).join('') + '</div>' : '';
  const status = document.createElement('p');
  status.className = 'hint';
  status.setAttribute('role', 'status');
  status.tabIndex = -1;
  status.dataset.historyAction = oldFocused || 'page';
  status.textContent = pending ? 'Загружается история названий…' : error
    ? 'Не удалось обновить историю. ' + error
    : rows.length ? 'Записей загружено: ' + rows.length + '.' : 'Переименований пока нет.';
  box.append(status);
  const more = state.total != null && state.offset < state.total;
  if (more || error) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn btn-s ui-resource-operation';
    button.dataset.historyAction = 'page';
    button.disabled = pending;
    button.textContent = error ? 'Повторить' : 'Показать ещё';
    button.onclick = () => loadChNames(state);
    box.append(button);
  }
  rows.forEach((row, i) => {
    const btn = box.querySelector(`[data-history-action="revert-${i}"]`);
    if (btn) btn.onclick = () => revertChName(state, row, btn);
  });
  if (oldFocused && state.isVisible() && box.closest('details')?.open) {
    const nextFocus = [...box.querySelectorAll('button[data-history-action]')].find(
      btn => btn.dataset.historyAction === oldFocused && !btn.disabled);
    (nextFocus || status).focus({preventScroll:true});
  }
}

async function revertChName(state, row, button) {
  if (state.reverting || !state.isCurrent() || !state.isVisible() || !button.isConnected) return;
  state.reverting = true;
  button.disabled = true;
  const chId = state.chId;
  try {
    if (!await askConfirm(`Вернуть каналу название «${row.old_title}»? Переименование пойдёт операцией.`)) return;
    // Если за время подтверждения открыли другой канал, не посылаем POST.
    if (!state.isCurrent() || !state.isVisible() || !button.isConnected) return;
    const r = await api(`/api/miniapp/channel/${encodeURIComponent(chId)}/identity_revert`,
      {method:'POST', body:JSON.stringify({history_id:row.id})});
    toast('Возврат названия поставлен в очередь');
    if (state.isCurrent() && state.isVisible() && r?.op_id) openOpDetail(r.op_id);
  } catch (e) {
    toast(errRu(e, 'Не удалось поставить возврат названия'));
  } finally {
    state.reverting = false;
    button.disabled = false;
  }
}

function buildChDetail(d) {
  const c = d.channel;
  const pinChannelId = catalogResourceId(c, "channel");

  // Старые кнопки передают число; меню ⋯ сохраняет точный строковый ID.
  const numericActions = Number.isSafeInteger(c.channel_id);
  const acc = d.linked_account;
  const ops = d.recent_ops;

  const name = c.title||(c.username?'@'+c.username:'Канал #'+pinChannelId);
  const initials = name.slice(0,2).toUpperCase();
  const type = c.type==='supergroup'?'💬 Супергруппа':c.type==='channel'?'📡 Канал':'💬 Чат';

  const recentOpsHtml = ops?.length ? `
    <div class="lst">${ops.map(o=>{
      const [bc,bl]=stb(o.status);
      return `<div class="li" style="cursor:default">
        <div class="ava ava-orange">⚙️</div>
        <div class="li-body"><div class="li-name">${esc(o.label||opRu(o.op_type)||'операция')}</div>
          <div class="li-sub">${progFrac(o)} · ${ago(o.created_at)}</div>
        </div>
        <span class="badge ${bc}">${bl}</span>
        ${Number.isSafeInteger(Number(o.id)) && Number(o.id) > 0
          ? `<button type="button" class="btn btn-s ui-resource-operation" onclick="openOpDetail(${Number(o.id)})" aria-label="Открыть операцию">›</button>` : ''}
      </div>`;
    }).join('')}</div>`
    : ops===null ? errHtml('Журнал недоступен', retryCall('openChannel',pinChannelId)) : '';

  return `
    <div class="profile-hdr">
      <div class="profile-ava pava-purple">${esc(initials)}</div>
      <div class="profile-name">${esc(name)}</div>
      ${c.username?`<div class="profile-sub"><button type="button" class="btn btn-s ui-profile-external" onclick="openTgUser('${escJs(c.username)}')">↗ Открыть в Telegram · @${esc(c.username)}</button></div>`:''}
      <div class="profile-badges"><span class="badge b-bl">${type}</span>${c.tg_block?' <span class="badge b-rd">⛔️ Заблокирован Telegram</span>':''}</div>
    </div>
    ${(c.tg_limits||[]).map(l => `<div class="card" style="border-left:3px solid var(--orange,#f5a524);margin:8px 0;padding:10px 12px">
      <div style="font-weight:600">${esc(l.label)}</div>
      <div class="li-sub" style="margin-top:4px">${esc(l.reason)}${l.since ? ' · замечено '+ago(l.since) : ''}. Канал работает и из автопостинга не выведен, но часть аудитории его не видит.</div>
    </div>`).join('')}
    ${c.tg_block ? `<div class="card" style="border-left:3px solid var(--red,#e5484d);margin:8px 0;padding:10px 12px">
      <div style="font-weight:600">⛔️ Канал заблокирован Telegram</div>
      <div class="li-sub" style="margin-top:4px">Причина: ${esc(c.tg_block.reason)} · замечено ${ago(c.tg_block.since)}. Данные сохранены. Автопостинг и рассылки приостановлены.</div>
      ${c.tg_block.replaced_by
        ? `<div class="li-sub">🔁 Заменён новым каналом.</div>`
        : numericActions ? `<button class="btn btn-p" onclick="replaceBlockedChannel('${escJs(String(c.channel_id))}', this)">🔁 Заменить канал</button>` : ''}
    </div>` : ''}

    ${numericActions ? `<div class="ui-resource-actions" role="group" aria-label="Действия">
      ${c.tg_block ? '' : `<button class="btn btn-p" onclick="openChPostModal(${c.channel_id})">📝 Опубликовать</button>`}
      ${c.role==='member' ? '' : `<button class="btn btn-s" onclick="openChSettings('${escJs(String(c.channel_id))}')">⚙️ Настройки</button>`}
    </div>
    ${UI.resourceFold('Публикации и оформление', '', `
      <div class="ui-resource-grid">
        ${pinChannelId ? `<button class="btn btn-s" onclick="pinLastPost('${escJs(pinChannelId)}')">📌 Закрепить пост</button>` : ''}
        <button class="btn btn-s" onclick="openChanEdit(${c.channel_id})">✏️ Изменить</button>
        <button class="btn btn-s" onclick="openChAutopost([${c.channel_id}])">🔁 Автопостинг</button>
        <button class="btn btn-s" onclick="openChScheduled([${c.channel_id}])">🗓 Отложенные посты</button>
      </div>
      <div id="chdAutoposts"></div>`)}` :
    '<p class="field-note">Действия в меню ⋯.</p>'}
    ${UI.resourceFold('История названий', '', '<div id="chdNames"></div>')}
    ${numericActions ? `${UI.resourceFold('Участники и доступ', 'Ссылки и права', `
      <div class="ui-resource-grid">
        <button class="btn btn-s" onclick="getChannelInviteLink(${c.channel_id})">🔗 Ссылка</button>
        <button class="btn btn-s" onclick="promoteChannel(${c.channel_id})">👑 Админы</button>
        <button class="btn btn-s" onclick="openMassInviteForChannel(${c.channel_id})">👥 Инвайтинг</button>
        <button class="btn btn-s" onclick="openParserForChannel(${c.channel_id})">📊 Собрать аудиторию</button>
        ${c.type==='channel' ? '' : `<button class="btn btn-p" onclick="startChatWarmup('${escJs(c.username||'')}', this)" style="flex:1 1 100%">🔥 Разогрев флотом</button>`}
      </div>`)}
    ${UI.resourceFold('Очистка и удаление', '', `
      <div class="ui-resource-grid">
        <button class="btn btn-s" onclick="openChDestructive('clear',[${c.channel_id}])">🧹 Очистить посты</button>
        ${c.role==='member'
        ? `<button class="btn btn-d" onclick="runChLeave([${c.channel_id}])">🚪 Покинуть</button>`
        : `<button class="btn btn-d" onclick="openChDestructive('delete',[${c.channel_id}])">💥 Удалить в Telegram</button>`}
      <button class="btn btn-s" onclick="removeChannel(${c.channel_id}, this)">🗑 Убрать из системы</button>
      </div>`)}` : ''}
    ${UI.resourceFold('Сведения', 'Статистика и владелец', `
    <div class="lst">
      <div class="row"><div class="row-ico" style="background:var(--bg-blue-16)">👥</div>
        <div class="row-body"><div class="row-name">Участников</div><div class="row-val">${num(c.member_count||0)}</div></div>
      </div>
      <div class="row"><div class="row-ico" style="background:var(--bg-purple-16)">📝</div>
        <div class="row-body"><div class="row-name">Публикаций через нас</div><div class="row-val">${num(d.posts_published||0)}</div></div>
      </div>
      ${c.username?`<div class="row">
        <div class="row-ico" style="background:var(--bg-green-16)">🔗</div>
        <div class="row-body" onclick="openTgUser('${escJs(c.username)}')" style="cursor:pointer"><div class="row-name">Ссылка</div><div class="row-val" style="color:var(--accent)">t.me/${esc(c.username)} ↗</div></div>
        <div class="row-right" onclick="copyToClipboard('https://t.me/${esc(c.username)}')"><span style="font-size:20px;cursor:pointer">📋</span></div>
      </div>`:''}
      ${pinChannelId?`<div class="row"><div class="row-ico" style="background:rgba(113,113,122,.16)">🆔</div>
        <div class="row-body"><div class="row-name">ID канала</div><div class="row-val">${esc(pinChannelId)}</div></div>
      </div>`:''}
      ${c.added_at?`<div class="row"><div class="row-ico" style="background:var(--bg-yellow-16)">📅</div>
        <div class="row-body"><div class="row-name">Добавлен</div><div class="row-val">${dt(c.added_at,'d')}</div></div>
      </div>`:''}
    </div>

    ${chGrowthHtml(d.member_growth)}

    ${acc?`
    <div class="sec" style="margin-top:8px">Аккаунт-владелец</div>
    <div class="lst">
      <div class="li tap" onclick="openAccount(${acc.id})">
        <div class="ava ava-teal">📱</div>
        <div class="li-body">
          <div class="li-name">${esc(acc.first_name||(acc.username?'@'+acc.username:acc.phone||'Аккаунт #'+acc.id))}</div>
          <div class="li-sub">${esc(acc.phone||'')}</div>
        </div>
        <span class="chev">›</span>
      </div>
    </div>`:''}

    `)}
    ${recentOpsHtml ? UI.resourceFold('Журнал ресурса', '', recentOpsHtml, ops===null) : ''}
    <div style="height:16px"></div>`;
}

// ── Закрепление последнего поста канала ─────────────────────────
async function pinLastPost(chId) {
  const exactId = typeof chId === 'string' ? chId : Number.isSafeInteger(chId) ? String(chId) : '';
  if (!/^-?[1-9]\d*$/.test(exactId)) return;
  try {
    const result = await launchWithPreview('/api/miniapp/channel/'+exactId+'/pin', {method:'POST', body:'{}'},
      `Закрепить последний на момент выполнения пост канала #${exactId}? Нужны права администратора на закрепление.`);
    if (!result) return;
    toast('📌 Закрепление поставлено в очередь');
    tg?.HapticFeedback?.impactOccurred('medium');
    if (result.op_id) pollOpResult(result.op_id, 'Закрепление поста');
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Рендер статистики роста участников канала ───────────────────
function chGrowthHtml(g) {
  if (!g || !g.current) return '';
  const fmt = v => v==null ? '—' : (v>0?'▲ +'+num(v):(v<0?'▼ '+num(v):'0'));
  const col = v => v==null?'var(--hint)':(v>0?'var(--green)':(v<0?'var(--red)':'var(--hint)'));
  const cell = (lbl,v) => `<div style="flex:1;text-align:center">
      <div style="font-size:var(--fs-xs);color:var(--hint)">${lbl}</div>
      <div style="font-weight:600;color:${col(v)}">${fmt(v)}</div></div>`;
  const ser = g.series||[];
  let spark = '';
  if (ser.length >= 2) {
    const vals = ser.map(p=>p.c), mn = Math.min(...vals), mx = Math.max(...vals), rng = (mx-mn)||1;
    spark = `<div style="display:flex;align-items:flex-end;gap:2px;height:34px;margin-top:8px">`
      + ser.map(p=>{const h=6+Math.round((p.c-mn)/rng*28);
          return `<div title="${esc(p.d)}: ${num(p.c)}" style="flex:1;height:${h}px;background:var(--accent,#6366f1);border-radius:2px;opacity:.85"></div>`;
        }).join('') + `</div>`;
  }
  const note = ser.length < 2
    ? `<div style="font-size:var(--fs-xs);color:var(--hint);text-align:center;margin-top:6px">Идёт накопление данных — динамика появится позже</div>`
    : '';
  return `
    <div class="sec" style="margin-top:8px">Рост участников</div>
    <div class="lst" style="padding:12px">
      <div style="display:flex;gap:6px">
        ${cell('За сутки', g.d1)}${cell('7 дней', g.d7)}${cell('30 дней', g.d30)}
      </div>
      ${spark}${note}
    </div>`;
}

// ── Broadcasts ──────────────────────────────────────────────────
// Поиск идёт на СЕРВЕР, а не по загруженной странице: в истории сотни
// рассылок, а на экране тридцать, и «поиск» по ним находил бы только то, что
// и так видно.
function onBcastSearch(v) {
  BCAST_SEARCH = (v || '').trim();
  clearTimeout(_bcastSearchT);
  _bcastSearchT = setTimeout(() => { BCAST_ROWS = []; loadBroadcasts(); }, 350);
}

function resetBcastSearch() {
  BCAST_SEARCH = '';
  const el = document.getElementById('bcastSearch');
  if (el) el.value = '';
  BCAST_ROWS = [];
  loadBroadcasts();
}

async function filterBcasts(status) {
  if (BCAST_LOADING) return;
  BCAST_FILTER = status || '';
  const el = document.getElementById('bcastList');
  if (el) { el.className='lst'; el.innerHTML='<div class="spin-wrap"><div class="spin"></div></div>'; }
  try {
    const d = await api(_bcastQuery(0));
    BCAST_ROWS = d.broadcasts||[];
    if (d.total != null) BCAST_TOTAL = d.total;
    if (d.counts) BCAST_COUNTS = d.counts;
    BCAST_FOUND = (d.q && d.found != null) ? d.found : null;
  } catch(e) {
    if (el) el.innerHTML = errHtml(errRu(e), `filterBcasts('${BCAST_FILTER}')`);
    return;
  }
  renderBcasts(BCAST_ROWS);
}

async function loadMoreBcasts() {
  if (BCAST_LOADING) return;
  BCAST_LOADING = true;
  const box = document.getElementById('bcastMore');
  if (box) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api(_bcastQuery(BCAST_ROWS.length));
    const known = new Set(BCAST_ROWS.map(b=>String(b.id)));
    (d.broadcasts||[]).forEach(b => { if (!known.has(String(b.id))) BCAST_ROWS.push(b); });
    if (d.total != null) BCAST_TOTAL = d.total;
    if (d.counts) BCAST_COUNTS = d.counts;
    BCAST_FOUND = (d.q && d.found != null) ? d.found : null;
  } catch(e) {
    txt('bcastMore','');
    toast('⚠️ '+errRu(e,'Не удалось догрузить'));
  } finally {
    BCAST_LOADING = false;
    renderBcasts(BCAST_ROWS);
  }
}

// «Повторить с правками»: та же рассылка тем же ботом — текст и кнопки
// подставляются в форму, дальше человек правит и отправляет как обычно.
function dupBcast(id) {
  const b = BCAST_ROWS.find(x => x.id === id); if (!b) return;
  openBcastPick();
  const sel = document.getElementById('bcastBot');
  if (sel && [...sel.options].some(o => o.value === String(b.bot_id))) sel.value = String(b.bot_id);
  const ta = document.getElementById('bcastText');
  ta.value = b.message_text || '';
  txt('bcastLen', String(ta.value.length));
  let btns = b.buttons;
  if (typeof btns === 'string') { try { btns = JSON.parse(btns); } catch(_) { btns = null; } }
  const bb = document.getElementById('bcastButtons');
  if (bb && Array.isArray(btns)) bb.value = btns.map(x => (x.text||'')+' | '+(x.url||'')).join('\n');
  updateBcastRecip();
}

// Шаблон в любое поле текста — без ухода с формы (модальное окно не теряется).
async function pickTplInto(taId, lenId) {
  let rows = [];
  try { rows = (await api('/api/miniapp/templates?limit=100')).templates || []; }
  catch(e) { toast('⚠️ '+errRu(e,'Не удалось загрузить шаблоны')); return; }
  if (!rows.length) { toast('Шаблонов пока нет — сохраните текст кнопкой «💾 В шаблоны»'); return; }
  const id = await askChoice('📝 Вставить шаблон', rows.map(t => ({
    value: t.id, label: t.name || 'Шаблон',
    sub: String(t.template?.text || '').slice(0, 80)})));
  const t = rows.find(x => x.id === id); if (!t) return;
  const ta = document.getElementById(taId); if (!ta) return;
  ta.value = t.template?.text || '';
  ta.dispatchEvent(new Event('input', {bubbles:true}));
  if (lenId) txt(lenId, String(ta.value.length));
  toast('📝 Шаблон «'+(t.name||'')+'» вставлен');
}

async function saveTextAsTpl(taId) {
  const text = (document.getElementById(taId)?.value || '').trim();
  if (!text) { toast('Сначала введите текст'); return; }
  const name = (await askPrompt('Название шаблона', {value: text.slice(0, 40)}) || '').trim();
  if (!name) return;
  try {
    await api('/api/miniapp/template', {method:'POST', body: JSON.stringify({name, text})});
    toast('💾 Шаблон «'+name+'» сохранён');
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось сохранить')); }
}

// Повтор недоставленным сперва показывает ЧИСЛО: подтверждать «только тем,
// кто не получил» вслепую владелец не должен, а отказы (журнал доставки
// вычищен, все уже получили, бота нет) видно ДО тапа, а не после.
async function resendBcast(id) {
  let plan;
  try {
    plan = await api('/api/miniapp/broadcast/' + id + '/resend/preview');
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось посчитать недоставленных')); return; }
  if (!await askConfirm('Отправить повторно? ' + plan.words + '.')) return;
  try {
    const d = await api('/api/miniapp/broadcast/'+id+'/resend', {method:'POST'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('↻ Повтор запущен · '+num(d.total_users)+' получателей');
    LOADED['broadcasts']=false; if (CUR==='broadcasts') { LOADED['broadcasts']=true; loadBroadcasts(); }
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Догрузка воронок. Список отсортирован по числу активных подписчиков, то есть
// воронка БЕЗ подписчиков — та самая, которую надо починить, — стоит в конце и
// раньше уходила за потолок молча.
async function loadMoreFuns() {
  try {
    const d = await api('/api/miniapp/funnels?limit=30&offset=' + FUN_ROWS.length);
    FUN_ROWS = FUN_ROWS.concat(d.funnels||[]);
    FUN_PAGE = d.page||null;
    renderFuns();
    funTimePut();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось подгрузить')); }
}

// ── Broadcast modal ─────────────────────────────────────────────
function openBcastPick() {
  if (!BOTS.length) { toast('❗ Сначала загрузите список ботов'); goTab('bots'); return; }
  fillBcastBots(-1);
  document.getElementById('bcastText').value='';
  { const _bb=document.getElementById('bcastButtons'); if(_bb) _bb.value=''; }
  { const _bs=document.getElementById('bcastSilent'); if(_bs) _bs.checked=false; }
  { const _tb=document.getElementById('bcastTextB'); if(_tb) _tb.value=''; }
  if (typeof updateBcastAb === 'function') updateBcastAb();
  { const _sg=document.getElementById('bcastSegment'); if(_sg) _sg.value='all'; }
  // Теги — свои у каждого бота, поэтому пункты пересобираются и при СМЕНЕ
  // бота, а не только при открытии окна. Обработчик вешается отсюда, а не
  // при загрузке страницы: имя модульной функции в коде старта означало бы
  // обращение к ней до загрузки модуля
  // (tests/test_miniapp_app_modules_load_order.py).
  const _bsel = document.getElementById('bcastBot');
  if (_bsel && !_bsel.dataset.tagHook) {
    _bsel.dataset.tagHook = '1';
    _bsel.addEventListener('change', () => loadBcastTagOptions());
  }
  loadBcastTagOptions();   // теги выбранного бота — как аудитории рассылки
  // Утро аудитории: у другого бота другая аудитория и другое утро, поэтому
  // подсказка пересчитывается и при СМЕНЕ бота.
  funTimeMount();
  if (_bsel && !_bsel.dataset.timeHook) {
    _bsel.dataset.timeHook = '1';
    _bsel.addEventListener('change', () => updateBcastTime());
  }
  updateBcastTime();
  { const _sc=document.getElementById('bcastSchedule'); if(_sc) _sc.value='0'; }
  document.getElementById('bcastLen').textContent='0';
  document.getElementById('bcastErr').style.display='none';
  document.getElementById('bcastBtn').disabled=false;
  document.getElementById('bcastBtn').textContent='📢 Отправить';
  updateBcastRecip();
  _restoreBcastForm();
  document.getElementById('bcastMbg').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function buildBcastPresets() {
  const row = document.getElementById('bcastPresetRow');
  if (!row || row.dataset.built) return;
  row.innerHTML = BCAST_PRESETS.map(p =>
    `<span class="preset-chip" onclick="bcastPreset('${p.k}')">${esc(p.t)}</span>`).join('');
  row.dataset.built = '1';
}

function bcastPreset(key) {
  const p = BCAST_PRESETS.find(x => x.k === key);
  if (!p) return;
  const ta = document.getElementById('bcastText');
  if (!ta) return;
  ta.value = p.v;
  const len = document.getElementById('bcastLen'); if (len) len.textContent = p.v.length;
  saveDraft('bcast', p.v);
  ta.focus();
  try { tg.HapticFeedback?.impactOccurred('light'); } catch(_){}
}

function buildMpPresets() {
  const row = document.getElementById('mpPresetRow');
  if (!row || row.dataset.built) return;
  row.innerHTML = POST_PRESETS.map(p =>
    `<span class="preset-chip" onclick="mpPreset('${p.k}')">${esc(p.t)}</span>`).join('');
  row.dataset.built = '1';
}

function mpPreset(key) {
  const p = POST_PRESETS.find(x => x.k === key);
  const ta = document.getElementById('mpText');
  if (!p || !ta) return;
  ta.value = p.v;
  ta.focus();
  const len = document.getElementById('mpLen'); if (len) len.textContent = p.v.length;
  try { tg.HapticFeedback?.impactOccurred('light'); } catch(_){}
}

// Быстрый срок: «через 3 часа» заполняет ТО ЖЕ поле даты, а не заводит второй
// механизм расписания. На удалённом экране «Быстрый пост» срок был отдельным
// списком минут (schedule_minutes), и это был второй путь к той же очереди —
// со своим подтверждением и своими ошибками. Здесь один путь: поле даты.
function mpSchedIn(minutes) {
  const el = document.getElementById('mpSchedule');
  if (!el) return;
  if (!minutes) { el.value = ''; return; }
  const d = new Date(Date.now() + minutes * 60000);
  // datetime-local показывает ЛОКАЛЬНОЕ время, поэтому и кладём локальное;
  // в UTC его переводит отправка (sendMassPublish). Через toISOString() здесь
  // поле съехало бы на смещение часового пояса.
  const pad = n => String(n).padStart(2, '0');
  el.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    + `T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  try { tg.HapticFeedback?.impactOccurred('light'); } catch(_){}
}

function cmpPreset(key) {
  const p = DM_PRESETS.find(x => x.k === key);
  const ta = document.getElementById('cmpText');
  if (!p || !ta) return;
  ta.value = p.v;
  const len = document.getElementById('cmpLen'); if (len) len.textContent = p.v.length;
  ta.focus();
  try { tg.HapticFeedback?.impactOccurred('light'); } catch(_){}
}

function invitePreset(key) {
  const p = INVITE_PRESETS.find(x => x.k === key);
  if (!p) return;
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  set('massInvitePace', p.pace);
  set('massInviteBatch', p.batch);
  set('massInvitePerAcc', p.perAcc);
  try { toast(`Настройки: ${p.t}`); tg.HapticFeedback?.impactOccurred('light'); } catch(_){}
}

// Восстанавливает несохранённый черновик рассылки и последний сегмент.
function _restoreBcastForm() {
  buildBcastPresets();
  applyFormPrefs('bcast', {segment:'bcastSegment'});
  const d = loadDraft('bcast');
  if (d) {
    const ta = document.getElementById('bcastText');
    if (ta && !ta.value) {
      ta.value = d;
      const len = document.getElementById('bcastLen'); if (len) len.textContent = d.length;
      try { toast('📝 Восстановлен черновик'); } catch(_){}
    }
  }
}

function closeBcast() { document.getElementById('bcastMbg').classList.remove('show'); }

// Парсит строки «Текст | URL» в массив инлайн-кнопок Telegram
function parseInlineButtons(raw) {
  const out = [];
  (raw||'').split('\n').forEach(line=>{
    line = line.trim();
    if (!line) return;
    const i = line.lastIndexOf('|');
    if (i < 0) return;
    const txt = line.slice(0,i).trim();
    const url = line.slice(i+1).trim();
    if (txt && /^https?:\/\//i.test(url)) out.push({text:txt, url});
  });
  return out;
}

// A/B-тест: подпись под вторым текстом говорит, сколько человек получит
// каждый вариант. Без этого «пополам» — слово, а не число: на сегменте из
// семи подписчиков тест бессмыслен, и это должно быть видно ДО отправки.
function updateBcastAb() {
  const note = document.getElementById('bcastAbNote');
  const b = (document.getElementById('bcastTextB')?.value || '').trim();
  const btn = document.getElementById('bcastBtn');
  if (btn) btn.textContent = b ? '🧪 Запустить A/B-тест' : '📢 Отправить';
  if (!note) return;
  if (!b) {
    note.textContent = 'Аудитория разделится случайно пополам: половина получит первый текст, половина — второй. Что сработало лучше, видно в «Аналитике рассылок».';
    return;
  }
  const recip = parseInt(String(document.getElementById('bcastRecip')?.textContent || '').replace(/\D/g, '')) || 0;
  note.textContent = recip
    ? 'Первый текст получат ' + num(Math.floor(recip / 2)) + ', второй — ' + num(recip - Math.floor(recip / 2))
      + (recip < 40 ? '. Аудитория мала: разница между текстами на таком числе ничего не докажет.' : '. Результат сравните в «Аналитике рассылок».')
    : 'Сначала выберите бота и сегмент — тогда будет видно, сколько человек получит каждый вариант.';
}

async function sendBcast() {
  const botId = document.getElementById('bcastBot').value;
  const text = document.getElementById('bcastText').value.trim();
  const errEl = document.getElementById('bcastErr');
  errEl.style.display='none';
  if (!text) { errEl.textContent='Введите текст'; errEl.style.display='block'; return; }
  const btnsRaw = document.getElementById('bcastButtons')?.value || '';
  const buttons = parseInlineButtons(btnsRaw);
  if (btnsRaw.trim() && !buttons.length) {
    errEl.textContent='Кнопки в формате: Текст | https://ссылка'; errEl.style.display='block'; return;
  }
  const silent = !!document.getElementById('bcastSilent')?.checked;
  const textB = (document.getElementById('bcastTextB')?.value || '').trim();
  const segment = document.getElementById('bcastSegment')?.value || 'all';
  // Подпись берётся из выбранного пункта, а не из своего словаря: словарь не
  // знал ни «Спящих», ни тегов, и предпросмотр массовой отправки писал «Всем»
  // над срезом — согласие давалось не на то.
  const segEl = document.getElementById('bcastSegment');
  const segLabel = (segEl && segEl.selectedOptions[0]
    ? segEl.selectedOptions[0].textContent : 'Всем подписчикам').trim();
  const schedMin = parseInt(document.getElementById('bcastSchedule')?.value||'0')||0;
  const schedLabel = document.getElementById('bcastSchedule')?.selectedOptions[0]?.textContent || 'Сейчас';
  // Предпросмотр перед отправкой — защита от случайной рассылки
  const recip = document.getElementById('bcastRecip')?.textContent || '';
  // Свои поля подписчика подставляются (их пишут сценарии), но у кого поля
  // нет — место останется пустым, и это надо сказать ДО отправки: раньше
  // неизвестная подстановка уходила живому человеку буквально, скобками.
  const _ownTok = [...new Set((text.match(/\{\{(\w+)\}\}/g) || [])
    .map(t => t.slice(2, -2).toUpperCase()))]
    .filter(t => !['FIRST_NAME','LAST_NAME','FULL_NAME','USERNAME','BOT_NAME',
                   'DATE','DATE_SHORT','TIME'].includes(t));
  const _tokNote = _ownTok.length
    ? `\n\n🔤 Из полей подписчика: ${_ownTok.map(t=>'{{'+t+'}}').join(', ')} — у кого поля нет, место будет пустым`
    : '';
  const preview = `${schedMin>0?'Запланировать':'Отправить'} ${textB?'A/B-тест':'рассылку'}?\n\n🕐 ${schedLabel}\n👥 ${segLabel}\n📨 ${recip}\n\n«${text.slice(0,160)}${text.length>160?'…':''}»`
    + (textB?`\n\nВариант Б: «${textB.slice(0,160)}${textB.length>160?'…':''}»\n🧪 Аудитория делится пополам случайно`:'')
    + (buttons.length?`\n\n🔘 Кнопок: ${buttons.length}`:'')
    + (silent?'\n🔕 Без звука':'') + _tokNote;
  if (!await askConfirm(preview)) return;
  const btn = document.getElementById('bcastBtn');
  btn.disabled=true; btn.textContent='⏳ Отправка...';
  try {
    const payload = {bot_id:botId, text};
    if (buttons.length) payload.buttons = buttons;
    if (silent) payload.silent = true;
    if (segment !== 'all') payload.segment = segment;
    if (schedMin > 0) payload.schedule_minutes = schedMin;
    // Второй текст — это A/B-тест: движок делит аудиторию и ставит по
    // рассылке на вариант. Сегмент, кнопки, тихая отправка и отсрочка те же,
    // поэтому экран ничего не обещает мимо исполнителя.
    let d;
    if (textB) {
      d = await api('/api/miniapp/broadcast/ab_test', {method:'POST', body:JSON.stringify(
        Object.assign({}, payload, {variants: [{text, weight: 1}, {text: textB, weight: 1}]}))});
    } else {
      d = await api('/api/miniapp/broadcast', {method:'POST', body:JSON.stringify(payload)});
    }
    clearDraft('bcast');                       // отправлено — черновик больше не нужен
    saveFormPrefs('bcast', {segment});         // запоминаем выбранный сегмент
    closeBcast();
    tg.HapticFeedback?.notificationOccurred('success');
    toast(textB ? `🧪 A/B-тест запущен · ${num(d.total_users)} получателей, ${(d.broadcasts||[]).length} ${plural((d.broadcasts||[]).length,'вариант','варианта','вариантов')}`
        : schedMin>0 ? `⏰ Рассылка запланирована (${schedLabel.toLowerCase()}) · ${num(d.total_users)} получателей`
                     : '✅ Рассылка запущена · '+num(d.total_users)+' получателей');
    LOADED['broadcasts']=false; if (CUR==='broadcasts') { LOADED['broadcasts']=true; loadBroadcasts(); }
  } catch(e) {
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled=false; btn.textContent='📢 Отправить'; }
}

// Сводка блокировок Telegram над списком каналов. Блокировка — отдельное
// состояние: её ставит сверка по ответу Telegram о самом канале, это не пауза
// владельца и не временная ошибка сети. Волна — когда за час упало сразу
// несколько ресурсов: скорее сбой или пачка банов, чем поломка одного канала.
function renderChBlocks(b) {
  const el = document.getElementById('chBlocks');
  if (!el) return;
  const n = (b && b.blocked) || 0;
  const w = b && b.wave;
  if (!n && !w) { el.innerHTML = ''; return; }
  let html = '';
  if (w) {
    const parts = [];
    if (w.blocked_channels) parts.push(`${num(w.blocked_channels)} заблок.`);
    if (w.lost_channels) parts.push(`${num(w.lost_channels)} недоступно`);
    if (w.dead_bots) parts.push(`${num(w.dead_bots)} ${plural(w.dead_bots,'бот','бота','ботов')}`);
    html += `<div class="card" style="border-left:3px solid var(--red,#e5484d);margin-bottom:8px;padding:10px 12px">
      <div style="font-weight:600">🚨 Упало ${num(w.total)} ${plural(w.total,'ресурс','ресурса','ресурсов')} разом · ${ago(w.detected_at)}</div>
      <div class="li-sub" style="margin-top:4px">${parts.join(' · ')}. Похоже на волну блокировок или сбой Telegram. Заблокированные выведены из автопостинга и рассылок и вернутся в работу сами, если Telegram снимет блокировку.</div>
    </div>`;
  }
  if (n) {
    html += `<div class="li-sub" style="margin:0 2px 8px">⛔️ Заблокировано Telegram сейчас: <b>${num(n)}</b> ${plural(n,'канал','канала','каналов')} — не участвуют в автопостинге и рассылках</div>`;
  }
  el.innerHTML = html;
}

function renderChFilterChips() {
  const box = document.getElementById('chFilterChips');
  if (!box) return;
  const by = CH_COUNTS;
  const defs = [['all','Все'], ['mine','👑 Мои'], ['channel','📡 Каналы'],
                ['group','💬 Группы'], ['foreign','👤 Чужие']];
  // Без подтверждённых счётчиков оставляем фильтры доступными, но без цифр.
  const vis = defs.filter(([k]) => !by || k==='all' || by[k]>0 || k===CH_FILTER);
  if (vis.length <= 1) { box.style.display='none'; box.innerHTML=''; return; }
  box.style.display='flex';
  box.innerHTML = vis.map(([k,lbl]) =>
    `<span class="lf-chip${CH_FILTER===k?' on':''}" role="button" tabindex="0" aria-pressed="${CH_FILTER===k}" onclick="filterChannels('${k}')">${lbl}${Number.isInteger(by?.[k]) && by[k]>=0?' '+by[k]:''}</span>`).join('');
}

function updateChSelBar() {
  const el = document.getElementById('chSelCount');
  if (el) el.textContent = 'Выбрано: '+CH_SEL.size;
}

function _bcastShownTotal() {
  // Под поиском «всего» — это найденное: сервер считает его тем же условием,
  // что и выдачу. Иначе строка «показано 30 из 412» называла бы число, не
  // имеющее отношения к тому, что на экране.
  if (BCAST_FOUND != null) return BCAST_FOUND;
  if (!BCAST_FILTER) return BCAST_TOTAL;
  const c = BCAST_COUNTS || {};
  return (c[BCAST_FILTER] != null) ? c[BCAST_FILTER] : BCAST_ROWS.length;
}

function renderBcastChips() {
  const box = document.getElementById('bcastChips');
  if (!box) return;
  const c = BCAST_COUNTS || {};
  const defs = [['', 'Все', BCAST_TOTAL]].concat(
    Object.keys(c).sort().map(k => [k, stb(k)[1], c[k]]));
  // Срез, за которым никого нет, не показываем: обещание без содержания.
  const vis = defs.filter(([k,,n]) => k === '' || n > 0);
  if (vis.length <= 2) { box.style.display='none'; box.innerHTML=''; return; }
  box.style.display='flex';
  box.innerHTML = vis.map(([k,lbl,n]) =>
    `<span class="lf-chip${BCAST_FILTER===k?' on':''}" role="button" tabindex="0" aria-pressed="${BCAST_FILTER===k}" onclick="filterBcasts('${k}')">${esc(lbl)} ${String(Number(n||0))}</span>`).join('');
}

function renderBcastMore() {
  const box = document.getElementById('bcastMore');
  if (!box) return;
  const t = _bcastShownTotal();
  if (BCAST_ROWS.length >= t || !t) { box.innerHTML=''; return; }
  box.innerHTML = `<button class="btn btn-s" style="width:100%;font-size:var(--fs-md);padding:10px" onclick="uxMoreGuard(this,()=>(loadMoreBcasts()))">Загрузить ещё · показано ${String(BCAST_ROWS.length)} из ${String(t)}</button>`;
}

async function loadBroadcasts() {
  try {
    // Действие в строке не должно схлопывать догруженную историю до страницы.
    const want = Math.min(Math.max(BCAST_PAGE, BCAST_ROWS.length), 200);
    const [bd, cd, fd] = await Promise.all([
      api(_bcastQuery(0, want)),
      api('/api/miniapp/campaigns'),
      api('/api/miniapp/funnels?limit=30&offset=0'),
    ]);
    BCAST_ROWS = bd.broadcasts||[];
    BCAST_TOTAL = (bd.total != null) ? bd.total : BCAST_ROWS.length;
    BCAST_FOUND = (bd.q && bd.found != null) ? bd.found : null;
    BCAST_COUNTS = bd.counts || {};
    renderBcasts(BCAST_ROWS);
    renderCmps(cd.campaigns||[]);
    // Волны по нескольким ресурсам — свой раздел: раньше их не было нигде.
    if (typeof loadLaunchedCampaigns === 'function') loadLaunchedCampaigns();
    FUN_ROWS = fd.funnels||[];
    FUN_PAGE = fd.page||null;
    FUN_HOURS = fd.recipient_time||null;
    renderFuns();
    funTimePut();
  } catch(e) {
    txt('bcastList', errHtml(errRu(e),'loadBroadcasts()'));
    txt('bcastChips',''); txt('bcastMore','');
    txt('cmpList',''); txt('funList','');
  }
}

function renderBcasts(items) {
  const el = document.getElementById('bcastList');
  const sec = document.getElementById('bcastSec');
  if (sec) sec.textContent = BCAST_SEARCH
    ? `Найдено · ${String(items.length)} из ${String(_bcastShownTotal())}`
    : (BCAST_TOTAL
        ? `Рассылки по ботам · ${String(items.length)} из ${String(_bcastShownTotal())}`
        : 'Рассылки по ботам');
  renderBcastChips();
  if (!items.length) {
    el.className='lst';
    // Под активным срезом «рассылок нет» — неправда: они есть, просто не этого
    // статуса, и предлагать создать новую здесь не то, что нужно человеку.
    el.innerHTML = BCAST_SEARCH
      ? empty('🔍','Ничего не найдено','По запросу «' + BCAST_SEARCH + '» рассылок нет' +
              (BCAST_FILTER ? ' в этом срезе' : ''),
              {label:'✖️ Сбросить поиск', fn:'resetBcastSearch()'})
      : BCAST_FILTER
      ? empty('🔍','По этому срезу пусто','Смените срез, чтобы увидеть остальные рассылки',
              {label:'Показать все', fn:"filterBcasts('')"})
      : empty('📢','Нет рассылок','Рассылка отправляет сообщение всем подписчикам бота',
              {label:'➕ Создать рассылку', fn:'openBcastPick()'});
    renderBcastMore(); return;
  }
  el.className = 'bc-table';
  el.innerHTML = `<div class="bc-head"><span>Текст / Бот</span><span style="text-align:center">✓</span><span style="text-align:center">✕</span><span>Статус</span></div>`
    + items.map(b=>{
      const bn = b.bot_username?'@'+b.bot_username:'#'+b.bot_id;
      const txt = (b.message_text||'').substring(0,26)+((b.message_text||'').length>26?'…':'');
      const total = (b.sent_count||0)+(b.failed_count||0);
      const pct = total>0?Math.round((b.sent_count||0)/total*100):0;
      const [bc,bl]=stb(b.status);
      return `<div class="bc-row">
        <div style="overflow:hidden;min-width:0">
          <div class="bc-cell" style="font-weight:500">${esc(txt)}</div>
          <div style="font-size:var(--fs-xs);color:var(--hint);margin-top:1px">${esc(bn)}</div>
          ${b.status_note?`<div class="bc-note">${esc(b.status_note)}</div>`:''}
          ${b.status==='running'?`<div class="prog" style="width:80px;margin-top:3px"><div class="prog-fill" style="width:${pct}%"></div></div>`:''}
        </div>
        <div class="bc-num" style="color:var(--green)">${num(b.sent_count||0)}</div>
        <div class="bc-num" style="color:var(--red)">${num(b.failed_count||0)}</div>
        <div class="bc-cell" style="display:flex;align-items:center;gap:4px">
          <span class="badge ${bc}">${bl}</span>
          <span class="icon-btn sm" role="button" tabindex="0" aria-label="Повторить с правками" title="Повторить с правками" onclick="dupBcast(${b.id})">⧉</span>
          ${(['done','failed','partial'].includes(b.status) && (b.failed_count||0)>0)
            ? `<span class="icon-btn sm accent" role="button" tabindex="0" aria-label="Отправить недоставленным" title="Отправить недоставленным" onclick="resendBcast(${b.id})">↻</span>` : ''}
        </div>
      </div>`;
    }).join('');
  renderBcastMore();
}

function renderChLoadMore() {
  const box = document.getElementById('chLoadMore');
  if (!box) return;
  if (CH_PAGING_INCOMPLETE) {
    box.innerHTML = '<button class="btn btn-s" onclick="reloadChannels()">Список изменился · обновить</button>';
    return;
  }
  const loaded = CUR_CHANNELS.length;
  if (!loaded || CH_OFFSET >= CH_TOTAL) { box.innerHTML=''; return; }
  const filtering = !!(CH_SEARCH || CH_FILTER !== 'all');
  // Поиск и срез применяет сервер (_chQuery), и CH_TOTAL — это уже число
  // НАЙДЕННЫХ по всем каналам. Прежняя подпись про поиск «по загруженным»
  // осталась от поиска по загруженной странице и говорила неправду: будто
  // остальные каналы не просмотрены и искать надо, догружая страницы.
  const note = filtering
    ? `Найдено ${CH_TOTAL} по всем каналам.`
    : '';
  box.innerHTML = (note ? `<div class="lst-more-note">${esc(note)}</div>` : '')
    + `<button class="btn btn-s" onclick="uxMoreGuard(this,()=>(loadMoreChannels()))" style="width:100%;font-size:var(--fs-md);padding:10px">Загрузить ещё · показано ${loaded} из ${CH_TOTAL}</button>`;
}

// ── Время получателей ───────────────────────────────────────────

function funTimeNote() {
  // Чьё время мы знаем по его же сообщениям (services/subscriber_hours).
  // Молчать о неизвестных нельзя: владелец решил бы, что ночью не пишем
  // никому, а им шлём по языку клиента — для Владивостока это промах на 7 ч.
  const h = FUN_HOURS;
  if (!h || !h.seen) return '';
  const known = Number(h.known||0), seen = Number(h.seen||0);
  const unknown = Math.max(0, seen - known);
  if (!known) return `<div class="hint" style="margin:0 0 8px">🕰 Время получателей пока набирается: пишем по языку клиента. Нужно около дюжины сообщений от человека.</div>`;
  return `<div class="hint" style="margin:0 0 8px">🕰 Пишем по времени получателя: узнали у ${num(known)} из ${num(seen)}`
    + (unknown ? ` · остальным ${num(unknown)} — по языку клиента, пока не написали достаточно` : '')
    + `</div>`;
}

// Счётчик запросов живёт НА САМОМ ЭЛЕМЕНТЕ (data-seq), а не в переменной
// модуля и не на функции. На функции (`updateBcastTime._t`) — ссылка-значение,
// из-за неё ленивая нарезка держала всю функцию в странице первого открытия
// (services/miniapp_lazy.py). В переменной модуля — код, исполняемый при
// загрузке модуля, а это запрещено (tests/test_miniapp_app_modules_load_order.py).
// Элемент как место хранения не стоит ни байта на открытии и живёт ровно
// столько, сколько сама строка.
async function updateBcastTime() {
  // Рассылка в 23:00 по владельцу — это ночь получателя, и человек
  // просыпается от неё с мыслью отписаться. Время получателей знаем по часам
  // их собственных сообщений (services/subscriber_hours); про тех, чьё время
  // ещё не набрали, говорим прямо, а не делаем вид, что посчитали всех.
  const note = document.getElementById('bcastTimeNote');
  const opt = document.getElementById('bcastBestOpt');
  const botId = document.getElementById('bcastBot')?.value;
  if (!note || !opt) return;
  note.textContent = ''; opt.hidden = true; opt.value = '';
  if (!botId) return;
  const token = String((Number(note.dataset.seq || 0) || 0) + 1);
  note.dataset.seq = token;
  let d;
  try {
    d = await api('/api/miniapp/broadcast/best_time?bot_id='+encodeURIComponent(botId));
  } catch(e) { note.textContent = 'Время аудитории посчитать не вышло: ' + errRu(e); return; }
  if (token !== note.dataset.seq) return;  // устаревший ответ — бота уже сменили
  const known = Number(d.known||0);
  if (!known) {
    note.textContent = 'Время получателей ещё набирается: нужно около дюжины сообщений от человека.';
    return;
  }
  const awake = Number(d.awake_now||0), delay = Number(d.best_delay_hours||0);
  const best = Number(d.best_covered||0);
  if (!delay) {
    note.textContent = `Сейчас день у ${num(awake)} из ${num(known)}, чьё время мы знаем — лучше момента в ближайшие сутки нет.`;
    return;
  }
  opt.value = String(delay * 60);
  opt.textContent = `🌅 Когда у большинства утро · через ${String(delay)} ч`;
  opt.hidden = false;
  note.textContent = `Сейчас день у ${num(awake)} из ${num(known)}, чьё время мы знаем; через ${String(delay)} ч — у ${num(best)}.`;
}

// Подсказку о времени получателей вставляет модуль, а не монолит: index.html
// только худеет, и даже тернарник в двух местах выбивал его за потолок.
function funTimePut() {
  const el = document.getElementById('funList');
  const html = funTimeNote();
  if (el && html) el.insertAdjacentHTML('afterbegin', html);
}

// Пункт «утро аудитории» и подпись под выбором времени создаёт модуль:
// монолит index.html только худеет (tests/test_miniapp_layer_budget.py), и
// даже эта разметка выбивала его за потолок.
function funTimeMount() {
  const sc = document.getElementById('bcastSchedule');
  if (!sc) return;
  if (!document.getElementById('bcastBestOpt')) {
    const opt = document.createElement('option');
    opt.id = 'bcastBestOpt';
    opt.hidden = true;
    opt.value = '';
    sc.appendChild(opt);
  }
  if (!document.getElementById('bcastTimeNote')) {
    sc.insertAdjacentHTML('afterend',
      '<div class="field-note" id="bcastTimeNote"></div>');
  }
}
