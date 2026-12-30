// «Сеть магазинов»: магазин в каждом городе Гео-сети на одном экране — бот, менеджер,
// канал, ссылка на бота в канале, оплата, переходы и заказы по каждому городу; копия
// точки в выбранные города и пост со ссылкой в уже созданных каналах.
// Ручки: GET /api/miniapp/sales/network, POST /api/miniapp/sales/network/label,
// POST /api/miniapp/sales/network/posts (services/mini_app_shop_network.py),
// POST /api/miniapp/sales/persona/{pid}/geo_deploy (services/mini_app_sales_setup.py).
// ES-модуль: грузится по нажатию «🌐 Сеть магазинов» (screens/sales_manager.js).
// Названия городов, ботов, каналов и точек — данные, в разметку только через esc().

const S = { d: null, sel: new Set(), source: null, personas: [], view: 'list', edit: null, busy: false };
const PAY = { stars: ['Звёзды', 'b-gr'], provider: ['подключена', 'b-gr'],
  no_token: ['нужен токен бота', 'b-or'], off: ['нет', 'b-gy'] };
const POST = { done: ['ссылка в канале', 'b-gr'], queued: ['пост в очереди', 'b-bl'],
  failed: ['пост не вышел', 'b-rd'], none: ['ссылки нет', 'b-or'] };

const $ = id => document.getElementById(id);
const body = () => $('s-shopnet-body');
const badge = (txt, cls) => '<span class="badge ' + cls + '">' + esc(txt) + '</span>';
const cityRows = () => (S.d && S.d.cities) || [];
const byKey = k => cityRows().find(c => c.key === k);

export async function openNetwork(persona) {
  S.source = persona && persona.id ? persona.id : S.source;
  S.view = 'list'; S.edit = null; S.sel = new Set();
  _spScreen('s-shopnet', '🌐 Сеть магазинов', () => load());
  push('s-shopnet');
  const b = body();
  if (b && !b.dataset.wired) {
    b.dataset.wired = '1';
    b.addEventListener('click', onClick);
    b.addEventListener('change', onChange);
  }
  await load();
}

async function load() {
  const b = body();
  if (!b) return;
  b.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const [d, pl] = await Promise.all([
      api('/api/miniapp/sales/network' + (S.source ? '?persona_id=' + encodeURIComponent(S.source) : '')),
      api('/api/miniapp/sales/personas').catch(() => ({})),
    ]);
    S.d = d;
    S.personas = (pl.personas || []).filter(p => p.id);
    if (!S.source || !S.personas.some(p => p.id === S.source)) {
      const own = S.personas.find(p => p.bot_id && cityRows().some(c => c.manager && c.manager.persona_id === p.id));
      S.source = (own || S.personas[0] || {}).id || null;
    }
    render();
  } catch (e) {
    if (body()) body().innerHTML = errHtml(errRu(e, 'Не удалось загрузить сеть'), 'spNetwork()');
  }
}

