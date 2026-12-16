// ── «Серверы и прокси»: маркетплейс инфраструктуры ─────────────────────────
// РАЗРЫВ. Модуль Host-Server построен целиком: доступ покупается за USDT
// (services/host_server.py), владелец выставляет своё предложение (сервер,
// прокси, вычисления на устройстве), берёт чужое в аренду, подтверждает и
// завершает заявки — девять ручек, и ни одной кнопки во всём мини-аппе.
// Платный модуль, который невозможно ни купить, ни использовать, — это не
// «на будущее», а деньги и работа, которых владелец не видит.
//
// Экран: состояние доступа (и покупка, если доступа нет), витрина чужих
// предложений с отбором по виду, свои предложения с тумблером, заявки «мне»
// и «от меня» с переходами статуса, форма нового предложения. Цена админом
// меняется здесь же — раньше только руками в базе.
'use strict';

let HM_STATUS = null, HM_MARKET = [], HM_MINE = null, HM_KIND = '',
    HM_PAGE = null, HM_OFFSET = 0, HM_REQUEST = null, HM_SCOPE = null, HM_PAGE_ERROR = '', HM_CHIPS = null;
const HM_LIMIT = 30;

const HM_KIND_RU = { proxy: '🛡 Прокси', server: '🖥 Сервер',
                     device_compute: '📱 Вычисления на устройстве' };
const HM_PERIOD_RU = { hour: 'час', day: 'сутки', month: 'месяц' };
const HM_RENTAL_RU = { pending: 'ждёт подтверждения', active: 'работает',
                       ended: 'завершена', cancelled: 'отменена',
                       rejected: 'отклонена' };

function hmKindRu(k) { return HM_KIND_RU[k] || String(k || ''); }
function hmPeriodRu(p) { return HM_PERIOD_RU[p] || String(p || ''); }
function hmRentalRu(s) { return HM_RENTAL_RU[s] || String(s || ''); }

function hmPrice(v, period) {
  const n = Number(v || 0);
  const amount = n >= 1 ? num(Math.round(n * 100) / 100) : String(n);
  return '$' + amount + (period ? ' / ' + hmPeriodRu(period) : '');
}

