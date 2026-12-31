// CRM: сводка недели, книга продаж, паспорт бизнеса, архив, QR для кассы и
// сайт из CRM — то, что раньше было только в боте (bot/handlers/crm_plan.py).
// ES-модуль: грузится по первому нажатию «⋯ → 🧰» в Клиентах и не утяжеляет
// первое открытие. Ручки — services/mini_app_crm_tools.py. Тексты сервера —
// данные, в разметку только через esc().

const TOGGLES = [['weekly', 'Недельная сводка в понедельник'], ['mentor', 'Совет ИИ на неделю в сводке'], ['book', 'Книга продаж в начале месяца'],
  ['unhappy', 'Сигнал о недовольном клиенте'], ['plan', 'План на сегодня в 9 утра']];
const MONTHS = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август',
  'сентябрь', 'октябрь', 'ноябрь', 'декабрь'];

function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_ctt">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_ctt"></div><div class="_ctb"></div></div>';
  bg.querySelector('#_ctt').textContent = title;
  const close = () => bg.remove();
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {body: bg.querySelector('._ctb'), close, open: () => bg.isConnected};
}

const text = t => '<div class="li-sub" style="white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0">'
  + esc(t || '') + '</div>';
const button = (cls, label, primary) => '<button type="button" class="btn ' + (primary ? 'btn-p' : 'btn-s')
  + ' ' + cls + '" style="width:100%;margin-top:6px">' + label + '</button>';

export function monthLabel(ym) {
  const [y, m] = String(ym).split('-').map(Number);
  return (MONTHS[m - 1] || ym) + ' ' + y;
}

async function load(path) {
  try { return await api(path); } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось')); return null; }
}

function download(path, ok) {
  return openTicketLink(path, ok || '✅ Файл открывается для скачивания…');
}

async function showText(title, path, then) {
  const d = await load(path);
  if (!d) return;
  const s = sheet(title);
  s.body.innerHTML = text(d.text) + (then ? then(d) : '');
  return s;
}

async function weekly() {
  await showText('📈 Сводка недели', '/api/miniapp/crm/tools/weekly');
}

// План на сегодня. Бот присылает его в окно 9:00–11:59 и позже не досылает:
// открыл мини-апп днём — и узнать, что горит, было негде.
async function todayPlan() {
  await showText('🌅 План на сегодня', '/api/miniapp/crm/tools/plan');
}

// Что повторяется в жалобах и в сомнениях. Раньше это существовало ОДНОЙ
// строкой в воскресной сводке: пропустил сообщение — и общую причину потерь
// не видно до следующей недели. Задание ставит владелец: отсюда никому
// ничего не уходит, и кнопка только копирует текст.
async function repeats() {
  const d = await load('/api/miniapp/crm/tools/repeats');
  if (!d) return;
  const s = sheet('🛠 Что повторяется');
  const cs = d.complaints || [];
  const os = d.objections || [];
  let h = '';
  if (!cs.length) {
    h += text('Повторяющихся жалоб за месяц нет: ни одна тема или товар не '
      + 'встретились у ' + (d.min_clients || 2) + ' разных клиентов.');
  } else {
    h += '<div class="sec">Жалобы за месяц</div>'
      + cs.map((c, i) => '<div class="row"><div class="row-body">'
        + '<div class="row-name">' + esc(c.name) + ' — ' + num(c.clients)
        + (c.kind === 'product' ? ' кл. по товару' : ' кл. по теме') + '</div>'
        + (c.topic ? '<div class="row-val">чаще про ' + esc(c.topic) + '</div>' : '')
        + '<div class="row-val">' + esc(c.task) + '</div>'
        + '<button type="button" class="btn btn-s _ctrc" data-i="' + i
        + '" style="margin-top:4px">📋 Скопировать задание</button>'
        + '</div></div>').join('');
  }
  if (os.length) {
    h += '<div class="sec">В чём сомневаются (' + num(d.days || 30) + ' дней)</div>'
      + os.map(o => '<div class="row"><div class="row-body">'
        + '<div class="row-name">' + esc(o.name) + ' — ' + num(o.dialogs) + '</div>'
        + '<div class="row-val">' + esc(o.idea) + '</div>'
        + (o.enough ? '' : '<div class="row-val" style="color:var(--hint)">реже '
          + num(d.min_dialogs || 5) + ' диалогов — в сводку такая тема не идёт</div>')
        + '</div></div>').join('');
  }
  s.body.innerHTML = h + text(d.note || '');
  s.body.querySelectorAll('._ctrc').forEach(b => {
    b.onclick = () => copyText((cs[Number(b.dataset.i)] || {}).task || '');
  });
}

