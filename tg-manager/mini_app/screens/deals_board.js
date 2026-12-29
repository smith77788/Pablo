// ── Доска сделок (screens/deals_board.js) ──────────────────────────────────────
// Все сделки по стадиям: колонка на стадию. В колонке два вида карточек —
// контакт в воронке (contact_crm.stage, тот же список, что у чипов хаба) и
// простая сделка (crm_deals: её создают кнопка «➕ Сделка», сценарии,
// автоответчик и коннекторы CRM). Раньше у простых сделок был свой экран
// «CRM — Сделки» со своими числами и «$» перед любой суммой; теперь доска одна,
// и сумма колонки складывается по валютам из обеих систем.
//
// Зачем экран. Воронку можно было только отфильтровать: шесть чипов в хабе,
// каждый открывает свой срез. Ответа на главный вопрос продавца «где сейчас мои
// сделки и сколько в них денег» не было ни на одном экране. У amoCRM, Bitrix24 и
// Pipedrive это первый экран.
//
// Перетаскивания нет намеренно: внутри Telegram горизонтальная прокрутка доски и
// жест перетаскивания спорят за один и тот же палец. Карточка двигается тапом:
// «→» на карточке переводит на следующую стадию, тап по карточке открывает
// выбор любой стадии и карточку клиента.
//
// Данные: GET /api/miniapp/crm/board (вся доска, по странице в колонке) и
// GET /api/miniapp/crm/board?stage=…&offset=… (ещё страница одной колонки).
// Смена стадии — POST /api/miniapp/uch/contacts/{id}/crm, та же ручка, что
// у карточки клиента: одна проверка стадии и один журнал.
//
// Экран создаётся динамически; зависит от глобальных хелперов index.html
// (api, push, esc, num, ago, empty, errHtml, toast, closeModal).
'use strict';

const DK_NEXT = {lead: 'contact', contact: 'proposal', proposal: 'negotiation', negotiation: 'won'};
const DK_TONE = {
  lead: 'var(--bg-blue-16)', contact: 'var(--bg-violet-16)', proposal: 'var(--bg-yellow-16)',
  negotiation: 'var(--bg-orange-16)', won: 'var(--bg-green-16)', lost: 'var(--bg-red-16)',
};
const DK_UUID = /^[0-9a-f-]{36}$/i;

let _DK = null;          // ответ доски: {columns, total, reminders_7d, per_stage}
let _DK_Q = '';         // строка быстрого поиска по доске
let _DK_DUE = false;     // только карточки, где напоминание уже пора
let _DK_STALE = false;   // только сделки, которые стоят без движения
let _DK_BUSY = {};       // contact_id / 'd'+deal_id → идёт смена стадии (двойной тап не шлёт два запроса)

function _dkStyles() {
  if (document.getElementById('dk-style')) return;
  const st = document.createElement('style');
  st.id = 'dk-style';
  st.textContent =
    '.dk-board{display:flex;gap:10px;overflow-x:auto;padding:6px 16px 16px;' +
      'scroll-snap-type:x mandatory;-webkit-overflow-scrolling:touch;overscroll-behavior-x:contain}' +
    '.dk-col{flex:0 0 82%;max-width:300px;scroll-snap-align:start;background:var(--bg2);' +
      'border:1px solid var(--border);border-radius:var(--radius-lg);display:flex;flex-direction:column;min-height:120px}' +
    '@media (min-width:720px){.dk-col{flex:0 0 260px}}' +
    '.dk-colhdr{padding:10px 12px 8px;border-bottom:1px solid var(--sep)}' +
    '.dk-colname{font-size:var(--fs-md);font-weight:700;display:flex;align-items:center;gap:6px}' +
    '.dk-cnt{font-size:var(--fs-xs);font-weight:600;color:var(--hint);background:var(--bg-input);border-radius:10px;padding:1px 7px}' +
    '.dk-add{margin-left:auto;width:44px;height:44px;border-radius:50%;background:var(--bg-input);color:var(--accent);' +
      'display:inline-flex;align-items:center;justify-content:center;font-size:var(--fs-lg);line-height:1;cursor:pointer;flex:0 0 auto}' +
    '.dk-sum{font-size:var(--fs-xs);color:var(--hint);margin-top:3px;min-height:14px}' +
    '.dk-cards{padding:8px;display:flex;flex-direction:column;gap:8px}' +
    '.dk-card{background:var(--bg);border:1px solid var(--border);border-radius:var(--radius);padding:9px 10px;cursor:pointer;position:relative}' +
    '.dk-open{position:absolute;inset:0;width:100%;border-radius:inherit;background:none}' +
    '.dk-open:focus-visible,.dk-next:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}' +
    '#dkCardTitle{overflow-wrap:anywhere}.dk-price{display:grid;gap:8px;margin:0 0 12px;border:0;padding:0;min-width:0}' +
    '.dk-price>div{display:flex;gap:8px}.dk-price input{min-width:0;flex:1}.dk-price select{width:auto}.dk-price .btn,.dk-stagebtn{min-height:44px}' +
    '.dk-card.busy{opacity:.5;pointer-events:none}' +
    '.dk-name{font-size:var(--fs-base);font-weight:600;padding-right:46px;overflow-wrap:anywhere}' +
    '.dk-sub{font-size:var(--fs-sm);color:var(--hint);margin-top:2px;overflow-wrap:anywhere}' +
    '.dk-val{font-size:var(--fs-md);font-weight:600;margin-top:4px}' +
    '.dk-rem{font-size:var(--fs-xs);margin-top:4px;color:var(--hint)}' +
    '.dk-rem.due{color:var(--red);font-weight:600}' +
    '.dk-acts{position:absolute;top:5px;right:5px;display:flex;gap:4px;z-index:1}' +
    '.dk-next,.dk-write{width:44px;height:44px;border-radius:50%;border:1px solid var(--border);' +
      'background:var(--bg2);color:var(--accent);display:flex;align-items:center;justify-content:center;font-size:var(--fs-base);cursor:pointer}' +
    '.dk-write:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}' +
    '.dk-card.dk-two .dk-name{padding-right:92px}' +
    '.dk-empty{font-size:var(--fs-sm);color:var(--hint);text-align:center;padding:14px 6px}' +
    '.dk-stagebtn{display:block;width:100%;margin:0 0 8px;text-align:left}';
  document.head.appendChild(st);
}

function _dkScreen() {
  let el = document.getElementById('s-deals');
  if (el) return el;
  _dkStyles();
  el = document.createElement('div');
  el.className = 'screen';
  el.id = 's-deals';
  el.innerHTML =
    '<div class="hdr">' +
      '<div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>' +
      '<div class="hdr-title">👤 CRM</div>' +
      '<div class="hdr-meta" style="margin-left:auto;display:flex;gap:6px;align-items:center">' +
        '<button class="btn btn-p" style="padding:7px 12px;font-size:var(--fs-md)" onclick="openDealModal()">➕ Сделка</button>' +
        '<div class="icon-btn" role="button" tabindex="0" aria-label="Обновить" onclick="loadDealsBoard()">🔄</div>' +
      '</div>' +
    '</div>' +
    // Полоска вкладок модуля «CRM» (SCREEN_MODULES.crm в index.html).
    '<div class="filter-chips mod-tabs" data-module="crm" data-tab="deals" role="tablist" aria-label="Вкладки модуля «CRM»"></div>' +
    '<div class="sub-sb"><div id="dkTop"></div>' +
      // Быстрый отбор по доске: найти клиента по имени, компании, нику или
      // названию сделки и показать тех, кому пора напомнить. Поле живёт вне
      // dkTop, чтобы перерисовка доски не сбивала набор текста.
      '<div class="dk-filter" style="display:flex;gap:6px;align-items:center;padding:0 16px 8px">' +
        '<input type="search" id="dkQ" class="inp" style="flex:1 1 auto;min-width:0" ' +
          'placeholder="🔍 Имя, компания, @ник или сделка" oninput="dkSetQuery(this.value)">' +
        '<span class="chip' + (_DK_DUE ? ' on' : '') + '" id="dkDueChip" role="button" tabindex="0" ' +
          'aria-pressed="' + _DK_DUE + '" onclick="dkToggleDue()">⏰ Пора' +
          (_dkDueTotal() ? ' · ' + num(_dkDueTotal()) : '') + '</span>' +
      '</div>' +
      '<div id="dkBody">' +
      '<div class="spin-wrap"><div class="spin"></div></div>' +
    '</div></div>';
  document.body.appendChild(el);
  // Экран рождается после загрузки страницы: общий рендер вкладок его не видел.
  if (typeof _renderModuleTabs === 'function') _renderModuleTabs();
  // Окно выбора стадии — одно на экран, наполняется под карточку.
  const mo = document.createElement('div');
  mo.className = 'mbg';
  mo.id = 'mo-dk-card';
  mo.setAttribute('onclick', "if(event.target===this)closeModal('mo-dk-card')");
  mo.innerHTML =
    '<div class="modal" role="dialog" aria-labelledby="dkCardTitle">' +
      '<button class="modal-x" onclick="closeModal(\'mo-dk-card\')" aria-label="Закрыть">✕</button>' +
      '<div class="modal-title" id="dkCardTitle">Сделка</div>' +
      '<div id="dkCardBody"></div>' +
    '</div>';
  document.body.appendChild(mo);
  return el;
}