async function openHostMarket() {
  push('s-hostmarket');
  txt('hmBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  await loadHostMarket();
}

function _hmOnScreen(request) {
  return HM_REQUEST === request && request.stack === STACK_REV &&
    document.getElementById('s-hostmarket')?.classList.contains('show');
}

function _hmCurrent(request) {
  return _hmOnScreen(request) && request.scope === _editorAuth();
}

function _hmForgetMarket() {
  HM_STATUS = HM_MINE = HM_PAGE = HM_SCOPE = null;
  HM_MARKET = [];
  HM_OFFSET = 0;
  HM_PAGE_ERROR = '';
}

function _hmMarketPage(payload, offset) {
  const page = payload?.page, rows = payload?.offerings;
  if (!Array.isArray(rows) || rows.length > HM_LIMIT || page?.offset !== offset ||
      page?.shown !== rows.length || typeof page?.has_more !== 'boolean' ||
      (page.has_more && rows.length === 0) ||
      rows.some(row => !row || typeof row !== 'object' || !/^[1-9]\d*$/.test(String(row.id)))) {
    throw new Error('Сервер не вернул страницу предложений');
  }
  return {page, rows};
}

async function loadHostMarket(more) {
  if (!document.getElementById('s-hostmarket')?.classList.contains('show')) return;
  const scope = _editorAuth(), previousStatus = HM_CHIPS?.scope === scope ? HM_CHIPS.status : null;
  if (more && (HM_REQUEST?.busy || HM_SCOPE !== scope || !HM_PAGE?.has_more)) return;
  const request = {scope, stack: STACK_REV, kind: HM_KIND, offset: more ? HM_OFFSET : 0, busy: true};
  HM_REQUEST = request;
  if (!more) {
    _hmForgetMarket();
    txt('hmBody', (previousStatus?.has_access ? _hmChips(previousStatus) : '') +
      '<div class="spin-wrap" role="status" aria-label="Загружаем предложения"><div class="spin"></div></div>');
  }
  const options = {editorScope: scope, editorActive: () => _hmCurrent(request)};
  try {
    const status = await api('/api/miniapp/host_server/status', options);
    if (!_hmCurrent(request)) return;
    if (typeof status?.has_access !== 'boolean') throw new Error('Статус доступа неизвестен');
    if (!status.has_access) {
      _hmForgetMarket();
      HM_CHIPS = null;
      HM_STATUS = status;
      _hmRender();
      return;
    }
    const p = new URLSearchParams({limit: String(HM_LIMIT), offset: String(request.offset)});
    if (request.kind) p.set('kind', request.kind);
    const [market, mine] = await Promise.all([
      api('/api/miniapp/host_server/market?' + p, options),
      more ? Promise.resolve(HM_MINE) : api('/api/miniapp/host_server/my', options),
    ]);
    if (!_hmCurrent(request)) return;
    const {page, rows} = _hmMarketPage(market, request.offset);
    const seen = new Set(HM_MARKET.map(row => String(row.id)));
    const additions = rows.filter(row => {
      const id = String(row.id);
      if (seen.has(id)) return false;
      seen.add(id);
      return true;
    });
    HM_STATUS = status;
    HM_MINE = mine || {};
    HM_MARKET = HM_MARKET.concat(additions);
    HM_OFFSET = request.offset + rows.length;
    HM_PAGE = page;
    HM_SCOPE = scope;
    HM_CHIPS = {scope, status};
    HM_PAGE_ERROR = '';
    _hmRender();
  } catch (e) {
    if (!_hmCurrent(request)) return;
    if ([401,403].includes(e.status)) {
      _hmForgetMarket();
      HM_CHIPS = null;
      txt('hmBody', errHtml('Витрина больше недоступна', retryCall('loadHostMarket')));
    } else if (more) {
      HM_PAGE_ERROR = 'Не удалось догрузить предложения. Попробуйте снова.';
      _hmRender();
    } else {
      txt('hmBody', errHtml(errRu(e, 'Не удалось загрузить маркетплейс'),
                           retryCall('loadHostMarket')));
    }
  } finally {
    request.busy = false;
    if (_hmOnScreen(request) && request.scope !== _editorAuth()) {
      _hmForgetMarket();
      HM_CHIPS = null;
      txt('hmBody', errHtml('Сеанс изменился. Обновите витрину.', retryCall('loadHostMarket')));
    }
  }
}

function hmSetKind(kind) {
  HM_KIND = (HM_KIND === kind) ? '' : kind;
  loadHostMarket();
}

function hmMore() { loadHostMarket(true); }

// ── Покупка доступа ─────────────────────────────────────────────────────────
// Счёт USDT узнаётся по СУММЕ (перевод TRC-20 без комментария), поэтому
// показываем именно amount_usdt с центами, а не ровную цену: ровная цена
// подтверждала бы чужой платёж.
async function hmBuy() {
  const btn = document.getElementById('hmBuyBtn');
  if (btn) { btn.disabled = true; btn.textContent = 'Оформляем…'; }
  try {
    const r = await api('/api/miniapp/host_server/buy', { method: 'POST' });
    if (r.already) { toast('✅ Модуль уже подключён'); await loadHostMarket(); return; }
    if (!r.wallet || r.wallet === 'NOT_CONFIGURED') {
      toast('⚠️ Приём оплаты не настроен — напишите в поддержку');
      return;
    }
    txt('hmBody', `<div class="card" style="margin:12px 16px;padding:14px">
      <div style="font-weight:600;margin-bottom:8px">💳 Счёт на подключение</div>
      <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.6">
        Переведите <b>ровно</b> ${esc(String(r.amount_usdt))} USDT (TRC-20) на адрес ниже.
        Сумма с копейками закреплена за вашим счётом — по ней платёж и узнаётся,
        поэтому не округляйте её.
      </div>
      <div style="display:flex;align-items:center;gap:8px;margin-top:10px">
        <code style="word-break:break-all;font-size:var(--fs-sm);flex:1">${esc(String(r.wallet))}</code>
        <button class="btn btn-s" style="flex:0 0 auto" onclick="hmCopyWallet('${escJs(String(r.wallet))}')">Копировать</button>
      </div>
      <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:10px">Доступ включится сам, когда перевод подтвердится в сети. Счёт: ${esc(String(r.reference || ''))}</div>
      <button class="btn btn-s" style="width:100%;margin-top:12px" onclick="loadHostMarket()">Проверить доступ</button>
    </div>`);
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось оформить покупку'));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Подключить модуль'; }
  }
}

