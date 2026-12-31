// Единые «Входящие»: ответы людей со всех аккаунтов флота, Хранилища,
// релея ботов и ботов-продавцов — одним списком по человеку.
//
// До этого ответ на рассылку было видно только в самом Telegram, открыв ту
// сессию, которой человек ответил. Сервер сводит источники
// (services/unified_inbox.py); экран показывает, кто ждёт ответа, и даёт три
// действия: ответить (через релей бота — где человек писал боту), открыть в
// Telegram и открыть карточку клиента.

let _ibWaiting = false;
let _ibRows = [];
let _ibPeer = null;
// Куда рисуется переписка: экран s-inboxthread (телефон) или правая колонка
// s-inbox-pane (широкий экран). Поля ответа и ИИ ищутся ВНУТРИ него: в DOM
// могут жить оба места сразу, и getElementById взял бы чужое.
let _ibHost = null;
// Поиск по списку: по имени, нику и последнему сообщению. Длинный список
// разговоров иначе листался глазами.
let _ibQuery = '';
let _ibIntent = '';   // отбор по типу входящего: его делает сервер, не экран
let _ibNoCard = false;  // отбор «без карточки клиента»: тоже серверный
// Сколько разговоров в ТЕКУЩЕМ срезе (вкладка «Все» или «Ждут ответа») и
// есть ли ещё страница. Экран писал «Все · 30 000» и показывал сотню: до сто
// первого нельзя было добраться никаким действием, а поиск шёл по той же
// сотне и «ничего не найдено» читалось как «такого человека нет».
let _ibShownTotal = 0;
// Срез по источнику: «покажи тех, кто пишет ботам-продавцам». Источники
// лежали в каждом разговоре и показывались подписью, а отобрать по ним было
// нечем. Числа и слова приходят с сервера — своего словаря источников экран
// не заводит.
let _ibSource = '';
let _ibBySource = null;
let _ibSourceLabels = null;
let _ibHasMore = false;
let _ibLoadingMore = false;
let _ibListEpoch = 0;
let _ibThreadEpoch = 0;
let _ibAiEpoch = 0;
const _ibSending = new Set();
// Последний черновик ИИ — для копирования: в атрибут onclick его класть
// нельзя (tests/test_ui_no_json_in_onclick), да и кавычки бы его порвали.
let _IB_DRAFT = '';
// Номер открытого собеседника — для попытки открыть профиль и для копии
// номера: @username у него нет, и ссылки t.me тоже.
let _IB_PEER_ID = 0;
function _ibListIsCurrent(epoch) {
  return epoch === _ibListEpoch && document.getElementById('s-inbox')?.classList.contains('show');
}
function _ibThreadIsCurrent(epoch) {
  return epoch === _ibThreadEpoch && !!_ibHost?.closest('.screen.show')
    && _ibHost.getClientRects().length > 0;
}
function _ibShowPaused(body, refreshFn) {
  // Do not paint private messages or mark them read off-screen. If the
  // operator returns via Back, offer retry instead of a permanent spinner.
  if (body.isConnected) body.innerHTML = '<div style="padding:16px" role="status">' +
    'Загрузка приостановлена после выхода с экрана. ' +
    '<button class="btn btn-s" type="button" onclick="' + refreshFn + '">Обновить</button></div>';
}
function _ibEl(id) {
  return _ibThreadIsCurrent(_ibThreadEpoch) ? _ibHost.querySelector('#' + id) : null;
}
// Широкий экран: список слева, переписка справа, как в почте и в amoCRM.
// Решение принимается в момент клика: окно могли сузить между открытиями.
function _ibSplit() {
  return document.body.classList.contains('wide');
}


const IB_SRC_ICON = {fleet: '👤', vault: '🗄', bot: '🤖', relay: '🔁'};
// Тип ждущего входящего (services/ai_inbox_assist.label_threads).
const IB_INTENT_ICON = {ready_to_buy: '🔥', price: '💰', complaint: '⚠️', question: '❓'};

function _ibWhen(ts) {
  if (!ts) return '';
  try { return ago(ts); } catch (_) { return ''; }
}

// Счётчик «ждут ответа» на плитке «Входящие»: сколько людей написали и ещё не
// получили ответа. Без него, чтобы узнать, есть ли кому отвечать, надо было
// открыть экран. Плитка с ждущими открывает сразу фильтр ждущих.
var _ibWaitingCount = 0;
let _ibBadgeAt = 0;
async function loadInboxBadge() {
  if (Date.now() - _ibBadgeAt < 60e3) return;   // не чаще раза в минуту
  _ibBadgeAt = Date.now();
  const epoch = _ibListEpoch;
  try {
    const d = await api('/api/miniapp/inbox?waiting=1&limit=1');
    if (epoch !== _ibListEpoch) { _ibBadgeAt = 0; return; }
    _ibWaitingCount = Number(d.waiting || 0);
    txt('m-inbox-cnt', _ibWaitingBadge(_ibWaitingCount, (d.threads || [])[0], d.total));
  } catch (_) { _ibBadgeAt = 0; }
}

// Подпись плитки «Входящие». Одного числа мало: семеро ждущих, где старший
// ждёт с позавчера, и семеро, написавших за час, — это разные дни владельца.
// Запрос идёт за ждущими, а они отсортированы «дольше всех сверху», поэтому
// первый в ответе и есть старший. Нет его времени — приписки нет вовсе.
function _ibWaitingBadge(waiting, oldest, total) {
  if (!waiting) return total ? 'все отвечены' : '';
  const out = '⏳ ' + num(waiting) + ' ждут';
  const at = oldest && oldest.last_at ? Date.parse(oldest.last_at) : 0;
  if (!at || (Date.now() - at) < 24 * 3600 * 1000) return out;
  return out + ' · старший ' + _ibWhen(oldest.last_at);
}

// Вход из подсказки копайлота «N горячих ждут ответа» — сразу фильтр ждущих.
function openInboxWaiting() { return openInbox(true); }

// Срез «дольше суток» внутри ждущих. Отбор делает сервер по ВСЕМ разговорам,
// а не по загруженной сотне: иначе «семеро горят» означало бы «семеро среди
// первой сотни».
var _ibOverdayOnly = false;
function inboxOverday(on) { _ibOverdayOnly = !!on; return openInbox(true); }

// Срез отложенных. Без него отложенный разговор находился только
// пролистыванием всего ящика: «отложил» значило «потерял из виду». Отбирает
// СЕРВЕР по всему ящику, а не экран по загруженной сотне.
var _ibSnoozedOnly = false;
function inboxSnoozed(on) {
  _ibSnoozedOnly = !!on;
  if (_ibSnoozedOnly) { _ibOverdayOnly = false; _ibIntent = ''; }
  return openInbox(_ibSnoozedOnly ? false : undefined);
}

