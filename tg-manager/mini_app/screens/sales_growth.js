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

async function growthNumbers() {
  // Числа тех же инструментов, но прямо здесь. Не ответил сервер — строка
  // честно говорит об этом, а не показывает ноль.
  try {
    const d = await api('/api/miniapp/sales_growth/summary');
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
    txt('growthKpi', '<div class="hint" style="grid-column:1/-1">Цифры сейчас не '
      + 'пришли: ' + esc(errRu(e)) + '. Сами инструменты ниже работают.</div>');
  }
}

// Сами вердикты по источникам прямо в приложении. Раньше экран говорил
// «3 из 7 можно судить» и отправлял за списком в бота. Расчёт тот же самый
// (services/source_verdict), поэтому слова здесь и в боте не разойдутся.
async function growthSources() {
  const box = document.getElementById('growthSources');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/sales_growth/sources');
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
    // Из ошибки нужен выход, а не один текст: кнопка «повторить» на том же
    // вызове, и подсказка, что тот же отчёт есть в боте.
    box.innerHTML = errHtml(errRu(e), 'growthSources()')
      + '<div class="hint">Тот же отчёт есть в боте по команде /verdict.</div>';
  }
}

// Карта потерь по часам — в приложении. Расчёт тот же (services/hour_map):
// час без данных не оценивается, мерило — верхняя треть часов, а не один
// удачный час. Сумма — оценка недобора, и это сказано словом.
async function growthHours() {
  const box = document.getElementById('growthHours');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/sales_growth/hours');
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
    box.innerHTML = errHtml(errRu(e), 'growthHours()')
      + '<div class="hint">Та же карта есть в боте по команде /hours.</div>';
  }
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

// ── Итог дня: сегодняшние цифры и выключатель вечерней сводки ─────
// Итог жил только в боте: одно сообщение в 20–23 по Москве и кнопка «🔕 Не
// присылать итог». Выключатель был ОДНОСТОРОННИМ — вернуть сводку было
// нечем. Блок строится из JS, состояние в `window._EV`.
function evMount() {
  const box = document.querySelector('#s-salesgrowth .sub-sb');
  if (!box || document.getElementById('evBox')) return;
  const d = document.createElement('div');
  d.id = 'evBox';
  d.innerHTML = '<div class="sec">🌙 Итог дня</div>'
    + '<div id="evBody" style="padding:0 16px 12px"></div>';
  const fm = document.getElementById('fmBox');
  if (fm) box.insertBefore(d, fm); else box.appendChild(d);
}

async function evLoad() {
  evMount();
  const body = document.getElementById('evBody');
  if (body) body.innerHTML = _spinnerHtml;
  try {
    window._EV = await api('/api/miniapp/evening');
    evRender();
  } catch(e) {
    if (body) body.innerHTML = errHtml(errRu(e, 'Итог дня не загрузился'), 'evLoad()');
  }
}

function evRender() {
  const d = window._EV || {};
  const body = document.getElementById('evBody');
  if (!body) return;
  // Валюты НЕ складываем: каждая своей строкой, как и в сообщении бота.
  const money = (d.sums || []).map(s =>
    Math.floor((s.cents || 0) / 100) + ' ' + esc(s.currency || '')
    + ' (' + num(s.orders) + ')').join(' · ');
  const lines = [];
  if (money) lines.push('💰 Заказов: ' + num(d.orders) + ' на ' + money);
  else if (d.talks) lines.push('💬 Писали: ' + num(d.talks) + ', заказов сегодня нет');
  if (d.waiting) lines.push('⏳ Ждут вашего подтверждения: ' + num(d.waiting));
  if ((d.missing || []).length) lines.push('🔎 Спрашивали, а в прайсе нет: '
    + d.missing.map(m => esc(m.phrase) + (m.people > 1 ? ' (' + num(m.people) + ')' : '')).join(', '));
  if (d.forgotten) lines.push('💸 Без ответа в переписке: ' + num(d.forgotten));
  const said = lines.length
    ? '<div class="lst"><div class="row"><div class="row-body">'
      + lines.map(l => '<div class="row-val">' + l + '</div>').join('')
      + '</div></div></div>'
    : '<div class="lst"><div class="row"><div class="row-body"><div class="row-val">'
      + 'За сутки считать нечего — такой день бот и не присылает.'
      + '</div></div></div></div>';
  const mutedNote = d.muted
    ? 'Вечерний итог выключен.'
    : 'Итог приходит вечером' + (d.sent_on ? ', последний раз ' + esc(String(d.sent_on)) : '') + '.';
  body.innerHTML = said
    + '<div class="row" style="padding-top:8px"><div class="row-body">'
    + '<div class="row-val" style="color:var(--hint)">' + mutedNote + '</div></div>'
    + '<button class="btn btn-s" onclick="evMute(' + (d.muted ? 'false' : 'true') + ')">'
    + (d.muted ? '🔔 Присылать снова' : '🔕 Не присылать итог') + '</button></div>';
}

