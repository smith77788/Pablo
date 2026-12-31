// ── Единый дашборд (screens/dashboard.js) ──────────────────────────────────
// Один экран-хаб со вкладками, объединяющий все дашборды проекта:
//   📊 Инфраструктура — аккаунты/прокси/операции/здоровье сетки (мой
//      /api/miniapp/dashboard/visual, рендер переиспользует _ccRender из
//      cmdcenter.js — грузится раньше);
//   📈 Аналитика — аудитория/каналы/посты/рост/история (/dashboard_realtime);
//   🗂 Все разделы — запуск детальных экранов (здоровье, стата ботов,
//      админ-стата, аудитория и т.д.) — ничего не потеряно, всё из одной точки.
//   ПРАВИЛО: дашборд ОДИН (этот). Вторых «дашбордов» не заводить — метрики/
//      аналитика живут во вкладке «Аналитика» здесь же.
//
// Экран s-uni-dash создаётся ДИНАМИЧЕСКИ (в index.html только плитка +
// <script>). Зависит от глобалей основного скрипта (push, api, esc, num) и от
// cmdcenter.js (_ccRender/_ccCard/_ccBar). Всё по клику — хелперы уже готовы.
'use strict';

let _udTabCur = 'infra', _udEpoch = 0;

function _udRequest() {
  const id = ++_udEpoch;
  return () => id === _udEpoch && STACK.includes('s-uni-dash');
}
// Последний ответ аналитики — чтобы «Скопировать сводку» собрала текст из тех
// же чисел, что на экране, без повторного запроса.
let _UD_ANALYTICS = null, _udCopyScope = null;

function _udEnsureScreen() {
  let el = document.getElementById('s-uni-dash');
  if (el) return el;
  el = document.createElement('div');
  el.className = 'screen';
  el.id = 's-uni-dash';
  el.innerHTML =
    '<div class="hdr">' +
      '<button class="hdr-burger" type="button" onclick="back()" aria-label="Назад">‹</button>' +
      '<div class="hdr-title">📊 Дашборд</div>' +
      '<button class="hdr-burger" type="button" onclick="_udReload()" aria-label="Обновить" title="Обновить">⟳</button>' +
    '</div>' +
    // Полоска вкладок модуля «Дашборд» (SCREEN_MODULES.overview в index.html).
    '<div class="filter-chips mod-tabs" data-module="overview" data-tab="now" role="tablist" aria-label="Вкладки модуля «Дашборд»"></div>' +
    '<div class="sb">' +
      '<div id="udTabs" style="display:flex;gap:6px;overflow-x:auto;padding:4px 0 10px;min-height:58px;' +
        '-ms-overflow-style:none;scrollbar-width:none"></div>' +
      '<div id="udBody" style="padding:2px 0"></div>' +
    '</div>';
  const anchor = document.getElementById('s-more') || document.body;
  anchor.parentNode.appendChild(el);
  // Экран рождается после загрузки страницы: общий рендер вкладок его не видел.
  if (typeof _renderModuleTabs === 'function') _renderModuleTabs();
  return el;
}

const _UD_TABS = [
  // «Флот сейчас» — живая сводка (screens/fleet_live.js): состояние флота,
  // первые карточки «требует внимания», идущие операции, лента за сутки.
  { key: 'live',      label: '🛰 Флот сейчас' },
  { key: 'attention', label: '⚠️ Требует внимания' },
  { key: 'infra',     label: '📊 Инфраструктура' },
  { key: 'analytics', label: '📈 Аналитика' },
  { key: 'more',      label: '🗂 Все разделы' },
];

function _udRenderTabs() {
  const bar = document.getElementById('udTabs');
  if (!bar) return;
  if (!bar.children.length) bar.innerHTML = _UD_TABS.map(t =>
    `<button class="chip" onclick="_udTab('${t.key}')">${esc(t.label)}</button>`).join('');
  _UD_TABS.forEach((t,i) => {
    const b = bar.children[i], on = t.key === _udTabCur;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', on);
  });
}

async function openUnifiedDashboard() {
  _udEnsureScreen();
  push('s-uni-dash');
  // Открывается на живой сводке: проблемы («требует внимания») стоят в ней
  // сразу под здоровьем флота, а рядом — что идёт прямо сейчас.
  _udTabCur = 'live';
  _udRenderTabs();
  await _udLoad();
}

function _udTab(key) {
  _udTabCur = key;
  _udRenderTabs();
  _udLoad();
}

function _udReload() { _udLoad(); }

