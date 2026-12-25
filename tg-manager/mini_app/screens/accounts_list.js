// Экран аккаунтов: список, карточка, действия и выделение.
//
// Вынесено из инлайн-скрипта mini_app/index.html (29744 строки, из них 22275
// в одном <script>; CLAUDE.md держит это как техдолг и просит выносить
// экраны в mini_app/screens/*.js). Поведение при переносе не менялось: тела
// функций перенесены дословно вместе с комментариями.
//
// Что здесь:
//   * список — загрузка, перерисовка, догрузка страниц, обновление;
//   * карточка аккаунта и действия над ним: проверка, переавторизация,
//     включение/выключение, удаление;
//   * выделение — всё на странице, снять, вся отфильтрованная выборка;
//   * массовое: чистка подтверждённо мёртвых, выгрузка метаданных в JSON
//     (без секретов — их отдаёт ручка уже без session_str);
//   * баннеры пула и гео и две русские расшифровки для карточки: accRu
//     (состояние аккаунта) и accReasonHuman (почему пульс держит паузу).
//
// Файл подключается <script src> в конце index.html, то есть ПОСЛЕ
// инлайн-скрипта. Внутри только объявления функций (они поднимаются), а
// общие помощники — api, toast, esc, errRu, ago, empty, anCap — вызываются
// в момент клика или загрузки экрана, когда оба скрипта уже отработали.