function render() {
  const b = body();
  if (!b || !S.d) return;
  if (S.view === 'deploy') return renderDeploy();
  if (S.view === 'posts') return renderPosts();
  const t = S.d.totals || {};
  if (!t.cities) {
    b.innerHTML = '<div class="empty"><div class="empty-ico">🌐</div><div class="empty-title">Сети пока нет</div>' +
      '<div class="empty-sub">Сеть собирается из ботов и каналов, которые Гео-сеть создала по городам. ' +
      'Создайте ботов и каналы в Фабрике → Гео-сеть, и города появятся здесь.</div>' +
      '<button class="btn btn-p" style="margin-top:12px" data-act="factory">Открыть Гео-сеть</button></div>';
    return;
  }
  const stat = (lbl, val, sub) => '<div class="ui-stat"><div class="ui-stat-lbl">' + lbl +
    '</div><div class="ui-stat-val">' + val + '</div><div class="ui-stat-sub">' + (sub || '') + '</div></div>';
  let h = '<div class="ui-stats">' +
    stat('🏙 Города', t.cities, t.bots + ' с ботом · ' + t.channels + ' с каналом') +
    stat('💼 Менеджер', t.managers + ' из ' + t.bots, 'отвечает и продаёт') +
    stat('📣 Ссылка в канале', t.linked_channels + ' из ' + t.channels, 'ведёт в бота города') +
    stat('💳 Оплата в чате', t.payments + ' из ' + t.managers, '') +
    stat('🛒 Заказы', t.orders_30d, 'за 30 дней') + '</div>';
  const noMgr = cityRows().filter(c => c.bot && !c.manager);
  const noLink = cityRows().filter(c => c.channel && c.bot && c.post !== 'done' && c.post !== 'queued');
  const noPay = cityRows().filter(c => c.manager && !['stars', 'provider'].includes(c.manager.payment));
  const uiAlert = (txt, act, cls) => '<div class="ui-alert ' + cls + '" data-act="' + act +
    '" style="cursor:pointer"><div class="ui-alert-body"><div class="ui-alert-title">' + txt +
    '</div></div><span class="chev">›</span></div>';
  if (noMgr.length) h += uiAlert('В ' + noMgr.length + ' ' + plural(noMgr.length, 'боте', 'ботах', 'ботах') +
    ' нет менеджера — магазин там не продаёт', 'pick-nomgr', 'is-high');
  if (noLink.length) h += uiAlert('В ' + noLink.length + ' ' + plural(noLink.length, 'канале', 'каналах', 'каналах') +
    ' нет ссылки на бота города', 'pick-nolink', 'is-medium');
  if (noPay.length) h += uiAlert('Оплата в чате не подключена в ' + noPay.length + ' ' +
    plural(noPay.length, 'боте', 'ботах', 'ботах') + ' — открыть первый', 'pay-first', 'is-medium');
  const n = S.sel.size;
  h += '<div style="display:flex;gap:8px;flex-wrap:wrap;margin:10px 0">' +
    '<button class="btn btn-p" style="flex:1 1 45%" data-act="deploy"' + (n ? '' : ' disabled') + '>📑 Магазин в ' +
    (n ? n + ' ' + plural(n, 'город', 'города', 'городов') : 'выбранные города') + '</button>' +
    '<button class="btn btn-s" style="flex:1 1 45%" data-act="posts"' + (n ? '' : ' disabled') +
    '>📣 Ссылка в каналах</button></div>' +
    '<div style="display:flex;justify-content:space-between;align-items:center;margin:4px 2px 6px">' +
    '<div class="sec" style="margin:0">Города</div><button class="btn btn-s" data-act="all">' +
    (n === cityRows().length ? 'Снять выбор' : 'Выбрать все') + '</button></div>';
  h += cityRows().map(rowHtml).join('');
  b.innerHTML = h;
}

function rowHtml(c) {
  const on = S.sel.has(c.key);
  const m = c.manager;
  const bot = c.bot ? '🤖 @' + esc(c.bot.username) : '🤖 ' + badge('бота нет', 'b-gy');
  const mgr = m ? (m.is_source ? badge('исходная точка', 'b-bl') : '💼 ' + esc(m.name)) +
    (m.products ? '' : ' ' + badge('нужны цены', 'b-or')) : badge('нет менеджера', c.bot ? 'b-rd' : 'b-gy');
  const pay = m ? '💳 ' + badge(PAY[m.payment][0], PAY[m.payment][1]) : '';
  const ch = c.channel ? '📣 ' + esc(c.channel.title || ('@' + c.channel.username)) + ' ' +
    badge(POST[c.post][0], POST[c.post][1]) : '📣 ' + badge('канала нет', 'b-gy');
  const stats = c.link && c.link.exists ? '🔗 переходов ' + c.link.clicks + ' · людей ' + c.link.people +
    ' · заказов ' + c.orders_30d : (c.bot ? '🔗 ссылка появится вместе с менеджером' : '');
  let h = '<div class="row" style="align-items:flex-start;gap:10px">' +
    '<input type="checkbox" data-key="' + esc(c.key) + '"' + (on ? ' checked' : '') +
    ' aria-label="Выбрать город" style="width:22px;height:22px;margin-top:2px;flex:none">' +
    '<div class="row-body" style="min-width:0">' +
    '<div class="row-name" data-act="rename" data-key="' + esc(c.key) + '" style="cursor:pointer">' +
    esc(c.city) + ' <span style="color:var(--hint);font-weight:400">✏️</span>' +
    (c.local_currency && m && m.currency !== c.local_currency ?
      ' ' + badge('цены в ' + m.currency + ', в стране ' + c.local_currency, 'b-gy') : '') + '</div>' +
    '<div class="row-val" style="display:flex;flex-direction:column;gap:3px;white-space:normal">' +
    '<div>' + bot + '</div><div>' + mgr + (pay ? ' · ' + pay : '') + '</div><div>' + ch + '</div>' +
    (stats ? '<div>' + stats + '</div>' : '') + '</div>';
  if (S.edit === c.key) {
    h += '<div style="margin-top:8px"><input id="snNom" class="inp" style="width:100%;margin-bottom:6px" maxlength="60" ' +
      'placeholder="Название, например: Варшава" value="' + esc(c.city) + '">' +
      '<input id="snPrep" class="inp" style="width:100%;margin-bottom:6px" maxlength="60" ' +
      'placeholder="В каком городе: Варшаве" value="' + esc(c.city_prep) + '">' +
      '<div style="font-size:var(--fs-xs);color:var(--hint);margin-bottom:6px">Так город будет назван в копиях ' +
      'магазина и в постах. Остальные падежи я подберу сам.</div>' +
      '<div style="display:flex;gap:8px"><button class="btn btn-p" style="flex:1" data-act="save-name" data-key="' +
      esc(c.key) + '">Сохранить</button>' + (c.renamed ? '<button class="btn btn-s" style="flex:1" ' +
      'data-act="reset-name" data-key="' + esc(c.key) + '">Как было</button>' : '') +
      '<button class="btn btn-s" style="flex:1" data-act="cancel-name">Отмена</button></div></div>';
  }
  h += '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">';
  if (c.link && c.link.exists) h += '<button class="btn btn-s" data-act="copy" data-key="' + esc(c.key) +
    '">📋 Ссылка на бота</button>';
  if (m) h += '<button class="btn btn-s" data-act="open" data-pid="' + esc(String(m.persona_id)) +
    '">Открыть менеджера</button>';
  return h + '</div></div></div>';
}

