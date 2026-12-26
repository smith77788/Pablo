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
let _ibListEpoch = 0;
let _ibThreadEpoch = 0, _ibThreadScope = null;
function _ibScopeCurrent(scope) {
  return !!scope?.token && !!scope.proof && scope.proof === _deviceProof && scope === _editorAuth();
}
let _ibAiEpoch = 0;
const _ibSending = new Set();
// Только текущая область авторизации, без записи в хранилище устройства.
const _ibConfirmed = new WeakMap();
const _IB_JOURNAL_WARNING = 'Telegram подтвердил отправку ответа, но запись в журнале не подтверждена. Не отправляйте его повторно.';
function _ibRelay(t) { return (t.channels || []).find(c=>c.source==='relay') || {}; }
function _ibConfirmedReplies(scope,t,create=false) {
  let byPeer=_ibConfirmed.get(scope);
  if (!byPeer && create) _ibConfirmed.set(scope,byPeer=new Map());
  const key=t.peer_user_id+':'+(_ibRelay(t).bot_id||0);
  let replies=byPeer?.get(key);
  if (!replies && create) byPeer.set(key,replies=new Set());
  return replies;
}
function _ibListIsCurrent(epoch) {
  return epoch === _ibListEpoch && document.getElementById('s-inbox')?.classList.contains('show');
}
function _ibThreadIsCurrent(epoch) {
  return epoch === _ibThreadEpoch && _ibScopeCurrent(_ibThreadScope) && !!_ibHost?.closest('.screen.show')
    && _ibHost.getClientRects().length > 0;
}
function _ibShowPaused(body, refreshFn) {
  // Do not paint private messages or mark them read off-screen. If the
  // operator returns via Back, offer retry instead of a permanent spinner.
  if (body.isConnected) body.innerHTML = '<div style="padding:16px" role="status">' +
    'Загрузка прервана при выходе. ' +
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
function _ibValidateList(d, waiting, limit) {
  const {threads,total,waiting:w,unread}=d||{};
  if (![total,w,unread].every(n=>Number.isSafeInteger(n)&&n>=0)||w>total
      || !Array.isArray(threads)||threads.length!==Math.min(waiting?w:total,limit)
      || threads.some(t=>!Number.isSafeInteger(t?.peer_user_id)||t.peer_user_id<1
        || !Array.isArray(t.channels)||t.channels.some(c=>!c||typeof c!=='object')))
    throw Error('Недоступно');
}
function _ibBadge(d) {
  _ibWaitingCount = d?.waiting || 0;
  txt('m-inbox-cnt', !d ? 'Недоступно' : (_ibWaitingCount ? '⏳ ' + num(_ibWaitingCount) + ' ждут' : (d.total ? 'все отвечены' : '')));
}
async function loadInboxBadge() {
  if (Date.now() - _ibBadgeAt < 60e3) return;   // не чаще раза в минуту
  _ibBadgeAt = Date.now();
  const epoch = _ibListEpoch;
  try {
    const d = await api('/api/miniapp/inbox?waiting=1&limit=1');
    if (epoch !== _ibListEpoch) { _ibBadgeAt = 0; return; }
    _ibValidateList(d,true,1);
    _ibBadge(d);
  } catch (_) { _ibBadgeAt = 0; if (epoch === _ibListEpoch) _ibBadge(); }
}

// Вход из подсказки копайлота «N горячих ждут ответа» — сразу фильтр ждущих.
function openInboxWaiting() { return openInbox(true); }

async function openInbox(waiting) {
  _ibTpl = null;   // шаблоны могли поменять на своём экране
  const epoch = ++_ibListEpoch;
  const previousPeer = _ibPeer?.peer_user_id;
  ++_ibThreadEpoch;
  _ibPeer = _ibHost = _ibThreadScope = null;
  _ibRows = [];
  if (waiting !== undefined) _ibWaiting = !!waiting;
  const waitingOnly = _ibWaiting;
  _mountClassicScreen('s-inbox', '📥 Входящие', () => openInbox(), {titleId:true});
  push('s-inbox');
  try { crmAct('look', 's-inbox'); } catch (e) { /* облик CRM — украшение, экран работает и без него */ }
  const body = document.getElementById('s-inbox-body');
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api(waitingOnly ? '/api/miniapp/inbox?waiting=1' : '/api/miniapp/inbox');
    if (!_ibListIsCurrent(epoch)) {
      if (epoch === _ibListEpoch) _ibShowPaused(body, 'openInbox()');
      return;
    }
    _ibValidateList(d,waitingOnly,100);
    _ibBadge(d);
    let out = '<div class="seg" style="margin:8px 16px">' +
      '<div class="seg-opt' + (_ibWaiting ? '' : ' on') + '" role="button" tabindex="0" onclick="openInbox(false)">Все · ' + num(d.total || 0) + '</div>' +
      '<div class="seg-opt' + (_ibWaiting ? ' on' : '') + '" role="button" tabindex="0" onclick="openInbox(true)">⏳ Ждут ответа · ' + num(d.waiting || 0) + '</div>' +
      '</div>';
    // «Прочитать все» — одной кнопкой снять счётчик непрочитанного со всех
    // разговоров, как в Хранилище (vaultReadAll). Раньше каждый приходилось
    // открывать по одному. Ручка та же, что при открытии разговора.
    const _ibUnread = d.threads.filter(function (t) { return Number(t.unread) > 0; });
    if (_ibUnread.length > 1) {
      out += '<div style="margin:0 16px 8px"><button class="btn btn-s" style="width:100%" onclick="inboxReadAll()">' +
        '👁 Прочитать все · ' + num(_ibUnread.length) + '</button></div>';
    }
    if (d.threads.length > 5 || _ibQuery) {
      out += '<div style="margin:0 16px 8px"><input id="ibSearch" class="inp" type="search" ' +
        'placeholder="🔍 Имя, ник или текст" value="' + esc(_ibQuery) + '" oninput="inboxFilter(this.value)" style="width:100%"></div>';
    }
    if (!d.threads.length) {
      out += empty('📥', _ibWaiting ? 'Все ответили' : 'Входящих пока нет',
        'Ответы из активных слушателей, Хранилища бизнес-аккаунта, релея и ботов-продавцов.',
        {label: '📇 К контактам', fn: 'openContacts()'});
      body.innerHTML = out;
      return;
    }
    out += '<div class="ib-split"><div class="ib-list"><div class="lst" style="margin:0 16px">';
    out += d.threads.map(function (t, i) {
      const nm = t.name || (t.username ? '@' + t.username : 'ID ' + t.peer_user_id);
      const ch = (t.channels || []).map(function (c) {
        return (IB_SRC_ICON[c.source] || '•') + ' ' + esc(c.label || '');
      }).join(' · ');
      return '<div class="row ib-row" data-i="' + i + '" role="button" tabindex="0" onclick="openInboxThread(' + i + ')">' +
        '<div class="row-body">' +
          '<div class="row-name">' + (t.waiting ? '⏳ ' : '') + esc(nm) +
            (t.intent_label ? ' <span style="font-size:var(--fs-xs);padding:1px 6px;border-radius:8px;background:var(--sec-bg,rgba(127,127,127,.15))">' +
              (IB_INTENT_ICON[t.intent] || '') + ' ' + esc(t.intent_label) + '</span>' : '') +
            (t.unread ? ' <span style="color:var(--accent);font-size:var(--fs-sm)">· ' + num(t.unread) + ' нов.</span>' : '') + '</div>' +
          '<div class="row-val" style="font-size:var(--fs-sm);color:var(--hint)">' + esc(_ibWhen(t.last_at)) + '</div>' +
        '</div>' +
        '<div style="font-size:var(--fs-md);margin-top:2px;white-space:normal">' + esc(String(t.last_text || '').substring(0, 120)) + '</div>' +
        '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">' + ch + '</div>' +
      '</div>';
    }).join('');
    out += '</div></div>' +
      '<div class="ib-pane" id="s-inbox-pane">' +
        '<div style="padding:40px 16px;text-align:center;color:var(--hint);font-size:var(--fs-md)">Выберите разговор</div>' +
      '</div></div>';
    body.innerHTML = out;
    _ibRows = d.threads;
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
    if (_ibListIsCurrent(epoch)) { _ibRows = []; _ibBadge(); body.innerHTML = errHtml(errRu(e), 'openInbox()'); }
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
  const t = _ibRows[i], scope = _editorAuth();
  if (!t) return;
  if (!_ibScopeCurrent(scope)) { toast('⚠️ Сеанс изменился. Обновите экран.'); return; }
  _ibThreadScope = scope;
  const epoch = ++_ibThreadEpoch;
  _ibPeer = t;
  const nm = t.name || (t.username ? '@' + t.username : 'ID ' + t.peer_user_id);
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
    const d = await api('/api/miniapp/inbox/' + t.peer_user_id,
      {editorScope:scope, editorActive:()=>_ibScopeCurrent(scope)});
    if (!_ibThreadIsCurrent(epoch)) {
      if (epoch === _ibThreadEpoch) _ibShowPaused(body, 'refreshInboxThread()');
      return;
    }
    // Открыли — значит прочитали; ошибка отметки не мешает чтению.
    api('/api/miniapp/inbox/' + t.peer_user_id + '/read', {method: 'POST',
      editorScope:scope, editorActive:()=>_ibThreadIsCurrent(epoch), noAuthReplay:true}).catch(function () {});
    const msgs = d.messages || [];
    let out = '<div style="padding:8px 16px">';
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
      out += '<div style="margin:0 16px 8px;font-size:var(--fs-xs);color:var(--hint)">Показаны только последние сообщения.</div>';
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
        '<p id="ibReplyReceipt" role="status" style="color:var(--hint)"'+
          (_ibConfirmedReplies(scope,t)?.size?'':' hidden')+'>'+_IB_JOURNAL_WARNING+'</p>' +
        '<textarea id="ibReplyText" class="input-bc" rows="3" maxlength="4000" placeholder="Ответ через бота… (Ctrl+Enter — отправить)" style="width:100%" ' +
          'onkeydown="sendOnCtrlEnter(event, sendInboxReply)" oninput="_ibKeepDraft()">' + esc(loadDraft(_ibDraftKey(t))) + '</textarea>' +
        (typeof liveDictationControls === 'function' ? liveDictationControls('inbox') : '') +
        '<button class="btn" style="margin-top:6px;width:100%" onclick="sendInboxReply()">Отправить через бота</button>' +
        '</div>';
    }
    out += '<div style="padding:0 16px 8px">' + telegramAiControls('inbox') + '</div>';
    out += '<div style="display:flex;gap:8px;padding:4px 16px 20px">';
    const link = t.username ? 'https://t.me/' + encodeURIComponent(t.username) : 'tg://user?id=' + t.peer_user_id;
    out += '<a class="btn btn-s" style="flex:1;text-align:center;text-decoration:none;font-size:var(--fs-sm);padding:10px 6px" href="' + esc(link) + '" target="_blank">✈️ Открыть в Telegram</a>';
    const cid = d.contact_id || t.contact_id;
    if (cid) {
      out += '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="openContactTimeline(\'' + esc(cid) + '\')">📇 Карточка клиента</button>';
    }
    out += '</div>';
    // Разбор очереди «ждут ответа» подряд: из разговора — сразу к следующему
    // ждущему, без возврата в список и поиска глазами.
    const nx = inboxNextWaiting(_ibRows, i);
    if (nx >= 0) {
      out += '<div style="padding:0 16px 16px"><button class="btn btn-s" style="width:100%" onclick="openInboxThread(' + nx + ')">' +
        '⏭ Следующий ждущий ответа</button></div>';
    }
    if (!canRelay) {
      out += '<div style="margin:0 16px 16px;font-size:var(--fs-xs);color:var(--hint);line-height:1.4">' +
        'Здесь ответ доступен только через релей бота. Аккаунт занят слушателем; второе подключение оборвёт сессию. ' +
        'Ответьте из Telegram.</div>';
    }
    body.innerHTML = out;
    if (canRelay) _ibQuickReplies();
  } catch (e) {
    if (_ibThreadIsCurrent(epoch)) body.innerHTML = errHtml(errRu(e), 'refreshInboxThread()');
    else if (epoch === _ibThreadEpoch) _ibShowPaused(body, 'refreshInboxThread()');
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
  return bits.length ? '<div style="font-size:var(--fs-xs);color:var(--hint);padding:2px 0 4px">' + bits.join(' · ') + '</div>' : '';
}

