// Обещания по всем клиентам: «пришлём счёт до пятницы», «оплачу в
// понедельник». Реестр живёт в services/crm_promises, а показывался только
// внутри карточки одного клиента: владелец с сотней клиентов так не узнаёт,
// где горит. Данные даёт services/mini_app_promises.
//
// Текст обещания — слова человека из переписки, то есть ДАННЫЕ: он проходит
// через esc(), как и имя клиента.

let _PR_WHO = '';   // '', 'us' или 'client' — чей срез показан
let _PR_DUE = false; // только срок на сегодня
let _PR_OFF = 0;     // сдвиг страницы обещаний
let _WSH_OFF = 0;    // сдвиг страницы желаний
let _PR_TAB = 'promises';   // 'promises' или 'wishes' — что показываем
let _WSH_WAITING = false;   // только те, кто сам просил сообщить

function _prWhoChip(key, label, on) {
  return '<span class="chip' + (on ? ' on' : '') + '" role="button" tabindex="0" '
    + 'onclick="promisesWho(\'' + key + '\')">' + label + '</span>';
}

// Написать клиенту руками: напомнить об обещании или сказать, что товар
// появился, — это разговор в Telegram, а не действие CRM. Кнопка есть только
// когда ник и правда есть: кнопка в никуда хуже её отсутствия.
function _prWrite(nick) {
  const u = String(nick || '').replace(/^@+/, '');
  if (!/^[A-Za-z0-9_]{5,32}$/.test(u)) return '';
  return ' <button class="btn btn-s" onclick="prWrite(\'' + escJs(u) + '\')">Написать</button>';
}

function prWrite(nick) {
  const u = String(nick || '').replace(/^@+/, '');
  if (!/^[A-Za-z0-9_]{5,32}$/.test(u)) { toast('⚠️ Нет ника в Telegram'); return; }
  const url = 'https://t.me/' + u;
  try {
    if (typeof tg !== 'undefined' && tg.openTelegramLink) { tg.openTelegramLink(url); return; }
  } catch (_) { /* старый клиент Telegram: откроем ссылкой */ }
  window.open(url, '_blank', 'noopener');
}

function _prRow(p) {
  const days = Number(p.overdue_days);
  const late = p.broken
    ? '<span style="color:var(--danger)">🔥 просрочено' + (days > 0 ? ' на ' + num(days) + ' дн.' : ' сегодня') + '</span>'
    : (p.status === 'check' ? '<span style="color:var(--hint)">проверьте срок</span>'
                            : '<span style="color:var(--hint)">' + (p.due_at ? 'срок ' + esc(dt(p.due_at)) : 'без срока') + '</span>');
  const open = p.contact_id
    ? ' <button class="btn btn-s" onclick="openContactTimeline(\'' + esc(p.contact_id) + '\')">Карточка</button>'
    : '';
  const id = Number(p.id);
  // Закрывает обещание человек: автозакрытия в реестре нет нарочно.
  // «Проверьте срок» — разбор ИИ, и подтвердить его тоже может только владелец.
  const acts = (p.status === 'check'
      ? ' <button class="btn btn-s" onclick="promiseSet(' + id + ', \'open\')">Срок верен</button>'
      : '')
    + ' <button class="btn btn-s" onclick="promiseSet(' + id + ', \'done\')">Сделано</button>'
    // Срок уехал — это не «сделано» и не «снято»: обещание осталось обещанием.
    // Без переноса владелец закрывал несделанное или снимал обещание вовсе.
    + ' <button class="btn btn-s" onclick="promiseDefer(' + id + ')">Перенести</button>'
    + ' <button class="btn btn-s" onclick="promiseSet(' + id + ', \'cancelled\')">Снять</button>';
  // Откуда обещание взялось. «Нашёл ИИ» — не придирка, а право владельца не
  // верить на слово: рядом стоит цитата из переписки, по которой видно, на
  // чём ИИ основал обещание. Цитата — слова человека, то есть данные.
  const basis = (p.source === 'ai')
    ? '<div class="row-val" style="white-space:normal;color:var(--hint)">🤖 нашёл ИИ в переписке'
      + (p.quote ? ': «' + esc(String(p.quote).slice(0, 160)) + '»' : ' — цитаты не сохранилось')
      + '</div>'
    : '<div class="row-val" style="color:var(--hint)">✍️ записано руками</div>';
  return '<div class="row" data-pr="' + id + '"><div class="row-body">'
    + '<div class="row-name">' + (p.ours ? '🫱 Мы — ' : '🫲 Клиент — ') + esc(p.name) + '</div>'
    + '<div class="row-val" style="white-space:normal">' + esc(String(p.text || '').slice(0, 200)) + '</div>'
    + basis
    + '<div class="row-val">' + late + open + _prWrite(p.username) + acts + '</div>'
    + '</div></div>';
}

