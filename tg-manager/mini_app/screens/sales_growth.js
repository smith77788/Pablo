// Экран «Рост продаж»: инструменты владельца, которые до сих пор жили только
// в боте. Каждый отвечает на один вопрос о деньгах и открывается по ссылке с
// меткой в том же боте, что обслуживает это приложение.
//
// ЧЕСТНОСТЬ ЭКРАНА. Имя бота приложение узнаёт из своей же конфигурации
// (window._botUsername). Если его нет, кнопки не притворяются рабочими: вместо
// них показана сама команда, которую владелец отправит боту руками.



function growthOpen(param) {
  const user = (typeof window !== 'undefined' && window._botUsername) ? String(window._botUsername) : '';
  if (!user) { toast('⚠️ Имя бота неизвестно: отправьте команду боту сами'); return; }
  const url = 'https://t.me/' + user.replace(/^@/, '') + '?start=' + encodeURIComponent(param);
  try { tg.openTelegramLink(url); } catch (e) { toast('⚠️ Не удалось открыть бота'); }
}

// Какой раздел этого экрана отвечает на тот же вопрос, что команда бота.
// Ключи в кавычках нарочно: имя функции в ключе объекта разрезатель ленивых
// кусков принял бы за ссылку и оставил функцию в первом открытии.
function growthFoldOf(tool) {
  return ({
    'verdict': 'growthSources',
    'hours': 'growthHours',
    'buyer': 'growthBuyers',
    'authors': 'growthAuthors',
  })[tool] || '';
}

// Открыть свой раздел и показать его, а не просто развернуть где-то внизу.
function growthJump(id) {
  growthOpenFold(id);
  const box = document.getElementById(id);
  if (box && box.scrollIntoView) box.scrollIntoView({block: 'center', behavior: 'smooth'});
}

function growthRows() {
  const GROWTH_TOOLS = [
  ['verdict', '⚖️', 'Вердикт по источнику', 'Доливать бюджет или остановить. Моложе суток — «рано», мало людей — вердикта нет вовсе.'],
  ['buyer', '🧍', 'Цена живого покупателя', 'Сколько стоит не подписчик, а тот, кто написал и купил.'],
  ['adwords', '🗣', 'Реклама из слов покупателей', 'Объявления из настоящих фраз тех, кто купил, и метка на каждый вариант.'],
  ['adpost', '↩️', 'Продажа обратно в рекламу', 'Подтверждённая продажа уходит в отчёт рекламщика без данных клиента.'],
  ['authors', '✍️', 'Оплата авторам за продажу', 'Сколько подтверждённых продаж принёс каждый автор по своей ссылке.'],
  ['hours', '🕒', 'Карта потерь по часам', 'В какие часы недели заявки приходят, а ответов нет.'],
  ['plan', '📋', 'Смена по прогнозу', 'Кого и когда ставить в смену по собственному потоку диалогов.'],
  ['aicost', '💸', 'Цена ошибки ИИ', 'Во что обошлись бы ошибки, которые поймал страж ответов.'],
  ['quarter', '🏘', 'Торговый квартал', 'Сосед по кварталу с товаром, которого нет у вас.'],
  ['buy', '🛒', 'Личный закупщик', 'Обход опубликованных витрин по словам запроса.'],
  ['morning', '🎙', 'Утренний голос', 'Спросить голосом «что вчера» и получить цифры с одной просьбой.'],
];
  const known = (typeof window !== 'undefined' && window._botUsername) ? true : false;
  return GROWTH_TOOLS.map(function (t) {
    // Четыре инструмента уже считаются на этом же экране. Отправлять за ними
    // в бота значило бы врать строкой: такая строка открывает свой раздел
    // здесь и говорит «ниже», а не «›».
    const here = growthFoldOf(t[0]);
    const right = here
      ? '<div class="row-right" style="white-space:normal">ниже</div>'
      : (known
        ? '<div class="row-right">›</div>'
        : '<div class="row-right" style="white-space:normal">/' + esc(t[0]) + '</div>');
    const tap = here
      ? ' tap" onclick="growthJump(\'' + here + '\')" role="button" tabindex="0"'
      : (known ? ' tap" onclick="growthOpen(\'' + t[0] + '\')" role="button" tabindex="0"' : '"');
    return '<div class="row' + tap + '>'
      + '<div class="row-ico">' + t[1] + '</div>'
      + '<div class="row-body"><div class="row-name">' + esc(t[2]) + '</div>'
      + '<div class="row-val" style="white-space:normal">' + esc(t[3]) + '</div></div>'
      + right + '</div>';
  }).join('');
}

