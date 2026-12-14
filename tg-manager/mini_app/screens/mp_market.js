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
  MP_TAB = tab || 'catalog';
  txt('mpBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  await loadMpMarket();
}

async function loadMpMarket(more) {
  if (MP_LOADING) return;
  MP_LOADING = true;
  try {
    if (MP_TAB === 'catalog') {
      if (!more) { MP_OFFSET = 0; MP_ITEMS = []; }
      const p = new URLSearchParams();
      p.set('limit', MP_LIMIT);
      p.set('offset', MP_OFFSET);
      if (MP_CAT) p.set('category', MP_CAT);
      if (MP_Q) p.set('q', MP_Q);
      const d = await api('/api/miniapp/mp/catalog?' + p.toString());
      const items = listOf(d, 'items');
      MP_ITEMS = MP_ITEMS.concat(items);
      MP_OFFSET = MP_ITEMS.length;
      MP_PAGE = d.page || null;
      MP_MAYBE_MORE = !!(MP_PAGE && MP_PAGE.has_more);
    } else if (MP_TAB === 'mine') {
      MP_MINE = listOf(await api('/api/miniapp/mp/mine'), 'providers');
      MP_DETAIL = null;
    } else if (MP_TAB === 'admin') {
      MP_ADMIN = listOf(await api('/api/miniapp/mp/admin/providers'), 'providers');
    }
    _mpRender();
  } catch (e) {
    if (more) toast('⚠️ ' + errRu(e, 'Не удалось подгрузить'));
    else txt('mpBody', errHtml(errRu(e, 'Не удалось загрузить каталог услуг'),
                               retryCall('loadMpMarket')));
  } finally { MP_LOADING = false; }
}

function mpTab(tab) { MP_TAB = tab; MP_DETAIL = null; loadMpMarket(); }
function mpMore() { loadMpMarket(true); }
function mpSetCat(c) { MP_CAT = (MP_CAT === c) ? '' : c; loadMpMarket(); }
function mpSearch(q) { MP_Q = String(q || '').trim(); loadMpMarket(); }

async function mpOpenProvider(pid) {
  txt('mpBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    MP_DETAIL = await api('/api/miniapp/mp/provider/' + Number(pid));
    _mpRender();
    // Своим запросом: история листается, и подмешивать её страницы в
    // карточку значило бы тянуть весь журнал сразу.
    mpAuditLoad(Number(pid));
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
  const tabs = [['catalog', '🛒 Каталог'], ['mine', '🏷 Я поставщик']]
    .concat(window._AUTH_IS_ADMIN === true ? [['admin', '⚙️ Модерация']] : []);
  const head = `<div class="lf-chips" role="group" aria-label="Разделы">` +
    tabs.map(([k, label]) => `<span class="chip${MP_TAB === k ? ' on' : ''}" role="button" ` +
      `tabindex="0" onclick="mpTab('${escJs(k)}')">${esc(label)}</span>`).join('') + `</div>`;
  if (MP_DETAIL) { txt('mpBody', head + _mpProviderDetail()); return; }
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
      `onclick="mpSetCat('${escJs(c)}')">${esc(mpCatRu(c))}</span>`).join('') + `</div>`;
  if (!MP_ITEMS.length) {
    return filters + ((MP_CAT || MP_Q)
      ? empty('🔍', 'Ничего не найдено', 'По этому запросу услуг нет. Снимите отбор или поищите иначе.',
              { label: '✖️ Сбросить отбор', fn: 'mpResetFilters()' })
      : empty('🛒', 'Каталог пуст', 'Проверенных поставщиков пока нет. Если вы продаёте услуги — зарегистрируйтесь во вкладке «Я поставщик».'));
  }
  return filters + '<div class="lst">' + MP_ITEMS.map(s => {
    const sub = [mpCatRu(s.category), mpPrice(s.price_cents, s.currency, s.unit),
                 s.sla_hours ? 'срок ' + num(s.sla_hours) + ' ч' : '',
                 s.provider_name ? 'от ' + s.provider_name : '']
      .filter(Boolean).join(' · ');
    return `<div class="li" style="display:block;padding:11px 14px">
      <div class="li-body">
        <div class="li-name">${esc(String(s.title || 'Без названия'))}</div>
        <div class="li-sub">${esc(sub)}</div>
      </div>
      ${s.description ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">${esc(String(s.description))}</div>` : ''}
    </div>`;
  }).join('') + '</div>' + '<div style="margin:10px 16px">' + UI.more({
    shown: MP_ITEMS.length,
    total: MP_PAGE && MP_PAGE.total != null ? MP_PAGE.total : null,
    maybeMore: MP_MAYBE_MORE,
    fn: 'mpMore()', allLabel: 'Показаны все найденные услуги',
  }) + '</div>';
}

function mpResetFilters() { MP_CAT = ''; MP_Q = ''; loadMpMarket(); }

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
  </div>`;
  h += '<div class="sec">Услуги' + (services.length ? ' — ' + num(services.length) : '') + '</div>';
  h += services.length ? '<div class="lst">' + services.map(s =>
    `<div class="li" style="display:block;padding:11px 14px">
      <div style="display:flex;align-items:center;gap:10px">
        <div class="li-body">
          <div class="li-name">${esc(String(s.title || ''))}${s.is_active ? '' : ' <span style="color:var(--hint);font-size:var(--fs-sm)">(скрыта)</span>'}</div>
          <div class="li-sub">${esc([mpCatRu(s.category), mpPrice(s.price_cents, s.currency, s.unit)].filter(Boolean).join(' · '))}</div>
        </div>
        <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="mpToggleService(${Number(s.id)},${s.is_active ? 'false' : 'true'},${Number(p.id)})">${s.is_active ? 'Скрыть' : 'Показать'}</button>
      </div>
    </div>`).join('') + '</div>'
    : empty('📦', 'Услуг пока нет', 'Добавьте первую — она попадёт в каталог после проверки поставщика.');
  h += `<details class="card" style="margin:12px 16px;padding:12px">
    <summary style="font-weight:600;cursor:pointer">➕ Добавить услугу</summary>
    <div style="margin-top:10px;display:flex;flex-direction:column;gap:8px">
      <input id="mpSrvTitle" class="inp" placeholder="Название услуги" maxlength="120">
      <select id="mpSrvCat" class="inp">${cats.map(c => `<option value="${esc(c)}">${esc(mpCatRu(c))}</option>`).join('')}</select>
      <div style="display:flex;gap:8px">
        <input id="mpSrvPrice" class="inp" placeholder="Цена, напр. 9.90" style="flex:1">
        <input id="mpSrvUnit" class="inp" placeholder="за что: шт, 1000" style="flex:1">
      </div>
      <input id="mpSrvSla" class="inp" type="number" min="1" value="24" placeholder="Срок исполнения, часов">
      <textarea id="mpSrvDesc" class="inp" rows="2" placeholder="Что входит" maxlength="600"></textarea>
      <button class="btn btn-p" onclick="mpCreateService(${Number(p.id)})">Добавить</button>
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
  if (!MP_ADMIN.length) {
    return empty('⚙️', 'Поставщиков нет', 'Как только кто-то зарегистрируется, заявка появится здесь.');
  }
  return '<div class="lst">' + MP_ADMIN.map(p =>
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