// stale — открыть сразу с отбором «⏳ Без движения»: из карточки «Сделки без
// движения» в «Итогах». Подсказка обязана приводить к самим сделкам, а не к
// полной доске, где их снова надо искать глазами. Отбор живёт ровно одно
// открытие: обычный вызов openDeals() его снимает, и позже владелец видит
// все сделки, а не вчерашний отбор, про который забыл.
async function openDeals(stale) {
  _DK_STALE = !!stale;
  _DK_DUE = false;   // отбор живёт одно открытие, как и прочие
  _dkScreen();
  push('s-deals');
  try { crmAct('look', 's-deals'); } catch (e) { /* облик CRM — украшение, экран работает и без него */ }
  await loadDealsBoard();
}

// Открыть доску сразу с отбором «⏰ Пора»: из «Итогов» владелец приходит
// именно за этими карточками, и искать их руками не должен.
async function openDealsDue() {
  await openDeals(false);
  if (_DK_DUE) return;
  _DK_DUE = true;
  const chip = document.getElementById('dkDueChip');
  if (chip) chip.classList.add('on');
  return loadDealsBoard();
}

async function loadDealsBoard() {
  const body = document.getElementById('dkBody');
  if (!body) return;
  if (!_DK) body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    // Отбор «без движения» уходит НА СЕРВЕР и стоит всегда на одном месте
    // запроса, даже снятый: забытые сделки — самые старые, а колонка грузится
    // свежими сверху, и отбор по загруженным карточкам показывал бы пустоту
    // рядом с «забытых 7» на той же колонке.
    _DK = await api('/api/miniapp/crm/board?stale=' + (_DK_STALE ? '1' : '0')
      + '&due=' + (_DK_DUE ? '1' : '0')
      + '&q=' + encodeURIComponent(_DK_Q));
    _dkRender();
  } catch (e) {
    body.innerHTML = errHtml(errRu(e), 'loadDealsBoard()');
  }
}

// Деньги колонки. Валюты не складываются: «итого» из рублей с долларами было бы
// красивым и неверным. Одна валюта — сумма, несколько — каждая отдельно.
function _dkAmount(v) { return Number(v).toLocaleString('ru-RU', {maximumFractionDigits: 2}); }

function _dkMoney(byCur, plain) {
  const parts = Object.entries(byCur || {}).filter(function (p) { return Number(p[1]) > 0; });
  return parts.map(function (p) { return _dkAmount(p[1]) + ' ' + (plain ? p[0] : esc(p[0])); }).join(' · ');
}

function _dkControls(name, open, nxt, move, nick, night, quiet) {
  // Кнопки карточки лежат в один ряд: «Написать» появляется, только когда
  // ник есть, и тогда стрелка «на стадию» не прыгает под неё.
  const acts =
    (_dkNick(nick) ? '<button class="dk-write" aria-label="Написать: ' + esc(name) +
      (night ? ' (у клиента ночь)' : '') + (quiet ? ' (просил не писать)' : '') +
      '" onclick="dkWrite(\'' + escJs(_dkNick(nick)) + '\',' + (night ? 'true' : 'false')
      + ',' + (quiet ? 'true' : 'false') + ')">✍️</button>' : '') +
    (nxt ? '<button class="dk-next" aria-label="На стадию ' + esc(_dkLabel(nxt)) + '" onclick="' + move + '">→</button>' : '');
  return '<button class="dk-open" aria-label="Открыть: ' + esc(name) + '" onclick="' + open + '"></button>' +
    (acts ? '<div class="dk-acts">' + acts + '</div>' : '');
}

// Ник, по которому реально откроется чат. Правило то же, что на сервере
// (mini_app_deals_board.nick_of) и в обещаниях: кнопка «Написать» в никуда
// — это дохлая кнопка, а их в продукте нет.
function _dkNick(raw) {
  const u = String(raw || '').replace(/^@+/, '');
  return /^[A-Za-z0-9_]{5,32}$/.test(u) ? u : '';
}

// Написать клиенту прямо с доски: продавец видит забытую сделку и пишет, не
// проходя карточку, контакт и поиск в Telegram.
function dkWrite(nick, night, quiet) {
  const u = _dkNick(nick);
  if (!u) { toast('⚠️ У этого клиента нет ника в Telegram'); return; }
  // Карточка уже сказала про ночь, но палец быстрее глаза: напоминаем и
  // ПРОПУСКАЕМ — запрещать владельцу писать своему клиенту мы не вправе.
  if (night) toast('🌙 У клиента сейчас ночь по его часам');
  // Отказ — другое дело: человек просил не писать, и об этом говорим громче.
  if (quiet) toast('🚫 Он просил не писать — рассылки его обходят');
  const url = 'https://t.me/' + u;
  try {
    if (typeof tg !== 'undefined' && tg.openTelegramLink) { tg.openTelegramLink(url); return; }
  } catch (_) { /* старый клиент Telegram: откроем ссылкой */ }
  window.open(url, '_blank', 'noopener');
}

function _dkCard(c) {
  if (!DK_UUID.test(c.contact_id)) return '';
  const nxt = DK_NEXT[c.stage];
  const sub = [c.company, c.username ? '@' + c.username : ''].filter(Boolean).map(esc).join(' · ');
  let rem = '';
  if (c.next_reminder_at) {
    const due = new Date(c.next_reminder_at) <= new Date();
    rem = '<div class="dk-rem' + (due ? ' due' : '') + '">⏰ ' +
      (due ? 'Пора: ' : '') + esc(c.next_reminder_text || 'напоминание') + '</div>';
  } else if (c.last_message_preview) {
    rem = '<div class="dk-rem">💬 ' + esc(c.last_message_preview) + '</div>';
  }
  const when = c.last_interaction_at || c.updated_at;
  const wr = _dkNick(c.username);
  return '<div class="dk-card' + (_DK_BUSY[c.contact_id] ? ' busy' : '') +
    ((wr && nxt) ? ' dk-two' : '') + '" id="dk-' + c.contact_id + '">' +
    _dkControls(c.name, "dkOpenCard('" + c.contact_id + "')", nxt, "dkMove('" + c.contact_id + "','" + nxt + "')", wr, !!c.night, !!c.quiet) +
    '<div class="dk-name">' + esc(c.name) + _dkNightHtml(c) + _dkQuietHtml(c) + '</div>' +
    (sub ? '<div class="dk-sub">' + sub + '</div>' : '') +
    '<div class="dk-val"' + (c.deal_value ? '>' + _dkAmount(c.deal_value) + ' ' + esc(c.currency) : ' hidden>') + '</div>' +
    rem +
    (when ? '<div class="dk-rem">' + esc(ago(when)) + '</div>' : '') +
  '</div>';
}

// Карточка простой сделки. Ключ — 'd'+id: id сделки целое и не пересекается
// с uuid контакта, но и смешивать их в одном словаре занятости нельзя.
function _dkDealCard(d) {
  const id = parseInt(d.deal_id, 10);
  if (!(id > 0)) return '';
  const nxt = DK_NEXT[d.stage];
  const wr = _dkNick(d.nick);
  return '<div class="dk-card' + (_DK_BUSY['d' + id] ? ' busy' : '') +
    ((wr && nxt) ? ' dk-two' : '') + '" id="dkd-' + id + '">' +
    _dkControls(d.title, 'dkOpenDeal(' + id + ')', nxt, "dkMoveDeal(" + id + ",'" + nxt + "')", wr) +
    '<div class="dk-name">💼 ' + esc(d.title) + '</div>' +
    (d.contact ? '<div class="dk-sub">' + esc(d.contact) + '</div>' : '') +
    (d.value ? '<div class="dk-val">' + _dkAmount(d.value) + ' ' + esc(d.currency) + '</div>' : '') +
    (d.next_reminder_at
      ? '<div class="dk-rem' + (new Date(d.next_reminder_at) <= new Date() ? ' due' : '') + '">⏰ ' +
        (new Date(d.next_reminder_at) <= new Date() ? 'Пора: ' : '') +
        esc(d.next_reminder_text || 'напоминание') + '</div>'
      : '') +
    (d.updated_at ? '<div class="dk-rem">' + esc(ago(d.updated_at)) + '</div>' : '') +
    (Number(d.stale) > 0 ? '<div class="dk-rem" style="color:var(--danger)">⏳ ' +
      num(d.stale) + ' дн. без движения</div>' : '') +
  '</div>';
}