// Период аналитики. Сервер умеет 7/30/90 дней, а экран всегда просил 7:
// месяц к месяцу было не посмотреть. Выбор запоминается.
const _UD_RANGES = [['7d', 7], ['30d', 30], ['90d', 90]];
function _udRange() {
  const p = (typeof loadFormPrefs === 'function') ? (loadFormPrefs('unified_dash') || {}) : {};
  return _UD_RANGES.some(r => r[0] === p.range) ? p.range : '7d';
}
function _udDays(rng) { const r = _UD_RANGES.find(x => x[0] === rng); return r ? r[1] : 7; }
function udSetRange(rng) {
  if (!_UD_RANGES.some(r => r[0] === rng) || rng === _udRange()) return;
  if (typeof saveFormPrefs === 'function') saveFormPrefs('unified_dash', { range: rng });
  _udLoad();
}
function _udRangeRow(cur) {
  return '<div class="seg" style="margin:0 0 10px">' + _UD_RANGES.map(r =>
    '<div class="seg-opt' + (r[0] === cur ? ' on' : '') + '" role="button" tabindex="0" ' +
    'onclick="udSetRange(\'' + r[0] + '\')">' + r[1] + ' дней</div>').join('') + '</div>';
}

async function _udLoad() {
  const body = document.getElementById('udBody');
  if (!body) return;
  _UD_ANALYTICS = _udCopyScope = null;
  if (_udTabCur === 'live' && typeof _flLoad === 'function') return _flLoad();
  const current = _udRequest();
  if (_udTabCur === 'more') { body.innerHTML = _udRenderMore(); return; }
  body.innerHTML = UI.skeleton(6);
  try {
    if (_udTabCur === 'attention') {
      const d = await api('/api/miniapp/dashboard/attention');
      if (current()) body.innerHTML = _udRenderAttention(d);
    } else if (_udTabCur === 'infra') {
      const d = await api('/api/miniapp/dashboard/visual');
      // переиспользуем рендер командного центра (cmdcenter.js)
      if (current()) body.innerHTML = (typeof _ccRender === 'function')
        ? _ccRender(d)
        : '<div style="color:var(--hint);padding:20px">Модуль инфраструктуры не загружен</div>';
    } else if (_udTabCur === 'analytics') {
      const rng = _udRange(), scope = _editorAuth();
      const d = await api('/api/miniapp/dashboard_realtime?range=' + rng);
      if (!current()) return;
      if (scope !== _editorAuth() || !TK || !scope.proof || scope.proof !== _deviceProof)
        throw new Error('Сеанс изменился — обновите аналитику');
      if (d?.range !== rng || !['total_subscribers','total_channels','total_posts','total_accounts','growth_7d'].every(k => Number.isFinite(d[k])) ||
          !['subs_history','views_history','engagement_history'].every(k => Array.isArray(d[k]) && d[k].length === _udDays(rng) && d[k].every(p => p && Number.isFinite(p.value))) ||
          !['top_channels','recent_activity'].every(k => Array.isArray(d[k]) && d[k].every(p=>p && typeof p==='object')))
        throw new Error('Данные аналитики не подтверждены');
      body.innerHTML = _udRangeRow(rng) + _udRenderAnalytics(d, rng);
      _UD_ANALYTICS = d;
      _udCopyScope = scope;
    }
  } catch (e) {
    if (current()) { _UD_ANALYTICS = _udCopyScope = null; body.innerHTML = errHtml(errRu(e), '_udReload()'); }
  }
}

// ── Вкладка «Требует внимания» ──────────────────────────────────────────────
// Витрина с кнопками: показывает то, что система уже знает о своём состоянии, и
// чинит это УЖЕ СУЩЕСТВУЮЩИМИ операциями. Своих массовых действий здесь нет —
// каждая кнопка идёт в обычный эндпоинт со своими проверками (тариф,
// предохранитель, скоуп владельца).