async function openInbox(waiting) {
  _ibTpl = null;   // шаблоны могли поменять на своём экране
  const epoch = ++_ibListEpoch;
  const previousPeer = _ibPeer?.peer_user_id;
  ++_ibThreadEpoch;
  _ibPeer = _ibHost = null;
  _ibRows = [];
  if (waiting !== undefined) _ibWaiting = !!waiting;
  // Вне вкладки ждущих тип входящего не значит ничего: отбор снимается, а не
  // висит невидимым, отрезая половину ящика.
  if (!_ibWaiting) _ibIntent = '';
  const waitingOnly = _ibWaiting;
  _mountClassicScreen('s-inbox', '📥 Входящие', () => openInbox(), {titleId:true});
  push('s-inbox');
  try { crmAct('look', 's-inbox'); } catch (e) { /* облик CRM — украшение, экран работает и без него */ }
  const body = document.getElementById('s-inbox-body');
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    if (!waitingOnly) _ibOverdayOnly = false;   // вне ждущих срок ожидания не считается
    // Отложенные спрятаны из ждущих, поэтому срез живёт только на вкладке
    // «все»: на вкладке ждущих он отобрал бы ноль и выглядел бы сломанным.
    if (waitingOnly) _ibSnoozedOnly = false;
    const d = await api('/api/miniapp/inbox?' + (waitingOnly ? 'waiting=1' : '')
      + (_ibSnoozedOnly ? '&snoozed=1' : '')
      + (waitingOnly && _ibOverdayOnly ? '&overday=1' : '')
      + (_ibSource ? '&source=' + encodeURIComponent(_ibSource) : '')
      + '&q=' + encodeURIComponent(_ibQuery)
      + '&intent=' + encodeURIComponent(_ibIntent)
      + '&unknown=' + (_ibNoCard ? '1' : '0'));
    if (!_ibListIsCurrent(epoch)) {
      if (epoch === _ibListEpoch) _ibShowPaused(body, 'openInbox()');
      return;
    }
    _ibRows = d.threads || [];
    _ibShownTotal = (d.shown_total != null) ? Number(d.shown_total)
                                            : Number(d.total || _ibRows.length);
    _ibHasMore = !!d.has_more;
    if (d.by_source) _ibBySource = d.by_source;
    if (d.source_labels) _ibSourceLabels = d.source_labels;
    _ibWaitingCount = Number(d.waiting || 0);
    txt('m-inbox-cnt', _ibWaitingCount ? '⏳ ' + num(_ibWaitingCount) + ' ждут' : (d.total ? 'все отвечены' : ''));
    let out = '<div class="seg" style="margin:8px 16px">' +
      '<div class="seg-opt' + (_ibWaiting ? '' : ' on') + '" role="button" tabindex="0" onclick="openInbox(false)">Все · ' + num(d.total || 0) + '</div>' +
      '<div class="seg-opt' + (_ibWaiting ? ' on' : '') + '" role="button" tabindex="0" onclick="openInbox(true)">⏳ Ждут ответа · ' + num(d.waiting || 0) + '</div>' +
      '</div>';
    out += _ibSourceChips();
    // Под вкладкой «Ждут ответа» порядок обратный общему: сверху тот, кто
    // ждёт дольше всех. Это надо сказать словом, иначе список читается как
    // «самые свежие сверху», и забытый со вчера кажется неважным.
    if (_ibWaiting && _ibRows.length > 1) {
      out += '<div class="hint" style="margin:0 16px 8px">Сверху те, кто ждёт '
        + 'дольше суток, за ними — у кого в словах деньги, дальше остальные. '
        + 'Внутри групп первым тот, кто ждёт дольше.</div>';
    }
    // Чип появляется, только когда горящие есть: кнопка, отбирающая ноль,
    // выглядит сломанной.
    if (_ibWaiting && (Number(d.overday) > 0 || _ibOverdayOnly)) {
      out += '<div class="filter-chips" style="margin:0 16px 8px">'
        + '<div class="chip' + (_ibOverdayOnly ? ' on' : '') + '" role="button" tabindex="0" '
        + 'onclick="inboxOverday(' + (_ibOverdayOnly ? 'false' : 'true') + ')">🔥 Дольше суток · '
        + num(d.overday || 0) + '</div></div>';
    }
    // Отложенные: чип появляется, только когда они есть (или когда срез уже
    // включён), — кнопка, отбирающая ноль, выглядит сломанной.
    if (Number(d.snoozed) > 0 || _ibSnoozedOnly) {
      out += '<div class="filter-chips" style="margin:0 16px 8px">'
        + '<div class="chip' + (_ibSnoozedOnly ? ' on' : '') + '" role="button" tabindex="0" '
        + 'aria-pressed="' + _ibSnoozedOnly + '" onclick="inboxSnoozed('
        + (_ibSnoozedOnly ? 'false' : 'true') + ')">⏰ Отложенные · '
        + num(d.snoozed || 0) + '</div></div>';
    }
    // Тип входящего стоял меткой на строке, но отобрать по нему было нечем:
    // владелец с сотней ждущих читал метки глазами. «Покажи тех, кто готов
    // купить» — первый вопрос утра. Отбирает СЕРВЕР по всем ждущим.
    if (_ibWaiting) out += _ibIntentChips();
    // Кого ещё нет в CRM: новые покупатели приходят потоком и в списке ничем
    // не отличались от давних клиентов — оператор открывал разговоры подряд,
    // чтобы найти незаведённых. Считает и отбирает СЕРВЕР по всему ящику.
    if (Number(d.no_card) > 0 || _ibNoCard) {
      out += '<div class="filter-chips" style="margin:0 16px 8px">'
        + '<div class="chip' + (_ibNoCard ? ' on' : '') + '" role="button" tabindex="0" '
        + 'aria-pressed="' + _ibNoCard + '" onclick="inboxNoCard(' + (_ibNoCard ? 'false' : 'true') + ')">'
        + '📇 Без карточки · ' + num(d.no_card || 0) + '</div></div>';
    }
    // «Прочитать все» — одной кнопкой снять счётчик непрочитанного со всех
    // разговоров, как в Хранилище (vaultReadAll). Раньше каждый приходилось
    // открывать по одному. Ручка та же, что при открытии разговора.
    const _ibUnread = _ibRows.filter(function (t) { return Number(t.unread) > 0; });
    if (_ibUnread.length > 1) {
      out += '<div style="margin:0 16px 8px"><button class="btn btn-s" style="width:100%" onclick="inboxReadAll()">' +
        '👁 Прочитать все · ' + num(_ibUnread.length) + '</button></div>';
    }
    if (_ibRows.length > 5 || _ibQuery) {
      out += '<div style="margin:0 16px 8px"><input id="ibSearch" class="inp" type="search" ' +
        'placeholder="🔍 Имя, ник или текст" value="' + esc(_ibQuery) + '" oninput="inboxFilter(this.value)" style="width:100%"></div>';
    }
    if (!_ibRows.length && _ibNoCard) {
      // Пусто под этим отбором — хорошая новость, и сказать её надо прямо:
      // «разговоров нет» было бы неправдой о всём ящике.
      out += empty('📇', 'Все собеседники уже в CRM',
        'Каждый, кто вам писал, заведён клиентом. Снимите отбор, чтобы увидеть остальные разговоры.',
        {label: 'Показать все разговоры', fn: 'inboxNoCard(false)'});
      body.innerHTML = out;
      return;
    }
    if (!_ibRows.length && _ibSource) {
      // Под срезом «пусто» — неправда о всём ящике: переписка есть, просто не
      // из этого источника.
      out += empty('🔍', 'В этом источнике пусто',
        'Снимите срез, чтобы увидеть остальные разговоры.',
        {label: 'Показать все', fn: "inboxSource('')"});
      body.innerHTML = out;
      return;
    }
    if (!_ibRows.length && _ibIntent) {
      // Пусто под отбором — не «все ответили»: ждущие есть, просто с другим
      // типом входящего. Тип ставится по фразам последнего сообщения, и это
      // надо сказать прямо: иначе отбор выглядит всезнающим.
      out += empty(IB_INTENT_ICON[_ibIntent] || '🔍',
        'Таких среди ждущих нет',
        'Тип определяется по словам последнего сообщения клиента, так что часть разговоров остаётся без метки. Снимите отбор, чтобы увидеть всех ждущих.',
        {label: 'Показать всех ждущих', fn: "inboxIntent('" + _ibIntent + "')"});
      body.innerHTML = out;
      return;
    }
    if (!_ibRows.length && _ibSnoozedOnly) {
      // Срок у всех прошёл — они уже вернулись в ждущие, и это надо сказать.
      out += empty('⏰', 'Отложенных больше нет',
        'Срок у всех прошёл — эти разговоры снова ждут ответа',
        {label: 'Показать ждущих ответа', fn: 'inboxSnoozed(false)'});
    }
    if (!_ibRows.length && _ibOverdayOnly) {
      // Под срезом «пусто» — не «все ответили»: ждущие есть, просто моложе суток.
      out += empty('🔥', 'Дольше суток никто не ждёт',
        'Ждущие есть, но все написали меньше суток назад.',
        {label: 'Показать всех ждущих', fn: 'inboxOverday(false)'});
      body.innerHTML = out;
      return;
    }
    if (!_ibRows.length) {
      out += empty('📥', _ibWaiting ? 'Все ответили' : 'Входящих пока нет',
        'Сюда собираются ответы людей: на аккаунты с включённым слушателем, в Хранилище бизнес-аккаунта, в релей бота и ботам-продавцам.',
        {label: '📇 К контактам', fn: 'openContacts()'});
      body.innerHTML = out;
      return;
    }
    out += '<div class="ib-split"><div class="ib-list"><div class="lst" style="margin:0 16px">';
    out += _ibRowsHtml(_ibRows, 0);
    out += '</div>' + _ibMoreHtml() + '</div>' +
      '<div class="ib-pane" id="s-inbox-pane">' +
        '<div style="padding:40px 16px;text-align:center;color:var(--hint);font-size:var(--fs-md)">Выберите разговор слева</div>' +
      '</div></div>';
    body.innerHTML = out;
    if (_ibQuery) inboxFilter(_ibQuery);
    // На широком экране сразу открыт первый разговор: пустая правая половина
    // ничего не сообщает, а первый в списке — тот, кто ждёт дольше всех.
    if (_ibSplit()) {
      const visible = [...body.querySelectorAll('.ib-row')].filter(row => row.style.display !== 'none');
      const target = visible.find(row => _ibRows[Number(row.dataset.i)]?.peer_user_id === previousPeer)
        || visible[0];
      if (target) openInboxThread(Number(target.dataset.i));
    }
  } catch (e) {
    if (_ibListIsCurrent(epoch)) body.innerHTML = errHtml(errRu(e), 'openInbox()');
    else if (epoch === _ibListEpoch) _ibShowPaused(body, 'openInbox()');
  }
}