function _dkFiltering() { return !!(_DK_Q.trim() || _DK_DUE || _DK_STALE); }

// Подходит ли карточка под отбор. Напоминание есть у обеих: и у карточки
// контакта, и у простой сделки (schema_v695), поэтому «⏰ Пора» отбирает их
// одинаково.
function _dkMatch(c, isDeal) {
  // По «⏰ Пора» отбирает СЕРВЕР: повторный отбор здесь прятал бы карточки,
  // которые он прислал, и список снова расходился бы с числом на чипе.
  // «Забытые» — про простые сделки: срок без движения считает сервер, и
  // только у них. Карточке контакта такой метки не выдают, поэтому под этим
  // отбором её не показывают, а не выдают за свежую.
  if (_DK_STALE && !(Number(c.stale) > 0)) return false;
  const q = _DK_Q.trim().toLowerCase().replace(/^@/, '');
  if (!q) return true;
  const hay = (isDeal ? [c.title, c.contact] : [c.name, c.company, c.username])
    .filter(Boolean).join(' ').toLowerCase();
  return hay.indexOf(q) !== -1;
}

// Поиск спрашивает СЕРВЕР по всей базе, но не на каждую букву: пауза в
// 400 мс. Загруженные карточки отбираются сразу (_dkMatch) — глазу нужен
// отклик, — а доску заменяет ответ сервера.
let _dkQTimer = null;

function dkSetQuery(v) {
  _DK_Q = String(v || '');
  _dkRender();
  if (_dkQTimer) clearTimeout(_dkQTimer);
  _dkQTimer = setTimeout(function () { _dkQTimer = null; loadDealsBoard(); }, 400);
}

// Сколько карточек ждут действия прямо сейчас — ТОЧНО, по всей базе: считает
// сервер и по контактам воронки, и по простым сделкам.
function _dkDueTotal() { return Number((_DK || {}).due_total || 0); }

// Переключение «⏰ Пора» — новое чтение доски, а не перерисовка: под отбором
// сервер отдаёт ровно тех, у кого срок наступил, и самых просроченных вперёд.
// Раньше экран отбирал загруженные карточки, и «пора троим» означало «троим
// среди первой страницы колонки».
function dkToggleDue() {
  _DK_DUE = !_DK_DUE;
  const chip = document.getElementById('dkDueChip');
  if (chip) chip.classList.toggle('on', _DK_DUE);
  return loadDealsBoard();
}

// Сколько сделок стоят без движения — ТОЧНО, по всей базе: счёт даёт
// сервер. Раньше считалось по загруженным карточкам, и «забытых трое»
// означало «трое среди первой страницы колонок».
function _dkStaleTotal() { return Number((_DK || {}).stale_total || 0); }

// Переключение отбора — это новое чтение доски, а не перерисовка: сервер
// отдаёт под ним ровно забытые сделки, самыми старыми вперёд.
function dkToggleStale() {
  _DK_STALE = !_DK_STALE;
  const chip = document.getElementById('dkStaleChip');
  if (chip) chip.classList.toggle('on', _DK_STALE);
  return loadDealsBoard();
}

function _dkCount(col) { return (col.count || 0) + (col.deal_count || 0); }

function _dkLabel(stage) {
  const col = (_DK && _DK.columns || []).find(function (c) { return c.stage === stage; });
  return col ? col.label : stage;
}

function _dkRender() {
  const body = document.getElementById('dkBody');
  const top = document.getElementById('dkTop');
  if (!body || !_DK) return;
  const cols = _DK.columns || [];
  const all = (_DK.total || 0) + (_DK.deals_total || 0);
  if (!all) {
    top.innerHTML = '';
    // Пустая доска — не тупик: сделку можно завести кнопкой, а контакт
    // появляется здесь, когда ему задана стадия.
    body.innerHTML = empty('💼', 'Сделок пока нет',
      'Заведите сделку кнопкой «➕ Сделка» или откройте контакт и задайте ему стадию — он появится в колонке этой стадии.',
      {label: '➕ Новая сделка', fn: 'openDealModal()'}) +
      '<div style="padding:0 16px 16px"><button class="btn btn-s" style="width:100%" onclick="openContacts()">📇 Открыть контакты</button></div>';
    return;
  }
  const open = cols.filter(function (c) { return c.stage !== 'won' && c.stage !== 'lost'; })
    .reduce(function (s, c) { return s + _dkCount(c); }, 0);
  top.innerHTML =
    '<div class="kpi-row">' +
      '<div class="kpi-card"><div class="kpi-val">' + num(all) + '</div><div class="kpi-lbl">Всего</div></div>' +
      '<div class="kpi-card"><div class="kpi-val">' + num(open) + '</div><div class="kpi-lbl">В работе</div></div>' +
      '<div class="kpi-card"><div class="kpi-val" style="' + (_DK.reminders_7d ? 'color:var(--orange)' : '') + '">' +
        num(_DK.reminders_7d || 0) + '</div><div class="kpi-lbl">Напоминаний 7 дн</div></div>' +
    '</div>' +
    (_dkStaleTotal() || _DK_STALE
      ? '<div style="padding:0 16px 8px"><span class="chip' + (_DK_STALE ? ' on' : '') + '" id="dkStaleChip" ' +
        'role="button" tabindex="0" onclick="dkToggleStale()">⏳ Без движения · ' + num(_dkStaleTotal()) + '</span></div>'
      : '');
  // Поиск идёт на СЕРВЕР и по всей базе; колонка при этом по-прежнему
  // показывает первую страницу НАЙДЕННЫХ, поэтому строка зовёт догрузить
  // остальных — но уже не оправдывается за поиск по загруженному.
  const anyMore = cols.some(function (c) { return c.has_more || c.deals_has_more; });
  const searchNote = (_dkFiltering() && anyMore)
    ? '<div style="margin:0 16px 8px;padding:8px 12px;background:var(--bg2);border-left:3px solid var(--orange,#f59e0b);border-radius:8px;font-size:var(--fs-sm);line-height:1.4">' +
      'Показана первая страница каждой колонки. Поиск при этом идёт по всей базе — нажмите «Показать ещё», чтобы увидеть остальных найденных.' + '</div>'
    : '';
  // Под отбором доска говорит, что в ней сейчас лежит: иначе пропавшие
  // карточки воронки читались бы как «контактов в работе нет».
  // Под «⏰ Пора» доска называет, что в ней лежит, и с какого конца: самые
  // просроченные сверху — иначе порядок читается как «свежие сверху».
  const dueNote = _DK_DUE
    ? '<div style="margin:0 16px 8px;padding:8px 12px;background:var(--bg2);border-radius:8px;font-size:var(--fs-sm);line-height:1.4">'
      + '⏰ Показаны те, у кого срок напоминания уже наступил, — всего ' + num(_dkDueTotal())
      + '. Сверху те, кто ждёт дольше всех. Отбирает сервер по всей базе, а не по загруженной странице.</div>'
    : '';
  const staleNote = _DK_STALE
    ? '<div style="margin:0 16px 8px;padding:8px 12px;background:var(--bg2);border-radius:8px;font-size:var(--fs-sm);line-height:1.4">'
      + '⏳ Показаны сделки без движения, самые старые сверху — всего ' + num(_dkStaleTotal())
      + '. Карточки воронки под этим отбором не показываются: срок без движения считается только у сделок.</div>'
    : '';
  body.innerHTML = dueNote + staleNote + searchNote + '<div class="dk-board">' + cols.map(function (col) {
    col.deals = col.deals || [];
    const cards = col.cards.filter(function (c) { return _dkMatch(c, false); });
    const deals = col.deals.filter(function (d) { return _dkMatch(d, true); });
    const shown = col.cards.length + col.deals.length;
    const total = _dkCount(col);
    return '<div class="dk-col crm-s-' + esc(col.stage) + '" data-stage="' + esc(col.stage) + '">' +
      '<div class="dk-colhdr" style="background:' + (DK_TONE[col.stage] || 'transparent') + ';border-radius:var(--radius-lg) var(--radius-lg) 0 0">' +
        '<div class="dk-colname">' + esc(col.label) + ' <span class="dk-cnt">' + num(total) + '</span>' +
          (Number(col.stale_count) > 0
            ? ' <span class="dk-cnt" style="color:var(--danger)" title="Сделок без движения">⏳ ' +
              num(col.stale_count) + '</span>' : '') +
          '<button class="dk-add icon-tap" aria-label="Добавить сделку в «' + esc(col.label) + '»" ' +
            'onclick="dkAddToStage(\'' + esc(col.stage) + '\')">＋</button></div>' +
        '<div class="dk-sum">' + _dkMoney(col.by_currency) + '</div>' +
      '</div>' +
      '<div class="dk-cards">' +
        (cards.length + deals.length ? cards.map(c => _dkCard(c)).join('') + deals.map(d => _dkDealCard(d)).join('')
               : '<div class="dk-empty">' + (shown && _dkFiltering() ? 'Не подходит под отбор' : 'Пусто') + '</div>') +
        ((col.has_more || col.deals_has_more) ? '<button class="btn btn-s" style="width:100%" onclick="dkMore(\'' + esc(col.stage) + '\')">' +
          'Показать ещё · ' + num(shown) + ' из ' + num(total) + '</button>' : '') +
      '</div>' +
    '</div>';
  }).join('') + '</div>' +
  // Аналитика воронки — по кнопке, а не сразу: доска нужна каждый день,
  // отчёт — когда владелец разбирается, где теряются сделки. Рядом — быстрый
  // текстовый отчёт в буфер (как в «Пересечениях» и «Плане роста»): переслать
  // партнёру или вставить в заметку, не открывая аналитику.
  '<div style="display:flex;gap:8px;padding:0 16px 8px">' +
    '<button class="btn btn-s" style="flex:2" onclick="dkAnalytics(' + (_DK_AN_DAYS) + ')">📈 Аналитика воронки</button>' +
    '<button class="btn btn-s" style="flex:1" onclick="dkCopyReport()">📋 Отчёт</button>' +
  '</div>' +
  // Доска файлом: отчёт в буфер — это итоги по этапам, а в таблице нужны
  // сами карточки. Файл собирает сервер ПОД ТЕМ ЖЕ отбором, поэтому ссылка
  // несёт и «без движения», и строку поиска.
  '<div style="padding:0 16px 16px"><button class="btn btn-s" style="width:100%" ' +
    'onclick="dkBoardCsv()">⬇️ Доска файлом (CSV)</button></div>' +
  '<div id="dkAn"></div>';
}