// Переходы на экраны — по явному списку, а не по имени функции из ответа
// сервера: иначе переименование экрана превращает кнопку в мёртвую, а бэкенд
// начинает знать про устройство фронта.
// Карта открывашек держится в ФУНКЦИИ, а не объектом верхнего уровня:
// объект попадает в первое открытие мини-аппа у каждого владельца, а функция
// уезжает в ленивый кусок экрана (services/miniapp_lazy). Зовут её только
// вызовом: голая ссылка на имя вернула бы карту обратно в страницу.
function _udScreens() {
  return {
    health:   () => (typeof openHealth === 'function') && openHealth(),
    bots:     () => { push('s-bots'); if (typeof loadBots === 'function') loadBots(); },
    channels: () => (typeof openChannels === 'function') && openChannels(),
    // Ждущие ответа: открываем сразу отбор ждущих, а не весь ящик — иначе
    // владелец ищет тех же людей руками.
    deals: () => (typeof openDeals === 'function') && openDeals(),
    // Забытые сделки: открываем доску сразу с отбором «⏳ Без движения», а не
    // всю доску — иначе владелец ищет те же сделки руками.
    deals_stale: () => (typeof openDeals === 'function') && openDeals(true),
    // Кому пора: открываем доску сразу с отбором «⏰ Пора», а не всю доску —
    // иначе владелец ищет те же карточки руками.
    deals_due: () => (typeof openDealsDue === 'function') && openDealsDue(),
    // Флот: ведём на экран аккаунтов — там прокси и назначаются.
    fleet: () => (typeof openHealth === 'function') && openHealth(),
    contacts: () => (typeof openContacts === 'function') && openContacts(),
    growth: () => (typeof openSalesGrowth === 'function') && openSalesGrowth(),
    promises: () => (typeof openPromises === 'function') && openPromises(),
    // Просят то, чего нет: открываем вкладку желаний, а с ждущими — сразу
    // их отбор. Раньше карточка вела в «Клиентов», и владелец искал тех же
    // людей руками по всему списку.
    // Срок сегодня: открываем обещания сразу с отбором «📅 Сегодня».
    promises_today: () => (typeof openPromises === 'function') && openPromises('today'),
    wishes: () => (typeof openPromises === 'function') && openPromises('wishes'),
    wishes_waiting: () => (typeof openPromises === 'function') && openPromises('waiting'),
    // Мусорные заявки: ведём в воронку денег — доли по ссылкам считаются там.
    money_funnel: () => (typeof openMoneyFunnel === 'function') && openMoneyFunnel(),
    // Молчаливая рассылка: ведём в список кампаний — отчёт с долей ответов
    // открывается оттуда по самой кампании.
    dm_campaigns: () => (typeof openDmCampaigns === 'function') && openDmCampaigns(),
    // Неоплаченные счета: ведём в заказы — отменить или напомнить можно там.
    sales_orders: () => (typeof spOrders === 'function') && spOrders(''),
    inbox_waiting: () => (typeof openInboxWaiting === 'function')
      ? openInboxWaiting() : ((typeof openInbox === 'function') && openInbox(true)),
  };
}

const _UD_SEV = {
  high:   { color: 'var(--red,#ef4444)',    ico: '🔴' },
  medium: { color: 'var(--orange,#f59e0b)', ico: '🟠' },
  info:   { color: 'var(--hint)',           ico: '🔵' },
};

let _UD_ITEMS = [];

async function _udAct(idx) {
  const it = _UD_ITEMS[idx];
  if (!it || !it.action) return;
  const a = it.action;
  // Неизвестный экран — сказать, а не молчать: немая кнопка выглядит сломанной.
  if (a.screen) { const go = _udScreens()[a.screen]; if (go) go(); else toast('⚠️ Раздел недоступен'); return; }
  if (!a.endpoint) return;
  const btn = document.getElementById('udBtn' + idx);
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const opts = { method: a.method || 'POST' };
    if (a.body) opts.body = JSON.stringify(a.body);
    const r = await api(a.endpoint, opts);
    toast('✅ ' + (r && r.summary ? String(r.summary).slice(0, 80)
                                  : (r && r.op_id ? 'Операция #' + r.op_id : 'Готово')));
    if (a.reload) _udLoad();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не получилось'));
    if (btn) { btn.disabled = false; btn.textContent = a.label; }
  }
}

function _udRenderAttention(d) {
  d = d || {};
  _UD_ITEMS = d.items || [];
  if (!_UD_ITEMS.length) {
    return '<div style="text-align:center;padding:44px 20px">' +
      '<div style="font-size:40px">✅</div>' +
      '<div style="font-weight:700;margin-top:10px">Всё в порядке</div>' +
      '<div style="color:var(--hint);font-size:var(--fs-md);margin-top:6px">' +
      'Никто не ждёт ответа дольше суток, сделки не стоят, упавших операций, ' +
      'мёртвых прокси и молчащих ботов нет.</div></div>';
  }
  const head = '<div style="font-size:var(--fs-md);color:var(--hint);margin-bottom:10px">' +
    (_UD_ITEMS.some(it => it.kind === 'promises_unavailable') ? 'Часть данных не подтверждена'
      : d.high ? `Срочного: <b style="color:var(--red,#ef4444)">${d.high}</b> из ${d.total}`
            : `Пунктов: ${d.total} — срочного нет`) + '</div>';

  // Деньги и техника — разные беды, и смотрят на них по-разному. Пока карточки
  // шли одной кучей, «ждут ответа» терялось между мёртвым прокси и карантином
  // аккаунта. Внутри групп порядок прежний — по важности.
  const money = new Set(['inbox_waiting', 'deals_stale', 'repeat_due', 'author_rate_unset',
    'promises_ours_overdue', 'promises_theirs_overdue', 'promises_unavailable', 'wishes_waiting',
    'junk_campaign', 'campaign_silent', 'orders_unpaid', 'reply_slow']);
  const parts = [[], []];
  _UD_ITEMS.forEach((it, i) => parts[money.has(it.kind) ? 0 : 1].push(i));
  // Имя функции передаём не ссылкой, а вызовом: ссылка-значение оставила бы
  // _udCard в первом открытии приложения у всех.
  const group = (title, idx) => idx.length
    ? '<div class="sec" style="margin:4px 0 8px">' + title + '</div>' + idx.map(function (i) { return _udCard(i); }).join('')
    : '';
  // Одна группа — заголовки не нужны: они бы делали вид, что есть вторая.
  if (!parts[0].length || !parts[1].length) return head + _UD_ITEMS.map((_, i) => _udCard(i)).join('');
  return head + group('💰 Деньги и клиенты', parts[0]) + group('🔧 Техника', parts[1]);
}