async function accAction(id, act, confirmMsg, scope) {
  const active = () => !scope || (scope.editorActive() && scope.editorScope === _editorAuth());
  if (confirmMsg && !await askConfirm(confirmMsg)) return;
  if (!active()) return;
  try {
    const path = `/api/miniapp/account/${id}/action/${act}`;
    // Do not consume another view's receipt or start a competing scan.
    if (scope && act === 'scan' && _API_INFLIGHT.has('POST '+path+' ')) {
      toast('Сканирование уже запрошено. Проверьте результат в операциях.');
      return;
    }
    const r = await api(path, {method:'POST',...scope});
    if (!active()) return;
    toast(`✅ Поставлено в очередь (#${r.op_id})`);
    if(r.op_id) pollOpResult(r.op_id, `Действие: ${act}`, undefined, scope);
  } catch(e) { if (active()) toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function checkAccount(id) {
  try {
    const r = await api(`/api/miniapp/account/${id}/check`, {method:'POST'});
    toast(`🔍 Проверка запущена (#${r.op_id}).`);
    if(r.op_id) pollOpResult(r.op_id, 'Проверка аккаунта');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function toggleAccount(id, button, cardActive, session) {
  const revision = STACK_REV;
  const current = () => revision === STACK_REV && button.isConnected && cardActive();
  if (!current() || button.disabled) return;
  if (button.dataset.accountOperationStale) {
    await openAccount(id);
    return;
  }
  button.disabled = true;
  try {
    const r = await api(`/api/miniapp/account/${id}/toggle`,
      {method:'POST', editorScope:session, editorActive:current});
    if (!current()) return;
    if (r?.ok !== true || typeof r.is_active !== 'boolean') throw new Error('Новый статус не подтверждён');
    toast(r.is_active ? '▶️ Участие в операциях включено' : '⏸ Участие в операциях выключено');
    await openAccount(id);
  } catch(e) {
    if (!current()) return;
    toast('⚠️ '+errRu(e,'Не удалось подтвердить изменение'));
    // Read the current state before allowing another toggle. Do not replay the POST.
    await openAccount(id);
  } finally {
    if (button.isConnected) {
      if (!current()) {
        // Coming back to the same DOM does not revive the vanished action.
        // Its write may have landed: offer a fresh read, not a second toggle.
        button.dataset.accountOperationStale = '1';
        button.textContent = 'Обновить статус';
      }
      button.disabled = false;
    }
  }
}

async function deleteAccount(id, _el) {
  if (!await confirmDelete('Удалить аккаунт', _el, 'Действие необратимо.')) return;
  try {
    await api(`/api/miniapp/account/${id}`, {method:'DELETE'});
    toast('🗑 Аккаунт удалён');
    back(); loadAccounts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Re-authorization ──────────────────────────────────────
async function reauthAccount(id) {
  try {
    const r = await api(`/api/miniapp/account/${id}/action/reauth`, {method:'POST'});
    // Переавторизация интерактивна (код из Telegram) → показываем инструкцию, ведущую в бота.
    await askConfirm(errRu(r,'Переавторизация выполняется в боте: Аккаунты → 🔄 Переавторизатор → Релог.'));
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Bind every reply (including pagination) to the exact filter, sort and
// session that produced it. A late reply may never replace another slice.
let _accListState = null;

function _accUnfiltered() {
  return !ACC_SEARCH && (!ACC_FILTER || ACC_FILTER === 'all') && !ACC_STAGE_FILTER
    && !ACC_POOL_FILTER && !ACC_GEO_FILTER && !ACC_TAG_FILTER;
}

function _accListCurrent(state) {
  return state && _accListState === state && state.session === TK && state.editorScope === _editorAuth() && state.query === _accQuery(0);
}

function _accListSelectionReset() {
  ACC_SEL.clear();
  ACC_SEL_ALL_FILTERED = false;
  if (ACC_SEL_MODE) updateAccSelBar();
}

function _accListStatus(message, retry = null) {
  const list = document.getElementById('accList');
  if (!list) return;
  let note = document.getElementById('accListStatus');
  if (!message) { note?.remove(); return; }
  if (!note) {
    note = document.createElement('div');
    note.id = 'accListStatus';
    note.className = 'hint';
    note.setAttribute('role','status');
    note.style.cssText = 'padding:8px 16px;overflow-wrap:anywhere';
    list.before(note);
  }
  note.textContent = message;
  if (retry) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn btn-s';
    button.style.cssText = 'margin-top:7px;min-height:44px';
    button.textContent = 'Повторить обновление';
    button.onclick = retry;
    note.append(document.createElement('br'),button);
  }
}

function _accListPager(state, error = '') {
  const box = document.getElementById('accLoadMore');
  if (!box) return;
  const keepFocus = box.contains(document.activeElement);
  const note = (message, focus) => {
    const el = document.createElement('p');
    el.className = 'hint';
    el.setAttribute('role','status');
    el.textContent = message;
    box.append(el);
    if(focus){el.tabIndex = -1;el.focus({preventScroll:true});}
  };
  box.replaceChildren();
  if (!state.ready) return;
  if (!ACC_HAS_MORE) {
    if (keepFocus) note('Все аккаунты по фильтру загружены.',true);
    return;
  }
  if (ACC_LOADING || error) note(ACC_LOADING ? 'Загружаем следующую страницу…' : error,keepFocus&&ACC_LOADING);
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'btn btn-s';
  button.style.cssText = 'width:100%;min-height:44px;white-space:normal';
  button.disabled = ACC_LOADING;
  const count = ACC_FILTERED_TOTAL == null ? String(CUR_ACCS.length) : CUR_ACCS.length + ' из ' + ACC_FILTERED_TOTAL;
  button.textContent = error ? 'Повторить загрузку страницы' : 'Загрузить ещё · показано ' + count;
  button.onclick = () => loadMoreAccounts();
  box.append(button);
  if (keepFocus&&!ACC_LOADING) button.focus({preventScroll:true});
}

function _accListUnique(rows, known = []) {
  const seen = new Set(known.map(account=>String(account.id)));
  return rows.filter(account=>{
    const id = account?.id == null ? '' : String(account.id);
    if (!/^\d+$/.test(id) || seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

function _accListMetadata(page) {
  ACC_HAS_MORE = page?.has_more === true;
  ACC_FILTERED_TOTAL = Number.isSafeInteger(page?.filtered_total) && page.filtered_total >= 0
    ? page.filtered_total : null;
}

function _accListCacheKey() {
  // No shared cache on browser sign-in where the Telegram owner is unknown.
  const owner = String(tg?.initDataUnsafe?.user?.id || '');
  return /^\d+$/.test(owner) ? 'infragram_cache_accounts:' + owner : null;
}

async function _accLoadFirst() {
  const last = _accListState;
  const query = _accQuery(0), session = TK, editorScope = _editorAuth();
  // `last?.session === session && last.query === query` падало на ПЕРВОЙ
  // загрузке, когда сессии ещё нет: при `last === null` и пустом `session`
  // первое сравнение давало `undefined === undefined`, то есть правду, и
  // второе читало `.query` у null. Экран аккаунтов оставался спиннером
  // навсегда — вся вкладка «Аккаунты» не открывалась (поймано живым
  // прогоном в Chromium 13.12.2026). Опциональная цепочка защищает только
  // своё звено: проверка самого `last` обязана стоять первой.
  const same = !!last && last.session === session
    && last.editorScope === editorScope && last.query === query;
  const keep = same && last.ready;
  const state = {query,session,editorScope,ready:keep,pending:true,firstFailed:false};
  _accListState = state;
  ACC_LOADING = false;
  _accListSelectionReset();
  if (!keep) {
    CUR_ACCS = [];
    ACC_OFFSET = 0;
    _accListMetadata(null);
  }
  const input = document.getElementById('accSearch');
  if (input && !input.dataset.accSliceGuard) {
    input.dataset.accSliceGuard = '1';
    input.addEventListener('input',()=>{
      // onAccSearch changes the query before its debounce runs. Retire the
      // old pager and selection in that interval as well.
      if (!_accListCurrent(_accListState)) {
        _accListState = null;
        CUR_ACCS = [];
        ACC_OFFSET = 0;
        ACC_LOADING = false;
        _accListMetadata(null);
        _accListSelectionReset();
        document.getElementById('accList')?.replaceChildren();
        document.getElementById('accLoadMore')?.replaceChildren();
        if (typeof uxStale === 'function') uxStale('accList',false);
        _accListStatus('Готовим новый срез…');
      }
    });
  }
  const cacheKey = _accUnfiltered() ? _accListCacheKey() : null;
  if (!keep) {
    const cached = cacheKey ? getCached(cacheKey) : null;
    if (cached?.query === query && cached.accounts?.length) {
      CUR_ACCS = _accListUnique(cached.accounts);
      state.ready = CUR_ACCS.length > 0;
      updateAccKpi(CUR_ACCS,cached.stats);
      renderAccounts(CUR_ACCS);
      if (typeof uxStale === 'function') uxStale('accList', true);
    } else {
      _accToolsShown(true);
      const list = document.getElementById('accList');
      if (list) list.replaceChildren();
    }
  } else {
    renderAccounts(CUR_ACCS);
  }
  document.getElementById('accLoadMore')?.replaceChildren();
  _accListStatus(state.ready ? 'Обновляем список. Пока показаны предыдущие данные.' : 'Загружаем выбранный список…');
  try {
    const ad = await api(query);
    if (!_accListCurrent(state)) return;
    if (!Array.isArray(ad?.accounts) || (!ad.accounts.length && ad.page?.has_more === true)) {
      throw new Error('Получена неполная страница');
    }
    catalogResourceMenus.account = ad.resource_menu === true;
    CUR_ACCS = _accListUnique(ad.accounts);
    ACC_OFFSET = ad.accounts.length;
    _accListMetadata(ad.page);
    state.ready = true;
    const count = ad.stats?.total ?? (_accUnfiltered() ? ACC_FILTERED_TOTAL : null);
    if (count != null) {
      const label = count + ' ' + plural(count,'аккаунт','аккаунта','аккаунтов');
      const el = document.getElementById('acc-cnt');
      if (el) el.textContent = label;
      txt('m-acc-cnt',label);
    }
    updateAccKpi(CUR_ACCS,ad.stats);
    // Empty aggregation must not silently clear the currently applied stage.
    if (!ACC_STAGE_FILTER || Object.values(ad.stats?.by_stage || {}).some(Boolean)) renderStageChips(ad.stats?.by_stage);
    renderAccounts(CUR_ACCS);
    _accListStatus('');
    _accListPager(state);
    if (cacheKey) setCache(cacheKey,{query,accounts:CUR_ACCS.slice(0,60),stats:ad.stats});
  } catch(e) {
    if (!_accListCurrent(state)) return;
    state.firstFailed = true;
    const reason = errRu(e,'Не удалось загрузить список');
    _accListStatus(state.ready
      ? 'Не удалось обновить список. Показаны предыдущие данные: ' + reason
      : 'Список недоступен: ' + reason, reloadAccounts);
    // Only rows from the exact same filter remain. Do not extend an
    // unverified snapshot or turn it into an all-filtered operation.
    _accListMetadata(null);
  } finally {
    if (_accListCurrent(state)) {
      if (typeof uxStale === 'function') uxStale('accList',false);
      state.pending = false;
      if (ACC_SEL_MODE) updateAccSelBar();
    }
  }
}

// Бот Infragram — бизнес-бот уже добавленных аккаунтов (services/account_business_bot):
// строка с числом и кнопкой. Новые аккаунты подключаются сами; строки нет,
// когда подключать нечего. Число и список считает сервер одним запросом.
async function loadAccBizBot() {
  let box = document.getElementById('accBizBot');
  const anchor = document.getElementById('badgeSrc-accounts');
  if (!box && anchor) {
    box = document.createElement('div');
    box.id = 'accBizBot'; box.className = 'badge-src is-info'; box.hidden = true;
    anchor.after(box);
  }
  if (!box) return;
  try {
    const d = await api('/api/miniapp/accounts/business_bot');
    const n = Number(d.to_connect) || 0, all = Number(d.active) || n;
    const noMode = Number(d.bot_not_business) || 0, failed = Number(d.failed) || 0;
    box.hidden = !n;
    if (!n) return;
    // Бизнес-режим бота выключен — ни один аккаунт не подключится, пока его не
    // включат в BotFather: это говорим первым, со шагами, а не «не подключён».
    const head = noMode
      ? `У бота Infragram не включён бизнес-режим — аккаунты не подключатся. @BotFather → /mybots → бот → Bot Settings → Business Mode → Turn on`
      : `Бизнес-бот Infragram не подключён на ${n} из ${all} ${plural(all, 'аккаунта', 'аккаунтов', 'аккаунтов')}`;
    const tail = !noMode && failed ? ` · не вышло: ${failed}, повторим сами` : '';
    box.innerHTML = `<span class="badge-src-ico" aria-hidden="true">🤖</span>
      <span class="badge-src-body"><b>${esc(head)}</b>${esc(tail)}</span>
      <button type="button" class="btn btn-s badge-src-btn" onclick="connectAccBizBotAll(${n}, this)">Подключить</button>`;
  } catch (e) {
    box.hidden = true;
  }
}

async function connectAccBizBotAll(n, button) {
  if (!await askConfirm(`Подключить бота Infragram бизнес-ботом на ${n} ${plural(n, 'аккаунте', 'аккаунтах', 'аккаунтах')}? Если Telegram откажет какому-то аккаунту, причина появится в его карточке.`)) return;
  button.disabled = true;
  try {
    const r = await api('/api/miniapp/accounts/business_bot/connect_all', {method:'POST'});
    toast(`🤖 Подключение поставлено в очередь (#${r.op_id}).`);
    if (r.op_id) pollOpResult(r.op_id, 'Подключение бизнес-бота');
    button.closest('#accBizBot').hidden = true;
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось поставить подключение'));
    button.disabled = false;
  }
}

// Вход владельца в Infragram относится ко всему приложению, не к строке флота.
// Строка показывается, только когда есть о чём сказать: других входов нет —
// её нет; владелец нажал «×» — молчит, пока входов не станет больше
// (screens/quiet_notices.js). Сбой проверки показывается: «не знаю» — не «ноль».
let _accLoginBadge, _accLoginObserved;
async function loadAccOwnerSessions() {
  const box = document.getElementById('accOwnerSessions');
  const status = document.getElementById('accOwnerSessionsStatus');
  const scope = _editorAuth();
  const bound = () => scope === _editorAuth() && !!TK && !!scope.proof && scope.proof === _deviceProof;
  if (!box || !status || !bound()) return;
  globalThis._resetLoginBadge?.();
  const view = _accLoginBadge = {box,status,scope};
  globalThis._resetLoginBadge = () => {
    _accLoginBadge = null;
    globalThis._resetLoginBadge = null;
    box.hidden = true;
    box.dataset.count = '';
    status.textContent = '';
  };
  if (!_accLoginObserved) {
    _accLoginObserved = true;
    const observe = () => { if (_accLoginBadge) _editorAuth(); };
    for (const event of ['focus','pageshow','storage']) window.addEventListener(event, observe);
    document.addEventListener('visibilitychange', observe);
  }
  const editorActive = () => bound() && _accLoginBadge === view && box.isConnected;
  box.hidden = true;
  status.textContent = 'Проверка входов…';
  try {
    const data = await api('/api/miniapp/owner/sessions', {editorScope:scope,editorActive});
    if (!editorActive()) return;
    if (!Array.isArray(data.sessions)) throw new Error('Недоступно');
    const live = data.sessions.filter(session => !session.revoked);
    const count = data.tracked ? live.filter(session => !session.current).length : live.length;
    const prefix = data.sessions.length >= Number(data.limit || 50) ? 'не менее ' : '';
    status.textContent = data.tracked
      ? 'Других незавершённых входов: ' + prefix + count + '.'
      : 'Незавершённых входов: ' + prefix + count + '. Текущий вход не распознан.';
    box.dataset.count = String(count);
    box.hidden = !count || (typeof quietHidden === 'function' && quietHidden('owner_sessions', count));
  } catch (error) {
    if (!editorActive()) return;
    status.textContent = 'Не удалось проверить входы.';
    box.dataset.count = '';
    box.hidden = false;
  }
}

// «×» на строке входов: видел, не напоминать, пока их не станет больше.
function accOwnerSessionsHide() {
  const scope = _editorAuth(), view = _accLoginBadge;
  if (!TK || view?.scope !== scope || !view.box.isConnected || view.box.hidden) return;
  const n = Number(view.box.dataset.count) || 0;
  if (n && typeof quietAck === 'function') quietAck('owner_sessions', n);
  view.box.hidden = true;
}

async function loadAccounts() {
  loadAccOwnerSessions();
  void loadAccBizBot();
  fleetToolsInit('accounts');
  loadAccTags();
  fsLoadCareful();
  const list = _accLoadFirst();
  loadAccSurvival();
  void loadAccChPreview();
  await list;
}

// A preview never changes the catalogue used by channel selection.
async function loadAccChPreview() {
  const box=document.getElementById('chPreview'), scope=_editorAuth();
  if(!box||CUR!=='accounts'||STACK.length||!_accAvatarScopeCurrent(scope)) return;
  const count = n => txt('m-ch-cnt', n === undefined ? '' : n + ' ' + plural(n, 'канал', 'канала', 'каналов'));
  const clear=globalThis._resetAccChPreview=()=>{
    globalThis._resetAccChPreview=null;
    box.replaceChildren();
    count();
  };
  const editorActive=()=>globalThis._resetAccChPreview===clear && box.isConnected &&
    CUR==='accounts'&&_accAvatarScopeCurrent(scope);
  const active=()=>editorActive()&&!STACK.length;
  box.textContent='Загрузка каналов…';
  count();
  try {
    const cd=await api('/api/miniapp/channels?limit=20&offset=0',{editorScope:scope,editorActive});
    if(!editorActive()) return;
    const list=cd.channels, n=cd.total??list?.length;
    if(!Array.isArray(list)||!Number.isSafeInteger(n)||n<list.length) throw Error();
    renderChPreview(list,n,active);
    count(n);
  } catch (_) {
    if(editorActive()) box.textContent='Не удалось загрузить каналы.';
  }
}

// Перезагрузить срез с сервера (offset=0), не смешивая старый фильтр с новым.
async function reloadAccounts() {
  loadAccOwnerSessions();
  await _accLoadFirst();
}

async function loadMoreAccounts() {
  const state = _accListState;
  if (!_accListCurrent(state) || !state.ready || state.pending || state.firstFailed || ACC_LOADING || !ACC_HAS_MORE) return;
  const offset = ACC_OFFSET, request = _accQuery(offset);
  ACC_LOADING = true;
  _accListPager(state);
  let error = '';
  try {
    const ad = await api(request);
    if (!_accListCurrent(state) || offset !== ACC_OFFSET) return;
    if (!Array.isArray(ad?.accounts) || (!ad.accounts.length && ad.page?.has_more === true)) {
      throw new Error('Получена неполная страница');
    }
    const more = _accListUnique(ad.accounts,CUR_ACCS);
    const hadRows = CUR_ACCS.length > 0;
    CUR_ACCS = CUR_ACCS.concat(more);
    _accListMetadata(ad.page);
    // Офсет относится к сырым строкам сервера, не к числу после дедупликации.
    ACC_OFFSET += ad.accounts.length;
    const listEl = document.getElementById('accList');
    if (hadRows && more.length && listEl && !fleetIsWide() && listEl.querySelector('.acc-row')) {
      listEl.insertAdjacentHTML('beforeend', more.map(accRowHtml).join(''));
      _observeAccAvatars(listEl, state.editorScope);
    } else if (!hadRows || more.length) {
      renderAccounts(CUR_ACCS);
    }
  } catch(e) {
    if (_accListCurrent(state)) error = errRu(e,'Не удалось загрузить следующую страницу');
  } finally {
    if (_accListCurrent(state)) {
      ACC_LOADING = false;
      _accListPager(state,error);
      if (ACC_SEL_MODE) updateAccSelBar();
    }
  }
}

function _accToolsShown(on) {
  // Счётчики, массовые действия и поиск нужны списку, а не его отсутствию.
  const t = document.getElementById('accTools');
  if (t) t.style.display = on ? '' : 'none';
}

// Состояние аккаунта одним словом — для карточки и для строки таблицы.
// Метка с сервера (account_verdict) — одна на продукт: Работает / Пауза до
// ЧЧ:ММ / Нужно действие / Потерян. Цепочка ниже — только запасной путь,
// когда сервер метку не прислал (межтенантный просмотр админа).
const ACC_VERDICT_STYLE = {
  ok: {cls:'b-gr', ava_cls:'ava-teal', icon:'✅'},
  pause: {cls:'b-or', ava_cls:'ava-orange', icon:'⏳'},
  action: {cls:'b-rd', ava_cls:'ava-red', icon:'🔧'},
  lost: {cls:'b-rd', ava_cls:'ava-red', icon:'⛔️'},
  off: {cls:'b-gy', ava_cls:'ava-teal', icon:''},
};

function accVerdictLabel(v) {
  let label = v.label;
  if (v.level === 'pause' && v.ready_in_sec > 0) {
    const t = new Date(Date.now() + v.ready_in_sec * 1000);
    const hm = String(t.getHours()).padStart(2,'0') + ':' + String(t.getMinutes()).padStart(2,'0');
    label += (v.ready_in_sec >= 86400 ? ' до ' + t.toLocaleDateString('ru-RU',{day:'numeric',month:'short'}) + ' ' : ' до ') + hm;
  }
  return label;
}

// У готового аккаунта тоже может быть оговорка (например, запрет инвайта).
// Обычное «готов к действиям» уже выражено значком — второй раз не печатаем.
function accVerdictReason(verdict) {
  return verdict && verdict.reason && (verdict.level !== 'ok' || verdict.reason !== 'готов к действиям')
    ? verdict.reason : '';
}

function accStatusOf(a) {
  if (a.verdict && ACC_VERDICT_STYLE[a.verdict.level]) {
    const st = ACC_VERDICT_STYLE[a.verdict.level];
    return {status: (st.icon ? st.icon + ' ' : '') + accVerdictLabel(a.verdict), cls: st.cls, ava_cls: st.ava_cls};
  }
  const cd = isOnCooldown(a);
  if (a.acc_status==='session_expired') return {status:'🔑 Релог', cls:'b-or', ava_cls:'ava-orange'};
  if (!a.is_active) return {status:'Выкл', cls:'b-gy', ava_cls:'ava-teal'};
  if (a.acc_status==='banned') return {status:'🚫 Бан', cls:'b-rd', ava_cls:'ava-red'};
  if (cd) return {status:'⏳ Кулдаун', cls:'b-or', ava_cls:'ava-orange'};
  // Риск-пульс: аккаунт «активен и подключён», но иммунная система держит его
  // в карантине/риске и операции его пропускают → показываем РЕАЛЬНОЕ состояние,
  // а не ложное «Активен» (иначе «аккаунты не работают, хотя активны»).
  if (a.health_status==='quarantine') return {status:'🛑 На паузе', cls:'b-rd', ava_cls:'ava-red'};
  if (a.health_status==='at_risk') return {status:'⚠️ Под риском', cls:'b-or', ava_cls:'ava-orange'};
  // Мёртвый прокси: аккаунт цел, но каждая его операция падает по сети. Без
  // этого он показывался «Активен», и человек шёл чинить аккаунт вместо
  // замены прокси. Аккаунты БЕЗ прокси работают с адреса хоста — это норма.
  if (a.has_proxy && a.proxy_alive === false) return {status:'🔌 Прокси', cls:'b-rd', ava_cls:'ava-red'};
  return {status:'Активен', cls:'b-gr', ava_cls:'ava-teal'};
}

// Avatar lookup is optional and separate from loading account rows.
const _accAvatarScheduled = new WeakSet();
const _accAvatarSource = new WeakMap(), _accAvatarPaint = new Map();

function _accAvatarScopeCurrent(scope) {
  return !!scope?.proof && !!TK && scope.proof === _deviceProof && scope === _editorAuth();
}
function _pruneAccAvatarPaint() {
  if (globalThis._resetAccSurvival||globalThis._resetAccChPreview) _editorAuth();
  for (const [node, record] of _accAvatarPaint) {
    if (node.isConnected && _accAvatarScopeCurrent(record.scope) && _accAvatarPaint.size <= 64) continue;
    if (node.isConnected && node.contains(record.img)) node.replaceChildren(...record.fallback);
    _accAvatarPaint.delete(node);
  }
}
for (const name of ['focus','pageshow','storage']) window.addEventListener(name,_pruneAccAvatarPaint);
document.addEventListener('visibilitychange',_pruneAccAvatarPaint);
const _accAvatarQueue = [];
let _accAvatarRunning = false;
async function _drainAccAvatars() {
  if (_accAvatarRunning) return;
  _accAvatarRunning = true;
  try {
    while (_accAvatarQueue.length) {
      const [node, id, scope] = _accAvatarQueue.shift();
      const current = () => node.isConnected && node.dataset.accAvatar === id &&
        _accAvatarScopeCurrent(scope) && node.closest('.screen.show') && !document.hidden;
      if (!current()) continue;
      try {
        const r = await api('/api/miniapp/account/'+id+'/avatar',
          {editorScope:scope, editorActive:current, timeoutMs:6500});
        if (!current() || typeof r?.avatar !== 'string' || r.avatar.length > 87400 ||
            !/^[A-Za-z0-9+/]+={0,2}$/.test(r.avatar)) continue;
        const img = new Image();
        img.alt = '';
        img.style.cssText = 'width:100%;height:100%;object-fit:cover;border-radius:inherit;display:block';
        img.onload = () => {
          if (!current()) return;
          _accAvatarPaint.set(node, {scope, img, fallback:[...node.childNodes]});
          node.replaceChildren(img);
          _pruneAccAvatarPaint();
        };
        img.src = 'data:image/jpeg;base64,'+r.avatar;
      } catch (_) { /* No photo is preferable to a broken card. */ }
    }
  } finally {
    _accAvatarRunning = false;
  }
}
function _queueAccAvatar(node) {
  const id = node.dataset.accAvatar, scope = _accAvatarSource.get(node);
  if (!_accAvatarScopeCurrent(scope) || _accAvatarScheduled.has(node) || _accAvatarQueue.length >= 24 || !/^[1-9][0-9]{0,9}$/.test(id || '')) return;
  _accAvatarScheduled.add(node);
  _accAvatarQueue.push([node, id, scope]);
  void _drainAccAvatars();
}
let _accAvatarObserver;
function _observeAccAvatars(host, scope) {
  _pruneAccAvatarPaint();
  if (!_accAvatarScopeCurrent(scope) || typeof IntersectionObserver !== 'function') return;
  if (!_accAvatarObserver) _accAvatarObserver = new IntersectionObserver(entries => {
    for (const e of entries) {
      if (!e.target.isConnected || e.isIntersecting) {
        _accAvatarObserver.unobserve(e.target);
        if (e.target.isConnected && e.isIntersecting) _queueAccAvatar(e.target);
      }
    }
  });
  host.querySelectorAll('[data-acc-avatar]').forEach(node => {
    if (!_accAvatarScheduled.has(node) && !_accAvatarSource.has(node)) {
      _accAvatarSource.set(node, scope);
      _accAvatarObserver.observe(node);
    }
  });
}

function renderAccounts(list) {
  // Подсветка активного сохранённого вида идёт за фильтром и поиском.
  if (typeof _fxMarkViews === 'function') _fxMarkViews('accounts');
  const el = document.getElementById('accList');
  _accAvatarObserver?.disconnect();
  if (catalogResourceMenus.account) bindCatalogResourceActions(el, 'account', () => CUR_ACCS);
  if (!list.length) {
    const filtered = ACC_SEARCH || ACC_STAGE_FILTER || ACC_POOL_FILTER || ACC_GEO_FILTER || ACC_TAG_FILTER || (ACC_FILTER && ACC_FILTER!=='all');
    _accToolsShown(!!filtered);
    if (filtered) el.innerHTML=empty('🔍','Ничего не найдено','Измените фильтр, статус или строку поиска');
    else el.innerHTML=empty('📱','Добавьте первый аккаунт','Аккаунты Telegram выполняют рассылки, инвайты и сбор аудитории. Подключить можно по номеру, QR-коду, файлу .session, архиву tdata или строке сессии — это займёт пару минут',{label:'➕ Добавить аккаунт',fn:'openAccImportModal()'});
    return;
  }
  _accToolsShown(true);
  // Широкий экран — плотная таблица с сортировкой по заголовкам (fleet_tools.js).
  if (fleetIsWide()) { el.innerHTML = accTableHtml(list); return; }
  el.innerHTML = list.map(accRowHtml).join('');
  _observeAccAvatars(el, _accListState?.editorScope);
}

// Одна строка мобильного списка. Вынесена, чтобы подгрузка и выбор строки
// не перерисовывали весь список: при 3 000 загруженных аккаунтов каждая
// подгрузка строила HTML всех строк заново и занимала до 4,5 с на слабом
// телефоне (замер 08.11.2026), а каждое касание в режиме выбора — столько же.
// Доверие 0–100 или null: без оценки строка говорит «Нет оценки», а не 100%.
function accountTrustPercent(account) {
  const n = account?.trust_score;
  return Number.isFinite(n) && n >= 0 && n <= 100 ? Math.round(n) : null;
}

function accRowHtml(a) {
    const name = a.first_name||(a.username?'@'+a.username:'#'+a.id);
    const phone = a.phone || '';
    const flag = phoneFlag(phone);
    const trust = accountTrustPercent(a);
    const trustColor = trust>=80?'var(--green)':trust>=50?'var(--orange)':'var(--red)';
    const {status, cls, ava_cls} = accStatusOf(a);
    // С серверной меткой причина одна — её и печатаем; старые заметки ниже
    // остаются только запасным путём без метки.
    const verdictNote = accVerdictReason(a.verdict)
      ? `<div class="acc-phone" style="color:var(--${a.verdict.level==='pause'?'orange':(a.verdict.level==='off'?'hint':'red')})">${esc(a.verdict.reason)}</div>`
      : '';
    const proxyNote = a.verdict ? '' : (a.has_proxy && a.proxy_alive === false)
      ? `<div class="acc-phone" style="color:var(--red)">🔌 прокси не отвечает${a.proxy_label?' · '+esc(a.proxy_label):''} — аккаунт цел, замените прокси</div>`
      : '';
    // «🛑 На паузе» без причины отправляло человека искать объяснение в
    // карточку аккаунта. Причину считает пульс — печатаем её здесь же.
    const pulseNote = a.verdict ? verdictNote : (a.health_reason && (a.health_status==='quarantine' || a.health_status==='at_risk'))
      ? `<div class="acc-phone" style="color:var(--${a.health_status==='quarantine'?'red':'orange'})">${esc(a.health_reason)}</div>`
      : '';
    // Чужие сеансы (дозор угона, services/session_watch): кто-то ещё вошёл в
    // аккаунт и может выкинуть наш сеанс. Видно всегда, поверх вердикта.
    // Тап по предупреждению ведёт прямо в сеансы аккаунта: там каждый сеанс
    // можно пометить своим («это я») или закрыть по одному. Раньше текст слал в
    // старый массовый экран «Профили → Очистка и сеансы», где только «закрыть
    // все» — и свой же сеанс со второго устройства закрылся бы вместе с чужими.
    const theftNote = (a.foreign_sessions > 0)
      ? `<div class="acc-phone" style="color:var(--red);cursor:pointer" onclick="event.stopPropagation();openAccSessions(${a.id})" role="button" tabindex="0">🚨 Чужих сеансов: ${Number(a.foreign_sessions)} — разобрать ›</div>`
      : '';
    // Остаток дневного бюджета действий. Список говорил «лимит исчерпан», но
    // не говорил, сколько осталось у остальных — и человек не мог понять,
    // хватит ли флота на задуманную операцию, пока она не остановится на
    // середине. null — лимит выключен либо остаток не посчитался вовсе, и
    // тогда молчим: ноль здесь значил бы «больше ничего нельзя». А честный
    // ноль показываем оранжевым: это то же решение, что примет исполнитель.
    const budgetNote = (a.budget_left == null) ? '' :
      `<div class="acc-phone" style="color:var(--${a.budget_left ? 'hint' : 'orange'})">Сегодня ещё ${num(a.budget_left)}${a.budget_limit ? ' из ' + num(a.budget_limit) : ''} ${plural(a.budget_left, 'действие', 'действия', 'действий')}</div>`;
    const sel = ACC_SEL.has(a.id);
    const onclick = ACC_SEL_MODE ? `toggleAccSel(${a.id},event)` : `openAccount(${a.id})`;
    const checkbox = ACC_SEL_MODE ? `<div class="acc-check ${sel?'on':''}">${sel?'✓':''}</div>` : '';
    const right = ACC_SEL_MODE ? '' : `<div class="acc-right">
        <span class="badge ${cls}">${status}</span>
        ${a.verdict || trust === null ? '' : `<span style="font-size:var(--fs-xs);color:var(--hint)">${trust}%</span>`}
        <span class="chev">›</span>
      </div>`;
    const menu = !ACC_SEL_MODE && catalogResourceMenus.account;
    return `<div class="acc-row ${ACC_SEL_MODE&&sel?'sel':''}" data-acc-id="${a.id}" ${menu ? `data-resource-node="${esc(a.id)}"` : ''} onclick="${onclick}">
      ${checkbox}
      <div class="ava ${ava_cls}" ${a.avatar_eligible === true && Number.isInteger(a.id) && a.id > 0 ? `data-acc-avatar="${a.id}"` : ''} style="font-size:var(--fs-lg)">${flag}</div>
      <div class="acc-body">
        <div class="acc-name">${esc(name)} ${stageBadge(a.stage)}</div>
        <div class="acc-phone">${esc(phone)}</div>
        ${(a.tags||[]).length ? `<div class="fx-tags">${accTagsHtml(a)}</div>` : ''}
        ${theftNote}
        ${proxyNote}
        ${pulseNote}
        ${budgetNote}
        ${trust === null
          ? '<div class="acc-phone">Нет оценки доверия</div>'
          : `<div class="acc-trust"><div class="acc-trust-fill" style="width:${trust}%;background:${trustColor}"></div></div>`}
        ${ACC_SEL_MODE ? '' : _fixBtn(a.fix)}
      </div>
      ${right}
      ${menu ? resourceMenuButton() : ''}
    </div>`;
}

function accSelAll() {
  if (!_accListCurrent(_accListState) || _accListState.pending || _accListState.firstFailed) return;
  ACC_SEL_ALL_FILTERED = false;
  _accFiltered().forEach(a=>ACC_SEL.add(a.id));
  renderAccounts(_accFiltered());
  updateAccSelBar();
}

function accSelClear() {
  ACC_SEL.clear();
  ACC_SEL_ALL_FILTERED = false;
  renderAccounts(_accFiltered());
  updateAccSelBar();
}

// Выбрать ВЕСЬ срез под фильтром (серверно, снимает 100-лимит выделения)
function accSelWholeFilter() {
  if (!_accListCurrent(_accListState) || _accListState.pending || _accListState.firstFailed || !(ACC_FILTERED_TOTAL > 0)) {
    toast('Сначала загрузите текущий список, чтобы выбрать весь срез');
    return;
  }
  ACC_SEL_ALL_FILTERED = !ACC_SEL_ALL_FILTERED;
  updateAccSelBar();
}

// Один тап: удалить ВСЕ невоскрешаемые аккаунты (бан/деактивация/отозванная сессия).
async function purgeDeadAccounts() {
  let cnt = null;
  try {
    const st = await api('/api/miniapp/accounts?filter=dead&limit=1');
    // Итог под фильтром лежит в st.page, а не в корне ответа: запасной путь
    // читал st.filtered_total, то есть всегда undefined. И сам запасной путь
    // нужен: stats приходит пустым, когда сводный запрос не сложился, —
    // тогда «0» означает «не знаю», а не «мёртвых нет».
    const _ft = (st.page && st.page.filtered_total != null) ? st.page.filtered_total : null;
    cnt = (st.stats && st.stats.dead != null) ? st.stats.dead : _ft;
  } catch(e) {
    // Не удалось СПРОСИТЬ — значит мы не знаем ответа. Раньше здесь оставался
    // cnt=0, и приложение утверждало «Мёртвых аккаунтов нет 👍»: упавший запрос
    // выдавался за проверенный факт, и владелец переставал чистить парк.
    toast('⚠️ Не удалось проверить: ' + errRu(e,'ошибка связи'));
    return;
  }
  if (cnt == null) {
    // Ни сводки, ни итога под фильтром — ответ есть, а числа в нём нет.
    // Сказать «мёртвых нет» значило бы выдать незнание за проверенный факт.
    toast('⚠️ Не удалось узнать, сколько мёртвых аккаунтов — попробуйте ещё раз');
    return;
  }
  if (!cnt) { toast('✅ Мёртвых аккаунтов нет 👍'); return; }
  if (!await askConfirm(`🗑 Удалить ${cnt} невоскрешаемых аккаунтов (бан / деактивация / отозванная сессия)?\n\nБезвозвратно. Конфликтные (два IP, «Кулдаун») НЕ входят — их лечит перезалив.`)) return;
  try {
    const r = await api('/api/miniapp/accounts/mass', {method:'POST',
      body: JSON.stringify({op:'delete', select_all_filtered:true, filter:'dead'})});
    toast(`🗑 Удалено мёртвых аккаунтов: ${r.count||0}`);
    loadAccounts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка удаления')); }
}

// Список аккаунтов в Excel (без секретов) — скачивание файла. Эндпоинт под
// Bearer-токеном, поэтому fetch+blob: переход по ссылке заголовок не шлёт.
async function exportAccountsXlsx(_retry) {
  const path = '/api/miniapp/accounts/export_xlsx';
  try {
    let r = await fetch(path, {headers:{'Authorization':'Bearer '+TK}});
    if (r.status === 401) { await _reAuth(); r = await fetch(path, {headers:{'Authorization':'Bearer '+TK}}); }
    if (!r.ok) {
      const j = await r.json().catch(()=>null);
      // Код Infragram: спросить один раз и повторить, как это делает api().
      if (r.status === 403 && j && j.need_pin && !_retry) {
        if (await askOwnerPin(!!j.locked)) return exportAccountsXlsx(true);
        return;
      }
      throw new Error(_errText(r, j, 'Не удалось выгрузить список'));
    }
    const url = URL.createObjectURL(await r.blob());
    const a = document.createElement('a');
    a.href = url; a.download = 'accounts_'+(new Date().toISOString().slice(0,10))+'.xlsx';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(()=>URL.revokeObjectURL(url), 4000);
    toast('📤 Список аккаунтов выгружен в Excel');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка выгрузки')); }
}

// Выгрузка флота таблицей (CSV). Это НЕ дубль выгрузки JSON: там учётная
// карточка (кластер, прогрев, есть ли прокси), а здесь рабочие факты —
// доверие, состояние, кулдаун и когда аккаунт использовали в последний раз.
// Ручка жила в продукте без единой двери: её путь оказался НАЧАЛОМ пути
// соседней выгрузки, и сторож достижимости считал её вызванной (мерка
// исправлена в tests/test_every_route_has_a_door.py).
async function exportAccountsCsv() {
  await openTicketLink('/api/miniapp/accounts/export', '⬇️ Таблица флота готова');
}

// ── Account Detail ─────────────────────────────────────
let _accCardSequence = 0;
async function openAccount(accId) {
  const session = _editorAuth(), seq = ++_accCardSequence;
  const screen = document.getElementById('s-accdetail');
  const visible = () => seq === _accCardSequence && screen.classList.contains('show');
  const authority = () => !!session.token && !!session.proof
    && session.proof === _deviceProof && session === _editorAuth();
  const active = () => visible() && authority();
  const retire = () => {
    screen.cardRetire = null;
    ++_accCardSequence;
    window._accDetail = null;
    prepareResourceCardMenu('acd-resource-menu', 'account', '');
    txt('acd-name', 'Аккаунт');
    txt('acd-body', errHtml('Сеанс изменился. Откройте карточку заново из списка.', null));
  };
  screen.cardRetire = () => { if (!authority()) retire(); };
  if (!screen.cardWatch) {
    screen.cardWatch = true;
    const sync = () => screen.cardRetire?.();
    for (const event of ['focus','pageshow','storage']) window.addEventListener(event, sync);
    document.addEventListener('visibilitychange', sync);
    // Back does not necessarily produce a focus event.
    new MutationObserver(sync).observe(screen, {attributeFilter:['class']});
  }
  const id = typeof accId === 'string' && /^[1-9]\d{0,9}$/.test(accId) ? Number(accId) : accId;
  const valid = Number.isInteger(id) && id > 0 && id <= 2147483647;
  // Риск бана — только после того, как ответ карточки подтвердил аккаунт.
  // Ранний запрос (сразу при open) уходил и для отклонённого/чужого id:
  // балл риска — данные о конкретном аккаунте, их нельзя тянуть, пока
  // владелец не подтверждён (см. check_resource_workspace_dom.mjs).
  const resourceMenu = prepareResourceCardMenu('acd-resource-menu', 'account', id, active);
  window._accDetail = null;
  txt('acd-name', 'Аккаунт');
  txt('acd-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  push('s-accdetail');
  const cardDepth = STACK.length;
  if (!active()) { retire(); return; }
  if (!valid) {
    txt('acd-body', invalidResourceNotice('Не удалось определить аккаунт. Откройте карточку из списка.'));
    return;
  }
  try {
    const d = await api('/api/miniapp/account/'+id, {editorScope:session, editorActive:active});
    if (!visible()) return;
    if (!active()) throw new Error('Сеанс изменился');
    if (d?.account?.id !== id) throw new Error('Ответ не совпал с выбранным аккаунтом.');
    const {first_name,username,phone} = d.account;
    txt('acd-name', esc(first_name || (username ? '@'+username : phone || 'Аккаунт #'+id)));
    txt('acd-body', buildAccDetail(d)
        + '<div id="acdKeepOnline" style="padding:0 16px 10px"></div>'
        + '<div id="acdBanRisk" style="padding:0 16px 10px"></div>');
    window._accDetail = d.account;
    const body = document.getElementById('acd-body');
    const toggle = body.querySelector(`button[onclick="toggleAccount(${id})"]`);
    const badges = body.querySelector('.profile-badges');
    if (toggle) {
      // Move the existing owner control, rather than exposing another action.
      toggle.removeAttribute('onclick');
      if (badges && typeof d.account.is_active === 'boolean') {
        toggle.dataset.accountOperationToggle = '';
        toggle.style.marginTop = '6px';
        toggle.textContent = d.account.is_active ? 'Выключить для операций' : 'Включить для операций';
        badges.after(toggle);
        toggle.addEventListener('click', () => toggleAccount(id, toggle, active, session));
      } else toggle.remove();
    }
    for (const control of body.querySelectorAll('[onclick]')) {
      const action = control.onclick;
      control.removeAttribute('onclick');
      control.onclick = event => {
        if (active() && document.getElementById('acd-body') === body && body.contains(control))
          return action?.call(control, event);
      };
    }
    resourceMenu(d.account);
    // The confirmed card remains mounted below its child screens. Only this
    // read can finish while covered; writes still require the visible card.
    const retained = () => seq === _accCardSequence &&
      STACK[cardDepth-1] === 's-accdetail' && authority();
    loadAccBanRisk(id, retained, session);
    loadAccKeepOnline(id, retained, session);
    const photo = document.querySelector('#acd-body .profile-ava');
    _pruneAccAvatarPaint();
    if (photo && d.avatar_eligible === true) {
      _accAvatarSource.set(photo, session);
      photo.dataset.accAvatar = String(id);
      _queueAccAvatar(photo);
    }
  } catch(e) {
    if (!visible()) return;
    if (!active()) {
      retire();
      return;
    }
    txt('acd-body', errHtml(errRu(e), retryCall('openAccount', id)));
  }
}

// Риск бана этого аккаунта. `behavioral_engine.predict_ban_risk` уже поднимает
// тревогу в Telegram при «критично», но спросить балл по своей воле было
// негде: владелец узнавал о риске только из тревоги — поздно и только про
// критичные.
async function loadAccBanRisk(accId, isCurrent, session) {
  // The caller mounts this only once the current owner's exact card succeeded.
  const el = document.getElementById('acdBanRisk');
  if (!el?.isConnected || !isCurrent?.()) return;
  el.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Считаю риск бана…</div>';
  let d;
  try {
    d = await api('/api/miniapp/account/' + accId + '/ban_risk', {
      editorScope:session, editorActive:()=>el.isConnected && isCurrent(),
    });
  } catch (e) {
    if (!el.isConnected || !isCurrent()) return;
    el.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">'
      + esc(errRu(e, 'Риск бана не посчитался')) + '</div>';
    return;
  }
  if (!el.isConnected || !isCurrent()) return;
  if (d?.account_id !== accId || d.failed !== false || !Number.isInteger(d.risk_score) ||
      d.risk_score < 0 || d.risk_score > 100 || typeof d.risk_label !== 'string' ||
      !d.risk_label.trim() || !Array.isArray(d.reasons) ||
      d.reasons.some(reason=>typeof reason!=='string')) {
    // Ноль баллов читается как «всё спокойно» — а посчитать не вышло.
    el.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Риск бана посчитать не вышло — это не «риск низкий».</div>';
    return;
  }
  const sc = d.risk_score;
  const col = sc >= 70 ? 'var(--red)' : sc >= 50 ? 'var(--orange)'
            : sc >= 25 ? 'var(--yellow,#eab308)' : 'var(--green)';
  el.innerHTML = '<div class="card" style="padding:10px 12px">'
    + '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px">'
    + '<div style="font-weight:600;font-size:var(--fs-md)">⚠️ Риск бана за сутки</div>'
    + '<div style="font-size:var(--fs-md);color:' + col + '">' + esc(d.risk_label) + ' · '
    + num(sc) + '/100</div></div>'
    + (d.reasons.length
        ? d.reasons.map(r => '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px">• '
            + esc(r) + '</div>').join('')
        : '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px">Поводов за сутки не нашлось.</div>')
    + '</div>';
}

// ── Сеансы аккаунта (устройства) ───────────────────────
// Какие устройства вошли в аккаунт. Дозор угона (services/session_watch)
// считает чужим любой сеанс, кроме нашего, — но часто «чужой» это сам владелец
// с телефона или второго устройства. Здесь можно пометить сеанс своим («это я»)
// или закрыть конкретный, а не только «все сразу».
let _accSessionRead = null;
const _accSessionActions = new WeakMap();
const _accSessionsReopen = 'Сеанс изменился. Откройте список заново из карточки аккаунта.';
let _accSessionsObserving = false;
function openAccountSessions(accId) {
  return openAccSessions(accId);
}

async function openAccSessions(accId) {
  if (!['number','string'].includes(typeof accId) || (typeof accId === 'number' && !Number.isSafeInteger(accId))) return;
  const id=String(accId);
  if (!/^[1-9][0-9]{0,18}$/.test(id) || (id.length === 19 && id > '9223372036854775807')) return;
  _observeAccountSessionsOnOpen();
  const scope = _editorAuth(), view = _accSessionRead = {id, scope};
  ACC_SESS_ID = id;
  push('s-accsessions');
  const revision = STACK_REV;
  const mounted = () => _accSessionRead===view && STACK.includes('s-accsessions');
  const active = () => mounted() && revision===STACK_REV && STACK.at(-1)==='s-accsessions' &&
    document.getElementById('s-accsessions')?.classList.contains('show') && _accSessionsScope(scope);
  const fallback = () => {
    if (!mounted()) return;
    if (!_accSessionsScope(scope)) {
      retireAccountSessionsRead(_accSessionsReopen);
    } else {
      txt('accsess-body', errHtml('Загрузка остановлена.', retryCall('refreshAccountSessions')));
    }
  };
  if (!active()) { fallback(); return; }
  txt('accsess-body', '<div class="spin-wrap" role="status">Загружаем сеансы…</div>');
  try {
    const d = await api('/api/miniapp/account/'+id+'/sessions', {editorScope:scope, editorActive:active});
    if (!active()) { fallback(); return; }
    if (d?.ok!==true || !Array.isArray(d.sessions) ||
        d.sessions.some(s=>!_accSessionHashValid(s?.hash)))
      throw new Error('Список сеансов не подтверждён');
    const hashes = new Map(d.sessions.map(s=>[s.hash, !!s.trusted]));
    if (hashes.size!==d.sessions.length) throw new Error('Список сеансов не подтверждён');
    txt('accsess-body', buildAccSessions(d));
    view.hashes=hashes;
    view.canClose=d.can_close===true;
  } catch(e) {
    if (!active()) { fallback(); return; }
    txt('accsess-body', errHtml(errRu(e, 'Не удалось получить сеансы'), retryCall('refreshAccountSessions')));
  }
}

function _accSessWhen(ts) {
  // Отметка времени приходит числом секунд. Нечисло давало Invalid Date, и
  // toLocaleString не бросает, а ПЕЧАТАЕТ «Invalid Date» — на экране сеансов
  // владелец читал это как время входа.
  const n = Number(ts);
  if (!n || !Number.isFinite(n)) return '';
  const dt = new Date(n * 1000);
  if (isNaN(dt.getTime())) return '';
  try { return dt.toLocaleString('ru-RU', {day:'2-digit',month:'2-digit',year:'2-digit',hour:'2-digit',minute:'2-digit'}); }
  catch(_) { return ''; }
}

function buildAccSessions(d) {
  const list = d.sessions || [];
  const canClose = d.can_close === true;
  const freshNote = canClose ? '' : d.can_close !== false
    ? '<p class="field-note">Не удалось подтвердить возможность завершения. Обновите список сеансов.</p>'
    :
    `<div style="margin:10px 14px;padding:11px;border-radius:12px;background:rgba(251,191,36,.12);font-size:var(--fs-sm);line-height:1.45;color:var(--hint)">
      ⏳ Чужие сеансы можно закрывать только из сеанса старше суток. Этот аккаунт вошёл в Infragram недавно — закрытие станет доступно через 24 часа после входа. Пометить «это я» можно уже сейчас.
    </div>`;
  const head = `<div style="margin:10px 14px 2px;font-size:var(--fs-md);line-height:1.45;color:var(--hint)">
      Устройства, которые сейчас вошли в аккаунт (кроме нашего рабочего сеанса). Если сеанс ваш — пометьте <b>«это я»</b>, он перестанет считаться чужим и автозащита его не закроет. Чужой — <b>завершите</b>.
    </div>`;
  if (!list.length) {
    return head + `<div style="padding:8px 0">${empty('✅','Чужих сеансов нет','В аккаунт вошло только наше рабочее устройство — это норма')}</div>`;
  }
  const rows = list.map(s => {
    const h = String(s.hash);
    const title = esc([s.device, s.app].filter(Boolean).join(' · ') || 'неизвестное устройство');
    const where = esc([s.country, s.ip].filter(Boolean).join(' · '));
    const when = _accSessWhen(s.created);
    const act = s.active ? _accSessWhen(s.active) : '';
    const trusted = !!s.trusted;
    const badge = trusted
      ? '<span class="badge b-gr" style="margin-left:6px">✓ это я</span>'
      : (s.official ? '' : '<span class="badge b-or" style="margin-left:6px">чужой</span>');
    return `<div class="li" style="cursor:default;align-items:flex-start">
      <div class="ava ${trusted?'ava-green':'ava-orange'}" style="flex:0 0 auto">${trusted?'🟢':'📱'}</div>
      <div class="li-body">
        <div class="li-name">${title}${badge}</div>
        ${where?`<div class="li-sub">${where}</div>`:''}
        <div class="li-sub">${when?('вход '+when):''}${act?(' · был '+act):''}</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:7px">
          <button class="btn btn-s" style="flex:0 0 auto;font-size:var(--fs-sm);padding:7px 12px" onclick="accSessTrust('${h}', ${trusted?'false':'true'}, this)">${trusted?'↩️ Не я':'✅ Это я'}</button>
          ${trusted?'':`<button class="btn btn-d" style="flex:0 0 auto;font-size:var(--fs-sm);padding:7px 12px" ${canClose?'':'disabled'} onclick="accSessClose('${h}', this)">🚪 Завершить</button>`}
        </div>
      </div>
    </div>`;
  }).join('');
  // Кнопка «все чужие» называет, сколько сеансов закроет, и исчезает, когда
  // чужих нет: при полностью доверенном списке она запускала действие, которое
  // закрывать нечего (сервер отвечал «Закрыто 0 из 0»), и выглядела как угроза
  // для помеченных «это я».
  const foreign = list.filter(s => !s.trusted).length;
  ACC_SESS_FOREIGN = foreign;
  const closeAll = (canClose && foreign) ? `
    <div class="actions" style="padding:10px 14px 4px">
      <button class="btn btn-o" onclick="accSessCloseAll(this)" style="width:100%">🛡 Завершить все чужие сеансы (${num(foreign)})</button>
    </div>` : '';
  return head + freshNote + `<div class="lst" style="margin:6px 14px 0">${rows}</div>` + closeAll;
}

function accSessClose(h, btn) {
  return _accSessAct('close', h, false, btn);
}

function accSessTrust(h, on, btn) {
  return _accSessAct('trust', h, !!on, btn);
}

// Защитные действия по аккаунту — те же, что кнопки под тревогой в боте
// (services/account_alarm): отменить сброс пароля 2FA, поставить пароль,
// закрыть чужие сеансы (кроме «это я» и запасного ключа).
const ACC_SEC_LABELS = {
  decline_reset: ['Отменить запрошенный сброс пароля 2FA?', '🛡 Сброс пароля отменён'],
  set_twofa: ['Поставить аккаунту свой пароль 2FA? Он сохранится в «Профили → Пароли 2FA».', '🔐 Пароль 2FA поставлен'],
  close_foreign: ['Закрыть все чужие сеансы аккаунта? Помеченные «это я» останутся.', '🚪 Чужие сеансы закрыты'],
};
async function accSecAction(accId, action, btn) {
  const lbl = ACC_SEC_LABELS[action];
  if (!lbl || !await askConfirm(lbl[0])) return;
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/miniapp/account/'+Number(accId)+'/security/'+action, {method:'POST', body:'{}'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast(action==='close_foreign' && r && r.total===0 ? '✅ Чужих сеансов нет'
      : action==='set_twofa' && r && r.already ? '🔐 Пароль 2FA уже стоит' : lbl[1]);
    // Перерисовать тот экран, с которого нажали: «Защиту» или карточку.
    if (STACK.length && STACK[STACK.length-1] === 's-shield') openShield();
    else if (STACK.length && STACK[STACK.length-1] === 's-accsessions') openAccSessions(Number(accId));
    else openAccount(Number(accId));
  } catch(e) {
    if (btn) btn.disabled = false;
    toast('⚠️ '+errRu(e, 'Не получилось'));
  }
}

// «Все чужие» — существующая операция оформления (profile_setter close_sessions),
// та же, что на экране «Профили → Очистка и сеансы». Доверенные она не трогает:
// Telegram закрывает все, кроме текущего, а помеченные своими после прохода
// дозора снова не считаются чужими.
function accSessCloseAll(btn) {
  return _accSessAct('all', null, false, btn);
}

// Машинная причина проблемы (status_reason от op_worker) → человекочитаемо + путь
// к фиксу. Отвечает на «почему аккаунт не работает», когда он вроде подключён.
function accReasonHuman(raw) {
  if (!raw) return '';
  const s = String(raw).toLowerCase();
  if (s.includes('proxy') || s.includes('network') || s.includes('connect') || s.includes('timeout'))
    return '🌐 Проблема с прокси или сетью — проверьте/смените прокси аккаунта.';
  if (s.includes('flood'))
    return '⏳ Слишком частые действия (FloodWait) — дайте аккаунту отдохнуть.';
  if (s.includes('auth') || s.includes('session') || s.includes('unregist') || s.includes('unauthorized'))
    return '🔑 Сессия недействительна — нужна переавторизация (в боте: Аккаунты → Переавторизатор).';
  if (s.includes('ban') || s.includes('block') || s.includes('restrict') || s.includes('spam'))
    return '🚫 Аккаунт ограничен Telegram — снизьте активность, дайте отлежаться.';
  return 'ℹ️ ' + raw;
}

// Срез по пулу приходит с «Инфраструктуры», и на вкладке аккаунтов его ничто
// не показывает: список просто оказывался короче без объяснения. Баннер
// называет пул и даёт его снять.
function accPoolBanner() {
  const host = document.getElementById('accList');
  const old = document.getElementById('accPoolBanner');
  if (old) old.remove();
  // У срезов «Низкий траст» и «Флуд за 7 дней» своей плитки на вкладке нет:
  // они приходят с экрана «Здоровье», и без баннера список был бы просто
  // короче без объяснения.
  const hidden = accHiddenFilterLabel(ACC_FILTER);
  if ((!ACC_POOL_FILTER && !ACC_GEO_FILTER && !hidden) || !host || !host.parentNode) return;
  const el = document.createElement('div');
  el.id = 'accPoolBanner';
  el.style.cssText = 'display:flex;flex-direction:column;gap:6px;margin:0 16px 8px;padding:8px 12px;'
    + 'border-radius:10px;background:var(--bg-blue-16);font-size:var(--fs-md)';
  let rows = '';
  if (hidden) rows += '<div style="display:flex;align-items:center;gap:8px">'
    + '<span style="flex:1">Срез: <b>' + esc(hidden) + '</b></span>'
    + '<span class="icon-tap" onclick="accHiddenFilterClear()" role="button" tabindex="0">Снять \u2715</span></div>';
  if (ACC_POOL_FILTER) rows += '<div style="display:flex;align-items:center;gap:8px">'
    + '<span style="flex:1">Пул: <b>' + esc(typeof infraPoolLabel === 'function'
        ? (ACC_POOL_FILTER === '__none__' ? 'Без пула' : infraPoolLabel(ACC_POOL_FILTER))
        : ACC_POOL_FILTER) + '</b></span>'
    + '<span class="icon-tap" onclick="accPoolClear()" role="button" tabindex="0">Снять \u2715</span></div>';
  if (ACC_GEO_FILTER) rows += '<div style="display:flex;align-items:center;gap:8px">'
    + '<span style="flex:1">Страна: <b>' + esc(ACC_GEO_TITLE || ACC_GEO_FILTER) + '</b></span>'
    + '<span class="icon-tap" onclick="accGeoClear()" role="button" tabindex="0">Снять \u2715</span></div>';
  el.innerHTML = rows;
  host.parentNode.insertBefore(el, host);
}

function accHiddenFilterLabel(f) {
  return ({low_trust: 'Низкое доверие', flooded: 'Ловили флуд за 7 дней',
           foreign: 'Чужие сеансы', no2fa: 'Без пароля 2FA'})[f] || '';
}
function accHiddenFilterClear() {
  ACC_FILTER = 'all';
  document.querySelectorAll('#accKpi .acc-kpi-card').forEach(x => {
    x.classList.toggle('on', x.getAttribute('data-filter') === 'all');
  });
  accPoolBanner();
  reloadAccounts();
}

function accPoolClear() {
  ACC_POOL_FILTER = '';
  accPoolBanner();
  reloadAccounts();
}

function accGeoClear() {
  ACC_GEO_FILTER = ''; ACC_GEO_TITLE = '';
  accPoolBanner();
  reloadAccounts();
}

function accRu(v) {
  return {active:'🟢 Активен', ok:'🟢 Активен', banned:'🚫 Забанен',
          deactivated:'⚫ Удалён', deleted:'⚫ Удалён в Telegram',
          session_expired:'🔑 Нужна переавторизация',
          spamblock:'🔇 Спам-блок', limited:'⚠️ Ограничен',
          // cooldown и no_session возвращает check_account_status_full, а в
          // этой таблице их не было — на экране диагностики они уезжали
          // владельцу английским ключом как есть.
          cooldown:'⏸ На паузе', no_session:'🔌 Нет сессии',
          frozen:'🧊 Заморожен', unknown:'— Неизвестно'}[String(v||'').toLowerCase()] || (v || '—');
}

// Выживаемость флота — главная цифра здоровья: сколько аккаунтов из ста ушло
// за неделю и месяц, лучше ли это прошлой недели и что убивает флот. Карточка
// второстепенна: любая ошибка просто прячет её, список аккаунтов не трогает.
// «Скрыть замечание» выживаемости: до ухудшения уровня.
function accSurvivalHide(rank) {
  if (!_accAvatarScopeCurrent(_editorAuth())) return;
  if (typeof quietAck === 'function') quietAck('survival', rank);
  loadAccSurvival();
}

async function loadAccSurvival() {
  const box = document.getElementById('accSurvival'), scope = _editorAuth();
  if (!box || !_accAvatarScopeCurrent(scope)) return;
  const retire = globalThis._resetAccSurvival = () => {
    globalThis._resetAccSurvival = null;
    box.replaceChildren();
    box.style.display = 'none';
  };
  const editorActive = () => box.isConnected && _accAvatarScopeCurrent(scope) &&
    globalThis._resetAccSurvival === retire;
  try {
    const d = await api('/api/miniapp/accounts/survival', {editorScope:scope,editorActive});
    if (!editorActive()) return;
    box.innerHTML = renderAccSurvival(d);
    box.style.display = box.innerHTML ? '' : 'none';
  } catch(e) { if (editorActive()) retire(); }
}

// Карточка свёрнута в одну строку: процент и короткий вердикт. Подробности —
// по нажатию. Развёрнутая по умолчанию, она добавляла к экрану ещё одно
// цветное предупреждение на пять строк (жалоба 07.12.2026).
function renderAccSurvival(d) {
  if (!d || !d.windows || !d.windows['30'] || !d.windows['30'].base) return '';
  const w7 = d.windows['7'], w30 = d.windows['30'];
  const v = d.verdict || {};
  const tone = v.level === 'bad' ? 'var(--red)' : (v.level === 'warn' ? 'var(--orange)' : 'var(--green)');
  const tr = d.trend || {};
  const trTxt = tr.direction === 'better' ? '↓ лучше прошлой недели (' + tr.prev_week + ')'
              : tr.direction === 'worse' ? '↑ хуже прошлой недели (' + tr.prev_week + ')'
              : 'как на прошлой неделе';
  // Замечание тоже можно скрыть: молчит, пока уровень не станет хуже
  // (warn → bad). Владелец: «их нельзя скрыть» (07.12.2026).
  const rank = v.level === 'bad' ? 2 : (v.level === 'warn' ? 1 : 0);
  const quiet = rank && typeof quietHidden === 'function' && quietHidden('survival', rank);
  const flag = quiet ? '' : (rank === 2 ? '⚠ потери выше нормы' : (rank === 1 ? '⚠ есть замечание' : ''));
  const head = '<summary class="acc-surv-head"><span>🛡 Выживаемость 30 дней: <span style="color:' + tone + '">'
    + w30.survival_pct + '%</span></span>'
    + (flag ? '<span class="acc-surv-flag" style="color:' + tone + '">' + flag + '</span>' : '')
    + '</summary>';
  const lines = [
    '<div>Потеряно ' + w30.lost + ' из ' + w30.base + ' (' + w30.lost_pct + '%) · ограничено ' + w30.restricted +
      ' · вернулось в строй ' + w30.recovered + '</div>',
    '<div style="color:var(--hint)">За 7 дней: потеряно ' + w7.lost + ', ' + trTxt + '</div>',
  ];
  if (w30.lost) {
    const causes = (d.causes || []).map(c => esc(c.label) + ' — ' + c.count).join(', ');
    const ages = (d.by_age || []).filter(a => a.count).map(a => esc(a.label) + ' — ' + a.count).join(', ');
    const px = d.by_proxy || {};
    lines.push('<div style="color:var(--hint)">Причины: ' + causes + '</div>');
    lines.push('<div style="color:var(--hint)">Возраст при потере: ' + ages + '</div>');
    lines.push('<div style="color:var(--hint)">С прокси — ' + (px.with_proxy || 0) + ', без прокси — ' + (px.no_proxy || 0) +
      (px.unknown ? ', неизвестно — ' + px.unknown : '') + '</div>');
  }
  const pd = d.proxy_downtime || {};
  if (pd.outages) {
    lines.push('<div style="color:var(--hint)">Простой из-за прокси за 30 дней: ' + pd.account_hours +
      ' аккаунто-часов, отказов прокси — ' + pd.outages +
      (pd.open_now ? '. Сейчас стоят ' + pd.accounts_now + ' ' + plural(pd.accounts_now, 'аккаунт', 'аккаунта', 'аккаунтов') + ' на ' + pd.open_now + ' мёртвых прокси' : '') + '</div>');
  }
  if (v.text) lines.push('<div style="margin-top:4px;color:' + (quiet ? 'var(--hint)' : tone) + '">' + esc(v.text) + '</div>');
  if (rank && !quiet) lines.push('<button type="button" class="btn btn-s" style="margin-top:6px;padding:6px 12px;font-size:var(--fs-md)"'
    + ' onclick="accSurvivalHide(' + rank + ')">Скрыть замечание</button>');
  return '<details class="acc-surv">' + head + '<div class="acc-surv-body">' + lines.join('') + '</div></details>';
}

// Настройка темпа остаётся в инструментах единственного списка аккаунтов.
// Состояния и причины приходят в accounts.verdict из того же пульса на сервере.
function _accSafetyEnsure() {
  const existing = document.getElementById('fsCareful');
  if (existing) return existing;
  const search = document.getElementById('accSearch');
  if (!search || !search.parentNode) return null;
  const label = document.createElement('label');
  label.className = 'chk-row';
  label.style.cssText = 'display:flex;align-items:flex-start;gap:10px;margin:0 0 8px;font-size:var(--fs-md);cursor:pointer';
  label.innerHTML = '<input type="checkbox" id="fsCareful" onchange="fsSetCareful(this)" style="margin-top:2px">'
    + '<span><b>🛡 Бережный режим флота</b><br><span style="color:var(--hint)">'
    + 'Паузы между действиями всех операций длиннее. Операции идут медленнее, '
    + 'аккаунты реже ловят ограничения. Автоматика при высоком риске тормозит сильнее и так.</span></span>';
  search.parentNode.insertBefore(label, search);
  // Панель защиты (этап 5): сила пауз и общий суточный лимит ЛС на аккаунт.
  // Показывается, когда бережный режим включён.
  const panel = document.createElement('div');
  panel.id = 'fsPanel';
  panel.style.cssText = 'display:none;margin:0 0 8px;padding:0 0 0 30px';
  panel.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:4px">Сила пауз</div>'
    + '<div class="lf-chips" id="fsStrength" role="group" aria-label="Сила бережного режима" style="margin-bottom:10px"></div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:4px">Суточный лимит ЛС на аккаунт</div>'
    + '<div style="display:flex;gap:8px;align-items:center">'
    + '<input type="number" id="fsDmCap" class="inp" min="0" max="50" inputmode="numeric" '
    + 'placeholder="0 — без потолка" aria-label="Суточный лимит ЛС на аккаунт" '
    + 'style="flex:1;margin:0" onchange="fsSaveSafety()">'
    + '<span style="font-size:var(--fs-sm);color:var(--hint)">писем/сутки</span></div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px">'
    + 'Потолок для всех операций: аккаунт, отправивший столько писем, до завтра '
    + 'выбывает из рассылок. 0 — без потолка, лимит считается сам по возрасту и истории.</div>';
  label.parentNode.insertBefore(panel, label.nextSibling);
  // Радар жалоб — отдельная защита, не зависит от бережного режима и включён
  // по умолчанию. Опережает бан: гасит аккаунт по доле блоков за сутки.
  const radar = document.createElement('label');
  radar.className = 'chk-row';
  radar.style.cssText = 'display:flex;align-items:flex-start;gap:10px;margin:0 0 8px;font-size:var(--fs-md);cursor:pointer';
  radar.innerHTML = '<input type="checkbox" id="fsRadar" onchange="fsSetRadar(this)" style="margin-top:2px">'
    + '<span><b>📡 Радар жалоб</b><br><span style="color:var(--hint)">'
    + 'Считает долю блокировок на каждом аккаунте за сутки и отводит «горящий» '
    + 'до бана, не дожидаясь реакции Telegram. Бьёт по настоящей причине банов — '
    + 'жалобам получателей, а не по скорости.</span></span>';
  panel.parentNode.insertBefore(radar, panel.nextSibling);
  // Тёплые пути — отдельная защита, включена по умолчанию. Первый контакт
  // отдаём аккаунту, у которого есть общий чат с целью.
  const warm = document.createElement('label');
  warm.className = 'chk-row';
  warm.style.cssText = 'display:flex;align-items:flex-start;gap:10px;margin:0 0 8px;font-size:var(--fs-md);cursor:pointer';
  warm.innerHTML = '<input type="checkbox" id="fsWarm" onchange="fsSetWarm(this)" style="margin-top:2px">'
    + '<span><b>🤝 Тёплые пути</b><br><span style="color:var(--hint)">'
    + 'Первое сообщение цели шлёт аккаунт, у которого есть с ней общий чат '
    + '(он собрал её парсером). Холодное ЛС от незнакомца банится и собирает '
    + 'жалобы в разы чаще, чем сообщение от «своего».</span></span>';
  radar.parentNode.insertBefore(warm, radar.nextSibling);
  // Поведенческая маскировка — отдельная защита, включена по умолчанию.
  const camo = document.createElement('label');
  camo.className = 'chk-row';
  camo.style.cssText = 'display:flex;align-items:flex-start;gap:10px;margin:0 0 8px;font-size:var(--fs-md);cursor:pointer';
  camo.innerHTML = '<input type="checkbox" id="fsCamo" onchange="fsSetCamo(this)" style="margin-top:2px">'
    + '<span><b>🎭 Поведенческая маскировка</b><br><span style="color:var(--hint)">'
    + 'Аккаунт, который только рассылает и ничего больше, Telegram вычисляет как '
    + 'спам-бот. Такие «засвеченные» аккаунты уходят в конец очереди — рассылка '
    + 'идёт прежде всего с тех, у кого есть прогрев, а засвеченные успевают '
    + 'набрать органику.</span></span>';
  warm.parentNode.insertBefore(camo, warm.nextSibling);
  return document.getElementById('fsCareful');
}

// Бережный режим — настройка владельца поверх автоматики губернатора темпа.
// Сила пауз и общий потолок ЛС — тоже его защита от банов (schema_v398).
let FS_STRENGTH = 'normal';
const FS_STRENGTHS = [['soft', 'Мягкий', '×1,3'], ['normal', 'Обычный', '×1,6'], ['strong', 'Сильный', '×2,0']];
function _fsRenderPanel() {
  const panel = document.getElementById('fsPanel');
  const cb = document.getElementById('fsCareful');
  if (!panel || !cb) return;
  panel.style.display = cb.checked ? '' : 'none';
  const box = document.getElementById('fsStrength');
  if (box) box.innerHTML = FS_STRENGTHS.map(([k, l, m]) =>
    `<span class="lf-chip${FS_STRENGTH === k ? ' on' : ''}" role="button" tabindex="0" aria-pressed="${FS_STRENGTH === k}" onclick="fsSetStrength('${k}')">${l} <span style="opacity:.7">${m}</span></span>`).join('');
}
function _fsApply(d) {
  const cb = document.getElementById('fsCareful');
  if (cb) cb.checked = !!(d && d.careful);
  FS_STRENGTH = (d && d.careful_strength) || 'normal';
  const cap = document.getElementById('fsDmCap');
  if (cap && document.activeElement !== cap) cap.value = (d && d.daily_dm_cap) ? String(d.daily_dm_cap) : '';
  const rd = document.getElementById('fsRadar');
  // Радар включён по умолчанию: ответ без поля radar трактуем как «включён».
  if (rd) rd.checked = !d || d.radar !== false;
  const wm = document.getElementById('fsWarm');
  if (wm) wm.checked = !d || d.warm_paths !== false;
  const cm = document.getElementById('fsCamo');
  if (cm) cm.checked = !d || d.camouflage !== false;
  _fsRenderPanel();
}
async function fsLoadCareful() {
  const cb = _accSafetyEnsure();
  if (!cb) return;
  try { _fsApply(await api('/api/miniapp/fleet/safety')); }
  catch (e) { /* настройка не мешает работе экрана */ }
}
// Любое сохранение шлёт всё состояние панели: careful обязателен на сервере,
// strength и cap — поверх него.
async function fsSaveSafety(extra) {
  const cb = document.getElementById('fsCareful');
  if (!cb) return;
  const capEl = document.getElementById('fsDmCap');
  let cap = capEl ? parseInt(capEl.value, 10) : 0;
  if (!isFinite(cap) || cap < 0) cap = 0;
  if (cap > 50) { cap = 50; if (capEl) capEl.value = '50'; }
  const rd = document.getElementById('fsRadar');
  const wm = document.getElementById('fsWarm');
  const cm = document.getElementById('fsCamo');
  const body = Object.assign({careful: !!cb.checked, careful_strength: FS_STRENGTH,
    daily_dm_cap: cap, radar: rd ? !!rd.checked : true,
    warm_paths: wm ? !!wm.checked : true,
    camouflage: cm ? !!cm.checked : true}, extra || {});
  try {
    _fsApply(await api('/api/miniapp/fleet/safety', {method: 'POST', body: JSON.stringify(body)}));
    return true;
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось сохранить настройку'));
    fsLoadCareful();
    return false;
  }
}
async function fsSetCareful(cb) {
  const want = !!cb.checked;
  cb.disabled = true;
  _fsRenderPanel();
  const ok = await fsSaveSafety({careful: want});
  if (ok) toast(cb.checked ? '🛡 Бережный режим включён: паузы длиннее для всех операций'
                           : 'Бережный режим выключен: обычный темп');
  cb.disabled = false;
}
async function fsSetStrength(k) {
  FS_STRENGTH = k;
  _fsRenderPanel();
  const ok = await fsSaveSafety();
  if (ok) { const m = (FS_STRENGTHS.find(s => s[0] === k) || [])[2] || ''; toast('🛡 Сила пауз: ' + m); }
}
async function fsSetRadar(cb) {
  const want = !!cb.checked;
  cb.disabled = true;
  const ok = await fsSaveSafety({radar: want});
  if (ok) toast(want ? '📡 Радар жалоб включён: аккаунты гасятся до бана'
                     : 'Радар жалоб выключен');
  cb.disabled = false;
}
async function fsSetWarm(cb) {
  const want = !!cb.checked;
  cb.disabled = true;
  const ok = await fsSaveSafety({warm_paths: want});
  if (ok) toast(want ? '🤝 Тёплые пути включены: первый контакт от «своего»'
                     : 'Тёплые пути выключены');
  cb.disabled = false;
}
async function fsSetCamo(cb) {
  const want = !!cb.checked;
  cb.disabled = true;
  const ok = await fsSaveSafety({camouflage: want});
  if (ok) toast(want ? '🎭 Маскировка включена: засвеченные аккаунты — в конец'
                     : 'Маскировка выключена');
  cb.disabled = false;
}

// Один тап: снять кулдаун и риск-карантин со ВСЕХ остывающих аккаунтов.
// Раньше в мини-аппе это делалось по одному (кнопка «Сбросить» в строке
// аккаунта), и на флоте с тридцатью остывающими владелец уходил нажимать
// кнопку в бота, где массовый сброс был. Счёт берём с сервера — ровно тот
// набор, который он и сбросит (`services/account_reset.cooled_account_ids`).
async function resetAllCooled() {
  // Число остывающих — с сервера и тем же списком, который кнопка сбросит.
  let _cd = null;
  try { _cd = await api('/api/miniapp/accounts/cooled'); } catch (e) { _cd = null; }
  if (_cd && !_cd.cooled) { toast('⚡ Остывающих аккаунтов нет — сбрасывать нечего'); return; }
  const _cn = _cd ? Number(_cd.cooled || 0) : null;
  if (!await askConfirm((_cn != null
      ? '⚡ Снять кулдаун и риск-карантин с ' + num(_cn) + ' ' + plural(_cn,'остывающего аккаунта','остывающих аккаунтов','остывающих аккаунтов') + '?'
      : '⚡ Снять кулдаун и риск-карантин со всех остывающих аккаунтов?')
    + '\n\nПосле этого они снова попадут в выбор аккаунтов для операций. Остывание назначено защитой от флуда — снимайте, когда знаете, что причина ушла.')) return;
  try {
    const r = await api('/api/miniapp/accounts/reset_cooled', {method:'POST'});
    // Текст — серверный: он один знает, сколько строк реально обновилось и
    // сколько было остывающих. Своя подпись здесь врала бы на расхождении.
    toast(r.message || ('⚡ Сброшено: ' + (r.reset||0)));
    loadAccounts();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Сброс не удался')); }
}

// Добавление аккаунтов пачкой: файлы → разбор → метка → проверка.
//
// РАЗРЫВ. Окно «Добавить аккаунт» умело по одному файлу за раз: вкладка
// «.session» брала один файл (или ZIP пар), вкладка «tdata» — один архив, а
// метку и проверку новым аккаунтам ставили потом, в списке, отдельными
// действиями. Двадцать аккаунтов от поставщика — это двадцать загрузок, потом
// поиск новых строк в списке, потом метка, потом «Проверить». И ни на одном шаге
// не было видно, какой именно файл не прошёл и почему.
//
// Здесь всё за один проход и только существующими ручками сервера:
//   * файлы выбираются сразу пачкой и РАЗБИРАЮТСЯ ДО ЗАГРУЗКИ: .session сам
//     находит свой .json с тем же именем, у ZIP читается оглавление (без
//     распаковки) — видно, tdata это или пары .session и сколько в нём
//     аккаунтов; непригодный файл назван с причиной, а не уходит на сервер;
//   * прокси — общий выбор вверху окна: «Авто» раскладывает по живым прокси,
//     по одному аккаунту на прокси, а новый прокси добавляется там же. Список
//     прокси пачкой вставляют на экране «Прокси» — второго поля для того же
//     здесь нет;
//   * метка (роль) всей пачке — общей дверью accounts/mass add_tag;
//   * «Добавить и проверить»: файлы уходят по одному, у каждого своя строка
//     состояния; затем проверка всей пачки одной операцией (accounts/mass check)
//     с ходом выполнения, и итог по каждому аккаунту с переходом к проблемным.
//
// Подключается <script src> после главного блока index.html: здесь только
// объявления, общие помощники (api, esc, errRu, toast) зовутся в момент клика.

const AB_SESSION_MAX = 20 * 1024 * 1024;   // предел ручки account/add/session_file
const AB_TDATA_MAX = 50 * 1024 * 1024;     // предел ручки account/add/tdata
const AB_JSON_MAX = 64 * 1024;             // часть `json` ручка читает до 64 КБ
const AB_ZIP_CD_MAX = 16 * 1024 * 1024;    // оглавление больше — разбор отдаём серверу
const AB_MAX_FILES = 200;

let _abItems = [];       // строки пачки, см. _abAdd
let _abSeq = 0;          // id строк
let _abBusy = false;     // идёт прогон — список не трогаем
let _abPickGen = 0;      // поздний разбор ZIP старого выбора не пишет в новый

function _abExt(name) {
  const m = /\.([^./\\]+)$/.exec(String(name || ''));
  return m ? m[1].toLowerCase() : '';
}
function _abBase(name) {
  const s = String(name || '').replace(/\\/g, '/');
  return s.slice(s.lastIndexOf('/') + 1).replace(/\.[^.]*$/, '').toLowerCase();
}
function _abSize(n) {
  return n >= 1048576 ? (n / 1048576).toFixed(1) + ' МБ' : Math.max(1, Math.round(n / 1024)) + ' КБ';
}

// Имена файлов ZIP из центрального каталога — без распаковки и без библиотек.
// null — файл не читается как ZIP (или каталог слишком велик для разбора на
// телефоне); решение тогда за сервером, он назовёт причину сам.
async function _abZipNames(file) {
  const tailLen = Math.min(file.size, 65557);
  if (tailLen < 22) return null;
  const tail = new DataView(await file.slice(file.size - tailLen).arrayBuffer());
  let eocd = -1;
  for (let i = tailLen - 22; i >= 0; i--) {
    if (tail.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
  }
  if (eocd < 0) return null;
  const count = tail.getUint16(eocd + 10, true);
  const size = tail.getUint32(eocd + 12, true);
  const off = tail.getUint32(eocd + 16, true);
  // ZIP64 (больше 65535 файлов или 4 ГБ) сюда не доходит по размеру; такие
  // числа читаем как «не разобрать» — решит сервер.
  if (!(size > 0 && size <= AB_ZIP_CD_MAX && off + size <= file.size)) return null;
  const cd = new DataView(await file.slice(off, off + size).arrayBuffer());
  const dec = new TextDecoder();
  const names = [];
  let p = 0;
  for (let k = 0; k < count && p + 46 <= cd.byteLength; k++) {
    if (cd.getUint32(p, true) !== 0x02014b50) return null;
    const nl = cd.getUint16(p + 28, true), xl = cd.getUint16(p + 30, true), cl = cd.getUint16(p + 32, true);
    if (p + 46 + nl > cd.byteLength) return null;
    names.push(dec.decode(new Uint8Array(cd.buffer, cd.byteOffset + p + 46, nl)));
    p += 46 + nl + xl + cl;
  }
  return names;
}

// Что внутри ZIP — по тем же признакам, что ищет сервер: папка tdata — та, где
// лежит key_datas (account_manager._find_all_tdata_roots), пара — `.session` и
// необязательный `.json` с тем же именем (import_session_pairs_from_zip).
function _abZipKind(names) {
  const roots = new Set(), sessions = new Set(), jsons = new Set();
  for (const raw of names) {
    const n = String(raw).replace(/\\/g, '/');
    if (n.endsWith('/')) continue;
    const slash = n.lastIndexOf('/');
    const f = n.slice(slash + 1);
    if (f.startsWith('key_datas')) roots.add(n.slice(0, slash + 1));
    else if (/\.session$/i.test(f)) sessions.add(n.slice(0, -8).toLowerCase());
    else if (/\.json$/i.test(f)) jsons.add(n.slice(0, -5).toLowerCase());
  }
  if (roots.size) {
    return {
      kind: 'tdata', count: roots.size,
      note: 'tdata: аккаунтов — ' + roots.size
        + (sessions.size ? ' (файлы .session в этом архиве не загрузятся — упакуйте их отдельным ZIP)' : ''),
    };
  }
  if (sessions.size) {
    let noJson = 0;
    sessions.forEach(s => { if (!jsons.has(s)) noJson++; });
    return {
      kind: 'pairs', count: sessions.size,
      note: 'пары .session: аккаунтов — ' + sessions.size
        + (noJson ? ' (без .json: ' + noJson + ' — устройство подставится)' : ''),
    };
  }
  return { kind: 'bad', note: 'В архиве нет ни папки tdata (с файлом key_datas), ни файлов .session' };
}

function _abAdd(row) {
  row.id = ++_abSeq;
  row.state = row.kind === 'bad' ? 'skip' : 'wait';
  row.ids = [];
  row.msg = '';
  _abItems.push(row);
  return row;
}

async function abPick(input) {
  if (_abBusy) return;
  const gen = ++_abPickGen;
  const files = Array.from((input && input.files) || []);
  if (input) input.value = '';           // тот же файл можно выбрать снова
  const known = new Set(_abItems.map(r => r.key));
  const fresh = files.filter(f => !known.has(f.name + '|' + f.size));
  const byBase = new Map();
  for (const f of fresh) if (_abExt(f.name) === 'json') byBase.set(_abBase(f.name), f);
  const used = new Set();
  const room = AB_MAX_FILES - _abItems.length;
  let over = 0;
  for (const f of fresh) {
    const ext = _abExt(f.name), key = f.name + '|' + f.size;
    if (ext === 'json') continue;
    if (_abItems.length >= AB_MAX_FILES) { over++; continue; }
    if (ext === 'session') {
      const j = byBase.get(_abBase(f.name)) || null;
      if (j) used.add(j);
      if (f.size > AB_SESSION_MAX) _abAdd({ key, file: f, kind: 'bad', note: 'больше 20 МБ — это не файл сессии' });
      else if (j && j.size > AB_JSON_MAX) _abAdd({ key, file: f, kind: 'bad', note: j.name + ' больше 64 КБ — это не данные устройства' });
      else _abAdd({ key, file: f, json: j, kind: 'session', count: 1,
        note: j ? 'сессия + данные устройства (' + j.name + ')' : 'сессия без .json — устройство подставится' });
    } else if (ext === 'zip') {
      const row = _abAdd({ key, file: f, kind: 'scan', count: 0, note: 'читаю оглавление…' });
      row.state = 'scan';
    } else {
      _abAdd({ key, file: f, kind: 'bad', note: 'не тот формат — нужны .session, .json или .zip' });
    }
  }
  for (const f of fresh) {
    if (_abExt(f.name) === 'json' && !used.has(f)) {
      if (_abItems.length >= AB_MAX_FILES) { over++; continue; }
      _abAdd({ key: f.name + '|' + f.size, file: f, kind: 'bad',
        note: 'рядом нет .session с тем же именем — выберите их вместе' });
    }
  }
  if (over) toast('⚠️ За один проход — до ' + AB_MAX_FILES + ' файлов; лишние ' + over + ' не взяты');
  _abRender();
  for (const row of _abItems.filter(r => r.kind === 'scan')) {
    let kind;
    try {
      const names = await _abZipNames(row.file);
      kind = names ? _abZipKind(names)
        : { kind: 'zip', count: 0, note: 'оглавление не прочиталось — сервер разберёт архив сам' };
    } catch (_) {
      kind = { kind: 'zip', count: 0, note: 'оглавление не прочиталось — сервер разберёт архив сам' };
    }
    if (gen !== _abPickGen || !_abItems.includes(row)) return;
    const max = kind.kind === 'tdata' ? AB_TDATA_MAX : AB_SESSION_MAX;
    if (kind.kind !== 'bad' && row.file.size > max) {
      kind = { kind: 'bad', note: 'больше ' + Math.round(max / 1048576) + ' МБ — разделите на несколько архивов' };
    }
    Object.assign(row, kind);
    row.state = kind.kind === 'bad' ? 'skip' : 'wait';
    _abRender();
  }
}

function abRemove(id) {
  if (_abBusy) return;
  _abItems = _abItems.filter(r => r.id !== id);
  _abRender();
}

const _AB_STATE = {
  wait: ['○', 'var(--hint)'], scan: ['…', 'var(--hint)'], run: ['⏳', 'var(--text)'],
  ok: ['✅', 'var(--green)'], part: ['⚠️', 'var(--orange, #e8a33d)'],
  err: ['❌', 'var(--red)'], skip: ['⛔', 'var(--red)'],
};

function _abRender() {
  const box = document.getElementById('abList');
  if (!box) return;
  const good = _abItems.filter(r => r.kind !== 'bad');
  const accounts = good.reduce((s, r) => s + (r.count || 0), 0);
  const unknownZip = good.some(r => r.kind === 'zip' || r.kind === 'scan');
  const btn = document.getElementById('abStartBtn');
  if (btn && !_abBusy) {
    btn.disabled = !good.length || _abItems.some(r => r.state === 'scan');
    btn.textContent = good.length
      ? '➕ Добавить и проверить' + (accounts ? ' · аккаунтов: ' + accounts + (unknownZip ? '+' : '') : '')
      : '➕ Добавить и проверить';
  }
  if (!_abItems.length) { box.innerHTML = ''; return; }
  const head = '<div style="font-size:var(--fs-sm);color:var(--hint);margin:2px 0 6px">Файлов: ' + _abItems.length
    + ' · к загрузке: ' + good.length
    + (_abItems.length - good.length ? ' · не подходят: ' + (_abItems.length - good.length) : '') + '</div>';
  box.innerHTML = head + _abItems.map(r => {
    const st = _AB_STATE[r.state] || _AB_STATE.wait;
    const del = _abBusy ? '' : '<button type="button" class="btn" onclick="abRemove(' + r.id
      + ')" aria-label="Убрать файл" style="padding:2px 8px;flex:0 0 auto">✕</button>';
    const line = r.msg ? r.msg : r.note;
    return '<div data-ab-row="' + r.id + '" style="display:flex;gap:8px;align-items:flex-start;padding:6px 0;border-top:1px solid var(--border)">'
      + '<span style="flex:0 0 1.4em;color:' + st[1] + '">' + st[0] + '</span>'
      + '<div style="flex:1;min-width:0"><div style="word-break:break-all;font-size:var(--fs-md)">'
      + esc(r.file.name) + ' <span style="color:var(--hint);font-size:var(--fs-xs)">' + _abSize(r.file.size) + '</span></div>'
      + '<div style="color:' + (r.state === 'skip' || r.state === 'err' ? 'var(--red)' : 'var(--hint)')
      + ';font-size:var(--fs-sm);line-height:1.35">' + esc(line || '') + '</div></div>' + del + '</div>';
  }).join('');
}

// Открытие вкладки: подсказки меток из уже заведённых.
async function abOpen() {
  _abRender();
  const dl = document.getElementById('abTagList');
  if (!dl || dl.dataset.loaded) return;
  try {
    const d = await api('/api/miniapp/accounts/tags');
    dl.innerHTML = (d && d.tags || []).map(t => '<option value="' + esc(t.tag) + '"></option>').join('');
    dl.dataset.loaded = '1';
  } catch (_) { /* подсказки необязательны: метку можно вписать руками */ }
}

function _abUploadPath(row) {
  return row.kind === 'tdata' ? '/api/miniapp/account/add/tdata' : '/api/miniapp/account/add/session_file';
}

async function _abUploadOne(row, proxyId) {
  const fd = new FormData();
  fd.append('file', row.file, row.file.name);
  if (row.json) fd.append('json', row.json, row.json.name);
  if (proxyId) fd.append('proxy_id', proxyId);
  // ZIP с неразобранным оглавлением: сервер сам смотрит сигнатуру ZIP и ведёт
  // пары .session; tdata-архив по этой ручке не пройдёт — пробуем tdata-ручку.
  // Сервер ждёт конвертацию до 240 с; обычные 30 с запроса оборвали бы
  // крупный tdata на середине, хотя аккаунты уже добавляются.
  const path = _abUploadPath(row), long = 300000;
  try {
    return await api(path, { method: 'POST', body: fd, timeoutMs: long });
  } catch (e) {
    if (row.kind !== 'zip') throw e;
    const fd2 = new FormData();
    fd2.append('file', row.file, row.file.name);
    if (proxyId) fd2.append('proxy_id', proxyId);
    return await api('/api/miniapp/account/add/tdata', { method: 'POST', body: fd2, timeoutMs: long });
  }
}

// Состояние — той же одной меткой, что строка списка и карточка аккаунта
// (accStatusOf, screens/accounts_list.js: серверный verdict, а без него —
// запасная цепочка). Своя таблица ярлыков здесь называла бы аккаунт иначе,
// чем список, куда человек перейдёт по «Открыть».
function _abVerdict(a) {
  const s = accStatusOf(a);
  // «Пауза» вернётся сама (кулдаун, карантин) — это не проблема новой пачки.
  const bad = a.verdict ? !['ok', 'pause'].includes(a.verdict.level) : s.cls !== 'b-gr';
  return { bad, text: s.status, reason: accVerdictReason(a.verdict) || a.status_reason || '' };
}

async function _abWaitOp(opId, onTick) {
  const id = String(opId);
  for (let i = 0; i < 240; i++) {            // до ~12 минут по 3 с
    await new Promise(r => setTimeout(r, 3000));
    let d;
    try { d = await api('/api/miniapp/operation/' + id, { cache: 'no-store' }); } catch (_) { continue; }
    if (!d || d.operation_id !== id) continue;
    onTick(d);
    if (['done', 'partial', 'failed', 'stopped'].includes(d.lifecycle)) return d;
  }
  return null;
}

async function _abDetails(ids) {
  const out = new Map();
  let next = 0;
  const worker = async () => {
    while (next < ids.length) {
      const id = ids[next++];
      try { out.set(id, await api('/api/miniapp/account/' + id)); } catch (e) { out.set(id, { _err: errRu(e, 'не прочиталось') }); }
    }
  };
  await Promise.all([worker(), worker(), worker(), worker()]);
  return out;
}

function abOpenAccount(id) {
  closeAccImportModal();
  if (typeof openAccount === 'function') openAccount(id);
}

function _abRunLine(html) {
  const run = document.getElementById('abRun');
  if (!run) return;
  run.style.display = 'block';
  run.innerHTML = html;
}

async function abStart() {
  if (_abBusy) return;
  const rows = _abItems.filter(r => r.state === 'wait' || r.state === 'err');
  if (!rows.length) { _accErr('Выберите файлы аккаунтов'); return; }
  _accErr('');
  const btn = document.getElementById('abStartBtn');
  const tagInput = document.getElementById('abTag');
  const tag = String(tagInput && tagInput.value || '').trim().replace(/^#+/, '').trim().slice(0, 32);
  _abBusy = true;
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Добавляю…'; }
  const lines = [];
  const show = extra => _abRunLine(lines.map(l => '<div style="margin:3px 0">' + l + '</div>').join('') + (extra || ''));
  try {
    const proxyId = (typeof _accProxy === 'function' ? _accProxy().id : null) || null;

    // 1. Файлы — по одному: конвертация tdata тяжёлая, параллель только
    //    растянула бы каждую загрузку и упёрлась в тайм-аут.
    const ids = [];
    let lost = 0;
    for (let i = 0; i < rows.length; i++) {
      const row = rows[i];
      row.state = 'run'; row.msg = 'загружаю…'; _abRender();
      show('⏳ Файл ' + (i + 1) + ' из ' + rows.length);
      try {
        const r = await _abUploadOne(row, proxyId);
        if (typeof r.added === 'number') {
          const got = Array.isArray(r.account_ids) ? r.account_ids.filter(Number.isInteger)
            : (Number.isInteger(r.account_id) ? [r.account_id] : []);
          row.ids = got;
          lost += Math.max(0, r.added - got.length);
          const found = r.found || r.added;
          row.state = r.added < found ? 'part' : 'ok';
          row.msg = 'добавлено ' + r.added + (found !== r.added ? ' из ' + found : '')
            + (r.errors && r.errors.length ? ' · не прошли: ' + r.errors.join('; ') : '');
        } else {
          row.ids = Number.isInteger(r.account_id) ? [r.account_id] : [];
          row.state = 'ok';
          row.msg = 'добавлен' + (r.username ? ' @' + r.username : '');
        }
        row.ids.forEach(id => { if (!ids.includes(id)) ids.push(id); });
      } catch (e) {
        row.state = 'err';
        row.msg = errRu(e, 'не удалось загрузить');
      }
      _abRender();
    }
    const failed = rows.filter(r => r.state === 'err').length;
    const added = ids.length + lost;
    lines.push('📥 Добавлено аккаунтов: <b>' + added + '</b>' + (failed ? ' · файлов с ошибкой: ' + failed : ''));
    if (lost) lines.push('ℹ️ Ещё ' + lost + ' добавлены без метки и проверки: сервер не назвал их номера. Они уже в списке аккаунтов.');
    if (typeof loadAccounts === 'function') loadAccounts();
    if (!ids.length) { show(); return; }

    // 2. Метка всей пачке.
    if (tag) {
      try {
        const t = await api('/api/miniapp/accounts/mass', { method: 'POST', body: JSON.stringify({ op: 'add_tag', account_ids: ids, value: tag }) });
        lines.push('🏷 Метка «' + esc(t.tag || tag) + '»: ' + (t.count != null ? t.count : ids.length));
      } catch (e) {
        lines.push('⚠️ Метка не поставилась: ' + esc(errRu(e, 'ошибка')));
      }
    }

    // 3. Проверка пачки одной операцией.
    let op = null;
    try {
      const c = await api('/api/miniapp/accounts/mass', { method: 'POST', body: JSON.stringify({ op: 'check', account_ids: ids }) });
      op = c && c.op_id;
    } catch (e) {
      lines.push('⚠️ Проверка не запустилась: ' + esc(errRu(e, 'ошибка')));
    }
    if (op) {
      show('⏳ Проверка поставлена в очередь…');
      const fin = await _abWaitOp(op, d => {
        const total = +d.total_items || ids.length, done = +d.done_items || 0;
        show('⏳ Проверка: ' + done + ' из ' + total
          + '<div style="height:4px;background:var(--border);border-radius:2px;margin-top:4px"><div style="height:4px;width:'
          + Math.min(100, Math.round(done * 100 / Math.max(1, total))) + '%;background:var(--accent, #3a8ee6);border-radius:2px"></div></div>');
      });
      lines.push(fin ? ('🔎 Проверка: ' + esc(fin.lifecycle_label || fin.status) + (fin.summary ? ' — ' + esc(fin.summary) : ''))
        : '🔎 Проверка ещё идёт — итог будет в «Очереди операций»; ниже — что известно сейчас.');
    }

    // 4. Итог по каждому аккаунту: проблемные первыми, с переходом в карточку.
    const det = await _abDetails(ids);
    const res = ids.map(id => {
      const a = det.get(id) || {};
      const v = a._err ? { bad: true, text: 'Не прочитался: ' + a._err } : _abVerdict(a);
      const name = a.username ? '@' + a.username : (a.first_name || a.phone || ('#' + id));
      return { id, name, v, reason: v.reason || '' };
    }).sort((x, y) => (y.v.bad ? 1 : 0) - (x.v.bad ? 1 : 0));
    const bad = res.filter(x => x.v.bad).length;
    lines.push('<b>' + (bad ? 'С проблемой: ' + bad + ' из ' + res.length : 'Все ' + res.length + ' работают') + '</b>');
    show('<div style="margin-top:6px">' + res.map(x =>
      '<div style="display:flex;gap:8px;align-items:center;padding:5px 0;border-top:1px solid var(--border)">'
      + '<div style="flex:1;min-width:0"><div>' + esc(x.name) + '</div><div style="font-size:var(--fs-sm);color:'
      + (x.v.bad ? 'var(--red)' : 'var(--hint)') + '">' + esc(x.v.text) + (x.reason && x.v.bad ? ' · ' + esc(x.reason) : '') + '</div></div>'
      + (x.v.bad ? '<button type="button" class="btn" onclick="abOpenAccount(' + x.id + ')" style="flex:0 0 auto;padding:6px 10px">Открыть</button>' : '')
      + '</div>').join('') + '</div>');
    if (typeof loadAccounts === 'function') loadAccounts();
    tg.HapticFeedback?.notificationOccurred(bad || failed ? 'warning' : 'success');
  } finally {
    _abBusy = false;
    _abRender();
    if (btn) btn.disabled = !_abItems.some(r => r.state === 'wait' || r.state === 'err');
  }
}

function _accSessionsScope(scope) {
  return TK && scope?.proof && scope.proof===_deviceProof && scope===_editorAuth();
}

function retireAccountSessionsRead(message) {
  _accSessionRead = null;
  txt('accsess-body', invalidResourceNotice(message || 'Откройте сеансы заново из карточки аккаунта.'));
}

function _observeAccountSessionsRead() {
  const view = _accSessionRead;
  if (view && STACK.includes('s-accsessions') && !_accSessionsScope(view.scope))
    retireAccountSessionsRead(_accSessionsReopen);
}

function _observeAccountSessionsOnOpen() {
  if (_accSessionsObserving) return;
  const screen = document.getElementById('s-accsessions');
  if (!screen) return;
  _accSessionsObserving=true;
  for (const event of ['focus','pageshow']) window.addEventListener(event, _observeAccountSessionsRead);
  document.addEventListener('visibilitychange', _observeAccountSessionsRead);
  window.addEventListener('storage', event => {
    if (event.key === DEVICE_TOKEN_KEY || event.key == null) _observeAccountSessionsRead();
  });
  new MutationObserver(_observeAccountSessionsRead).observe(screen, {attributeFilter:['class']});
}

function refreshAccountSessions() {
  const view = _accSessionRead;
  if (!view || STACK.at(-1)!=='s-accsessions') return;
  if (!_accSessionsScope(view.scope)) {
    retireAccountSessionsRead(_accSessionsReopen);
    return;
  }
  return openAccSessions(view.id);
}

function _accSessionHashValid(value) {
  if (typeof value!=='string'||!(/^-?[1-9][0-9]{0,18}$/.test(value))) return false;
  const negative=value.startsWith('-'), digits=negative?value.slice(1):value;
  return digits.length<19||digits<=(negative?'9223372036854775808':'9223372036854775807');
}

async function _accSessAct(kind, hash, trust, btn) {
  const view=_accSessionRead, revision=STACK_REV;
  const retained=()=>_accSessionRead===view && STACK.includes('s-accsessions');
  const live=()=>retained() && revision===STACK_REV && STACK.at(-1)==='s-accsessions' &&
    document.getElementById('accsess-body')?.contains(btn) && _accSessionsScope(view.scope);
  if (!view?.hashes || !btn || btn.disabled || !live()) return;
  const close=kind!=='trust', all=kind==='all';
  if ((!all && !view.hashes.has(hash)) || (close && (!view.canClose || (!all && view.hashes.get(hash))))) return;
  let pending=_accSessionActions.get(view.scope);
  if (!pending) _accSessionActions.set(view.scope, pending=new Set());
  if (pending.has(view.id)) return;
  pending.add(view.id);
  btn.disabled=true;
  const reread=()=>{
    const shown = _accSessionRead;
    if (shown?.id!==view.id || shown.scope!==view.scope ||
        !STACK.includes('s-accsessions') || !_accSessionsScope(shown.scope)) return;
    // A replacement view of the SAME account may have read before this
    // transport settled. Retire its pending read too, without touching B.
    _accSessionRead={id:shown.id,scope:shown.scope};
    txt('accsess-body', errHtml('Результат не подтверждён. Обновите список сеансов.', retryCall('refreshAccountSessions')));
  };
  let sent=false;
  try {
    // Масштаб называется ДО запуска: «все чужие» без числа читается как «весь
    // список», а их может быть один из двенадцати. Число берём из того же
    // снимка `view`, по которому действие и пойдёт, а не из глобала: иначе
    // подтверждение назовёт одно, а сервер сделает другое.
    const foreignN = all
      ? [...view.hashes.values()].filter(t => !t).length
      : 0;
    if (all && !foreignN) { toast('✅ Чужих сеансов нет'); return; }
    if (close && !await askConfirm(all
      ? `Завершить ${num(foreignN)} ${plural(foreignN, 'чужой сеанс', 'чужих сеанса', 'чужих сеансов')} этого аккаунта?`
        + '\n\nСеансы, помеченные «это я», и наш запасной ключ останутся.'
      : 'Завершить этот сеанс? Устройство выйдет из аккаунта.')) return;
    if (!live()) return;
    const path=all?'/security/close_foreign':close?'/session/close':'/session/trust';
    const body=all?{}:close?{hash}:{hash,trust};
    sent=true;
    // Scope the protection to these actions. A valid PIN can continue in the
    // same view, but a 401 must never resubmit a confirmed change.
    const answer=await _apiRaw('/api/miniapp/account/'+view.id+path, {
      method:'POST',body:JSON.stringify(body),editorScope:view.scope,editorActive:live,noAuthReplay:true,
    });
    if (!live() || answer?.ok!==true ||
        (all && (!Number.isSafeInteger(answer.total) || answer.total<0 || answer.closed!==answer.total))) {
      reread(); return;
    }
    if (close) {
      try { tg.HapticFeedback?.notificationOccurred?.('success'); } catch (_) {}
      toast(all?(answer.total===0?'✅ Чужих сеансов нет':'🛡 Чужие сеансы закрыты'):'🚪 Сеанс завершён');
    } else toast(trust?'✅ Помечено «это я»':'↩️ Пометка снята');
    openAccSessions(view.id);
  } catch(e) {
    if (e?.need_pin && e?.cancelled) return;
    // The real close routes can return HTTP 400 on a Telegram timeout, not
    // only on validation. A fresh read is required before another change.
    if (sent && (close || !live() || e?.status===401 || !e?.status || e.status>=500)) reread();
    else if (live()) toast('⚠️ '+errRu(e,'Не удалось изменить сеансы'));
  } finally {
    pending.delete(view.id);
    if (btn.isConnected) btn.disabled=false;
  }
}
