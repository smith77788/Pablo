// Экран «Боты»: список, фильтры, поиск по флоту, массовый выбор и добавление.
//
// Вынесено из index.html без изменения поведения. Карточка бота и её
// подэкраны — в bot_detail.js, фабрика — в bot_factory.js, сетка — в
// bot_mesh.js: разбиение по экранам, а не по размеру файла.
//
// Файл — обычный классический скрипт: он делит глобальную область с
// index.html и грузится ПОСЛЕ основного блока. Поэтому глобальные
// переменные экрана (BOTS, BOT_SEL, фильтры) остаются объявленными в
// index.html — переносить объявления нельзя, их читает код, который
// грузится раньше.

// «1 ботов», «3 ботов» — счётчик над списком не склонялся.
function _botsCountLabel(n) {
  return n ? n + ' ' + plural(n, 'бот', 'бота', 'ботов') : '';
}

let _botListGen = 0, _botListBusy = false, _botListSort = null;
let _botListScope = null, _botCataloguePrompt;
const _botCatalogueWrites = new WeakSet();

function _botListSession() {
  const proof = _editorProof();
  const scope = TK && proof && proof === _deviceProof ? _editorAuth() : null;
  if (_botListScope && _botListScope !== scope) {
    _botCataloguePrompt?.release();
    ++_botListGen;
    _botListBusy = BOT_LOADING = false;
    _botListSort = null;
    clearTimeout(_botSearchT);
    BOT_SEARCH = ''; BOT_FILTER = 'all';
    const search = document.getElementById('botSearch');
    if (search) search.value = '';
    BOTS = [];
    BOT_TOTAL = BOT_OFFSET = 0;
    BOT_CHECK = {};
    BOT_SEL.clear();
    BOT_SEL_MODE = false;
    catalogResourceMenus.bot = false;
    const wrap = document.getElementById('botList');
    if (wrap) {
      wrap.cardRevision = Symbol();
      wrap.className = '';
      wrap.innerHTML = errHtml('Сеанс изменился. Обновите список.', 'loadBots()');
    }
    for (const id of ['bots-cnt', 'botFilterChips', 'botLoadMore']) {
      document.getElementById(id)?.replaceChildren();
    }
    for (const id of ['botTools', 'botSelBar']) {
      const el = document.getElementById(id);
      if (el) el.style.display = 'none';
    }
    const toggle = document.getElementById('botSelToggle');
    if (toggle) toggle.textContent = '☑️ Выбрать';
    updateBotSelBar();
    syncSelBarGap('botSelBar');
    if (typeof uxStale === 'function') uxStale('botList', false);
  }
  _botListScope = scope;
  return scope;
}

window.addEventListener('focus', _botListSession);
window.addEventListener('pageshow', _botListSession);
document.addEventListener('visibilitychange', _botListSession);
window.addEventListener('storage', e => {
  if (e.key === DEVICE_TOKEN_KEY || e.key === null) _botListSession();
});


// Ключ кэша списка ботов — на владельца. При входе через браузер владелец
// Telegram неизвестен, и общего кэша тогда нет вовсе.
function _botListCacheKey() {
  const owner = String(tg?.initDataUnsafe?.user?.id || '');
  return /^\d+$/.test(owner) ? 'infragram_cache_bots:' + owner : null;
}

// Only confirmed catalogue receipts can replace the list or its cache.
function _botPageReceipt(d, offset) {
  const invalid = () => { throw new Error('Список ботов не подтверждён. Повторите загрузку.'); };
  if (!Array.isArray(d?.bots) || !Number.isSafeInteger(d.total) || d.total < d.bots.length ||
      (!d.bots.length && d.total > offset) || (d.offset != null && d.offset !== offset)) invalid();
  const ids = new Set();
  for (const b of d.bots) {
    if (!b) invalid();
    const id = catalogResourceId(b, 'bot');
    if (!/^[1-9]\d{0,18}$/.test(id) || BigInt(id) > 9223372036854775807n ||
        ids.has(id) || (typeof b.bot_id === 'number' ? !Number.isInteger(b.bot_id) || Number(id) !== b.bot_id
          : typeof b.bot_id !== 'string' || b.bot_id !== id)) invalid();
    ids.add(id);
  }
  return d.bots;
}

async function loadBots() {
  const scope = _botListSession();
  if (!scope) return;
  const gen=++_botListGen, sort=fleetSortQS('bots');
  _botListBusy=true; BOT_LOADING=false;
  fleetToolsInit('bots');
  if (!document.getElementById('botCatalogGo')) {
    document.getElementById('botSearch')?.insertAdjacentHTML('afterend',
      '<button class="btn btn-s" id="botCatalogGo" onclick="botCatalogGo(this)">Поиск по всем своим ботам</button>');
  }
  const query = '/api/miniapp/bots?limit=' + BOT_PAGE + '&offset=0' + sort;
  // Тёплый старт: пока идёт запрос, показываем прежние строки из кэша и
  // честно помечаем их полосой «последние данные» (`uxStale`). Кэш
  // ПОИМЁННЫЙ — ключ с id владельца, как у списка аккаунтов: прежний общий
  // ключ `infragram_cache_bots` показал бы чужой флот после входа другим
  // владельцем, поэтому его и выбрасывали при каждом открытии, а вместе с
  // ним пропал и тёплый старт — экран ботов открывался пустым всегда.
  //
  // Снимок сверяется с ТЕКУЩИМ запросом (порядок/лимит): иначе строки из
  // кэша выглядели бы ответом на другой срез. Итогового числа и кнопки
  // «Загрузить ещё» у снимка нет — догружать страницу поверх непроверенного
  // среза нельзя, поэтому `_botListSort` остаётся null, и `renderBotLoadMore`
  // говорит «Показан сохранённый список» с кнопкой повтора.
  const cacheKey = _botListCacheKey();
  if (!BOTS.length) {
    const cached = cacheKey ? getCached(cacheKey) : null;
    if (cached && cached.query === query && (cached.bots || []).length) {
      BOTS = cached.bots;
      BOT_OFFSET = BOTS.length;
      BOT_TOTAL = BOTS.length;
      renderBotFilterChips();
      renderBots();
      renderBotLoadMore(_botsFiltered().length);
      if (typeof uxStale === 'function') uxStale('botList', true);
    }
  }
  // Прежний ОБЩИЙ ключ убираем здесь же: `infragram_cache_bots` без id
  // владельца мог показать чужой флот.
  try { localStorage.removeItem('infragram_cache_bots'); } catch (_) {}
  if (BOTS.length && typeof uxStale === 'function') { uxStale('botList', false); uxStale('botList', true); }
  try {
    const d = await api(query, {editorScope:scope});
    if (_botListSession() !== scope || gen!==_botListGen) return;
    const rows = _botPageReceipt(d, 0);
    _botListSort=sort;
    catalogResourceMenus.bot = d.resource_menu === true;
    BOTS = rows;
    BOT_OFFSET = BOTS.length;
    BOT_TOTAL = d.total;
    const cntEl = document.getElementById('bots-cnt');
    if (cntEl) cntEl.textContent = _botsCountLabel(BOT_TOTAL);
    renderBotFilterChips();
    renderBots();
    if (cacheKey) setCache(cacheKey, {query, bots: BOTS.slice(0, 60), total: BOT_TOTAL});
    if (typeof uxStale === 'function') uxStale('botList', false);
  } catch(e) {
    if (_botListSession() !== scope || gen!==_botListGen) return;
    if (typeof uxStale === 'function') uxStale('botList', !!BOTS.length);
    if (BOTS.length) {
      const note = document.getElementById('botList-stale');
      if (note) note.textContent = 'Показаны последние данные. Обновление не удалось.';
      renderBotLoadMore(_botsFiltered().length);
      if (_botListSort===fleetSortQS('bots')) toast('⚠️ ' + errRu(e, 'Не удалось обновить список'));
      return;
    }
    const wrap = document.getElementById('botList');
    if (wrap) { wrap.className=''; wrap.innerHTML = errHtml(errRu(e),'loadBots()'); }
  } finally { if (gen===_botListGen) _botListBusy=false; }
}

