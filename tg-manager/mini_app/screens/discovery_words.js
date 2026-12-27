// 🔎 Поиск по «Разделам» учится словам людей (services/discovery_words.py).
//
// Человек набрал «архив», поиск ничего не нашёл, человек сам открыл
// «Хранилище». Эта пара уходит на сервер, и в следующий раз «архив» находит
// «Хранилище»: у самого человека сразу, у остальных — когда то же самое
// независимо сделали несколько владельцев. Ничего не прячет и не переставляет:
// только добавляет слова к уже существующим синонимам плиток.
const DISC_WINDOW_MS = 120000;
let _discMiss = null;     // {q, at}: последний поиск без результата
let _discWords = null;    // вызов плитки → слова через пробел
let _discLoading = false;

function _discCall(onclick) {
  return String(onclick || '').replace(/\s+/g, '').replace(/;+$/, '');
}

// Выученные слова грузятся один раз, при первом поиске. Пока не пришли,
// поиск работает как раньше; пришли — поиск повторяется с ними.
function discoveryEnsureWords() {
  if (_discWords || _discLoading) return;
  _discLoading = true;
  api('/api/miniapp/discovery/words').then(d => {
    const m = {};
    Object.entries((d && d.learned) || {}).forEach(([k, ws]) => { m[k] = (ws || []).join(' '); });
    _discWords = m;
    const inp = document.getElementById('moreSearch');
    if (inp && inp.value.trim()) filterMore(inp.value);
  }).catch(() => { _discWords = {}; });
}

function discoveryWordsFor(tile) {
  if (!_discWords) return '';
  return _discWords[_discCall(tile.getAttribute('onclick'))] || '';
}

// Вызывается из filterMore: запомнить поиск без результата (или забыть его).
function discoveryNoteSearch(query, found) {
  if (!query || query.length < 3) return;
  _discMiss = found ? null : {q: query, at: Date.now()};
}

// Вызывается из trackUsage: человек открыл плитку. Если перед этим поиск
// ничего не нашёл, пара «слово → плитка» уходит на сервер. Ответ не нужен:
// сервер сам отбросит слово, которое хранить нельзя, и плитку не из каталога.
function discoveryResolve(onclick) {
  const miss = _discMiss;
  if (!miss || Date.now() - miss.at > DISC_WINDOW_MS) return;
  _discMiss = null;
  const entry = _discCall(onclick);
  const body = JSON.stringify({q: miss.q, entry});
  api('/api/miniapp/discovery/word', {method: 'POST', body}).then(() => {
    if (!_discWords) return;
    _discWords[entry] = ((_discWords[entry] || '') + ' ' + miss.q).trim();
  }).catch(() => {});
}

// Какие плитки люди открывают (services/feature_opens.py). Открытие только
// запоминается (раз в сутки на плитку), а уходит на сервер одной пачкой, когда
// человек сворачивает приложение: нажатие плитки ничего не пишет на сервер и
// не ждёт сети. По сводке админ видит функции, до которых почти никто не
// доходит, — кандидатов на дверь заметнее.
const FEATURE_OPENS_KEY = 'infragram_opened_pending';
let _featureFlushWired = false;

function featureOpened(onclick) {
  const entry = _discCall(onclick);
  if (!entry) return;
  const day = new Date().toISOString().slice(0, 10);
  let st = {};
  try { st = JSON.parse(localStorage.getItem(FEATURE_OPENS_KEY) || '{}') || {}; } catch (_) { st = {}; }
  if (st.day !== day) st = {day, sent: [], pending: []};
  if (st.sent.includes(entry) || st.pending.includes(entry)) return;
  st.pending.push(entry);
  try { localStorage.setItem(FEATURE_OPENS_KEY, JSON.stringify(st)); } catch (_) {}
  if (!_featureFlushWired) {
    _featureFlushWired = true;
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') featureOpensFlush();
    });
  }
}

function featureOpensFlush() {
  let st = {};
  try { st = JSON.parse(localStorage.getItem(FEATURE_OPENS_KEY) || '{}') || {}; } catch (_) { return; }
  const entries = (st.pending || []).slice(0, 50);
  if (!entries.length) return;
  st.sent = (st.sent || []).concat(entries);
  st.pending = (st.pending || []).slice(entries.length);
  try { localStorage.setItem(FEATURE_OPENS_KEY, JSON.stringify(st)); } catch (_) {}
  api('/api/miniapp/discovery/opened', {method: 'POST', body: JSON.stringify({entries})}).catch(() => {});
}
