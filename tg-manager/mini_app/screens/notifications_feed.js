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
    NF_PREF = '', NF_UNREAD_ONLY = false, NF_LOADING = false, NF_RENDER = 0, NF_APPEND, NF_SCOPE;
const NF_PAGE = 30;
const NF_READING = new Set();

function _nfVerifiedScope() {
  const scope = _editorAuth();
  return scope?.token && scope.proof && scope.proof === _deviceProof ? scope : null;
}

function _nfSyncScope() {
  if (!NF_SCOPE || NF_SCOPE === _nfVerifiedScope()) return;
  NF_SCOPE = null;
  ++NF_EPOCH;
  ++NF_RENDER;
  NF_ROWS = []; NF_KINDS = []; NF_CURSOR = null; NF_HAS_MORE = false;
  NF_LOADING = false; NF_APPEND = null; NF_PREF = ''; NF_UNREAD_ONLY = false;
  NF_READING.clear();
  txt('nfChips', '');
  txt('nfMore', '');
  txt('nfList', '<button class="btn btn-s" onclick="loadNotificationsFeed()">Загрузить уведомления</button>');
  const all = document.getElementById('nfReadAll');
  if (all) all.style.display = 'none';
  setNotifBadge(0);
}
for (const event of ['focus', 'pageshow', 'storage']) window.addEventListener(event, _nfSyncScope);
document.addEventListener('visibilitychange', _nfSyncScope);

function _nfOwns(scope) {
  _nfSyncScope();
  return !!scope && scope === NF_SCOPE;
}

function _nfQuery(append) {
  const p = new URLSearchParams({limit:NF_PAGE});
  if (append && NF_CURSOR) p.set('before', NF_CURSOR);
  else if (append) p.set('offset', NF_ROWS.length);
  if (NF_PREF) p.set('pref', NF_PREF);
  if (NF_UNREAD_ONLY) p.set('unread', '1');
  return '/api/miniapp/notifications?' + p.toString();
}

function openNotificationsFeed() {
  push('s-notifications');
  loadNotificationsFeed();
  loadNotificationsWaiting();
}

// Отчёты, которые до владельца ещё не доехали.
//
// Очередь недоставленных отчётов (services/notify_outbox) работала молча:
// доставленные приходили, окончательно потерянные уходили в счётчик
// Prometheus, а ЖДУЩИЕ не были видны нигде. Не получив отчёт об операции,
// владелец не мог отличить «ещё летит» от «уже потерян». Текстов сообщений
// здесь нет: только тема, время и причина последнего отказа.
async function loadNotificationsWaiting() {
  // Место под баннер создаём здесь: index.html только худеет, новая разметка
  // в монолит не добавляется (deploy/scripts/miniapp_layer_budget.py).
  let box = document.getElementById('nfWaiting');
  if (!box) {
    const chips = document.getElementById('nfChips');
    if (!chips) return;
    box = document.createElement('div');
    box.id = 'nfWaiting';
    chips.parentNode.insertBefore(box, chips);
  }
  try {
    const d = await api('/api/miniapp/notifications/waiting');
    if (!d.waiting) { box.innerHTML = ''; return; }
    const when = iso => { const t = new Date(iso); return isNaN(t) ? '' :
      t.toLocaleString('ru-RU', {day:'2-digit', month:'2-digit', hour:'2-digit', minute:'2-digit'}); };
    box.innerHTML = '<div class="ui-alert is-medium"><div class="ui-alert-body">'
      + '<div class="ui-alert-title">⏳ ' + esc(d.words || '') + '</div>'
      + '<div class="ui-alert-detail">'
      + (d.rows || []).map(r => esc((r.topic || r.project_title || 'Отчёт'))
          + ' · попыток ' + num(r.attempts)
          + (r.last_error ? ' · ' + esc(r.last_error) : '')).join('<br>')
      + (d.next_attempt_at ? '<br>Следующая попытка: ' + esc(when(d.next_attempt_at)) : '')
      + '</div></div></div>';
  } catch(e) {
    // Молчать нельзя: пустое место читается как «всё доставлено».
    box.innerHTML = '<div class="lst-more-note">Очередь отчётов не прочиталась: '
      + esc(errRu(e)) + '. Это не «всё доставлено» — мы не смогли посмотреть.</div>';
  }
}

async function loadNotificationsFeed(append = false, keep = true) {
  _nfSyncScope();
  const scope = NF_SCOPE = _nfVerifiedScope();
  if (!scope) return;
  if (append && (NF_LOADING || NF_READING.size || !NF_HAS_MORE)) return;
  const expansion = keep ? _nfExpanded() : new Set();
  const epoch = ++NF_EPOCH;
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
    request = api(_nfQuery(append), {editorScope:scope});
    if (append) NF_APPEND = request;
    const d = await request;
    if (!_nfOwns(scope) || epoch !== NF_EPOCH) return;
    const known = new Set(NF_ROWS.map(x => x.id));
    for (const row of d.items || []) {
      row.id = row.id_text || String(row.id);
      if (!known.has(row.id)) { NF_ROWS.push(row); known.add(row.id); }
    }
    NF_KINDS = d.kinds || [];
    NF_HAS_MORE = !!d.page?.has_more;
    NF_CURSOR = d.page?.next_cursor;
    await _nfRender(d.unread || 0, expansion);
    // Lazy module loading is another await: a newer list may already own the
    // screen and the badge when this render finishes.
    if (_nfOwns(scope) && epoch === NF_EPOCH) setNotifBadge(d.unread || 0);
  } catch (e) {
    if (!_nfOwns(scope) || epoch !== NF_EPOCH) return;
    if (append) toast('⚠️ ' + errRu(e));
    else txt('nfList', errHtml(errRu(e), 'loadNotificationsFeed()'));
  } finally {
    if (NF_APPEND === request) NF_APPEND = null;
    if (epoch === NF_EPOCH) NF_LOADING = false;
  }
}

