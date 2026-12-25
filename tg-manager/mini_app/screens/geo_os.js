// Проект Гео-сети: список проектов, карта сети и карточка ресурса.
//
// Экран показывает желаемую сеть рядом с тем, что о ней известно. Правки
// копятся в черновике на устройстве и считаются на сервере тем же кодом, что
// и сохранённая версия; внешних действий отсюда нет, кроме явного запуска
// подтверждённого плана (screens/geo_os_plan.js). Сборка сети —
// screens/geo_os_design.js.
//
// Сервер: /api/miniapp/geo_os/* (services/mini_app_geo_os.py).
'use strict';

function goWords() {
  return {
    states: {
      confirmed: {title: 'Подтверждено', mark: '✓'}, exists: {title: 'Есть, не проверено', mark: '◐'},
      planned: {title: 'Предусмотрено', mark: '○'}, unknown: {title: 'Неизвестно', mark: '?'},
      missing: {title: 'Отсутствует', mark: '✕'},
    },
    kinds: {channel: '📢', group: '👥', bot: '🤖'},
    kindRu: {channel: 'Канал', group: 'Группа', bot: 'Бот'},
    tabs: {map: 'Карта', design: 'Сборка', plan: 'План', check: 'Проверка', history: 'История'},
  };
}
const GO_PAGE = 8;

let _go = null, _goRefs = [], _goTimer = 0;

// Вкладка модуля «Гео-сеть» добавляется отсюда: index.html только худеет.
SCREEN_MODULES.geo.tabs.push({key: 'project', label: '🧭 Проект сети', sid: 's-geoos', open: () => openGeoOs()});

// Адреса ресурсов приходят из данных и в обработчик попадают только номером.
function goAddr(value) {
  const at = _goRefs.indexOf(value);
  return at >= 0 ? at : _goRefs.push(value) - 1;
}
function goBtn(label, cls, fn, ...args) {
  return `<button type="button" class="${cls}" onclick="${UI.call(fn, ...args)}">${label}</button>`;
}
function goWait() { return '<div class="spin-wrap"><div class="spin"></div></div>'; }
function goCount(n, one, few, many) { return `${UI.num(n)} ${plural(n, one, few, many)}`; }

function _goScreen(sid, title, bar) {
  if (document.getElementById(sid)) return;
  if (!document.getElementById('goCss')) {
    const css = document.createElement('link');
    Object.assign(css, {id: 'goCss', rel: 'stylesheet', href: 'geo_os.css'});
    document.head.append(css);
  }
  const el = document.createElement('div');
  el.className = 'screen go-screen';
  el.id = sid;
  const html = `<div class="hdr"><div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>
    <div class="hdr-title" id="${sid}-title">${title}</div></div>${bar}<div class="sub-sb" id="${sid}-body"></div>`;
  el.innerHTML = html;
  document.getElementById('s-globalpresence').after(el);
}

function goSheet(title, html) {
  let el = document.getElementById('goMbg');
  if (!el) {
    el = document.createElement('div');
    el.className = 'mbg go-sheet';
    el.id = 'goMbg';
    el.addEventListener('click', ev => { if (ev.target === el) closeModal('goMbg'); });
    document.body.appendChild(el);
  }
  el.innerHTML = `<div class="modal" role="dialog" aria-modal="true" aria-label="${esc(title)}">
    <button type="button" class="modal-x" onclick="closeModal('goMbg')" aria-label="Закрыть">✕</button>
    <div class="modal-title">${UI.esc(title)}</div><div id="goSheetBody">${html}</div></div>`;
  showModal('goMbg');
}
function goSheetOpen() { return !!document.getElementById('goMbg')?.classList.contains('show'); }

// ── Список проектов ─────────────────────────────────────────────────────────

async function openGeoOs() {
  _goScreen('s-geoos', '🌍 Гео-сеть',
    '<div class="filter-chips mod-tabs" data-module="geo" data-tab="project" role="tablist" aria-label="Вкладки модуля «Гео-сеть»"></div>');
  _renderModuleTabs(document.getElementById('s-geoos'));
  push('s-geoos');
  document.querySelector('#s-geoos .chip.on')?.scrollIntoView({block: 'nearest', inline: 'nearest'});
  txt('s-geoos-body', goWait());
  try {
    const rows = (await api('/api/miniapp/geo_os/projects')).projects || [];
    const list = rows.map(r => `<button type="button" class="go-row" onclick="${UI.call('openGeoProject', r.id)}">
      <span class="go-row-main"><b>${UI.esc(r.name)}</b><span class="go-dim">${goCount(r.places, 'город', 'города', 'городов')} ·
        ${goCount(r.components, 'компонент', 'компонента', 'компонентов')} · версия ${r.head_no}</span></span>
      ${_goDraftRead(r.id) ? '<span class="go-tag is-warn">черновик</span>' : ''}<span class="chev">›</span></button>`).join('');
    txt('s-geoos-body', `<p class="go-lead">Соберите сеть как чертёж, посмотрите, что из неё получится, и только потом разрешите создание.</p>
      <div class="go-actions">${goBtn('+ Новый проект', 'btn btn-p', 'goCreate')}${goBtn('Снять с готового плана', 'btn btn-s', 'goImport')}</div>
      ${rows.length ? `<div class="go-list">${list}</div>` : UI.empty('Проектов пока нет. Начните с пустого или снимите модель с плана, который уже запускали.')}`);
  } catch (e) { txt('s-geoos-body', errHtml(errRu(e, 'Проекты не загрузились'), retryCall('openGeoOs'))); }
}