// Перенос срока: день, три дня, неделя или своя дата. Спрашиваем на месте,
// а не открываем экран: это действие на одну секунду.
const PR_DEFER = [[1, 'Завтра'], [3, 'Через 3 дня'], [7, 'Через неделю']];

function promiseDefer(id) {
  const box = document.getElementById('prDefer' + Number(id));
  if (box) { box.remove(); return; }   // второе нажатие закрывает
  const host = document.getElementById('prBody') || document.body;
  const row = host.querySelector('[data-pr="' + Number(id) + '"]');
  const html = '<div id="prDefer' + Number(id) + '" style="margin:6px 0 0">'
    + '<div class="preset-row">'
    + PR_DEFER.map(function (d) {
        return '<span class="chip" role="button" tabindex="0" onclick="prDeferIn(' + Number(id)
          + ',' + d[0] + ')">' + d[1] + '</span>';
      }).join(' ')
    + '</div>'
    + '<input id="prDeferAt' + Number(id) + '" class="inp" type="datetime-local" style="width:100%;margin-top:6px">'
    + '<button class="btn btn-s" style="width:100%;margin-top:6px" onclick="prDeferAt(' + Number(id) + ')">'
    + 'Перенести на эту дату</button></div>';
  if (row) row.insertAdjacentHTML('beforeend', html);
  else toast('⚠️ Строка обещания не найдена — обновите список');
}

function prDeferIn(id, days) {
  const d = new Date();
  d.setDate(d.getDate() + Number(days || 1));
  d.setHours(10, 0, 0, 0);
  return _prDeferSend(id, d.toISOString());
}

function prDeferAt(id) {
  const el = document.getElementById('prDeferAt' + Number(id));
  const v = el ? el.value : '';
  if (!v) { toast('⚠️ Укажите дату и время'); return; }
  // Наивная локальная строка легла бы как UTC и сдвинула срок на часовой пояс.
  return _prDeferSend(id, localToUtcIso(v));
}

async function _prDeferSend(id, iso) {
  try {
    await api('/api/miniapp/promises/' + Number(id) + '/defer',
      {method: 'POST', body: JSON.stringify({due_at: iso})});
    toast('✅ Срок перенесён');
  } catch (e) {
    // Молчать нельзя: владелец решит, что перенёс, и забудет о клиенте.
    toast('⚠️ ' + errRu(e, 'Срок не перенесён'));
  }
  return loadPromises();
}

async function promiseSet(id, status) {
  try {
    await api('/api/miniapp/promises/' + Number(id) + '/status',
      {method: 'POST', body: JSON.stringify({status: status})});
    toast(status === 'done' ? '✅ Обещание закрыто'
        : (status === 'cancelled' ? '✅ Обещание снято' : '✅ Срок подтверждён'));
  } catch (e) {
    // Молча «обновить список» нельзя: владелец решит, что сделано, а оно нет.
    toast('⚠️ ' + errRu(e));
  }
  return loadPromises();
}

