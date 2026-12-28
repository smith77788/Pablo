// Когорты и LTV: сколько в итоге приносит привлечённый человек и откуда
// приходят самые доходные.
//
// Сервер (services/cohorts.py) ставит человека в когорту по первому касанию с
// владельцем (подписка на бота, доставленная рассылка, сам написал на
// аккаунт) и по каждому периоду от прихода считает долю активных, долю
// купивших и накопленную выручку на человека. Выручка пересчитана в основную
// валюту владельца (services/owner_currency.py); сумма в валюте без курса не
// прячется — экран показывает её отдельно.

let _coGrain = 'month';
let _coMetric = 'ltv';
let _coData = null, _coRev = 0;
let _msData = null, _msPending = null;
const CO_METRICS = [['ltv', 'LTV'], ['active', 'Активны'], ['buyers', 'Покупали']];

// strip — полоска вкладок модуля (только у экрана когорт: он вкладка «CRM»).
function _coScreen(id, title, refresh, strip) {
  let el = document.getElementById(id);
  if (el) return el;
  el = document.createElement('div');
  el.className = 'screen';
  el.id = id;
  el.innerHTML = `<div class="hdr">
    <button class="back" onclick="back()" aria-label="Назад">←</button>
    <div class="hdr-title">${title}</div>
    ${refresh ? `<button class="icon-btn" aria-label="Обновить" onclick="${refresh}">🔄</button>` : ''}
    </div>${strip || ''}<div class="sb"><div id="${id}-body"></div></div>`;
  document.body.appendChild(el);
  // Экран рождается после загрузки страницы: общий рендер вкладок его не видел.
  if (typeof _renderModuleTabs === 'function') _renderModuleTabs();
  return el;
}

function _coMoney(v, sym) {
  if (v == null) return '—';
  const r = Math.abs(v) >= 100 ? Math.round(v) : Math.round(v * 100) / 100;
  return num(r) + ' ' + esc(sym || '');
}

function _coPct(v) {
  return v == null ? '—' : (Math.round(v * 1000) / 10) + '%';
}

function _coCell(v, max) {
  if (v == null) return '<td style="color:var(--hint);text-align:center">·</td>';
  const sym = (_coData && _coData.money && _coData.money.symbol) || '';
  const txt = _coMetric === 'ltv' ? _coMoney(v, sym) : _coPct(v);
  const a = max > 0 ? Math.min(1, v / max) : 0;
  return '<td style="text-align:center;padding:6px 4px;white-space:nowrap;' +
    'background:rgba(59,130,246,' + (0.08 + a * 0.5).toFixed(2) + ')">' + txt + '</td>';
}

function coSetMetric(m) {
  _coMetric = m;
  saveFormPrefs('cohorts', {metric: m});
  _coRender();
}

