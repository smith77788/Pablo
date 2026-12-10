// ── «Уведомления»: история событий внутри приложения ───────────────────────
// Уведомления продукта жили ТОЛЬКО сообщениями в личке бота. Владелец, который
// был не в сети или промотал чат, не мог посмотреть, что произошло: ни истории,
// ни счётчика непрочитанного в приложении не было. Здесь лента всего, что
// прошло настройки уведомлений (одна дверь записи — db.notify_if_enabled), с
// отбором по типу события, отметкой прочитанного и значком на главном экране.
//
// Сервер: /api/miniapp/notifications (services/mini_app_notifications.py).
// Текст приходит уже БЕЗ HTML-разметки Telegram: снимает её сервер.
'use strict';

let NF_ROWS = [], NF_HAS_MORE = false, NF_CURSOR, NF_KINDS = [], NF_EPOCH = 0,
    NF_PREF = '', NF_UNREAD_ONLY = false, NF_LOADING = false, NF_RENDER = 0, NF_APPEND;
const NF_READING = new Set();
let NF_SCOPE = null;

function _nfOwnsScope(scope) {
  return NF_SCOPE === scope && scope?.auth === _editorAuth();
}
function _nfVisible(scope) {
  return _nfOwnsScope(scope) && document.getElementById('s-notifications')?.classList.contains('show');
}
function _nfResetScope(auth, hideBadge) {
  NF_SCOPE = auth && {auth};
  ++NF_EPOCH;
  NF_ROWS = []; NF_KINDS = [];
  NF_HAS_MORE = NF_UNREAD_ONLY = NF_LOADING = false;
  NF_CURSOR = NF_APPEND = null;
  NF_PREF = '';
  NF_READING.clear();
  for (const id of ['nfList','nfMore','nfChips']) txt(id,'');
  const all=document.getElementById('nfReadAll');
  if (all) all.style.display='none';
  if (hideBadge) setNotifBadge(0);
}
function nfViewChanged(reopen) {
  const auth=_editorAuth(), same=NF_SCOPE?.auth===auth;
  if (reopen && same) {
    return NF_SCOPE.dirty && loadNotificationsFeed();
  }
  _nfResetScope(reopen?auth:null,!same&&!!NF_SCOPE);
  if (reopen) txt('nfList',errHtml('Сеанс изменился. Обновите ленту.','loadNotificationsFeed()'));
}

function _nfQuery(append) {
  const p = new URLSearchParams({limit:30});
  if (append && NF_CURSOR) p.set('before', NF_CURSOR);
  else if (append) p.set('offset', NF_ROWS.length);
  if (NF_PREF) p.set('pref', NF_PREF);
  if (NF_UNREAD_ONLY) p.set('unread', '1');
  return '/api/miniapp/notifications?' + p.toString();
}

function openNotificationsFeed() {
  push('s-notifications');
  loadNotificationsFeed();
}

async function loadNotificationsFeed(append = false, keep = true) {
  const auth = _editorAuth();
  if (NF_SCOPE?.auth !== auth) {
    _nfResetScope(auth,NF_SCOPE !== null);
    if (append) return;
  }
  const scope=NF_SCOPE;
  if (!_nfVisible(scope) || append && (NF_LOADING || NF_READING.size || !NF_HAS_MORE)) return;
  if (!append) scope.dirty = false;
  const expansion = keep ? _nfExpanded() : new Set();
  const epoch = ++NF_EPOCH, current=()=>epoch===NF_EPOCH&&_nfOwnsScope(scope);
  NF_LOADING = true;
  if (!append) {
    NF_ROWS = [];
    NF_CURSOR = null;
    NF_HAS_MORE = false;
    txt('nfMore', '');
    txt('nfList', '<p role="status">Загружаем…</p>');
  }
  let request;
  try {
    request = api(_nfQuery(append),{editorScope:scope.auth,editorActive:()=>_nfOwnsScope(scope)});
    if (append) NF_APPEND = request;
    const d = await request;
    if (!current()) return;
    const known = new Set(NF_ROWS.map(x => x.id));
    for (const row of d.items || []) {
      const id = row.id_text || (typeof row.id === 'string' || Number.isSafeInteger(row.id) ? String(row.id) : '');
      if (id && !known.has(id)) { NF_ROWS.push({...row,id}); known.add(id); }
    }
    NF_KINDS = d.kinds || [];
    NF_HAS_MORE = !!d.page?.has_more;
    NF_CURSOR = d.page?.next_cursor;
    await _nfRender(d.unread || 0, expansion);
    // Lazy module loading is another await: a newer list may already own the
    // screen and the badge when this render finishes.
    if (current()) setNotifBadge(d.unread || 0);
  } catch (e) {
    if (!current()) return;
    const info=errRu(e);
    if (append) toast('⚠️ '+info);
    else txt('nfList',errHtml(info,'loadNotificationsFeed()'));
  } finally {
    if (NF_APPEND === request) NF_APPEND = null;
    if (epoch === NF_EPOCH) NF_LOADING = false;
  }
}