// A report belongs to the authenticated proof and the latest visible read.
let _growthView;
function _growthCheck() {
  const v = _growthView;
  if (!v) return;
  const lost = !TK || !v.scope.proof || v.scope.token !== TK || v.scope !== _editorScope || v.scope.proof !== _editorProof()
    || v.scope.proof !== _deviceProof;
  for (const id of ['growthKpi','growthSources','growthHours']) {
    const box = document.getElementById(id);
    if (!box) continue;
    if (lost || box._growthRead && (!v.screen.classList.contains('show') || box._growthRead.nav !== STACK_REV)) {
      box._growthRead = null;
      box.innerHTML = errHtml(lost ? 'Сеанс изменился' : 'Отчёт не завершён', 'openSalesGrowth()');
    }
  }
  if (lost) _growthView = null;
}
function _growthBegin(id) {
  const scope = _editorAuth();
  _growthCheck();
  const v = _growthView, box = document.getElementById(id);
  if (!v || v.scope !== scope || !box || !v.screen.classList.contains('show')) return;
  const read = box._growthRead = {nav:STACK_REV};
  const current = () => {
    _growthCheck();
    return v === _growthView && scope === _editorAuth() && box._growthRead === read
      && document.getElementById(id) === box && read.nav === STACK_REV && v.screen.classList.contains('show');
  };
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  return {box, current, opts:{editorScope:scope,editorActive:current}, done:()=> {
    if (box._growthRead === read) box._growthRead = null;
  }};
}

async function growthNumbers() {
  // Числа тех же инструментов, но прямо здесь. Не ответил сервер — строка
  // честно говорит об этом, а не показывает ноль.
  const read = _growthBegin('growthKpi');
  if (!read) return;
  const {current,opts,done} = read;
  try {
    const d = await api('/api/miniapp/sales_growth/summary', opts);
    if (!current()) return;
    const y = d.yesterday || {};
    const money = Object.keys(y.money || {}).sort()
      .map(function (c) { return Math.floor((y.money[c] || 0) / 100) + ' ' + c; }).join(', ');
    const src = d.sources || {};
    // «Ждут ответа» — единственное число, с которым можно что-то сделать прямо
    // сейчас: карточка ведёт во «Входящие», отобранные по ждущим. Остальные
    // карточки никуда не ведут и кликабельными не притворяются.
    const waiting = Number(d.waiting || 0);
    // Куда двинулось число со вчера на позавчера. Решает сервер: позавчера
    // могло не быть вовсе, и тогда стрелки нет — пустой день не выдаём за
    // падение, а первый день работы за рост.
    const ch = d.change || {};
    const arrow = function (where) {
      if (where === 'вверх') return ' <span style="color:var(--green)">↑</span>';
      if (where === 'вниз') return ' <span style="color:var(--danger)">↓</span>';
      return '';
    };
    const moneyWhere = Object.keys(ch.money || {}).map(function (c) {
      return (ch.money[c] || {}).where; });
    const moneyArrow = (moneyWhere.length === 1) ? arrow(moneyWhere[0]) : '';
    const since = ch.known
      ? 'вчера, позавчера было ' + num(ch.orders_was || 0)
      : 'вчера, сравнивать не с чем';
    txt('growthKpi',
      '<div class="kpi-card' + (waiting ? ' tap" onclick="openInboxWaiting()" role="button" tabindex="0"' : '"')
      + '><div class="kpi-val">' + num(waiting) + '</div>'
      + '<div class="kpi-lbl">ждут ответа' + (waiting ? ' ›' : '') + '</div></div>'
      + '<div class="kpi-card"><div class="kpi-val">' + num(y.orders || 0) + arrow(ch.orders) + '</div>'
      + '<div class="kpi-lbl">заказов ' + esc(since) + '</div></div>'
      + '<div class="kpi-card"><div class="kpi-val" style="font-size:var(--fs-lg)">'
      + (money ? esc(money) : 'ноль') + moneyArrow + '</div><div class="kpi-lbl">денег вчера</div></div>'
      + '<div class="kpi-card"><div class="kpi-val">' + num(src.judged || 0) + ' из '
      + num(src.seen || 0) + '</div><div class="kpi-lbl">источников можно судить</div></div>');
  } catch (e) {
    if (!current()) return;
    txt('growthKpi', '<div class="hint" style="grid-column:1/-1">Цифры сейчас не '
      + 'пришли: ' + esc(errRu(e)) + '. Сами инструменты ниже работают.</div>');
  } finally { done(); }
}