// «Прочитать все» — снять счётчик непрочитанного со всех разговоров разом,
// как vaultReadAll в Хранилище. Ручка та же, что при открытии разговора
// (POST …/read), поэтому обратимо на стороне Telegram как обычное чтение.
async function inboxReadAll() {
  const epoch = _ibListEpoch;
  const ids = (_ibRows || []).filter(function (t) { return Number(t.unread) > 0; })
    .map(function (t) { return t.peer_user_id; });
  if (!ids.length) return;
  let ok = 0, bad = 0;
  for (const pid of ids) {
    try { await api('/api/miniapp/inbox/' + pid + '/read', {method: 'POST'}); ok++; }
    catch (e) { bad++; }
  }
  toast(bad ? '👁 Прочитано: ' + ok + ', не получилось: ' + bad : '👁 Прочитано: ' + ok);
  try { if (_ibListIsCurrent(epoch)) await openInbox(_ibWaiting); } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось обновить список')); }
}

async function openInboxThread(i) {
  if (typeof liveDictationCancel === 'function') liveDictationCancel();
  const t = _ibRows[i];
  if (!t) return;
  const epoch = ++_ibThreadEpoch;
  _ibPeer = t;
  // Номера может не быть вовсе: «ID undefined» человек читает как поломку,
  // а не как безымянного собеседника.
  const _pid = Number(t.peer_user_id || 0);
  const nm = t.name || (t.username ? '@' + t.username
            : (_pid ? 'ID ' + _pid : 'Без имени'));
  const pane = document.getElementById('s-inbox-pane');
  const inList = pane && document.getElementById('s-inbox')?.classList.contains('show');
  let body;
  if (_ibSplit() && inList) {
    // Правая колонка: без перехода на другой экран, список остаётся на месте.
    document.querySelectorAll('#s-inbox .ib-row').forEach(function (r) {
      r.classList.toggle('on', r.dataset.i === String(i));
    });
    pane.innerHTML = '<div class="ib-pane-hdr">💬 ' + esc(nm) + '</div><div id="s-inbox-pane-body"></div>';
    body = document.getElementById('s-inbox-pane-body');
    // Переписка рисуется в ОДНО из двух мест, но второе остаётся в документе
    // со старым рендером — а рендер один и тот же, вместе с `id`. Окно
    // Telegram Desktop меняют на ходу: открыли переписку в узком, растянули,
    // открыли в правой колонке — и в документе два `ibAiOut`. Обход на окне
    // 1280×800 так это и нашёл. Чистим то место, в которое сейчас не рисуем:
    // черновик ответа живёт не в разметке (`_ibKeepDraft`), и терять нечего.
    const stale = document.getElementById('s-inboxthread-body');
    if (stale) stale.innerHTML = '';
  } else {
    if (pane) pane.innerHTML = '';
    _mountClassicScreen('s-inboxthread', '💬 Переписка', () => refreshInboxThread(), {titleId:true});
    push('s-inboxthread');
    const ttl = document.getElementById('s-inboxthread-title');
    if (ttl) ttl.textContent = '💬 ' + nm;
    body = document.getElementById('s-inboxthread-body');
  }
  _ibHost = body;
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/inbox/' + t.peer_user_id);
    if (!_ibThreadIsCurrent(epoch)) {
      if (epoch === _ibThreadEpoch) _ibShowPaused(body, 'refreshInboxThread()');
      return;
    }
    // Открыли — значит прочитали; ошибка отметки не мешает чтению.
    api('/api/miniapp/inbox/' + t.peer_user_id + '/read', {method: 'POST'}).catch(function () {});
    const msgs = d.messages || [];
    let out = _ibWaitLine(d.waiting) + _ibNightLine(d.night) + _ibCrmLine(d.crm)
      + _ibOrdersLine(d.orders) + _ibOriginLine(d.origin);
    out += '<div style="padding:8px 16px">';
    if (!msgs.length) out += '<div style="color:var(--hint);font-size:var(--fs-md)">Сообщений нет</div>';
    out += msgs.map(function (m) {
      const mine = m.direction === 'out';
      return '<div style="display:flex;justify-content:' + (mine ? 'flex-end' : 'flex-start') + ';margin-bottom:8px">' +
        '<div style="max-width:82%;background:' + (mine ? 'rgba(59,130,246,.15)' : 'var(--bg2)') +
          ';border-radius:12px;padding:8px 10px">' +
          '<div style="font-size:var(--fs-base);white-space:pre-wrap;word-break:break-word">' + esc(m.text || '') + '</div>' +
          '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:4px">' + esc(m.channel || '') +
            (m.at ? ' · ' + esc(dt(m.at)) : '') + '</div>' +
        '</div></div>';
    }).join('');
    out += '</div>';
    if (d.truncated) {
      out += '<div style="margin:0 16px 8px;font-size:var(--fs-xs);color:var(--hint)">Показаны последние сообщения — более ранние сюда не вошли.</div>';
    }
    const canRelay = (t.channels || []).some(function (c) { return c.source === 'relay'; });
    // ИИ для оператора: черновик ответа и сводка — по кнопке, а не сами:
    // каждый вызов тратит обращение к ИИ из дневного лимита тарифа.
    out += '<div style="display:flex;gap:8px;padding:0 16px 8px">' +
      '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="inboxAiDraft()">✍️ Черновик ответа</button>' +
      '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="inboxAiSummary()">📝 Сводка разговора</button>' +
      '</div><div id="ibAiOut" style="padding:0 16px"></div>';
    if (canRelay) {
      out += '<div style="padding:0 16px 8px">' +
        '<div class="preset-row" id="ibQuick"></div>' +
        '<textarea id="ibReplyText" class="input-bc" rows="3" maxlength="4000" placeholder="Ответ через бота… (Ctrl+Enter — отправить)" style="width:100%" ' +
          'onkeydown="sendOnCtrlEnter(event, sendInboxReply)" oninput="_ibKeepDraft()">' + esc(loadDraft(_ibDraftKey(t))) + '</textarea>' +
        (typeof liveDictationControls === 'function' ? liveDictationControls('inbox') : '') +
        '<button class="btn" style="margin-top:6px;width:100%" onclick="sendInboxReply()">Отправить через бота</button>' +
        '</div>';
    }
    if (!canRelay) {
      // Быстрые ответы нужны и там, где ответ уходит ИЗ Telegram: шаблон с
      // подстановками — это та же работа, которую иначе делают руками. Поля
      // ответа здесь нет, поэтому шаблон копируется в буфер.
      out += '<div style="padding:0 16px 8px"><div class="preset-row" id="ibQuick"></div></div>';
    }
    out += '<div style="padding:0 16px 8px">' + telegramAiControls('inbox') + '</div>';
    out += '<div style="display:flex;gap:8px;padding:4px 16px 20px">';
    // Ссылка tg://user?id=… из мини-аппа не открывается, а Telegram владельца
    // показывает профиль только тех, кого сам уже видел: у собеседника без
    // @username кнопка была мёртвой — она просто ничего не делала. Тот же
    // урок уже выучен в карточке контакта (app_contacts.openContactProfile).
    if (t.username) {
      out += '<a class="btn btn-s" style="flex:1;text-align:center;text-decoration:none;font-size:var(--fs-sm);padding:10px 6px" href="https://t.me/'
        + encodeURIComponent(t.username) + '" target="_blank">✈️ Открыть в Telegram</a>';
    } else {
      _IB_PEER_ID = Number(t.peer_user_id) || 0;
      out += '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" '
        + 'onclick="ibOpenInTelegram()">✈️ Попробовать в Telegram</button>';
    }
    const cid = d.contact_id || t.contact_id;
    if (cid) {
      out += '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="openContactTimeline(\'' + esc(cid) + '\')">📇 Карточка клиента</button>';
    } else {
      // Без карточки разговор был тупиком: ни воронки, ни обещаний, ни
      // напоминаний — всё это ключуется по контакту. Заводим отсюда.
      out += '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" ' +
        'id="ibMakeContact" onclick="inboxMakeContact(' + Number(t.peer_user_id) + ')">📇 Завести клиента</button>';
    }
    out += '</div>';
    // «Не писать» — там, где отказ и приходит. Отметка видна сразу: иначе
    // оператор отметит второй раз или напишет тому, кто просил не писать.
    out += _ibRefusalHtml(d.refusal, d.opted_out) + _ibOptOutHtml(t.peer_user_id, d.opted_out);
    // Разбор очереди «ждут ответа» подряд: из разговора — сразу к следующему
    // ждущему, без возврата в список и поиска глазами.
    // «Вернусь позже»: единственным честным действием, кроме ответа, было
    // «прочитано» — а это неправда, ответа не было. Отложенный разговор уходит
    // из ждущих до срока и возвращается сам.
    out += _ibSnoozeHtml(t);
    const nx = inboxNextWaiting(_ibRows, i);
    if (nx >= 0) {
      out += '<div style="padding:0 16px 16px"><button class="btn btn-s" style="width:100%" onclick="openInboxThread(' + nx + ')">' +
        '⏭ Следующий ждущий ответа</button></div>';
    }
    if (!canRelay) {
      out += '<div style="margin:0 16px 16px;font-size:var(--fs-xs);color:var(--hint);line-height:1.4">' +
        'Ответить отсюда можно, только если человек писал в релей бота. Аккаунт флота в это время держит слушатель, ' +
        'и второе подключение к той же сессии Telegram оборвёт её — поэтому ответ аккаунтом идёт из самого Telegram.</div>';
    }
    body.innerHTML = out;
    _ibQuickReplies();
  } catch (e) {
    if (_ibThreadIsCurrent(epoch)) body.innerHTML = errHtml(errRu(e), 'refreshInboxThread()');
    else if (epoch === _ibThreadEpoch) _ibShowPaused(body, 'refreshInboxThread()');
  }
}

