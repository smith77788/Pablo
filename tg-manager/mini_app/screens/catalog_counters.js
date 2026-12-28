// Живые числа на плитках каталога «Все функции».
//
// Место под число у плитки было всегда (`.mgmt-tile-val`, CSS прячет пустое),
// но заполняли его сами экраны при своей загрузке — то есть число появлялось
// только после того, как владелец уже сходил туда, куда каталог должен был
// помочь решить идти. А у десяти плиток наполнителя не было вовсе.
//
// Дверь одна (`/api/miniapp/catalog_counters`), ключи приходят по отдельности,
// и ОТСУТСТВИЕ ключа значит «не знаю»: плитка остаётся пустой, какой и была.
// Ноль — это другое утверждение, и он печатается словами.

let CAT_CNT_AT = 0;          // когда считали в последний раз
let CAT_CNT_REQUEST = 0;
const CAT_CNT_RENDERED = new WeakMap();
const CAT_CNT_TTL = 60000;   // минута: каталог открывают часто, числа меняются редко

function _catPlural(n, one, few, many) {
  return (typeof plural === 'function') ? plural(n, one, few, many)
    : (n === 1 ? one : many);
}

function _catNum(n) {
  return (typeof num === 'function') ? num(n) : String(n);
}

function _catSize(bytes) {
  if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + ' ГБ';
  if (bytes >= 1048576) return Math.round(bytes / 1048576) + ' МБ';
  if (bytes >= 1024) return Math.round(bytes / 1024) + ' КБ';
  return bytes + ' Б';
}

// Ключ двери → id плитки и текст. Текст возвращается строкой; пустая строка
// означает «печатать нечего», и плитка остаётся пустой.
const CAT_CNT_VIEW = {
  ops: (c) => c.running ? _catNum(c.running) + ' в работе'
    : (c.pending ? _catNum(c.pending) + ' в очереди' : 'операций нет'),
  dash: (c) => c.done ? _catNum(c.done) + ' '
    + _catPlural(c.done, 'операция', 'операции', 'операций') + ' за сутки'
    : 'за сутки тихо',
  audience: (c) => c.total ? _catNum(c.total) + ' '
    + _catPlural(c.total, 'контакт', 'контакта', 'контактов') : 'контактов нет',
  notif: (c) => c.unread ? _catNum(c.unread) + ' непрочитанных' : 'всё прочитано',
  bots: (c) => c.total ? _catNum(c.total) + ' '
    + _catPlural(c.total, 'бот', 'бота', 'ботов') : 'ботов нет',
  links: (c) => c.total ? _catNum(c.total) + ' · ' + _catNum(c.clicks) + ' '
    + _catPlural(c.clicks, 'переход', 'перехода', 'переходов') : 'ссылок нет',
  cloud: (c) => c.files ? _catNum(c.files) + ' · ' + _catSize(c.bytes) : 'пусто',
  workflows: (c) => c.total ? (c.active ? _catNum(c.active) + ' включено'
    : _catNum(c.total) + ' выключено') : 'сценариев нет',
  networks: (c) => c.total ? (c.launched ? _catNum(c.launched) + ' запущено'
    : _catNum(c.total) + ' черновиков') : 'сеток нет',
  growth: (c) => c.active ? _catNum(c.active) + ' '
    + _catPlural(c.active, 'цель', 'цели', 'целей') : 'целей нет',
  // Просроченное важнее общего счёта: «12 обещаний» не говорит, горит ли
  // что-нибудь сейчас. Ноль просроченных при ждущих — тоже новость хорошая.
  promises: (c) => c.broken ? _catNum(c.broken) + ' просрочено'
    : (c.waiting ? _catNum(c.waiting) + ' ждут срока' : 'обещаний нет'),
  // Беда важнее счёта: «34 аккаунта» не говорит, работает ли флот сейчас.
  // Порядок строгий — потерянные, спамблок, пауза: первое не чинится само.
  health: (c) => c.dead ? _catNum(c.dead) + ' потеряно'
    : (c.spamblock ? _catNum(c.spamblock) + ' в спамблоке'
      : (c.cooling ? _catNum(c.cooling) + ' на паузе'
        : (c.total ? _catNum(c.total) + ' в порядке' : 'аккаунтов нет'))),
  // Прогрев идёт или не идёт — других состояний у плитки нет.
  warmup: (c) => c.active ? _catNum(c.active) + ' греются' : 'прогрев не идёт',
  // Застрявшими владельцу ещё предстоит заняться, поэтому они важнее
  // вернувшихся: «вернулись» — это уже сделанное дело.
  rehab: (c) => c.in_progress ? _catNum(c.in_progress) + ' восстанавливаются'
    : (c.stuck ? _catNum(c.stuck) + ' застряли'
      : (c.freed ? _catNum(c.freed) + ' вернулись' : 'никого не восстанавливаем')),
};

// id плитки по ключу. Имена исторические (часть «-cnt», часть «-val»), и
// переименовывать их нельзя: на них стоят наполнители самих экранов.
const CAT_CNT_IDS = {
  ops: 'm-ops-cnt', dash: 'm-dash-val', audience: 'm-audana-val',
  notif: 'm-notif-cnt', bots: 'm-bots-cnt', links: 'm-links-cnt',
  cloud: 'm-cloud-val', workflows: 'm-workflow-val',
  networks: 'm-netbuild-val', growth: 'm-growthhub-val',
  promises: 'm-promises-val',
  health: 'm-health-val',
  warmup: 'm-warmup-val',
  rehab: 'm-rehab-val',
};

async function loadCatalogCounters(force) {
  if (!force && CAT_CNT_AT && Date.now() - CAT_CNT_AT < CAT_CNT_TTL) return;
  const request = ++CAT_CNT_REQUEST;
  let d;
  try { d = await api('/api/miniapp/catalog_counters'); }
  catch (_) { return; }  // числа — добавка к каталогу, а не каталог
  const c = d && d.counters;
  if (request !== CAT_CNT_REQUEST || !c || typeof c !== 'object' || Array.isArray(c)) return;
  CAT_CNT_AT = Date.now();
  for (const key in CAT_CNT_IDS) {
    const el = document.getElementById(CAT_CNT_IDS[key]);
    if (!el) continue;
    let text = '';
    if (Object.prototype.hasOwnProperty.call(c, key)) {
      try { text = CAT_CNT_VIEW[key](c[key]) || ''; } catch (_) {}
    }
    if (text) {
      el.textContent = text;
      CAT_CNT_RENDERED.set(el, text);
    } else {
      // Снимаем только устаревшее значение этого запроса, не запись самого экрана.
      if (CAT_CNT_RENDERED.get(el) === el.textContent) el.textContent = '';
      CAT_CNT_RENDERED.delete(el);
    }
  }
  // Боковое меню строится из плиток каталога (buildDrawer), поэтому после
  // наполнения его стоит пересобрать — иначе числа видны только в каталоге.
  if (typeof buildDrawer === 'function') { try { buildDrawer(); } catch (_) {} }
}