// Сами вердикты по источникам прямо в приложении. Раньше экран говорил
// «3 из 7 можно судить» и отправлял за списком в бота. Расчёт тот же самый
// (services/source_verdict), поэтому слова здесь и в боте не разойдутся.
async function growthSources() {
  const read = _growthBegin('growthSources');
  if (!read) return;
  const {box,current,opts,done} = read;
  try {
    const d = await api('/api/miniapp/sales_growth/sources', opts);
    if (!current()) return;
    const rows = d.sources || [];
    if (!rows.length) {
      box.innerHTML = '<div class="hint">По ссылкам кампаний пока никто не '
        + 'приходил — судить не о чем.</div>';
      return;
    }
    box.innerHTML = '<div class="lst">' + rows.map(function (r) {
      const avg = Object.keys(r.average || {}).sort().map(function (c) {
        return Math.floor((r.average[c] || 0) / 100) + ' ' + c; }).join(', ');
      // Оговорка про нехватку данных не прячется: вердикта нет — сказано, почему.
      const why = (r.verdict === 'early')
        ? 'прошло меньше суток (' + num(r.hours || 0) + ' ч) — сужу через сутки'
        : (r.verdict === 'thin')
          ? 'людей мало для вывода: нужно хотя бы ' + num(d.min_people || 0)
          : (r.verdict === 'wait')
            ? 'от остальных источников отличается не больше, чем бывает от случайности'
            : '';
      return '<div class="row"><div class="row-body">'
        + '<div class="row-name">' + esc(r.label || '') + ' ' + esc(r.name || 'без названия') + '</div>'
        + '<div class="row-val" style="white-space:normal">пришло ' + num(r.people || 0)
        + ', написали ' + num(r.replied || 0) + ', купили ' + num(r.buyers || 0)
        + (avg ? ' · средний заказ ' + esc(avg) : '')
        + (why ? '<br>' + esc(why) : '') + '</div></div></div>';
    }).join('') + '</div>';
  } catch (e) {
    if (!current()) return;
    // Из ошибки нужен выход, а не один текст: кнопка «повторить» на том же
    // вызове, и подсказка, что тот же отчёт есть в боте.
    box.innerHTML = errHtml(errRu(e), 'growthSources()')
      + '<div class="hint">Тот же отчёт есть в боте по команде /verdict.</div>';
  } finally { done(); }
}

// Карта потерь по часам — в приложении. Расчёт тот же (services/hour_map):
// час без данных не оценивается, мерило — верхняя треть часов, а не один
// удачный час. Сумма — оценка недобора, и это сказано словом.
async function growthHours() {
  const read = _growthBegin('growthHours');
  if (!read) return;
  const {box,current,opts,done} = read;
  try {
    const d = await api('/api/miniapp/sales_growth/hours', opts);
    if (!current()) return;
    if (!d.measured) {
      box.innerHTML = '<div class="hint">Часов с данными пока меньше трёх: '
        + 'сравнивать не с чем. Час оценивается от ' + num(d.min_dialogs || 0)
        + ' диалогов.</div>';
      return;
    }
    const top = d.top || [];
    if (!top.length) {
      box.innerHTML = '<div class="hint">Часов хуже лучших не нашлось.</div>';
      return;
    }
    box.innerHTML = '<div class="lst">' + top.map(function (r) {
      return '<div class="row"><div class="row-body">'
        + '<div class="row-name">' + esc(r.day || '') + ', ' + num(r.hour || 0) + ':00</div>'
        + '<div class="row-val" style="white-space:normal">диалогов ' + num(r.dialogs || 0)
        + ', заказов ' + num(r.orders || 0) + ' · недобор около '
        + num(Math.floor((r.cents || 0) / 100)) + ' ' + esc(r.currency || '')
        + '</div></div></div>';
    }).join('') + '</div>'
      + (d.hint ? '<div class="hint">' + esc(d.hint) + '</div>' : '');
  } catch (e) {
    if (!current()) return;
    box.innerHTML = errHtml(errRu(e), 'growthHours()')
      + '<div class="hint">Та же карта есть в боте по команде /hours.</div>';
  } finally { done(); }
}