// Текстовый отчёт по воронке: по стадиям — число сделок и суммы по валютам
// (by_currency — серверный итог по стадии, тот же, что в шапке колонки),
// плюс итоги «в работе» и «выиграно». Суммы НЕ складываем между валютами
// (CLAUDE.md: рубли с долларами — красивое неверное число).
// Доска уходит файлом под ТЕМ ЖЕ отбором, что на экране: иначе владелец
// ищет «Иванов», забирает файл и получает всю воронку. Значения стоят на
// постоянных местах — ссылка не собирается по условию.
function dkBoardCsv() {
  return openTicketLink('/api/miniapp/crm/board.csv?stale=' + (_DK_STALE ? '1' : '0')
    + '&due=' + (_DK_DUE ? '1' : '0')
    + '&q=' + encodeURIComponent(_DK_Q),
  '✅ Файл доски сделок открывается…');
}

function dkReportText() {
  if (!_DK) return '';
  const cols = _DK.columns || [];
  const money = byCur => _dkMoney(byCur, true);
  const lines = ['Воронка сделок:'];
  const openCur = {};
  cols.forEach(function (col) {
    const n = _dkCount(col);
    const sum = money(col.by_currency);
    lines.push('• ' + col.label + ': ' + n + (sum ? ' · ' + sum : ''));
    if (col.stage !== 'won' && col.stage !== 'lost') {
      Object.entries(col.by_currency || {}).forEach(function (p) {
        if (Number(p[1]) > 0) openCur[p[0]] = (openCur[p[0]] || 0) + Number(p[1]);
      });
    }
  });
  const openN = cols.filter(function (c) { return c.stage !== 'won' && c.stage !== 'lost'; })
    .reduce(function (s, c) { return s + _dkCount(c); }, 0);
  const openSum = money(openCur);
  lines.push('');
  lines.push('В работе: ' + openN + (openSum ? ' · ' + openSum : ''));
  const wonCol = cols.find(function (c) { return c.stage === 'won'; });
  if (wonCol) {
    const wonSum = money(wonCol.by_currency);
    lines.push('Выиграно: ' + _dkCount(wonCol) + (wonSum ? ' · ' + wonSum : ''));
  }
  return lines.join('\n');
}

function dkCopyReport() {
  const text = dkReportText();
  if (!text) { toast('Пусто'); return; }
  copyToClipboard(text, '📋 Отчёт по воронке скопирован');
}

// ── Аналитика воронки (GET /api/miniapp/crm/funnel_analytics) ───────────────
// Конверсия между стадиями, время в стадии, доля выигранных с интервалом,
// застрявшие сделки и прогноз выручки. Все числа и пороги считает сервер
// (services/crm_funnel_analytics.py); экран только показывает и называет,
// где данных мало.
let _DK_AN_DAYS = 90;

// Застрявшая сделка может лежать за пределами загруженной страницы колонки:
// карточку клиента открываем напрямую, простую сделку — если она на доске.
function dkOpenStuck(kind, key) {
  if (kind === 'contact' && DK_UUID.test(key)) { openContactDetail(key); return; }
  const id = parseInt(key, 10);
  if (kind === 'deal' && id > 0) {
    if (_dkFindDeal(id)) { dkOpenDeal(id); return; }
    toast('Сделка в колонке «' + _dkLabel((_DK_STUCK_STAGE[key] || '')) + '» — нажмите «Показать ещё»');
  }
}
let _DK_STUCK_STAGE = {};

function _dkPct(v) { return v == null ? '—' : Math.round(Number(v) * 100) + '%'; }
function _dkDays(v) { return v == null ? '—' : (Number(v) < 1 ? 'меньше дня' : num(Math.round(Number(v))) + ' дн'); }