function _coRender() {
  const body = document.getElementById('s-cohorts-body');
  const d = _coData;
  if (!body || !d) return;
  const sym = (d.money && d.money.symbol) || '';
  const t = d.totals || {};
  let out = '<div style="margin:8px 16px">' + UI.segmented([
    {value:'month', label:'По месяцам'}, {value:'week', label:'По неделям'},
  ], _coGrain, 'openCohorts') + UI.stats([
    {label:'LTV на человека', value:_coMoney(t.ltv, sym)},
    {label:'Купили', value:_coPct(t.paying_share)},
    {label:'На покупателя', value:_coMoney(t.arppu, sym)},
  ]) + '</div>';
  out += '<div style="margin:2px 16px 0;font-size:var(--fs-sm);color:var(--hint)">' +
    num(t.people || 0) + ' человек пришли за период · ' + num(t.buyers || 0) + ' купили · выручка ' +
    _coMoney(t.revenue, sym) + '</div>';

  (d.unconverted || []).forEach(function (u) {
    out += '<div class="card" style="margin:8px 16px;font-size:var(--fs-sm);border-left:3px solid var(--orange,#f59e0b)">' +
      '⚠️ ' + num(Math.round(u.amount)) + ' ' + esc(u.currency) + ' не пересчитано: нет курса. ' +
      '<span style="color:var(--accent,#3b82f6);cursor:pointer" role="button" tabindex="0" ' +
      'onclick="openMoneySettings()">Указать курс</span></div>';
  });

  if (!t.people) {
    out += empty('📈', 'Пока некого считать',
      'Людей группируют по периоду первого касания.',
      {label: '🤖 К ботам', fn: "goTab('bots')"});
    body.innerHTML = out;
    return;
  }

  // Кривая LTV: сколько в среднем приносит человек к N-му периоду.
  const curve = d.ltv_curve || [];
  const cmax = Math.max.apply(null, curve.map(function (v) { return v || 0; }).concat([0]));
  out += '<div class="sec">Как растёт LTV</div><div style="margin:0 16px">';
  out += curve.map(function (v, k) {
    if (v == null) return '';
    const w = cmax ? Math.max(3, Math.round(v / cmax * 100)) : 3;
    return '<div style="display:flex;align-items:center;gap:8px;margin-bottom:5px;font-size:var(--fs-sm)">' +
      '<span style="width:64px;color:var(--hint)">' + (k === 0 ? 'приход' : '+' + k + (_coGrain === 'week' ? ' нед' : ' мес')) + '</span>' +
      '<div class="mf-bar" style="flex:1;height:8px;background:var(--bg2);border-radius:4px">' +
        '<div class="mf-fill" style="height:8px;width:' + w + '%;background:var(--accent,#3b82f6);border-radius:4px"></div></div>' +
      '<span style="width:76px;text-align:right"><b>' + _coMoney(v, sym) + '</b></span></div>';
  }).join('');
  out += '</div>';

  // Таблица когорт.
  out += '<div class="sec">Когорты</div><div style="margin:0 16px 8px">'
    + UI.segmented(CO_METRICS.map(([value,label]) => ({value,label})), _coMetric, 'coSetMetric') + '</div>';
  const rows = d.cohorts || [];
  let max = 0;
  rows.forEach(function (c) {
    (c[_coMetric] || []).forEach(function (v) { if (v != null && v > max) max = v; });
  });
  out += '<div class="co-table" style="margin:0 16px;overflow-x:auto;-webkit-overflow-scrolling:touch">' +
    '<table style="border-collapse:collapse;font-size:var(--fs-sm);min-width:100%">' +
    '<thead><tr><th style="text-align:left;padding:4px 6px">Пришли</th><th style="padding:4px">Людей</th>';
  for (let k = 0; k < (d.periods || 0); k++) {
    out += '<th style="padding:4px;color:var(--hint);font-weight:500">' + (k === 0 ? '0' : '+' + k) + '</th>';
  }
  out += '</tr></thead><tbody>';
  out += rows.map(function (c) {
    return '<tr><td style="padding:6px;white-space:nowrap">' + esc(c.label) + '</td>' +
      '<td style="text-align:center">' + num(c.size) + '</td>' +
      (c[_coMetric] || []).map(function (v) { return _coCell(v, max); }).join('') + '</tr>';
  }).join('');
  out += '</tbody></table></div>';
  out += '<div style="margin:8px 16px 0"><button class="btn btn-s" style="width:100%" onclick="coExportCsv()">⬇️ Выгрузить таблицу (CSV)</button></div>';
  out += '<div style="margin:6px 16px 0">' +
    (_coMetric === 'ltv' ? 'Накопленная выручка на одного человека когорты к этому периоду.'
      : _coMetric === 'active' ? 'Доля когорты, которая в этом периоде написала или купила.'
      : 'Доля когорты, купившая в этом периоде.') +
    ' 0 — ' + (_coGrain === 'week' ? 'неделя' : 'месяц') + ' прихода.</div>';

  // LTV по источникам.
  const src = d.sources || [];
  out += '<div class="sec">LTV по источникам</div><div class="lst" style="margin:0 16px">';
  out += src.map(function (s) {
    return '<div class="row" style="display:block">' +
      '<div class="row-body"><div class="row-name">' + esc(s.label) + '</div>' +
        '<div class="row-val">' + _coMoney(s.ltv, sym) + '</div></div>' +
      '<div style="font-size:var(--fs-sm);margin-top:4px;color:var(--hint);line-height:1.5">' +
        num(s.people) + ' чел. · купили ' + _coPct(s.paying_share) +
        ' · выручка ' + _coMoney(s.revenue, sym) +
        (s.arppu != null ? ' · на покупателя ' + _coMoney(s.arppu, sym) : '') +
        (s.median_days_to_buy != null ? ' · до покупки ~' + num(s.median_days_to_buy) + ' дн.' : '') +
      '</div></div>';
  }).join('');
  out += '</div>';
  out += '<div style="margin:8px 16px 20px">' +
    'Источник — первое касание. LTV — оплаченные заказы ботов на человека ' +
    'в валюте ' + esc((d.money && d.money.currency) || '') + '. ' +
    'Курс: ' + (d.money && d.money.rates_at ? 'ЦБ РФ на ' + esc(String(d.money.rates_at).slice(0, 10)) : 'ЦБ РФ недоступен, только ручные курсы') +
    (d.money && d.money.manual_rates && Object.keys(d.money.manual_rates).length ? ', есть ваши курсы' : '') + '.</div>';
  body.innerHTML = out;
}