function nfSetKind(pref) {
  NF_PREF = NF_KINDS.some(k => k.key === pref) ? pref : '';
  loadNotificationsFeed(false, false);
}
function nfToggleUnread() {
  NF_UNREAD_ONLY = !NF_UNREAD_ONLY;
  loadNotificationsFeed(false, false);
}

// Отметить прочитанным: всё или одну строку. Экран перерисовывается по ответу
// сервера, а не «оптимистично»: счётчик непрочитанного живёт в базе, и
// нарисованный у себя ноль при неудачной записи был бы неправдой.
function nfReadAll() { return nfRead(null); }

async function nfRead(id) {
  const scope=NF_SCOPE, all=id===null, owns=()=>_nfOwnsScope(scope);
  if (!_nfVisible(scope) || !all && (NF_READING.has(id) || !NF_ROWS.some(row=>row.id===id&&row.unread))) return;
  if (!all) NF_READING.add(id);
  try {
    if (!all && NF_APPEND) await NF_APPEND.catch(()=>{});
    // Opening the target can cover this feed before the append settles.
    if (!owns()) return;
    const r=await api('/api/miniapp/notifications/read',{
      method:'POST',body:JSON.stringify(all?{all:true}:{ids:[id]}),editorScope:scope.auth,editorActive:owns
    });
    if (!owns()) return;
    const unread=r.unread||0;
    setNotifBadge(unread);
    if (typeof refreshTabBadges==='function') refreshTabBadges(true);
    if (all) toast('✅ Всё прочитано');
    else if (NF_UNREAD_ONLY) NF_ROWS=NF_ROWS.filter(row=>row.id!==id);
    else {
      const row=NF_ROWS.find(item=>item.id===id);
      if (row) row.unread=false;
    }
    if (all || NF_LOADING || NF_UNREAD_ONLY && !NF_ROWS.length && NF_HAS_MORE) {
      if (_nfVisible(scope)) loadNotificationsFeed();
      else { scope.dirty=true; ++NF_EPOCH; }
    } else _nfRender(unread);
  } catch(e) { if (owns()) toast('⚠️ '+errRu(e,'Не получилось')); }
  finally { if (NF_SCOPE===scope) NF_READING.delete(id); }
}

async function _nfRender(unread, expansion = _nfExpanded()) {
  const render = ++NF_RENDER, epoch = NF_EPOCH, scope = NF_SCOPE;
  const current = () => render === NF_RENDER && epoch === NF_EPOCH && _nfOwnsScope(scope);
  try {
    const {renderQueueNotifications} = await import('/miniapp/queue_notifications_view.js');
    if (!current()) return;
    renderQueueNotifications({isCurrent:() => render===NF_RENDER && _nfVisible(scope),unread, kinds:NF_KINDS, pref:NF_PREF, unreadOnly:NF_UNREAD_ONLY,
      rows:NF_ROWS, hasMore:NF_HAS_MORE, expanded:expansion, txt, esc, empty, num, ago,
      dayLabel:nfDayLabel, read:nfRead, setKind:nfSetKind, toggleUnread:nfToggleUnread,
      resetFilters:nfResetFilters, reload:() => loadNotificationsFeed(), loadMore:() => loadNotificationsFeed(true)});
  } catch(e) {
    if (current()) txt('nfList', errHtml(errRu(e), 'loadNotificationsFeed()'));
  }
}

function _nfExpanded() {
  return new Set([...document.querySelectorAll('#nfList details[open]')].map(el => el.id));
}

// «Сегодня», «Вчера» или дата. Считаем по КАЛЕНДАРНОМУ дню, а не по «меньше
// 24 часов назад»: уведомление в 23:50 и в 00:10 — это разные дни, как их и
// читает человек.
function nfDayLabel(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const edge = new Date();
  edge.setHours(0,0,0,0);
  if (d >= edge) return 'Сегодня';
  edge.setDate(edge.getDate()-1);
  if (d >= edge) return 'Вчера';
  return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}

function nfResetFilters() {
  NF_PREF = '';
  NF_UNREAD_ONLY = false;
  loadNotificationsFeed(false, false);
}

// Значок непрочитанного на главном экране. Спрашиваем только счётчик, а не всю
// ленту: это пара байт на открытие приложения.
function setNotifBadge(n) {
  const el = document.getElementById('homeNotifBadge');
  if (!el) return;
  el.textContent = n > 99 ? '99+' : String(n || '');
  el.style.display = n ? '' : 'none';
}