async function evMute(muted) {
  try {
    const r = await api('/api/miniapp/evening/mute',
      {method:'POST', body: JSON.stringify({muted: !!muted})});
    toast(r.message || 'Готово');
    if (window._EV) window._EV.muted = !!r.muted;
    evRender();
  } catch(e) { toast('❗ ' + errRu(e, 'Не удалось изменить вечерний итог')); }
}

// ── Забытые деньги: кто спрашивал о покупке и не получил ответа ───
// Блок строится из JS: странице первого открытия расти нельзя. Состояние
// лежит в `window._FM`, а не в переменной модуля — объявление верхнего
// уровня ленивой нарезке не поддаётся (tests/test_miniapp_lazy.py).
function fmMount() {
  const box = document.querySelector('#s-salesgrowth .sub-sb');
  if (!box || document.getElementById('fmBox')) return;
  const d = document.createElement('div');
  d.id = 'fmBox';
  d.innerHTML = '<div class="sec">💸 Забытые деньги</div>'
    + '<div id="fmHead" style="padding:0 16px 6px"></div>'
    + '<div id="fmScan" style="padding:0 16px 8px"></div>'
    + '<div id="fmList" style="padding:0 16px 12px"></div>';
  const kpi = document.getElementById('growthKpi');
  if (kpi && kpi.nextSibling) box.insertBefore(d, kpi.nextSibling); else box.appendChild(d);
}

async function fmLoad() {
  fmMount();
  const list = document.getElementById('fmList');
  if (list) list.innerHTML = _spinnerHtml;
  try {
    window._FM = await api('/api/miniapp/forgotten');
    fmRender();
  } catch(e) {
    if (list) list.innerHTML = errHtml(errRu(e,'Не удалось прочитать забытые деньги'), 'fmLoad()');
  }
}

function fmRender() {
  const d = window._FM || {};
  const head = document.getElementById('fmHead');
  if (head) head.innerHTML = '<div style="font-size:var(--fs-md);line-height:1.5">'
    + (d.summary || '') + '</div>';
  const scan = document.getElementById('fmScan');
  if (scan) scan.innerHTML = '<button class="btn" onclick="fmScan(\'vault\')">🔎 Поискать в Хранилище</button>'
    + ((d.accounts || []).map(a => '<button class="btn" style="margin-top:6px" onclick="fmScan(\'account\','
      + Number(a.id) + ')">🔎 Прочитать переписку ' + esc(a.label) + '</button>').join(''))
    + '<div id="fmMsg" style="font-size:var(--fs-sm);color:var(--hint);padding:4px 0"></div>';
  const list = document.getElementById('fmList');
  if (!list) return;
  const leads = d.leads || [];
  if (!leads.length) {
    list.innerHTML = '';
    return;
  }
  list.innerHTML = leads.map(l => '<div class="row" style="align-items:flex-start">'
    + '<div class="row-ico" style="background:var(--bg-green-16)">💸</div>'
    + '<div class="row-body"><div class="row-name">' + esc(l.name || 'Без имени')
    + ' <span style="color:var(--hint);font-weight:400">' + esc(l.ago || '') + '</span></div>'
    + '<div class="row-sub" style="white-space:normal">' + esc(l.ask || '') + '</div>'
    + '<details style="margin-top:6px"><summary style="font-size:var(--fs-sm);color:var(--accent)">'
    + 'Что уйдёт</summary><div style="font-size:var(--fs-sm);white-space:pre-wrap;padding:4px 0">'
    + esc(l.reply || '') + '</div></details>'
    + '<div style="display:flex;gap:6px;padding-top:6px">'
    + '<button class="btn btn-p" style="padding:6px 12px;font-size:var(--fs-sm)" onclick="fmSend('
    + Number(l.id) + ')">Отправить</button>'
    + '<button class="btn" style="padding:6px 12px;font-size:var(--fs-sm)" onclick="fmSkip('
    + Number(l.id) + ')">Убрать</button></div>'
    + '<div id="fm-m-' + Number(l.id) + '" style="font-size:var(--fs-sm);padding-top:4px"></div>'
    + '</div></div>').join('');
}