// Листалка на оба списка: раньше хвост за пятидесятой строкой было не
// достать вовсе — владелец с двумя сотнями обещаний видел только начало.
// Страница, а не «догрузить», потому что срочное стоит в начале списка: к
// нему и надо возвращаться, а не прокручивать всё заново.
function _prPager(d, fn) {
  const off = Number(d.offset) || 0;
  const n = (d.items || []).length;
  if (!off && !d.more) return '';
  const back = off > 0
    ? '<button class="btn btn-s" onclick="' + fn + '(' + Math.max(0, off - Number(d.show || 50)) + ')">← Назад</button> '
    : '';
  const fwd = d.more
    ? '<button class="btn btn-s" onclick="' + fn + '(' + Number(d.next_offset) + ')">Ещё ' + num(d.show) + ' →</button>'
    : '';
  return '<div style="padding:8px 16px;color:var(--hint);font-size:var(--fs-sm)">'
    + 'Показаны ' + num(off + 1) + '–' + num(off + n)
    + (d.more ? '' : ' — это конец списка') + '<div style="margin-top:6px">' + back + fwd + '</div></div>';
}

// Поиск по обещаниям и желаниям. Спрашивает СЕРВЕР по всем строкам
// владельца: со страницами по пятьдесят отбор показанного означал бы «нет
// среди пятидесяти», а владелец помнит «Соколов» или «счёт», а не страницу.
// Пауза в 400 мс — чтобы на «Соколов» не ушло семь чтений.
let _PR_Q = '';
let _PR_QT = null;

function _prQs() {
  // Запрос всегда в одном и том же месте адреса, даже пустой: путь,
  // склеенный по условию, нельзя сопоставить с ручкой.
  return '&q=' + encodeURIComponent(_PR_Q);
}

function promisesSearch(v) {
  _PR_Q = String(v || '');
  _PR_OFF = 0;
  _WSH_OFF = 0;
  if (_PR_QT) clearTimeout(_PR_QT);
  _PR_QT = setTimeout(function () {
    _PR_QT = null;
    (_PR_TAB === 'wishes' ? loadWishes() : loadPromises());
  }, 400);
}

function _prSearchBox() {
  return '<div style="padding:0 16px 8px"><input id="prSearch" class="inp" type="search" '
    + 'placeholder="🔍 Имя, ник или слово из обещания" value="' + esc(_PR_Q) + '" '
    + 'oninput="promisesSearch(this.value)" style="width:100%"></div>';
}

function promisesPage(off) {
  _PR_OFF = Math.max(0, Number(off) || 0);
  return loadPromises();
}

function wishesPage(off) {
  _WSH_OFF = Math.max(0, Number(off) || 0);
  return loadWishes();
}

function promisesToday() {
  _PR_DUE = !_PR_DUE;
  _PR_OFF = 0;   // другой отбор — другой список, со своего начала
  return loadPromises();
}

function promisesWho(who) {
  _PR_WHO = (_PR_WHO === who) ? '' : who;
  _PR_OFF = 0;
  return loadPromises();
}

// tab: 'wishes' — сразу вкладка желаний, 'waiting' — она же с отбором тех,
// кто просил сообщить, 'today' — обещания со сроком на сегодня. Так карточка из «Итогов» приводит туда, где дело, а
// не на экран, где его ещё надо найти.
async function openPromises(tab) {
  push('s-promises');
  _PR_TAB = (tab === 'wishes' || tab === 'waiting') ? 'wishes' : 'promises';
  _WSH_WAITING = (tab === 'waiting');
  _PR_DUE = (tab === 'today');
  _PR_OFF = 0;
  _WSH_OFF = 0;
  _PR_Q = '';   // отбор живёт одно открытие, как и вкладка
  await (_PR_TAB === 'wishes' ? loadWishes() : loadPromises());
}