// Завести клиента из разговора и сразу открыть его карточку: дальше в ней
// и стадия, и сумма, и обещания. Имя с ником берёт сервер из самой переписки.
async function inboxMakeContact(pid) {
  const btn = document.getElementById('ibMakeContact');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Завожу…'; }
  try {
    const r = await api('/api/miniapp/inbox/' + Number(pid) + '/contact', {method: 'POST'});
    const cid = r && r.contact_id;
    if (!cid) throw new Error('Клиент не заведён');
    toast(r.created ? '✅ Клиент заведён' : '✅ Карточка уже была — открываю');
    openContactTimeline(String(cid));
  } catch (e) {
    // Кнопка возвращается в рабочее состояние: иначе один сбой сети
    // превращал разговор в тупик до перезахода.
    if (btn) { btn.disabled = false; btn.textContent = '📇 Завести клиента'; }
    toast('⚠️ ' + errRu(e, 'Не удалось завести клиента'));
  }
}

function refreshInboxThread() {
  const index = _ibRows.indexOf(_ibPeer);
  if (_ibThreadIsCurrent(_ibThreadEpoch) && index >= 0) return openInboxThread(index);
}

function _ibAiIntent(x) {
  if (!x || !x.label) return '';
  return '<div style="display:inline-block;font-size:var(--fs-xs);padding:2px 8px;border-radius:10px;background:var(--bg2);margin-bottom:6px">' +
    esc(x.label) + (x.by === 'rules' ? ' · по фразам' : '') + '</div>';
}

// Чем черновик собран: голосом какой персоны и с каким состоянием человека
// из «Модели поведения». Оператор должен видеть, почему ответ звучит так.
function _ibAiBasis(d) {
  const bits = [];
  if (d && d.persona) bits.push('🎭 голосом персоны «' + esc(d.persona) + '»');
  if (d && d.state) bits.push('🧠 клиент: ' + esc(d.state));
  if (d && d.note) bits.push(esc(d.note));
  return bits.length ? '<div style="font-size:var(--fs-xs);color:var(--hint);padding:2px 0 4px">' + bits.join(' · ') + '</div>' : '';
}

async function inboxAiDraft() {
  const t = _ibPeer;
  const box = _ibEl('ibAiOut');
  if (!t || !box) return;
  const epoch = _ibThreadEpoch, aiEpoch = ++_ibAiEpoch;
  const current = () => _ibThreadIsCurrent(epoch) && aiEpoch === _ibAiEpoch
    && box === _ibEl('ibAiOut');
  const initialReply = _ibEl('ibReplyText')?.value;
  box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">⏳ Готовлю…</div>';
  try {
    const d = await api('/api/miniapp/inbox/' + t.peer_user_id + '/ai-draft', {method: 'POST'});
    if (!current()) return;
    if (!d.draft) {
      box.innerHTML = _ibAiIntent(d.intent) + '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">' + esc(d.reason || 'Черновика нет') + '</div>';
      return;
    }
    const ta = _ibEl('ibReplyText');
    if (ta && ta.value === initialReply && !initialReply.trim()) {
      ta.value = d.draft;
      _ibKeepDraft();
      box.innerHTML = _ibAiIntent(d.intent) + _ibAiBasis(d) + '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">Черновик в поле ответа — проверьте и отправьте сами.</div>';
    } else {
      // «Скопируйте и отправьте из Telegram» было обещанием без кнопки:
      // выделять текст пальцем во встроенном браузере Telegram — это и есть
      // та работа, ради которой черновик и делали. Ответ аккаунтом флота
      // уходит ИЗ Telegram, поэтому копирование здесь — не удобство, а
      // единственный путь.
      _IB_DRAFT = d.draft;
      box.innerHTML = _ibAiIntent(d.intent) + _ibAiBasis(d) +
        '<div style="font-size:var(--fs-md);white-space:pre-wrap;background:var(--bg2);border-radius:10px;padding:8px 10px">' + esc(d.draft) + '</div>' +
        '<button class="btn btn-s" style="width:100%;margin-top:6px" onclick="ibCopyDraft()">📋 Скопировать черновик</button>' +
        '<div style="font-size:var(--fs-xs);color:var(--hint);padding:6px 0">' + (ta ? 'Ваш текст не изменён.' : 'Скопируйте и отправьте из Telegram.') + '</div>';
    }
  } catch (e) {
    if (!current()) return;
    box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">⚠️ ' + esc(errRu(e, 'Черновик не получился')) + '</div>';
  }
}

async function inboxAiSummary() {
  const t = _ibPeer;
  const box = _ibEl('ibAiOut');
  if (!t || !box) return;
  const epoch = _ibThreadEpoch, aiEpoch = ++_ibAiEpoch;
  const current = () => _ibThreadIsCurrent(epoch) && aiEpoch === _ibAiEpoch
    && box === _ibEl('ibAiOut');
  box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">⏳ Готовлю…</div>';
  try {
    const d = await api('/api/miniapp/inbox/' + t.peer_user_id + '/ai-summary', {method: 'POST'});
    if (!current()) return;
    box.innerHTML = _ibAiIntent(d.intent) + (d.summary
      ? '<div style="font-size:var(--fs-md);white-space:pre-wrap;background:var(--bg2);border-radius:10px;padding:8px 10px">' + esc(d.summary) + '</div>' + _ibAiBasis(d)
      : '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">' + esc(d.reason || 'Сводки нет') + '</div>');
  } catch (e) {
    if (!current()) return;
    box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">⚠️ ' + esc(errRu(e, 'Сводка не получилась')) + '</div>';
  }
}