async function dkAnalytics(days) {
  _DK_AN_DAYS = days || 90;
  const box = document.getElementById('dkAn');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let a;
  try {
    a = await api('/api/miniapp/crm/funnel_analytics?days=' + _DK_AN_DAYS);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'dkAnalytics(' + _DK_AN_DAYS + ')');
    return;
  }
  const chips = [30, 90, 180, 365].map(function (d) {
    return '<div class="chip' + (d === _DK_AN_DAYS ? ' on' : '') + '" role="button" tabindex="0" onclick="dkAnalytics(' + d + ')">' +
      num(d) + ' дн</div>';
  }).join('');
  let h = '<div class="sec-hdr" style="padding:4px 16px">📈 Аналитика воронки</div>' +
    '<div class="filter-chips" style="padding:0 16px 8px">' + chips + '</div>';
  if (a.history_since) {
    h += '<div class="field-note" style="padding:0 16px 8px">История переходов ведётся с ' +
      esc(dt(a.history_since,'d')) +
      '. Время в стадиях для более ранних сделок неизвестно и в расчёт не входит.</div>';
  } else {
    h += '<div class="field-note" style="padding:0 16px 8px">История переходов только начала вестись: ' +
      'время в стадиях и «застрявшие» появятся после первых смен стадий.</div>';
  }
  const won = a.won || 0, lost = a.lost || 0;
  const ci = a.win_rate_ci ? ' (' + _dkPct(a.win_rate_ci[0]) + '–' + _dkPct(a.win_rate_ci[1]) + ')' : '';
  h += '<div class="kpi-row">' +
    '<div class="kpi-card"><div class="kpi-val">' + _dkPct(a.win_rate) + '</div><div class="kpi-lbl">Выиграно' +
      (won + lost ? ' · ' + num(won) + ' из ' + num(won + lost) : '') + '</div></div>' +
    '<div class="kpi-card"><div class="kpi-val">' + _dkDays(a.cycle_days_median) + '</div><div class="kpi-lbl">До оплаты (медиана)</div></div>' +
    '<div class="kpi-card"><div class="kpi-val" style="' + (a.stuck_total ? 'color:var(--orange)' : '') + '">' +
      num(a.stuck_total || 0) + '</div><div class="kpi-lbl">Застряли</div></div>' +
  '</div>';
  if (ci) h += '<div class="field-note" style="padding:0 16px 8px">Доля выигранных с 95% интервалом: ' +
    _dkPct(a.win_rate) + esc(ci) + '. Чем меньше закрытых сделок, тем шире интервал.</div>';
  // Конверсия и время в стадии
  h += '<div style="padding:0 16px 8px">';
  (a.stages || []).forEach(function (s) {
    const bar = a.cohort ? Math.round(100 * s.reached / a.cohort) : 0;
    h += '<div class="li" style="margin-bottom:6px;display:block">' +
      '<div style="display:flex;justify-content:space-between;font-size:var(--fs-md);font-weight:600">' +
        '<span>' + esc(s.label) + '</span><span>' + num(s.reached) + '</span></div>' +
      '<div style="height:6px;background:var(--bg-input);border-radius:3px;margin:5px 0">' +
        '<div style="height:6px;width:' + bar + '%;background:var(--accent);border-radius:3px"></div></div>' +
      '<div class="li-sub">' +
        (s.to_next != null ? 'дальше проходит ' + _dkPct(s.to_next) : '') +
        (s.win_probability != null ? ' · выигрывается ' + _dkPct(s.win_probability) : '') +
        (s.days_median != null ? ' · в стадии обычно ' + _dkDays(s.days_median) : '') +
      '</div></div>';
  });
  h += '</div>';
  // Прогноз
  const fc = Object.entries(a.forecast_by_currency || {}).filter(function (p) { return Number(p[1]) > 0; });
  if (fc.length) {
    const pipe = a.pipeline_by_currency || {};
    h += '<div class="sec-hdr" style="padding:4px 16px">💰 Прогноз по сделкам в работе</div><div style="padding:0 16px 8px">' +
      fc.map(function (p) {
        return '<div class="li-sub">' + num(Math.round(p[1])) + ' ' + esc(p[0]) + ' из ' +
          num(Math.round(pipe[p[0]] || 0)) + ' ' + esc(p[0]) + ' в работе</div>';
      }).join('') +
      '<div class="field-note" style="padding-top:4px">Сумма каждой сделки умножена на долю выигранных из её стадии — по вашей истории, а не по шаблону.</div></div>';
  }
  // Застрявшие
  _DK_STUCK_STAGE = {};
  (a.stuck || []).forEach(function (x) { _DK_STUCK_STAGE[x.deal_key] = x.stage; });
  if ((a.stuck || []).length) {
    h += '<div class="sec-hdr" style="padding:4px 16px">⏳ Застряли</div><div style="padding:0 16px 16px">' +
      a.stuck.map(function (x) {
        const open = x.deal_kind === 'contact' && DK_UUID.test(x.deal_key)
          ? 'dkOpenStuck(\'contact\',\'' + x.deal_key + '\')'
          : (x.deal_kind === 'deal' && /^\d+$/.test(x.deal_key) ? 'dkOpenStuck(\'deal\',\'' + x.deal_key + '\')' : '');
        return '<div class="li" style="margin-bottom:6px"' + (open ? ' role="button" tabindex="0" onclick="' + open + '"' : '') + '>' +
          '<div class="li-body"><div class="li-name">' + esc(x.name || 'Без имени') + '</div>' +
          '<div class="li-sub">' + esc(x.stage_label || x.stage) + ' · ' + _dkDays(x.days) +
            ' (обычно до ' + _dkDays(x.limit_days) + (x.threshold_own ? '' : ', порог по умолчанию') + ')' +
            (x.value ? ' · ' + num(Math.round(x.value)) + ' ' + esc(x.currency) : '') + '</div></div></div>';
      }).join('') +
      (a.stuck_total > a.stuck.length ? '<div class="field-note">Показаны ' + num(a.stuck.length) + ' из ' + num(a.stuck_total) + '</div>' : '') +
      '</div>';
  }
  // Разбор причин проигрыша и ниже — динамика, потери по стадиям, источники.
  h += '<div id="dkLossBox"></div><div id="dkIns"></div>';
  box.innerHTML = h;
  dkLossBreakdown(_DK_AN_DAYS);
  dkInsights(_DK_AN_DAYS);
}

// «Показать ещё» в колонке добирает оба вида карточек: у контактов и у
// простых сделок своё смещение, и каждая половина листается до своего конца.
async function dkMore(stage) {
  const col = (_DK && _DK.columns || []).find(function (c) { return c.stage === stage; });
  if (!col) return;
  const per = _DK.per_stage || 30;
  try {
    const [d, dd] = await Promise.all([
      // Добор колонки идёт ПОД ТЕМ ЖЕ поиском: иначе «Показать ещё» выводило
      // бы из-под отбора, и это читалось бы как «поиск сбился».
      col.has_more ? api('/api/miniapp/crm/board?stage=' + encodeURIComponent(stage) +
        '&offset=' + col.cards.length + '&limit=' + per
        + '&q=' + encodeURIComponent(_DK_Q)) : null,
      col.deals_has_more ? api('/api/miniapp/crm/deals?stage=' + encodeURIComponent(stage) +
        '&offset=' + (col.deals || []).length + '&limit=' + per) : null,
    ]);
    if (d) {
      const seen = {};
      col.cards.forEach(function (c) { seen[c.contact_id] = 1; });
      (d.cards || []).forEach(function (c) { if (!seen[c.contact_id]) col.cards.push(c); });
      col.count = d.total != null ? d.total : col.count;
      col.has_more = !!d.has_more;
    }
    if (dd) {
      col.deals = col.deals || [];
      const seenD = {};
      col.deals.forEach(function (x) { seenD[x.deal_id] = 1; });
      (dd.deals || []).forEach(function (x) { if (!seenD[x.deal_id]) col.deals.push(x); });
      col.deal_count = dd.total != null ? dd.total : col.deal_count;
      col.deals_has_more = !!(dd.page && dd.page.has_more);
    }
    _dkRender();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось загрузить'));
  }
}

function _dkFind(cid) {
  for (const col of (_DK && _DK.columns) || []) {
    const i = col.cards.findIndex(function (c) { return c.contact_id === cid; });
    if (i >= 0) return {col: col, i: i, card: col.cards[i]};
  }
  return null;
}

function _dkStages(stage, move) {
  return (_DK.columns || []).map(function (col) {
    const cur = col.stage === stage;
    return '<button class="btn ' + (cur ? 'btn-p' : 'btn-s') + ' dk-stagebtn"' + (cur ? ' disabled' : '') +
      ' onclick="closeModal(\'mo-dk-card\');' + move + '\'' + esc(col.stage) + '\')">' +
      (cur ? '✓ ' : '→ ') + esc(col.label) + '</button>';
  }).join('');
}

function dkOpenCard(cid) {
  if (!DK_UUID.test(cid) || _DK_BUSY[cid]) return;
  const f = _dkFind(cid);
  if (!f) return;
  const c = f.card;
  document.getElementById('dkCardTitle').textContent = c.name;
  const stages = _dkStages(c.stage, "dkMove('" + cid + "',");
  // Сумму сделки раньше можно было задать только внутри карточки контакта
  // (CRM → «Сумма сделки»). На доску, где владелец и работает со сделками
  // каждый день, она не редактировалась — только показывалась. Правим прямо
  // здесь: тот же эндпойнт и тот же список валют, что в карточке контакта
  // (crmCurrencyOptions объявлен в index.html).
  document.getElementById('dkCardBody').innerHTML =
    '<button class="btn btn-p" style="width:100%;margin-bottom:12px" ' +
      'onclick="closeModal(\'mo-dk-card\');openContactDetail(\'' + cid + '\')">👤 Открыть карточку клиента</button>' +
    '<form onsubmit="event.preventDefault();dkSaveCardValue(\'' + cid + '\')"><fieldset class="dk-price">' +
      '<label for="dk-card-value">Сумма сделки</label><div>' +
      '<input id="dk-card-value" class="inp" type="number" inputmode="decimal" step="0.01" min="0" required value="' + (Number(c.deal_value) || 0).toFixed(2) + '">' +
      '<select id="dk-card-cur" class="inp" aria-label="Валюта">' + crmCurrencyOptions(c.currency) + '</select></div>' +
      '<button class="btn btn-s">Сохранить сумму</button></fieldset></form>' +
    '<div class="field-note" role="status" id="dkPriceStatus"></div>' +
    '<div style="font-size:var(--fs-sm);font-weight:600;color:var(--hint);margin:0 0 6px">Перевести на стадию</div>' +
    stages;
  showModal('mo-dk-card');
  document.querySelector('#mo-dk-card .modal-x').focus();
}