async function openCohorts(grain) {
  // Шаг и показатель помнятся между заходами, а не только до перезагрузки.
  const pref = loadFormPrefs('cohorts');
  if (grain === undefined) grain = pref.grain;
  if (CO_METRICS.some(function (m) { return m[0] === pref.metric; })) _coMetric = pref.metric;
  _coGrain = grain === 'week' ? 'week' : (grain === 'month' ? 'month' : _coGrain);
  saveFormPrefs('cohorts', {grain: _coGrain});
  const el = _coScreen('s-cohorts', '👤 CRM', 'openCohorts(_coGrain)',
    '<div class="filter-chips mod-tabs" data-module="crm" data-tab="cohorts" role="tablist" aria-label="Вкладки модуля «CRM»"></div>');
  if (!el.querySelector('.co-cur')) {
    const btn = document.createElement('div');
    btn.className = 'icon-btn co-cur';
    btn.setAttribute('role', 'button');
    btn.setAttribute('tabindex', '0');
    btn.setAttribute('aria-label', 'Валюта отчётов');
    btn.textContent = '💱';
    btn.onclick = function () { openMoneySettings(); };
    el.querySelector('.hdr').appendChild(btn);
  }
  push('s-cohorts');
  try { crmAct('look', 's-cohorts'); } catch (e) { /* облик CRM — украшение, экран работает и без него */ }
  await _coLoad();
}

async function _coLoad() {
  const body = document.getElementById('s-cohorts-body');
  if (!body) return;
  const rev = ++_coRev;
  _coData = null;
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/cohorts?grain=' + _coGrain);
    if (rev !== _coRev) return;
    _coData = d;
    _coRender();
  } catch (e) {
    if (rev === _coRev) body.innerHTML = errHtml(errRu(e), 'openCohorts(_coGrain)');
  }
}

async function openMoneySettings() {
  _coScreen('s-moneyset', '💱 Валюта отчётов', '');
  push('s-moneyset');
  const state = _msData = {drafts: new Map()};
  txt('s-moneyset-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    if (_msPending) await _msPending.catch(() => {});
    if (state !== _msData) return;
    const d = await api('/api/miniapp/money_settings');
    if (state !== _msData) return;
    if (!d?.choices?.includes(d.currency)) throw new Error('Нет данных о валюте');
    state.base = d;
    state.cur = d.currency;
    state.drafts.set(d.currency, d.manual_rates || {});
    _msRender();
  } catch (e) {
    if (state === _msData) txt('s-moneyset-body', errHtml(errRu(e), 'openMoneySettings()'));
  }
}

// В выпадашке стояли голые коды «KZT», «UZS», «BYN» — их помнит не каждый.
// Ключи — services/owner_currency.MAIN_CURRENCIES.
const MS_CUR_NAME = {
  RUB: 'рубль', USD: 'доллар', EUR: 'евро', KZT: 'тенге', UAH: 'гривна',
  BYN: 'бел. рубль', UZS: 'сум', TRY: 'лира', GBP: 'фунт', CNY: 'юань',
};
function _msCurLabel(c) { return MS_CUR_NAME[c] ? c + ' — ' + MS_CUR_NAME[c] : c; }

