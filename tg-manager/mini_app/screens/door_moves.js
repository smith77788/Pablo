// 🧭 «Функция переехала» — указатель для тех, кто ходил старым путём.
//
// РАЗРЫВ (06.12.2026). Правка главной убрала плитку Хранилища в свёрнутый
// блок, и владелец решил, что Хранилище удалили. Функция была цела — пропал
// привычный путь. Новичку новая раскладка удобнее, а тот, кто ходил старой
// дорогой, теряет функцию.
//
// Переезды не пишутся руками. Их выводит геном
// (deploy/scripts/functional_genome.py --write): если дверь функции исчезла, а
// до её открывашки по-прежнему близко из видимых разделов, это переезд, и он
// попадает в блок данных ниже. Сторож tests/test_every_feature_keeps_its_door.py
// держит блок равным геному.
//
// Кому показывать, решает личная история кликов (`infragram_usage`, её же
// пишет trackUsage): указатель видит только тот, кто этой функцией
// пользовался, один раз и не дольше DOOR_MOVES_DAYS после переезда.
// «Открыть» ведёт новой дверью и снимает указатель; «Понятно» снимает без
// перехода. Ничего не меняет в раскладке и ничего не прячет.
const DOOR_MOVES_SEEN_KEY = 'infragram_door_moves_seen';
const DOOR_MOVES_DAYS = 45;
const DOOR_MOVES_MAX = 2;

// <door-moves>
const DOOR_MOVES = [
  {"id": "home:Контакты>tile:Контакты", "opener": "openContacts", "was": "openContacts()", "title": "Контакты", "from": "Главная", "to": "Разделы → Аудитория", "entry": "openContacts()", "since": "2026-12-25"},
  {"id": "home:Рассылки>tile:Рассылки", "opener": "goTab", "was": "goTab('broadcasts')", "title": "Рассылки", "from": "Главная", "to": "Разделы → Сообщения", "entry": "goTab('broadcasts')", "since": "2026-12-25"},
  {"id": "home:Хранилище>tile:Хранилище", "opener": "openVault", "was": "openVault()", "title": "Хранилище", "from": "Главная", "to": "Разделы → Продажи", "entry": "openVault()", "since": "2026-12-25"},
  {"id": "tile:Массовый инвайт>tab:invites.mass", "opener": "openMassInvite", "was": "openMassInvite()", "title": "Массовый инвайт", "from": "Разделы → Аудитория", "to": "Приглашения → Массовый инвайт", "entry": "openMassInvite()", "since": "2026-12-25"},
];
// </door-moves>

let _DOOR_MOVES_SHOWN = [];

function doorMovesSeen() {
  try { return JSON.parse(localStorage.getItem(DOOR_MOVES_SEEN_KEY) || '{}') || {}; }
  catch (_) { return {}; }
}

// Чистая часть: что показать этому человеку сейчас.
function doorMovesPending(usage, seen, now) {
  // Ключ истории — сам вызов, как его записал trackUsage; сравниваем без
  // пробелов и «;», так же как геном (functional_genome._call).
  const call = s => String(s || '').replace(/\s+/g, '').replace(/;+$/, '');
  const used = new Set(Object.keys(usage || {}).map(call));
  return DOOR_MOVES.filter(m => {
    const since = Date.parse(m.since);
    return !seen[m.id] && used.has(m.was) && typeof window[m.opener] === 'function'
      && Number.isFinite(since) && now - since < DOOR_MOVES_DAYS * 86400000;
  }).slice(0, DOOR_MOVES_MAX);
}

// Исход уходит на сервер тихо: сбой учёта не должен мешать человеку. Сервер
// сам не даёт записать один исход дважды, поэтому повторный показ безвреден.
function doorMoveReport(m, outcome) {
  try {
    const r = api('/api/miniapp/door_moves/outcome', {method: 'POST', body: JSON.stringify({move_id: m.id, outcome})});
    if (r && typeof r.catch === 'function') r.catch(() => {});
  } catch (_) {}
}

function doorMovesHome() {
  const box = document.getElementById('doorMoves');
  if (!box) return;
  _DOOR_MOVES_SHOWN = doorMovesPending(_freqLoad(), doorMovesSeen(), Date.now());
  if (!_DOOR_MOVES_SHOWN.length) { box.innerHTML = ''; return; }
  _DOOR_MOVES_SHOWN.forEach(m => doorMoveReport(m, 'shown'));
  box.innerHTML = _DOOR_MOVES_SHOWN.map((m, i) => `<div class="ui-promo">
      <div class="ui-promo-ico" aria-hidden="true">🧭</div>
      <div class="ui-promo-body">
        <div class="ui-promo-title">«${esc(m.title)}» теперь здесь: ${esc(m.to)}</div>
        <div class="ui-promo-sub">Раньше: ${esc(m.from)}. Функция на месте, переехал только вход.</div>
        <div class="ui-promo-act">
          <button class="btn btn-p" onclick="doorMoveOpen(${i})">Открыть</button>
          <button class="btn btn-s" onclick="doorMoveDismiss(${i})">Понятно</button>
        </div>
      </div>
    </div>`).join('');
}

function doorMoveMark(m) {
  const seen = doorMovesSeen();
  seen[m.id] = Date.now();
  try { localStorage.setItem(DOOR_MOVES_SEEN_KEY, JSON.stringify(seen)); } catch (_) {}
}

function doorMoveDismiss(i) {
  const m = _DOOR_MOVES_SHOWN[i];
  if (!m) return;
  doorMoveMark(m);
  doorMoveReport(m, 'dismissed');
  doorMovesHome();
}

function doorMoveOpen(i) {
  const m = _DOOR_MOVES_SHOWN[i];
  if (!m) return;
  doorMoveMark(m);
  doorMoveReport(m, 'opened');
  doorMovesHome();
  replayAction(m.entry);
}