// Сохранение суммы и валюты прямо с доски. Обновляем по месту: суммы колонки
// считаются по валютам (dk-sum → by_currency), поэтому старую сумму в старой
// валюте вычитаем, новую в новой — прибавляем, иначе шапка колонки соврёт до
// перезагрузки. Эндпойнт тот же, что у карточки контакта.
async function dkSaveCardValue(cid) {
  if (!DK_UUID.test(cid) || _DK_BUSY[cid]) return;
  const vEl = document.getElementById('dk-card-value');
  if (!vEl?.reportValidity()) return;
  const deal_value = vEl.valueAsNumber;
  const currency = document.getElementById('dk-card-cur').value;
  const panel = vEl.closest('fieldset'), status = document.getElementById('dkPriceStatus');
  const modal = document.getElementById('mo-dk-card');
  const current = () => vEl.isConnected && modal.classList.contains('show');
  _DK_BUSY[cid] = panel.disabled = true;
  status.textContent = 'Сохраняем…';
  try {
    await api('/api/miniapp/uch/contacts/' + cid + '/crm', {method: 'POST', body: JSON.stringify({deal_value, currency})});
    const f = _dkFind(cid);
    if (f) {
      const {card, col} = f, oldAmt = Number(card.deal_value) || 0, oldCur = card.currency;
      col.by_currency = col.by_currency || {};
      if (oldAmt) col.by_currency[oldCur] = Math.max(0, (col.by_currency[oldCur] || 0) - oldAmt);
      if (deal_value) col.by_currency[currency] = (col.by_currency[currency] || 0) + deal_value;
      card.deal_value = deal_value;
      card.currency = currency;
      const el = document.getElementById('dk-' + cid), value = el?.querySelector('.dk-val');
      if (value) {
        value.hidden = !deal_value;
        value.textContent = _dkAmount(deal_value) + ' ' + currency;
        el.closest('.dk-col').querySelector('.dk-sum').innerHTML = _dkMoney(col.by_currency);
      }
      el?.classList.remove('busy');
    }
    if (current()) status.textContent = 'Сумма сохранена';
  } catch (e) {
    if (current()) status.textContent = errRu(e, 'Сумма не сохранилась');
  } finally {
    delete _DK_BUSY[cid];
    panel.disabled = false;
    if (current() && document.activeElement === document.body) panel.querySelector('button').focus();
  }
}

// Перенос карточки. Сразу на экране (иначе тап казался бы несработавшим),
// с откатом, если сервер не принял: доска не должна показывать то, чего нет.
async function dkMove(cid, stage) {
  if (!DK_UUID.test(cid) || _DK_BUSY[cid]) return;
  const f = _dkFind(cid);
  if (!f || f.card.stage === stage) return;
  const to = (_DK.columns || []).find(function (c) { return c.stage === stage; });
  if (!to) return;
  const from = f.col, card = f.card, prevStage = card.stage;
  const amount = Number(card.deal_value) || 0, cur = card.currency;
  const shift = function (src, dst) {
    src.cards = src.cards.filter(function (c) { return c.contact_id !== cid; });
    src.count = Math.max(0, src.count - 1);
    dst.cards.unshift(card);
    dst.count += 1;
    if (amount) {
      src.by_currency = src.by_currency || {}; dst.by_currency = dst.by_currency || {};
      src.by_currency[cur] = Math.max(0, (src.by_currency[cur] || 0) - amount);
      dst.by_currency[cur] = (dst.by_currency[cur] || 0) + amount;
    }
    src.has_more = src.count > src.cards.length;
  };
  card.stage = stage;
  shift(from, to);
  _DK_BUSY[cid] = 1;
  _dkRender();
  try {
    await api('/api/miniapp/uch/contacts/' + cid + '/crm', {method: 'POST', body: JSON.stringify({stage: stage})});
    try { tg.HapticFeedback?.notificationOccurred(stage === 'lost' ? 'warning' : 'success'); } catch (_) {}
    toast((stage === 'won' ? '🎉 ' : '✅ ') + card.name + ' → ' + to.label);
    // Вопрос о причине — только после удавшегося перевода: иначе он спросил бы
    // о проигрыше, которого нет.
    if (stage === 'lost') _dkAskLoss('contact', cid, card.name);
  } catch (e) {
    card.stage = prevStage;
    shift(to, from);
    try { tg.HapticFeedback?.notificationOccurred('error'); } catch (_) {}
    toast('⚠️ ' + errRu(e, 'Стадия не сохранилась'));
  } finally {
    delete _DK_BUSY[cid];
    _dkRender();
  }
}

// ── Простые сделки на доске ────────────────────────────────────────────────────

function _dkFindDeal(id) {
  for (const col of (_DK && _DK.columns) || []) {
    const i = (col.deals || []).findIndex(function (d) { return d.deal_id === id; });
    if (i >= 0) return {col: col, i: i, deal: col.deals[i]};
  }
  return null;
}

// Напоминание по сделке прямо в её окне: доска показывала «без движения» и
// давала написать, но назначить возврат было нечем. Срок уходит в UTC-ISO:
// наивная локальная строка легла бы как UTC и сдвинула срок на пояс.
function _dkRemindHtml(id, d) {
  const cur = d.next_reminder_at
    ? '<div style="font-size:var(--fs-md);margin:0 0 6px">⏰ ' + esc(dt(d.next_reminder_at)) +
      (d.next_reminder_text ? ' · ' + esc(d.next_reminder_text) : '') + '</div>'
    : '';
  return '<div style="margin-top:12px">' +
    '<div style="font-size:var(--fs-sm);font-weight:600;color:var(--hint);margin:0 0 6px">Напоминание</div>' +
    cur +
    '<input id="dkRemindAt" class="inp" type="datetime-local" style="width:100%" value="' +
      (d.next_reminder_at ? esc(toLocalInput(new Date(d.next_reminder_at))) : '') + '">' +
    '<input id="dkRemindText" class="inp" type="text" maxlength="300" style="width:100%;margin-top:6px" ' +
      'placeholder="О чём напомнить" value="' + esc(d.next_reminder_text || '') + '">' +
    '<div class="preset-row" style="margin-top:6px">' +
      '<span class="chip" role="button" tabindex="0" onclick="dkRemindIn(1)">Завтра 10:00</span> ' +
      '<span class="chip" role="button" tabindex="0" onclick="dkRemindIn(3)">Через 3 дня</span> ' +
      '<span class="chip" role="button" tabindex="0" onclick="dkRemindIn(7)">Через неделю</span>' +
    '</div>' +
    '<button class="btn btn-s" style="width:100%;margin-top:6px" onclick="dkSaveRemind(' + id + ')">' +
      '⏰ Напомнить</button>' +
    (d.next_reminder_at ? '<button class="btn btn-s" style="width:100%;margin-top:6px" ' +
      'onclick="dkDropRemind(' + id + ')">Снять напоминание</button>' : '') +
  '</div>';
}

// Разбор причин за тот же период, что и аналитика. Отдельным запросом: доска
// не должна ждать его, а пустой разбор — честно говорить, что причин пока нет.
async function dkLossBreakdown(days) {
  const box = document.getElementById('dkLossBox');
  if (!box) return;
  let d;
  try {
    d = await api('/api/miniapp/crm/loss_reasons?days=' + Number(days || 90));
  } catch (e) {
    box.innerHTML = '<div class="field-note" style="padding:0 16px 8px">' +
      'Разбор причин не загрузился: ' + esc(errRu(e, 'попробуйте обновить')) + '</div>';
    return;
  }
  if (!d || !d.lost_total) {
    box.innerHTML = '<div class="sec-hdr" style="padding:4px 16px">😔 Почему проигрываем</div>' +
      '<div class="field-note" style="padding:0 16px 8px">За период проигранных сделок нет.</div>';
    return;
  }
  const top = (d.items || [])[0] || {};
  box.innerHTML = '<div class="sec-hdr" style="padding:4px 16px">😔 Почему проигрываем</div>' +
    '<div style="padding:0 16px 8px">' +
    (d.items || []).map(function (it) {
      const pct = d.lost_total ? Math.round(100 * it.count / d.lost_total) : 0;
      const label = it.reason ? it.reason : (it.label || 'Причина не указана');
      return '<div class="li" style="margin-bottom:6px;display:block">' +
        '<div style="display:flex;justify-content:space-between;font-size:var(--fs-md);font-weight:600">' +
          '<span' + (it.reason ? '' : ' style="color:var(--hint)"') + '>' + esc(label) + '</span>' +
          '<span>' + num(it.count) + '</span></div>' +
        '<div style="height:6px;background:var(--bg-input);border-radius:3px;margin:5px 0">' +
          '<div style="height:6px;width:' + pct + '%;background:var(--orange);border-radius:3px"></div></div>' +
        '</div>';
    }).join('') +
    '<div class="field-note" style="padding-top:4px">Причину указали ' + num(d.named || 0) +
      ' из ' + num(d.lost_total) + ' проигранных' +
      (top.reason ? '. Чаще всего — «' + esc(top.reason) + '»' : '') + '.</div>' +
    '</div>';
}