// Цена живого покупателя по каждой ссылке. Расчёт тот же
// (services/live_buyer): цены нет, пока не внесён расход или пока нет
// покупателей, и доля оставшихся считается только среди тех, кому уже есть
// неделя. Ноль вместо «неизвестно» здесь был бы враньём о рекламе.
async function growthBuyers() {
  const box = document.getElementById('growthBuyers');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/sales_growth/buyers');
    const rows = d.links || [];
    if (!rows.length) {
      box.innerHTML = '<div class="hint">Ссылок кампаний пока нет — считать '
        + 'цену покупателя не по чему.</div>';
      return;
    }
    box.innerHTML = '<div class="lst">' + rows.map(function (r) {
      const price = (r.per_buyer === null || r.per_buyer === undefined)
        ? (r.spent_cents ? 'покупателей ещё нет' : 'расход не внесён')
        : Math.floor(r.per_buyer / 100) + ' ' + esc(r.spent_currency || '') + ' за покупателя';
      const stay = (r.share === null || r.share === undefined)
        ? 'неделя ещё не прошла'
        : Math.round(r.share * 100) + '% остались через ' + num(d.settle_days || 0) + ' дн.';
      return '<div class="row"><div class="row-body">'
        + '<div class="row-name">' + esc(r.name || 'без названия') + '</div>'
        + '<div class="row-val" style="white-space:normal">' + esc(price)
        + '<br>пришло ' + num(r.came || 0) + ', написали ' + num(r.wrote || 0)
        + ', купили ' + num(r.buyers || 0) + ' · ' + esc(stay)
        + '</div></div></div>';
    }).join('') + '</div>';
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'growthBuyers()')
      + '<div class="hint">Тот же отчёт есть в боте по команде /buyer.</div>';
  }
}

// Раздел отчёта: сначала кнопка, по нажатию — сам отчёт. Кнопка говорит, что
// под ней, а не «подробнее»: иначе непонятно, стоит ли ждать расчёта.
// Подписи лежат внутри функции: наверху файла они стоили бы байтов при
// первом открытии приложения, а нужны только на этом экране.
// Ключи здесь нарочно не совпадают с именами функций: имя функции в ключе
// объекта разрезатель ленивых кусков считает ссылкой-значением и оставляет
// всю функцию в странице, то есть в первом открытии приложения у всех.
function growthFoldLabel(id) {
  return ({
    'growthSources': 'Показать вердикты по источникам',
    'growthHours': 'Показать, где теряются часы',
    'growthBuyers': 'Показать цену покупателя',
    'growthAuthors': 'Показать, что принесли авторы',
  })[id] || 'Показать';
}

function growthFold(id) {
  const box = document.getElementById(id);
  if (!box) return;
  // Признак «уже загружен» живёт на самом блоке, а не в глобальной
  // переменной: новая переменная наверху файла утянула бы весь модуль в
  // первое открытие приложения.
  box.dataset.loaded = '';
  const label = growthFoldLabel(id);
  box.innerHTML = '<button class="btn btn-s" style="width:100%" '
    + 'onclick="growthOpenFold(\'' + id + '\')">' + esc(label) + '</button>';
}

function growthOpenFold(id) {
  const box = document.getElementById(id);
  if (!box || box.dataset.loaded) return;   // уже открыт — второй запрос ни к чему
  box.dataset.loaded = '1';
  if (id === 'growthSources') return growthSources();
  if (id === 'growthHours') return growthHours();
  if (id === 'growthBuyers') return growthBuyers();
  if (id === 'growthAuthors') return growthAuthors();
}

