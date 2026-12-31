// ── «Услуги и поставщики»: каталог услуг и кабинет поставщика ──────────────
// РАЗРЫВ. Подсистема поставщиков построена целиком (services/provider_
// marketplace.py): регистрация поставщика, его услуги с ценой, остатком и
// сроком, API-ключи для автоматизации, каталог проверенных услуг, модерация
// статуса платформой — одиннадцать ручек, и ни одной кнопки в мини-аппе.
// Каталог, которого не видно, не покупают; поставщик, которого нельзя
// зарегистрировать, не приходит.
//
// Экран: каталог с поиском и отбором по категории (страницами), «я
// поставщик» — свои поставщики, услуги с тумблером, выдача и отзыв ключей,
// и модерация для владельца платформы.
'use strict';

let MP_TAB = 'catalog', MP_ITEMS = [], MP_OFFSET = 0, MP_MAYBE_MORE = false,
    MP_PAGE = null,
    MP_MINE = [], MP_DETAIL = null, MP_ADMIN = [], MP_CAT = '', MP_Q = '',
    MP_LOADING = false;
// Состояние магазина одним объектом: в первое открытие уходит одно имя.
const MPS = { sort: 'rating', orders: [], fav: [] };
// Срез вкладки «Заказы» и числа по состояниям (с сервера, по всем заказам).
MPS.ostatus = '';
MPS.ocounts = null;
MPS.ostatusRu = null;
// «Что закрывает услуга» — словарь с сервера (provider_marketplace.RESOURCE_KIND_RU).
// Поля с этим в форме поставщика не было вовсе: экран слал пустую строку из
// несуществующего поля mpSrvKind, и срез каталога по потребности стоял
// мёртвым, хотя ручка его принимает (`?kind=`).
let MP_KINDS_RU = null;
let MP_KIND = '';
const MP_LIMIT = 30;

const MP_CAT_RU = {
  proxy: 'Прокси', accounts: 'Аккаунты', smm: 'SMM', hosting: 'Хостинг',
  content: 'Контент', design: 'Дизайн', verification: 'Верификация',
  sms: 'SMS', payments: 'Платежи', analytics: 'Аналитика', other: 'Прочее',
};
const MP_STATUS_RU = {
  pending: '⏳ на проверке', verified: '✅ проверен',
  rejected: '❌ отклонён', suspended: '⛔ приостановлен',
};

function mpCatRu(c) { return MP_CAT_RU[c] || String(c || ''); }
function mpStatusRu(s) { return MP_STATUS_RU[s] || String(s || ''); }

// Цена приходит в центах: делить на сто на экране — единственное место, где
// это делается, иначе «1000» однажды покажется как тысяча долларов.
function mpPrice(cents, currency, unit) {
  const c = Number(cents || 0);
  const whole = Math.floor(c / 100), rest = Math.abs(c % 100);
  const sign = (currency === 'RUB' || currency === 'руб') ? '₽' : '$';
  const amount = rest ? num(whole) + ',' + String(rest).padStart(2, '0') : num(whole);
  return sign + amount + (unit ? ' / ' + String(unit) : '');
}