// «Загрузить ещё» догружает СЛЕДУЮЩУЮ страницу. Раньше эндпоинт не умел offset,
// и кнопка перезапрашивала срез побольше: 500, потом 1000, потом 1500 — те же
// строки заново, и всё это с потолком 5000, за которым боты были недостижимы.
// Выбор хранится по bot_id, догрузка его не рвёт.
function loadMoreBotsFromButton(button) {
  // The shared guard disables the button before running, which can blur it.
  const wasFocused = document.activeElement === button;
  return uxMoreGuard(button, () => loadMoreBots(wasFocused));
}

async function loadMoreBots(wasFocused = false) {
  const scope = _botListSession();
  if (!scope || _botListBusy || BOT_LOADING || BOTS.length >= BOT_TOTAL) return;
  const gen=_botListGen, sort=fleetSortQS('bots');
  if (sort!==_botListSort) return;
  BOT_LOADING = true;
  const box = document.getElementById('botLoadMore');
  const hadFocus = wasFocused || box?.contains(document.activeElement);
  if (box) box.innerHTML = '<p role="status" tabindex="-1" class="lst-more-note">Загружаем ещё…</p>';
  const status = box?.firstElementChild;
  if (hadFocus) status?.focus({preventScroll:true});
  const restore = () => {
    if (status && status === document.activeElement) return () =>
      (box.querySelector('button') || document.getElementById('bots-title'))?.focus();
    return () => {};
  };
  try {
    const d = await api('/api/miniapp/bots?limit=' + BOT_PAGE + '&offset=' + BOT_OFFSET + sort, {editorScope:scope});
    if (_botListSession() !== scope || gen!==_botListGen) return;
    const more = _botPageReceipt(d, BOT_OFFSET);
    // Пустая страница (ботов удалили между запросами) — дальше идти некуда,
    // иначе кнопка «загрузить ещё» осталась бы вечной.
    if (!more.length) {
      BOT_TOTAL = d.total;
      if (d.total < BOT_OFFSET || d.total < BOTS.length) {
        // Count confirmed, identities of deleted rows unknown: retain old
        // snapshot as stale and require an explicit list refresh.
        _botListSort = null;
        if (typeof uxStale === 'function') uxStale('botList', true);
        const note = document.getElementById('botList-stale');
        if (note) note.textContent = 'Список изменился. Показаны последние данные: обновите список.';
      }
    } else {
      const known = new Set(BOTS.map(b=>String(b.bot_id)));
      more.forEach(b => { if (!known.has(String(b.bot_id))) BOTS.push(b); });
      BOT_OFFSET += more.length;
      BOT_TOTAL = d.total;
    }
    const cntEl = document.getElementById('bots-cnt');
    if (cntEl) cntEl.textContent = _botsCountLabel(BOT_TOTAL);
    renderBotFilterChips();
    const focus = restore();
    BOT_LOADING = false;
    renderBots();
    focus();
    if (BOT_SEL_MODE) updateBotSelBar();
  } catch(e) {
    if (_botListSession() !== scope || gen!==_botListGen) return;
    toast('⚠️ '+(errRu(e,'Ошибка')));
    // Не оставляем застрявшую крутилку: у сценария всегда есть видимый выход.
    const focus = restore();
    if (box) box.innerHTML = '<button class="btn btn-s" onclick="loadMoreBots()" style="width:100%;font-size:var(--fs-md);padding:10px">↺ Повторить загрузку</button>';
    focus();
  } finally { if (gen===_botListGen) BOT_LOADING = false; }
}

// Поиск спрашивает СЕРВЕР и ДОГРУЖАЕТ найденных в общий набор. Раньше он шёл
// по загруженным строкам: у владельца с большим парком «ничего не найдено»
// означало «нет среди загруженных», а добраться до остальных можно было только
// кнопкой «загрузить ещё». Догрузка (а не замена) оставляет `BOTS` полным —
// из него берут выбор бота другие экраны и рассылка по сети ботов.
let BOT_SEARCH_SERVER = '';
function onBotSearch(v) {
  handleBotSearch(v);
}

