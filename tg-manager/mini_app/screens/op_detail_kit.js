// ── Экран операции: вкладки, шапка, защита, история, меню (op_detail_kit.js)
// Дополняет экран `openOpDetail` (index.html) до ТЗ владельца:
//   • шапка: путь, «Telegram · Операция №», кто и откуда запустил;
//   • вкладки Обзор / Цели / Исполнители / Параметры / История — секции
//     экрана не переписаны, а разложены по вкладкам (data-optab);
//   • «Факты системы» и «Рекомендация» — РАЗДЕЛЬНО;
//   • «Что получилось?» у завершённой операции;
//   • подтверждение «Остановить» с точными целями и последствиями;
//   • контекстное меню: правая кнопка мыши, «⋯» на телефоне, клавиша меню
//     или Shift+F10 с клавиатуры; недоступное действие объясняет почему.
// Данные — поле `screen` ответа /api/miniapp/operation/{id}
// (services/op_screen.py). Текст из данных — только через esc().
// Классический скрипт: делит глобальную область с index.html.
'use strict';


// Состояние (OPDET_TAB, OPDET_TAB_OP, OPDET_SCREEN, OPDET_MENU) объявлено в index.html.

let _opDetailMeta;
function opDetailMeta() {
  return _opDetailMeta || (_opDetailMeta = {
    tabs: [
  ['overview', 'Обзор'], ['targets', 'Цели'], ['executors', 'Исполнители'],
  ['params', 'Параметры'], ['history', 'История'],
],
    icons: {created: '🆕', deferred: '🕒', started: '▶️', flood: '⏳', last_result: '📍',
  accounts_stopped: '➖', pause_requested: '⏸', stop_requested: '⏹', finished: '🏁'},
  });
}

function _odkTime(iso, withDate) {
  const d = new Date(iso || '');
  if (isNaN(d)) return '';
  const today = new Date().toDateString() === d.toDateString();
  return (today && !withDate) ? d.toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'})
    : d.toLocaleString('ru-RU', {dateStyle: 'short', timeStyle: 'short'});
}

// Вкладка помнится, пока открыта та же операция: экран перерисовывается
// сам (смена состояния), и прыжок на «Обзор» посреди журнала сбивал бы.
// Стили экрана — отдельный файл (op_detail.css), подключаемый при первом
// открытии операции: в первое открытие приложения они не входят.
function _odkStyles() {
  if (document.getElementById('odkCss')) return;
  const l = document.createElement('link');
  l.id = 'odkCss'; l.rel = 'stylesheet'; l.href = 'op_detail.css';
  document.head.appendChild(l);
}
function opDetTabReset(opId) {
  _odkStyles();
  if (String(OPDET_TAB_OP) !== String(opId)) { OPDET_TAB = 'overview'; OPDET_TAB_OP = String(opId); }
}
function opDetTabsHtml(o) {
  const st = (o.targets && o.targets.states) || [];
  const bad = st.filter(x => x.key === 'failed' || x.key === 'needs_check').reduce((a, x) => a + (+x.n || 0), 0);
  return `<div class="odk-tabs" role="tablist" aria-label="Разделы операции">${opDetailMeta().tabs.map(([k, l]) =>
    `<button type="button" role="tab" class="odk-tab${OPDET_TAB === k ? ' on' : ''}" data-tab="${k}" id="odk-tab-${k}" aria-controls="odk-pane-${k}" aria-selected="${OPDET_TAB === k}" tabindex="${OPDET_TAB === k ? 0 : -1}" onclick="opDetTab('${k}')" onkeydown="opDetTabKey(event,this)">${esc(l)}${k === 'targets' && bad ? ` <span class="odk-badge">${num(bad)}</span>` : ''}</button>`).join('')}</div>`;
}
function opDetTab(key) {
  if (!opDetailMeta().tabs.some(t => t[0] === key)) return;
  OPDET_TAB = key;
  const body = document.getElementById('opdetBody');
  if (!body) return;
  body.querySelectorAll('[data-optab]').forEach(el => { el.hidden = el.dataset.optab !== key; });
  body.querySelectorAll('.odk-tab').forEach(b => {
    const on = b.dataset.tab === key;
    b.classList.toggle('on', on); b.setAttribute('aria-selected', on); b.tabIndex = on ? 0 : -1;
  });
}
function opDetTabKey(e, tab) {
  if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
  const keys = ['ArrowLeft','ArrowRight','Home','End'];
  if (!keys.includes(e.key)) return;
  const items = Array.from(tab.parentElement.querySelectorAll('.odk-tab'));
  const i = items.indexOf(tab), n = items.length;
  if (i < 0) return;
  const next = items[e.key === 'Home' ? 0 : e.key === 'End' ? n - 1 :
    (i + (e.key === 'ArrowRight' ? 1 : -1) + n) % n];
  e.preventDefault();
  opDetTab(next.dataset.tab);
  next.focus();
}
function opDetPane(key, html) {
  return `<div data-optab="${key}" id="odk-pane-${key}" role="tabpanel" aria-labelledby="odk-tab-${key}" tabindex="0"${OPDET_TAB === key ? '' : ' hidden'}>${html}</div>`;
}

