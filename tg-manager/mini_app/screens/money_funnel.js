// Воронка денег: охват → подписка → ответ → покупка, по кампаниям.
//
// Аналитика продукта мерила систему (отправлено, живых аккаунтов), а не
// деньги. Сервер (services/money_funnel.py) сводит доставки рассылок, подписки
// на ботов, ответы со всех каналов и оплаченные заказы ботов-продавцов, и
// приписывает каждое событие ПОСЛЕДНЕЙ кампании, написавшей человеку в окне
// 30 дней. Расход вводит владелец — цену аккаунтов и прокси система не знает;
// из него считается стоимость лида (лид = ответил) и окупаемость.

let _mfDays = 30;
let _mfRows = [];
const MF_PERIODS = [[7, '7 дней'], [30, '30 дней'], [90, '90 дней']];


function _mfMoney(list) {
  // Суммы в разных валютах не складываем: «итого» из рублей с долларами было
  // бы красивым и неверным.
  if (!list || !list.length) return '—';
  return list.map(function (r) {
    const v = r.total_cents != null ? r.total_cents / 100 : r.amount;
    return num(Math.round(v)) + ' ' + esc(r.currency || '');
  }).join(' + ');
}

function _mfMain(v, list, money) {
  // Итог в основной валюте владельца, когда пересчёт возможен; иначе — по
  // валютам без сложения.
  if (v == null || !list || list.length < 2) return _mfMoney(list);
  return num(Math.round(v)) + ' ' + esc((money && money.symbol) || '');
}

function _mfPct(v) {
  return v == null ? '—' : (Math.round(v * 1000) / 10) + '%';
}

// Период запоминается: вход из меню всегда открывал «30 дней», и владелец,
// смотрящий квартал, переключал его каждый раз заново.
function _mfPickDays(days) {
  const ok = d => MF_PERIODS.some(p => p[0] === d);
  const d = Number(days);
  if (ok(d)) {
    if (typeof saveFormPrefs === 'function') saveFormPrefs('money_funnel', {days: d});
    return d;
  }
  const saved = Number(((typeof loadFormPrefs === 'function' && loadFormPrefs('money_funnel')) || {}).days);
  return ok(saved) ? saved : (_mfDays || 30);
}

function _mfScreen() {
  const current = document.getElementById('s-moneyfunnel');
  if (current) return current;
  const screen = _mountClassicScreen('s-moneyfunnel', '👤 CRM', () => openMoneyFunnel(_mfDays), {tabs:'money'});
  if (typeof _renderModuleTabs === 'function') _renderModuleTabs();
  return screen;
}

async function openMoneyFunnel(days) {
  _mfDays = _mfPickDays(days);
  _mfScreen();
  push('s-moneyfunnel');
  const body = document.getElementById('s-moneyfunnel-body');
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/money_funnel?days=' + _mfDays);
    _mfRows = d.campaigns || [];
    let out = '<div class="seg u-m-8-16">' + MF_PERIODS.map(function (p) {
      return '<div class="seg-opt' + (p[0] === _mfDays ? ' on' : '') + '" role="button" tabindex="0" ' +
        'onclick="openMoneyFunnel(' + p[0] + ')">' + p[1] + '</div>';
    }).join('') + '</div>';

    const steps = d.steps || [];
    const top = steps.length ? (steps[0].count || 0) : 0;
    out += '<div style="margin:4px 16px 0">';
    out += steps.map(function (s) {
      const w = top ? Math.max(4, Math.round((s.count || 0) / top * 100)) : 4;
      return '<div class="u-mb-8">' +
        '<div class="u-jc-space-between u-text-sm" style="display:flex">' +
          '<span>' + esc(s.label) + '</span>' +
          '<span><b>' + num(s.count || 0) + '</b>' + (s.rate != null ? ' · ' + _mfPct(s.rate) : '') + '</span></div>' +
        '<div class="u-mt-3" style="height:8px;background:var(--bg2);border-radius:4px">' +
          '<div style="height:8px;width:' + w + '%;background:var(--accent,#3b82f6);border-radius:4px"></div></div>' +
        '</div>';
    }).join('');
    out += '</div>';
    out += '<div class="kpi" style="padding:0 16px">' +
      '<div class="kpi-card"><div class="kpi-val">' + _mfMain(d.revenue_main, d.revenue, d.money) + '</div><div class="kpi-lbl">Выручка</div></div>' +
      '<div class="kpi-card"><div class="kpi-val">' + _mfMain(d.spend_main, d.spend, d.money) + '</div><div class="kpi-lbl">Расход</div></div>' +
      '<div class="kpi-card"><div class="kpi-val">' + (d.cost_per_lead != null ? num(Math.round(d.cost_per_lead)) : '—') +
        '</div><div class="kpi-lbl">Цена лида</div></div></div>';

    if (!_mfRows.length) {
      out += empty('💰', 'Данных за период нет',
        'Воронка строится по личным рассылкам: кому доставлено, кто подписался на бота, ответил и купил у бота-продавца.',
        {label: '✉️ К рассылкам', fn: "goTab('broadcasts')"});
      body.innerHTML = out;
      return;
    }
    out += '<div class="sec-row"><div class="sec">По кампаниям</div>' +
      '<span class="sec-btn" onclick="mfExportCsv()" role="button" tabindex="0">⬇️ CSV</span></div>' +
      '<div class="lst u-m-0-16">';
    out += _mfRows.map(function (r, i) {
      const s = r.steps || {};
      let sig = '';
      if (r.vs_best) {
        if (r.vs_best.best) sig = '<span class="u-c-green">🏆 лучшая по ответам</span>';
        else if (r.vs_best.significant) sig = '<span class="u-c-red">хуже лучшей — разница значима (95%)</span>';
        else if (r.vs_best.enough_data) sig = '<span class="u-c-hint">разница с лучшей — в пределах случайности</span>';
        else sig = '<span class="u-c-hint">мало данных для сравнения</span>';
      }
      const isReal = r.campaign_id !== 0;
      return '<div class="row" style="display:block">' +
        '<div class="row-body"><div class="row-name">' + esc(r.name) + '</div>' +
          '<div class="row-val">' + _mfMoney(r.revenue) + '</div></div>' +
        '<div class="u-text-sm u-mt-4 u-lh-1_5">' +
          (isReal ? '📨 ' + num(s.reached || 0) + ' → ' : '') +
          '🤖 ' + num(s.subscribed || 0) + ' → 💬 ' + num(s.replied || 0) + ' → 🛒 ' + num(s.bought || 0) +
          (isReal && r.rates ? ' · ответили ' + _mfPct(r.rates.replied) : '') + '</div>' +
        (isReal ? '<div class="u-text-sm u-c-hint u-mt-2">' +
          'Расход: ' + (r.spend ? num(r.spend.amount) + ' ' + esc(r.spend.currency || '') : 'не указан') +
          (r.cost_per_lead != null ? ' · лид ' + num(Math.round(r.cost_per_lead)) : '') +
          (r.cost_per_buyer != null ? ' · покупатель ' + num(Math.round(r.cost_per_buyer)) : '') +
          (r.romi != null ? ' · окупаемость ' + Math.round(r.romi * 100) + '%' : '') +
          '</div>' +
          '<button class="btn btn-s" style="margin-top:6px;font-size:var(--ui-fs-sm)" onclick="mfEditSpend(' + i + ')">✏️ Указать расход</button>' : '') +
        (sig ? '<div class="u-text-xs u-mt-2">' + sig + '</div>' : '') +
      '</div>';
    }).join('');
    out += '</div>';
    out += '<div class="u-text-xs u-c-hint u-lh-1_45" style="margin:8px 16px 20px">' +
      'Событие засчитывается последней кампании, написавшей человеку не раньше чем за ' + num(d.window_days || 30) +
      ' дней до него. Лид — человек, который ответил. «Без рассылки» — подписки, ответы и покупки людей, которым кампании не писали.</div>';
    body.innerHTML = out;
  } catch (e) {
    body.innerHTML = errHtml(errRu(e), 'openMoneyFunnel(' + _mfDays + ')');
  }
}