function handleBotSearch(v) {
  const previous = _botListScope, scope = _botListSession();
  if (!scope || previous && previous !== scope) return;
  BOT_SEARCH = (v||'').trim().toLowerCase();
  clearTimeout(_botSearchT);
  _botSearchT = setTimeout(async () => {
    if (_botListSession() !== scope) return;
    renderBotFilterChips(); renderBots();
    const needle = BOT_SEARCH;
    // Одна буква на большом парке — это почти весь парк: ждём двух.
    if (needle.length < 2 || BOT_SEARCH_SERVER === needle) return;
    // Спрашиваем сервер, только если среди загруженных НЕ НАШЛОСЬ: иначе
    // владелец уже видит ответ, а запрос только тратит его трафик.
    if (_botsFiltered().length) return;
    // И только когда страница не в пути: второй запрос списка поверх идущей
    // догрузки затирает её страницу (deploy/scripts/check_bot_catalogue_session_dom.mjs
    // «search keeps the in-flight bot page visible»). Молчать об этом нельзя,
    // поэтому оговорка «среди загруженных» в renderBotLoadMore остаётся: она
    // честна ровно тогда, когда на сервер мы не ходили.
    if (_botListBusy || BOT_LOADING) return;
    try {
      const d = await api('/api/miniapp/bots?limit=200&q=' + encodeURIComponent(needle),
                          {editorScope:scope});
      if (BOT_SEARCH !== needle || _botListSession() !== scope) return;
      const rows = _botPageReceipt(d, 0);
      BOT_SEARCH_SERVER = needle;
      const known = new Set(BOTS.map(b => String(b.bot_id)));
      let added = 0;
      for (const b of rows) {
        if (!known.has(String(b.bot_id))) { BOTS.push(b); added++; }
      }
      if (added) { renderBotFilterChips(); renderBots(); }
    } catch(_) { /* поиск на сервере — уточнение, список уже показан */ }
  }, 300);
}

function filterBots(mode) {
  BOT_FILTER = mode;
  renderBotFilterChips();
  renderBots();
  try { tg.HapticFeedback?.selectionChanged(); } catch(_) {}
}

function resetBotFilters() {
  BOT_SEARCH = ''; BOT_FILTER = 'all'; BOT_SEARCH_SERVER = '';
  const i = document.getElementById('botSearch'); if (i) i.value = '';
  renderBotFilterChips(); renderBots();
}

function renderBotFilterChips() {
  const box = document.getElementById('botFilterChips');
  if (!box) return;
  const focused = box.contains(document.activeElement) ? document.activeElement.dataset.botFilter : null;
  const by = {ok:0, problem:0, off:0};
  BOTS.forEach(b => { const st=_botState(b); if (st==='ok') by.ok++; else if (st==='off') by.off++; else by.problem++; });
  // Пустой срез не показываем: чип, за которым никого нет, — обещание без содержания.
  const defs = [['all','Все',BOTS.length], ['problem','⚠️ Проблема',by.problem],
                ['ok','🟢 Работают',by.ok], ['off','⏸ Выключены',by.off]];
  const vis = defs.filter(([k,,n]) => k==='all' || n>0);
  // Активный срез мог опустеть после перезагрузки — иначе список остался бы
  // пустым, а чипа, которым это снять, на экране уже нет.
  if (!vis.some(([k]) => k === BOT_FILTER)) BOT_FILTER = 'all';
  if (vis.length <= 1) {
    box.style.display='none'; box.innerHTML='';
    if (focused) document.getElementById('bots-title')?.focus({preventScroll:true});
    return;
  }
  box.style.display='flex';
  box.innerHTML = vis.map(([k,lbl,n]) =>
    `<span class="lf-chip${BOT_FILTER===k?' on':''}" data-bot-filter="${k}" role="button" tabindex="0" aria-pressed="${BOT_FILTER===k}" onclick="filterBots('${k}')">${lbl} ${n}</span>`).join('');
  if (focused) {
    // The list was redrawn; hand keyboard focus back only if it was in the filter group.
    const chips = [...box.children];
    (chips.find(chip => chip.dataset.botFilter === focused) || chips[0])?.focus({preventScroll:true});
  }
}

// Остаток списка — честной строкой, а не молчанием.
function renderBotLoadMore(shownCount) {
  const box = document.getElementById('botLoadMore');
  // A local search or filter may repaint rows while this page is still in flight.
  if (!box || BOT_LOADING) return;
  const loaded = BOTS.length;
  if (loaded && _botListSort!==fleetSortQS('bots')) {
    box.innerHTML='<div class="lst-more-note">Показан прежний порядок списка.</div>'
      + '<button class="btn btn-s" onclick="loadBots()" style="width:100%;font-size:var(--fs-md);padding:10px">↺ Повторить обновление</button>';
    return;
  }
  if (!loaded || loaded >= BOT_TOTAL) { box.innerHTML=''; return; }
  const filtering = !!(BOT_SEARCH || BOT_FILTER !== 'all');
  // Поиск идёт по загруженным: «ничего не найдено» при неполном списке — не
  // ответ, а половина ответа. Говорим, сколько именно просмотрено.
  //
  // Прежде здесь была и вторая строка — «больше сервер за раз не отдаёт, сузьте
  // поиск», — которая появлялась на потолке 5000. Выполнить этот совет было
  // нельзя: поиск шёл по тем же загруженным строкам, и остальные боты не
  // доставались никак. Потолка больше нет, страницы идут по offset до конца.
  // Если поиск уже сходил на сервер, «среди загруженных» — неправда: искали по
  // ВСЕМ ботам, а найденные догружены сюда. Неверная оговорка хуже её
  // отсутствия: она отправляет владельца жать «загрузить ещё» без причины.
  const note = filtering
    ? (BOT_SEARCH && BOT_SEARCH_SERVER === BOT_SEARCH
        ? `Найдено ${shownCount!=null?shownCount:0} — искали по всем ботам.`
        : `Найдено ${shownCount!=null?shownCount:0} среди загруженных ${loaded} из ${BOT_TOTAL}.`)
    : '';
  box.innerHTML = (note ? `<div class="lst-more-note">${esc(note)}</div>` : '')
    + `<button class="btn btn-s" onclick="loadMoreBotsFromButton(this)" style="width:100%;font-size:var(--fs-md);padding:10px">Загрузить ещё · показано ${loaded} из ${BOT_TOTAL}</button>`;
}

// Масштаб массовых действий вкладки «Боты» — один снимок с сервера.
//
// Три кнопки запускали работу, не называя её объёма: скан флота молчал о числе
// аккаунтов (и запускался на пустом флоте), «Подключить найденных» обещала всех
// при пачке в `connect_cap` за раз, а проверка токенов молчала и о числе ботов,
// и о том, что боты на паузе проверки не проверяются. Снимок берётся В МОМЕНТ
// нажатия: цифра из кэша экрана через полчаса — такая же неправда, как её
// отсутствие.
async function botsMassScale() {
  try { return await api('/api/miniapp/bots/mass/preview'); }
  catch (e) { return null; }
}