// Быстрые ответы: те же шаблоны постов, что у рассылок, — одним касанием в
// поле ответа. Подстановки ({name}, {username}) берутся из этого человека,
// варианты {а|б} раскрываются: в личный ответ скобки уйти не должны.
let _ibTpl = null;
// Сколько шаблонов всего (ручка отдаёт total): «Все шаблоны · 100» на 240
// шаблонах обещало весь набор, а показывало первую сотню.
let _ibTplTotal = 0;
async function _ibQuickReplies() {
  const box = _ibEl('ibQuick');
  if (!box) return;
  const epoch = _ibThreadEpoch;
  if (!_ibTpl) {
    let templates = [];
    try {
      const r = await api('/api/miniapp/templates?limit=100');
      templates = (r && r.templates) || [];
      _ibTplTotal = Number(r && r.total);
      if (!Number.isFinite(_ibTplTotal)) _ibTplTotal = templates.length;
    }
    catch (e) {
      // Пустой catch означал, что при сбое строка быстрых ответов просто
      // пустела: владелец читает это как «шаблонов нет» и заводит их заново.
      // Набор НЕ кэшируем (_ibTpl остаётся null), чтобы следующее открытие
      // ветки попробовало снова.
      if (!_ibThreadIsCurrent(epoch) || box !== _ibEl('ibQuick')) return;
      box.innerHTML = '<p class="hint" role="status">⚠️ Быстрые ответы не загрузились: '
        + esc(errRu(e, 'ответ не пришёл'))
        + ' <button class="btn btn-s" onclick="_ibQuickReplies()">Повторить</button></p>';
      return;
    }
    if (!_ibThreadIsCurrent(epoch) || box !== _ibEl('ibQuick')) return;
    _ibTpl = templates;
  }
  // Частые первыми: порядок — по вставкам на этом устройстве (quick_replies.js).
  _ibTpl = tplByUse(_ibTpl);
  const head = _ibTpl.slice(0, 6);
  box.innerHTML = head.map(function (t, k) {
    return '<span class="preset-chip" role="button" tabindex="0" onclick="inboxUseTpl(' + k + ')">' + esc(t.name || 'Шаблон') + '</span>';
  }).join('') +
    (_ibTpl.length > head.length ? '<span class="preset-chip" role="button" tabindex="0" onclick="inboxPickTpl()">📝 Все шаблоны · ' + tplCapLabel(_ibTpl.length, _ibTplTotal) + '</span>' : '') +
    (_ibEl('ibReplyText')
      ? '<span class="preset-chip" role="button" tabindex="0" onclick="inboxSaveTpl()">💾 В шаблоны</span>'
      : '');
}
function _ibFill(text) {
  const t = _ibPeer || {};
  return tplFill(text, {name: t.name, username: t.username});
}
async function inboxUseTpl(k) {
  const t = _ibTpl && _ibTpl[k];
  if (!t) return;
  const text = _ibFill(t.template && t.template.text);
  const ta = _ibEl('ibReplyText');
  if (!ta) {
    // Разговор без релея: отвечают из самого Telegram, и единственный путь
    // от шаблона к человеку — буфер обмена. Молча ничего не делать (как было
    // до круга 36) — это мёртвый чип.
    if (await copyToClipboard(text, '📋 Шаблон скопирован')) tplNoteUse(t.id);
    return;
  }
  ta.value = text;
  tplNoteUse(t.id);
  _ibKeepDraft();
  ta.focus();
}

// Черновик ответа живёт у каждого разговора свой: переход к соседнему
// разговору или выход из экрана больше не стирает недописанный ответ.
function _ibDraftKey(t) { return 'inbox_' + Number((t || {}).peer_user_id || 0); }
function _ibKeepDraft() {
  const ta = _ibEl('ibReplyText');
  if (ta && _ibPeer) saveDraft(_ibDraftKey(_ibPeer), ta.value);
}

// Разметка строк списка. Вынесена, чтобы догрузка дописывала ТЕ ЖЕ строки:
// индекс в data-i обязан совпадать с местом разговора в _ibRows, иначе тап по
// догруженной строке открыл бы чужую переписку.
// Ждёт дольше суток — таких теряют. Метка отличает забытого со вчера от
// написавшего минуту назад: оба «ждут», но это разные истории.
function _ibOverday(at) {
  const t = Date.parse(at || '');
  if (!t) return false;
  return (Date.now() - t) >= 24 * 3600 * 1000;
}

function _ibWaitAge(w) {
  const h = Number((w || {}).hours || 0), m = Number((w || {}).minutes || 0);
  if (h >= 24) return Math.floor(h / 24) + ' сут ' + (h % 24) + ' ч';
  if (h > 0) return h + ' ч ' + m + ' мин';
  return m + ' мин';
}

// Сколько человек ждёт ответа — над перепиской. Строки нет вовсе, когда
// последними писали мы: тогда ждёт он нас не больше, чем мы его.
function _ibWaitLine(w) {
  if (!w) return '';
  const hot = !!w.overday;
  return '<div style="margin:8px 16px 0;padding:8px 10px;border-radius:10px;font-size:var(--fs-sm);'
    + 'background:var(--bg2);color:' + (hot ? 'var(--danger)' : 'var(--hint)') + '">'
    + (hot ? '🔥 ' : '⏳ ') + 'Ждёт ответа ' + _ibWaitAge(w)
    + (hot ? ' — дольше суток' : '') + '</div>';
}

// Отказ в списке ничем не отличался от вопроса о цене, а очередь разбирают
// именно по списку. Метку ставит СЕРВЕР по той же последней реплике, которую
// строка и показывает (services/refusal_words), поэтому значок никогда не
// расходится с видимым текстом. Кто уже в реестре — спокойная метка.
function _ibRefusalBadge(t) {
  if (!t) return '';
  if (t.refusal) {
    return ' <span style="font-size:var(--fs-xs);padding:1px 6px;border-radius:8px;'
      + 'background:var(--bg-red-16,rgba(255,80,80,.16));color:var(--danger)">'
      + '🚫 просит не писать</span>';
  }
  if (t.opted_out) {
    return ' <span style="font-size:var(--fs-xs);padding:1px 6px;border-radius:8px;'
      + 'background:var(--sec-bg,rgba(127,127,127,.15));color:var(--hint)">'
      + '🚫 в реестре</span>';
  }
  return '';
}

// «Вернусь позже» — видно в строке и на вкладке «все», где отложенный остаётся:
// иначе владелец решил бы, что человек забыт. Срок словами считает сервер
// (services/inbox_snooze.until_words), чтобы бот и экран говорили одинаково.
function _ibSnoozeBadge(t) {
  if (!t || !t.snoozed_until) return '';
  return ' <span style="font-size:var(--fs-xs);padding:1px 6px;border-radius:8px;'
    + 'background:var(--sec-bg,rgba(127,127,127,.15));color:var(--hint)">⏰ '
    + esc(t.snoozed_words || 'отложен') + '</span>';
}

function _ibRowsHtml(rows, base) {
  const from = Number(base || 0);
  return rows.map(function (t, k) {
    const i = from + k;
    // Номера может не быть вовсе: «ID undefined» человек читает как поломку,
    // а не как безымянного собеседника.
    const _pid = Number(t.peer_user_id || 0);
    const nm = t.name || (t.username ? '@' + t.username
              : (_pid ? 'ID ' + _pid : 'Без имени'));
    const ch = (t.channels || []).map(function (c) {
      return (IB_SRC_ICON[c.source] || '•') + ' ' + esc(c.label || '');
    }).join(' · ');
    return '<div class="row ib-row' + (t.unread ? ' ib-unread' : '') + (t.waiting ? ' ib-wait' : '') + '" data-i="' + i + '" role="button" tabindex="0" onclick="openInboxThread(' + i + ')">' +
      '<div class="row-body">' +
        '<div class="row-name">' + (t.waiting ? (_ibOverday(t.last_at) ? '🔥 ' : '⏳ ') : '') + esc(nm) +
          (t.intent_label ? ' <span style="font-size:var(--fs-xs);padding:1px 6px;border-radius:8px;background:var(--sec-bg,rgba(127,127,127,.15))">' +
            (IB_INTENT_ICON[t.intent] || '') + ' ' + esc(t.intent_label) + '</span>' : '') +
          (t.unread ? ' <span style="color:var(--accent);font-size:var(--fs-sm)">· ' + num(t.unread) + ' нов.</span>' : '') +
          _ibRefusalBadge(t) + _ibSnoozeBadge(t) + _ibNightHtml(t) + '</div>' +
        '<div class="row-val" style="font-size:var(--fs-sm);color:var(--hint)">' + esc(_ibWhen(t.last_at)) + '</div>' +
      '</div>' +
      '<div style="font-size:var(--fs-md);margin-top:2px;white-space:normal">' + esc(String(t.last_text || '').substring(0, 120)) + '</div>' +
      '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">' + ch + '</div>' +
    '</div>';
  }).join('');
}

// Остаток — честной строкой, как в списках ботов и прокси. Поиск при этом
// ищет на сервере по всем разговорам среза, и строка об этом говорит:
// догружать ради поиска не надо.
function _ibMoreHtml() {
  if (!_ibHasMore) return '';
  return '<div id="ibLoadMore" style="margin:8px 16px">'
    + '<button class="btn btn-s" style="width:100%;font-size:var(--fs-md);padding:10px" '
    + 'onclick="uxMoreGuard(this,()=>(loadMoreInbox()))">Загрузить ещё · показано '
    + num(_ibRows.length) + ' из ' + num(_ibShownTotal) + '</button>'
    + '<div class="lst-more-note">Поиск идёт по всем ' + num(_ibShownTotal)
    + ' разговорам: ищет сервер, догружать для этого не нужно.</div></div>';
}