// ── Шапка ────────────────────────────────────────────────────────────────
function opDetHeadHtml(o) {
  const sc = o.screen || {}, h = sc.header || {};
  return `<div class="odk-head" tabindex="0" data-odk-menu="op" oncontextmenu="return opDetMenu(event,'op',0)">
    <div class="odk-crumbs"><span class="ui-link" role="button" tabindex="0" onclick="back()">← Операции</span></div>
    <div class="odk-head-row"><div class="odk-sub">${esc(h.platform || 'Telegram')} · Операция №${esc(String(o.id))}</div>
      <button type="button" class="odk-more" aria-label="Действия с операцией" onclick="return opDetMenu(event,'op',0)">⋯</button></div>
    <div class="odk-sub">Создал: ${esc(h.creator || 'Вы')} · Источник: ${esc(h.source || 'ручной запуск')}${o.created_at ? ' · ' + esc(_odkTime(o.created_at, true)) : ''}</div>
  </div>`;
}

// ── Итог «Что получилось?» ───────────────────────────────────────────────
function opDetOutcomeHtml(o) {
  const out = o.screen && o.screen.outcome;
  if (!out) return '';
  return `<div class="odk-outcome"><div class="odk-outcome-t">${esc(out.title)}</div>
    ${(out.lines || []).map(l => `<div>${esc(l)}</div>`).join('')}
    ${out.next ? `<div class="odk-muted">${esc(out.next)}</div>` : ''}</div>`;
}

// ── Факты системы и рекомендация ─────────────────────────────────────────
function opDetGuardHtml(o) {
  const g = o.screen && o.screen.guard;
  if (!g) return '';
  const facts = (g.facts || []).map(f => {
    let t = f.text || '';
    if (f.at) t += ' в ' + _odkTime(f.at);
    if (f.until) t += ' · до ' + _odkTime(f.until);
    return `<li class="odk-fact is-${esc(f.tone || 'muted')}">${esc(t)}</li>`;
  }).join('');
  const a = g.advice;
  const fn = a ? ({pause: 'opDetAdvicePause', reduce: 'opDetAdviceClone'}[a.action] || 'opDetAdviceCheck') : '';
  const adv = a ? `<div class="odk-adv-t">${esc(a.text)}</div>
      <div class="odk-muted">Основание: ${esc(a.basis)}</div>
      <div class="odk-muted">Последствия: ${esc(a.consequences)}</div>
      <button type="button" class="btn btn-s odk-mini" onclick="${fn}(${Number(o.id)})">${esc(a.label)}</button>`
    : '<div class="odk-muted">Признаков риска нет — предложить нечего.</div>';
  return `<div class="odk-guard">
    <div class="odk-card"><div class="odk-card-t">🛡 Факты системы</div><ul class="odk-facts">${facts}</ul></div>
    <div class="odk-card odk-adv"><div class="odk-card-t">🤖 Рекомендация ИИ</div>${adv}
      <div class="odk-muted odk-note">Рекомендация не снимает запретов системы, не расширяет аудиторию, не переносит работу на другие аккаунты и не обещает отсутствия блокировок. Если её применение меняет план — понадобится новый предпросмотр. Без неё проверки системы работают как обычно.</div></div>
  </div>`;
}
function opDetAdvicePause(id) { return opDetAct('pause', id); }
function opDetAdviceClone(id) { if (typeof openOpClone === 'function') openOpClone(Number(id)); }
function opDetAdviceCheck() { opDetShowTargets(''); }