// Скан флота на ботов: спрашивает @BotFather от лица каждого аккаунта.
// Токены при этом не добываются — это отдельный диалог на каждого бота;
// задача скана быстро показать, ЧТО есть и на каком аккаунте.
async function scanFleetBots() {
  const sc = await botsMassScale();
  if (sc && typeof sc.scan_accounts === 'number' && !sc.scan_accounts) {
    toast('❗ Сканировать нечем: нет активных аккаунтов с сессией');
    return;
  }
  const n = sc ? sc.scan_accounts : 0;
  const busy = sc ? (sc.scan_busy || 0) : 0;
  const ask = (n
      ? `Спросить @BotFather на ${num(n)} ${plural(n, 'аккаунте', 'аккаунтах', 'аккаунтах')} флота, какие боты им принадлежат?`
      : 'Спросить @BotFather на каждом аккаунте флота, какие боты им принадлежат?')
    + (busy ? `\n\n⏳ Из них заняты другой операцией: ${num(busy)} — их скан пропустит.` : '')
    + '\nЭто займёт время: обращения к BotFather разносятся, чтобы не ловить лимиты.';
  if (!await askConfirm(ask)) return;
  try {
    const r = await api('/api/miniapp/bots/scan_fleet', {method:'POST', body:'{}'});
    toast('🔍 Скан запущен' + (r.op_id ? ' · операция #'+r.op_id : ''));
    if (r.op_id) pollOpResult(r.op_id, 'Скан флота на ботов');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

// Подключение найденных пакетом: скан даёт username, а подключить бота можно
// только по токену — его отдаёт сам @BotFather по кнопке «API Token».
// Без этого список найденных был бы тупиком: видно, но сделать нельзя.
async function connectDiscoveredBots() {
  const sc = await botsMassScale();
  if (sc && typeof sc.connect_pending === 'number' && !sc.connect_pending) {
    toast('❗ Подключать нечего: все найденные боты уже подключены');
    return;
  }
  const pend = sc ? sc.connect_pending : 0;
  const cap = sc ? (sc.connect_cap || 0) : 0;
  const take = cap && pend ? Math.min(pend, cap) : pend;
  const ask = (pend
      ? `Подключить ${num(take)} из ${num(pend)} ${plural(pend, 'найденного бота', 'найденных ботов', 'найденных ботов')}?`
        + (pend > take ? `\nЗа один запуск подключается не больше ${num(cap)} — остальных подключите повторным запуском.` : '')
      : 'Подключить найденных ботов?')
    + '\nInfragram спросит их токены у @BotFather от лица аккаунтов-владельцев. Это займёт время: обращения разносятся, чтобы не ловить лимиты.';
  if (!await askConfirm(ask)) return;
  try {
    const r = await api('/api/miniapp/bots/connect_discovered', {method:'POST', body:'{}'});
    toast('🔌 Подключение запущено' + (r.op_id ? ' · операция #'+r.op_id : ''));
    if (r.op_id) pollOpResult(r.op_id, 'Подключение найденных ботов', loadBots);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,140)); }
}

// Enable the setting through the official Bot API; keep the owner-selected canary.
async function enableBotMesh() {
  const pick = await askChoice('Включить bot-to-bot у ботов', [
    {value:'canary', label:'🐤 Проверка на 2 ботах', sub:'Проверка через официальный Bot API без входа в аккаунт Telegram.'},
    {value:'10', label:'🔟 Ещё 10 ботов', sub:'Только те, у кого режим ещё выключен.'},
    {value:'all', label:'🕸 Все, у кого выключено', sub:'До 200 подключённых ботов за запуск; настройки применяются последовательно.'},
    {value:'redo', label:'🔁 Включить заново у всех', sub:'Включая уже отмеченных — если режим слетел после смены владельца.'},
  ]);
  if (!pick) return;
  const body = pick === 'canary' ? {limit: 2}
    : pick === '10' ? {limit: 10}
    : pick === 'all' ? {limit: 200}
    : {limit: 200, only_disabled: false};
  const what = pick === 'canary' ? 'на 2 ботах' : pick === '10' ? 'на 10 ботах' : 'на всех ботах';
  if (pick !== 'canary' && !await askConfirm('Включить bot-to-bot ' + what + '?\n\n'
      + 'Это разрешит выбранным ботам общаться с другими ботами. Запросы отправляются через официальный Bot API.')) return;
  try {
    const r = await api('/api/miniapp/bots/enable_b2b', {method:'POST', body: JSON.stringify(body)});
    const n = Math.min(Number(r.pending || 0), body.limit);
    toast('🕸 Включение запущено' + (n ? ': ' + n + ' ' + plural(n,'бот','бота','ботов') : '') + (r.op_id ? ' · #'+r.op_id : ''));
    if (r.op_id) pollOpResult(r.op_id, pick === 'canary' ? 'Включение bot-to-bot (проверка)' : 'Включение bot-to-bot', loadBots);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,140)); }
}