// ── Магазин в выбранные города ──────────────────────────────────────────────
function sourceOptions() {
  return S.personas.map(p => '<option value="' + esc(String(p.id)) + '"' + (p.id === S.source ? ' selected' : '') +
    '>' + esc(p.name || ('Точка ' + p.id)) + '</option>').join('');
}

function renderDeploy() {
  const b = body();
  const src = S.personas.find(p => p.id === S.source);
  if (!src) {
    b.innerHTML = '<div class="empty"><div class="empty-title">Сначала нужен менеджер продаж</div>' +
      '<div class="empty-sub">Настройте одну точку в «Продажах», и её можно будет скопировать во все города.</div>' +
      '<button class="btn btn-s" style="margin-top:12px" data-act="back">Назад к сети</button></div>';
    return;
  }
  b.innerHTML = '<div class="sec">Какую точку копировать</div>' +
    '<select id="snSource" class="inp" style="width:100%;margin-bottom:10px">' + sourceOptions() + '</select>' +
    '<label style="font-size:var(--fs-sm);color:var(--hint);display:block;margin:0 2px 4px">' +
    'Город в текстах этой точки — заменю на город бота в нужном падеже</label>' +
    '<input id="snRef" class="inp" style="width:100%;margin-bottom:10px" maxlength="60" ' +
    'placeholder="Подставлю сам, если точка уже стоит в боте Гео-сети">' +
    '<div class="sec">Цены и валюта</div>' +
    '<label class="chk-row" style="display:flex;gap:8px;align-items:center;margin-bottom:6px">' +
    '<input type="radio" name="snCur" value="same" checked> Как у точки — те же цены во всех городах</label>' +
    '<label class="chk-row" style="display:flex;gap:8px;align-items:center;margin-bottom:10px">' +
    '<input type="radio" name="snCur" value="local"> Местная валюта — цены каждого города зададите сами, ' +
    'до этого товары скрыты</label>' +
    '<button class="btn btn-p" style="width:100%" data-act="deploy-preview">Показать, что будет</button>' +
    '<button class="btn btn-s" style="width:100%;margin-top:6px" data-act="back">Назад к сети</button>' +
    '<div id="snOut" style="margin-top:12px"></div>';
}