// ── Почему проиграли ──────────────────────────────────────────────────────────
// Сделку закрывали одним движением, и доска говорила «3 из 10» — а почему ушли
// семеро, не знал никто. Спрашиваем ПОСЛЕ перевода: вопрос не должен держать
// карточку, а отказ отвечать — возвращать её назад. Причина необязательна,
// «не указана» честно считается отдельной строкой разбора.
var _DK_LOSS_PRESETS = ['Дорого', 'Выбрали другого', 'Не сейчас',
                        'Перестал отвечать', 'Не наш клиент'];

function _dkAskLoss(kind, key, name) {
  const t = document.getElementById('dkCardTitle');
  const b = document.getElementById('dkCardBody');
  if (!t || !b) return;
  t.textContent = '😔 Почему проиграли?';
  b.innerHTML =
    '<div style="font-size:var(--fs-md);margin:0 0 8px">' + esc(name || 'Сделка') +
      ' → Проиграно.</div>' +
    '<div class="preset-row" style="margin-bottom:6px">' +
      _DK_LOSS_PRESETS.map(function (r) {
        return '<span class="chip" role="button" tabindex="0" onclick="dkPickLoss(this)">' +
          esc(r) + '</span>';
      }).join(' ') +
    '</div>' +
    '<input id="dkLossWhy" class="inp" type="text" maxlength="120" style="width:100%" ' +
      'placeholder="Или своими словами">' +
    '<button class="btn btn-s" style="width:100%;margin-top:8px" ' +
      'onclick="dkSaveLoss(\'' + esc(kind) + '\',\'' + esc(String(key)) + '\')">Сохранить причину</button>' +
    '<button class="btn btn-s btn-ghost" style="width:100%;margin-top:6px" ' +
      'onclick="closeModal(\'mo-dk-card\')">Пропустить</button>' +
    '<div class="field-note" style="padding-top:6px">Причина нужна не для отчёта: ' +
      '«дорого» лечится рассрочкой, «выбрали другого» — сравнением, ' +
      '«не сейчас» — возвратом через месяц. Это три разных решения.</div>';
  showModal('mo-dk-card');
  const el = document.getElementById('dkLossWhy');
  if (el) el.focus();
}

function dkPickLoss(chip) {
  const el = document.getElementById('dkLossWhy');
  if (el && chip) { el.value = chip.textContent.trim(); el.focus(); }
}

async function dkSaveLoss(kind, key) {
  const why = ((document.getElementById('dkLossWhy') || {}).value || '').trim();
  if (!why) { toast('⚠️ Напишите причину или пропустите вопрос'); return; }
  const url = kind === 'deal'
    ? '/api/miniapp/crm/deal/' + Number(key) + '/lost_reason'
    : '/api/miniapp/uch/contacts/' + encodeURIComponent(key) + '/crm/lost_reason';
  try {
    await api(url, {method: 'PUT', body: JSON.stringify({reason: why})});
    toast('✅ Причина сохранена');
    closeModal('mo-dk-card');
  } catch (e) {
    // Окно остаётся открытым: причина не сохранена, и это должно быть видно
    // там же, где её писали.
    toast('⚠️ ' + errRu(e, 'Причина не сохранилась'));
  }
}

function dkRemindIn(days) {
  const el = document.getElementById('dkRemindAt');
  if (!el) return;
  const d = new Date();
  d.setDate(d.getDate() + Number(days || 1));
  d.setHours(10, 0, 0, 0);
  el.value = toLocalInput(d);
}

async function dkSaveRemind(id) {
  const at = (document.getElementById('dkRemindAt') || {}).value || '';
  const text = ((document.getElementById('dkRemindText') || {}).value || '').trim();
  if (!at) { toast('⚠️ Укажите дату и время'); return; }
  return _dkPutRemind(id, localToUtcIso(at), text, '⏰ Напомню в срок');
}

function dkDropRemind(id) {
  return _dkPutRemind(id, '', '', '⏰ Напоминание снято');
}

async function _dkPutRemind(id, at, text, okMsg) {
  try {
    await api('/api/miniapp/crm/deal/' + Number(id) + '/reminder',
      {method: 'PUT', body: JSON.stringify({remind_at: at, text: text})});
    toast('✅ ' + okMsg);
    closeModal('mo-dk-card');
    return loadDealsBoard();
  } catch (e) {
    // Окно остаётся открытым: срок не сохранён, и человек должен это видеть
    // там же, где его ставил.
    toast('⚠️ ' + errRu(e, 'Напоминание не сохранилось'));
  }
}

function dkOpenDeal(id) {
  id = parseInt(id, 10);
  const f = _dkFindDeal(id);
  if (!f) return;
  const d = f.deal;
  document.getElementById('dkCardTitle').textContent = '💼 ' + d.title;
  const facts = [
    d.contact ? '👤 ' + esc(d.contact) : '',
    d.value ? '💰 ' + _dkAmount(d.value) + ' ' + esc(d.currency) : '',
    d.notes ? '📝 ' + esc(d.notes) : '',
  ].filter(Boolean).map(function (x) { return '<div style="font-size:var(--fs-md);margin:0 0 4px">' + x + '</div>'; }).join('');
  const stages = _dkStages(d.stage, 'dkMoveDeal(' + id + ',');
  document.getElementById('dkCardBody').innerHTML =
    (facts ? '<div style="margin:0 0 12px">' + facts + '</div>' : '') +
    '<div style="font-size:var(--fs-sm);font-weight:600;color:var(--hint);margin:0 0 6px">Перевести на стадию</div>' +
    stages +
    _dkRemindHtml(id, d) +
    '<button class="btn btn-s" style="width:100%;margin-top:6px" onclick="dkEditDeal(' + id + ')">✏️ Изменить</button>' +
    '<button class="btn btn-d" style="width:100%;margin-top:6px" onclick="dkDeleteDeal(' + id + ', this)">🗑 Удалить сделку</button>' +
    '<div id="dkHist" data-deal="' + id + '" style="margin-top:12px"></div>';
  showModal('mo-dk-card');
  document.querySelector('#mo-dk-card .modal-x').focus();
  dkDealHistory(id);
}

// История сделки (crm_activity) — та же, что в боте: создание, смена стадии
// и заметки. note — добавить заметку из поля и перечитать историю. Ответ
// рисуется, только если окно всё ещё открыто на этой же сделке.
async function dkDealHistory(id, note) {
  const box = document.getElementById('dkHist');
  const here = function () { return box.isConnected && box.dataset.deal === String(id); };
  if (!here() || box.dataset.busy) return;
  const field = document.getElementById('dkHistNote');
  const text = note ? (field?.value || '').trim() : '';
  if (note && !text) return;
  box.dataset.busy = '1';
  try {
    if (note) await api('/api/miniapp/crm/deal/' + id + '/note', {method: 'POST', body: JSON.stringify({note: text})});
    const d = await api('/api/miniapp/crm/deal/' + id + '/activity');
    if (!here()) return;
    box.innerHTML = '<div style="font-size:var(--fs-sm);font-weight:600;color:var(--hint);margin:0 0 6px">История</div>' +
      ((d.items || []).map(function (a) {
        return '<div style="font-size:var(--fs-md);margin:0 0 6px"><span style="color:var(--hint)">' +
          esc(String(a.created_at || '').slice(0, 16).replace('T', ' ')) + '</span> ' + esc(a.note) + '</div>';
      }).join('') || '<div class="field-note">Пока пусто</div>') +
      (d.has_more ? '<div class="field-note">Показаны 50 последних из ' + num(d.total) + '</div>' : '') +
      '<textarea id="dkHistNote" class="inp" rows="2" maxlength="500" placeholder="Заметка к сделке"></textarea>' +
      '<button class="btn btn-s" style="width:100%;margin-top:6px" onclick="dkDealHistory(' + id + ',1)">Добавить заметку</button>';
  } catch (e) {
    if (!here()) return;
    if (note) toast('⚠️ ' + errRu(e, 'Заметка не сохранилась'));
    else box.innerHTML = '<div class="field-note">' + esc(errRu(e, 'Историю не удалось загрузить')) + '</div>';
  } finally {
    delete box.dataset.busy;
  }
}

// «+» в шапке колонки: новая сделка сразу в стадии этой колонки, а не в
// «Лид» с последующим переносом. «Выиграно»/«Проиграно» тоже можно — иногда
// сделку заводят уже закрытой, задним числом.
function dkAddToStage(stage) {
  openDealModal(null, stage);
}

// Правка простой сделки: та же форма, что у создания, с её значениями.
function dkEditDeal(id) {
  const f = _dkFindDeal(parseInt(id, 10));
  if (!f) return;
  closeModal('mo-dk-card');
  openDealModal(f.deal);
}