function _msRender() {
  const {base, cur: main, drafts} = _msData;
  const manual = drafts.get(main) || {};
  const rates = main === base.currency ? base.effective_rates || {} : {};
  const codes = [...new Set([...base.choices, ...Object.keys(manual), 'XTR'])].filter(c => c !== main);
  const opts = base.choices.map(c => `<option${c === main ? ' selected' : ''} value="${esc(c)}">${esc(_msCurLabel(c))}</option>`).join('');
  const rows = codes.map(c => `<label class="row"><span>${c === 'XTR' ? '⭐ Звезда' : esc(c)}</span>
    <input class="inp ms-rate" data-cur="${esc(c)}" inputmode="decimal" style="width:60%;min-height:44px"
    aria-label="Курс ${esc(c)} в ${esc(main)}" placeholder="${esc(rates[c] ?? 'Авто')}"
    value="${esc(String(manual[c] ?? ''))}"></label>`).join('');
  txt('s-moneyset-body', `<form style="margin:0 16px" onsubmit="event.preventDefault();msSave()">
    <fieldset id="ms-fields" style="border:0;margin:0;padding:0;min-width:0">
      <label for="ms-cur">Валюта отчётов</label>
      <select id="ms-cur" class="inp" style="width:100%;min-height:44px" onchange="msChangeMain(this.value)">${opts}</select>
      <p class="hint">За единицу в ${esc(main)}. Пусто: авто, если курс есть.</p>
      ${main !== base.currency ? '<p class="hint">Сохранятся курсы только новой валюты.</p>' : ''}
      <div class="lst">${rows}</div>
      <button class="btn btn-p" style="width:100%;margin-top:8px">Сохранить</button>
    </fieldset><div id="ms-status" role="status" class="hint"></div></form>`);
}
function _msInputs() {
  return Object.fromEntries(Array.from(document.querySelectorAll('#s-moneyset .ms-rate'),
    inp => [inp.dataset.cur, inp.value]));
}
function msChangeMain(v) {
  const state = _msData;
  if (_msPending || !state?.base?.choices.includes(v) || v === state.cur) return;
  state.drafts.set(state.cur, _msInputs());
  state.cur = v;
  _msRender();
  document.getElementById('ms-cur').focus();
}
async function msSave() {
  const state = _msData;
  if (_msPending || !state?.base) return;
  const fields = document.getElementById('ms-fields');
  const rates = {};
  for (const [code, input] of Object.entries(_msInputs())) {
    const v = input.trim().replace(',', '.').replace(/\s/g, '');
    if (!v) continue;
    const n = Number(v);
    if (!/^[\d.e+-]+$/i.test(v) || !(n > 0 && n < 1e9)) {
      txt('ms-status', 'Неверный курс ' + esc(code) + '.');
      fields.querySelector('[data-cur="' + CSS.escape(code) + '"]')?.focus();
      return;
    }
    rates[code] = n;
  }
  fields.disabled = true;
  txt('ms-status', 'Сохранение…');
  const currency = state.cur;
  const request = _msPending = api('/api/miniapp/money_settings', {method:'POST',
    body:JSON.stringify({currency, manual_rates:rates})});
  try {
    const result = await request;
    if (!result?.ok || result.currency !== currency) throw new Error('Сохранение не подтверждено');
    if (state !== _msData || STACK.at(-1) !== 's-moneyset') return;
    toast('✅ Валюта отчётов: ' + currency);
    back();
    if (STACK.at(-1) === 's-cohorts') _coLoad();
  } catch (e) {
    if (state === _msData) txt('ms-status', esc(errRu(e, 'Не удалось сохранить')));
  } finally {
    _msPending = null;
    fields.disabled = false;
  }
}

// Таблица когорт в CSV — для своей отчётности или таблицы инвестору. Раньше
// цифры можно было только переписать с экрана. Все три показателя сразу:
// LTV в деньгах, «Активны» и «Покупали» — в процентах.
function coCsv(d, grain) {
  const periods = Number((d && d.periods) || 0);
  const head = ['Пришли', 'Людей', 'Показатель'];
  for (let k = 0; k < periods; k++) head.push(k === 0 ? (grain === 'week' ? 'Неделя прихода' : 'Месяц прихода') : '+' + k);
  const lines = [head];
  const names = {ltv: 'Выручка на человека, ' + ((d.money && d.money.currency) || ''), active: 'Активны, %', buyers: 'Покупали, %'};
  (d.cohorts || []).forEach(function (c) {
    CO_METRICS.forEach(function (m) {
      const vals = (c[m[0]] || []).map(function (v) {
        if (v == null) return '';
        return m[0] === 'ltv' ? String(Math.round(Number(v) * 100) / 100) : String(Math.round(Number(v) * 1000) / 10);
      });
      lines.push([c.label, c.size, names[m[0]]].concat(vals));
    });
  });
  return lines.map(function (r) {
    return r.map(function (c) { return '"' + String(c == null ? '' : c).replace(/"/g, '""') + '"'; }).join(',');
  }).join('\n');
}

function coExportCsv() {
  if (!_coData || !(_coData.cohorts || []).length) { toast('Выгружать пока нечего'); return; }
  try {
    const blob = new Blob(['\ufeff' + coCsv(_coData, _coGrain)], {type: 'text/csv;charset=utf-8'});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'cohorts_' + _coGrain + '_' + new Date().toISOString().slice(0, 10) + '.csv';
    a.click();
    URL.revokeObjectURL(a.href);
    toast('⬇️ Выгружено когорт: ' + _coData.cohorts.length);
  } catch (e) {
    toast('⚠️ Не удалось выгрузить');
  }
}