async function loadMoreInbox() {
  if (_ibLoadingMore || !_ibHasMore) return;
  _ibLoadingMore = true;
  const epoch = _ibListEpoch;
  const box = document.getElementById('ibLoadMore');
  if (box) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/inbox?offset=' + _ibRows.length
      + (_ibWaiting ? '&waiting=1' : '')
      + (_ibSource ? '&source=' + encodeURIComponent(_ibSource) : '')
      + '&q=' + encodeURIComponent(_ibQuery)
      + '&intent=' + encodeURIComponent(_ibIntent)
      + '&unknown=' + (_ibNoCard ? '1' : '0'));
    if (!_ibListIsCurrent(epoch)) return;
    const known = new Set(_ibRows.map(function (t) { return String(t.peer_user_id); }));
    const add = (d.threads || []).filter(function (t) { return !known.has(String(t.peer_user_id)); });
    if (!add.length) { _ibHasMore = false; }
    else {
      _ibRows = _ibRows.concat(add);
      _ibHasMore = !!d.has_more;
      if (d.shown_total != null) _ibShownTotal = Number(d.shown_total);
      const list = document.querySelector('#s-inbox .ib-list .lst');
      if (list) list.insertAdjacentHTML('beforeend', _ibRowsHtml(add, _ibRows.length - add.length));
    }
  } catch (e) {
    // Крутилка снимается здесь же: выход из ошибки должен быть виден.
    toast('⚠️ ' + errRu(e, 'Не удалось догрузить'));
  } finally {
    _ibLoadingMore = false;
    const b2 = document.getElementById('ibLoadMore');
    if (b2) b2.outerHTML = _ibMoreHtml();
    if (_ibQuery) inboxFilter(_ibQuery);
  }
}

// Чипы источников. Пустой срез не показываем, кроме включённого: иначе
// снять его будет нечем. Слова — с сервера (unified_inbox.SOURCE_LABEL).
// Отбор по типу входящего. Чисел на чипах нет нарочно: чтобы их показать,
// пришлось бы расшифровать текст всех тридцати тысяч разговоров при каждом
// открытии экрана. Нарисованный ноль был бы хуже отсутствия числа, а
// честное число стоило бы владельцу пяти секунд ожидания на каждом входе.
const IB_INTENT_NAMES = {ready_to_buy: 'Готов купить', price: 'Спрашивает цену',
  complaint: 'Жалоба', question: 'Вопрос'};

function _ibIntentChips() {
  const keys = ['ready_to_buy', 'price', 'complaint', 'question'];
  return '<div class="filter-chips" style="margin:0 16px 8px">'
    + keys.map(function (k) {
      return '<div class="chip' + (_ibIntent === k ? ' on' : '') + '" role="button" tabindex="0" '
        + 'onclick="inboxIntent(\'' + k + '\')">' + (IB_INTENT_ICON[k] || '') + ' '
        + esc(IB_INTENT_NAMES[k]) + '</div>';
    }).join(' ')
    + '</div>';
}

// Повторное нажатие снимает отбор: иначе из него нельзя выйти, не уходя с
// экрана. Отбор живёт одно открытие, как и прочие.
function inboxIntent(kind) {
  const next = (_ibIntent === kind) ? '' : String(kind || '');
  if (next === _ibIntent) return;
  _ibIntent = next;
  return openInbox(true);
}

// Повторное нажатие снимает отбор. Отбор живёт одно открытие, как и прочие,
// и это новое ЧТЕНИЕ: отбирает сервер по всему ящику, а не экран по странице.
function inboxNoCard(on) {
  const next = !!on;
  if (next === _ibNoCard) return;
  _ibNoCard = next;
  return openInbox();
}

function _ibSourceChips() {
  const by = _ibBySource, names = _ibSourceLabels;
  if (!by || !names) return '';
  const keys = Object.keys(by).filter(function (k) {
    return Number(by[k]) > 0 || _ibSource === k;
  });
  if (keys.length < 2 && !_ibSource) return '';
  const all = Object.keys(by).reduce(function (n, k) { return n + Number(by[k] || 0); }, 0);
  const chip = function (k, label, n) {
    return '<span class="lf-chip' + (_ibSource === k ? ' on' : '') + '" role="button" tabindex="0"'
      + ' aria-pressed="' + (_ibSource === k) + '" onclick="inboxSource(\'' + escJs(k) + '\')">'
      + esc(label) + ' ' + num(n) + '</span>';
  };
  return '<div class="lf-chips" role="group" aria-label="Источник переписки" style="margin:0 16px 8px">'
    + chip('', 'Все', all)
    + keys.map(function (k) { return chip(k, names[k] || k, by[k]); }).join('') + '</div>';
}

function inboxSource(src) {
  if (_ibSource === String(src || '')) return;
  _ibSource = String(src || '');
  return openInbox();
}

// Поиск спрашивает СЕРВЕР, но не на каждую букву: пауза в 400 мс, иначе на
// «Иванов» ушло бы шесть чтений ящика. Загруженные строки прячутся сразу —
// глазу нужен отклик, — а список заменяет ответ сервера.
let _ibSearchTimer = null;

function _ibSearchSoon() {
  if (_ibSearchTimer) clearTimeout(_ibSearchTimer);
  _ibSearchTimer = setTimeout(function () { _ibSearchTimer = null; _ibSearchNow(); }, 400);
}

async function _ibSearchNow() {
  const list = document.querySelector('#s-inbox .ib-list .lst');
  if (!list) return;
  const epoch = _ibListEpoch, asked = _ibQuery;
  try {
    const d = await api('/api/miniapp/inbox?' + (_ibWaiting ? 'waiting=1' : '')
      + (_ibSnoozedOnly ? '&snoozed=1' : '')
      + (_ibWaiting && _ibOverdayOnly ? '&overday=1' : '')
      + (_ibSource ? '&source=' + encodeURIComponent(_ibSource) : '')
      + '&q=' + encodeURIComponent(asked)
      + '&intent=' + encodeURIComponent(_ibIntent)
      + '&unknown=' + (_ibNoCard ? '1' : '0'));
    // Пока ответ шёл, владелец мог уйти с экрана или дописать запрос: чужой
    // ответ на экране — та же ложь, что и поиск по загруженному.
    if (!_ibListIsCurrent(epoch) || asked !== _ibQuery) return;
    _ibRows = d.threads || [];
    _ibHasMore = !!d.has_more;
    if (d.shown_total != null) _ibShownTotal = Number(d.shown_total);
    list.innerHTML = _ibRowsHtml(_ibRows, 0);
    const more = document.getElementById('ibLoadMore');
    if (more) more.outerHTML = _ibMoreHtml();
    else if (_ibHasMore) list.insertAdjacentHTML('afterend', _ibMoreHtml());
    _ibShowFound(_ibRows.length);
  } catch (e) {
    // Поиск не удался — список остаётся прежним, и об этом говорят словом.
    toast('⚠️ ' + errRu(e));
  }
}

// Строка под списком: сколько нашлось и где искали. «Ничего не найдено» без
// этого читается как «такого человека нет вовсе».
function _ibShowFound(shown) {
  let note = document.getElementById('ibSearchNone');
  if (!note) {
    const list = document.querySelector('#s-inbox .ib-list .lst');
    if (!list) return;
    note = document.createElement('div');
    note.id = 'ibSearchNone';
    note.style.cssText = 'padding:16px;text-align:center;color:var(--hint);font-size:var(--fs-md)';
    list.appendChild(note);
  }
  note.textContent = shown
    ? ''
    : (_ibQuery ? 'Ничего не найдено среди всех ' + num(_ibShownTotal) + ' разговоров'
                : 'Ничего не найдено');
  note.style.display = shown ? 'none' : '';
}