// Одна карточка по её номеру в _UD_ITEMS: номер нужен кнопке, потому что
// _udAct ищет действие по тому же номеру.
function _udCard(i) {
  const it = _UD_ITEMS[i];
  if (!it) return '';
  {
    const sev = _UD_SEV[it.severity] || _UD_SEV.info;
    const a = it.action;
    const btn = a
      ? `<button id="udBtn${i}" class="btn btn-s" onclick="_udAct(${i})" ` +
        'style="margin-top:10px;width:100%;font-size:var(--fs-md);padding:9px 6px">' +
        `${esc(a.label || 'Действие')}</button>`
      : '';
    return '<div style="background:var(--card,var(--bg-input));border-radius:14px;' +
      `padding:13px;margin-bottom:10px;border-left:3px solid ${sev.color}">` +
      '<div style="display:flex;align-items:flex-start;gap:8px">' +
      `<span style="font-size:var(--fs-base)">${sev.ico}</span>` +
      `<div style="flex:1;min-width:0"><div style="font-weight:700;font-size:var(--fs-base)">${esc(it.title)}</div>` +
      `<div style="color:var(--hint);font-size:var(--fs-sm);margin-top:4px;line-height:1.45">${esc(it.detail || '')}</div>` +
      '</div></div>' + btn + '</div>';
  }
}