function nfSetKind(pref) {
  if (!_nfOwns(NF_SCOPE)) return;
  NF_PREF = NF_KINDS.some(k => k.key === pref) ? pref : '';
  loadNotificationsFeed(false, false);
}
function nfToggleUnread() {
  if (!_nfOwns(NF_SCOPE)) return;
  NF_UNREAD_ONLY = !NF_UNREAD_ONLY;
  loadNotificationsFeed(false, false);
}

// Отметить прочитанным: всё или одну строку. Экран перерисовывается по ответу
// сервера, а не «оптимистично»: счётчик непрочитанного живёт в базе, и
// нарисованный у себя ноль при неудачной записи был бы неправдой.
async function nfReadAll() {
  const scope = NF_SCOPE;
  if (!_nfOwns(scope) || NF_READING.has('*')) return;
  NF_READING.add('*');
  try {
    const r = await _apiRaw('/api/miniapp/notifications/read',
      { method: 'POST', body: JSON.stringify({ all: true }), editorScope:scope });
    if (!_nfOwns(scope)) return;
    setNotifBadge(r.unread || 0);
    // И значок вкладки: он берёт число отдельной ручкой раз в минуту, поэтому
    // без этой строки «1» на «Итогах» висел ещё до минуты ПОСЛЕ того, как всё
    // прочитано. Владелец читает это как «значки не пропадают».
    if (typeof refreshTabBadges === 'function') refreshTabBadges(true);
    toast('✅ Всё прочитано');
    loadNotificationsFeed();
  } catch (e) { if (_nfOwns(scope)) toast('⚠️ ' + errRu(e, 'Не получилось')); }
  finally { if (_nfOwns(scope)) NF_READING.delete('*'); }
}

// Одна строка экрана может быть несколькими записями ленты (операция от
// «принята» до итога, повторяющийся совет): читаются все сразу.
async function nfRead(id) {
  const scope = NF_SCOPE;
  if (!_nfOwns(scope)) return;
  const ids = [...new Set([].concat(id).map(String))]
    .filter(x => NF_ROWS.find(row => row.id === x)?.unread && !NF_READING.has(x));
  if (!ids.length) return;
  ids.forEach(x => NF_READING.add(x));
  try {
    if (NF_APPEND) await NF_APPEND.catch(() => {});
    if (!_nfOwns(scope)) return;
    const r = await _apiRaw('/api/miniapp/notifications/read',
      { method: 'POST', body: JSON.stringify({ ids }), editorScope:scope });
    if (!_nfOwns(scope)) return;
    // The list may have been rebuilt while the server confirmed the read.
    // Reconcile by ID with the current list, not the captured row object.
    if (NF_UNREAD_ONLY) NF_ROWS = NF_ROWS.filter(item => !ids.includes(item.id));
    else for (const item of NF_ROWS) if (ids.includes(item.id)) item.unread = false;
    setNotifBadge(r.unread || 0);
    if (typeof refreshTabBadges === 'function') refreshTabBadges(true);
    if (NF_LOADING || (NF_UNREAD_ONLY && !NF_ROWS.length && NF_HAS_MORE)) {
      // A concurrent read may have left an older fetch/renderer in flight.
      // Reload after the confirmed write, invalidating that older snapshot.
      loadNotificationsFeed();
    } else _nfRender(r.unread || 0);
  } catch (e) { if (_nfOwns(scope)) toast('⚠️ ' + errRu(e, 'Не получилось')); }
  finally { if (_nfOwns(scope)) ids.forEach(x => NF_READING.delete(x)); }
}

async function _nfRender(unread, expansion = _nfExpanded()) {
  const render = ++NF_RENDER, epoch = NF_EPOCH, scope = NF_SCOPE;
  const current = () => _nfOwns(scope) && render === NF_RENDER && epoch === NF_EPOCH;
  try {
    const {renderQueueNotifications} = await import(new URL('queue_notifications_view.js', document.baseURI));
    if (!current()) return;
    renderQueueNotifications({unread, kinds:NF_KINDS, pref:NF_PREF, unreadOnly:NF_UNREAD_ONLY,
      rows:NF_ROWS, hasMore:NF_HAS_MORE, expanded:expansion, txt, esc, empty, num, ago, current:() => _nfOwns(scope),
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
  const today = new Date();
  const midnight = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((midnight(today) - midnight(d)) / 86400000);
  if (diff <= 0) return 'Сегодня';
  if (diff === 1) return 'Вчера';
  return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}

function nfResetFilters() {
  if (!_nfOwns(NF_SCOPE)) return;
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