function inboxFilter(q) {
  _ibQuery = String(q || '');
  _ibSearchSoon();
  const needle = _ibQuery.trim().toLowerCase();
  let shown = 0;
  document.querySelectorAll('#s-inbox .ib-row').forEach(function (r) {
    const t = _ibRows[Number(r.dataset.i)] || {};
    const hay = [t.name, t.username ? '@' + t.username : '', t.last_text].join(' ').toLowerCase();
    const ok = !needle || hay.indexOf(needle) >= 0;
    r.style.display = ok ? '' : 'none';
    if (ok) shown++;
  });
  _ibShowFound(shown);
  return shown;
}
async function inboxPickTpl() {
  const epoch = _ibThreadEpoch, templates = _ibTpl;
  const k = await tplPickFrom(templates, _ibTplTotal);
  if (k >= 0 && _ibThreadIsCurrent(epoch) && _ibTpl === templates) inboxUseTpl(k);
}
async function inboxSaveTpl() {
  const epoch = _ibThreadEpoch, el = _ibEl('ibReplyText');
  if (el && await tplSaveFrom(el) && _ibThreadIsCurrent(epoch)) {
    _ibTpl = null; _ibQuickReplies();
  }
}

// Индекс следующего ждущего ответа разговора после from (по кругу), -1 — нет.
function inboxNextWaiting(rows, from) {
  const n = (rows || []).length;
  for (let k = 1; k < n; k++) {
    const j = (from + k) % n;
    if (rows[j] && rows[j].waiting) return j;
  }
  return -1;
}

async function sendInboxReply() {
  const t = _ibPeer;
  const el = _ibEl('ibReplyText');
  const original = el?.value || '';
  const text = original.trim();
  if (!t || !el || !text) { toast('Напишите ответ'); return; }
  if (_ibSending.has(t.peer_user_id)) return;
  const epoch = _ibThreadEpoch;
  _ibSending.add(t.peer_user_id);
  const relay = (t.channels || []).find(function (c) { return c.source === 'relay'; }) || {};
  try {
    try {
      await api('/api/miniapp/inbox/' + t.peer_user_id + '/reply', {
        method: 'POST', body: JSON.stringify({text: text, bot_id: relay.bot_id || 0})});
    } catch (first) {
      // 428 — сверка до отправки нашла расхождение (остаток, просроченное
      // обещание, скидка выше потолка). Ответ ещё НЕ ушёл: решает владелец.
      if (!first || first.status !== 428) throw first;
      if (!await askConfirm(errRu(first, 'Проверьте ответ') + ' Отправить всё равно?')) {
        toast('Ответ не отправлен');
        return;
      }
      await api('/api/miniapp/inbox/' + t.peer_user_id + '/reply', {
        method: 'POST', body: JSON.stringify({text: text, bot_id: relay.bot_id || 0,
                                              confirm: true})});
    }
    toast('✅ Отправлено');
    if (loadDraft(_ibDraftKey(t)) === original) clearDraft(_ibDraftKey(t));
    // Ответили — разговор больше не ждёт; без этого «Следующий ждущий»
    // из соседнего разговора вёл бы обратно сюда.
    t.waiting = false;
    const i = _ibRows.indexOf(t);
    if (i >= 0 && _ibThreadIsCurrent(epoch) && el.value === original) openInboxThread(i);
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось отправить'));
  } finally {
    _ibSending.delete(t.peer_user_id);
  }
}

// «Ждёт 10 часов» у того, у кого сейчас три ночи, — это не брошенный клиент, а
// спящий человек, и ответ разбудит его уведомлением. Пояс знаем по часам его
// собственных сообщений (services/peer_night.py); про того, чьё время ещё не
// набрали, ключа нет вовсе — и метки тоже, потому что молчание честнее
// выдуманного «у него день».
function _ibNightHtml(t) {
  if (!t || t.night === undefined || t.night === null) return '';
  if (!t.night) return '';
  return ' <span class="chip" style="font-size:var(--fs-xs);padding:1px 6px;border-radius:8px;'
    + 'background:var(--sec-bg,rgba(127,127,127,.15))" title="Время узнали по часам его собственных сообщений">'
    + '🌙 у него ночь</span>';
}

// Отвечают ОТСЮДА, и «Отправить» в три ночи по часам человека будит его
// уведомлением. В строке списка метка уже есть, но открытая переписка — это
// место решения, и молчать здесь значит промолчать там, где это дороже всего.
// Запрета нет: писать своему клиенту владелец вправе когда угодно.
function _ibNightLine(night) {
  if (night === undefined || night === null || !night) return '';
  return '<div style="margin:8px 16px 0;padding:8px 10px;border-radius:10px;'
    + 'font-size:var(--fs-sm);background:var(--bg2);color:var(--hint)">'
    + '🌙 У собеседника сейчас ночь по его часам — ответ придёт уведомлением. '
    + 'Время узнали по часам его собственных сообщений.</div>';
}

// Открыть переписку по номеру собеседника из ДРУГОГО экрана: из отчёта
// рассылки по ответившему. Список инбокса при этом не нужен — он сам
// перечитается, когда владелец вернётся на экран «Входящие».
async function openInboxWith(peerId, name) {
  const id = Number(peerId || 0);
  if (!id) { toast('⚠️ У этого получателя нет номера — переписку не открыть'); return; }
  _ibRows = [{peer_user_id: id, name: name || ''}];
  return openInboxThread(0);
}

// Просьбу «больше не пишите» надо ещё прочесть, а разговоров сотни. Сервер
// находит саму фразу (services/refusal_words) и приносит её словами — экран
// ставит её ПЕРЕД кнопкой реестра, чтобы тап был в одном движении с чтением.
// Фразу показываем целиком: решает человек, а не мерка.
function _ibRefusalHtml(r, on) {
  if (!r || !r.note) return '';
  const quote = (r.text || '').trim();
  return '<div style="margin:0 16px 10px;padding:10px 12px;border-radius:10px;'
    + 'font-size:var(--fs-sm);background:var(--bg2);color:'
    + (on ? 'var(--hint)' : 'var(--danger)') + '">'
    + (on ? '🚫 ' : '⚠️ ') + esc(r.note)
    + (quote ? '<div style="margin-top:6px;color:var(--hint)">«' + esc(quote)
        + '»</div>' : '')
    + '</div>';
}

// Реестр «не писать» (services/contact_opt_out) фильтрует ВСЕ будущие
// кампании, поэтому кнопка говорит это прямо, а не прячет за галочкой.
function _ibOptOutHtml(pid, on) {
  const id = Number(pid || 0);
  if (!id) return '';
  if (on) {
    return '<div style="padding:0 16px 16px">'
      + '<div class="li-sub wrap" style="padding-bottom:6px">🚫 В реестре «не писать»: '
      + 'рассылки и приглашения его обходят.</div>'
      + '<button class="btn btn-s" style="width:100%" id="ibOptOut" '
      + 'onclick="inboxOptOut(' + id + ',false)">↩️ Вернуть в рассылки</button>'
      + '<button class="btn btn-s" style="width:100%;margin-top:6px" '
      + 'onclick="openOptOutRegistry()">📋 Весь реестр отказов</button></div>';
  }
  return '<div style="padding:0 16px 16px">'
    + '<button class="btn btn-s" style="width:100%" id="ibOptOut" '
    + 'onclick="inboxOptOut(' + id + ',true)">🚫 Больше не писать</button></div>';
}

async function inboxOptOut(pid, on) {
  if (on && !await askConfirm('Больше не писать этому человеку?\n\n'
      + 'Он выпадет из всех будущих рассылок и приглашений. Отменить можно тем же тапом.')) return;
  const btn = document.getElementById('ibOptOut');
  if (btn) { btn.disabled = true; btn.textContent = on ? '⏳ Записываю…' : '⏳ Возвращаю…'; }
  try {
    await api('/api/miniapp/inbox/' + Number(pid) + '/opt_out',
      {method: 'POST', body: JSON.stringify({on: !!on})});
    toast(on ? '🚫 Записан в реестр «не писать»' : '↩️ Вернули в рассылки');
    refreshInboxThread();
  } catch (e) {
    // Кнопка возвращается в рабочее состояние: один сбой сети не должен
    // превращать отказ в тупик до перезахода.
    if (btn) {
      btn.disabled = false;
      btn.textContent = on ? '🚫 Больше не писать' : '↩️ Вернуть в рассылки';
    }
    toast('⚠️ ' + errRu(e));
  }
}