// Адрес кошелька копируем через общую дверь буфера обмена и сразу говорим об
// этом: перевод не на тот адрес не отменить, и «нажал, а ничего не
// произошло» здесь дороже, чем где-либо.
function hmCopyWallet(addr) {
  copyText(String(addr || ''));
  toast('📋 Адрес скопирован');
}

// ── Аренда и свои предложения ───────────────────────────────────────────────
async function hmRentWithUnits(id, title, units) {
  if (!await askConfirm(`Арендовать «${title}» на ${units} ${hmPeriodRu('month')}?`)) return;
  try {
    await api('/api/miniapp/host_server/rent', { method: 'POST',
      body: JSON.stringify({ offering_id: Number(id), units: Number(units) || 1 }) });
    toast('✅ Заявка отправлена владельцу');
    await loadHostMarket();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось арендовать')); }
}

async function hmToggleOffering(id, active) {
  try {
    await api('/api/miniapp/host_server/offering/' + Number(id) + '/toggle',
      { method: 'POST', body: JSON.stringify({ active: !!active }) });
    toast(active ? '✅ Предложение показывается' : 'Предложение снято с витрины');
    await loadHostMarket();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось переключить')); }
}

async function hmRentalStatus(id, status, asProvider) {
  const what = { active: 'Подтвердить заявку?', rejected: 'Отклонить заявку?',
                 ended: 'Завершить аренду?', cancelled: 'Отменить свою заявку?' };
  if (!await askConfirm(what[status] || 'Изменить состояние аренды?')) return;
  try {
    await api('/api/miniapp/host_server/rental/' + Number(id) + '/status',
      { method: 'POST', body: JSON.stringify({ status: status, as_provider: !!asProvider }) });
    toast('✅ Готово');
    await loadHostMarket();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось изменить состояние')); }
}

async function hmSetPrice() {
  const el = document.getElementById('hmPriceInp');
  const v = el ? Number(el.value) : NaN;
  if (!isFinite(v) || v <= 0) { toast('⚠️ Укажите цену больше нуля'); return; }
  try {
    const r = await api('/api/miniapp/host_server/price', { method: 'POST',
      body: JSON.stringify({ price_usd: v }) });
    toast('✅ Цена модуля: ' + hmPrice(r.price_usd));
    await loadHostMarket();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось изменить цену')); }
}

async function hmCreateOffering() {
  const get = id => (document.getElementById(id) || {}).value || '';
  const title = String(get('hmNewTitle')).trim();
  const price = Number(get('hmNewPrice'));
  if (!title) { toast('⚠️ Назовите предложение'); return; }
  if (!isFinite(price) || price <= 0) { toast('⚠️ Укажите цену больше нуля'); return; }
  const body = {
    kind: get('hmNewKind') || 'server',
    title: title,
    price_usd: price,
    period: get('hmNewPeriod') || 'month',
    description: String(get('hmNewDesc')).trim() || null,
    region: String(get('hmNewRegion')).trim() || null,
    allow_device_compute: !!(document.getElementById('hmNewCompute') || {}).checked,
  };
  try {
    await api('/api/miniapp/host_server/offering', { method: 'POST', body: JSON.stringify(body) });
    toast('✅ Предложение на витрине');
    const f = document.getElementById('hmNewForm');
    if (f) f.open = false;
    await loadHostMarket();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось создать предложение')); }
}

// ── Отрисовка ───────────────────────────────────────────────────────────────
function _hmRender() {
  const st = HM_STATUS || {};
  if (!st.has_access) { txt('hmBody', _hmLocked(st)); return; }
  txt('hmBody', _hmChips(st) + _hmMarket() + _hmMine() + _hmNewForm(st) + _hmAdmin(st));
}

function _hmLocked(st) {
  return `<div class="card" style="margin:12px 16px;padding:16px;text-align:center">
    <div style="font-size:34px">🖥</div>
    <div style="font-weight:600;margin:6px 0 4px">Серверы и прокси</div>
    <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.6">
      Отдельный модуль: берите в аренду сервер или прокси у других владельцев —
      или сдавайте свои и получайте за это оплату. Плата за модуль разовая.
    </div>
    <div style="font-weight:600;margin:12px 0 2px">${esc(hmPrice(st.price_usd))}</div>
    <div style="font-size:var(--fs-sm);color:var(--hint)">один раз, без подписки</div>
    <button class="btn btn-p" id="hmBuyBtn" style="margin-top:12px" onclick="hmBuy()">Подключить модуль</button>
  </div>`;
}

function _hmChips(st) {
  const kinds = Array.isArray(st.kinds) ? st.kinds : Object.keys(HM_KIND_RU);
  return `<div class="lf-chips" role="group" aria-label="Отбор по виду">` +
    kinds.map(k => `<button type="button" class="chip${HM_KIND === k ? ' on' : ''}" aria-pressed="${HM_KIND === k}" ` +
      `onclick="hmSetKind('${escJs(k)}')">${esc(hmKindRu(k))}</button>`).join('') + `</div>`;
}

function _hmOfferRow(o, mine) {
  const spec = [o.region, o.specs && typeof o.specs === 'object' ? null : o.specs]
    .filter(Boolean).join(' · ');
  const sub = [hmKindRu(o.kind), hmPrice(o.price_usd, o.period), spec]
    .filter(Boolean).join(' · ');
  const act = mine
    ? `<button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="hmToggleOffering(${Number(o.id)},${o.is_active ? 'false' : 'true'})">${o.is_active ? 'Снять' : 'Показать'}</button>`
    : `<button class="btn btn-p" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="hmRentWithUnits(${Number(o.id)},'${escJs(String(o.title || ''))}',1)">Арендовать</button>`;
  return `<div class="li" style="display:block;padding:11px 14px">
    <div style="display:flex;align-items:center;gap:10px">
      <div class="ava">${esc(hmKindRu(o.kind).slice(0, 2))}</div>
      <div class="li-body">
        <div class="li-name">${esc(String(o.title || 'Без названия'))}${mine && !o.is_active ? ' <span style="color:var(--hint);font-size:var(--fs-sm)">(снято)</span>' : ''}</div>
        <div class="li-sub">${esc(sub)}</div>
      </div>
      ${act}
    </div>
    ${o.description ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">${esc(String(o.description))}</div>` : ''}
  </div>`;
}

function _hmMarket() {
  if (!HM_MARKET.length) {
    return `<div class="sec">🛒 Витрина</div>` + empty('🛒', 'Пока нечего арендовать',
      HM_KIND ? 'В этом виде предложений нет. Снимите отбор или выставите своё.'
              : 'Чужих предложений ещё нет. Вы можете выставить своё — его увидят остальные.');
  }
  const shown = HM_MARKET.length;
  const total = HM_PAGE?.total;
  const hasMore = HM_PAGE?.has_more === true;
  const pager = hasMore
    ? UI.more({shown, total: total > shown ? total : null, maybeMore: true, fn: 'hmMore'})
    : total === shown
      ? UI.more({shown, total, allLabel: 'Показаны все предложения'})
      : '<div class="ui-more-note">Показано предложений: ' + num(shown) + '</div>';
  return `<div class="sec">🛒 Витрина — ${num(total ?? shown)}</div>` +
    '<div class="lst">' + HM_MARKET.map(o => _hmOfferRow(o, false)).join('') + '</div>' +
    '<div style="margin:10px 16px">' + pager + (HM_PAGE_ERROR ?
      '<div role="status" class="li-sub">' + esc(HM_PAGE_ERROR) + '</div>' : '') + '</div>';
}

function _hmRentalRow(r, asProvider) {
  const who = asProvider ? ('арендатор ' + (r.tenant_id || '')) : ('владелец ' + (r.provider_id || ''));
  const sub = [hmRentalRu(r.status), hmPrice(r.price_usd, r.period),
               r.units ? num(r.units) + ' × ' + hmPeriodRu(r.period) : '', who]
    .filter(Boolean).join(' · ');
  // Переходы те же, что разрешает сервер: провайдер подтверждает, отклоняет и
  // завершает, арендатор отменяет свою заявку. Кнопку, которую сервер
  // отвергнет, не рисуем: отказ на нажатие читается как поломка.
  let acts = '';
  if (asProvider && r.status === 'pending') {
    acts = `<button class="btn btn-p" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="hmRentalStatus(${Number(r.id)},'active',true)">Подтвердить</button>
            <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="hmRentalStatus(${Number(r.id)},'rejected',true)">Отклонить</button>`;
  } else if (asProvider && r.status === 'active') {
    acts = `<button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="hmRentalStatus(${Number(r.id)},'ended',true)">Завершить</button>`;
  } else if (!asProvider && r.status === 'pending') {
    acts = `<button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="hmRentalStatus(${Number(r.id)},'cancelled',false)">Отменить</button>`;
  }
  return `<div class="li" style="display:block;padding:11px 14px">
    <div style="display:flex;align-items:center;gap:10px">
      <div class="ava">${esc(hmKindRu(r.kind).slice(0, 2))}</div>
      <div class="li-body">
        <div class="li-name">${esc(String(r.title || ('Аренда #' + r.id)))}</div>
        <div class="li-sub">${esc(sub)}</div>
      </div>
    </div>
    ${acts ? `<div style="display:flex;gap:8px;margin-top:8px">${acts}</div>` : ''}
  </div>`;
}

function _hmMine() {
  const m = HM_MINE || {};
  const mine = listOf(m, 'offerings'), out = listOf(m, 'rentals_out'), inn = listOf(m, 'rentals_in');
  let h = '';
  if (mine.length) {
    h += `<div class="sec">🏷 Мои предложения — ${num(mine.length)}</div><div class="lst">` +
      mine.map(o => _hmOfferRow(o, true)).join('') + '</div>';
  }
  if (out.length) {
    h += `<div class="sec">📥 Заявки на моё — ${num(out.length)}</div><div class="lst">` +
      out.map(r => _hmRentalRow(r, true)).join('') + '</div>';
  }
  if (inn.length) {
    h += `<div class="sec">📤 Я арендую — ${num(inn.length)}</div><div class="lst">` +
      inn.map(r => _hmRentalRow(r, false)).join('') + '</div>';
  }
  return h;
}

function _hmNewForm(st) {
  const kinds = Array.isArray(st.kinds) ? st.kinds : Object.keys(HM_KIND_RU);
  const periods = Array.isArray(st.periods) ? st.periods : Object.keys(HM_PERIOD_RU);
  return `<details id="hmNewForm" class="card" style="margin:12px 16px;padding:12px">
    <summary style="font-weight:600;cursor:pointer">➕ Выставить своё предложение</summary>
    <div style="margin-top:10px;display:flex;flex-direction:column;gap:8px">
      <input id="hmNewTitle" class="inp" placeholder="Название: «Сервер 4 ядра, Германия»" maxlength="120">
      <select id="hmNewKind" class="inp">${kinds.map(k => `<option value="${esc(k)}">${esc(hmKindRu(k))}</option>`).join('')}</select>
      <div style="display:flex;gap:8px">
        <input id="hmNewPrice" class="inp" type="number" min="0.01" step="0.01" placeholder="Цена, $" style="flex:1">
        <select id="hmNewPeriod" class="inp" style="flex:1">${periods.map(p => `<option value="${esc(p)}">за ${esc(hmPeriodRu(p))}</option>`).join('')}</select>
      </div>
      <input id="hmNewRegion" class="inp" placeholder="Регион: Германия, Москва…" maxlength="60">
      <textarea id="hmNewDesc" class="inp" rows="2" placeholder="Что входит: диски, трафик, доступ" maxlength="600"></textarea>
      ${st.device_exec_enabled ? `<label class="chk-row" style="display:flex;align-items:center;gap:8px;font-size:var(--fs-md)"><input type="checkbox" id="hmNewCompute"> Разрешить вычисления на моём устройстве</label>` : ''}
      <button class="btn btn-p" onclick="hmCreateOffering()">Выставить на витрину</button>
    </div>
  </details>`;
}

function _hmAdmin(st) {
  if (!st.is_admin) return '';
  return `<div class="card" style="margin:12px 16px;padding:12px">
    <div style="font-weight:600;margin-bottom:8px">⚙️ Цена модуля</div>
    <div style="display:flex;gap:8px">
      <input id="hmPriceInp" class="inp" type="number" min="1" step="1" value="${esc(String(st.price_usd || ''))}" style="flex:1">
      <button class="btn btn-s" onclick="hmSetPrice()">Сохранить</button>
    </div>
    <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">Цена в USD, разовая плата за доступ к модулю.</div>
  </div>`;
}