// Что принёс каждый автор по своей ссылке. Расчёт тот же
// (services/author_payouts): без ставки выплаты не считаются вовсе, а
// ставка в другой валюте по курсу не пересчитывается — об этом сказано, а
// не придумана цифра.
async function growthAuthors() {
  const box = document.getElementById('growthAuthors');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/sales_growth/authors');
    const rows = d.authors || [];
    if (!rows.length) {
      box.innerHTML = '<div class="hint">За ' + num(d.days || 0) + ' дней продаж '
        + 'по авторским ссылкам не было.</div>';
      return;
    }
    box.innerHTML = '<div class="hint">Ставка: ' + esc(d.rate || '') + '</div><div class="lst">'
      + rows.map(function (r) {
        const money = Object.keys(r.money || {}).sort().map(function (c) {
          return Math.floor((r.money[c] || 0) / 100) + ' ' + c; }).join(', ');
        const pay = Object.keys(r.payouts || {}).sort().filter(function (c) {
          return r.payouts[c] !== null && r.payouts[c] !== undefined;
        }).map(function (c) {
          return Math.floor(r.payouts[c] / 100) + ' ' + c; }).join(', ');
        const payLine = pay ? 'к выплате: ' + pay
          : (d.has_rate ? 'выплату по этой валюте не считаю: ставка в другой валюте'
                        : 'выплаты не считаю: ставка не задана');
        return '<div class="row"><div class="row-body">'
          + '<div class="row-name">' + esc(r.name || r.param || 'без названия') + '</div>'
          + '<div class="row-val" style="white-space:normal">пришло ' + num(r.people || 0)
          + ', продаж ' + num(r.orders || 0) + (money ? ' на ' + esc(money) : '')
          + '<br>' + esc(payLine) + '</div></div></div>';
      }).join('') + '</div>';
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'growthAuthors()')
      + '<div class="hint">Тот же отчёт есть в боте по команде /authors.</div>';
  }
}

// Переключатель утреннего голоса. Он жил только в боте командой: владелец,
// открывший приложение, выключить утреннюю сводку не мог никак. Ключ и
// функция те же, что у бота, поэтому состояния не разойдутся.
async function growthMorning() {
  const box = document.getElementById('growthMorning');
  if (!box) return;
  try {
    const d = await api('/api/miniapp/sales_growth/morning');
    growthMorningRow(!!d.on);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'growthMorning()');
  }
}

function growthMorningRow(on) {
  const box = document.getElementById('growthMorning');
  if (!box) return;
  box.innerHTML = '<div class="row"><div class="row-body">'
    + '<div class="row-name">🎙 Утренний голос</div>'
    + '<div class="row-val" style="white-space:normal">Утром приходят вчерашние '
    + 'цифры и одна просьба. Голосом, если озвучка подключена, иначе текстом.</div>'
    + '</div><button class="btn btn-s" onclick="growthMorningSet(' + (on ? 'false' : 'true')
    + ')">' + (on ? 'Выключить' : 'Включить') + '</button></div>';
}

async function growthMorningSet(on) {
  const box = document.getElementById('growthMorning');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/sales_growth/morning',
      {method: 'POST', body: JSON.stringify({on: !!on})});
    // Рисуем то, что ответил сервер, а не то, что нажали: иначе экран
    // показывал бы несделанное.
    growthMorningRow(!!d.on);
    toast(d.on ? '✅ Утренний голос включён' : 'Утренний голос выключен');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'growthMorning()');
  }
}

function openSalesGrowth() {
  push('s-salesgrowth');
  const screen = document.getElementById('s-salesgrowth'), scope = _editorAuth();
  if (!globalThis._resetGrowthReads) {
    globalThis._resetGrowthReads = _growthCheck;
    for (const event of ['focus','pageshow','storage']) window.addEventListener(event,_growthCheck);
    document.addEventListener('visibilitychange',_growthCheck);
    new MutationObserver(_growthCheck).observe(screen,{attributes:true,attributeFilter:['class']});
  }
  _growthView = {scope,screen};
  _growthCheck();
  txt('growthList', growthRows());
  growthNumbers();
  // Три тяжёлых отчёта (источники, часы, покупатели) считаются по данным за
  // недели, и раньше все три уходили на сервер при каждом открытии экрана.
  // Теперь каждый грузится по нажатию: четыре числа сверху приходят сразу,
  // а отчёт — когда он нужен. Уже загруженный раздел повторно не грузится.
  growthFold('growthSources');
  growthFold('growthHours');
  growthFold('growthBuyers');
  growthFold('growthAuthors');
  growthMorning();
  txt('growthNote', (typeof window !== 'undefined' && window._botUsername)
    ? 'Каждый экран открывается в боте и говорит, что посчитано, а что оценка. Там, где данных мало, ответа не будет — это честнее, чем цифра наугад.'
    : 'Имя бота приложению сейчас неизвестно, поэтому рядом стоит команда: отправьте её боту сами. Кнопок, которые никуда не ведут, здесь нет.');
}