function fmNote(elId, text, bad) {
  const el = document.getElementById(elId);
  if (!el) return;
  el.style.color = bad ? 'var(--red)' : 'var(--hint)';
  el.textContent = text;
}

async function fmScan(source, accountId) {
  fmNote('fmMsg', 'Ищу…', false);
  try {
    const body = {source: source};
    if (accountId) body.account_id = Number(accountId);
    const r = await api('/api/miniapp/forgotten/scan', {method:'POST', body:JSON.stringify(body)});
    const n = Number(r.found || 0);
    fmNote('fmMsg', (n ? 'Нашлось: ' + n : 'Новых вопросов о покупке не нашлось')
      + (r.note ? '. ' + r.note : ''), false);
    await fmLoad();
  } catch(e) {
    fmNote('fmMsg', '⚠️ ' + errRu(e,'Поиск не удался'), true);
  }
}

async function fmSend(leadId) {
  const lead = ((window._FM || {}).leads || []).find(x => Number(x.id) === Number(leadId));
  if (!await askConfirm('Отправить ответ' + (lead && lead.name ? ' для ' + lead.name : '')
      + '? Сообщение уйдёт с вашего аккаунта этому человеку. Разом никому больше.')) return;
  fmNote('fm-m-' + Number(leadId), 'Отправляю…', false);
  try {
    const r = await api('/api/miniapp/forgotten/' + Number(leadId) + '/send', {method:'POST'});
    if (r.sent) {
      fmNote('fm-m-' + Number(leadId), '✅ Ушло', false);
      tg.HapticFeedback?.notificationOccurred?.('success');
      await fmLoad();
    } else {
      // Причина словами: «проверьте в чате, ушло ли» — это не падение.
      fmNote('fm-m-' + Number(leadId), '⚠️ ' + (r.reason || 'Не ушло'), true);
    }
  } catch(e) {
    fmNote('fm-m-' + Number(leadId), '⚠️ ' + errRu(e,'Не ушло'), true);
  }
}

async function fmSkip(leadId) {
  try {
    await api('/api/miniapp/forgotten/' + Number(leadId) + '/skip', {method:'POST'});
    await fmLoad();
  } catch(e) {
    fmNote('fm-m-' + Number(leadId), '⚠️ ' + errRu(e,'Не убралось'), true);
  }
}

// ── Готовые касания: второе и третье сообщение тем, кто замолчал ───
// Блок строится из JS, состояние — в `window._ST` (tests/test_miniapp_lazy.py).
function stMount() {
  const box = document.querySelector('#s-salesgrowth .sub-sb');
  if (!box || document.getElementById('stBox')) return;
  const d = document.createElement('div');
  d.id = 'stBox';
  d.innerHTML = '<div class="sec">✋ Готовые касания</div>'
    + '<div id="stList" style="padding:0 16px 12px"></div>';
  const fm = document.getElementById('fmBox');
  if (fm && fm.nextSibling) box.insertBefore(d, fm.nextSibling); else box.appendChild(d);
}