// Полноценный экран, а не всплывающее окно: из списка найденных надо уметь
// ДЕЙСТВОВАТЬ — подключить конкретного бота или открыть управление уже
// подключённым. Раньше это был текст без единого действия.
let _FB_ROWS = [], _FB_TOTAL = 0;
async function showDiscoveredBots(more) {
  if (!more) {
    push('s-foundbots');
    txt('foundBotsStats','<div class="spin-wrap"><div class="spin"></div></div>');
    txt('foundBotsList','');
    _FB_ROWS = []; _FB_TOTAL = 0;
  }
  try {
    const _off = more ? _FB_ROWS.length : 0;
    const d = await api('/api/miniapp/bots/discovered?limit=200&offset='+_off);
    const bots = _off ? _FB_ROWS.concat(listOf(d, 'bots')) : listOf(d, 'bots');
    _FB_ROWS = bots; _FB_TOTAL = totalOf(d, bots);
    const pending = (_FB_TOTAL||0) - (d.connected||0);
    txt('foundBotsStats', `
      <div class="kpi-card"><div class="kpi-val">${_FB_TOTAL||0}</div><div class="kpi-lbl">Найдено</div></div>
      <div class="kpi-card"><div class="kpi-val" style="${kpiTone(d.connected,'green')}">${d.connected||0}</div><div class="kpi-lbl">Подключено</div></div>
      <div class="kpi-card"><div class="kpi-val" style="color:${pending?'var(--orange,#f59e0b)':'var(--hint)'}">${pending}</div><div class="kpi-lbl">Осталось</div></div>`);
    if (!bots.length) {
      txt('foundBotsList', empty('🤖','Найденных ботов пока нет','Запустите скан флота — Infragram спросит @BotFather на каждом аккаунте',{label:'🔍 Найти на флоте',fn:'scanFleetBots()'}));
      return;
    }
    txt('foundBotsList', bots.map(b=>`
      <div class="row" style="border-left:3px solid ${b.connected?'var(--green)':'var(--orange,#f59e0b)'}">
        <div class="row-ico" style="background:var(--bg2)">${b.connected?'✅':'🤖'}</div>
        <div class="row-body">
          <div class="row-name">@${esc(b.username)}</div>
          <div class="row-val">${b.connected?'подключён — доступно управление':'не подключён'}${b.account?' · '+esc(b.account):''}</div>
        </div>
        <div class="row-right">
          ${b.connected
            ? `<button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="openBotByUsername('${escJs(b.username)}',this)">⚙️ Управление</button>`
            : `<button class="btn btn-p" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="connectOneBot('${escJs(b.username)}')">🔌 Подключить</button>`}
        </div>
      </div>`).join('') + moreBtn(bots.length, _FB_TOTAL, 'showDiscoveredBots(1)'));
  } catch(e) {
    txt('foundBotsList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('showDiscoveredBots')}));
    txt('foundBotsStats', '');
  }
}

// Подключить одного конкретного бота из найденных.
async function connectOneBot(uname) {
  try {
    const r = await api('/api/miniapp/bots/connect_discovered',
                        {method:'POST', body:JSON.stringify({usernames:[uname]})});
    toast('🔌 Подключаю @'+uname + (r.op_id ? ' · #'+r.op_id : ''));
    if (r.op_id) pollOpResult(r.op_id, 'Подключение @'+uname, showDiscoveredBots);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,140)); }
}

// Server-backed navigation must not depend on the first page or a cached alias.
let _botByNameSeq = 0;
async function openBotByUsername(uname, btn) {
  const scope=_botListSession();
  if(!scope)return;
  const seq=++_botByNameSeq, revision=STACK_REV;
  // Только кнопка, видимая сейчас в этом списке и в этом сеансе, может открыть бота.
  const active=()=>seq===_botByNameSeq&&revision===STACK_REV&&
    STACK.at(-1)==='s-foundbots'&&btn?.isConnected===true&&
    !!btn.closest('#s-foundbots.show #foundBotsList')&&scope===_botListSession();
  if(!active())return;
  const qs = new URLSearchParams({scope:'own_bots',q:uname,exact:'1'});
  try {
    const d = await api('/api/miniapp/find?'+qs,{editorScope:scope,editorActive:active});
    if(!active())return;
    const id = d.items?.[0]?.id;
    if(d.page?.total!==1 || !/^[1-9][0-9]*$/.test(id)) {
      toast(d.page?.total>1?'Псевдоним неоднозначен. Найдите бота по ID.':'Бот не найден среди своих подключений');
      return;
    }
    openBot(id);
  } catch(e) { if(active())toast(errRu(e,'Каталог недоступен')); }
}

function renderBots() {
  const scope = _botListSession();
  if (!scope) return;
  // Подсветка активного сохранённого вида идёт за фильтром и поиском.
  if (typeof _fxMarkViews === 'function') _fxMarkViews('bots');
  const wrap = document.getElementById('botList');
  if (!wrap) return;
  const revision = wrap.cardRevision = Symbol();
  // Пустой список ≠ «ботов нет»: боты могли быть созданы с аккаунтов флота, а
  // скан ресурсов их никогда не находил (бот — не канал). Даём найти их, а не
  // только вставлять токены руками по одному.
  // Инструменты списка (массовые действия, поиск, срезы) — только когда есть
  // что обрабатывать. Главный путь новичка — токен от @BotFather: скан флота
  // без подключённых аккаунтов ничего не найдёт, а раньше именно он стоял
  // единственной кнопкой пустого экрана.
  const _tools = document.getElementById('botTools');
  if (_tools) _tools.style.display = BOTS.length ? '' : 'none';
  if (!BOTS.length) { wrap.className=''; wrap.innerHTML = empty('🤖','Подключите первого бота','Подключите бота по токену @BotFather, создайте в «Фабрике ботов» или найдите среди своих аккаунтов.',{label:'🔑 Подключить по токену',fn:'openBotAddModal()'}) + '<div style="display:flex;gap:8px;justify-content:center;margin-top:10px"><button class="btn btn-s" style="font-size:var(--fs-md);padding:9px 14px" onclick="openBotFactory()">🏭 Фабрика ботов</button><button class="btn btn-s" style="font-size:var(--fs-md);padding:9px 14px" onclick="scanFleetBots()">🔍 Найти на флоте</button></div>'; renderBotLoadMore(0); return; }
  const _list = _botsFiltered();
  // Пустой результат поиска ≠ «ботов нет»: разные причины, разный выход.
  if (!_list.length) {
    wrap.className='';
    wrap.innerHTML = empty('🔍','Ничего не найдено',
      'Ни один бот не подходит под поиск и выбранный срез',
      {label:'✖️ Сбросить поиск и срез', fn:'resetBotFilters()'});
    renderBotLoadMore(0);
    return;
  }
  bindCatalogResourceActions(wrap, 'bot', () => BOTS);
  import('/miniapp/bot_cards.js').then(m => {
    if (_botListSession() !== scope || wrap.cardRevision !== revision) return;
    m.renderCompactBotCards(wrap, _list, {
      gradients: BOT_GRADS, selected: BOT_SEL, checked: BOT_CHECK,
      dead: BOT_STATUS_DEAD, unknown: BOT_STATUS_UNKNOWN, selecting: BOT_SEL_MODE,
      resourceId: b => catalogResourceId(b, 'bot'), menuButton: resourceMenuButton,
      escape: esc, format: num, choose: toggleBotSel, open: id => openBot(id), api, getSession: () => TK,
    });
  }).catch(() => {
    if (_botListSession() === scope && wrap.cardRevision === revision)
      wrap.innerHTML = empty('⚠️', 'Не удалось показать ботов', 'Попробуйте ещё раз', {label:'Повторить',fn:'renderBots()'});
  });
  renderBotLoadMore(_list.length);
  // Список перерисован — «Загрузить ещё» мог появиться или исчезнуть, а
  // значит изменилась и высота содержимого под полосой выделения.
  if (BOT_SEL_MODE && typeof syncSelBarGap === 'function') syncSelBarGap('botSelBar');
}