async function inboxAiDraft() {
  const t = _ibPeer;
  const box = _ibEl('ibAiOut');
  if (!t || !box) return;
  const epoch = _ibThreadEpoch, aiEpoch = ++_ibAiEpoch;
  const current = () => _ibThreadIsCurrent(epoch) && aiEpoch === _ibAiEpoch
    && box === _ibEl('ibAiOut');
  const initialReply = _ibEl('ibReplyText')?.value, scope = _ibThreadScope;
  box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">⏳ ИИ пишет черновик…</div>';
  try {
    const d = await api('/api/miniapp/inbox/' + t.peer_user_id + '/ai-draft', {method: 'POST', editorScope:scope,
      editorActive:current, noAuthReplay:true});
    if (!current()) return;
    if (!d.draft) {
      box.innerHTML = _ibAiIntent(d.intent) + '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">' + esc(d.reason || 'Черновика нет') + '</div>';
      return;
    }
    const ta = _ibEl('ibReplyText');
    if (ta && ta.value === initialReply && !initialReply.trim()) {
      ta.value = d.draft;
      _ibKeepDraft();
      box.innerHTML = _ibAiIntent(d.intent) + _ibAiBasis(d) + '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">Проверьте черновик в поле ответа и отправьте сами.</div>';
    } else {
      box.innerHTML = _ibAiIntent(d.intent) + _ibAiBasis(d) +
        '<div style="font-size:var(--fs-md);white-space:pre-wrap;background:var(--bg2);border-radius:10px;padding:8px 10px">' + esc(d.draft) + '</div>' +
        '<div style="font-size:var(--fs-xs);color:var(--hint);padding:6px 0">' + (ta ? 'Текст не изменён; скопируйте предложение.' : 'Скопируйте и отправьте из Telegram.') + '</div>';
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
  const scope = _ibThreadScope;
  box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">⏳ ИИ сводит разговор…</div>';
  try {
    const d = await api('/api/miniapp/inbox/' + t.peer_user_id + '/ai-summary', {method: 'POST', editorScope:scope,
      editorActive:current, noAuthReplay:true});
    if (!current()) return;
    box.innerHTML = _ibAiIntent(d.intent) + (d.summary
      ? '<div style="font-size:var(--fs-md);white-space:pre-wrap;background:var(--bg2);border-radius:10px;padding:8px 10px">' + esc(d.summary) + '</div>'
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
    '<span class="preset-chip" role="button" tabindex="0" onclick="inboxSaveTpl()">💾 В шаблоны</span>';
}
function _ibFill(text) {
  const t = _ibPeer || {};
  return tplFill(text, {name: t.name, username: t.username});
}
function inboxUseTpl(k) {
  const t = _ibTpl && _ibTpl[k];
  const ta = _ibEl('ibReplyText');
  if (!t || !ta) return;
  ta.value = _ibFill(t.template && t.template.text);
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

function inboxFilter(q) {
  _ibQuery = String(q || '');
  const needle = _ibQuery.trim().toLowerCase();
  let shown = 0;
  document.querySelectorAll('#s-inbox .ib-row').forEach(function (r) {
    const t = _ibRows[Number(r.dataset.i)] || {};
    const hay = [t.name, t.username ? '@' + t.username : '', t.last_text].join(' ').toLowerCase();
    const ok = !needle || hay.indexOf(needle) >= 0;
    r.style.display = ok ? '' : 'none';
    if (ok) shown++;
  });
  let note = document.getElementById('ibSearchNone');
  if (!note) {
    const list = document.querySelector('#s-inbox .ib-list .lst');
    if (!list) return shown;
    note = document.createElement('div');
    note.id = 'ibSearchNone';
    note.style.cssText = 'padding:16px;text-align:center;color:var(--hint);font-size:var(--fs-md)';
    note.textContent = 'Ничего не найдено';
    list.appendChild(note);
  }
  note.style.display = shown ? 'none' : '';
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
  const t = _ibPeer, scope = _ibThreadScope;
  const sameOwner = () => _ibScopeCurrent(scope);
  if (t && !sameOwner()) { toast('⚠️ Сеанс изменился. Обновите экран.'); return; }
  const el = _ibEl('ibReplyText');
  const original = el?.value || '';
  const text = original.trim();
  if (!t || !el || !text) { toast('Напишите ответ'); return; }
  if (_ibSending.has(t.peer_user_id)) return;
  if (_ibConfirmedReplies(scope,t)?.has(text)) { toast('⚠️ '+_IB_JOURNAL_WARNING); return; }
  const uncertain = () => toast('⚠️ Отправка не подтверждена. Проверьте переписку перед повтором.');
  const epoch = _ibThreadEpoch;
  _ibSending.add(t.peer_user_id);
  const relay = _ibRelay(t);
  try {
    const d = await api('/api/miniapp/inbox/' + t.peer_user_id + '/reply', {
      method: 'POST', body: JSON.stringify({text: text, bot_id: relay.bot_id || 0}),
      editorScope: scope, editorActive: sameOwner, noAuthReplay: true});
    if (!sameOwner()) return;
    if (d?.ok !== true) { uncertain(); return; }
    toast('✅ Отправлено');
    if (loadDraft(_ibDraftKey(t)) === original) clearDraft(_ibDraftKey(t));
    // Ответили — разговор больше не ждёт; без этого «Следующий ждущий»
    // из соседнего разговора вёл бы обратно сюда.
    t.waiting = false;
    const i = _ibRows.indexOf(t);
    if (i >= 0 && _ibThreadIsCurrent(epoch) && el.value === original) openInboxThread(i);
  } catch (e) {
    if (!sameOwner()) return;
    if (e?.status===503 && e.code==='delivery_record_unavailable') {
      _ibConfirmedReplies(scope,t,true).add(text);
      if (_ibPeer && _ibConfirmedReplies(scope,_ibPeer)?.size) {
        const warning=_ibEl('ibReplyReceipt');
        if (warning) warning.hidden=false;
      }
      toast('⚠️ '+_IB_JOURNAL_WARNING);
    } else uncertain();
  } finally {
    _ibSending.delete(t.peer_user_id);
  }
}