async function deploy(step) {
  const out = $('snOut');
  if (!out || S.busy) return;
  S.source = Number($('snSource').value) || S.source;
  const cur = (document.querySelector('input[name="snCur"]:checked') || {}).value || 'same';
  S.busy = true;
  out.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/sales/persona/' + S.source + '/geo_deploy', { method: 'POST', body: JSON.stringify({
      keys: [...S.sel], reference_city: ($('snRef').value || '').trim(), currency: cur, dry_run: step === 1 }) });
  } catch (e) { S.busy = false; out.innerHTML = ''; toast(errRu(e, 'Ошибка')); return; }
  S.busy = false;
  if (!$('snOut')) return;
  const line = (x, extra) => '<div class="row"><div class="row-body"><div class="row-name">' + esc(x.city) +
    '</div><div class="row-val" style="white-space:normal">' + extra + '</div></div></div>';
  let h = '';
  if (step === 1) {
    if (d.source_city) h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:8px">Город-образец: «' +
      esc(d.source_city) + '». Его упоминания в текстах станут городом бота.</div>';
    h += '<div class="sec">' + plural(d.created.length, 'Появится', 'Появятся', 'Появятся') + ' ' + d.created.length + ' ' + plural(d.created.length, 'копия', 'копии', 'копий') + '</div>' +
      d.created.map(x => line(x, esc(x.name) + ' · ' + esc(x.currency) +
        (x.prices_hidden ? ' · ' + badge('цены зададите сами', 'b-or') : ''))).join('');
  } else {
    h += '<div class="sec">✅ Создано копий: ' + d.created.length + '</div>' +
      d.created.map(x => line(x, esc(x.name) + ' <button class="btn btn-s" style="margin-left:6px" data-act="open" ' +
        'data-pid="' + esc(String(x.persona_id)) + '">Открыть</button>')).join('');
    if (d.failed.length) h += '<div class="sec">⚠️ Не получилось: ' + d.failed.length + '</div>' +
      d.failed.map(x => line(x, esc(x.reason))).join('');
  }
  if (d.skipped.length) h += '<div class="sec">Пропущено: ' + d.skipped.length + '</div>' +
    d.skipped.map(x => line(x, esc(x.reason))).join('');
  if (step === 1 && d.created.length) h += '<button class="btn btn-p" style="width:100%;margin-top:10px" ' +
    'data-act="deploy-go">Создать ' + d.created.length + ' ' + plural(d.created.length, 'копию', 'копии', 'копий') + '</button>';
  if (step === 1 && !d.created.length) h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 2px">' +
    'Создавать нечего: в выбранных городах менеджер уже есть или нет бота.</div>';
  if (step === 2 && d.created.length) h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 2px">' +
    'В каждом боте заведена ссылка с меткой города. Оплату провайдером подключите в каждом боте: Telegram ' +
    'выдаёт токен на конкретного бота. Оплата Звёздами перенесена.</div>' +
    '<button class="btn btn-s" style="width:100%" data-act="back-reload">К сети</button>';
  out.innerHTML = h;
}

// ── Пост со ссылкой в каналах ───────────────────────────────────────────────
function renderPosts() {
  const b = body();
  b.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 8px">Опубликую в канале ' +
    'каждого выбранного города пост со ссылкой на бота того же города. Аккаунт-владелец канала публикует ' +
    'его обычной операцией: с паузой, журналом и остановкой. Где пост уже вышел — пропущу.' +
    (S.d.canary_open ? '' : ' Первый раз — не больше трёх каналов: сначала убедимся, что всё работает.') + '</div>' +
    '<textarea id="snPost" class="inp" rows="4" style="width:100%" maxlength="1500">' + esc(S.d.default_post) + '</textarea>' +
    '<div style="font-size:var(--fs-xs);color:var(--hint);margin:4px 2px 10px">{{CITY}} — город, {{CITY_PREP}} — ' +
    '«в каком городе», {{CITY_GEN}} — «из какого», {{BOT_LINK}} — ссылка на бота города.</div>' +
    '<button class="btn btn-p" style="width:100%" data-act="posts-preview">Показать посты</button>' +
    '<button class="btn btn-s" style="width:100%;margin-top:6px" data-act="back">Назад к сети</button>' +
    '<div id="snOut" style="margin-top:12px"></div>';
}