function toggleBotSelMode() {
  BOT_SEL_MODE = !BOT_SEL_MODE;
  BOT_SEL.clear();
  const btn = document.getElementById('botSelToggle');
  if (btn) btn.textContent = BOT_SEL_MODE ? '✖️ Отмена' : '☑️ Выбрать';
  document.getElementById('botSelBar').style.display = BOT_SEL_MODE ? '' : 'none';
  renderBots();
  updateBotSelBar();   // он же пересчитывает запас под полосу — уже по готовому виду
  syncSelBarGap('botSelBar');
}

function toggleBotSel(id, ev) {
  if (!fleetRangePick('bots', _botsFiltered().map(b=>b.bot_id), BOT_SEL, id, ev)) {
    if (BOT_SEL.has(id)) BOT_SEL.delete(id); else BOT_SEL.add(id);
  }
  renderBots();
  updateBotSelBar();
}

// «Все» — это все, кто сейчас в списке после поиска и среза. Раньше сюда
// попадали все ЗАГРУЖЕННЫЕ боты, тогда как в шапке стояло полное число: при 700
// ботах и срезе в 500 рассылка молча уходила по неполному списку.
function botSelAll() {
  const list = _botsFiltered();
  list.forEach(b=>BOT_SEL.add(b.bot_id));
  renderBots(); updateBotSelBar();
  if (BOTS.length < BOT_TOTAL) {
    toast(`Выбрано ${list.length} · загружено ${BOTS.length} из ${BOT_TOTAL}`);
  }
}

function botSelClear() { BOT_SEL.clear(); renderBots(); updateBotSelBar(); }

function updateBotSelBar() {
  const el = document.getElementById('botSelCount');
  if (el) el.textContent = 'Выбрано: '+BOT_SEL.size;
  // Запас под полосу пересчитывается ПОСЛЕ того, как полоса и список приняли
  // свой окончательный вид: «Выбрать» → «Все» перерисовывает список и меняет
  // подпись полосы, а запас был снят один раз, до этого. Обход экранов нашёл
  // «Загрузить ещё · показано 25» под кнопками полосы именно в этом порядке.
  if (typeof syncSelBarGap === 'function') syncSelBarGap('botSelBar');
}

// ── Проверка живости и удаление из списка ─────────────────────────────────
// «Мёртвый» означает отозванный токен. Статусы совпадают с services/bot_api.py.
const BOT_STATUS_ALIVE = 'alive', BOT_STATUS_DEAD = 'dead', BOT_STATUS_UNKNOWN = 'unknown';