// ── Исполнители: выбрано / допущено / участвовало ────────────────────────
function opDetAdmissionHtml(o) {
  const a = o.screen && o.screen.admission;
  return a ? `<div class="odk-admission">${esc(a.text)}</div>` : '';
}

// ── Параметры: что и когда можно менять ──────────────────────────────────
function opDetParamsPolicyHtml(o) {
  const p = o.screen && o.screen.params_policy;
  return p ? `<div class="odk-muted odk-note odk-pad">${esc(p)}</div>` : '';
}

// ── История ──────────────────────────────────────────────────────────────

function opDetHistoryHtml(o) {
  const ev = (o.screen && o.screen.history) || [];
  if (!ev.length) return '<div class="field-note odk-pad">Событий пока нет.</div>';
  return `<ol class="odk-timeline">${ev.map((e, i) => `<li class="odk-ev" tabindex="0" data-odk-menu="event" oncontextmenu="return opDetMenu(event,'event',${i})">
    <span class="odk-ev-ico" aria-hidden="true">${opDetailMeta().icons[e.kind] || '•'}</span>
    <div class="odk-ev-body"><div>${esc(e.text)}</div><div class="odk-muted">${esc(_odkTime(e.at, true))}${e.actor ? ' · ' + esc(e.actor) : ''}${e.target ? ' · цель ' + esc(e.target) : ''}</div></div>
    <button type="button" class="odk-more" aria-label="Действия с событием" onclick="event.stopPropagation();return opDetMenu(event,'event',${i})">⋯</button></li>`).reverse().join('')}</ol>`;
}

// ── Подтверждение с целями и последствиями ───────────────────────────────
// Своё окно: в нативный showConfirm три абзаца не помещаются, а сократить
// их — значит спрятать последствия.
function opDetConfirm(c) {
  return new Promise(res => {
    const bg = document.createElement('div');
    bg.className = 'mbg show odk-confirm-bg';
    bg.innerHTML = `<div class="modal odk-confirm" role="dialog" aria-modal="true" aria-labelledby="odkCfT">
      <div class="modal-title" id="odkCfT">${esc(c.title || 'Подтвердите действие')}</div>
      ${c.targets ? `<div class="odk-cf"><div class="odk-cf-l">Цели</div><div>${esc(c.targets)}</div></div>` : ''}
      ${c.consequences ? `<div class="odk-cf"><div class="odk-cf-l">Последствия</div><div>${esc(c.consequences)}</div></div>` : ''}
      <div class="odk-cf-btns"><button type="button" class="btn btn-s" data-r="0">Не сейчас</button><button type="button" class="btn btn-r" data-r="1">${esc(c.button || 'Подтвердить')}</button></div></div>`;
    const done = v => { bg.remove(); document.removeEventListener('keydown', onKey, true); res(v); };
    const onKey = e => { if (e.key === 'Escape') { e.stopPropagation(); done(false); } };
    bg.addEventListener('click', e => {
      const b = e.target.closest('[data-r]');
      if (b) done(b.dataset.r === '1'); else if (e.target === bg) done(false);
    });
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(bg);
    try { bg.querySelector('[data-r="0"]').focus(); } catch (_) {}
  });
}

