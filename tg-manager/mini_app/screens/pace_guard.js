// «Темп и состояние» — вкладка модуля «Защита аккаунтов» (SCREEN_MODULES.shield).
// Сверху — состояние каждого аккаунта прямо сейчас (в строю / пауза до … и
// почему / спам-блок / бан / занят), ниже — предохранитель темпа: профиль и
// лимиты по видам действий (интервал, в час, в сутки). Сервер:
// services/mini_app_pace.py, лимиты держит services/pace_guard.py на двери к
// Telegram. Жалобы и Strike сюда не входят.

let PACE_DATA = null;
let PACE_FILTER = '';

function _pgScreen() {
  let el = document.getElementById('s-pace');
  if (el) return el;
  el = document.createElement('div');
  el.className = 'screen';
  el.id = 's-pace';
  el.innerHTML =
    '<div class="hdr">' +
      '<div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>' +
      '<div class="hdr-title">🛡 Защита аккаунтов</div>' +
    '</div>' +
    '<div class="filter-chips mod-tabs" data-module="shield" data-tab="pace" role="tablist" aria-label="Вкладки модуля «Защита аккаунтов»"></div>' +
    '<div class="sub-sb"><div id="s-pace-body"><div class="spin-wrap"><div class="spin"></div></div></div></div>';
  document.body.appendChild(el);
  if (typeof _renderModuleTabs === 'function') _renderModuleTabs();
  return el;
}

async function openPaceGuard() {
  _pgScreen();
  push('s-pace');
  await paceLoad();
}

async function paceLoad() {
  const body = document.getElementById('s-pace-body');
  if (!body) return;
  try {
    PACE_DATA = await api('/api/miniapp/pace_guard');
    paceRender();
  } catch (e) {
    body.innerHTML = '<div class="empty">' + esc(errRu(e, 'Не удалось загрузить состояние аккаунтов. Нажмите «Защита аккаунтов» ещё раз.')) + '</div>';
  }
}

function _paceUntil(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const today = new Date();
  const hm = d.toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'});
  return d.toDateString() === today.toDateString()
    ? 'до ' + hm
    : 'до ' + d.toLocaleDateString('ru-RU', {day: 'numeric', month: 'short'}) + ' ' + hm;
}

const _PACE_STATE_CHIPS = [
  ['', 'Все'], ['ok', '✅ В строю'], ['busy', '⚙️ В работе'],
  ['pause', '⏳ На паузе'], ['restricted', '🚫 Ограничены'], ['lost', '⛔ Потеряны'],
];
const _PACE_PAUSE_STATES = ['flood', 'pace', 'rest', 'shield'];

function paceFilter(f) { PACE_FILTER = f; paceRender(); }