async function checkAllBots() {
  const btn = document.getElementById('botCheckBtn');
  if (btn) { btn.disabled = true; btn.textContent = 'Проверяю…'; }
  try {
    const r = await api('/api/miniapp/bots/check_all', {method:'POST', body:'{}'});
    BOT_CHECK = {};
    (r.bots||[]).forEach(b => { BOT_CHECK[b.bot_id] = b.status; });
    renderBots();
    toast(`🩺 Жив: ${r.alive||0} · отозван токен: ${r.dead||0} · не ответил: ${r.unknown||0}`);
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось проверить')); }
  finally { if (btn) { btn.disabled = false; btn.textContent = '🩺 Проверить все'; } }
}

function _botConfirmInCatalogue(eligible, onRetire) {
  const scope=_botListSession(), generation=_botListGen;
  const view=document.getElementById('s-bots');
  if(!scope||!view?.classList.contains('show')||!eligible()||
     _botCataloguePrompt?.scope===scope)return null;
  if(_botCatalogueWrites.has(scope)){
    toast('Дождитесь результата предыдущего действия с ботами.');
    return null;
  }
  // A native confirmation may survive navigation, including leave-and-return
  // in the same task. Remember a hidden state rather than the current tab alone.
  const release=()=>{
    observer.disconnect();
    if(_botCataloguePrompt===prompt){
      _botCataloguePrompt=null;
      onRetire?.();
    }
  };
  const sentAway=records=>{
    if(!view.classList.contains('show')||
       records.some(record=>!/(^|\s)show(\s|$)/.test(record.oldValue||'')))release();
  };
  const observer=new MutationObserver(sentAway);
  const active=()=>{
    sentAway(observer.takeRecords());
    return _botCataloguePrompt===prompt&&_botListSession()===scope&&
      view.isConnected&&CUR==='bots'&&!STACK.length&&generation===_botListGen&&eligible();
  };
  const send=async(path,body)=>{
    // Retire the UI separately: only transport settlement releases the write
    // latch. Returning to the same session does not make its request disappear.
    _botCatalogueWrites.add(scope);
    try { return await _apiRaw(path,{method:'POST',body,editorScope:scope,editorActive:active}); }
    finally { _botCatalogueWrites.delete(scope); }
  };
  const prompt={scope,active,release,send};
  observer.observe(view,{attributes:true,attributeFilter:['class'],attributeOldValue:true});
  _botCataloguePrompt=prompt;
  return prompt;
}

async function bulkDeleteBots() {
  if(!_botListSession()||!BOT_SEL_MODE)return;
  const ids=[...BOT_SEL], list=document.getElementById('botList'), revision=list?.cardRevision;
  if(!ids.length){toast('❗ Выберите хотя бы одного бота');return;}
  const prompt=_botConfirmInCatalogue(()=>list?.cardRevision===revision&&BOT_SEL_MODE&&
    BOT_SEL.size===ids.length&&ids.every(id=>BOT_SEL.has(id)));
  if(!prompt)return;
  const {active,release,send}=prompt;
  try {
    if(!active()||!await askConfirm(`Убрать из Infragram ${ids.length} ${plural(ids.length,'бота','ботов','ботов')}?\n\nПодписчики и история сохранятся. Чтобы вернуть бота, добавьте его действующий токен.`)||!active())return;
    // Each confirmed action has its own latch; never reuse a result from
    // another proved session that happened to submit an identical body.
    const r=await send('/api/miniapp/bots/bulk_delete',JSON.stringify({bot_ids:ids}));
    if(!active())return;
    toast(`🗑 Удалено: ${r.deleted||0} из ${r.requested||ids.length}`);
    toggleBotSelMode();
    await loadBots();
  } catch(e) { if(active())toast('⚠️ '+errRu(e,'Не удалось удалить')); }
  finally { release(); }
}

async function cleanupDeadBots() {
  // Масштаб называется ДО запуска, и «проверять нечего» — это отказ, а не
  // операция, которая ничего не сделает.
  const sc = await botsMassScale();
  // Отказ по снимку — только когда сервер ВПРАВДУ назвал ноль. Ответ без
  // поля (старый сервер, урезанный ответ) значит «не знаю», и молча
  // запирать действие по незнанию нельзя.
  if (sc && typeof sc.cleanup_checked === 'number' && !sc.cleanup_checked) {
    toast(sc.cleanup_paused
      ? `❗ Проверять нечего: все ${num(sc.cleanup_paused)} ${plural(sc.cleanup_paused, 'бот', 'бота', 'ботов')} на паузе проверки`
      : '❗ Проверять нечего: подключённых ботов нет');
    return;
  }
  const btn=document.getElementById('botCleanupBtn'), label=btn?.textContent;
  let busy=false;
  const prompt=_botConfirmInCatalogue(()=>btn?.isConnected,()=>{
    if(busy){
      btn.disabled=false; btn.textContent=label; busy=false;
    }
  });
  if(!prompt)return;
  const {active,release,send}=prompt;
  try {
    // «Проверить ботов» без числа не отличает трёх от двухсот, а ботов на
    // паузе проверки эта операция не трогает вовсе — об этом надо сказать
    // прямо, иначе их отсутствие в итоге читается как сбой.
    const n = sc ? sc.cleanup_checked : 0;
    const paused = sc ? (sc.cleanup_paused || 0) : 0;
    const ask = (n
        ? `Проверить ${num(n)} ${plural(n, 'бота', 'ботов', 'ботов')} и убрать из Infragram тех, у кого отозван токен?`
        : 'Проверить ботов и убрать из Infragram тех, у кого отозван токен?')
      + (paused ? `\n\n⏸ На паузе проверки: ${num(paused)} — их проверка не трогает.` : '')
      + '\n\nПодписчики и история сохранятся.';
    if(!active()||!await askConfirm(ask)||!active())return;
    btn.disabled=true; btn.textContent='Проверяю…'; busy=true;
    const r=await send('/api/miniapp/bots/cleanup_dead','{}');
    if(!active())return;
    toast(`🧹 Проверено: ${r.checked||0} · удалено мёртвых: ${r.deleted||0} · не ответили: ${r.unknown||0}` + (r.changed_since_check ? ` · изменились за время проверки: ${r.changed_since_check}` : ''));
    BOT_CHECK = {};
    await loadBots();
  } catch(e) { if(active())toast('⚠️ '+errRu(e,'Не удалось очистить')); }
  finally { release(); }
}

let botBroadcastTargets = [];
function openBotBroadcast() {
  botBroadcastTargets = [...BOT_SEL];
  if (!botBroadcastTargets.length) { toast('❗ Выберите хотя бы одного бота'); return; }
  document.getElementById('bbText').value='';
  { const _b=document.getElementById('bbButtons'); if(_b) _b.value=''; }
  document.getElementById('bbErr').textContent='';
  document.getElementById('bbHint').textContent = `Сообщение получат подписчики ${BOT_SEL.size} ${plural(BOT_SEL.size,'выбранному боту','выбранным ботам','выбранным ботам')}.`;
  showModal('mo-bot-broadcast');
}

async function submitBotBroadcast() {
  const errEl=document.getElementById('bbErr'); errEl.textContent='';
  const text=document.getElementById('bbText').value.trim();
  if(!text){ errEl.textContent='Введите текст рассылки'; return; }
  const buttons = parseInlineButtons(document.getElementById('bbButtons')?.value||'');
  const ids = botBroadcastTargets;
  if (!ids.length) { errEl.textContent='Выберите ботов заново'; return; }
  const preview = `Отправить рассылку по ${ids.length} ${plural(ids.length,'боту','ботам','ботам')}?\n\n«${text.slice(0,160)}${text.length>160?'…':''}»`
    + (buttons.length?`\n\n🔘 Кнопок: ${buttons.length}`:'');
  if (!await askConfirm(preview)) return;
  const btn=document.getElementById('bbBtn'); btn.disabled=true; btn.textContent='Запускаю…';
  try {
    const _p={text, bot_ids:ids}; if(buttons.length) _p.buttons=buttons;
    const r=await api('/api/miniapp/network_broadcast',{method:'POST',body:JSON.stringify(_p)});
    toast(`📢 Рассылка запущена: ${r.broadcasts_created??ids.length} ботов, ${r.total_recipients||0} получателей`);
    closeModal('mo-bot-broadcast'); toggleBotSelMode();
  } catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='📢 Отправить'; }
}

// ── Массовое изменение профиля (имя/описание/приветствие) ──────────────────
let botProfileForm;
function openBotProfileEdit() {
  const ids=[...BOT_SEL];
  if (!ids.length) { toast('❗ Выберите хотя бы одного бота'); return; }
  botProfileForm={ids, editorScope:_editorAuth()};
  const btn=document.getElementById('bpBtn');
  btn.disabled=false; btn.textContent='Применить к выбранным';
  ['bpName','bpDesc','bpShort','bpGreet'].forEach(id=>{ const e=document.getElementById(id); if(e) e.value=''; });
  document.getElementById('bpErr').textContent='';
  document.getElementById('bpHint').textContent = `Изменения применятся к ${BOT_SEL.size} ${plural(BOT_SEL.size,'выбранному боту','выбранным ботам','выбранным ботам')}.`;
  showModal('mo-bot-profile');
}