// Закупка под прогноз. В сводке называлось не больше ТРЁХ товаров: четвёртый,
// который кончится послезавтра, владелец не видел. Остаток CRM сама не
// уменьшает — это то, что указано в каталоге, и экран говорит это прямо.
async function stock() {
  const d = await load('/api/miniapp/crm/tools/stock');
  if (!d) return;
  const s = sheet('📦 Что скоро закончится');
  const items = d.items || [];
  let h = '';
  if (!items.length) {
    h += text(d.tracked
      ? 'Ни один товар не кончается в ближайшие ' + num(d.warn_days || 14) + ' дней: '
        + 'прогноз считается по ' + num(d.tracked) + ' товарам с указанным остатком, '
        + 'и только для тех, где за месяц продано от ' + num(d.min_sold || 5) + ' шт.'
      : 'Остаток не указан ни у одного товара, поэтому прогнозировать нечего. '
        + 'Проставьте остаток в каталоге — и прогноз появится сам.');
  } else {
    h += items.map(x => '<div class="row"><div class="row-body">'
      + '<div class="row-name">' + esc(x.name) + '</div>'
      + '<div class="row-val">' + (x.stock === 0 ? 'уже нет'
        : 'осталось ' + num(x.stock) + ' шт., хватит '
          + (x.days < 1 ? 'меньше чем на день' : 'дней на ' + num(x.days)))
      + ' · продаётся около ' + num(x.per_week) + ' шт. в неделю</div>'
      + '<div class="row-val">на месяц докупить ~' + num(x.buy) + ' шт.</div>'
      + '</div></div>').join('');
  }
  if (d.untracked) {
    h += text('У ' + num(d.untracked) + ' активных товаров остаток не указан — '
      + 'они в прогноз не попадают вовсе.');
  }
  s.body.innerHTML = h + text(d.note || '');
}

// Заказы, где клиент сомневался. В утреннем плане была одна строка: число и
// два-три имени. Цитата — СЛОВА клиента, в разметку только через esc().
async function returns() {
  const d = await load('/api/miniapp/crm/tools/returns');
  if (!d) return;
  const s = sheet('↩️ Могут вернуть');
  const rows = d.rows || [];
  if (!rows.length) {
    s.body.innerHTML = text('За ' + num(d.days || 7) + ' дней таких заказов нет: '
      + 'ни в одной переписке по открытым заказам клиент не спрашивал про возврат '
      + 'и не сомневался.');
    return;
  }
  s.body.innerHTML = rows.map(r => '<div class="row"><div class="row-body">'
      + '<div class="row-name">' + esc(r.name)
      + (r.order_id ? ' · заказ №' + num(r.order_id) : '') + '</div>'
      + (r.quote ? '<div class="row-val">«' + esc(r.quote) + '»</div>' : '')
      + '</div></div>').join('')
    + text(d.note || '');
}

async function passport() {
  const s = await showText('📊 Паспорт бизнеса', '/api/miniapp/crm/tools/passport',
    d => d.has_file ? button('_ctpf', '⬇️ Помесячная выручка (CSV)', true) : '');
  const b = s && s.body.querySelector('._ctpf');
  if (b) b.onclick = () => download('/api/miniapp/crm/tools/passport.csv');
}

function book(months) {
  const s = sheet('📒 Книга продаж');
  s.body.innerHTML = text('Заказы месяца одним файлом — черновик для бухгалтера. Проверьте перед подачей.')
    + (months || []).map(m => '<button type="button" class="btn btn-s _ctbm" data-m="' + esc(m)
      + '" style="width:100%;margin-top:6px">⬇️ ' + esc(monthLabel(m)) + '</button>').join('');
  s.body.querySelectorAll('._ctbm').forEach(b => {
    b.onclick = () => download('/api/miniapp/crm/tools/book.csv?month=' + encodeURIComponent(b.dataset.m));
  });
}

async function qr() {
  const d = await load('/api/miniapp/crm/tools/qr');
  if (!d) return;
  const s = sheet('🧾 QR для кассы');
  if (!d.bots || !d.bots.length) { s.body.innerHTML = text(d.empty); return; }
  s.body.innerHTML = d.bots.map(b => '<div style="text-align:center;margin:8px 0">'
    + '<img alt="QR для кассы" style="width:220px;max-width:100%;background:#fff;padding:8px;border-radius:8px" src="'
    + esc(b.png) + '">' + text(b.caption)
    + '<a class="btn btn-s" style="display:block;margin-top:6px" download="qr-' + esc(b.username)
    + '.png" href="' + esc(b.png) + '">⬇️ Сохранить картинку</a></div>').join('');
}