async function mfEditSpend(i) {
  const r = _mfRows[i];
  if (!r || !r.campaign_id) return;
  const cur = r.spend ? r.spend.amount : '';
  const v = await askPrompt('Расход на «' + r.name + '», ₽',
    {type: 'number', value: cur === '' ? '' : String(cur), placeholder: 'например, 15000'});
  if (v === null || v === undefined || String(v).trim() === '') return;
  const amount = Number(String(v).replace(',', '.').replace(/\s/g, ''));
  if (!isFinite(amount) || amount < 0) { toast('Введите сумму числом'); return; }
  try {
    await api('/api/miniapp/money_funnel/spend', {method: 'POST',
      body: JSON.stringify({campaign_id: r.campaign_id, amount: amount,
                            currency: (r.spend && r.spend.currency) || 'RUB'})});
    toast('✅ Расход сохранён');
    openMoneyFunnel(_mfDays);
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось сохранить'));
  }
}

// Таблица кампаний в CSV — для отчёта и сведения с расходами вне продукта.
// Деньги по валютам не складываем, как и на экране: каждая валюта — своя
// запись в ячейке.
function _mfCsvMoney(list) {
  return (list || []).map(function (r) {
    const v = r.total_cents != null ? r.total_cents / 100 : r.amount;
    return Math.round(v) + ' ' + (r.currency || '');
  }).join(' + ');
}

function mfCsv(rows, days) {
  const q = v => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
  const head = ['Кампания', 'Доставлено', 'Подписались', 'Ответили', 'Купили', 'Выручка',
                'Расход', 'Цена лида', 'Окупаемость, %'];
  const lines = [q('Воронка денег за ' + days + ' дней'), head.map(q).join(';')];
  for (const r of rows || []) {
    const s = r.steps || {};
    const real = r.campaign_id !== 0;
    lines.push([
      r.name, real ? (s.reached || 0) : '', s.subscribed || 0, s.replied || 0, s.bought || 0,
      _mfCsvMoney(r.revenue),
      r.spend ? r.spend.amount + ' ' + (r.spend.currency || '') : '',
      r.cost_per_lead != null ? Math.round(r.cost_per_lead) : '',
      r.romi != null ? Math.round(r.romi * 100) : '',
    ].map(q).join(';'));
  }
  return lines.join('\r\n');
}

function mfExportCsv() {
  if (!_mfRows.length) { toast('Нечего выгружать'); return; }
  const blob = new Blob(['\ufeff' + mfCsv(_mfRows, _mfDays)], {type: 'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'voronka-deneg-' + _mfDays + 'd.csv';
  document.body.appendChild(a);
  a.click();
  setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 0);
  toast('⬇️ Таблица выгружена');
}