async function submitBotProfileEdit() {
  const errEl=document.getElementById('bpErr'); errEl.textContent='';
  const name=document.getElementById('bpName').value.trim();
  const description=document.getElementById('bpDesc').value.trim();
  const short_description=document.getElementById('bpShort').value.trim();
  const greeting=document.getElementById('bpGreet').value.trim();
  if(!name && !description && !short_description && !greeting){
    errEl.textContent='Заполните хотя бы одно поле'; return;
  }
  const form=botProfileForm, editorScope=form?.editorScope;
  const active=()=>form && form===botProfileForm && editorScope===_editorAuth()
    && document.getElementById('mo-bot-profile').classList.contains('show');
  if (!active()) { errEl.textContent='Откройте редактор заново'; return; }
  const _p={bot_ids:form.ids};
  if(name) _p.name=name;
  if(description) _p.description=description;
  if(short_description) _p.short_description=short_description;
  if(greeting) _p.greeting=greeting;
  const btn=document.getElementById('bpBtn');
  const start=(endpoint)=>api(endpoint,{method:'POST',body:JSON.stringify(_p),editorScope,editorActive:active});
  let stage='Не удалось получить предпросмотр';
  btn.disabled=true; btn.textContent='Готовлю предпросмотр…';
  try {
    const pv=await start('/api/miniapp/bots/profile_preview');
    if (!active()) return;
    const _fl=(s,m)=>{ s=String(s==null?'':s).replace(/\n/g,' '); return s.length>m?s.slice(0,m)+'…':(s||'—'); };
    const _lab={name:'имя',description:'описание',short_description:'короткое описание',greeting:'приветствие'};
    const _keys=Object.keys(pv.after||{});
    let txt=`Изменить у ${pv.total} ${plural(pv.total,'бота','ботов','ботов')}.\n\nСтанет:\n`;
    _keys.forEach(k=>{ txt+=`• ${_lab[k]}: «${_fl(pv.after[k],60)}»\n`; });
    if(pv.targets && pv.targets.length){
      txt+=`\nПримеры (было → станет):\n`;
      pv.targets.forEach(t=>{
        const ch=_keys.map(k=>`${_lab[k]}: «${_fl((t.before||{})[k],28)}» → «${_fl(pv.after[k],28)}»`).join('; ');
        txt+=`• ${_fl(t.title,22)}: ${ch}\n`;
      });
      if(pv.total>pv.shown) txt+=`…и ещё ${pv.total-pv.shown} ${plural(pv.total-pv.shown,'бот','бота','ботов')} (изменятся так же).\n`;
    }
    txt+=`\nПрименить? Это можно будет откатить («↩️ Откатить профиль» в итоге операции).`;
    if (!await askConfirm(txt) || !active()) return;
    stage='Не удалось изменить профиль';
    btn.textContent='Запускаю…';
    const r=await start('/api/miniapp/bots/bulk_profile');
    if (!active()) return;
    toast(`✏️ Изменение профиля запущено: ${r.count||pv.total} ${plural(r.count||pv.total,'бот','бота','ботов')}`);
    closeModal('mo-bot-profile'); toggleBotSelMode();
  } catch(e){ if (active()) errEl.textContent=errRu(e,stage); }
  finally { if (active()) { btn.disabled=false; btn.textContent='Применить к выбранным'; } }
}

// Откат массового изменения профиля — «вернуть как было». Вызывается кнопкой
// «↩️ Откатить профиль» в быстрых действиях по итогу операции (op_id применения).
async function rollbackBulkProfile(opId) {
  // Число откатываемых ботов приходило ТОЛЬКО в тосте после запуска. Откат
  // профиля виден подписчикам каждого бота, поэтому объём называется до него.
  let _n = null;
  try { _n = (await api('/api/miniapp/bots/bulk_profile_rollback/preview?op_id=' + Number(opId))).count; }
  catch (e) { _n = null; }
  if (_n === 0) { toast('❗ Откатывать нечего: снимок не найден или уже откачен'); return; }
  if(!await askConfirm(_n
      ? `Вернуть прежние имя, описание и приветствие ${num(_n)} ${plural(_n,'боту','ботам','ботам')}?\n\nИзменения увидят их подписчики.`
      : 'Вернуть прежние имя/описание/приветствие у изменённых ботов?')) return;
  try {
    const r=await api('/api/miniapp/bots/bulk_profile_rollback',{method:'POST',body:JSON.stringify({op_id:opId})});
    toast(`↩️ Откат запущен: ${r.count||''} ${plural(r.count||0,'бот','бота','ботов')}`);
  } catch(e){ toast('⚠️ '+errRu(e,'Не удалось откатить')); }
}

async function submitQuickBot() {
  const token=document.getElementById('quickBotToken').value.trim();
  const errEl=document.getElementById('quickBotErr'); errEl.textContent='';
  if(!token){ errEl.textContent='Введите токен бота'; return; }
  try {
    const r=await api('/api/miniapp/bot/add',{method:'POST',body:JSON.stringify({token})});
    // Вставленный токен уже существующего бота — это замена отозванного.
    // Говорим об этом прямо и подчёркиваем, что аудитория цела: раньше в этом
    // месте отвечали «уже добавлен», токен не менялся, и бот молчал дальше.
    toast(!r.already_exists ? `✅ Бот @${r.username} добавлен!`
          : (r.token_replaced ? `🔑 Токен @${r.username} заменён — подписчики и воронки сохранены`
                              : `✅ Бот @${r.username} уже добавлен`));
    document.getElementById('quickBotToken').value='';
    loadBots();
  } catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
}

// Починка молчащего бота: ведём туда, где вставляется токен. Отдельной формы
// не заводим — «добавить бота» теперь и есть замена токена, и раздваивать
// путь значило бы держать две двери в одну комнату.
function openBotTokenFix(){
  back();
  const inp=document.getElementById('quickBotToken');
  if(inp){ inp.focus(); inp.scrollIntoView({behavior:'smooth', block:'center'}); }
  toast('🔑 Получите новый токен у @BotFather и вставьте его сюда');
}

// ── Bot Add Modal ──────────────────────────────────────
function openBotAddModal() {
  document.getElementById('botAddToken').value = '';
  document.getElementById('botAddErr').textContent = '';
  showModal('mo-bot-add');
}

async function submitBotAdd() {
  const token = document.getElementById('botAddToken').value.trim();
  const errEl = document.getElementById('botAddErr');
  const btn = document.getElementById('botAddBtn');
  errEl.textContent = '';
  if (!token) { errEl.textContent = 'Введите токен'; return; }
  btn.disabled = true; btn.textContent = 'Проверяем...';
  try {
    const r = await api('/api/miniapp/bot/add', {method:'POST', body:JSON.stringify({token})});
    const name = r.username ? '@'+r.username : r.first_name || '';
    toast(r.already_exists ? '✅ Бот '+name+' уже в вашем аккаунте' : '✅ Бот '+name+' добавлен!');
    closeModal('mo-bot-add');
    loadBots();
  } catch(e) { errEl.textContent = errRu(e); }
  finally { btn.disabled = false; btn.textContent = '➕ Добавить бота'; }
}