async function posts(step) {
  const out = $('snOut');
  if (!out || S.busy) return;
  S.busy = true;
  out.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/sales/network/posts', { method: 'POST', body: JSON.stringify({
      keys: [...S.sel], text: $('snPost').value, dry_run: step === 1 }) });
  } catch (e) { S.busy = false; out.innerHTML = ''; toast(errRu(e, 'Ошибка')); return; }
  S.busy = false;
  if (!$('snOut')) return;
  const line = (x, extra) => '<div class="row"><div class="row-body"><div class="row-name">' + esc(x.city) +
    (x.channel ? ' · ' + esc(x.channel) : '') + '</div><div class="row-val" style="white-space:pre-wrap">' +
    extra + '</div></div></div>';
  let h = '';
  if (step === 1) {
    h += '<div class="sec">' + plural(d.planned.length, 'Выйдет', 'Выйдут', 'Выйдут') + ' ' + d.planned.length + ' ' + plural(d.planned.length, 'пост', 'поста', 'постов') + '</div>' +
      d.planned.map(x => line(x, esc(x.text))).join('');
  } else {
    h += '<div class="sec">📣 В очереди: ' + d.queued.length + '</div>' +
      d.queued.map(x => line(x, 'операция №' + x.op_id)).join('');
    if (d.failed.length) h += '<div class="sec">⚠️ Не поставлено: ' + d.failed.length + '</div>' +
      d.failed.map(x => line(x, esc(x.reason))).join('');
  }
  if (d.skipped.length) h += '<div class="sec">Пропущено: ' + d.skipped.length + '</div>' +
    d.skipped.map(x => line(x, esc(x.reason))).join('');
  if (step === 1 && d.planned.length) h += '<button class="btn btn-p" style="width:100%;margin-top:10px" ' +
    'data-act="posts-go">Опубликовать в ' + d.planned.length + ' ' +
    plural(d.planned.length, 'канале', 'каналах', 'каналах') + '</button>';
  if (step === 2) h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 2px">Ход публикации — ' +
    'в «Операциях». Когда пост выйдет, в сети у города появится «ссылка в канале».</div>' +
    '<button class="btn btn-s" style="width:100%" data-act="back-reload">К сети</button>';
  out.innerHTML = h;
}

// ── События ──────────────────────────────────────────────────────────────────
async function saveName(key, reset) {
  try {
    await api('/api/miniapp/sales/network/label', { method: 'POST', body: JSON.stringify({
      key, nom: reset ? '' : ($('snNom').value || '').trim(), prep: reset ? '' : ($('snPrep').value || '').trim() }) });
    S.edit = null;
    toast(reset ? 'Название как в словаре' : 'Название сохранено');
    await load();
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

function onChange(ev) {
  const t = ev.target;
  if (t.matches('input[type="checkbox"][data-key]')) {
    if (t.checked) S.sel.add(t.dataset.key); else S.sel.delete(t.dataset.key);
    render();
  }
}

async function onClick(ev) {
  const el = ev.target.closest('[data-act]');
  if (!el || el.disabled) return;
  const act = el.dataset.act, key = el.dataset.key;
  if (act === 'factory') return openFactory('geo');
  if (act === 'all') {
    S.sel = S.sel.size === cityRows().length ? new Set() : new Set(cityRows().map(c => c.key));
    return render();
  }
  if (act === 'pick-nomgr' || act === 'pick-nolink') {
    S.sel = new Set(cityRows().filter(c => act === 'pick-nomgr' ? (c.bot && !c.manager)
      : (c.channel && c.bot && c.post !== 'done' && c.post !== 'queued')).map(c => c.key));
    S.view = act === 'pick-nomgr' ? 'deploy' : 'posts';
    return render();
  }
  if (act === 'pay-first') {
    const c = cityRows().find(x => x.manager && !['stars', 'provider'].includes(x.manager.payment));
    return c && openPersonaEditor(c.manager.persona_id);
  }
  if (act === 'deploy' || act === 'posts') { S.view = act; return render(); }
  if (act === 'back') { S.view = 'list'; return render(); }
  if (act === 'back-reload') { S.view = 'list'; S.sel = new Set(); return load(); }
  if (act === 'deploy-preview') return deploy(1);
  if (act === 'deploy-go') { el.disabled = true; return deploy(2); }
  if (act === 'posts-preview') return posts(1);
  if (act === 'posts-go') { el.disabled = true; return posts(2); }
  if (act === 'rename') { S.edit = S.edit === key ? null : key; return render(); }
  if (act === 'cancel-name') { S.edit = null; return render(); }
  if (act === 'save-name') return saveName(key, false);
  if (act === 'reset-name') return saveName(key, true);
  if (act === 'open') return openPersonaEditor(Number(el.dataset.pid));
  if (act === 'copy') {
    const c = byKey(key);
    return c && c.link && copyToClipboard(c.link.url, '📋 Ссылка на бота скопирована');
  }
}
