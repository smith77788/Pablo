// 🔎 «Найдено у вас»: поиск по своим объектам из строки поиска каталога.
//
// Строка поиска «Ещё» искала только функции. Человек, вводящий имя клиента
// или @бота, получал «ничего не найдено», хотя объект у него есть. Теперь
// под строкой — совпадения среди своих контактов, ботов, аккаунтов, каналов,
// ИИ-менеджеров и операций (services/mini_app_find.py), каждая строка
// открывает объект. Функции по-прежнему фильтруются ниже (filterMore).
let _fmTimer = null;
let _fmSeq = 0;
let _fmOwnerWatch = null, _fmVisibleSession;
function _fmSession() { return typeof TK === 'undefined' ? undefined : TK; }
function _fmClear(box) {
  clearTimeout(_fmOwnerWatch);
  _fmOwnerWatch = null;
  _fmVisibleSession = undefined;
  box._groups = [];
  box._q = '';
  box.innerHTML = '';
  box.style.display = 'none';
}
function _fmWatchOwner(box, seq, session) {
  if (session === undefined) return;
  clearTimeout(_fmOwnerWatch);
  _fmOwnerWatch = setTimeout(() => {
    if (seq !== _fmSeq) return;
    if (_fmSession() !== session) { _fmClear(box); return; }
    _fmWatchOwner(box, seq, session);
  }, 250);
}
function _fmCurrent(box, seq, session) {
  if (seq !== _fmSeq || box !== document.getElementById('moreFindMine')) return false;
  if (_fmSession() !== session) { _fmClear(box); return false; }
  return true;
}
function _fmReady(box) {
  if (!box || !box._groups?.length) return false;
  if (_fmVisibleSession !== _fmSession()) { _fmClear(box); return false; }
  return true;
}