// ── Контекстное меню ─────────────────────────────────────────────────────
function _odkCopy(text) {
  if (typeof copyToClipboard === 'function') { copyToClipboard(String(text), 'Скопировано'); return; }
  try { navigator.clipboard.writeText(String(text)).then(() => toast('Скопировано')); } catch (_) { toast(String(text)); }
}
function _odkMenuItems(kind, i, origin) {
  const o = OPDET_SCREEN || {};
  const live = typeof _opIsLive === 'function' && _opIsLive(o);
  if (kind === 'op') return [
    ['Открыть результат', !live ? () => opDetTab('overview') : null, 'Операция ещё не завершена.'],
    ['Показать в журнале', () => opDetShowTargets('')],
    ['Скопировать идентификатор', () => _odkCopy(o.id)],
    ['Перейти в проект', (o.review_project_id && typeof openNetworkBuilder === 'function') ? () => openNetworkBuilder(Number(o.review_project_id)) : null, 'Операция не привязана к проекту.'],
    ['Экспортировать журнал', origin.editorActive()
      ? () => exportCSV('/api/miniapp/operation/'+o.id+'/log.csv', origin) : null, 'Журнал недоступен.'],
    ['Обновить', () => openOpDetail(o.id)],
  ];
  if (kind === 'event') {
    const e = ((o.screen && o.screen.history) || [])[i] || {};
    return [
      ['Перейти к цели', e.target ? () => opDetFindTarget(e.target) : null, 'Событие не относится к отдельной цели.'],
      ['Скопировать время', () => _odkCopy(_odkTime(e.at, true))],
    ];
  }
  if (kind === 'executor') {
    const e = (o.executors || [])[i] || {};
    return [
      ['Открыть аккаунт', () => openAccount(Number(e.id))],
      ['Показать в журнале', e.outcome && typeof filterOpLogAcc === 'function' ? () => { opDetTab('targets'); filterOpLogAcc(Number(e.id), String(e.name || '')); } : null, 'Эта операция не пишет в журнал, кто исполнял цель.'],
      ['Скопировать идентификатор', () => _odkCopy(e.id)],
    ];
  }
  if (kind === 'target') {
    const r = (typeof OPLOG_ROWS !== 'undefined' && OPLOG_ROWS[i]) || {};
    const st = String(r.status || '').toLowerCase();
    return [
      ['Открыть', typeof openOpLogRow === 'function' ? () => openOpLogRow(i) : null, 'Недоступно.'],
      ['Скопировать идентификатор', () => _odkCopy(r.target || '')],
      ['Проверить результат', (st === 'started' || st === 'reconcile') ? () => openOpLogRow(i) : null, 'Исход этой цели уже известен.'],
    ];
  }
  return [];
}
function opDetFindTarget(t) {
  opDetTab('targets');
  const inp = document.getElementById('oplogSearch');
  if (inp) { inp.value = String(t).slice(0, 64); onOpLogSearch(inp.value); }
}
function opDetMenu(ev, kind, i) {
  try { ev.preventDefault(); ev.stopPropagation(); } catch (_) {}
  opDetMenuClose();
  const view=_opJournalView, rev=STACK_REV, logRev=OPLOG_REV;
  const row=kind==='target' ? OPLOG_ROWS[i] : null;
  const active=()=>view && _opDetailCurrent(view.run) && rev===STACK_REV && _opDetailAcceptedScope(view.scope)
    && (kind!=='target'||row && view.panel.isConnected && logRev===OPLOG_REV && OPLOG_ROWS[i]===row);
  if (!active()) return false;
  const items = _odkMenuItems(kind,i,{editorScope:view.scope,editorActive:()=>active() &&
    view.panel.isConnected && !OPDET_SCREEN?.journal_pruned && !OPDET_SCREEN?.journal_unavailable});
  if (!items.length) return false;
  const m = document.createElement('div');
  m.className = 'odk-menu';
  m.setAttribute('role', 'menu');
  m.innerHTML = items.map(([label, fn, why], k) => fn
    ? `<button type="button" role="menuitem" class="odk-menu-it" data-k="${k}">${esc(label)}</button>`
    : `<button type="button" role="menuitem" aria-disabled="true" class="odk-menu-it is-off" data-k="${k}">${esc(label)}<span class="odk-menu-why">${esc(why || 'Недоступно')}</span></button>`).join('');
  document.body.appendChild(m);
  const src = ev && ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget.getBoundingClientRect() : null;
  let x = (ev && ev.clientX) || (src ? src.left : 16), y = (ev && ev.clientY) || (src ? src.bottom : 80);
  x = Math.max(8, Math.min(x, window.innerWidth - (m.offsetWidth || 240) - 8));
  y = Math.max(8, Math.min(y, window.innerHeight - (m.offsetHeight || 200) - 8));
  m.style.left = x + 'px'; m.style.top = y + 'px';
  OPDET_MENU = {el: m, back: document.activeElement};
  m.addEventListener('click', e => {
    const b = e.target.closest('[data-k]');
    if (!b || OPDET_MENU?.el!==m) return;
    if (!active()) { opDetMenuClose(); return; }
    const it = items[Number(b.dataset.k)];
    if (!it[1]) { toast(it[2] || 'Недоступно'); return; }
    opDetMenuClose();
    it[1]();
  });
  m.addEventListener('keydown', e => {
    const btns = [...m.querySelectorAll('.odk-menu-it')];
    const at = btns.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') { e.preventDefault(); btns[(at + 1) % btns.length].focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); btns[(at - 1 + btns.length) % btns.length].focus(); }
    else if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); opDetMenuClose(true); }
  });
  setTimeout(() => document.addEventListener('pointerdown', _odkMenuOutside, true), 0);
  try { m.querySelector('.odk-menu-it').focus(); } catch (_) {}
  return false;
}
function _odkMenuOutside(e) { if (OPDET_MENU && !OPDET_MENU.el.contains(e.target)) opDetMenuClose(); }
function opDetMenuClose(restore) {
  document.removeEventListener('pointerdown', _odkMenuOutside, true);
  if (!OPDET_MENU) return;
  const prev = OPDET_MENU.back;
  OPDET_MENU.el.remove();
  OPDET_MENU = null;
  if (restore && prev && prev.focus) { try { prev.focus(); } catch (_) {} }
}
// Клавиатура: клавиша меню или Shift+F10 на объекте экрана операции.
document.addEventListener('keydown', e => {
  if (!(e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10'))) return;
  const el = document.activeElement && document.activeElement.closest && document.activeElement.closest('[data-odk-menu]');
  if (!el || !el.closest('#s-opdetail')) return;
  const m = /opDetMenu\(event,'(\w+)',(\d+)\)/.exec(el.getAttribute('oncontextmenu') || '');
  if (!m) return;
  const r = el.getBoundingClientRect();
  opDetMenu({preventDefault() {}, stopPropagation() {}, clientX: r.left + 16, clientY: r.top + 24, currentTarget: el}, m[1], Number(m[2]));
});
// Правая кнопка на строке журнала или карточке исполнителя: строки рисуют
// чужие функции (renderOpLog, _opDetExecutorsHtml), поэтому меню вешаем
// делегированием, а не в их разметку.
document.addEventListener('contextmenu', e => {
  const scr = e.target.closest && e.target.closest('#s-opdetail');
  if (!scr || e.target.closest('[data-odk-menu]')) return;
  const row = e.target.closest('#oplogList .row');
  if (row) {
    const i = [...row.parentNode.children].indexOf(row);
    if (i >= 0) opDetMenu(e, 'target', i);
    return;
  }
  const ex = e.target.closest('#opdetExec .row');
  if (ex) {
    const i = [...ex.parentNode.children].indexOf(ex);
    if (i >= 0) opDetMenu(e, 'executor', i);
  }
});

// ── Широкий экран: список операций слева ─────────────────────────────────
// Список грузится только на широком окне (body.wide): на телефоне колонки
// нет, и лишний запрос не нужен. Перерисовка экрана той же операции список
// не перечитывает — только подсвечивает текущую.
let _odkSideCache;
async function opDetSideMount(opId, run, scope) {
  const box = document.getElementById('opdetSide');
  if (!box || !document.body.classList.contains('wide')) return;
  const current = () => {
    if (!box.isConnected || !_opDetailCurrent(run)) return false;
    if (_opDetailAcceptedScope(scope)) return true;
    if (_odkSideCache?.scope === scope) _odkSideCache = null;
    box.textContent = 'Сеанс изменился. Откройте операцию заново.';
    return false;
  };
  if (!current()) return;
  let cache = _odkSideCache;
  if (cache?.scope !== scope || Date.now() - cache.at > 30000) {
    box.innerHTML = '<div class="field-note odk-pad">Загружаем операции…</div>';
    try {
      const d = await api('/api/miniapp/operations?limit=40',{editorScope:scope,editorActive:current});
      if (!current()) return;
      if (!Array.isArray(d?.operations)) throw new Error('Invalid operation list');
      _odkSideCache = cache = {scope, at:Date.now(), rows:d.operations};
    } catch (_) {
      if (!current()) return;
      box.innerHTML = '<div class="field-note odk-pad">Список операций не загрузился. <button type="button" class="ui-link">Повторить</button></div>';
      box.querySelector('button').onclick = () => { if (current()) void opDetSideMount(opId,run,scope); };
      return;
    }
  }
  if (!cache.rows.length) { box.innerHTML = '<div class="field-note odk-pad">Операций нет.</div>'; return; }
  box.innerHTML = '<div class="odk-side-h">Операции</div>' + cache.rows.map(r => {
    const [bc, bl] = stb(r.status);
    const id = Number(r.id);
    return `<button type="button" class="odk-li${String(id) === String(opId) ? ' on' : ''}" data-op="${id}" aria-current="${String(id) === String(opId)}">
      <span class="odk-li-t">${esc(r.label || opRu(r.op_type) || 'Операция')}</span>
      <span class="odk-li-m"><span class="badge ${bc}">${esc(bl)}</span> №${id}</span></button>`;
  }).join('');
  box.onclick = event => {
    const button = event.target.closest('button[data-op]');
    if (button && current()) openOpDetail(Number(button.dataset.op));
  };
}
function _opDetailAcceptedScope(scope) {
  return !!scope?.token && !!scope.proof && scope.proof === _deviceProof && scope === _editorAuth();
}

let _opJournalView;
function _opDetailScopeCurrent(run, scope) {
  if (!_opDetailCurrent(run)) return false;
  if (_opDetailAcceptedScope(scope)) return true;
  txt('opdetBody','<div class="field-note">Сеанс изменился. Откройте операцию заново.</div>');
  return false;
}
function _opJournalSameScope(scope) {
  return _opJournalView?.scope === scope && _opDetailAcceptedScope(scope);
}
function _opJournalRetire(view) {
  if (_opJournalView !== view) return;
  _opJournalView = null;
  view.life.abort();
  OPLOG_READ_INITIAL.delete(view.panel);
  if (view.run !== OPDET_RUN || !view.panel.isConnected) return;
  opDetMenuClose();
  ++OPLOG_REV;
  clearTimeout(OPLOG_T);
  OPLOG_ROWS = []; OPLOG_COUNTS = {};
  OPLOG_TOTAL = OPLOG_ACC = 0;
  OPLOG_Q = OPLOG_FILTER = OPLOG_ACC_NAME = '';
  OPLOG_LOADING = false;
  view.panel.replaceChildren();
  const notice = document.createElement('div');
  notice.className = 'field-note';
  notice.setAttribute('role', 'status');
  notice.textContent = 'Сеанс изменился. Откройте операцию заново.';
  view.panel.appendChild(notice);
  const review = document.getElementById('opdetReview');
  if (review) { review.hidden = true; review.replaceChildren(); }
  for (const dialog of document.querySelectorAll('dialog.oplog-review[open]')) dialog.close();
}
function _opJournalRetained(run, panel) {
  // Same-proof reads may settle under a child screen for Back.
  const view = _opJournalView;
  if (!view || view.run !== run || view.panel !== panel) return false;
  if (run !== OPDET_RUN || !panel.isConnected || !STACK.includes('s-opdetail')) {
    view.life.abort();
    return false;
  }
  if (_opJournalSameScope(view.scope)) return true;
  _opJournalRetire(view);
  return false;
}
function _opJournalBind(panel, run, scope, read) {
  _opJournalView?.life.abort();
  const view = _opJournalView = {panel, run, scope, life:new AbortController()};
  if (!_opJournalRetained(run, panel)) return;
  OPLOG_READ_INITIAL.set(panel, read);
  const sync = () => _opJournalRetained(run, panel);
  const opts = {signal:view.life.signal};
  for (const event of ['focus','pageshow','storage']) window.addEventListener(event, sync, opts);
  document.addEventListener('visibilitychange', sync, opts);
}