// Вкладки одного экрана, а не второй экран: обещания и ожидания — это один
// вопрос «что мы кому должны», и разводить их по разным дверям значило бы
// заставить владельца помнить, в какой из них смотреть (замысел, пункт 6).
function _prTabs() {
  return '<div style="padding:8px 16px">'
    + '<span class="chip' + (_PR_TAB === 'promises' ? ' on' : '') + '" role="button" tabindex="0" '
    + 'onclick="promisesTab(\'promises\')">🤝 Обещания</span> '
    + '<span class="chip' + (_PR_TAB === 'wishes' ? ' on' : '') + '" role="button" tabindex="0" '
    + 'onclick="promisesTab(\'wishes\')">🧾 Просят товар</span>'
    + '</div>';
}

function promisesTab(tab) {
  _PR_TAB = (tab === 'wishes') ? 'wishes' : 'promises';
  _PR_OFF = 0;
  _WSH_OFF = 0;
  _PR_Q = '';   // другой список — чужой запрос в поле читался бы как отбор
  return (_PR_TAB === 'wishes') ? loadWishes() : loadPromises();
}

function _wshPrice(v) {
  const n = Number(v);
  return (n > 0) ? ' · готов за ' + num(Math.round(n)) : '';
}

function _wshRow(w) {
  const id = Number(w.id);
  const open = w.contact_id
    ? ' <button class="btn btn-s" onclick="openContactTimeline(\'' + esc(w.contact_id) + '\')">Карточка</button>'
    : '';
  return '<div class="row"><div class="row-body">'
    + '<div class="row-name">' + (w.waiting ? '🔔 ' : '👀 ') + esc(w.item || 'без названия') + '</div>'
    + '<div class="row-val">' + esc(w.name) + ' · ' + esc(w.kind_label || 'просил') + _wshPrice(w.want_price) + '</div>'
    + (w.quote ? '<div class="row-val" style="white-space:normal;color:var(--hint)">«'
        + esc(String(w.quote).slice(0, 160)) + '»</div>' : '')
    + '<div class="row-val">'
      + (w.waiting ? '<span style="color:var(--green)">просил сообщить</span>'
                   : '<span style="color:var(--hint)">сообщить не просил</span>')
      + open
      + _prWrite(w.username)
      + (w.waiting ? ' <button class="btn btn-s" onclick="wishesTell(\'' + escJs(String(w.item || '')) + '\')">📣 Появилось</button>' : '')
      + ' <button class="btn btn-s" onclick="wishSet(' + id + ', \'done\')">Привезли</button>'
      + ' <button class="btn btn-s" onclick="wishSet(' + id + ', \'dropped\')">Не ждём</button>'
    + '</div></div></div>';
}

async function wishSet(id, status) {
  try {
    await api('/api/miniapp/wishes/' + Number(id) + '/status',
      {method: 'POST', body: JSON.stringify({status: status})});
    toast(status === 'done' ? '✅ Отмечено: привезли' : '✅ Снято из ожиданий');
  } catch (e) {
    toast('⚠️ ' + errRu(e));
  }
  return loadWishes();
}

// Рычаг лежал в карточке одного клиента: чтобы написать семерым, ждущим одно
// и то же, владельцу пришлось бы открыть семь карточек. Отправка та же самая
// (services/crm_wish_notify), просто теперь до неё дотянуться можно оттуда,
// где спрос и виден (замысел, пункты 2 и 9).
async function wishesTell(item) {
  try {
    await crmAct('tell', item);
  } catch (e) {
    toast('⚠️ ' + errRu(e));
  }
  return loadWishes();
}

// Отбор в файле ТОТ ЖЕ, что на экране, и стоит он в том же месте запроса:
// иначе владелец нажал бы «Сегодня», скачал файл и нашёл там чужие строки.
function promisesCsv() {
  // Поиск — такой же отбор, как «наши» и «Сегодня», и файл обязан его
  // уважать: иначе владелец ищет «Иванов», забирает файл и получает весь
  // список. Ручка поиск умеет (_needle), ссылка его просто не несла.
  return openTicketLink('/api/miniapp/promises.csv?who=' + encodeURIComponent(_PR_WHO)
    + '&due=' + (_PR_DUE ? 'today' : 'all') + _prQs(),
  '✅ Файл обещаний открывается…');
}

