// ── Живые значки на вкладках (screens/tab_badges.js) ───────────────────────
// Нижние вкладки были статичны: ни «Итоги», ни «Аккаунты», ни «Сообщения» не
// говорили, что там что-то изменилось. Узнать, не ограничили ли аккаунт и не
// идёт ли рассылка, можно было только открыв экраны по очереди — а зайдя в
// приложение, владелец хочет знать ровно одно: есть ли где-то то, с чем надо
// что-то делать.
//
// Числа берутся ОДНОЙ ручкой на весь таббар (`/api/miniapp/badges`): значки
// обновляются вместе, поэтому три запроса означали бы три круга по сети на
// каждое обновление. Ноль значит «нечего показать» — значок прячется, а не
// показывает нуль: «0» на вкладке читается как сообщение, которого нет.
'use strict';

// Счётчик → вкладка, на которой он висит. Операции лежат в «Разделах».
const TAB_BADGE_OF = {
  notifications: 't-home',
  accounts: 't-accounts',
  broadcasts: 't-broadcasts',
  operations: 't-more',
};
// Тон значка. Красный — только беда, которую чинит владелец (аккаунты).
// Непрочитанное и идущая работа — спокойный цвет: красная «8» на «Итогах»
// читалась как поломка, хотя там просто новые события (жалоба 07.12.2026).
const TAB_BADGE_TONE = {
  notifications: 'info',
  accounts: 'bad',
  broadcasts: 'info',
  operations: 'info',
};
const TAB_BADGE_EVERY = 60e3;   // как часто спрашиваем сами
let _tabBadgeAt = 0;
let _tabBadgeInFlight = null;

// Последние числа — чтобы экран мог сказать, ОТКУДА его значок.
let TAB_BADGE_COUNTS = {};

// Что стоит за каждым значком и куда он ведёт. Значок без этого — красная
// цифра, которой внутри раздела не соответствует ничего: владелец читает её
// как поломку («нажал Разделы, там 1, а там ничего нет»). Текст называет
// причину, кнопка открывает ровно те строки, которые эту цифру и дали.
const TAB_BADGE_SOURCE = {
  operations: {
    slot: 'badgeSrc-more', icon: '⚙️',
    text: n => 'В работе ' + n + ' ' + plural(n, 'операция', 'операции', 'операций'),
    hint: 'Цифра погаснет сама, когда операции закончатся.',
    cta: 'Открыть операции', fn: 'badgeGoOperations()',
  },
  accounts: {
    slot: 'badgeSrc-accounts', icon: '📱',
    text: n => n + ' ' + plural(n, 'аккаунт требует', 'аккаунта требуют', 'аккаунтов требуют') + ' внимания',
    hint: 'Бан, спамблок, слетевшая сессия или мёртвый прокси.',
    cta: 'Показать их', fn: 'badgeGoAccounts()',
  },
  broadcasts: {
    slot: 'badgeSrc-broadcasts', icon: '📢',
    text: n => 'Идёт ' + n + ' ' + plural(n, 'рассылка', 'рассылки', 'рассылок'),
    hint: 'Цифра погаснет сама, когда рассылки закончатся.',
    cta: 'Открыть рассылки', fn: 'badgeGoBroadcasts()',
  },
};

// Куда ведёт каждая полоса. Срез аккаунтов — тот же, которым считан значок
// (filter=attention на сервере), иначе список покажет не тех, кого обещала
// цифра.
function badgeGoOperations() {
  // opsGo открывает очередь сразу на срезе. 'active' = pending+running — ровно
  // то, что посчитал значок; отдельного чипа с таким срезом нет, и это честнее
  // чипа «Работают», который показал бы меньше, чем обещала цифра.
  if (typeof opsGo === 'function') opsGo('active');
  else goTab('more');
}
function badgeGoAccounts() {
  if (typeof healthGoAccounts === 'function') healthGoAccounts('attention');
}
function badgeGoBroadcasts() {
  goTab('broadcasts');
  if (typeof loadBroadcasts === 'function') loadBroadcasts();
}

// «Видел» — тихие уведомления (screens/quiet_notices.js). Без помощника
// (стенды) всё просто показывается.
function _badgeQuiet(key, n) {
  return typeof quietHidden === 'function' && quietHidden(key, n);
}

// Полоса-источник на экране, которому принадлежит значок. Одна строка:
// что случилось, куда идти и «×». Пояснение — во всплывающей подсказке:
// абзац под каждой полосой делал экран стеной текста.
function renderBadgeSource(key, n) {
  const src = TAB_BADGE_SOURCE[key];
  if (!src) return;
  const box = document.getElementById(src.slot);
  if (!box) return;
  const num = Number(n) || 0;
  if (!num) { box.innerHTML = ''; return; }
  // Владелец сказал «видел» — молчим, пока число не вырастет.
  if (_badgeQuiet('src:' + key, num)) { box.innerHTML = ''; return; }
  const tone = TAB_BADGE_TONE[key] === 'bad' ? '' : ' is-info';
  box.innerHTML = '<div class="badge-src' + tone + '" role="status" title="' + esc(src.hint) + '">'
    + '<span class="badge-src-ico" aria-hidden="true">' + src.icon + '</span>'
    + '<span class="badge-src-body"><b>' + esc(src.text(num)) + '</b></span>'
    + '<button class="btn btn-s badge-src-btn" onclick="' + src.fn + '">'
    + esc(src.cta) + '</button>'
    + '<button type="button" class="badge-src-x" aria-label="Скрыть, пока не станет больше"'
    + ' onclick="badgeSrcHide(\'' + key + '\')">×</button></div>';
}