function siteView(s, site) {
  s.body.innerHTML = text(site.preview)
    + (site.has_data ? button('_ctsp', site.published ? 'Снять с публикации' : 'Опубликовать', !site.published) : '')
    + (site.published && site.url ? button('_ctso', '🌐 Открыть страницу') : '');
  const pub = s.body.querySelector('._ctsp');
  if (pub) pub.onclick = async () => {
    const on = !site.published;
    if (on && !await askConfirm('Опубликовать страницу? Её сможет открыть любой, у кого есть ссылка.')) return;
    try {
      const r = await api('/api/miniapp/crm/tools/site', {method: 'POST', body: JSON.stringify({published: on})});
      toast(on ? 'Страница опубликована' : 'Страница снята');
      if (s.open()) siteView(s, r.site);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось')); }
  };
  const open = s.body.querySelector('._ctso');
  if (open) open.onclick = () => { try { tg.openLink(site.url); } catch (_) { window.open(site.url, '_blank'); } };
}

function toggles(s, state) {
  s.body.innerHTML = text('Что CRM присылает в бот. То же, что кнопки «Не присылать» под сообщениями.')
    + TOGGLES.map(([k, l]) => '<label class="row" style="display:flex;align-items:center;gap:8px;padding:8px 0;cursor:pointer">'
      + '<input type="checkbox" class="_ctt" data-k="' + k + '"' + (state[k] ? ' checked' : '') + '> '
      + esc(l) + '</label>').join('');
  s.body.querySelectorAll('._ctt').forEach(c => {
    c.onchange = async () => {
      c.disabled = true;
      try {
        const r = await api('/api/miniapp/crm/tools/toggle', {method: 'POST', body: JSON.stringify({key: c.dataset.k, on: c.checked})});
        toast(c.checked ? 'Будет приходить' : 'Больше не придёт');
        if (s.open()) toggles(s, r.toggles);
      } catch (e) { c.checked = !c.checked; c.disabled = false; toast('⚠️ ' + errRu(e, 'Не получилось')); }
    };
  });
}

// Старые переписки: result.json из Telegram Desktop — то же, что файл боту.
export function openZeroImport() {
  const s = sheet('📥 Загрузить старые переписки');
  s.body.innerHTML = text('Telegram Desktop → Настройки → Продвинутые → Экспорт данных → Личные чаты, '
    + 'формат JSON. Выберите получившийся result.json (до 20 МБ). Клиенты лягут в CRM и во «Входящие».')
    + '<input type="file" accept=".json,application/json" class="_ctzf" style="width:100%;margin-top:8px">'
    + '<div class="_ctzo"></div>';
  const input = s.body.querySelector('._ctzf'), out = s.body.querySelector('._ctzo');
  input.onchange = async () => {
    const file = input.files && input.files[0];
    if (!file) return;
    if (file.size > 20 * 1024 * 1024) { toast('⚠️ Файл больше 20 МБ'); return; }
    input.disabled = true;
    out.innerHTML = text('Разбираю переписки, это займёт до минуты…');
    const fd = new FormData();
    fd.append('file', file, 'result.json');
    try {
      const r = await api('/api/miniapp/crm/tools/zero', {method: 'POST', body: fd, timeoutMs: 180000});
      if (s.open()) out.innerHTML = text(r.text);
    } catch (e) {
      if (s.open()) out.innerHTML = text('⚠️ ' + errRu(e, 'Не получилось загрузить файл'));
    } finally { input.disabled = false; }
  };
}

export async function openCrmTools() {
  const d = await load('/api/miniapp/crm/tools');
  if (!d) return;
  const s = sheet('🧰 Сводка, файлы, QR и сайт');
  const items = [['plan', '🌅 План на сегодня'], ['repeats', '🛠 Что повторяется в жалобах'], ['stock', '📦 Что скоро закончится'], ['returns', '↩️ Могут вернуть'], ['weekly', '📈 Сводка недели сейчас'], ['book', '📒 Книга продаж за месяц'],
    ['passport', '📊 Паспорт бизнеса за год'], ['export', '🗂 Все данные CRM (архив)'],
    ['qr', '🧾 QR для кассы'], ['site', '🌐 Сайт из CRM'], ['toggles', '🔔 Что присылать в бот']];
  s.body.innerHTML = items.map(([k, l]) => '<button type="button" class="btn btn-s _cti" data-k="' + k
    + '" style="width:100%;margin-top:6px;text-align:left">' + l + '</button>').join('');
  s.body.querySelectorAll('._cti').forEach(b => {
    b.onclick = () => {
      const k = b.dataset.k;
      if (k === 'plan') return todayPlan();
      if (k === 'repeats') return repeats();
      if (k === 'stock') return stock();
      if (k === 'returns') return returns();
      if (k === 'weekly') return weekly();
      if (k === 'book') return book(d.months);
      if (k === 'passport') return passport();
      if (k === 'export') return download('/api/miniapp/crm/tools/export.zip', '✅ Архив открывается для скачивания…');
      if (k === 'qr') return qr();
      // Свежее состояние: сайт или переключатель могли поменять в этом же окне.
      if (k === 'site') return load('/api/miniapp/crm/tools').then(x => x && siteView(sheet('🌐 Сайт из CRM'), x.site));
      if (k === 'toggles') return load('/api/miniapp/crm/tools').then(x => x && toggles(sheet('🔔 Что присылать в бот'), x.toggles));
    };
  });
}