// ── Вкладка «Аналитика» ─────────────────────────────────────────────────────
function _udNum(v) {
  return Number.isFinite(v) ? (typeof num === 'function' ? num(v) : String(v)) : '—';
}
function _udChip(ico, val, lbl, color) {
  return '<div style="flex:0 0 auto;min-width:88px;background:var(--card,var(--bg-input));' +
    'border-radius:12px;padding:10px 12px;text-align:center">' +
    `<div style="font-size:19px;font-weight:800;color:${color||'var(--fg)'}">${esc(String(val))}</div>` +
    `<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">${esc(ico+' '+lbl)}</div></div>`;
}
// Мини-спарклайн из массива чисел / [{value}].
function _udLine(series, color) {
  const vals = (series || []).map(p => typeof p === 'object' ? (p.value || 0) : (p || 0));
  if (vals.length < 2) return '<div class="empty-inline">Пока мало точек для графика: нужно хотя бы два дня данных</div>';
  const W = 300, H = 54, max = Math.max(1, ...vals), min = Math.min(...vals);
  const rng = (max - min) || 1;
  const pts = vals.map((v, i) => {
    const x = (i / (vals.length - 1)) * W;
    const y = H - 4 - ((v - min) / rng) * (H - 8);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(' ');
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" preserveAspectRatio="none">` +
    `<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="2" ` +
    `stroke-linejoin="round" stroke-linecap="round"/></svg>`;
}

function _udRenderAnalytics(d, rng) {
  d = d || {};
  const days = _udDays(rng || '7d');
  const g = d.growth_7d;
  const gcol = g > 0 ? 'var(--green,#3bb6a6)' : g < 0 ? 'var(--red,#ef4444)' : 'var(--fg)';
  const chips = '<div style="display:flex;gap:8px;overflow-x:auto;padding:2px 0 4px;' +
    '-ms-overflow-style:none;scrollbar-width:none">' +
    _udChip('👥', _udNum(d.total_subscribers), 'Аудитория ботов', 'var(--blue,#38bdf8)') +
    _udChip('📡', _udNum(d.total_channels), 'Каналы', 'var(--purple,#a78bfa)') +
    _udChip('📝', _udNum(d.total_posts), 'Записи постинга', 'var(--green,#3bb6a6)') +
    _udChip('📱', _udNum(d.total_accounts), 'Аккаунты', 'var(--orange,#f59e0b)') +
    _udChip('📈', (g > 0 ? '+' : '') + _udNum(g), 'Новая аудитория 7д', gcol) +
    '</div>';

  const card = (title, inner) => (typeof _ccCard === 'function')
    ? _ccCard(title, inner)
    : `<div style="background:var(--card,var(--bg-input));border-radius:14px;padding:14px;margin-bottom:12px">` +
      `<div style="font-weight:700;font-size:var(--fs-md);margin-bottom:10px">${esc(title)}</div>${inner}</div>`;

  const charts = card('📈 Динамика (' + days + ' дней)',
    '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:2px">Новые записи аудитории ботов</div>' +
    _udLine(d.subs_history, 'var(--blue,#38bdf8)') +
    '<div style="font-size:var(--fs-sm);color:var(--hint);margin:8px 0 2px">Записи операций</div>' +
    _udLine(d.views_history, 'var(--orange,#f59e0b)') +
    '<div style="font-size:var(--fs-sm);color:var(--hint);margin:8px 0 2px">Успешность операций, %</div>' +
    _udLine(d.engagement_history, 'var(--green,#3bb6a6)') + '<div class="li-sub">Дни без записей журнала показаны нулём.</div>');

  const tc = d.top_channels || [];
  const topCard = card('🏆 Топ каналов по записям журнала', tc.length
    ? tc.slice(0, 5).map((c, i) =>
        '<div style="display:flex;align-items:center;gap:8px;font-size:var(--fs-md);margin:5px 0">' +
        `<span style="color:var(--hint);width:16px">${i + 1}</span>` +
        `<span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">` +
        `${esc(c.name || c.username || c.title || '—')}</span>` +
        `<span style="font-weight:700">${_udNum(c.subscribers ?? c.value)}</span></div>`).join('')
    : '<div class="empty-inline">' + (d.total_channels === 0 ? 'Каналов пока нет. ' : 'Рейтинг не подтверждён журналом. ') +
      ((d.total_channels === 0 && typeof openChannels === 'function') ? '<span role="button" tabindex="0" style="color:var(--accent);cursor:pointer" onclick="openChannels()">Подключить канал ›</span>' : '') +
      '</div>');

  const acts = d.recent_activity || [];
  const actCard = card('🕑 Последние события', acts.length
    ? acts.slice(0, 8).map(a =>
        '<div style="display:flex;gap:8px;font-size:var(--fs-sm);margin:5px 0;color:var(--fg)">' +
        `<span style="flex:1;min-width:0">${esc(a.text || a.type || '—')}</span>` +
        (a.value != null ? `<span style="font-weight:700;color:var(--hint)">${esc(String(a.value))}</span>` : '') +
        '</div>').join('')
    : '<div style="color:var(--hint);font-size:var(--fs-sm)">За период событий не было</div>');

  // Пульс здоровья, SEO и гео сервер отдаёт в этом же ответе с самого начала,
  // но экран их не рисовал — данные приходили и выбрасывались.
  const h = d.account_health || {};
  const hTotal = (h.healthy || 0) + (h.at_risk || 0) + (h.quarantine || 0);
  const pulseCard = hTotal ? card('❤️ Пульс аккаунтов',
    '<div style="display:flex;gap:8px">' +
    _udChip('✅', _udNum(h.healthy), 'Здоровы', 'var(--green,#3bb6a6)') +
    _udChip('⚠️', _udNum(h.at_risk), 'Под риском', 'var(--orange,#f59e0b)') +
    _udChip('⛔', _udNum(h.quarantine), 'Карантин', 'var(--red,#ef4444)') +
    '</div>') : '';

  const seo = d.seo || {};
  const geo = d.geo || {};
  const extra = [];
  if (seo.tracked_keywords || seo.pending_suggestions) {
    extra.push(card('🔍 SEO',
      '<div style="display:flex;gap:8px">' +
      _udChip('🔑', _udNum(seo.tracked_keywords), 'Ключей', 'var(--blue,#38bdf8)') +
      _udChip('💡', _udNum(seo.pending_suggestions), 'Подсказок', 'var(--purple,#a78bfa)') +
      '</div>'));
  }
  if (geo.plans) {
    extra.push(card('🌍 География',
      '<div style="display:flex;gap:8px">' +
      _udChip('🗺', _udNum(geo.plans), 'Планов', 'var(--fg)') +
      _udChip('▶️', _udNum(geo.running), 'В работе', 'var(--orange,#f59e0b)') +
      _udChip('✅', _udNum(geo.done), 'Готово', 'var(--green,#3bb6a6)') +
      '</div>'));
  }

  // «Скопировать сводку» — цифры аналитики текстом, чтобы вставить в отчёт
  // или чат, не переписывая вручную. Как «📋 Отчёт» в воронке сделок.
  const copyBar = '<div style="margin:0 0 10px"><button class="btn btn-s" style="width:100%" ' +
    'onclick="udCopyAnalytics()">📋 Скопировать сводку</button></div>';

  return chips + copyBar + pulseCard + charts + topCard + extra.join('') + actCard;
}

// Текстовая сводка аналитики из последнего ответа — по валютам ничего не
// складываем, здесь только счётчики и топ каналов.
function udAnalyticsText(d, rng) {
  d = d || {};
  const days = _udDays(rng || '7d');
  const g = d.growth_7d;
  const lines = [
    '📈 Аналитика · ' + days + ' дней',
    '',
    '👥 Аудитория ботов: ' + _udNum(d.total_subscribers),
    '📡 Каналы: ' + _udNum(d.total_channels),
    '📝 Записи постинга: ' + _udNum(d.total_posts),
    '📱 Аккаунты: ' + _udNum(d.total_accounts),
    '📈 Новая аудитория 7д: ' + (g > 0 ? '+' : '') + _udNum(g),
  ];
  const h = d.account_health || {};
  if ((h.healthy || 0) + (h.at_risk || 0) + (h.quarantine || 0) > 0) {
    lines.push('', '❤️ Здоровье: ✅ ' + _udNum(h.healthy) + ' · ⚠️ ' + _udNum(h.at_risk) + ' · ⛔ ' + _udNum(h.quarantine));
  }
  const tc = d.top_channels || [];
  if (tc.length) {
    lines.push('', '🏆 Топ каналов по записям журнала:');
    tc.slice(0, 5).forEach(function (c, i) {
      lines.push((i + 1) + '. ' + (c.name || c.username || c.title || '—') + ' — ' + _udNum(c.subscribers ?? c.value));
    });
  }
  return lines.join('\n');
}

function udCopyAnalytics() {
  if (!_UD_ANALYTICS || _udTabCur !== 'analytics' || STACK.at(-1) !== 's-uni-dash' ||
      !_udCopyScope || _udCopyScope !== _editorAuth() || !TK || _udCopyScope.proof !== _deviceProof) {
    toast('⚠️ Сводка ещё не загружена'); return;
  }
  copyToClipboard(udAnalyticsText(_UD_ANALYTICS, _udRange()), '📋 Сводка аналитики скопирована');
}

// ── Вкладка «Все разделы» — запуск детальных экранов ────────────────────────
// ЕДИНЫЙ дашборд — только этот (openUnifiedDashboard). Ниже — НЕ дашборды, а
// детальные экраны (здоровье/стата/аналитика). Не добавлять сюда вторых
// «дашбордов»: метрики/аналитика уже во вкладке «📈 Аналитика» этого экрана.
const _UD_LAUNCH = [
  { fn: 'openHealth',            ico: '❤️', lbl: 'Здоровье аккаунтов' },
  { fn: 'openInfraHealth',      ico: '🩺', lbl: 'Здоровье инфраструктуры' },
  { fn: 'openAnalytics',        ico: '📊', lbl: 'Аналитика' },
  { fn: 'openAudienceAnalytics', ico: '👥', lbl: 'Аналитика аудитории' },
  { fn: 'openBotStats',         ico: '🤖', lbl: 'Статистика ботов' },
  { fn: 'openAdminStats',       ico: '🛠', lbl: 'Админ-статистика' },
  { fn: 'openContactStats',     ico: '📇', lbl: 'Статистика контактов' },
  { fn: 'openCmdCenter',        ico: '📟', lbl: 'Командный центр' },
];
function _udRenderMore() {
  const tiles = _UD_LAUNCH.filter(t => typeof window[t.fn] === 'function').map(t =>
    `<button type="button" onclick="${t.fn}()" style="cursor:pointer;background:var(--card,var(--bg-input));` +
    'border:0;border-radius:12px;padding:14px 10px;text-align:center;font:inherit;min-width:0">' +
    `<span aria-hidden="true" style="display:block;font-size:24px">${t.ico}</span>` +
    `<span style="display:block;font-size:var(--fs-sm);margin-top:6px;color:var(--fg);overflow-wrap:anywhere">${esc(t.lbl)}</span></button>`).join('');
  return '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:10px">' +
    'Все детальные дашборды и статистики — в одном месте:</div>' +
    `<div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px">${tiles}</div>`;
}

// ── Сводка: цифры за сутки и ряды по дням ─────────────────────────────
// Модуль analytics_dashboard считает это давно (аккаунты, операции, аудитория,
// здоровье, оценка выручки), но ни один экран его не открывал.
let DASH_METRIC = 'operations';
let DASH_DAYS = 30;

// Table is needed only when opening the historical dashboard. Keep it out of bootstrap.
function dashboardMetrics() {
  return {
  operations: {t:'Операции',  key:'total',      lbl:'операций за день',
               src:'журнал операций'},
  accounts:   {t:'Аккаунты',  key:'total',      lbl:'аккаунтов',
               src:'снимки здоровья аккаунтов'},
  audience:   {t:'Аудитория', key:'new_users',  lbl:'новых человек за день',
               src:'первое касание в ваших ботах'},
  health:     {t:'Здоровье',  key:'avg_health', lbl:'средний балл здоровья',
               src:'снимки здоровья аккаунтов'},
  };
}

// Метрика и период графика помнятся: владелец смотрит обычно одно и то же,
// а экран каждый раз открывался на «Операции · 30 дней».
function openDashboard() {
  push('s-dashboard');
  const p = loadFormPrefs('dash');
  if (dashboardMetrics()[p.metric]) DASH_METRIC = p.metric;
  if ([7,30,90].includes(Number(p.days))) DASH_DAYS = Number(p.days);
  _dashMarkChips();
  loadDashboard();
}
function _dashMarkChips() {
  document.querySelectorAll('#dashMetricChips .chip').forEach(c =>
    c.classList.toggle('on', (c.getAttribute('onclick')||'').includes("'"+DASH_METRIC+"'")));
  document.querySelectorAll('#dashDayChips .chip').forEach(c =>
    c.classList.toggle('on', (c.getAttribute('onclick')||'').includes('('+DASH_DAYS+',')));
}

async function loadDashboard() {
  txt('dashKpi', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/analytics/dashboard');
    const a = d.accounts||{}, o = d.operations_24h||{}, au = d.audience||{}, h = d.health||{};
    // Панель — первое, что видит владелец, и каждое её число отвечает на
    // вопрос «а какие именно?». Раньше это был просто текст: чтобы увидеть те
    // самые упавшие операции или забаненные аккаунты, надо было уйти в другой
    // раздел и повторить срез руками. Переходы существовали, панель ими не
    // пользовалась.
    const card = (val, lbl, color, go) =>
      `<div class="kpi-card${go?' tap-card':''}" style="min-width:64px;text-align:center"`
      + (go?` onclick="${go}" role="button" tabindex="0" aria-label="${lbl}: открыть"`:'')
      + `><div class="kpi-val"${color?` style="color:${color}"`:''}>${val}</div>`
      + `<div class="kpi-lbl">${lbl}${go?' ›':''}</div></div>`;
    let html = card(num(a.active||0)+' / '+num(a.total||0), 'Аккаунты в строю', '',
                    "healthGoAccounts('active')");
    // Бан и спам-блок были одной цифрой на два разных среза: открыть можно
    // только один из них, то есть честного перехода у такой плитки нет.
    if (a.banned) html += card(num(a.banned), 'Забанены', 'var(--red)',
                               "healthGoAccounts('banned')");
    if (a.spamblock) html += card(num(a.spamblock), 'Спамблок', 'var(--orange)',
                                  "healthGoAccounts('spamblock')");
    html += card(num(o.total||0), 'Операций за сутки', '', "opsGo(null)");
    if (o.failed) html += card(num(o.failed), 'С ошибкой', 'var(--red)', "opsGo('failed')");
    if (o.running) html += card(num(o.running), 'Сейчас в работе', 'var(--blue)', "opsGo('running')");
    html += card(num(au.total_users||0), 'Аудитория', '', "openNewUsers()");
    html += card('+'+num(au.new_7d||0), 'За неделю', 'var(--green)', "openNewUsers()");
    html += card(h.avg_trust != null ? String(h.avg_trust).replace('.',',') : '—', 'Средний траст', '',
                 "openHealth()");
    if (h.accounts_at_risk) html += card(num(h.accounts_at_risk), 'Под риском', 'var(--orange)',
                                         "openHealth()");
    txt('dashKpi', html);
  } catch(e) {
    // Нули вместо цифр — утверждение, которого мы не проверяли.
    txt('dashKpi', errHtml(errRu(e), 'loadDashboard()'));
  }
  loadDashboardSeries();
}

async function loadDashboardSeries() {
  const metrics = dashboardMetrics();
  const meta = metrics[DASH_METRIC] || metrics.operations;
  txt('dashSeriesNote', 'Источник: ' + meta.src + ' · ' + meta.lbl);
  const box = document.getElementById('dashSeriesEmpty');
  const cv = document.getElementById('dashChart');
  if (box) { box.style.display = 'block'; box.textContent = 'Считаю…'; }
  if (cv) cv.style.display = 'none';
  try {
    const d = await api('/api/miniapp/analytics/historical?metric=' + encodeURIComponent(DASH_METRIC)
                        + '&days=' + DASH_DAYS);
    const rows = d.data || [];
    const pts = rows.map(r => ({ date: r.date, value: Number(r[meta.key] || 0) }));
    if (!pts.length) {
      // Пусто по-разному: за период замеров нет — это не поломка и не ноль.
      if (box) { box.textContent = 'За выбранный период записей нет.'; box.style.display = 'block'; }
      txt('dashSeriesSum', '');
      return;
    }
    if (box) box.style.display = 'none';
    dashDrawChart(pts);
    const sum = pts.reduce((s,p)=>s+p.value, 0);
    const last = pts[pts.length-1];
    txt('dashSeriesSum', DASH_METRIC === 'health'
      ? `Последний замер: ${last.value} · дней с замерами: ${num(pts.length)}`
      : `Всего за период: ${num(Math.round(sum))} · дней с записями: ${num(pts.length)}`);
  } catch(e) {
    // Ошибку — в слот пустого состояния, а не во всю обёртку: обёртка держит
    // canvas, и после её перезаписи «Повторить» находило null и график
    // пропадал до перезапуска приложения.
    if (cv) cv.style.display = 'none';
    if (box) { box.style.display = 'block'; box.innerHTML = errHtml(errRu(e), 'loadDashboardSeries()'); }
    txt('dashSeriesSum', '');
  }
}

// Простой линейный график по дням. Без библиотеки: одна метрика, один ряд.
function dashDrawChart(pts) {
  const canvas = document.getElementById('dashChart');
  if (!canvas) return;
  canvas.style.display = 'block';
  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.parentElement.getBoundingClientRect();
  const W = rect.width - 24, H = 150;
  canvas.width = W * dpr; canvas.height = H * dpr;
  canvas.style.width = W + 'px'; canvas.style.height = H + 'px';
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, W, H);
  const vals = pts.map(p => p.value);
  const max = Math.max(...vals, 1), min = Math.min(...vals, 0);
  const span = (max - min) || 1;
  const x = i => pts.length > 1 ? (i / (pts.length - 1)) * (W - 30) + 20 : W / 2;
  const y = v => H - 22 - ((v - min) / span) * (H - 40);
  // Ось: минимум и максимум подписаны, иначе линия — украшение без масштаба.
  ctx.strokeStyle = 'rgba(128,128,128,.25)'; ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(20, y(max)); ctx.lineTo(W - 6, y(max));
  ctx.moveTo(20, y(min)); ctx.lineTo(W - 6, y(min)); ctx.stroke();
  ctx.fillStyle = 'rgba(128,128,128,.85)'; ctx.font = '10px -apple-system, sans-serif';
  ctx.fillText(String(max), 0, y(max) + 3);
  ctx.fillText(String(min), 0, y(min) + 3);
  ctx.beginPath(); ctx.strokeStyle = (getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#4a98ea'); ctx.lineWidth = 2;
  pts.forEach((p, i) => { i ? ctx.lineTo(x(i), y(p.value)) : ctx.moveTo(x(i), y(p.value)); });
  ctx.stroke();
  ctx.fillStyle = (getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#4a98ea');
  pts.forEach((p, i) => { ctx.beginPath(); ctx.arc(x(i), y(p.value), 2.5, 0, 6.3); ctx.fill(); });
  // Крайние даты — чтобы график читался без легенды.
  const shortDate = s => String(s || '').slice(5).split('-').reverse().join('.');
  ctx.fillStyle = 'rgba(128,128,128,.85)';
  ctx.fillText(shortDate(pts[0].date), 14, H - 5);
  if (pts.length > 1) {
    const t = shortDate(pts[pts.length-1].date);
    ctx.fillText(t, W - 6 - ctx.measureText(t).width, H - 5);
  }
}

// ── Сводка: цифры за сутки и ряды по дням ───────────────────────
function dashSetMetric(m, el) {
  DASH_METRIC = m;
  saveFormPrefs('dash', {metric: m});
  document.querySelectorAll('#dashMetricChips .chip').forEach(c=>c.classList.remove('on'));
  if (el) el.classList.add('on');
  loadDashboardSeries();
}

function dashSetDays(n, el) {
  DASH_DAYS = n;
  saveFormPrefs('dash', {days: n});
  document.querySelectorAll('#dashDayChips .chip').forEach(c=>c.classList.remove('on'));
  if (el) el.classList.add('on');
  loadDashboardSeries();
}