// Что человек у нас покупал: оплаченные заказы и висящий счёт. Стадия сделки
// из карточки про заказы бота не знает вовсе, и покупателю с неоплаченным
// счётом отвечали как незнакомцу. Суммы приносит сервер уже по валютам
// (services/customer_orders) — экран их не складывает.
// Напоминание об оплате уходит ЖИВОМУ человеку, поэтому сначала подтверждение
// словами, а не сразу отправка. Дверь — уже существующая, та же, что на экране
// заказов: своих предохранителей экран не заводит.
async function inboxRemindPayment(oid) {
  const id = Number(oid || 0);
  if (!id) return;
  if (!await askConfirm('Напомнить покупателю об оплате счёта? Бот напишет ему '
      + 'сам. Чаще одного раза в сутки напоминание не уходит.')) return;
  const btn = _ibEl('ibPayRemind');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Отправляю…'; }
  try {
    await api('/api/miniapp/sales/order/' + id + '/payment_reminder',
      {method: 'POST'});
    toast('💳 Напоминание отправлено');
    if (btn) btn.textContent = '✅ Напоминание отправлено';
  } catch (e) {
    toast('⚠️ ' + errRu(e));
    if (btn) { btn.disabled = false; btn.textContent = '💳 Напомнить об оплате'; }
  }
}
function _ibOrdersLine(o) {
  if (!o || !o.note) return '';
  const warn = !!o.overdue;
  return '<div style="margin:8px 16px 0;padding:8px 10px;border-radius:10px;'
    + 'font-size:var(--fs-sm);background:var(--bg2);color:'
    + (warn ? 'var(--danger)' : 'var(--hint)') + '">'
    + (warn ? '💳 ' : '🧾 ') + esc(o.note)
    + (o.oldest_invoice_at && warn
        ? ' · счёт с ' + esc(dt(o.oldest_invoice_at)) : '')
    + '<div style="margin-top:6px">'
    // Напомнить об оплате — прямо отсюда, той же дверью, что в заказах: у неё
    // свои предохранители (счёт не оплачен, заказ владельца, не чаще раза в
    // сутки), поэтому двойной тап не превращается в давление на человека.
    + (Number(o.waiting_order_id || 0) && !o.reminded_at && !o.remind_unknown
        ? '<button class="btn btn-p" id="ibPayRemind" '
          + 'style="font-size:var(--fs-sm);padding:6px 10px;min-width:0;'
          + 'margin-right:6px" onclick="inboxRemindPayment('
          + Number(o.waiting_order_id) + ')">💳 Напомнить об оплате</button>'
        : '')
    // Напоминание уже уходило сегодня: вместо живой кнопки — когда именно.
    // Кнопка, которую сервер всё равно отклонит, это обещание, а не действие.
    + (o.reminded_at
        ? '<span style="font-size:var(--fs-sm);color:var(--hint);'
          + 'margin-right:6px">✅ Напомнили ' + esc(dt(o.reminded_at)) + '</span>'
        : '')
    + '<button class="btn btn-s" '
    + 'style="font-size:var(--fs-sm);padding:6px 10px;min-width:0" '
    + 'onclick="openSalesManager()">🧾 Заказы</button></div></div>';
}

// Кто это: стадия, сумма сделки и срок напоминания прямо над перепиской.
// Карточка была в двух тапах, а на разборе очереди в них не ходят. Сумма
// печатается СО СВОЕЙ валютой: складывать валюты нельзя, и показывать голое
// число — значит соврать тому, у кого сделки в разных валютах.
function _ibCrmLine(crm) {
  if (!crm) return '';
  const parts = [];
  // Те же слова, что на доске и в карточке: стадия, названная иначе, читается
  // как другая стадия.
  const stages = {lead: 'Лид', contact: 'Контакт', proposal: 'Предложение',
                  negotiation: 'Переговоры', won: 'Выиграно', lost: 'Проиграно'};
  if (crm.stage) parts.push(esc(stages[crm.stage] || crm.stage));
  if (crm.deal_value) {
    parts.push(num(crm.deal_value) + (crm.currency ? ' ' + esc(crm.currency) : ''));
  }
  if (crm.next_reminder_at) {
    parts.push('⏰ ' + esc(dt(crm.next_reminder_at))
      + (crm.next_reminder_text ? ' · ' + esc(crm.next_reminder_text) : ''));
  }
  if (!parts.length) return '';
  return '<div style="margin:8px 16px 0;padding:8px 10px;border-radius:10px;'
    + 'font-size:var(--fs-sm);background:var(--bg2);color:var(--hint)">'
    + '📇 ' + parts.join(' · ') + '</div>';
}

// Откуда он взялся: последняя наша рассылка этому человеку. Первый вопрос
// оператора был «кто это вообще», и ответить на него было нечем: ответивший
// на рассылку и написавший сам выглядели одинаково. Число кампаний здесь не
// украшение — именно так теряют тёплых людей, отправляя им четвёртую подряд.
function _ibOriginLine(o) {
  if (!o || !o.campaign_id) return '';
  const parts = ['Из рассылки «' + esc(o.name) + '»'];
  if (o.sent_at) parts.push(esc(dt(o.sent_at)));
  if (o.variant) parts.push('вариант ' + esc(o.variant));
  const n = Number(o.campaigns || 1);
  // «1 рассылка» писать незачем: это и так видно из первой части строки.
  if (n > 1) parts.push('всего наших рассылок ему: ' + n);
  return '<div style="margin:8px 16px 0;padding:8px 10px;border-radius:10px;'
    + 'font-size:var(--fs-sm);background:var(--bg2);color:var(--hint)">'
    + '📣 ' + parts.join(' · ') + '</div>';
}

// Копирование — единственная честная дверь: copyToClipboard говорит
// «скопировано» только тогда, когда это правда (встроенный браузер Telegram
// даёт clipboard не всегда).
// Кнопка откладывания в самой переписке: и чтобы отложить, и чтобы вернуть.
function _ibSnoozeHtml(t) {
  const pid = Number((t || {}).peer_user_id || 0);
  if (!pid) return '';
  if (t.snoozed_until) {
    return '<div style="padding:0 16px 16px"><button class="btn btn-s" style="width:100%" '
      + 'onclick="ibWake(' + pid + ')">⏰ Отложен · ' + esc(t.snoozed_words || '')
      + ' — вернуть в ждущие</button></div>';
  }
  return '<div style="padding:0 16px 16px"><button class="btn btn-s" style="width:100%" '
    + 'onclick="ibSnooze(' + pid + ')">⏰ Вернусь к этому позже</button></div>';
}

async function ibSnooze(pid) {
  const period = await askChoice('Вернуться к разговору', [
    {value: '3h', label: 'Через 3 часа', sub: 'сегодня же'},
    {value: '1d', label: 'Завтра', sub: 'через сутки'},
    {value: '3d', label: 'Через 3 дня', sub: ''},
    {value: '7d', label: 'Через неделю', sub: ''},
  ]);
  if (!period) return;
  try {
    const d = await api('/api/miniapp/inbox/' + Number(pid) + '/snooze',
      {method: 'POST', body: JSON.stringify({period: period})});
    toast('⏰ Отложено · ' + (d.words || ''));
    openInbox();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Разговор не отложен')); }
}

async function ibWake(pid) {
  try {
    await api('/api/miniapp/inbox/' + Number(pid) + '/wake', {method: 'POST'});
    toast('⏳ Снова в ждущих');
    openInbox();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Разговор не возвращён')); }
}

async function ibCopyDraft() {
  if (!_IB_DRAFT) { toast('⚠️ Черновика нет'); return; }
  await copyToClipboard(_IB_DRAFT, '📋 Черновик скопирован');
}

// Честная попытка открыть профиль без @username: пробуем глубокую ссылку и
// сразу говорим, от чего она зависит. Прежняя кнопка-ссылка молча не делала
// ничего, и это худший из исходов: владелец думает, что сломан Telegram.
function ibOpenInTelegram() {
  if (!_IB_PEER_ID) { toast('⚠️ У собеседника нет ни @username, ни номера'); return; }
  const box = _ibEl('ibAiOut');
  if (box) {
    box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">'
      + 'У человека нет @username, поэтому ссылки t.me нет. Профиль откроется, '
      + 'только если ваш Telegram уже видел его. Не открылся — скопируйте номер '
      + 'и найдите его в Telegram поиском по ID.</div>'
      + '<button class="btn btn-s" style="width:100%" onclick="ibCopyPeerId()">'
      + '📋 Скопировать номер</button>';
  }
  try { window.location.href = 'tg://user?id=' + encodeURIComponent(String(_IB_PEER_ID)); }
  catch (_) { toast('⚠️ Telegram не открыл профиль — скопируйте номер'); }
}

async function ibCopyPeerId() {
  if (!_IB_PEER_ID) { toast('⚠️ Номера нет'); return; }
  await copyToClipboard(String(_IB_PEER_ID), '📋 Номер скопирован');
}