function wishesCsv() {
  return openTicketLink('/api/miniapp/wishes.csv', '✅ Список закупки открывается…');
}

async function wishesWaiting(on) {
  _WSH_WAITING = !!on;
  _WSH_OFF = 0;
  return loadWishes();
}

async function loadWishes() {
  const box = document.getElementById('prBody');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/wishes?waiting=' + (_WSH_WAITING ? '1' : '0')
      + '&offset=' + _WSH_OFF + _prQs());
    const items = d.items || [];
    const chips = _prTabs() + _prSearchBox() + '<div style="padding:0 16px 8px">'
      + '<span class="chip' + (_WSH_WAITING ? '' : ' on') + '" role="button" tabindex="0" '
      + 'onclick="wishesWaiting(false)">Все</span> '
      + '<span class="chip' + (_WSH_WAITING ? ' on' : '') + '" role="button" tabindex="0" '
      + 'onclick="wishesWaiting(true)">🔔 Просили сообщить</span>'
      + '</div>';
    // Экрана хватает глазами, но не хватает, чтобы собрать заказ поставщику:
    // в файле весь спрос по товарам, а не первые пятьдесят записей.
    const buy = (d.items || []).length
      ? '<div style="padding:0 16px 8px"><button class="btn btn-s" onclick="wishesCsv()">'
        + '⬇️ Список закупки (CSV)</button></div>'
      : '';
    if (!items.length) {
      if (_PR_Q) {
        box.innerHTML = chips + empty('🔍', 'Ничего не нашлось',
          'Искали по всем желаниям — ни такого товара, ни такого клиента. Попробуйте часть названия.',
          {label: 'Очистить поиск', fn: "promisesSearch('')"});
        return;
      }
      box.innerHTML = chips + empty('🧾',
        _WSH_WAITING ? 'Сообщить никто не просил' : 'Желаний пока нет',
        _WSH_WAITING
          ? 'Снимите отбор, чтобы увидеть тех, кто просто спрашивал: это тоже спрос.'
          : 'Желания появляются сами: ИИ читает переписку и запоминает, что просили и чего не нашлось. Названное в звонке или на встрече запишите руками: карточка клиента, «Другие действия», «Записать, что просил».');
      return;
    }
    // Что просят чаще всего — спрос, который виден только в сумме по людям.
    const groups = (d.groups || []).filter(function (g) { return g && g.item; });
    const top = groups.length
      ? '<div style="margin:0 16px 8px;padding:8px 10px;border-radius:10px;background:var(--bg2);font-size:var(--fs-sm)">'
        + '📊 Чаще всего просят: '
        + groups.map(function (g) {
            const t = esc(g.item) + ' — ' + num(g.n);
            return Number(g.waiting) > 0
              ? t + ' <span class="chip" role="button" tabindex="0" onclick="wishesTell(\''
                  + escJs(String(g.item || '')) + '\')">📣 написать ' + num(g.waiting) + '</span>'
              : t;
          }).join('; ')
        + '</div>'
      : '';
    const tail = _prPager(d, 'wishesPage');
    box.innerHTML = chips + buy + top
      + items.map(function (w) { return _wshRow(w); }).join('')
      + tail;
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'loadWishes()');
  }
}