// Перенос простой сделки — та же дверь, что у бота и коннекторов
// (PUT /crm/deal/{id}/stage → db.move_crm_deal_stage: событие для сценариев).
async function dkMoveDeal(id, stage) {
  id = parseInt(id, 10);
  const key = 'd' + id;
  if (!(id > 0) || _DK_BUSY[key]) return;
  const f = _dkFindDeal(id);
  if (!f || f.deal.stage === stage) return;
  const to = (_DK.columns || []).find(function (c) { return c.stage === stage; });
  if (!to) return;
  const from = f.col, deal = f.deal, prevStage = deal.stage;
  const amount = Number(deal.value) || 0, cur = deal.currency;
  const shift = function (src, dst) {
    src.deals = (src.deals || []).filter(function (x) { return x.deal_id !== id; });
    src.deal_count = Math.max(0, (src.deal_count || 0) - 1);
    dst.deals = dst.deals || [];
    dst.deals.unshift(deal);
    dst.deal_count = (dst.deal_count || 0) + 1;
    if (amount) {
      src.by_currency = src.by_currency || {}; dst.by_currency = dst.by_currency || {};
      src.by_currency[cur] = Math.max(0, (src.by_currency[cur] || 0) - amount);
      dst.by_currency[cur] = (dst.by_currency[cur] || 0) + amount;
    }
    src.deals_has_more = src.deal_count > src.deals.length;
  };
  deal.stage = stage;
  shift(from, to);
  _DK_BUSY[key] = 1;
  _dkRender();
  try {
    await api('/api/miniapp/crm/deal/' + id + '/stage', {method: 'PUT', body: JSON.stringify({stage: stage})});
    try { tg.HapticFeedback?.notificationOccurred(stage === 'lost' ? 'warning' : 'success'); } catch (_) {}
    toast((stage === 'won' ? '🎉 ' : '✅ ') + deal.title + ' → ' + to.label);
    if (stage === 'lost') _dkAskLoss('deal', id, deal.title);
  } catch (e) {
    deal.stage = prevStage;
    shift(to, from);
    try { tg.HapticFeedback?.notificationOccurred('error'); } catch (_) {}
    toast('⚠️ ' + errRu(e, 'Стадия не сохранилась'));
  } finally {
    delete _DK_BUSY[key];
    _dkRender();
  }
}

async function dkDeleteDeal(id, el) {
  id = parseInt(id, 10);
  if (!(id > 0)) return;
  if (!await confirmDelete('Удалить сделку', el)) return;
  try {
    await api('/api/miniapp/crm/deal/' + id, {method: 'DELETE'});
    closeModal('mo-dk-card');
    toast('✅ Сделка удалена');
    loadDealsBoard();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось удалить'));
  }
}

// ── Аналитика продаж (GET /api/miniapp/crm/sales_insights) под аналитикой воронки (#dkIns, то же окно): сравнение с
// прошлым периодом, где теряем, аккаунты-источники, брошенные сделки.
// Всё считает сервер (services/crm_sales_insights.py). Код ужат и живёт в этом
// же файле, а не в своём: весь мини-апп стоит у потолка размера
// (tests/test_miniapp_minify.py), и общий словарь gzip экономит ~0,7 КБ.


// Изменение к прошлому периоду; pp — в процентных пунктах.
function _ciD(v, pp) {
  if (v == null) return '';
  const p = Math.round(v * 100);
  return ' <small style="color:var(' + (p > 0 ? '--green' : p < 0 ? '--orange' : '--hint') + ')">' +
    (p > 0 ? '+' : p < 0 ? '−' : '±') + Math.abs(p) + (pp ? ' п.п.' : '%') + '</small>';
}

function _ciRow(name, sub, open) {
  return '<div class="li" style="margin-bottom:6px"' + (open ? ' role="button" tabindex="0" onclick="' + open + '"' : '') +
    '><div class="li-body"><div class="li-name">' + name + '</div><div class="li-sub">' + sub + '</div></div></div>';
}

function _ciSec(t, body, note) {
  return '<div class="sec-hdr" style="padding:4px 16px">' + t + '</div><div style="padding:0 16px 8px">' + body +
    (note ? '<div class="field-note">' + note + '</div>' : '') + '</div>';
}

async function dkInsights(days) {
  const box = document.getElementById('dkIns');
  if (!box) return;
  let a;
  try {
    a = await api('/api/miniapp/crm/sales_insights?days=' + days);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'dkInsights(' + days + ')');
    return;
  }
  const p = a.period, b = a.previous, c = a.compare;
  const kpi = function (v, d, l) {
    return '<div class="kpi-card"><div class="kpi-val">' + v + d + '</div><div class="kpi-lbl">' + l + '</div></div>';
  };
  let h = '<div class="sec-hdr" style="padding:4px 16px">📊 К прошлым ' + num(a.window_days) + ' дн</div><div class="kpi-row">' +
    kpi(num(p.new), _ciD(c.new), 'Новых · было ' + num(b.new)) +
    kpi(num(p.won), _ciD(c.won), 'Выиграно · было ' + num(b.won)) +
    kpi(_dkPct(p.win_rate), _ciD(c.win_rate_pp, 1), 'Доля выигранных · была ' + _dkPct(b.win_rate)) + '</div>';
  const rev = Object.keys(Object.assign({}, p.won_by_currency, b.won_by_currency));
  if (rev.length) {
    h += '<div style="padding:0 16px 8px">' + rev.map(function (k) {
      return '<div class="li-sub">Выручка: ' + num(Math.round(p.won_by_currency[k] || 0)) + ' ' + esc(k) +
        _ciD(c.won_by_currency[k]) + ' · было ' + num(Math.round(b.won_by_currency[k] || 0)) + '</div>';
    }).join('') + '</div>';
  }
  if (a.losses.length) {
    h += _ciSec('💔 Где теряем сделки', a.losses.map(function (r) {
      return _ciRow(esc(r.label) + ' · ' + _dkPct(r.share), num(r.count) + ' сделок' +
        (_dkMoney(r.value_by_currency) ? ' · упущено ' + _dkMoney(r.value_by_currency) : ''));
    }).join(''), a.worst_loss_label ? 'Чаще всего теряем на стадии «' + esc(a.worst_loss_label) + '».' : '');
  }
  if (a.sources.length) {
    h += _ciSec('📡 Какие аккаунты приносят сделки', a.sources.map(function (s) {
      return _ciRow(esc(s.label), 'Сделок ' + num(s.leads) + ' · выиграно ' + num(s.won) +
        (s.win_rate != null ? ' · ' + _dkPct(s.win_rate) : '') + (s.open ? ' · в работе ' + num(s.open) : '') +
        (_dkMoney(s.won_by_currency) ? ' · ' + _dkMoney(s.won_by_currency) : ''));
    }).join(''), 'По аккаунту, нашедшему клиента первым.');
  }
  if (a.neglected.length) {
    h += _ciSec('🕸 Без следующего шага', a.neglected.map(function (x) {
      const k = x.deal_key;
      const open = (x.deal_kind === 'contact' && DK_UUID.test(k)) || (x.deal_kind === 'deal' && /^\d+$/.test(k))
        ? 'dkOpenStuck(\'' + x.deal_kind + '\',\'' + k + '\')' : '';
      return _ciRow(esc(x.name || 'Без имени'), esc(x.stage_label) + ' · без касания ' + _dkDays(x.idle_days) +
        (x.reminder_overdue ? ' · просрочено' : '') +
        (x.value ? ' · ' + num(Math.round(x.value)) + ' ' + esc(x.currency) : ''), open);
    }).join(''), 'Нет касания ' + num(a.neglect_days) + '+ дн и напоминания' +
      (a.neglected_total > a.neglected.length ? ' · показаны ' + num(a.neglected.length) + ' из ' + num(a.neglected_total) : '') + '.');
  }
  box.innerHTML = h;
}

// «Написать» стоит прямо на карточке, и нажатие в три ночи по часам клиента
// будит его уведомлением — а разбуженный клиент отписывается, а не покупает.
// Пояс знаем по часам его собственных сообщений (services/peer_night.py). Про
// того, чьё время не набрали, ключа нет вовсе, и мы молчим: выдуманное «у
// него день» хуже молчания. «День» не показываем — владелец и так пишет днём.
// Реестр «не писать» обходят рассылки и приглашения, а кнопка «Написать» на
// карточке о нём не знала: оператор писал руками тому, кто просил этого не
// делать. Запрета нет — бывает, что человек вернулся сам, — но сказать обязаны.
function _dkQuietHtml(c) {
  if (!c || !c.quiet) return '';
  return ' <span class="dk-night" title="Просил не писать: рассылки его обходят">🚫</span>';
}

function _dkNightHtml(c) {
  if (!c || c.night === undefined || c.night === null || !c.night) return '';
  return ' <span class="dk-night" title="Время узнали по часам его сообщений">🌙</span>';
}