async function stLoad() {
  stMount();
  const list = document.getElementById('stList');
  if (list) list.innerHTML = _spinnerHtml;
  try {
    window._ST = await api('/api/miniapp/touches');
    stRender();
  } catch(e) {
    if (list) list.innerHTML = errHtml(errRu(e,'Касания не прочитались'), 'stLoad()');
  }
}

function stRender() {
  const list = document.getElementById('stList');
  if (!list) return;
  const rows = ((window._ST || {}).touches) || [];
  if (!rows.length) {
    list.innerHTML = '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">'
      + 'Сейчас никому писать повторно не нужно: все разговоры свежие или закрыты.</div>';
    return;
  }
  list.innerHTML = rows.map(t => '<div class="row" style="align-items:flex-start">'
    + '<div class="row-ico" style="background:var(--bg-blue-16)">✋</div>'
    + '<div class="row-body"><div class="row-name">Касание №' + Number(t.touch)
    + ' · молчит ' + Math.round(t.hours) + ' ч</div>'
    + '<div class="row-sub" style="white-space:pre-wrap">' + esc(t.body || '') + '</div>'
    + '<div style="display:flex;gap:6px;padding-top:6px">'
    + '<button class="btn btn-p" style="padding:6px 12px;font-size:var(--fs-sm)" onclick="stSend('
    + Number(t.dialog_id) + ',' + Number(t.touch) + ')">Отправить</button>'
    + '<button class="btn" style="padding:6px 12px;font-size:var(--fs-sm)" onclick="stOff('
    + Number(t.dialog_id) + ')">Не нужно</button></div>'
    + '<div id="st-m-' + Number(t.dialog_id) + '" style="font-size:var(--fs-sm);padding-top:4px"></div>'
    + '</div></div>').join('');
}

function stNote(did, text, bad) {
  const el = document.getElementById('st-m-' + Number(did));
  if (!el) return;
  el.style.color = bad ? 'var(--red)' : 'var(--hint)';
  el.textContent = text;
}

async function stSend(did, n) {
  if (!await askConfirm('Отправить касание №' + Number(n) + '? Сообщение уйдёт '
      + 'этому клиенту с вашей точки продаж. Скидок оно не обещает.')) return;
  stNote(did, 'Отправляю…', false);
  try {
    const r = await api('/api/miniapp/touch/' + Number(did) + '/send',
      {method:'POST', body:JSON.stringify({touch: Number(n)})});
    if (r.sent) {
      stNote(did, '✅ Ушло', false);
      tg.HapticFeedback?.notificationOccurred?.('success');
      await stLoad();
    } else {
      stNote(did, '⚠️ ' + (r.reason || 'Не ушло'), true);
    }
  } catch(e) {
    stNote(did, '⚠️ ' + errRu(e,'Не ушло'), true);
  }
}

async function stOff(did) {
  if (!await askConfirm('Больше не предлагать касания по этому разговору? Это '
      + 'навсегда для этого разговора. Другие разговоры не трогаем.')) return;
  try {
    await api('/api/miniapp/touch/' + Number(did) + '/off', {method:'POST'});
    await stLoad();
  } catch(e) {
    stNote(did, '⚠️ ' + errRu(e,'Не выключилось'), true);
  }
}

function openSalesGrowth() {
  push('s-salesgrowth');
  txt('growthKpi', '<div class="spin-wrap"><div class="spin"></div></div>');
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
  // Через `window`, а не голой ссылкой: см. урок о карте кусков.
  try { window['evLoad'] && window['evLoad'](); } catch(_) {}
  try { window['fmLoad'] && window['fmLoad'](); } catch(_) {}
  try { window['stLoad'] && window['stLoad'](); } catch(_) {}
  txt('growthNote', (typeof window !== 'undefined' && window._botUsername)
    ? 'Каждый экран открывается в боте и говорит, что посчитано, а что оценка. Там, где данных мало, ответа не будет — это честнее, чем цифра наугад.'
    : 'Имя бота приложению сейчас неизвестно, поэтому рядом стоит команда: отправьте её боту сами. Кнопок, которые никуда не ведут, здесь нет.');
}