async function loadPromises() {
  const box = document.getElementById('prBody');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    // Срез всегда в одном и том же месте запроса, даже когда он пустой: путь,
    // склеенный по условию, нельзя сопоставить с ручкой — ни глазами, ни
    // храповиком tests/test_a_sent_filter_is_a_read_filter.py. Пустое значение
    // ручка понимает как «без среза».
    const d = await api('/api/miniapp/promises?who=' + encodeURIComponent(_PR_WHO)
      + '&due=' + (_PR_DUE ? 'today' : 'all')
      + '&offset=' + _PR_OFF + _prQs());
    const items = d.items || [];
    const chips = _prTabs() + _prSearchBox() + '<div style="padding:0 16px 8px">'
      + _prWhoChip('us', '🫱 Наши', _PR_WHO === 'us') + ' '
      + _prWhoChip('client', '🫲 Клиентов', _PR_WHO === 'client') + ' '
      // Срок сегодня — единственные обещания, которые ещё можно сдержать:
      // нарушенные уже нарушены, а до завтрашних есть день.
      + '<span class="chip' + (_PR_DUE ? ' on' : '') + '" role="button" tabindex="0" '
      + 'onclick="promisesToday()">📅 Сегодня' + (Number(d.today) > 0 ? ' · ' + num(d.today) : '') + '</span>'
      + '</div>';
    if (!items.length) {
      // Пусто под срезом и пусто вообще — разные вещи, и говорить об этом
      // надо разными словами: иначе «обещаний нет» прозвучит про всех.
      // Пусто под поиском — не «обещаний нет»: они есть, просто не с этим
      // словом. Искал сервер по всем строкам, и это надо сказать прямо.
      if (_PR_Q) {
        box.innerHTML = chips + empty('🔍', 'Ничего не нашлось',
          'Искали по всем обещаниям — ни у клиента, ни в тексте этого слова нет. Попробуйте часть имени или ника.',
          {label: 'Очистить поиск', fn: "promisesSearch('')"});
        return;
      }
      box.innerHTML = chips + empty('🤝',
        _PR_DUE ? 'На сегодня сроков нет'
          : (_PR_WHO ? 'В этом срезе обещаний нет' : 'Обещаний пока нет'),
        _PR_DUE
          ? 'Сегодня ничего не обещано. Нарушенные при этом могут лежать — снимите отбор.'
          : _PR_WHO
          ? 'Снимите срез, чтобы увидеть остальные обещания.'
          : 'Обещания появляются сами: ИИ читает переписку и вылавливает «пришлём счёт до пятницы» или «оплачу в понедельник». Можно добавить и руками — в карточке клиента.');
      return;
    }
    // Как мы держим слово. Мера честная ровно настолько, насколько честны
    // отметки: «сделано» ставит владелец, и экран об этом прямо говорит.
    const kept = Number(d.kept_in_time) + Number(d.kept_late);
    const word = kept
      ? '<div style="margin:0 16px 8px;padding:8px 10px;border-radius:10px;background:var(--bg2);font-size:var(--fs-sm)">'
        + '🤞 Держим слово: ' + num(d.kept_in_time) + ' из ' + num(kept) + ' в срок'
        + (Number(d.kept_late) ? ', ' + num(d.kept_late) + ' с опозданием' : '')
        + ' за ' + num(d.recent_days) + ' дн. Считаем по вашим отметкам «Сделано».</div>'
      : '';
    const head = d.broken
      ? '<div style="margin:0 16px 8px;padding:8px 10px;border-radius:10px;background:var(--bg2);font-size:var(--fs-sm)">'
        + '🔥 Просрочено: ' + num(d.broken) + (d.broken_ours ? ', из них наших ' + num(d.broken_ours) : '')
        + '. Клиенту отсюда ничего не уходит: напомнить или снять обещание можете только вы.</div>'
      : '';
    const tail = _prPager(d, 'promisesPage');
    // Экрана хватает глазами, но не хватает, чтобы разложить обещания по дням
    // или отдать их помощнику: в файле весь отбор, а не первые пятьдесят.
    const save = '<div style="padding:0 16px 8px"><button class="btn btn-s" '
      + 'onclick="promisesCsv()">⬇️ Обещания файлом (CSV)</button></div>';
    box.innerHTML = chips + word + head + save
      + items.map(function (p) { return _prRow(p); }).join('')
      + tail;
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'loadPromises()');
  }
}