function paceRender() {
  const d = PACE_DATA || {};
  const c = d.counts || {};
  const pauses = _PACE_PAUSE_STATES.reduce((s, k) => s + (c[k] || 0), 0);
  const card = (val, lbl, tone, f) =>
    `<div class="kpi-card tap-card" onclick="paceFilter('${f}')" role="button" tabindex="0">` +
    `<div class="kpi-val"${tone ? ` style="color:${tone}"` : ''}>${val}</div><div class="kpi-lbl">${lbl} ›</div></div>`;
  let h = '<div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;padding:8px 16px 12px">' +
    card(c.ok || 0, 'В строю', 'var(--green)', 'ok') +
    card(c.busy || 0, 'Работают в операции', '', 'busy') +
    card(pauses, 'На паузе', pauses ? 'var(--orange)' : '', 'pause') +
    card((c.restricted || 0) + (c.lost || 0) + (c.session || 0), 'Ограничены или потеряны',
         (c.restricted || c.lost) ? 'var(--red)' : '', 'restricted') +
    '</div>';

  h += '<div class="filter-chips" style="padding:0 16px 8px;flex-wrap:wrap">' +
    _PACE_STATE_CHIPS.map(([k, l]) =>
      `<div class="chip${PACE_FILTER === k ? ' on' : ''}" onclick="paceFilter('${k}')">${l}</div>`).join('') +
    '</div>';

  const rows = (d.accounts || []).filter(a => {
    if (!PACE_FILTER) return true;
    if (PACE_FILTER === 'pause') return _PACE_PAUSE_STATES.includes(a.state);
    if (PACE_FILTER === 'restricted') return ['restricted', 'session'].includes(a.state);
    return a.state === PACE_FILTER;
  });
  h += '<div class="sec">Аккаунты сейчас</div><div class="lst">';
  if (!rows.length) h += '<div class="empty">В этом срезе аккаунтов нет</div>';
  for (const a of rows) {
    const until = a.until ? ' · ' + _paceUntil(a.until) : '';
    const usage = (a.usage || []).map(u => {
      const col = u.level === 'full' ? 'var(--red)' : u.level === 'near' ? 'var(--orange)' : 'var(--hint)';
      const lim = (n, cap) => cap ? `${n}/${cap}` : `${n}`;
      return `<span style="color:${col}">${esc(u.label)}: ${lim(u.hour, u.per_hour)} в час, ${lim(u.day, u.per_day)} за сутки</span>`;
    }).join('<br>');
    const floods = a.floods_7d ? `<br><span style="color:var(--hint)">Пауз Telegram за 7 дней: ${a.floods_7d}</span>` : '';
    h += `<div class="row"><div class="row-body">` +
      `<div class="row-title">${esc(a.name)}</div>` +
      `<div class="row-sub">${esc(a.label)}${esc(until)}` +
      (a.reason ? `<br><span style="color:var(--hint)">${esc(a.reason)}</span>` : '') +
      (usage ? '<br>' + usage : '') + floods +
      `</div></div></div>`;
  }
  h += '</div>';

  // ── Предохранитель темпа ──
  h += '<div class="sec">Предохранитель темпа</div>' +
    '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 16px 8px;line-height:1.45">' +
    'Лимиты на один аккаунт: не чаще одного действия в N секунд, не больше N в час и N в сутки. ' +
    'Действие сверх лимита не уходит в Telegram — аккаунт встаёт на паузу до конца окна, ' +
    'и это не засчитывается ему как флуд. Короткий интервал система выжидает сама. ' +
    'Лимиты снижают риск ограничений, но не гарантируют, что их не будет.</div>';
  h += '<div class="filter-chips" style="padding:0 16px 8px;flex-wrap:wrap">' +
    (d.presets || []).map(p =>
      `<div class="chip${d.preset === p.key ? ' on' : ''}" onclick="pacePreset('${p.key}')">${esc(p.label)}</div>`).join('') +
    '</div>';
  if (d.preset === 'off') {
    h += '<div class="empty" style="color:var(--orange)">Предохранитель выключен: аккаунты действуют так быстро, как отвечает Telegram.</div>';
  }
  const ov = d.overrides || {};
  h += '<div class="lst">';
  for (const k of (d.kinds || [])) {
    const l = (d.limits || {})[k.key] || {};
    const mine = ov[k.key] ? ' <span style="color:var(--accent)">· своё</span>' : '';
    const inp = (f, v, w) =>
      `<input type="number" min="0" inputmode="numeric" id="pace-${k.key}-${f}" value="${v}" ` +
      `style="width:${w}px" aria-label="${esc(k.label)}">`;
    h += `<div class="row"><div class="row-body"><div class="row-title">${esc(k.label)}${mine}</div>` +
      `<div class="row-sub" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">` +
      `раз в ${inp('min_interval_s', l.min_interval_s || 0, 64)} с · ` +
      `${inp('per_hour', l.per_hour || 0, 64)} в час · ` +
      `${inp('per_day', l.per_day || 0, 72)} в сутки</div></div></div>`;
  }
  h += '</div><div style="font-size:var(--fs-sm);color:var(--hint);padding:4px 16px">0 — без этого лимита.</div>' +
    '<div style="display:flex;gap:8px;padding:8px 16px 16px">' +
    '<button class="btn btn-p" style="flex:1 1 auto" onclick="paceSave()">💾 Сохранить лимиты</button>' +
    '<button class="btn btn-s" onclick="paceLoad()">🔄 Обновить</button></div>';

  const body = document.getElementById('s-pace-body');
  if (body) body.innerHTML = h;
}

async function pacePreset(key) {
  try {
    PACE_DATA = await api('/api/miniapp/pace_guard', {method: 'POST', body: JSON.stringify({preset: key})});
    paceRender();
    toast('Профиль темпа сохранён');
  } catch (e) { toast(errRu(e, 'Не сохранилось. Попробуйте ещё раз.')); }
}

async function paceSave() {
  const d = PACE_DATA || {};
  const overrides = {};
  for (const k of (d.kinds || [])) {
    const row = {};
    for (const f of ['min_interval_s', 'per_hour', 'per_day']) {
      const el = document.getElementById(`pace-${k.key}-${f}`);
      if (el && el.value !== '') row[f] = Math.max(0, parseInt(el.value, 10) || 0);
    }
    overrides[k.key] = row;
  }
  try {
    PACE_DATA = await api('/api/miniapp/pace_guard', {method: 'POST', body: JSON.stringify({overrides})});
    paceRender();
    toast('Лимиты сохранены');
  } catch (e) { toast(errRu(e, 'Не сохранилось. Попробуйте ещё раз.')); }
}