function _goKey() { return crypto.randomUUID(); }

async function goCreate() {
  const name = (await askPrompt('Название проекта', {placeholder: 'Например, Городские новости'}) || '').trim();
  if (!name) return;
  try {
    const d = await api('/api/miniapp/geo_os/projects', {method: 'POST', body: JSON.stringify({name, design: {}, request_key: _goKey()})});
    openGeoProject(d.id, 'design');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Проект не создан')); }
}

// Планы для импорта: страница и настоящая кнопка остатка. Раньше бралась одна
// страница в сотню и печаталась строка «Показано 100 из 134» БЕЗ кнопки:
// сто первый план нельзя было ни увидеть, ни снять с него модель.
let GO_PLANS = [];
let GO_PLANS_TOTAL = null;

function _goPlanRows() {
  return GO_PLANS.map(r => `<button type="button" class="go-row" onclick="${UI.call('goImportPlan', r.id)}">
        <span class="go-row-main"><b>${UI.esc(r.name_pattern || 'План №' + r.id)}</b>
        <span class="go-dim">Создано ${UI.num(r.done_targets || 0)} из ${UI.num(r.total_targets || 0)}</span></span><span class="chev">›</span></button>`).join('');
}

function _goPlansHtml() {
  if (!GO_PLANS.length) return UI.empty('Планов Гео-сети пока нет.');
  return `<p class="go-dim">Проект получит города, ресурсы и результаты плана. Сам план не изменится.</p>
      <div class="go-list">${_goPlanRows()}</div>
      ${UI.more({shown: GO_PLANS.length, total: GO_PLANS_TOTAL, fn: 'goImportMore',
                 allLabel: 'Показаны все планы'})}`;
}

async function goImportMore() {
  try {
    const d = await api('/api/miniapp/global_presence?limit=100&offset=' + GO_PLANS.length);
    const add = listOf(d, 'plans');
    const known = new Set(GO_PLANS.map(r => String(r.id)));
    GO_PLANS = GO_PLANS.concat(add.filter(r => !known.has(String(r.id))));
    GO_PLANS_TOTAL = add.length ? totalOf(d, GO_PLANS) : GO_PLANS.length;
    txt('goSheetBody', _goPlansHtml());
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось догрузить планы')); }
}

async function goImport() {
  goSheet('Снять модель с плана', goWait());
  try {
    const d = await api('/api/miniapp/global_presence?limit=100&offset=0');
    GO_PLANS = listOf(d, 'plans');
    GO_PLANS_TOTAL = totalOf(d, GO_PLANS);
    txt('goSheetBody', _goPlansHtml());
  } catch (e) { txt('goSheetBody', errHtml(errRu(e, 'Планы не загрузились'), retryCall('goImport'))); }
}

async function goImportPlan(id) {
  txt('goSheetBody', goWait());
  try {
    const d = await api('/api/miniapp/geo_os/import', {method: 'POST', body: JSON.stringify({plan_id: id, request_key: _goKey()})});
    openGeoProject(d.id);
  } catch (e) { txt('goSheetBody', errHtml(errRu(e, 'Модель не снята'), retryCall('goImport'))); }
}

// ── Черновик ────────────────────────────────────────────────────────────────

function _goDraftRead(id) {
  try { return JSON.parse(localStorage.getItem('geo_os_draft_' + id) || 'null'); } catch (_) { return null; }
}
function _goDraftWrite(p) {
  try {
    if (p.draft) localStorage.setItem('geo_os_draft_' + p.id, JSON.stringify({base: p.base, design: p.draft}));
    else localStorage.removeItem('geo_os_draft_' + p.id);
  } catch (_) { /* хранилище переполнено: черновик живёт до закрытия экрана */ }
}

function goDesign() { return structuredClone(_go.view.design); }

// Правка применяется только если сервер её принял: иначе экран показывал бы
// проект, который нельзя сохранить.
async function goApply(design) {
  const p = _go;
  if (!p.draft) p.base = p.view.project.head_no;
  return _goLoad(p, design);
}

async function _goLoad(p, candidate) {
  const seq = ++p.seq, design = candidate || p.draft;
  document.getElementById('s-geoproject')?.classList.add('is-busy');
  try {
    const d = await api(`/api/miniapp/geo_os/${p.id}/view`, {method: 'POST', body: JSON.stringify(design ? {design} : {})});
    if (_go !== p || seq !== p.seq) return false;
    p.view = d;
    p.draft = d.draft ? d.design : null;
    if (!p.draft) p.base = d.project.head_no;
    _goDraftWrite(p);
    p.advice = p.scenarios = null;
    p.nodes = new Map(d.twin.nodes.map(n => [n.address, n]));
    p.changes = new Map(d.plan.changes.map(c => [c.address, c]));
    p.kids = new Map();
    for (const n of d.twin.nodes) if (n.parent) p.kids.set(n.parent, [...(p.kids.get(n.parent) || []), n]);
    p.trouble = new Map();
    for (const c of d.plan.changes) if (c.conflicts.length || c.action === 'verify')
      for (let a = c.address; a; a = p.nodes.get(a)?.parent) p.trouble.set(a, (p.trouble.get(a) || 0) + 1);
    if (!p.nodes.has(p.focus)) p.focus = 'project';
    goRender();
    _goWatch(p);
    return true;
  } catch (e) {
    if (_go !== p || seq !== p.seq) return false;
    if (p.view) toast('⚠️ ' + errRu(e, 'Не удалось пересчитать проект'));
    else if (design && !candidate && e.status === 400) {
      // Черновик старого формата не должен запирать вход в проект.
      p.draft = null; _goDraftWrite(p);
      toast('⚠️ Черновик на устройстве больше не подходит. Открыта сохранённая версия');
      return _goLoad(p);
    } else txt('s-geoproject-body', errHtml(errRu(e, 'Проект не открылся'), retryCall('openGeoProject', p.id)));
    return false;
  } finally {
    if (_go === p && seq === p.seq) document.getElementById('s-geoproject')?.classList.remove('is-busy');
  }
}

// Пока операция идёт, модель обновляется сама; открытую карточку не трогаем.
function _goWatch(p) {
  clearTimeout(_goTimer);
  if (!p.view.operations.some(o => o.in_flight)) return;
  _goTimer = setTimeout(() => {
    if (_go !== p || STACK.at(-1) !== 's-geoproject') return;
    if (goSheetOpen() || document.hidden || p.tab === 'design') _goWatch(p); else _goLoad(p);
  }, 10000);
}

async function openGeoProject(id, tab) {
  _goScreen('s-geoproject', 'Проект сети', `<div class="filter-chips mod-tabs" id="goTabs" role="tablist" aria-label="Разделы проекта"></div>`);
  if (!document.getElementById('goBar')) {
    const bar = document.createElement('div');
    bar.id = 'goBar';
    bar.className = 'go-bar';
    bar.hidden = true;
    document.getElementById('s-geoproject').append(bar);
  }
  const same = _go?.id === id && _go.view ? _go : null, saved = _goDraftRead(id);
  _go = {id, seq: 0, tab: tab || same?.tab || 'map', focus: same?.focus || 'project', page: 0, filter: '', step: 'cities',
         draft: saved?.design || null, base: saved?.base || 0, batch: 'scout', rows: 20};
  push('s-geoproject');
  txt('goTabs', '');
  document.getElementById('goBar').hidden = true;
  txt('s-geoproject-body', goWait());
  await _goLoad(_go);
}

function goPane(tab) {
  _go.tab = tab;
  goRender();
  document.querySelector('#goTabs .on').scrollIntoView({block: 'nearest', inline: 'center'});
  document.getElementById('s-geoproject').scrollTop = 0;
}

function goRender() {
  const p = _go, d = p.view, bad = d.plan.problems;
  txt('s-geoproject-title', UI.esc(d.project.name));
  txt('goTabs', Object.entries(goWords().tabs).map(([key, label]) =>
    `<button type="button" class="chip${p.tab === key ? ' on' : ''}" role="tab" aria-selected="${p.tab === key}" onclick="${UI.call('goPane', key)}">${label}${key === 'check' && bad ? ` <span class="go-dot">${UI.num(bad)}</span>` : ''}</button>`).join(''));
  if (p.tab === 'map') txt('s-geoproject-body', _goMap());
  else if (p.tab === 'design') txt('s-geoproject-body', goBuilder());
  else if (p.tab === 'plan') txt('s-geoproject-body', goPlan());
  else if (p.tab === 'check') { txt('s-geoproject-body', goCheck()); goAdvice(); }
  else { txt('s-geoproject-body', goHistory()); goHistoryLoad(); }
  p.anim = false;
  const bar = document.getElementById('goBar'), diff = d.draft;
  bar.hidden = !diff;
  if (diff) txt('goBar', `<div class="go-bar-text"><b>${p.base < d.project.head_no ? `⚠️ Уже есть версия ${d.project.head_no}` : 'Черновик'}</b>
      <span class="go-dim">${goDiffText(diff)}</span></div>
    ${goBtn('Что изменится', 'btn btn-s', 'goDraftSheet')}${goBtn('Сохранить', 'btn btn-p', 'goSave')}`);
}

function goDiffText(d) {
  const parts = [d.added.length && '+' + d.added.length, d.removed.length && '−' + d.removed.length,
                 d.changed.length && '~' + d.changed.length].filter(Boolean);
  return parts.length ? parts.join(' ') + ' к ресурсам' : d.rules_changed ? 'изменены правила' : 'изменены настройки';
}

function goDiffHtml(d) {
  const part = (title, rows, draw) => rows.length ? `<details class="go-fold"${rows.length < 6 ? ' open' : ''}><summary>${title}: ${UI.num(rows.length)}</summary>
    ${rows.slice(0, 50).map(draw).join('')}${rows.length > 50 ? UI.more({shown: 50, total: rows.length}) : ''}</details>` : '';
  const line = r => `<div class="go-line"><b>${UI.esc(r.title)}</b> <span class="go-dim">${UI.esc(r.city)}</span></div>`;
  return part('Добавится', d.added, line) + part('Уйдёт из проекта', d.removed, line) +
    part('Изменится', d.changed, r => line(r) + r.fields.map(f =>
      `<div class="go-was"><span>${UI.esc(f.field)}</span> <s>${UI.esc(f.was || 'пусто')}</s> → ${UI.esc(f.now || 'пусто')}</div>`).join('')) +
    (d.rules_changed ? '<div class="go-line">Изменены роли или правила сети</div>' : '') ||
    '<p class="go-dim">Сами ресурсы не меняются.</p>';
}

function goDraftSheet() {
  const p = _go, head = p.view.project.head_no;
  goSheet('Черновик и версия ' + head, `${p.base < head ? UI.alert({severity: 'medium', title: `Проект сохранили в другом месте: версия ${head}`,
      detail: 'Ниже — чем ваш черновик отличается от неё. Если сохранить, черновик станет следующей версией, а версия ' + head + ' останется в истории.'}) : ''}
    ${goDiffHtml(p.view.draft)}
    <div class="go-actions">${goBtn('Сохранить версию ' + (head + 1), 'btn btn-p', 'goSave', 1)}${goBtn('Сбросить черновик', 'btn btn-s', 'goDiscard')}</div>`);
}

async function goDiscard() {
  if (!await askConfirm('Сбросить черновик? Останется сохранённая версия.')) return;
  closeModal('goMbg');
  _go.draft = null;
  _goDraftWrite(_go);
  _goLoad(_go);
}

async function goSave(seen) {
  const p = _go;
  // Поверх чужой версии сохраняем только после того, как показали разницу.
  if (p.base < p.view.project.head_no && !seen) return goDraftSheet();
  try {
    const d = await api(`/api/miniapp/geo_os/${p.id}`, {method: 'PUT', body: JSON.stringify(
      {base_no: p.view.project.head_no, design: p.view.design, note: goDiffText(p.view.draft)})});
    closeModal('goMbg');
    p.draft = null;
    _goDraftWrite(p);
    toast(`✅ Сохранена версия ${d.version_no}`);
    await _goLoad(p);
  } catch (e) {
    // При встречной правке причину объясняет сам лист сравнения.
    if (e.status === 409 && await _goLoad(p) && p.view.draft) return goDraftSheet();
    toast('⚠️ ' + errRu(e, 'Не удалось сохранить'));
  }
}

// ── Карта сети ──────────────────────────────────────────────────────────────

// Регионы, в которых почти всегда по одному городу, — лишний шаг: показываем
// сразу города. Настройки региона при этом доступны из строки пути города.
function _goFlat(country) {
  const regions = _go.kids.get(country) || [];
  return regions[0]?.level === 'region' && regions.reduce((n, r) => n + _go.kids.get(r.address).length, 0) < regions.length * 2;
}
function _goKids(address) {
  let kids = _go.kids.get(address) || [];
  if (_goFlat(address)) kids = kids.flatMap(n => _go.kids.get(n.address) || []);
  const size = n => n.level === 'resource' ? 0 : -goTotal(n);
  return [...kids].sort((a, b) => size(a) - size(b));
}
function goTotal(n) { return n.level === 'resource' ? 1 : Object.values(n.counts).reduce((a, b) => a + b, 0); }
function goCounts(n) { return n.level === 'resource' ? {[n.evidence.state]: 1} : n.counts; }

function _goPath(address) {
  const out = [];
  for (let n = _go.nodes.get(address); n; n = _go.nodes.get(n.parent))
    if (n.level !== 'region' || n.title !== out[0]?.title) out.unshift(n);
  return out;
}

function goFocus(ref, page) {
  const p = _go;
  p.anim = p.focus !== _goRefs[ref];
  p.focus = _goRefs[ref];
  p.page = page || 0;
  p.tab = 'map';
  goRender();
}
function goFilter(state) {
  _go.filter = _go.filter === state ? '' : state;
  _go.rows = 20;
  goRender();
}
function goMoreRows() { _go.rows += 50; goRender(); }

function _goFresh(n) {
  const busy = _go.view.operations.find(o => o.in_flight);
  return `<div class="go-pad">${UI.alert({severity: 'medium', title: `Без свежего ответа Telegram: ${goCount(n, 'ресурс', 'ресурса', 'ресурсов')}`,
    detail: busy ? `Идёт операция №${busy.id}. Экран обновится сам.` : 'Проверка только читает карточки ваших каналов и групп, ничего не меняя.',
    buttonHtml: busy ? UI.button('Открыть операцию', 'openOpDetail', busy.id) : UI.button('Проверить в Telegram', 'goVerify')})}</div>`;
}

function _goMap() {
  const p = _go, d = p.view, node = p.nodes.get(p.focus), kids = _goKids(p.focus);
  if (!d.twin.total) return `<div class="go-pad">${UI.empty('Сеть пустая. Добавьте города и компоненты — карта построится сама.')}
    <div class="go-actions">${goBtn('Собрать сеть', 'btn btn-p', 'goPane', 'design')}</div></div>`;
  const counts = node.counts, total = goTotal(node);
  const legend = Object.entries(goWords().states).filter(([k]) => counts[k]).map(([k, s]) =>
    `<button type="button" class="go-state is-${k}${p.filter === k ? ' on' : ''}" aria-pressed="${p.filter === k}" onclick="${UI.call('goFilter', k)}">
      <i aria-hidden="true">${s.mark}</i>${s.title} <b>${UI.num(counts[k])}</b></button>`).join('') +
    (p.trouble.get(p.focus) ? `<button type="button" class="go-state is-missing${p.filter === 'trouble' ? ' on' : ''}" aria-pressed="${p.filter === 'trouble'}" onclick="${UI.call('goFilter', 'trouble')}">
      <i aria-hidden="true">!</i>Нужно решить <b>${UI.num(p.trouble.get(p.focus))}</b></button>` : '');
  const crumbs = _goPath(p.focus).map((n, i, all) => i === all.length - 1 ? `<b aria-current="page">${UI.esc(n.title)}</b>`
    : goBtn(UI.esc(n.title), 'go-crumb', 'goFocus', goAddr(n.address))).join('<span aria-hidden="true">›</span>');
  const shown = kids.slice(p.page * GO_PAGE, (p.page + 1) * GO_PAGE), pages = Math.ceil(kids.length / GO_PAGE);
  let list;
  if (p.filter) {
    const all = _goInside(p.focus).filter(n => p.filter === 'trouble' ? p.trouble.has(n.address) : n.evidence.state === p.filter);
    list = `<div class="sec">${p.filter === 'trouble' ? 'Нужно решить' : goWords().states[p.filter].title}: ${UI.num(all.length)}</div>
      <div class="go-list">${all.slice(0, p.rows).map(x => _goRow(x)).join('') || UI.empty('Здесь таких ресурсов нет.')}</div>
      ${all.length ? UI.more({shown: Math.min(p.rows, all.length), total: all.length, fn: 'goMoreRows'}) : ''}`;
  } else list = `<div class="sec">${node.level === 'city' ? 'Ресурсы города' : 'Внутри'}: ${UI.num(kids.length)}</div>
      <div class="go-list">${shown.map(x => _goRow(x)).join('')}</div>`;
  return `<div class="go-crumbs">${crumbs}</div>
    <div class="go-states">${legend}</div>
    ${_goGraph(node, shown)}
    ${pages > 1 ? `<div class="go-pager">${p.page ? goBtn('←', 'btn btn-s', 'goFocus', goAddr(p.focus), p.page - 1) : '<span></span>'}
      <span class="go-dim">${p.page * GO_PAGE + 1}–${p.page * GO_PAGE + shown.length} из ${UI.num(kids.length)}</span>
      ${p.page + 1 < pages ? goBtn('→', 'btn btn-s', 'goFocus', goAddr(p.focus), p.page + 1) : '<span></span>'}</div>` : ''}
    <div class="go-actions">${goBtn(`Настроить «${UI.esc(node.title)}»`, 'btn btn-s', 'goLayerSheet', goAddr(p.focus))}</div>
    ${node.level === 'project' && !p.draft && counts.exists ? _goFresh(counts.exists) : ''}
    ${list}
    ${d.twin.orphans.length ? `<div class="sec">Созданы раньше, в проекте их больше нет: ${UI.num(d.twin.orphans.length)}</div>
      <div class="go-list">${d.twin.orphans.map(o => `<div class="go-row"><span class="go-row-main"><b>${UI.esc(o.title)}</b>
        <span class="go-dim">${UI.esc(o.evidence.reason)}</span></span>${_goChip(o.evidence.state)}</div>`).join('')}</div>` : ''}
    <p class="go-dim go-pad">Свежий ответ Telegram есть про ${d.twin.proven_share}% сети. Проверка считается свежей ${goCount(d.twin.fresh_days, 'день', 'дня', 'дней')}.</p>`;
}

function _goInside(address) {
  const out = [], walk = a => (_go.kids.get(a) || []).forEach(n => n.level === 'resource' ? out.push(n) : walk(n.address));
  walk(address);
  return out;
}

function _goChip(state) {
  return `<span class="go-chip is-${state}"><i aria-hidden="true">${goWords().states[state].mark}</i>${goWords().states[state].title}</span>`;
}

function _goRow(n) {
  const bad = _go.trouble.get(n.address), c = _go.changes.get(n.address);
  if (n.level === 'resource') return `<button type="button" class="go-row" onclick="${UI.call('goNode', goAddr(n.address))}">
    <span class="go-row-ico" aria-hidden="true">${goWords().kinds[n.kind]}</span><span class="go-row-main"><b>${UI.esc(n.title)}</b>
    <span class="go-dim">${UI.esc(c?.conflicts[0]?.text || n.evidence.reason)}</span></span>${_goChip(n.evidence.state)}</button>`;
  const total = goTotal(n);
  return `<button type="button" class="go-row" onclick="${UI.call('goFocus', goAddr(n.address))}">
    <span class="go-row-main"><b>${UI.esc(n.title)}</b>${_goMix(n.counts, total)}
    <span class="go-dim">Подтверждено ${UI.num(n.counts.confirmed)} из ${UI.num(total)}</span></span>
    ${bad ? `<span class="go-tag is-bad">${UI.num(bad)}</span>` : ''}<span class="chev">›</span></button>`;
}

function _goMix(counts, total) {
  let x = 0;
  return `<svg class="go-mix" viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true">${Object.keys(goWords().states).map(k => {
    const w = 100 * (counts[k] || 0) / total, out = w ? `<rect class="go-fill-${k}" x="${x}" width="${w}" height="4"/>` : '';
    x += w;
    return out;
  }).join('')}</svg>`;
}

function _goRing(r, counts, total) {
  let at = 0;
  return Object.keys(goWords().states).map(k => {
    const share = 100 * (counts[k] || 0) / total;
    const out = share ? `<circle class="go-ring go-ring-${k}" r="${r}" pathLength="100" stroke-dasharray="${share} ${100 - share}" stroke-dashoffset="${-at}"/>` : '';
    at += share;
    return out;
  }).join('');
}

function _goCut(text, n) { const s = [...String(text)]; return UI.esc(s.length > n ? s.slice(0, n - 1).join('') + '…' : s.join('')); }

// Граф вокруг выбранного узла: в центре — где вы сейчас, по орбите — что внутри.
// Размер рисуется под настоящую ширину, поэтому подписи не мельчают на 320.
function _goGraph(node, kids) {
  const w = Math.max(260, Math.min(560, document.getElementById('s-geoproject').clientWidth - 24)), h = kids.length < 3 ? 160 : w < 340 ? 300 : 330;
  const cx = w / 2, cy = h / 2 - 6, rx = cx - 44, ry = cy - 34, top = Math.max(...kids.map(x => goTotal(x)));
  const at = kids.map((n, i) => {
    // Один и два узла ставим по бокам, остальные — по кругу.
    const a = kids.length < 3 ? Math.PI * (i + 1) : -Math.PI / 2 + 2 * Math.PI * i / kids.length + (kids.length % 2 ? 0 : Math.PI / kids.length);
    return {n, x: cx + rx * Math.cos(a), y: cy + ry * Math.sin(a), r: n.level === 'resource' ? 19 : 15 + 9 * Math.sqrt(goTotal(n) / top)};
  });
  const where = new Map(at.map(p => [p.n.address, p]));
  const edges = at.map(p => `<line class="go-edge${goCounts(p.n).confirmed || goCounts(p.n).exists ? '' : ' is-planned'}" x1="${cx}" y1="${cy}" x2="${p.x}" y2="${p.y}"/>`).join('');
  // Стрелка — порядок создания: откуда нужен ресурс и кому.
  const needs = at.flatMap(to => (to.n.needs || []).map(a => where.get(a)).filter(Boolean).map(from => {
    const dx = to.x - from.x, dy = to.y - from.y, len = Math.hypot(dx, dy) || 1;
    // Дуга, а не прямая: между соседями напротив прямая ушла бы под центр.
    const bend = Math.min(70, len / 3), mx = (from.x + to.x) / 2 + dy / len * bend, my = (from.y + to.y) / 2 - dx / len * bend;
    const cut = (p, gap) => { const l = Math.hypot(mx - p.x, my - p.y) || 1; return `${p.x + (mx - p.x) / l * gap} ${p.y + (my - p.y) / l * gap}`; };
    return `<path class="go-need" marker-end="url(#goArrow)" d="M${cut(from, 24)}Q${mx} ${my} ${cut(to, 28)}"/>`;
  })).join('');
  const dots = at.map(({n, x, y, r}) => {
    const resource = n.level === 'resource', bad = _go.trouble.get(n.address), total = goTotal(n);
    const say = `${n.title}: ` + (resource ? goWords().states[n.evidence.state].title : `подтверждено ${n.counts.confirmed} из ${total}`) + (bad ? `, нужно решить ${bad}` : '');
    const go = UI.call(resource ? 'goNode' : 'goFocus', goAddr(n.address));
    return `<g transform="translate(${x} ${y})"><g class="go-node" role="button" tabindex="0" aria-label="${UI.esc(say)}" onclick="${go}" onkeydown="if(event.key==='Enter')${go}">
      <circle class="go-hit" r="30"/><circle class="go-disc" r="${r}"/>${_goRing(r, goCounts(n), total)}
      <text class="go-num" dy="5">${resource ? goWords().kinds[n.kind] : UI.num(total)}</text>
      ${bad ? `<circle class="go-badge" cx="${r - 2}" cy="${2 - r}" r="8"/><text class="go-badge-t" x="${r - 2}" y="${5.5 - r}">!</text>` : ''}
      <text class="go-label" y="${r + 15}">${_goCut(resource ? n.component_title : n.title, w < 340 ? 11 : 13)}</text></g></g>`;
  }).join('');
  const total = goTotal(node), me = UI.call('goLayerSheet', goAddr(node.address));
  return `<svg class="go-graph${_go.anim ? ' is-enter' : ''}" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="group" aria-label="Карта: ${UI.esc(node.title)}">
    <defs><marker id="goArrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path class="go-arrow" d="M0 0L8 4L0 8z"/></marker></defs>
    ${edges}${needs}${dots}
    <g transform="translate(${cx} ${cy})"><g class="go-node is-center" role="button" tabindex="0" aria-label="Настроить: ${UI.esc(node.title)}" onclick="${me}" onkeydown="if(event.key==='Enter')${me}">
      <circle class="go-disc" r="36"/>${_goRing(36, node.counts, total)}
      <text class="go-big" dy="1">${UI.num(node.counts.confirmed)}/${UI.num(total)}</text><text class="go-label" y="16">есть</text></g></g></svg>`;
}

// ── Карточка ресурса ────────────────────────────────────────────────────────

function goWhere(address) {
  if (address === 'catalog') return 'каталог городов';
  if (address === 'project') return 'весь проект';
  const p = _go, [place, only] = address.split('#'), name = k => p.view.design.components.find(c => c.key === k)?.title || k;
  if (place.startsWith('component:')) return `компонент «${name(place.slice(10))}»`;
  const tail = only ? `, «${name(only)}»` : '', node = p.nodes.get(place);
  if (node) return node.title + tail;
  // Исключённых мест на карте нет, но в проекте они остались.
  const [kind, id] = [place.slice(0, place.indexOf(':')), place.slice(place.indexOf(':') + 1)];
  if (kind === 'res') { const cut = id.lastIndexOf('/'); return `${goWhere('city:' + id.slice(0, cut))}, «${name(id.slice(cut + 1))}»`; }
  const at = p.view.design.places.find(x => kind === 'city' ? x.id === id : kind === 'region' ? `${x.country_code || x.country || '-'}/${x.region || '-'}` === id : (x.country_code || x.country || '-') === id);
  return (at ? kind === 'city' ? at.city_native || at.city : kind === 'region' ? at.region : at.country : id) + tail;
}

async function goNode(ref) {
  const p = _go, address = _goRefs[ref], n = p.nodes.get(address), c = p.changes.get(address), e = n.evidence;
  const problems = (c?.conflicts || []).map(x => UI.alert({severity: 'high', title: x.text})).join('');
  goSheet(n.title, `<div class="go-head">${goWords().kinds[n.kind]} ${goWords().kindRu[n.kind]} · ${UI.esc(n.component_title)}${n.username ? ' · @' + UI.esc(n.username) : ''}</div>
    <div class="go-proof is-${e.state}">${_goChip(e.state)}<div>${UI.esc(e.reason)}</div>
      <div class="go-dim">Источник: ${UI.esc(e.source)}${e.at ? ` · ${ago(e.at)}` : ''}</div></div>
    ${problems}
    ${n.drift.length ? `<div class="sec">Отличается от проекта</div>${n.drift.map(f => `<div class="go-was"><span>${UI.esc(f.label)}</span>
      сейчас «${UI.esc(f.have || 'пусто')}», в проекте «${UI.esc(f.want || 'пусто')}»</div>`).join('')}` : ''}
    ${c ? `<details class="go-fold"${problems ? '' : ' open'}><summary>${c.action === 'verify' || c.readiness === 'manual' ? 'Что сделать' : 'Что произойдёт'}</summary>
      <div class="go-line">${UI.esc(c.status)}</div>${goFacts(c)}</details>` : ''}
    <div id="goNodeMore">${goWait()}</div>`);
  try {
    const d = await api(`/api/miniapp/geo_os/${p.id}/resource`, {method: 'POST', body: JSON.stringify({address, ...(p.draft ? {design: p.draft} : {})})});
    if (_go !== p || !goSheetOpen()) return;
    txt('goNodeMore', `<details class="go-fold"><summary>Настройки и откуда они</summary>${d.settings.map(s =>
        `<button type="button" class="go-row" onclick="${UI.call('goSetting', ref, s.key)}"><span class="go-row-main"><span class="go-dim">${s.label}</span>
          <b>${UI.esc(goValue(s.key, s.value))}</b></span><span class="go-tag">${UI.esc(s.from === address ? 'задано здесь' : goWhere(s.from))}</span></button>`).join('')}
        ${goBtn('+ Другая настройка', 'btn btn-s', 'goLayerSheet', ref)}</details>
      ${d.events.length ? `<details class="go-fold"><summary>Журнал ресурса</summary>${d.events.map(x => goEvent(x)).join('')}</details>` : ''}
      <div class="go-actions">
        ${d.bound ? goBtn('Снять привязку', 'btn btn-s', 'goUnbind', ref) : goBtn('Привязать готовый', 'btn btn-s', 'goBindSheet', ref)}
        ${goBtn('Исключить', 'btn btn-s', 'goSkip', ref)}</div>`);
  } catch (err) { if (_go === p) txt('goNodeMore', errHtml(errRu(err, 'Подробности не загрузились'), retryCall('goNode', ref))); }
}

function goValue(key, value) {
  if (value === '' || value == null) return 'пусто';
  if (key === 'account') return _go.view.accounts[value]?.label || 'аккаунт недоступен';
  if (key === 'role') return _go.view.design.roles.find(r => r.key === value)?.title || value;
  if (key === 'right') return {creator: 'создатель', admin: 'администратор'}[value];
  return value;
}

function goFacts(c) {
  const who = c.account ? _go.view.accounts[c.account]?.label : '';
  const row = (k, v) => v ? `<div class="go-was"><span>${k}</span> ${UI.esc(v)}</div>` : '';
  return row('Почему', c.reason) + row('Кто', who) + row('Права', c.rights) +
    row('Сначала нужны', c.depends_on.map(a => _go.nodes.get(a)?.title || goWhere(a)).join(', ')) + row('Последствия', c.consequence);
}

async function goBindSheet(ref) {
  const n = _go.nodes.get(_goRefs[ref]);
  if (_go.draft) return toast('Сначала сохраните черновик: привязка относится к сохранённой версии');
  goSheet('Привязать готовый ресурс', `<p class="go-dim">Выберите свой ${{channel: 'канал', group: 'чат', bot: 'бот'}[n.kind]}, который уже выполняет роль «${UI.esc(n.component_title)}». В Telegram ничего не изменится.</p>
    <input class="inp" type="search" placeholder="Название или @адрес" aria-label="Поиск ресурса" oninput="goBindFind(this.value)"><div id="goBindList"></div>`);
  _goBind = {ref, kind: n.kind, q: '', rows: [], seq: 0};
  goBindLoad();
}
let _goBind = null, _goFind = 0;
function goBindFind(value) {
  clearTimeout(_goFind);
  _goFind = setTimeout(() => { Object.assign(_goBind, {q: value.trim(), rows: []}); goBindLoad(); }, 300);
}
async function goBindLoad() {
  const b = _goBind, seq = ++b.seq;
  if (!b.rows.length) txt('goBindList', goWait());
  try {
    const d = await api(`/api/miniapp/geo_os/objects?kind=${b.kind}&q=${encodeURIComponent(b.q)}&limit=50&offset=${b.rows.length}`);
    if (b !== _goBind || seq !== b.seq) return;
    b.rows.push(...d.objects);
    txt('goBindList', b.rows.map(o => `<button type="button" class="go-row" onclick="${UI.call('goBind', b.ref, o.id)}"><span class="go-row-main"><b>${UI.esc(o.title || 'Без названия')}</b>
      <span class="go-dim">${o.username ? '@' + UI.esc(o.username) : 'без адреса'}</span></span></button>`).join('') +
      UI.more({shown: b.rows.length, total: d.total, fn: 'goBindLoad'}) || UI.empty('Ничего не нашлось.'));
  } catch (e) { if (b === _goBind) txt('goBindList', errHtml(errRu(e, 'Список не загрузился'), retryCall('goBindLoad'))); }
}

async function goSend(path, body, done) {
  const p = _go;
  try {
    const d = await api(path, {method: 'POST', body: JSON.stringify(body)});
    if (done) toast(done);
    return d;
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не получилось'));
    // 409 — состояние уже другое: показываем настоящее, а не то, что было на экране.
    if (e.status === 409) { closeModal('goMbg'); await _goLoad(p); }
    return null;
  }
}
async function goBind(ref, id) {
  if (await goSend(`/api/miniapp/geo_os/${_go.id}/bind`, {address: _goRefs[ref], managed_id: id}, '✅ Ресурс привязан')) { closeModal('goMbg'); _goLoad(_go); }
}
async function goUnbind(ref) {
  if (_go.draft) return toast('Сначала сохраните черновик: привязка относится к сохранённой версии');
  if (!await askConfirm('Снять привязку? Ресурс вернётся в план, и его можно будет создать заново. Сначала убедитесь, что в Telegram его нет: иначе появится второй такой же.')) return;
  if (await goSend(`/api/miniapp/geo_os/${_go.id}/unbind`, {address: _goRefs[ref]}, 'Привязка снята')) { closeModal('goMbg'); _goLoad(_go); }
}