// Каждая группа знает, чем открыть свой объект. Нет функции — строка не
// кликается (см. _fmOpen), а не молчит при нажатии.
const _FM_OPEN = {
  contacts:   id => openContactDetail(id),
  crm:        id => (id === 'today' ? openAutopilot() : openCrmClient(id)),
  deals:      id => _fmOpenDeal(Number(id)),
  bots:       id => openBot(id),
  accounts:   id => openAccount(Number(id)),
  channels:   id => openChannel(id),
  personas:   id => openPersonaEditor(Number(id)),
  operations: id => openOpDetail(Number(id)),
  mp:         id => mpOpenLink(id),
};
const _FM_MORE = {
  contacts: 'openContacts()', deals: 'openDeals()', bots: "goTab('bots')", accounts: "goTab('accounts')",
  channels: 'openChannels()', personas: 'openSalesManager()', operations: 'openMassOps()',
  mp: 'openMpMarket()',
};
// «Ещё N — открыть раздел» открывал раздел без запроса: из 40 найденных
// контактов владелец видел все 3000 и набирал то же слово второй раз. Где у
// раздела есть своё поле поиска, переносим запрос туда — через его же
// обработчик, чтобы список перечитался тем же путём, что при наборе руками.
function _fmFill(inputId, handler, q) {
  const el = document.getElementById(inputId);
  if (el) el.value = q;
  if (typeof handler === 'function') handler(q);
}
const _FM_MORE_Q = {
  contacts: q => { const el = document.getElementById('contactSearch'); if (el) el.value = q; openContacts(); },
  bots:     q => { goTab('bots'); _fmFill('botSearch', typeof onBotSearch === 'function' && onBotSearch, q); },
  accounts: q => { goTab('accounts'); _fmFill('accSearch', typeof onAccSearch === 'function' && onAccSearch, q); },
  channels: q => { openChannels(); _fmFill('chSearch', typeof onChSearch === 'function' && onChSearch, q); },
  // У доски сделок своя строка поиска (#dkQ → dkSetQuery, по имени, компании,
  // нику и названию сделки). openDeals строит экран синхронно до своего await,
  // поэтому поле уже есть; запрос доезжает до перерисованной доски.
  deals:    q => { openDeals(); _fmFill('dkQ', typeof dkSetQuery === 'function' && dkSetQuery, q); },
};
function fmOpenMore(key) {
  const box = document.getElementById('moreFindMine');
  if (!_fmReady(box) || !Object.hasOwn(_FM_MORE, key) || !box._groups.some(g=>g.key===key)) return;
  const withQ = Object.hasOwn(_FM_MORE_Q, key) ? _FM_MORE_Q[key] : null;
  try {
    const open = withQ ? withQ(box._q) :
      key === 'personas' ? openSalesManager() : key === 'operations' ? openMassOps() : null;
    return Promise.resolve(open).catch(() => toast('⚠️ Не получилось открыть раздел'));
  } catch (_) { toast('⚠️ Не получилось открыть раздел'); }
}
// Сделка открывается на доске своей карточкой. Доска показывает первые
// карточки колонки; если найденная сделка дальше, говорим это прямо, а не
// открываем молча доску без неё.
async function _fmOpenDeal(id) {
  await openDeals();
  if (typeof _dkFindDeal === 'function' && _dkFindDeal(id)) { dkOpenDeal(id); return; }
  toast('Сделка на доске ниже первых карточек — нажмите «Ещё» в её колонке');
}
// Кнопка объекта из /find в боте открывает мини-апп с #obj:<группа>.<id> —
// тот же переход, что строка «Найдено у вас» здесь.
function openFoundObject(ref) {
  const text = String(ref || '');
  const dot = text.indexOf('.');
  const key = dot > 0 ? text.slice(0, dot) : '';
  const id = dot > 0 ? text.slice(dot + 1) : '';
  const f = Object.hasOwn(_FM_OPEN, key) ? _FM_OPEN[key] : null;
  if (!f || !id) { toast('⚠️ Ссылка на объект повреждена'); return; }
  try { return Promise.resolve(f(id)).catch(() => toast('⚠️ Не получилось открыть')); }
  catch (_) { toast('⚠️ Не получилось открыть'); }
}
function _fmQuery(value) {
  return Array.from(String(value || '').trim().replace(/\s+/gu, ' ')).slice(0,64).join('');
}
function _fmMessage(box, value) {
  box.style.display = 'block';
  box.innerHTML = '<div class="hint" role="status" style="padding:8px 2px;font-size:var(--fs-sm)">' + esc(value) + '</div>';
}
function findMine(q) {
  const seq = ++_fmSeq, session = _fmSession();
  clearTimeout(_fmTimer);
  const box = document.getElementById('moreFindMine');
  if (!box) return;
  _fmClear(box); // Старая карточка не остаётся кликабельной во время задержки.
  q = _fmQuery(q);
  if (Array.from(q).length < 2) return;
  _fmMessage(box, 'Ищу у вас…');
  _fmTimer = setTimeout(() => _fmRun(q,seq,session), 250);
}
async function _fmRun(q, seq = ++_fmSeq, session = _fmSession()) {
  const box = document.getElementById('moreFindMine');
  if (!box || !_fmCurrent(box,seq,session)) return;
  _fmClear(box);
  _fmMessage(box, 'Ищу у вас…');
  let d;
  try { d = await api('/api/miniapp/find?q=' + encodeURIComponent(q)); }
  catch (_) {
    if (_fmCurrent(box,seq,session))
      _fmMessage(box,'⚠️ Поиск по своим ресурсам недоступен. Попробуйте ещё раз.');
    return;
  }
  if (!_fmCurrent(box,seq,session)) return;
  const invalid = !Array.isArray(d?.groups)||d.query!==q||
    !Number.isSafeInteger(d.total)||d.total<0||
    d.groups.some(g=>!g||!Object.hasOwn(_FM_OPEN,g.key)||!Array.isArray(g.items)||!g.items.length||
      !Number.isSafeInteger(g.total)||g.total<g.items.length||g.has_more!==(g.total>g.items.length)||
      g.items.some(it=>!it||typeof it.title!=='string'||!['string','number'].includes(typeof it.id)||
        (it.sub!=null&&typeof it.sub!=='string')));
  if (invalid || d.groups.reduce((sum,g)=>sum+g.total,0)!==d.total) {
    _fmMessage(box,'⚠️ Не удалось подтвердить результат поиска. Попробуйте ещё раз.');
    return;
  }
  const groups = d.groups;
  if (!groups.length) {
    // Текущий API не сообщает, какие разделы мог пропустить при сбое.
    _fmMessage(box,'В ответе нет совпадений по «'+q+'».');
    return;
  }
  box.innerHTML = '<div class="sec" style="margin-top:8px">Найдено у вас · ' + num(d.total || 0) + '</div>' +
    groups.map(g => {
      const rows = (g.items || []).map((it, i) =>
        '<div class="row tap" role="button" tabindex="0" style="min-height:44px" onclick="_fmOpen(\'' + esc(g.key) + '\',' + i + ')">' +
          '<div class="row-body"><div class="row-name">' + esc(it.title) + '</div>' +
          (it.sub ? '<div class="row-val">' + esc(it.sub) + '</div>' : '') + '</div></div>').join('');
      const more = g.has_more && _FM_MORE[g.key]
        ? '<button class="btn btn-s" style="margin:4px 0 8px;font-size:var(--fs-sm);padding:6px 12px" onclick="' +
          ('fmOpenMore(\'' + esc(g.key) + '\')') + '">Ещё ' +
          num(g.total - g.items.length) + (_FM_MORE_Q[g.key] ? ' — открыть с поиском «' + esc(q) + '»' : ' — открыть раздел') + '</button>' : '';
      return '<div style="font-size:var(--fs-sm);color:var(--hint);margin:8px 2px 2px">' + esc(g.label) + ' · ' + num(g.total) + '</div>' +
        '<div class="card" style="padding:0 12px">' + rows + '</div>' + more;
    }).join('');
  box._groups = groups;
  box._q = q;
  _fmVisibleSession = session;
  _fmWatchOwner(box,seq,session);
}
function _fmOpen(key, i) {
  const box = document.getElementById('moreFindMine');
  if (!_fmReady(box)) return;
  const row = box._groups.find(g => g.key === key)?.items[i];
  const f = Object.hasOwn(_FM_OPEN,key) ? _FM_OPEN[key] : null;
  if (!row || typeof f !== 'function') { toast('⚠️ Этот объект отсюда не открывается'); return; }
  try { return Promise.resolve(f(row.id)).catch(() => toast('⚠️ Не получилось открыть')); }
  catch (_) { toast('⚠️ Не получилось открыть'); }
}