async function openMpMarket(tab) {
  push('s-mpmarket');
  MP_TAB = tab || 'home';
  MP_DETAIL = null; MPS.item = null; MPS.order = null; MPS.stock = null; MPS.pub = null;
  txt('mpBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  await loadMpMarket();
}

async function loadMpMarket(more) {
  if (MP_LOADING) return;
  MP_LOADING = true;
  try {
    if (MP_TAB === 'home') {
      MPS.home = await api('/api/miniapp/mp/home');
      MPS.me = MPS.home.me || MPS.me;
    } else if (MP_TAB === 'cart') {
      MPS.cart = await api('/api/miniapp/mp/cart', { method: 'POST',
        body: JSON.stringify({ items: _mpV().mpCartGet() }) });
    } else if (MP_TAB === 'fav') {
      MPS.fav = listOf(await api('/api/miniapp/mp/favorites'), 'items');
    } else if (MP_TAB === 'catalog') {
      if (!more) { MP_OFFSET = 0; MP_ITEMS = []; }
      const p = new URLSearchParams();
      p.set('limit', MP_LIMIT);
      p.set('offset', MP_OFFSET);
      if (MP_CAT) p.set('category', MP_CAT);
      if (MP_KIND) p.set('kind', MP_KIND);
      if (MP_Q) p.set('q', MP_Q);
      p.set('sort', MPS.sort);
      const d = await api('/api/miniapp/mp/catalog?' + p.toString());
      const items = listOf(d, 'items');
      if (d.kinds_ru && typeof d.kinds_ru === 'object') MP_KINDS_RU = d.kinds_ru;
      MP_ITEMS = MP_ITEMS.concat(items);
      MP_OFFSET = MP_ITEMS.length;
      MP_PAGE = d.page || null;
      MP_MAYBE_MORE = !!(MP_PAGE && MP_PAGE.has_more);
    } else if (MP_TAB === 'orders') {
      if (!more) MPS.orders = [];
      const d = await api('/api/miniapp/mp/orders?limit=30&offset=' + MPS.orders.length
        + (MPS.ostatus ? '&status=' + encodeURIComponent(MPS.ostatus) : ''));
      MPS.orders = MPS.orders.concat(listOf(d, 'items'));
      MPS.opage = d.page || null;
      // Срезы считает сервер по ВСЕМ заказам, а слова состояний приходят
      // оттуда же, откуда подписан сам заказ (mp_shop.STATUS_RU): своего
      // словаря состояний заказа на экране не заводим.
      if (d.counts) MPS.ocounts = d.counts;
      if (d.status_ru) MPS.ostatusRu = d.status_ru;
    } else if (MP_TAB === 'mine') {
      MP_MINE = listOf(await api('/api/miniapp/mp/mine'), 'providers');
      MP_DETAIL = null;
    } else if (MP_TAB === 'admin') {
      MP_ADMIN = listOf(await api('/api/miniapp/mp/admin/providers'), 'providers');
      MPS.adm = await api('/api/miniapp/mp/admin/shop');
      // Очередь споров — это деньги, которые кто-то ждёт: до пятьдесят
      // первого спора раньше нельзя было добраться никак, хотя их число
      // стояло рядом в заголовке.
      const _adm = await api('/api/miniapp/mp/orders?role=admin&status=disputed&limit=50');
      MPS.adm.list = listOf(_adm, 'items');
      MPS.adm.total = (_adm.page && _adm.page.total != null) ? _adm.page.total : null;
    }
    if (MP_TAB !== 'home' && !more) _mpV().mpMeLoad();
    _mpRender();
  } catch (e) {
    if (more) toast('⚠️ ' + errRu(e, 'Не удалось подгрузить'));
    else txt('mpBody', errHtml(errRu(e, 'Не удалось загрузить каталог услуг'),
                               retryCall('loadMpMarket')));
  } finally { MP_LOADING = false; }
}

function mpTab(tab) {
  MP_TAB = tab; MP_DETAIL = null; MPS.item = null; MPS.order = null; MPS.stock = null; MPS.pub = null;
  loadMpMarket();
}
function mpMore() { loadMpMarket(true); }
function mpSetCat(c) { MP_CAT = (MP_CAT === c) ? '' : c; loadMpMarket(); }
function mpSetKind(k) { MP_KIND = (MP_KIND === k) ? '' : k; MP_TAB = 'catalog'; loadMpMarket(); }
function mpSearch(q) { MP_Q = String(q || '').trim(); MP_TAB = 'catalog'; MPS.item = null; loadMpMarket(); }

async function mpOpenProvider(pid) {
  txt('mpBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    MP_DETAIL = await api('/api/miniapp/mp/provider/' + Number(pid));
    _mpRender();
    // Своим запросом: история листается, и подмешивать её страницы в
    // карточку значило бы тянуть весь журнал сразу.
    mpAuditLoad(Number(pid));
    mpShopLoad(Number(pid));
  } catch (e) {
    txt('mpBody', errHtml(errRu(e, 'Не удалось открыть поставщика'),
                          retryCall('mpOpenProvider', Number(pid))));
  }
}

async function mpRegister() {
  const get = id => (document.getElementById(id) || {}).value || '';
  const name = String(get('mpRegName')).trim();
  if (!name) { toast('⚠️ Назовите поставщика'); return; }
  try {
    await api('/api/miniapp/mp/register', { method: 'POST', body: JSON.stringify({
      name: name,
      category: get('mpRegCat') || 'other',
      description: String(get('mpRegDesc')).trim(),
      website: String(get('mpRegSite')).trim(),
      contact: String(get('mpRegContact')).trim(),
    })});
    toast('✅ Заявка отправлена на проверку');
    MP_TAB = 'mine';
    await loadMpMarket();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось зарегистрировать')); }
}

async function mpCreateService(pid) {
  const get = id => (document.getElementById(id) || {}).value || '';
  const title = String(get('mpSrvTitle')).trim();
  const price = String(get('mpSrvPrice')).trim();
  if (!title) { toast('⚠️ Назовите услугу'); return; }
  if (!price) { toast('⚠️ Укажите цену'); return; }
  try {
    await api('/api/miniapp/mp/provider/' + Number(pid) + '/service', {
      method: 'POST', body: JSON.stringify({
        title: title,
        category: get('mpSrvCat') || 'other',
        resource_kind: get('mpSrvKind') || '',
        description: String(get('mpSrvDesc')).trim(),
        price: price,
        unit: String(get('mpSrvUnit')).trim() || 'unit',
        sla_hours: Number(get('mpSrvSla')) || 24,
      })});
    toast('✅ Услуга добавлена');
    await mpOpenProvider(pid);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось добавить услугу')); }
}

async function mpToggleService(sid, active, pid) {
  try {
    await api('/api/miniapp/mp/service/' + Number(sid) + '/toggle', {
      method: 'POST', body: JSON.stringify({ active: !!active }) });
    toast(active ? '✅ Услуга в каталоге' : 'Услуга скрыта');
    await mpOpenProvider(pid);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось переключить услугу')); }
}

// Ключ показывается РОВНО один раз: сервер хранит только его отпечаток. Поэтому
// не тост, а отдельная карточка с кнопкой «Копировать» — тост исчезает сам, и
// владелец оставался бы с ключом, которого больше нигде нет.
async function mpIssueKey(pid) {
  try {
    const r = await api('/api/miniapp/mp/provider/' + Number(pid) + '/apikey',
                        { method: 'POST' });
    const key = (r && r.key && r.key.api_key) || '';
    if (!key) { toast('✅ Ключ выдан'); await mpOpenProvider(pid); return; }
    txt('mpBody', `<div class="card" style="margin:12px 16px;padding:14px">
      <div style="font-weight:600;margin-bottom:6px">🔑 Новый ключ доступа</div>
      <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.6">Скопируйте его сейчас: сервер хранит только отпечаток, и показать ключ второй раз невозможно.</div>
      <div style="display:flex;align-items:center;gap:8px;margin-top:10px">
        <code style="word-break:break-all;font-size:var(--fs-sm);flex:1">${esc(String(key))}</code>
        <button class="btn btn-s" style="flex:0 0 auto" onclick="mpCopyKey('${escJs(String(key))}')">Копировать</button>
      </div>
      <button class="btn btn-p" style="width:100%;margin-top:12px" onclick="mpOpenProvider(${Number(pid)})">Я сохранил ключ</button>
    </div>`);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось выдать ключ')); }
}

function mpCopyKey(key) {
  copyText(String(key || ''));
  toast('📋 Ключ скопирован');
}

async function mpRevokeKey(pid, kid) {
  if (!await askConfirm('Отозвать ключ? Всё, что им пользуется, перестанет работать.')) return;
  try {
    await api('/api/miniapp/mp/provider/' + Number(pid) + '/apikey/' + Number(kid) + '/revoke',
              { method: 'POST' });
    toast('✅ Ключ отозван');
    await mpOpenProvider(pid);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось отозвать ключ')); }
}

async function mpAdmDisputesMore() {
  const a = MPS.adm || {};
  const have = listOf(a, 'list');
  try {
    const d = await api('/api/miniapp/mp/orders?role=admin&status=disputed&limit=50&offset=' + have.length);
    const add = listOf(d, 'items');
    const known = new Set(have.map(x => String(x.id)));
    MPS.adm.list = have.concat(add.filter(x => !known.has(String(x.id))));
    MPS.adm.total = add.length
      ? ((d.page && d.page.total != null) ? d.page.total : null)
      : MPS.adm.list.length;
    _mpRender();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось догрузить споры')); }
}

async function mpAdminStatus(pid, status) {
  if (!await askConfirm('Поставщик: ' + mpStatusRu(status) + '?')) return;
  try {
    await api('/api/miniapp/mp/admin/provider/' + Number(pid) + '/status', {
      method: 'POST', body: JSON.stringify({ status: status }) });
    toast('✅ Статус изменён');
    await loadMpMarket();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось изменить статус')); }
}

// ── Отрисовка ───────────────────────────────────────────────────────────────
function _mpRender() {
  // Вкладку модерации рисуем по флагу, который приходит с входом
  // (`/api/miniapp/auth`), а не по успеху запроса: иначе каждый обычный
  // владелец получал бы на открытии экрана 403 — ответ, который сервер
  // обязан отдать, но который в журнале выглядит как попытка взлома.
  const me = MPS.me || {}, b = me.buyer || {}, sl = me.seller || {};
  const cartN = _mpV().mpCartGet().length;
  const tabs = [['home', '🏠 Главная', 0], ['catalog', '🔍 Каталог', 0],
    ['cart', '🛒 Корзина', cartN], ['orders', '🧾 Заказы', (b.to_confirm || 0) + (b.unread || 0)],
    ['fav', '❤️ Избранное', 0], ['mine', '🏷 Продаю', (sl.to_deliver || 0) + (sl.unread || 0)]]
    .concat(window._AUTH_IS_ADMIN === true ? [['admin', '⚙️ Модерация', 0]] : []);
  const head = `<div class="lf-chips" role="group" aria-label="Разделы магазина">` +
    tabs.map(([k, label, n]) => `<span class="chip${MP_TAB === k ? ' on' : ''}" role="button" ` +
      `tabindex="0" onclick="mpTab('${escJs(k)}')">${esc(label)}${n ? ` <b style="color:var(--accent)">${num(n)}</b>` : ''}</span>`).join('') + `</div>`;
  if (MPS.pub) { txt('mpBody', head + _mpV()._mpShopPage()); return; }
  if (MPS.order) { txt('mpBody', head + _mpV()._mpOrderPage()); return; }
  if (MPS.item) { txt('mpBody', head + _mpV()._mpItemPage()); return; }
  if (MPS.stock) { txt('mpBody', head + _mpV()._mpStockPage()); return; }
  if (MP_DETAIL) { txt('mpBody', head + _mpProviderDetail()); return; }
  if (MP_TAB === 'home') { txt('mpBody', head + _mpV()._mpHome()); return; }
  if (MP_TAB === 'cart') { txt('mpBody', head + _mpV()._mpCart()); return; }
  if (MP_TAB === 'fav') { txt('mpBody', head + _mpV()._mpFav()); return; }
  if (MP_TAB === 'orders') { txt('mpBody', head + _mpV()._mpOrders()); return; }
  if (MP_TAB === 'mine') { txt('mpBody', head + _mpMine()); return; }
  if (MP_TAB === 'admin') { txt('mpBody', head + _mpAdmin()); return; }
  txt('mpBody', head + _mpCatalog());
}

function _mpCatalog() {
  const cats = Object.keys(MP_CAT_RU);
  const filters = `<div style="margin:0 16px 10px">
      <input class="inp" type="search" value="${esc(MP_Q)}" placeholder="🔍 Что нужно: прокси, аккаунты, дизайн"
             onchange="mpSearch(this.value)" aria-label="Поиск по каталогу">
    </div>
    <div class="lf-chips" role="group" aria-label="Категории">` +
    cats.map(c => `<span class="chip${MP_CAT === c ? ' on' : ''}" role="button" tabindex="0" ` +
      `onclick="mpSetCat('${escJs(c)}')">${esc(mpCatRu(c))}</span>`).join('') + `</div>` +
    // Срез «что закрывает»: ручка принимала его с самого начала, а нажать было
    // негде. Показываем только когда словарь приехал с сервера.
    (MP_KINDS_RU ? `<div class="lf-chips" role="group" aria-label="Что нужно закрыть">`
      + Object.keys(MP_KINDS_RU).filter(k => k).map(k =>
        `<span class="chip${MP_KIND === k ? ' on' : ''}" role="button" tabindex="0" `
        + `onclick="mpSetKind('${escJs(k)}')">${esc(MP_KINDS_RU[k])}</span>`).join('')
      + `</div>` : '') +
    `<div style="margin:0 16px 10px">` + UI.segmented([
      { value: 'rating', label: '⭐ Рейтинг' }, { value: 'price', label: 'Дешевле' },
      { value: 'popular', label: 'Хиты' }, { value: 'new', label: 'Новые' }], MPS.sort, 'mpSort') + `</div>`;
  if (!MP_ITEMS.length) {
    return filters + ((MP_CAT || MP_KIND || MP_Q)
      ? empty('🔍', 'Ничего не найдено', 'По этому запросу услуг нет. Снимите отбор или поищите иначе.',
              { label: '✖️ Сбросить отбор', fn: 'mpResetFilters()' })
      : empty('🛒', 'Каталог пуст', 'Проверенных поставщиков пока нет. Если вы продаёте услуги — зарегистрируйтесь во вкладке «Я поставщик».'));
  }
  return filters + '<div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:0 16px">'
    + MP_ITEMS.map(x => _mpV()._mpCard(x)).join('') + '</div>' + '<div style="margin:10px 16px">' + UI.more({
    shown: MP_ITEMS.length,
    total: MP_PAGE && MP_PAGE.total != null ? MP_PAGE.total : null,
    maybeMore: MP_MAYBE_MORE,
    fn: 'mpMore()', allLabel: 'Показаны все найденные услуги',
  }) + '</div>';
}

function mpResetFilters() { MP_CAT = ''; MP_KIND = ''; MP_Q = ''; loadMpMarket(); }

// Варианты «что закрывает услуга» — из словаря с сервера. Пока он не приехал,
// поля не выдумываем: пустой выбор честнее выдуманного списка.
function mpKindOptions(selected) {
  const src = MP_KINDS_RU || {};
  const keys = Object.keys(src);
  if (!keys.length) return '<option value="">Не указано</option>';
  return keys.map(k => `<option value="${esc(k)}"${(selected || '') === k ? ' selected' : ''}>`
    + `${esc(k ? 'Закрывает: ' + src[k] : src[k])}</option>`).join('');
}

function _mpMine() {
  const cats = Object.keys(MP_CAT_RU);
  const form = `<details class="card" style="margin:12px 16px;padding:12px">
    <summary style="font-weight:600;cursor:pointer">➕ Стать поставщиком</summary>
    <div style="margin-top:10px;display:flex;flex-direction:column;gap:8px">
      <input id="mpRegName" class="inp" placeholder="Название" maxlength="120">
      <select id="mpRegCat" class="inp">${cats.map(c => `<option value="${esc(c)}">${esc(mpCatRu(c))}</option>`).join('')}</select>
      <textarea id="mpRegDesc" class="inp" rows="2" placeholder="Чем занимаетесь" maxlength="600"></textarea>
      <input id="mpRegSite" class="inp" placeholder="Сайт (необязательно)" maxlength="200">
      <input id="mpRegContact" class="inp" placeholder="Связь: @ник или почта" maxlength="200">
      <button class="btn btn-p" onclick="mpRegister()">Отправить на проверку</button>
      <div style="font-size:var(--fs-sm);color:var(--hint)">Услуги попадут в каталог после проверки платформой.</div>
    </div>
  </details>`;
  if (!MP_MINE.length) {
    return form + empty('🏷', 'Вы ещё не поставщик',
      'Зарегистрируйтесь — и ваши услуги увидят владельцы других аккаунтов.');
  }
  return form + '<div class="sec">Мои поставщики</div><div class="lst">' + MP_MINE.map(p =>
    `<div class="li" role="button" tabindex="0" onclick="mpOpenProvider(${Number(p.id)})">
      <div class="ava">${esc(String(p.name || '?')[0].toUpperCase())}</div>
      <div class="li-body"><div class="li-name">${esc(String(p.name || ''))}</div>
      <div class="li-sub">${esc([mpStatusRu(p.status), mpCatRu(p.category)].filter(Boolean).join(' · '))}</div></div>
      <span class="chev">›</span>
    </div>`).join('') + '</div>';
}

function _mpProviderDetail() {
  const d = MP_DETAIL || {};
  const p = d.provider || {};
  const services = listOf(d, 'services'), keys = listOf(d, 'api_keys');
  const cats = Object.keys(MP_CAT_RU);
  let h = `<div class="card" style="margin:12px 16px;padding:12px">
    <div style="font-weight:600">${esc(String(p.name || ''))}</div>
    <div style="font-size:var(--fs-md);color:var(--hint);margin-top:4px">${esc([mpStatusRu(p.status), mpCatRu(p.category)].filter(Boolean).join(' · '))}</div>
    ${p.status === 'pending' ? '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">Пока идёт проверка, услуги в каталоге не показываются.</div>' : ''}
    <button class="btn btn-s" style="margin-top:10px" onclick="mpTab('mine')">◀️ К списку</button>
  </div><div id="mpShop"></div>`;
  h += '<div class="sec">Услуги' + (services.length ? ' — ' + num(services.length) : '') + '</div>';
  h += services.length ? '<div class="lst">' + services.map(s =>
    `<div class="li" style="display:block;padding:11px 14px">
      <div style="display:flex;align-items:center;gap:10px">
        <div class="li-body">
          <div class="li-name">${esc(String(s.title || ''))}${s.is_active ? '' : ' <span style="color:var(--hint);font-size:var(--fs-sm)">(скрыта)</span>'}</div>
          <div class="li-sub">${esc([mpCatRu(s.category),
            (MP_KINDS_RU && s.resource_kind) ? 'закрывает: ' + MP_KINDS_RU[s.resource_kind] : '',
            mpPrice(s.price_cents, s.currency, s.unit)].filter(Boolean).join(' · '))}</div>
        </div>
        <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="mpToggleService(${Number(s.id)},${s.is_active ? 'false' : 'true'},${Number(p.id)})">${s.is_active ? 'Скрыть' : 'Показать'}</button>
      </div>
      <div style="display:flex;align-items:center;gap:8px;margin-top:8px">
        <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="mpOpenStock(${Number(s.id)})">⚙️ Настроить и склад</button>
        <span style="font-size:var(--fs-sm);color:var(--hint)">${esc(_mpV().mpDeliveryRu(s))}</span>
      </div>
    </div>`).join('') + '</div>'
    : empty('📦', 'Услуг пока нет', 'Добавьте первую — она попадёт в каталог после проверки поставщика.');
  h += `<details class="card" style="margin:12px 16px;padding:12px">
    <summary style="font-weight:600;cursor:pointer">➕ Добавить услугу</summary>
    <div style="margin-top:10px;display:flex;flex-direction:column;gap:8px">
      <input id="mpSrvTitle" class="inp" placeholder="Название услуги" maxlength="120">
      <select id="mpSrvCat" class="inp" aria-label="Категория услуги">${cats.map(c => `<option value="${esc(c)}">${esc(mpCatRu(c))}</option>`).join('')}</select>
      <select id="mpSrvKind" class="inp" aria-label="Что закрывает услуга">${mpKindOptions()}</select>
      <div style="display:flex;gap:8px">
        <input id="mpSrvPrice" class="inp" placeholder="Цена, напр. 9.90" style="flex:1">
        <input id="mpSrvUnit" class="inp" placeholder="за что: шт, 1000" style="flex:1">
      </div>
      <input id="mpSrvSla" class="inp" type="number" min="1" value="24" placeholder="Срок исполнения, часов">
      <textarea id="mpSrvDesc" class="inp" rows="2" placeholder="Что входит" maxlength="600"></textarea>
      <button class="btn btn-p" onclick="mpCreateService(${Number(p.id)})">Добавить</button>
      <div style="font-size:var(--fs-sm);color:var(--hint)">Значок, поля для покупателя, автовыдачу и склад настроите кнопкой «⚙️ Настроить и склад».</div>
    </div>
  </details>`;
  h += '<div class="sec">🔑 Ключи доступа</div>';
  h += keys.length ? '<div class="lst">' + keys.map(k =>
    `<div class="li"><div class="li-body">
      <div class="li-name">${esc(String(k.prefix || k.label || ('Ключ #' + k.id)))}</div>
      <div class="li-sub">${esc([k.created_at ? 'выдан ' + ago(k.created_at) : '', k.revoked_at ? 'отозван' : 'действует'].filter(Boolean).join(' · '))}</div>
    </div>${k.revoked_at ? '' : `<button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="mpRevokeKey(${Number(p.id)},${Number(k.id)})">Отозвать</button>`}</div>`).join('') + '</div>'
    : '<div style="font-size:var(--fs-md);color:var(--hint);padding:0 16px">Ключи нужны, чтобы принимать заказы автоматически. Пока ни одного.</div>';
  h += `<div style="margin:10px 16px"><button class="btn btn-s" style="width:100%" onclick="mpIssueKey(${Number(p.id)})">Выдать новый ключ</button></div>`;
  // История событий: до этого провайдер видел только текущий статус
  // («Отклонён») и не мог узнать ни когда это случилось, ни по какой
  // причине, хотя причина лежала в журнале с самого начала.
  h += '<div class="sec">📜 История</div>'
    + '<div id="mpAudit" style="padding:0 16px"></div>';
  return h;
}

// ── История событий поставщика ────────────────────────────────────────────
//
// `provider_marketplace.audit` пишет в `mp_audit_log` с schema_v203: кто
// подал заявку, кто проверил или отклонил и ПОЧЕМУ, когда выдали и отозвали
// ключ API, когда включили услугу. Не читал эту таблицу НИКТО — ни бот, ни
// мини-апп. Подписи события и сущности приходят С СЕРВЕРА
// (`AUDIT_ACTIONS_RU`): `action` — машинное слово («update_profile»,
// «catalog_sync»), и печатать его человеку то же, что печатать имя столбца.
let MP_AUDIT = [], MP_AUDIT_TOTAL = 0, MP_AUDIT_PID = 0;

async function mpAuditLoad(pid, more) {
  const box = document.getElementById('mpAudit');
  if (!box) return;
  if (!more || MP_AUDIT_PID !== Number(pid)) {
    MP_AUDIT = []; MP_AUDIT_TOTAL = 0; MP_AUDIT_PID = Number(pid);
  }
  if (!MP_AUDIT.length) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/mp/provider/' + Number(pid)
      + '/audit?limit=30&offset=' + MP_AUDIT.length);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'История не загрузилась'),
                            retryCall('mpAuditLoad', Number(pid)));
    return;
  }
  MP_AUDIT = MP_AUDIT.concat(listOf(d, 'items'));
  MP_AUDIT_TOTAL = totalOf(d, MP_AUDIT);
  if (!MP_AUDIT.length) {
    box.innerHTML = '<div style="font-size:var(--fs-md);color:var(--hint)">Событий пока нет.</div>';
    return;
  }
  box.innerHTML = MP_AUDIT.map(e =>
    '<div style="padding:7px 0;border-bottom:1px solid var(--sep)">'
    + '<div style="font-size:var(--fs-md)">' + esc(e.action_label || '') + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint)">' + esc(e.entity_label || '')
    + (e.created_at ? ' · ' + ago(e.created_at) : '') + '</div>'
    // Причина отказа — то, ради чего журнал и открывают.
    + (e.reason ? '<div style="font-size:var(--fs-sm);color:var(--orange);margin-top:2px">'
        + esc(String(e.reason).slice(0, 300)) + '</div>' : '')
    + '</div>').join('')
    + moreBtn(MP_AUDIT.length, MP_AUDIT_TOTAL,
              'mpAuditLoad(' + Number(MP_AUDIT_PID) + ',true)');
}

function _mpAdmin() {
  const shop = _mpV()._mpAdminShop();
  if (!MP_ADMIN.length) {
    return shop + empty('⚙️', 'Поставщиков нет', 'Как только кто-то зарегистрируется, заявка появится здесь.');
  }
  return shop + '<div class="sec">Поставщики</div><div class="lst">' + MP_ADMIN.map(p =>
    `<div class="li" style="display:block;padding:11px 14px">
      <div class="li-body">
        <div class="li-name">${esc(String(p.name || ''))}</div>
        <div class="li-sub">${esc([mpStatusRu(p.status), mpCatRu(p.category), p.contact || ''].filter(Boolean).join(' · '))}</div>
      </div>
      <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">
        ${p.status !== 'verified' ? `<button class="btn btn-p" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="mpAdminStatus(${Number(p.id)},'verified')">Проверен</button>` : ''}
        ${p.status !== 'rejected' ? `<button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="mpAdminStatus(${Number(p.id)},'rejected')">Отклонить</button>` : ''}
        ${p.status !== 'suspended' ? `<button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="mpAdminStatus(${Number(p.id)},'suspended')">Приостановить</button>` : ''}
      </div>
    </div>`).join('') + '</div>';
}

// ── Магазин: витрина, товар, заказ, склад, выплаты (services/mp_shop.py) ─────
//
// РАЗРЫВ. Каталог был списком: купить было нельзя, покупатель шёл в личку
// поставщика («Ручная выдача у @…»), и площадка не видела ни денег, ни
// выдачи. Теперь карточка ведёт на страницу товара, оттуда — счёт в звёздах
// Telegram прямо в мини-аппе; автовыдача отдаёт товар сразу после оплаты, а
// ручная — заказом со статусами и перепиской.
// Словари — внутри функций: так они уходят в ленивый кусок вместе с экраном.

function mpSort(v) { MPS.sort = String(v || 'rating'); loadMpMarket(); }

async function mpOpenItem(sid) {
  txt('mpBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    MPS.item = await api('/api/miniapp/mp/item/' + Number(sid));
    MPS.item.qty = Math.max(1, Number((MPS.item.service || {}).min_qty) || 1);
    _mpRender();
  } catch (e) {
    txt('mpBody', errHtml(errRu(e, 'Не удалось открыть услугу'), retryCall('mpOpenItem', Number(sid))));
  }
}

// Позиция корзины со страницы товара: количество, поля поставщика, комментарий.

// Одна оплата на всю корзину: счёт в звёздах, баланс магазина или тест.

// Оплату засчитывает бот (successful_payment) — экран ждёт, пока заказ уйдёт
// из «ждёт оплаты», и показывает его уже выданным.

async function mpOpenOrder(oid) {
  txt('mpBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    MPS.order = (await api('/api/miniapp/mp/order/' + Number(oid))).order;
    _mpRender();
  } catch (e) {
    txt('mpBody', errHtml(errRu(e, 'Не удалось открыть заказ'), retryCall('mpOpenOrder', Number(oid))));
  }
}

// ── Поставщик: склад, выдача, продажи, баланс ───────────────────────────────
async function mpOpenStock(sid) {
  txt('mpBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    MPS.stock = await api('/api/miniapp/mp/service/' + Number(sid) + '/stock');
    _mpRender();
  } catch (e) {
    txt('mpBody', errHtml(errRu(e, 'Склад не открылся'), retryCall('mpOpenStock', Number(sid))));
  }
}

async function mpSetMode(mode) {
  const sid = Number((MPS.stock.service || {}).id);
  try {
    MPS.stock = await api('/api/miniapp/mp/service/' + sid + '/delivery', {
      method: 'POST', body: JSON.stringify({ mode: mode }) });
    toast(mode === 'auto' ? '⚡ Автовыдача включена' : '🕐 Выдача вручную');
    _mpRender();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось переключить')); }
}

// Заказы покупателей у поставщика: страница и её остаток. Раньше строка
// «Показано 20 из 134» стояла БЕЗ кнопки (UI.more звали без fn), то есть
// поставщик видел только первые двадцать заказов и дотянуться до остальных не
// мог ничем: ни среза, ни поиска на этом экране нет.
MPS.prov = { pid: 0, orders: [], total: null };

async function mpProviderOrdersMore(pid) {
  const want = Number(pid) || MPS.prov.pid;
  try {
    const o = await api('/api/miniapp/mp/orders?role=provider&provider_id=' + Number(want)
      + '&limit=20&offset=' + MPS.prov.orders.length);
    const add = listOf(o, 'items');
    const known = new Set(MPS.prov.orders.map(x => String(x.id)));
    MPS.prov.orders = MPS.prov.orders.concat(add.filter(x => !known.has(String(x.id))));
    if (o.page && o.page.total != null) MPS.prov.total = o.page.total;
    if (!add.length) MPS.prov.total = MPS.prov.orders.length;
    _mpRenderProviderOrders();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось догрузить заказы')); }
}

function _mpRenderProviderOrders() {
  const box = document.getElementById('mpProvOrders');
  if (!box) return;
  const orders = MPS.prov.orders;
  box.innerHTML = orders.length
    ? '<div class="lst">' + orders.map(x => _mpV()._mpOrderRow(x)).join('') + '</div>'
      + '<div style="margin:6px 16px">' + UI.more({ shown: orders.length,
        total: MPS.prov.total, fn: 'mpProviderOrdersMore(' + Number(MPS.prov.pid) + ')',
        allLabel: 'Показаны все заказы' }) + '</div>'
    : '<div style="font-size:var(--fs-md);color:var(--hint);padding:0 16px">Заказов пока нет.</div>';
}

async function mpShopLoad(pid) {
  const box = document.getElementById('mpShop');
  if (!box) return;
  let d, o;
  try {
    d = await api('/api/miniapp/mp/provider/' + Number(pid) + '/shop');
    o = await api('/api/miniapp/mp/orders?role=provider&provider_id=' + Number(pid) + '&limit=20');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Продажи не загрузились'), retryCall('mpShopLoad', Number(pid)));
    return;
  }
  const b = d.balance || {}, orders = listOf(o, 'items'), pays = listOf(d, 'payouts');
  let h = '<div class="sec">💰 Продажи</div>' + UI.stats([
    { ico: '🔒', label: 'Ждут выдачи и окна спора', value: mpPrice(b.held_cents, 'USD', '') },
    { ico: '💵', label: 'Можно вывести', value: mpPrice(b.available_cents, 'USD', '') },
    { ico: '✅', label: 'Выплачено', value: mpPrice(b.paid_out_cents, 'USD', ''), sub: num(b.sales || 0) + ' продаж' }]);
  const st = d.stats || {}, days = listOf(st, 'days');
  if (days.length) {
    const max = Math.max(1, ...days.map(x => Number(x.cents) || 0));
    h += `<div class="card" style="margin:10px 16px;padding:12px">
      <div style="font-size:var(--fs-sm);color:var(--hint)">За 30 дней: ${esc(mpPrice(st.cents_30d, 'USD', ''))} · ${num(st.orders_30d)} заказов</div>
      <div style="display:flex;align-items:flex-end;gap:3px;height:56px;margin-top:8px" role="img" aria-label="Выручка по дням">`
      + days.map(x => `<div title="${esc(dt(x.day,'d') + ': ' + mpPrice(x.cents, 'USD', ''))}"
          style="flex:1;min-width:3px;background:var(--accent);border-radius:3px 3px 0 0;height:${Math.max(4, Math.round(56 * (Number(x.cents) || 0) / max))}px"></div>`).join('')
      + `</div>` + listOf(st, 'top').map(t => `<div style="font-size:var(--fs-sm);margin-top:6px">${esc(String(t.title || ''))} — ${num(t.orders)} · ${esc(mpPrice(t.cents, 'USD', ''))}</div>`).join('')
      + `</div>`;
  }
  if (b.pending_payout_cents) {
    h += `<div style="margin:8px 16px;font-size:var(--fs-md)">⏳ Заявка на ${esc(mpPrice(b.pending_payout_cents, 'USD', ''))} ждёт обработки.</div>`;
  } else if (b.payouts_enabled && b.available_cents > 0) {
    h += `<details class="card" style="margin:12px 16px;padding:12px"><summary style="font-weight:600;cursor:pointer">💸 Вывести деньги</summary>
      <div style="margin-top:10px;display:flex;flex-direction:column;gap:8px">
        <input id="mpPayAmount" class="inp" inputmode="decimal" placeholder="Сумма в долларах">
        <select id="mpPayMethod" class="inp"><option value="usdt_trc20">USDT (TRC-20)</option><option value="ton">TON</option></select>
        <input id="mpPayWallet" class="inp" placeholder="Адрес кошелька" maxlength="100">
        <button class="btn btn-p" onclick="_mpV().mpPayout(${Number(pid)})">Отправить заявку</button>
      </div></details>`;
  } else if (!b.payouts_enabled) {
    h += '<div style="margin:8px 16px;font-size:var(--fs-sm);color:var(--hint)">Вывод денег откроется, когда площадка включит выплаты.</div>';
  }
  if (pays.length) {
    h += '<div style="margin:4px 16px;font-size:var(--fs-sm);color:var(--hint)">' + pays.map(x =>
      esc(mpPrice(x.amount_cents, 'USD', '') + ' — ' + ({ pending: 'ждёт', paid: 'выплачено', rejected: 'отклонено' }[x.status] || x.status)
        + (x.admin_note ? ' (' + x.admin_note + ')' : ''))).join('<br>') + '</div>';
  }
  MPS.prov = { pid: Number(pid), orders: orders,
               total: (o.page && o.page.total != null) ? o.page.total : null };
  h += '<div class="sec">🧾 Заказы покупателей</div><div id="mpProvOrders"></div>';
  box.innerHTML = h;
  _mpRenderProviderOrders();
}

// ── Площадка: рубильники, комиссия, споры, выплаты ──────────────────────────

// ── Приложение магазина: главная, корзина, избранное, магазин поставщика ─────

// Значки на вкладках (ждёт подтверждения, новые сообщения, заказы к выдаче).

async function mpOpenShop(pid) {
  txt('mpBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    MPS.pub = await api('/api/miniapp/mp/shop/' + Number(pid));
    MPS.item = null; MPS.order = null;
    _mpRender();
  } catch (e) {
    txt('mpBody', errHtml(errRu(e, 'Магазин не открылся'), retryCall('mpOpenShop', Number(pid))));
  }
}

// Ссылка на товар для других: бот отвечает карточкой с кнопкой «Открыть».

// Ссылки из бота (#obj:mp.s12 — товар, .o5 — заказ, .p3 — магазин).
async function mpOpenLink(ref) {
  const k = String(ref || '').charAt(0), n = Number(String(ref || '').slice(1));
  push('s-mpmarket');
  MP_TAB = k === 'o' ? 'orders' : 'home';
  if (!(n > 0)) return loadMpMarket();
  if (k === 's') return mpOpenItem(n);
  if (k === 'o') return mpOpenOrder(n);
  if (k === 'p') return mpOpenShop(n);
  return loadMpMarket();
}

// Магазин целиком в одной фабрике: в первое открытие мини-аппа попадает одно имя
// вместо сорока пяти (бюджет — tests/test_miniapp_lazy.py). Внутри имена видны
// напрямую, снаружи и из onclick — через _mpV().имя(...).
function _mpV() {
  function _mpCard(s) {
    const rate = Number(s.rating) > 0
      ? '⭐ ' + Number(s.rating).toFixed(1) + ' (' + num(s.reviews_count || 0) + ')' : '🆕 новинка';
    const sold = Number(s.sold_count) > 0 ? ' · продано ' + num(s.sold_count) : '';
    return `<div class="card" role="button" tabindex="0" onclick="mpOpenItem(${Number(s.id)})"
        style="padding:12px;display:flex;flex-direction:column;gap:6px;cursor:pointer">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <span style="font-size:28px;line-height:1">${esc(s.cover || mpCatIco(s.category))}</span>
        <span style="font-size:var(--fs-sm);color:var(--hint)">${esc(mpCatRu(s.category))}</span></div>
      <div style="font-weight:600;line-height:1.3">${esc(String(s.title || 'Без названия'))}</div>
      <div style="font-size:var(--fs-lg);font-weight:700">${esc(mpPrice(s.price_cents, s.currency, s.unit))}</div>
      <div style="font-size:var(--fs-sm)">${esc(s.delivery_mode === 'auto' ? '⚡ Выдача сразу' : '🕐 Вручную')}</div>
      <div style="font-size:var(--fs-sm);color:var(--hint)">${esc(rate + sold)}</div>
    </div>`;
  }

  function _mpItemPage() {
    const s = MPS.item.service || {}, b = MPS.item.buy || {}, revs = listOf(MPS.item, 'reviews');
    const qty = Number(MPS.item.qty) || 1, hi = _mpMaxQty(s);
    const total = (Number(b.unit_total_cents) || 0) * qty, stars = (Number(b.unit_stars) || 0) * qty;
    const prov = [Number(s.provider_rating) > 0 ? '⭐ ' + Number(s.provider_rating).toFixed(1) : '🆕',
      Number(s.provider_orders) > 0 ? num(s.provider_orders) + ' заказов, ' + Math.round(Number(s.provider_success_rate) || 0) + '% успешно' : 'новый поставщик']
      .join(' · ');
    const fields = listOf(s, 'fields');
    let buy;
    if (b.own) buy = '<div style="font-size:var(--fs-sm);color:var(--hint)">Это ваша услуга — так её видят покупатели.</div>';
    else if (hi < 1) buy = '<div style="font-size:var(--fs-md);color:var(--orange)">Сейчас нет в наличии. Добавьте в избранное — так будет проще вернуться.</div>';
    else {
      // Основная оплата — перевод USDT (TRC-20); звёзды — только если площадка их включила.
      const how = b.usdt_on ? 'usdt' : (b.stars_on && stars > 0 ? 'stars' : (Number(b.credit_cents) >= total ? 'credit' : ''));
      const ready = b.sales_on && !!how;
      buy = `<div style="display:flex;gap:8px">
          <button class="btn btn-s" style="flex:1" onclick="_mpV().mpAddToCart()">🛒 В корзину</button>
          <button class="btn btn-p" style="flex:1" ${ready ? '' : 'disabled'} onclick="_mpV().mpBuyNow('${how}')">${ready ? 'Купить сейчас' : 'Скоро в продаже'}</button>
        </div>`
        + (ready && how === 'usdt' ? `<div style="font-size:var(--fs-sm);color:var(--hint);text-align:right">${esc(mpPrice(total, 'USD', ''))} в USDT, сеть TRC-20</div>` : '')
        + (ready && how === 'stars' ? `<div style="font-size:var(--fs-sm);color:var(--hint);text-align:right">${esc(mpStars(stars))} звёздами Telegram</div>` : '')
        + (b.test_allowed ? `<button class="btn btn-s" style="width:100%" onclick="_mpV().mpBuyNow('test')">🧪 Тестовая покупка (без денег)</button>` : '');
    }
    const form = fields.map((f, i) => `<input id="mpF${i}" class="inp" maxlength="500" placeholder="${esc(f.name + (f.required ? ' *' : ' (необязательно)'))}">`).join('')
      + (s.delivery_mode === 'auto' ? '' : `<textarea id="mpBuyNote" class="inp" rows="2" maxlength="1000" placeholder="Комментарий поставщику (необязательно)"></textarea>`);
    return `<div class="card" style="margin:12px 16px;padding:14px;display:flex;flex-direction:column;gap:10px">
      <div style="display:flex;align-items:flex-start;gap:10px">
        <div style="font-size:40px;line-height:1">${esc(s.cover || mpCatIco(s.category))}</div>
        <div style="flex:1">
          <div style="font-size:var(--fs-sm);color:var(--hint)">${esc(mpCatRu(s.category))}${Number(s.sold_count) > 0 ? ' · продано ' + num(s.sold_count) : ''}</div>
          <div style="font-weight:700;font-size:var(--fs-lg)">${esc(String(s.title || ''))}</div>
        </div>
        <span class="icon-tap" role="button" tabindex="0" aria-label="Избранное" style="font-size:24px" onclick="_mpV().mpFav(${Number(s.id)})">${MPS.item.favorite ? '❤️' : '🤍'}</span>
      </div>
      <div class="li" role="button" tabindex="0" style="padding:8px 10px;border-radius:12px" onclick="mpOpenShop(${Number(s.provider_id)})">
        <div class="ava">${esc(String(s.provider_name || '?')[0].toUpperCase())}</div>
        <div class="li-body"><div class="li-name">${esc(String(s.provider_name || ''))}</div><div class="li-sub">${esc(prov)}</div></div>
        <span class="chev">›</span></div>
      <div style="font-size:var(--fs-md)">${esc(mpDeliveryRu(s))}</div>
      ${s.description ? `<div style="font-size:var(--fs-md);line-height:1.5;white-space:pre-wrap">${esc(String(s.description))}</div>` : ''}
      <div style="display:flex;align-items:center;gap:10px">
        <button class="btn btn-s" style="padding:6px 14px" onclick="_mpV().mpQty(-1)" aria-label="Меньше">−</button>
        <div style="min-width:36px;text-align:center;font-weight:600">${num(qty)}</div>
        <button class="btn btn-s" style="padding:6px 14px" onclick="_mpV().mpQty(1)" aria-label="Больше">+</button>
        <div style="flex:1;text-align:right;font-weight:700;font-size:var(--fs-lg)">${esc(mpPrice(total, 'USD', ''))}</div>
      </div>
      ${form}${buy}
      <div style="font-size:var(--fs-sm);color:var(--hint)">🛡 Деньги держит площадка, пока вы не получите заказ. Если что-то не так — откройте спор в заказе.</div>
      <button class="btn btn-s" onclick="_mpV().mpShare(${Number(s.id)})">📤 Поделиться</button>
    </div>
    <div class="sec">Отзывы${Number(s.reviews_count) > 0 ? ' — ' + num(s.reviews_count) + ', ⭐ ' + Number(s.rating).toFixed(1) : ''}</div>`
    + _mpReviews(revs)
    + `<div style="margin:12px 16px"><button class="btn btn-s" style="width:100%" onclick="mpTab('catalog')">◀️ В каталог</button></div>`;
  }

  function _mpReviews(revs) {
    return revs.length ? '<div class="lst">' + revs.map(r => `<div class="li" style="display:block;padding:10px 14px">
        <div>${'⭐'.repeat(Math.max(1, Math.min(5, Number(r.rating) || 1)))}${r.title ? ' <span style="font-size:var(--fs-sm);color:var(--hint)">' + esc(String(r.title)) + '</span>' : ''}</div>
        ${r.body ? `<div style="font-size:var(--fs-md);margin-top:4px">${esc(String(r.body))}</div>` : ''}
        <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">${r.created_at ? ago(r.created_at) : ''}</div>
      </div>`).join('') + '</div>'
      : '<div style="font-size:var(--fs-md);color:var(--hint);padding:0 16px">Отзывов пока нет.</div>';
  }

  function _mpOrderRow(o) {
    return `<div class="li" role="button" tabindex="0" onclick="mpOpenOrder(${Number(o.id)})">
      <div class="ava">${esc(mpOrderIco(o.status))}</div>
      <div class="li-body"><div class="li-name">${esc(String(o.title || ''))} × ${num(o.qty)}</div>
      <div class="li-sub">${esc(['№' + o.id, o.status_ru, mpPrice(o.total_cents, 'USD', ''),
        o.created_at ? ago(o.created_at) : ''].filter(Boolean).join(' · '))}</div></div>
      <span class="chev">›</span></div>`;
  }

  // Чипы состояний: один плоский список прятал «спор» и «ждёт оплаты» за
  // прокруткой, хотя срез ручка умеет давно. Пустой срез не показываем, кроме
  // включённого — иначе снять его будет нечем.
  function _mpOrderChips() {
    const c = MPS.ocounts;
    if (!c) return '';
    const names = MPS.ostatusRu || {};
    const keys = Object.keys(c).filter(k => Number(c[k]) > 0 || MPS.ostatus === k);
    if (!keys.length) return '';
    const all = Object.keys(c).reduce((n, k) => n + Number(c[k] || 0), 0);
    const chip = (k, lbl, n) => '<span class="lf-chip' + (MPS.ostatus === k ? ' on' : '')
      + '" role="button" tabindex="0" aria-pressed="' + (MPS.ostatus === k)
      + '" onclick="_mpV().mpOrderFilter(\'' + escJs(k) + '\')">' + esc(lbl) + ' ' + num(n) + '</span>';
    return '<div class="lf-chips" role="group" aria-label="Состояние заказа" style="margin:0 16px 8px">'
      + chip('', 'Все', all)
      + keys.sort().map(k => chip(k, names[k] || k, c[k])).join('') + '</div>';
  }

  function mpOrderFilter(st) {
    if (MPS.ostatus === st) return;
    MPS.ostatus = st;
    MPS.orders = [];
    loadMpMarket();
  }

  function _mpOrders() {
    const chips = _mpOrderChips();
    if (!MPS.orders.length) {
      return chips + (MPS.ostatus
        ? empty('🔍', 'В этом состоянии заказов нет',
                'Снимите срез, чтобы увидеть остальные покупки.',
                {label: 'Показать все', fn: '_mpV().mpOrderFilter(\'\')'})
        : empty('🧾', 'Покупок пока нет', 'Выберите услугу в каталоге — купленное появится здесь вместе с выданными данными.'));
    }
    return chips + '<div class="lst">' + MPS.orders.map(x => _mpOrderRow(x)).join('') + '</div>'
      + '<div style="margin:10px 16px">' + UI.more({ shown: MPS.orders.length,
        total: MPS.opage && MPS.opage.total != null ? MPS.opage.total : null,
        fn: 'mpMore()', allLabel: 'Показаны все покупки' }) + '</div>';
  }

  function _mpOrderPage() {
    const o = MPS.order || {}, items = listOf(o, 'items'), msgs = listOf(o, 'messages');
    const who = { buyer: 'Вы', provider: 'Поставщик', admin: 'Площадка', system: 'ℹ️' };
    const roleRu = { buyer: 'Покупатель', provider: 'Поставщик', admin: 'Площадка', system: '' };
    let h = `<div class="card" style="margin:12px 16px;padding:14px;display:flex;flex-direction:column;gap:6px">
      <div style="font-weight:700">${esc(mpOrderIco(o.status))} Заказ №${num(o.id)} — ${esc(o.status_ru || '')}</div>
      <div>${esc(String(o.title || ''))} × ${num(o.qty)} · ${esc(mpPrice(o.role === 'provider' ? o.provider_cents : o.total_cents, 'USD', ''))}</div>
      <div style="font-size:var(--fs-sm);color:var(--hint)">${esc([o.provider_name, o.pay_method === 'test' ? '🧪 тестовая покупка' : (o.pay_method === 'usdt' ? 'USDT' : (o.pay_amount ? mpStars(o.pay_amount) : '')),
        o.created_at ? ago(o.created_at) : ''].filter(Boolean).join(' · '))}</div>
      ${o.status === 'delivered' && o.release_at ? `<div style="font-size:var(--fs-sm);color:var(--hint)">Если что-то не так, откройте спор до ${esc(dt(o.release_at))}. Потом заказ закроется сам.</div>` : ''}
      ${o.dispute_reason ? `<div style="font-size:var(--fs-sm);color:var(--orange)">Спор: ${esc(String(o.dispute_reason))}</div>` : ''}
      ${o.overdue ? `<div style="font-size:var(--fs-sm);color:var(--orange)">⏰ Срок выдачи (${num(o.sla_hours)} ч) прошёл.${o.role === 'buyer' ? ' Можно написать поставщику или открыть спор.' : ' Покупатель может открыть спор.'}</div>` : ''}
      ${Object.keys(o.params || {}).map(k => `<div style="font-size:var(--fs-md)"><span style="color:var(--hint)">${esc(k)}:</span> ${esc(String(o.params[k]))}</div>`).join('')}
    </div>` + _mpUsdtBlock(o);
    if (items.length || o.delivery) {
      h += '<div class="sec">Выдано</div><div class="lst">'
        + items.map((x, i) => `<div class="li"><div class="li-body"><code style="word-break:break-all">${esc(String(x))}</code></div>
            <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="_mpV().mpCopyItem(${i})">Копировать</button></div>`).join('')
        + (o.delivery ? `<div class="li"><div class="li-body" style="white-space:pre-wrap;word-break:break-word">${esc(String(o.delivery))}</div>
            <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="_mpV().mpCopyItem(-1)">Копировать</button></div>` : '')
        + '</div>';
    }
    const acts = listOf(o, 'actions');
    if (acts.length) {
      h += '<div style="display:flex;flex-wrap:wrap;gap:8px;margin:10px 16px">' + acts.map(a =>
        `<button class="btn ${a === 'confirm' || a === 'deliver' ? 'btn-p' : 'btn-s'}" onclick="_mpV().mpAct('${escJs(a)}')">${esc(mpActRu(a))}</button>`).join('') + '</div>';
    }
    if (o.status === 'completed' && o.role === 'buyer' && !o.review) {
      h += '<div class="sec">Оцените заказ</div><div style="display:flex;gap:6px;margin:0 16px 10px">'
        + [1, 2, 3, 4, 5].map(n => `<button class="btn btn-s" style="flex:1" onclick="_mpV().mpReview(${n})">${n}⭐</button>`).join('') + '</div>';
    } else if (o.review) {
      h += `<div style="margin:0 16px 10px;font-size:var(--fs-md)">Отзыв: ${'⭐'.repeat(Number(o.review.rating) || 0)} ${esc(String(o.review.body || ''))}</div>`;
    }
    h += '<div class="sec">Переписка</div><div class="lst">' + (msgs.length ? msgs.map(m =>
      `<div class="li" style="display:block;padding:9px 14px"><div style="font-size:var(--fs-sm);color:var(--hint)">${esc(m.role === o.role ? who.buyer : (roleRu[m.role] || who[m.role] || ''))}${m.created_at ? ' · ' + ago(m.created_at) : ''}</div>
        <div style="font-size:var(--fs-md);white-space:pre-wrap;word-break:break-word">${esc(String(m.body || ''))}</div></div>`).join('')
      : '<div class="li"><div class="li-body" style="color:var(--hint)">Сообщений пока нет.</div></div>') + '</div>';
    if (!['awaiting_payment', 'cancelled', 'expired'].includes(o.status)) {
      h += `<div style="display:flex;gap:8px;margin:10px 16px">
        <input id="mpMsg" class="inp" style="flex:1" maxlength="2000" placeholder="Написать ${o.role === 'provider' ? 'покупателю' : 'поставщику'}">
        <button class="btn btn-p" onclick="_mpV().mpSendMsg()">➤</button></div>`;
    }
    h += `<div style="margin:12px 16px"><button class="btn btn-s" style="width:100%" onclick="mpTab('${o.role === 'provider' ? 'mine' : 'orders'}')">◀️ К заказам</button></div>`;
    return h;
  }

  function _mpStockPage() {
    const s = MPS.stock.service || {}, c = MPS.stock.counts || {};
    const auto = s.delivery_mode === 'auto';
    const fields = (Array.isArray(s.params_schema) ? s.params_schema : []).map(f => (f && f.name) || '').filter(Boolean);
    const cats = Object.keys(MP_CAT_RU);
    return `<details class="card" style="margin:12px 16px;padding:12px" open>
      <summary style="font-weight:700;cursor:pointer">✏️ Карточка услуги</summary>
      <div style="margin-top:10px;display:flex;flex-direction:column;gap:8px">
        <div style="display:flex;gap:8px">
          <input id="mpEdCover" class="inp" style="flex:0 0 64px;text-align:center" maxlength="8" placeholder="🧩" value="${esc(s.cover || '')}" aria-label="Значок">
          <input id="mpEdTitle" class="inp" style="flex:1" maxlength="120" value="${esc(s.title || '')}" placeholder="Название">
        </div>
        <select id="mpEdCat" class="inp">${cats.map(c => `<option value="${esc(c)}"${c === s.category ? ' selected' : ''}>${esc(mpCatRu(c))}</option>`).join('')}</select>
        <div style="display:flex;gap:8px">
          <input id="mpEdPrice" class="inp" inputmode="decimal" style="flex:1" value="${esc(mpPrice(s.price_cents, 'USD', '').replace(/[^\d,]/g, '').replace(',', '.'))}" placeholder="Цена, $">
          <input id="mpEdUnit" class="inp" style="flex:1" maxlength="30" value="${esc(s.unit || '')}" placeholder="за что: шт">
        </div>
        <div style="display:flex;gap:8px">
          <input id="mpEdMin" class="inp" type="number" min="1" style="flex:1" value="${num(s.min_qty || 1)}" aria-label="Минимум">
          <input id="mpEdMax" class="inp" type="number" min="1" style="flex:1" value="${Number(s.max_qty || 1)}" aria-label="Максимум">
          <input id="mpEdSla" class="inp" type="number" min="1" style="flex:1" value="${num(s.sla_hours || 24)}" aria-label="Срок, часов">
        </div>
        <div style="font-size:var(--fs-sm);color:var(--hint)">Минимум и максимум в заказе, срок выдачи в часах.</div>
        <textarea id="mpEdDesc" class="inp" rows="4" maxlength="2000" placeholder="Что получит покупатель">${esc(s.description || '')}</textarea>
        <textarea id="mpEdFields" class="inp" rows="2" maxlength="600" placeholder="Что спросить у покупателя: по полю на строку, например «Ссылка на канал»">${esc(fields.join('\n'))}</textarea>
        <button class="btn btn-p" onclick="_mpV().mpSaveService()">Сохранить</button>
      </div></details>
    <div class="card" style="margin:12px 16px;padding:14px;display:flex;flex-direction:column;gap:10px">
      <div style="font-weight:700">Как выдаётся</div>
      ${UI.segmented([{ value: 'auto', label: '⚡ Автовыдача' }, { value: 'manual', label: '🕐 Вручную' }],
                     auto ? 'auto' : 'manual', 'mpSetMode')}
      <div style="font-size:var(--fs-sm);color:var(--hint)">${auto
        ? 'Покупатель получит позиции со склада сразу после оплаты. Одна позиция уходит одному покупателю.'
        : 'Заказ придёт вам, а выдадите вы его сами из заказа: данные, ссылку или файл.'}</div>
    </div>` + (auto ? UI.stats([
        { ico: '📦', label: 'В наличии', value: num(c.free || 0) },
        { ico: '⏳', label: 'Ждут оплаты', value: num(c.reserved || 0) },
        { ico: '✅', label: 'Продано', value: num(c.sold || 0) }]) + `
    <div class="card" style="margin:12px 16px;padding:14px;display:flex;flex-direction:column;gap:8px">
      <div style="font-weight:600">Пополнить склад</div>
      <textarea id="mpStockText" class="inp" rows="6" placeholder="По одной позиции на строку: ключ, логин:пароль, ссылка"></textarea>
      <button class="btn btn-p" onclick="_mpV().mpStockAdd()">Загрузить</button>
      ${c.free ? `<button class="btn btn-s" onclick="_mpV().mpStockClear()">Снять со склада все ${num(c.free)}</button>` : ''}
      <div style="font-size:var(--fs-sm);color:var(--hint)">Склад хранится зашифрованным. Повторы пропускаются.</div>
    </div>` : '')
    + `<div style="margin:12px 16px"><button class="btn btn-s" style="width:100%" onclick="mpOpenProvider(${Number(s.provider_id)})">◀️ К поставщику</button></div>`;
  }

  function _mpAdminShop() {
    const a = MPS.adm || {}, st = a.settings || {}, list = listOf(a, 'list'), pays = listOf(a, 'payouts');
    let h = '<div class="sec">🛒 Магазин</div><div class="lst">' + listOf(a, 'switches').map(sw =>
      `<div class="li"><div class="li-body"><div class="li-name">${esc(sw.title)}</div>
        <div class="li-sub">${esc(sw.hint)}</div></div>
        <button class="btn ${sw.on ? 'btn-s' : 'btn-p'}" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="_mpV().mpAdmSwitch('${escJs(sw.key)}',${sw.on ? 'false' : 'true'})">${sw.on ? 'Выключить' : 'Включить'}</button></div>`).join('') + '</div>';
    if (!a.stars_per_usd) {
      h += '<div style="margin:6px 16px;font-size:var(--fs-sm);color:var(--orange)">Курс звезды не задан: без него покупку оплатить нельзя. Он задаётся в боте, в «Настройке оплаты».</div>';
    }
    h += `<div class="card" style="margin:10px 16px;padding:12px;display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap">
      <label style="flex:1;font-size:var(--fs-sm)">Комиссия, %<input id="mpAdmFee" class="inp" inputmode="decimal" value="${esc(String(st.commission_pct || 0))}"></label>
      <label style="flex:1;font-size:var(--fs-sm)">Окно спора, ч<input id="mpAdmHold" class="inp" type="number" min="0" value="${num(st.hold_hours || 0)}"></label>
      <button class="btn btn-s" onclick="_mpV().mpAdmSave()">Сохранить</button></div>`;
    h += '<div class="sec">⚖️ Споры' + (a.disputes ? ' — ' + num(a.disputes) : '') + '</div>'
      + (list.length ? '<div class="lst">' + list.map(x => _mpOrderRow(x)).join('') + '</div>'
        + '<div style="margin:6px 16px">' + UI.more({ shown: list.length,
            total: (a.total != null) ? a.total : a.disputes, fn: 'mpAdmDisputesMore',
            allLabel: 'Показаны все споры' }) + '</div>'
        : '<div style="font-size:var(--fs-md);color:var(--hint);padding:0 16px">Споров нет.</div>');
    h += '<div class="sec">💸 Заявки на выплату</div>' + (pays.length ? '<div class="lst">' + pays.map(x =>
      `<div class="li" style="display:block;padding:10px 14px"><div class="li-name">${esc(x.provider_name || '')} — ${esc(mpPrice(x.amount_cents, 'USD', ''))}</div>
        <div class="li-sub" style="word-break:break-all">${esc((x.method === 'ton' ? 'TON' : 'USDT TRC-20') + ': ' + (x.wallet || ''))}</div>
        <div style="display:flex;gap:8px;margin-top:8px">
          <button class="btn btn-p" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="_mpV().mpAdmPayout(${Number(x.id)},'paid')">Я перевёл</button>
          <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="_mpV().mpAdmPayout(${Number(x.id)},'rejected')">Отклонить</button></div></div>`).join('') + '</div>'
      : '<div style="font-size:var(--fs-md);color:var(--hint);padding:0 16px">Заявок нет.</div>');
    return h;
  }

  function _mpRow(title, items) {
    if (!items.length) return '';
    return `<div class="sec">${esc(title)}</div><div style="display:flex;gap:10px;overflow-x:auto;padding:0 16px 6px;scroll-snap-type:x mandatory">`
      + items.map(x => `<div style="flex:0 0 46%;scroll-snap-align:start">${_mpCard(x)}</div>`).join('') + '</div>';
  }

  function _mpHome() {
    const h = MPS.home || {}, me = MPS.me || {}, b = me.buyer || {}, sl = me.seller || {};
    const cats = h.categories || {};
    let out = `<div style="margin:0 16px 10px">
        <input class="inp" type="search" placeholder="🔍 Найти услугу" onchange="mpSearch(this.value)" aria-label="Поиск по магазину">
      </div>`;
    const notes = [];
    if (b.to_confirm) notes.push(['📦', num(b.to_confirm) + ' заказ(ов) выдано — проверьте и подтвердите', "mpTab('orders')"]);
    if (b.unread) notes.push(['💬', 'Новые сообщения от поставщиков: ' + num(b.unread), "mpTab('orders')"]);
    if (sl.to_deliver) notes.push(['🛒', 'Покупатели ждут выдачи: ' + num(sl.to_deliver), "mpTab('mine')"]);
    if (sl.disputed) notes.push(['⚖️', 'Споры по вашим заказам: ' + num(sl.disputed), "mpTab('mine')"]);
    if (me.credit_cents) notes.push(['💰', 'На балансе магазина ' + mpPrice(me.credit_cents, 'USD', '') + ' — им можно оплатить покупку', "mpTab('cart')"]);
    if (notes.length) {
      out += '<div class="lst">' + notes.map(([i, t, fn]) => `<div class="li" role="button" tabindex="0" onclick="${fn}">
        <div class="ava">${i}</div><div class="li-body"><div class="li-name">${esc(t)}</div></div><span class="chev">›</span></div>`).join('') + '</div>';
    }
    const keys = Object.keys(MP_CAT_RU).filter(k => cats[k]);
    if (keys.length) {
      out += '<div class="sec">Категории</div><div style="display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:0 16px">'
        + keys.map(k => `<div class="card" role="button" tabindex="0" style="padding:10px 4px;text-align:center;cursor:pointer" onclick="_mpV().mpOpenCat('${escJs(k)}')">
            <div style="font-size:24px">${mpCatIco(k)}</div><div style="font-size:var(--fs-sm)">${esc(mpCatRu(k))}</div>
            <div style="font-size:var(--fs-xs,11px);color:var(--hint)">${num(cats[k])}</div></div>`).join('') + '</div>';
    }
    out += _mpRow('🔥 Хиты продаж', listOf(h, 'hits')) + _mpRow('🆕 Новинки', listOf(h, 'fresh'));
    const prov = listOf(h, 'providers');
    if (prov.length) {
      out += '<div class="sec">🏪 Магазины</div><div class="lst">' + prov.map(p => `<div class="li" role="button" tabindex="0" onclick="mpOpenShop(${Number(p.id)})">
        <div class="ava">${esc(String(p.name || '?')[0].toUpperCase())}</div>
        <div class="li-body"><div class="li-name">${esc(String(p.name || ''))}</div>
        <div class="li-sub">${esc([Number(p.rating) > 0 ? '⭐ ' + Number(p.rating).toFixed(1) : '🆕 новый',
          num(p.services) + ' услуг', Number(p.total_orders) > 0 ? num(p.total_orders) + ' заказов' : ''].filter(Boolean).join(' · '))}</div></div>
        <span class="chev">›</span></div>`).join('') + '</div>';
    }
    if (!keys.length && !prov.length) {
      out += empty('🛒', 'Витрина пока пустая', 'Как только проверенные поставщики выставят услуги, они появятся здесь. Продаёте сами — откройте «Продаю».');
    }
    return out;
  }

  function _mpShopPage() {
    const p = MPS.pub.provider || {}, items = listOf(MPS.pub, 'services');
    return `<div class="card" style="margin:12px 16px;padding:14px;display:flex;flex-direction:column;gap:6px">
      <div style="font-weight:700;font-size:var(--fs-lg)">🏪 ${esc(String(p.name || ''))}</div>
      <div style="font-size:var(--fs-md);color:var(--hint)">${esc([mpCatRu(p.category),
        Number(p.rating) > 0 ? '⭐ ' + Number(p.rating).toFixed(1) : '🆕 новый магазин',
        Number(p.total_orders) > 0 ? num(p.total_orders) + ' заказов, ' + Math.round(Number(p.success_rate) || 0) + '% успешно' : '',
        p.created_at ? 'на площадке ' + ago(p.created_at) : ''].filter(Boolean).join(' · '))}</div>
      ${p.description ? `<div style="font-size:var(--fs-md);white-space:pre-wrap">${esc(String(p.description))}</div>` : ''}
    </div>`
    + (items.length ? '<div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:0 16px">' + items.map(x => _mpCard({ ...x, provider_name: p.name })).join('') + '</div>'
      : empty('📦', 'Сейчас нечего купить', 'У магазина нет услуг в наличии.'))
    + '<div class="sec">Отзывы о магазине</div>' + _mpReviews(listOf(MPS.pub, 'reviews'))
    + `<div style="margin:12px 16px"><button class="btn btn-s" style="width:100%" onclick="mpTab('home')">◀️ На главную</button></div>`;
  }

  function _mpFav() {
    if (!MPS.fav.length) return empty('❤️', 'Избранного пока нет', 'Нажмите 🤍 на странице услуги, чтобы вернуться к ней позже.');
    return '<div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:0 16px">' + MPS.fav.map(x => _mpCard(x)).join('') + '</div>';
  }

  function _mpCart() {
    const c = MPS.cart || {}, rows = listOf(c, 'items'), cart = mpCartGet();
    if (!cart.length) return empty('🛒', 'Корзина пуста', 'Добавляйте услуги кнопкой «В корзину» — оплатите всё одним платежом.',
                                   { label: '🏠 На главную', fn: "mpTab('home')" });
    const by = {};
    rows.forEach(r => { by[Number(r.id)] = r; });
    let total = 0, stars = 0, ok = true;
    const lines = cart.map((x, i) => {
      const r = by[Number(x.service_id)];
      if (!r || !r.available) { ok = false; return `<div class="li"><div class="li-body"><div class="li-name">${esc(r ? r.title : 'Услуга №' + x.service_id)}</div>
        <div class="li-sub" style="color:var(--orange)">Сейчас недоступна</div></div><button class="btn btn-s" style="padding:6px 10px" onclick="_mpV().mpCartDel(${i})">✕</button></div>`; }
      const q = Number(x.qty) || 1;
      total += Number(r.unit_total_cents) * q; stars += Number(r.unit_stars) * q;
      return `<div class="li" style="display:block;padding:10px 14px">
        <div style="display:flex;align-items:center;gap:8px">
          <div style="font-size:22px">${esc(r.cover || mpCatIco(r.category))}</div>
          <div class="li-body"><div class="li-name">${esc(String(r.title || ''))}</div>
            <div class="li-sub">${esc([r.provider_name, Object.values(x.params || {}).join(', ')].filter(Boolean).join(' · '))}</div></div>
          <button class="btn btn-s" style="padding:6px 10px" onclick="_mpV().mpCartDel(${i})" aria-label="Убрать">✕</button></div>
        <div style="display:flex;align-items:center;gap:8px;margin-top:6px">
          <button class="btn btn-s" style="padding:4px 12px" onclick="_mpV().mpCartQty(${i},-1)">−</button><b>${num(q)}</b>
          <button class="btn btn-s" style="padding:4px 12px" onclick="_mpV().mpCartQty(${i},1)">+</button>
          <div style="flex:1;text-align:right;font-weight:600">${esc(mpPrice(Number(r.unit_total_cents) * q, 'USD', ''))}</div></div></div>`;
    }).join('');
    const credit = Number(c.credit_cents) || 0;
    let pay = '';
    if (!c.sales_on && !c.test_allowed) pay = '<div style="font-size:var(--fs-md);color:var(--hint)">Покупки скоро откроются — корзина сохранится.</div>';
    else if (!ok) pay = '<div style="font-size:var(--fs-md);color:var(--orange)">Уберите недоступные услуги, чтобы оплатить.</div>';
    else {
      if (c.sales_on && c.usdt_on) pay += `<button class="btn btn-p" style="width:100%" onclick="_mpV().mpCartPay('usdt')">Оплатить ${esc(mpPrice(total, 'USD', ''))} в USDT</button>`;
      if (c.sales_on && c.stars_on && stars > 0) pay += `<button class="btn ${c.usdt_on ? 'btn-s' : 'btn-p'}" style="width:100%;margin-top:8px" onclick="_mpV().mpCartPay('stars')">Оплатить ${esc(mpStars(stars))}</button>`;
      if (c.sales_on && !c.usdt_on && !(c.stars_on && stars > 0) && credit < total) pay += '<div style="font-size:var(--fs-md);color:var(--hint)">Оплата сейчас недоступна: площадка ещё не подключила кошелёк USDT. Корзина сохранится.</div>';
      if (c.sales_on && credit >= total) pay += `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="_mpV().mpCartPay('credit')">💰 Оплатить с баланса магазина</button>`;
      if (c.test_allowed) pay += `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="_mpV().mpCartPay('test')">🧪 Тестовая покупка (без денег)</button>`;
    }
    return '<div class="lst">' + lines + '</div>'
      + `<div class="card" style="margin:12px 16px;padding:14px;display:flex;flex-direction:column;gap:6px">
        <div style="display:flex;justify-content:space-between;font-weight:700;font-size:var(--fs-lg)"><span>Итого</span><span>${esc(mpPrice(total, 'USD', ''))}</span></div>
        ${credit ? `<div style="font-size:var(--fs-sm);color:var(--hint)">На балансе магазина: ${esc(mpPrice(credit, 'USD', ''))}</div>` : ''}
        ${pay}
        <div style="font-size:var(--fs-sm);color:var(--hint)">🛡 Одна оплата на всю корзину. Деньги держит площадка, пока вы не получите заказы.</div></div>`;
  }

  function mpDeliveryRu(s) {
    if (s.delivery_mode === 'auto') {
      return '⚡ Сразу после оплаты · в наличии ' + num(Math.max(0, Number(s.stock) || 0));
    }
    return '🕐 Вручную' + (s.sla_hours ? ', до ' + num(s.sla_hours) + ' ч' : '');
  }

  function mpCatIco(c) {
    return ({ proxy: '🌐', accounts: '👤', smm: '📈', hosting: '🖥', content: '📣', design: '🎨',
      verification: '✅', sms: '💬', payments: '💳', analytics: '📊', other: '🧩' })[c] || '🧩';
  }

  function mpOrderIco(st) {
    return ({
      awaiting_payment: '⏳', paid: '💳', in_work: '🛠', delivered: '📦', completed: '✅',
      disputed: '⚖️', refunded: '↩️', cancelled: '✖️', expired: '⌛',
    })[st] || '•';
  }

  function mpActRu(a) {
    return ({
      start: '🛠 Взять в работу', deliver: '📦 Выдать', confirm: '✅ Всё получил',
      dispute: '⚖️ Открыть спор', cancel: '✖️ Отменить', refund: '↩️ Вернуть деньги',
      release: '✅ Отдать поставщику',
    })[a] || a;
  }

  function mpStars(n) { return num(Number(n) || 0) + ' ⭐'; }

  function _mpMaxQty(s) {
    const cap = Number(s.max_qty) || 1;
    return (s.delivery_mode === 'auto' || Number(s.stock) >= 0)
      ? Math.max(0, Math.min(cap, Number(s.stock) || 0)) : cap;
  }

  function _mpItemLine() {
    const s = (MPS.item || {}).service || {};
    const params = {};
    for (const [i, f] of listOf(s, 'fields').entries()) {
      const v = String((document.getElementById('mpF' + i) || {}).value || '').trim();
      if (f.required && !v) { toast('⚠️ Заполните «' + f.name + '»'); return null; }
      if (v) params[f.name] = v;
    }
    const noteEl = document.getElementById('mpBuyNote');
    return { service_id: Number(s.id), qty: Number(MPS.item.qty) || 1, params: params,
             note: noteEl ? String(noteEl.value || '').trim() : '' };
  }

  function mpQty(delta) {
    const s = (MPS.item || {}).service || {};
    const lo = Number(s.min_qty) || 1, hi = _mpMaxQty(s);
    MPS.item.qty = Math.min(hi, Math.max(lo, (Number(MPS.item.qty) || lo) + delta));
    _mpRender();
  }

  function mpCartGet() {
    try {
      const v = JSON.parse(localStorage.getItem('mp_cart') || '[]');
      return Array.isArray(v) ? v.filter(x => x && Number(x.service_id) > 0).slice(0, 20) : [];
    } catch (_) { return []; }
  }

  function mpCartSet(items) {
    try { localStorage.setItem('mp_cart', JSON.stringify(items.slice(0, 20))); } catch (_) { /* приватный режим */ }
  }

  function mpAddToCart() {
    const line = _mpItemLine();
    if (!line) return;
    const cart = mpCartGet().filter(x => Number(x.service_id) !== line.service_id);
    if (cart.length >= 20) { toast('⚠️ В корзине уже 20 позиций'); return; }
    cart.push(line);
    mpCartSet(cart);
    toast('🛒 В корзине: ' + num(cart.length));
    _mpRender();
  }

  async function mpBuyNow(method) {
    const line = _mpItemLine();
    if (line) await mpCheckout([line], method || 'usdt', false);
  }

  async function mpCheckout(items, method, fromCart) {
    let r;
    try {
      r = await api('/api/miniapp/mp/checkout', { method: 'POST',
        body: JSON.stringify({ items: items, method: method }) });
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось оформить заказ')); return; }
    const ids = listOf(r, 'orders').map(o => Number(o.id));
    const done = () => {
      if (fromCart) mpCartSet([]);
      if (ids.length === 1) mpWaitPaid(ids[0], 0);
      else { MPS.item = null; mpTab('orders'); }
    };
    if (r.usdt) {
      // Перевод USDT: сумма и кошелёк — на странице заказа, оплата засчитается сама.
      if (fromCart) mpCartSet([]);
      toast('💸 Переведите ' + r.usdt.amount + ' USDT — данные в заказе');
      if (ids.length) mpWaitPaid(ids[0], 0, true);
      return;
    }
    if (!r.invoice_url) { toast('✅ Заказ оформлен'); done(); return; }
    const wa = window.Telegram && Telegram.WebApp;
    if (!wa || typeof wa.openInvoice !== 'function') {
      toast('⚠️ Обновите Telegram: оплата звёздами здесь не поддерживается'); return;
    }
    wa.openInvoice(r.invoice_url, status => {
      if (status === 'paid') { toast('✅ Оплачено'); done(); }
      else if (status === 'failed') toast('⚠️ Оплата не прошла');
    });
  }

  async function mpWaitPaid(oid, n, usdt) {
    try {
      const d = await api('/api/miniapp/mp/order/' + Number(oid));
      if (usdt || (d.order || {}).status !== 'awaiting_payment' || n >= 10) {
        MPS.order = d.order; MPS.item = null; MP_TAB = 'orders'; _mpRender();
        if (usdt) _mpWatchUsdt(Number(oid));
        return;
      }
    } catch (_) { /* повторим ниже */ }
    setTimeout(() => mpWaitPaid(oid, n + 1, usdt), 1500);
  }

  // Пока заказ ждёт перевода USDT и открыт на экране, раз в 10 секунд смотрим,
  // не засчитала ли его автопроверка: человек видит «оплачен» без лишних нажатий.
  let _mpUsdtTimer = 0;
  function _mpWatchUsdt(oid) {
    clearTimeout(_mpUsdtTimer);
    _mpUsdtTimer = setTimeout(async () => {
      const o = MPS.order || {};
      if (Number(o.id) !== oid || o.status !== 'awaiting_payment') return;
      try {
        const d = await api('/api/miniapp/mp/order/' + oid);
        if (Number((MPS.order || {}).id) !== oid) return;
        if ((d.order || {}).status !== 'awaiting_payment') { MPS.order = d.order; _mpRender(); toast('✅ Оплата получена'); return; }
      } catch (_) { /* следующая попытка */ }
      _mpWatchUsdt(oid);
    }, 10000);
  }

  function mpCopyPay(what) {
    const u = (MPS.order || {}).usdt || {};
    copyText(String(what === 'amount' ? u.amount || '' : u.wallet || ''));
    toast(what === 'amount' ? '📋 Сумма скопирована' : '📋 Адрес скопирован');
  }

  function _mpUsdtBlock(o) {
    const u = o.usdt;
    if (!u || o.role === 'provider' || !['awaiting_payment', 'expired'].includes(o.status)) return '';
    const late = o.status === 'expired'
      ? '<div style="font-size:var(--fs-sm);color:var(--orange)">Срок счёта прошёл. Если вы уже перевели, оплата всё равно засчитается сама.</div>' : '';
    return `<div class="card" style="margin:12px 16px;padding:14px;display:flex;flex-direction:column;gap:8px">
      <div style="font-weight:700">💸 Оплата в USDT</div>
      <div style="display:flex;align-items:center;gap:8px"><div style="flex:1">Сумма: <b>${esc(String(u.amount))} USDT</b></div>
        <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="_mpV().mpCopyPay('amount')">Копировать</button></div>
      <div style="display:flex;align-items:center;gap:8px"><code style="flex:1;word-break:break-all">${esc(String(u.wallet))}</code>
        <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="_mpV().mpCopyPay('wallet')">Копировать</button></div>
      <div style="font-size:var(--fs-sm);color:var(--hint)">Сеть ${esc(String(u.network || 'TRC-20'))}. Переведите ровно эту сумму, до цента: по ней мы узнаём ваш перевод. Подтверждать ничего не нужно — заказ оплатится сам за пару минут после перевода.</div>
      ${late}
    </div>`;
  }

  function mpCopyItem(i) {
    const o = MPS.order || {};
    copyText(String(i < 0 ? o.delivery || '' : (o.items || [])[i] || ''));
    toast('📋 Скопировано');
  }

  async function mpAct(action) {
    const o = MPS.order || {};
    let text = '';
    if (action === 'deliver') {
      text = await askPrompt('Что выдаёте покупателю: данные, ссылку или инструкцию', { multiline: true });
      if (!text || !String(text).trim()) return;
    } else if (action === 'dispute') {
      text = await askPrompt('Что не так с заказом?', { multiline: true });
      if (!text || !String(text).trim()) return;
    } else if (action === 'refund') {
      if (!await askConfirm('Вернуть покупателю ' + (o.pay_method === 'test' ? 'тестовый заказ' : (o.pay_method === 'stars' ? mpStars(o.pay_amount) : mpPrice(o.total_cents, 'USD', '') + ' на баланс магазина')) + '? Отменить возврат будет нельзя.')) return;
    } else if (action === 'release') {
      if (!await askConfirm('Закрыть спор и отдать деньги поставщику?')) return;
    } else if (action === 'cancel') {
      if (!await askConfirm('Отменить заказ?')) return;
    }
    try {
      const r = await api('/api/miniapp/mp/order/' + Number(o.id) + '/action', {
        method: 'POST', body: JSON.stringify({ action: action, text: String(text || '').trim() }) });
      MPS.order = r.order; toast('✅ Готово'); _mpRender();
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось')); }
  }

  async function mpSendMsg() {
    const el = document.getElementById('mpMsg');
    const body = el ? String(el.value || '').trim() : '';
    if (!body) return;
    try {
      await api('/api/miniapp/mp/order/' + Number(MPS.order.id) + '/message', {
        method: 'POST', body: JSON.stringify({ body: body }) });
      await mpOpenOrder(MPS.order.id);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Сообщение не отправлено')); }
  }

  async function mpReview(rating) {
    const body = await askPrompt('Пара слов о заказе (необязательно)', { multiline: true });
    if (body === null) return;
    try {
      await api('/api/miniapp/mp/order/' + Number(MPS.order.id) + '/review', {
        method: 'POST', body: JSON.stringify({ rating: Number(rating), body: String(body || '').trim() }) });
      toast('✅ Спасибо за отзыв');
      await mpOpenOrder(MPS.order.id);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Отзыв не сохранён')); }
  }

  async function mpStockAdd() {
    const el = document.getElementById('mpStockText');
    const text = el ? String(el.value || '') : '';
    if (!text.trim()) { toast('⚠️ Вставьте позиции, по одной на строку'); return; }
    try {
      const r = await api('/api/miniapp/mp/service/' + Number(MPS.stock.service.id) + '/stock', {
        method: 'POST', body: JSON.stringify({ text: text }) });
      toast('✅ Добавлено ' + num(r.added) + (r.duplicates ? ', повторов пропущено ' + num(r.duplicates) : ''));
      await mpOpenStock(MPS.stock.service.id);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Склад не пополнен')); }
  }

  async function mpStockClear() {
    if (!await askConfirm('Снять со склада все свободные позиции? Проданные останутся в заказах.')) return;
    try {
      await api('/api/miniapp/mp/service/' + Number(MPS.stock.service.id) + '/stock/clear', { method: 'POST' });
      toast('✅ Склад очищен');
      await mpOpenStock(MPS.stock.service.id);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось очистить склад')); }
  }

  async function mpPayout(pid) {
    const get = id => (document.getElementById(id) || {}).value || '';
    try {
      await api('/api/miniapp/mp/provider/' + Number(pid) + '/payout', { method: 'POST', body: JSON.stringify({
        amount: String(get('mpPayAmount')).trim(), method: get('mpPayMethod'),
        wallet: String(get('mpPayWallet')).trim() }) });
      toast('✅ Заявка отправлена');
      mpShopLoad(pid);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Заявка не отправлена')); }
  }

  async function mpAdmSwitch(key, on) {
    if (on && !await askConfirm(key === 'mp_sales'
      ? 'Включить продажи? Покупатели начнут платить звёздами Telegram, деньги придут на площадку.'
      : 'Включить выплаты? Поставщики смогут подавать заявки, а переводить деньги будете вы.')) return;
    try {
      await api('/api/miniapp/mp/admin/shop', { method: 'POST', body: JSON.stringify({ switch: { key: key, on: !!on } }) });
      toast(on ? '✅ Включено' : 'Выключено');
      await loadMpMarket();
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось переключить')); }
  }

  async function mpAdmSave() {
    const get = id => (document.getElementById(id) || {}).value || '';
    try {
      await api('/api/miniapp/mp/admin/shop', { method: 'POST', body: JSON.stringify({
        commission_pct: String(get('mpAdmFee')).trim(), hold_hours: String(get('mpAdmHold')).trim() }) });
      toast('✅ Сохранено');
      await loadMpMarket();
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не сохранилось')); }
  }

  async function mpAdmPayout(xid, status) {
    let note = '';
    if (status === 'paid') {
      if (!await askConfirm('Вы уже перевели эти деньги поставщику? Отметка не переводит деньги сама.')) return;
    } else {
      note = await askPrompt('Причина отказа', { multiline: true });
      if (note === null) return;
    }
    try {
      await api('/api/miniapp/mp/admin/payout/' + Number(xid), { method: 'POST',
        body: JSON.stringify({ status: status, note: String(note || '').trim() }) });
      toast('✅ Готово');
      await loadMpMarket();
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось')); }
  }

  async function mpMeLoad() {
    try { MPS.me = await api('/api/miniapp/mp/me'); } catch (_) { return; }
    const box = document.getElementById('s-mpmarket');
    if (box && box.classList.contains('show') && !MP_LOADING) _mpRender();
  }

  function mpOpenCat(c) { MP_CAT = c; MP_Q = ''; mpTab('catalog'); }

  async function mpFav(sid) {
    try {
      const r = await api('/api/miniapp/mp/favorite/' + Number(sid), { method: 'POST' });
      if (MPS.item) MPS.item.favorite = !!r.favorite;
      toast(r.favorite ? '❤️ В избранном' : 'Убрано из избранного');
      _mpRender();
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось')); }
  }

  function mpShare(sid) {
    const bot = window._botUsername;
    if (!bot) { toast('⚠️ Ссылку собрать не из чего: бот не назвал себя'); return; }
    const link = 'https://t.me/' + bot + '?start=mp-' + Number(sid);
    const wa = window.Telegram && Telegram.WebApp;
    const s = (MPS.item || {}).service || {};
    if (wa && typeof wa.openTelegramLink === 'function') {
      wa.openTelegramLink('https://t.me/share/url?url=' + encodeURIComponent(link)
        + '&text=' + encodeURIComponent(String(s.title || '')));
    } else { copyText(link); toast('📋 Ссылка скопирована'); }
  }

  function mpCartDel(i) { const c = mpCartGet(); c.splice(i, 1); mpCartSet(c); loadMpMarket(); }

  function mpCartQty(i, d) {
    const c = mpCartGet(), x = c[i];
    const r = listOf(MPS.cart || {}, 'items').find(y => Number(y.id) === Number(x && x.service_id));
    if (!x || !r) return;
    const hi = _mpMaxQty(r), lo = Number(r.min_qty) || 1;
    x.qty = Math.min(hi, Math.max(lo, (Number(x.qty) || 1) + d));
    mpCartSet(c); _mpRender();
  }

  async function mpCartPay(method) {
    if (method === 'credit' && !await askConfirm('Списать сумму корзины с баланса магазина?')) return;
    await mpCheckout(mpCartGet(), method, true);
  }

  async function mpSaveService() {
    const get = id => String((document.getElementById(id) || {}).value || '').trim();
    const sid = Number((MPS.stock.service || {}).id);
    const fields = get('mpEdFields').split('\n').map(x => x.trim()).filter(Boolean).slice(0, 8)
      .map(name => ({ name: name.slice(0, 80), required: true }));
    if (!get('mpEdTitle')) { toast('⚠️ Назовите услугу'); return; }
    try {
      await api('/api/miniapp/mp/service/' + sid, { method: 'PATCH', body: JSON.stringify({
        title: get('mpEdTitle'), cover: get('mpEdCover'), category: get('mpEdCat'),
        price: get('mpEdPrice') || '0', unit: get('mpEdUnit') || 'шт',
        min_qty: Number(get('mpEdMin')) || 1, max_qty: Number(get('mpEdMax')) || 1,
        sla_hours: Number(get('mpEdSla')) || 24, description: get('mpEdDesc'),
        params_schema: fields }) });
      toast('✅ Сохранено');
      await mpOpenStock(sid);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не сохранилось')); }
  }
  return { _mpCard, _mpItemPage, _mpReviews, _mpOrderRow, _mpOrders, mpOrderFilter, _mpOrderChips, _mpOrderPage, _mpStockPage, _mpAdminShop, _mpRow, _mpHome, _mpShopPage, _mpFav, _mpCart, mpDeliveryRu, mpCatIco, mpOrderIco, mpActRu, mpStars, _mpMaxQty, _mpItemLine, mpQty, mpCartGet, mpCartSet, mpAddToCart, mpBuyNow, mpCheckout, mpWaitPaid, mpCopyItem, mpCopyPay, mpAct, mpSendMsg, mpReview, mpStockAdd, mpStockClear, mpPayout, mpAdmSwitch, mpAdmSave, mpAdmPayout, mpMeLoad, mpOpenCat, mpFav, mpShare, mpCartDel, mpCartQty, mpCartPay, mpSaveService };
}