// «×» на полосе: прячет её и цифру на вкладке, пока число не вырастет.
function badgeSrcHide(key) {
  const n = Number(TAB_BADGE_COUNTS[key]) || 0;
  if (typeof quietAck === 'function') {
    quietAck('src:' + key, n);
    quietAck('tab:' + key, n);
  }
  renderBadgeSource(key, n);
  setTabBadge(key, n);
}

// Открыл вкладку — значит увидел её числа. Непрочитанное и идущая работа
// после этого не горят, пока не появится новое; беда (аккаунты) горит, пока
// её не признают «×» на полосе — один взгляд на вкладку её не чинит.
function tabBadgeSeen(tab) {
  Object.keys(TAB_BADGE_OF).forEach(k => {
    if (TAB_BADGE_OF[k] !== 't-' + tab || TAB_BADGE_TONE[k] === 'bad') return;
    if (!(k in TAB_BADGE_COUNTS)) return;
    if (typeof quietAck === 'function') quietAck('tab:' + k, TAB_BADGE_COUNTS[k]);
    setTabBadge(k, TAB_BADGE_COUNTS[k]);
  });
}

function setTabBadge(key, n) {
  const tab = document.getElementById(TAB_BADGE_OF[key] || '');
  if (!tab) return;
  let el = tab.querySelector('.tab-badge');
  if (!el) {
    el = document.createElement('span');
    el.className = 'tab-badge';
    tab.appendChild(el);
  }
  const num = Number(n) || 0;
  const bad = TAB_BADGE_TONE[key] === 'bad';
  // Увиденное или скрытое «×» гаснет совсем, пока число не вырастет:
  // владелец просил именно «скрыть», а не «приглушить» (07.12.2026). Сама
  // беда остаётся видна на экране — в счётчиках «Мёртвые», «Спамблок».
  const seen = num > 0 && _badgeQuiet('tab:' + key, num);
  el.className = 'tab-badge' + (bad ? '' : ' is-info');
  el.textContent = num > 99 ? '99+' : String(num);
  el.style.display = num && !seen ? '' : 'none';
  // Вкладка со значком обязана называть его вслух: иначе человек со
  // скринридером слышит «Аккаунты», а не «Аккаунты, 3 требуют внимания».
  tab.setAttribute('aria-label', (tab.querySelector('.tab-lbl')
    ? tab.querySelector('.tab-lbl').textContent : key)
    + (num ? ', требуют внимания: ' + num : ''));
}

function refreshTabBadges(force) {
  // Таймер, возврат в приложение и online могут сработать в один момент.
  // Делим один запрос: запоздалый старый ответ не сотрёт свежий статус.
  if (_tabBadgeInFlight) return _tabBadgeInFlight;
  if (!force && Date.now() - _tabBadgeAt < TAB_BADGE_EVERY) return;
  _tabBadgeInFlight = loadTabBadgeSnapshot().finally(() => {
    _tabBadgeInFlight = null;
    if (typeof opLiveBarTick === 'function') opLiveBarTick();
  });
  return _tabBadgeInFlight;
}

async function loadTabBadgeSnapshot() {
  try {
    const d = await api('/api/miniapp/badges');
    if (!d || typeof d !== 'object' || Array.isArray(d)) throw new Error('Invalid badge response');
    TAB_BADGE_COUNTS = { ...d };
    Object.keys(TAB_BADGE_OF).forEach(k => {
      if (k === 'operations' && d.operations_unavailable) {
        // Ошибка чтения не означает, что очередь теперь пуста. Убираем
        // неподтверждённое число, но явно сохраняем статус и путь к очереди.
        delete TAB_BADGE_COUNTS[k];
        setTabBadge(k, 0);
        const tab = document.getElementById(TAB_BADGE_OF[k]);
        if (tab) tab.setAttribute('aria-label', 'Разделы, статус очереди недоступен');
        const box = document.getElementById(TAB_BADGE_SOURCE[k].slot);
        if (box) box.innerHTML =
          '<div class="badge-src" role="status"><span class="badge-src-body">'
          + '<b>Статус очереди недоступен</b></span>'
          + '<button class="btn btn-s badge-src-btn" onclick="badgeGoOperations()">'
          + 'Открыть операции</button></div>';
        return;
      }
      setTabBadge(k, d[k]);
      renderBadgeSource(k, d[k]);
    });
    // Значок на вкладке, которую владелец сейчас и смотрит, — шум.
    if (typeof CUR !== 'undefined' && CUR) tabBadgeSeen(CUR);
    // Колокольчик берёт число из того же ответа, без второго запроса.
    if (typeof setNotifBadge === 'function') setNotifBadge(Number(d.notifications) || 0);
    if (d.op_unavailable || typeof d.op === 'undefined') {
      if (typeof markOpLiveBarStale === 'function') markOpLiveBarStale();
    } else if (typeof renderOpLiveBar === 'function') {
      renderOpLiveBar(d.op);
    }
    _tabBadgeAt = Date.now();
  } catch (_) {
    _tabBadgeAt = 0;
    if (typeof markOpLiveBarStale === 'function') markOpLiveBarStale();
  }
}

function tabBadgesInit() {
  if (tabBadgesInit.done) return;
  tabBadgesInit.done = true;
  refreshTabBadges(true);
  setInterval(() => refreshTabBadges(true), TAB_BADGE_EVERY);
  // Возврат в приложение — главный момент, когда числа устарели: телефон
  // держал мини-апп в фоне, пока операции шли.
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshTabBadges(true);
  });
  window.addEventListener('online', () => refreshTabBadges(true));
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', tabBadgesInit);
} else {
  tabBadgesInit();
}
