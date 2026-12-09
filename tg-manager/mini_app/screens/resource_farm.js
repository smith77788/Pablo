// Ферма отлёжки (services/resource_farm*, /api/miniapp/farm/*).
// Каналы, группы и боты, которые система создаёт по кругу с флота, ведёт
// ежедневными публикациями и живой активностью, а по заказу сама делит между
// получателями и передаёт владельца (2FA вводится автоматически).
// Вкладки: Ресурсы · Создание · Выдача · Контент.
'use strict';

let FARM_TAB = 'res';
let FARM_META = null;
let FARM_FILTER = { kind: '', status: '', min_age: 0, sort: 'created_desc', q: '' };
let FARM_LIST = [];
let FARM_TOTAL = 0;
let FARM_ORDER_OPEN = 0;
let FARM_PROFILE_EDIT = null;
let FARM_READ = 0, FARM_SCOPE = null, FARM_MORE = false;
let FARM_SUM = null;

const FARM_INP = 'width:100%;box-sizing:border-box;background:var(--bg3);border:1px solid var(--border-input);' +
  'border-radius:8px;padding:8px;font-size:13px;color:var(--text);outline:none';
const FARM_STATUS_ICO = { warming: '🌱', ready: '✅', reserved: '📦', transferring: '🔄',
  transferred: '📤', confirmed: '🤝', failed: '⚠️', creating: '⏳' };
const FARM_KIND_ICO = { channel: '📡', group: '👥', bot: '🤖' };

function _farmScreen() {
  let el = document.getElementById('s-farm');
  if (el) return el;
  el = document.createElement('div');
  el.className = 'screen';
  el.id = 's-farm';
  el.innerHTML =
    '<div class="hdr">' +
      '<div class="hdr-burger" onclick="back()">‹</div>' +
      '<div class="hdr-title">🌾 Ферма отлёжки</div>' +
      '<div class="hdr-burger" onclick="farmRender()" title="Обновить">⟳</div>' +
    '</div>' +
    '<div class="sb"><div id="farm-tabs" style="padding:6px 0"></div>' +
    '<div id="farm-body" class="sb-pass" style="padding:6px 0"></div></div>';
  document.body.appendChild(el);
  return el;
}

function _farmCurrent(read, scope) {
  return read === FARM_READ && STACK.at(-1) === 's-farm' && scope === _editorAuth() && !!scope.token;
}

function openResourceFarm(tab) {
  FARM_TAB = ['create','orders','content'].includes(tab) ? tab : 'res';
  _farmScreen();
  push('s-farm');
  return farmRender();
}

function farmTab(t) { FARM_TAB = t; return farmRender(); }

async function farmRender() {
  const scope = _editorAuth(), read = ++FARM_READ, tab = FARM_TAB;
  FARM_MORE = false;
  if (scope !== FARM_SCOPE) {
    FARM_SCOPE = scope;
    FARM_META = FARM_SUM = FARM_PROFILE_EDIT = null;
    FARM_LIST = []; FARM_TOTAL = FARM_ORDER_OPEN = 0;
    FARM_FILTER = {kind:'',status:'',min_age:0,sort:'created_desc',q:''};
  }
  const tabs = document.getElementById('farm-tabs'), body = document.getElementById('farm-body');
  if (!body || !_farmCurrent(read,scope)) return;
  if (tabs) tabs.innerHTML = UI.segmented([
    { value: 'res', label: 'Ресурсы' }, { value: 'create', label: 'Создание' },
    { value: 'orders', label: 'Выдача' }, { value: 'content', label: 'Контент' },
  ], tab, 'farmTab');
  body.innerHTML = UI.skeleton(4);
  try {
    if (tab === 'res') {
      FARM_SUM = null;
      api('/api/miniapp/farm/summary',{editorScope:scope}).then(sum => {
        if (_farmCurrent(read,scope)) { FARM_SUM=sum; txt('farm-summary',_farmOverview()); }
      }).catch(() => {
        if (_farmCurrent(read,scope)) { FARM_SUM=false; txt('farm-summary',_farmOverview()); }
      });
      const list = await _farmResourcePage(0);
      if (!_farmCurrent(read,scope)) return;
      FARM_LIST = list.items;
      FARM_TOTAL = list.total;
      body.innerHTML = _farmResources();
      return;
    }
    if (!FARM_META) {
      const meta = await api('/api/miniapp/farm/meta',{editorScope:scope});
      if (!_farmCurrent(read,scope)) return;
      FARM_META = meta;
    }
    const html = tab === 'create' ? await _farmCreate() :
      tab === 'orders' ? await (FARM_ORDER_OPEN ? _farmOrderDetail(FARM_ORDER_OPEN) : _farmOrders()) :
      await _farmContent();
    if (_farmCurrent(read,scope)) body.innerHTML = html;
  } catch (e) {
    if (_farmCurrent(read,scope)) body.innerHTML = errHtml(errRu(e, 'Ферма не загрузилась'), 'farmRender()');
  }
}

// ── Ресурсы ──────────────────────────────────────────────────────────────────

function _farmQuery(offset) {
  const f = FARM_FILTER;
  const p = new URLSearchParams();
  if (f.kind) p.set('kind', f.kind);
  if (f.status) p.set('status', f.status);
  if (f.min_age) p.set('min_age', String(f.min_age));
  if (f.q) p.set('q', f.q);
  p.set('sort', f.sort || 'created_desc');
  p.set('limit', '100');
  p.set('offset', String(offset || 0));
  return p.toString();
}

async function _farmResourcePage(offset) {
  const list = await api('/api/miniapp/farm/resources?' + _farmQuery(offset),{editorScope:FARM_SCOPE});
  if (!Array.isArray(list.items) || !Number.isSafeInteger(list.total) || list.total < 0 || list.offset !== offset)
    throw Error('Список ресурсов не подтверждён');
  return list;
}

function _farmOverview() {
  if (!FARM_SUM) return '<div role="status" class="field-note">' +
    (FARM_SUM === false ? 'Сводка недоступна. Список можно просматривать.' : 'Загрузка сводки…') + '</div>';
  const t = FARM_SUM.totals || {};
  let h = UI.stats([
    { ico: '🌱', label: 'Отлёживается', value: UI.num(t.warming || 0), fn: 'farmSetStatus', args: ['warming'] },
    { ico: '✅', label: 'Готово', value: UI.num(t.ready || 0), fn: 'farmSetStatus', args: ['ready'] },
    { ico: '📦', label: 'В заказах', value: UI.num(t.reserved || 0), fn: 'farmSetStatus', args: ['reserved'] },
    { ico: '🔄', label: 'Передаётся', value: UI.num(t.transferring || 0), fn: 'farmSetStatus', args: ['transferring'] },
    { ico: '📤', label: 'Передано', value: UI.num(t.transferred || 0), fn: 'farmSetStatus', args: ['transferred'] },
    { ico: '🤝', label: 'Подтверждено', value: UI.num(t.confirmed || 0), fn: 'farmSetStatus', args: ['confirmed'] },
  ]);
  const ra = FARM_SUM.ready_age || {};
  const kinds = (FARM_META && FARM_META.kinds) || { channel: 'Канал', group: 'Группа', bot: 'Бот' };
  const ageLine = Object.keys(kinds).map(k => kinds[k] + 'ы: готово от месяца ' + UI.num((ra[k] || {}).m1 || 0) +
    ', от года ' + UI.num((ra[k] || {}).y1 || 0)).join(' · ');
  h += '<div style="font-size:12px;color:var(--hint);margin:6px 2px 10px">' + UI.esc(ageLine) + '</div>';
  return h;
}

function _farmResources() {
  let h = '<div id="farm-summary">' + _farmOverview() + '</div>' + _farmFilters();
  if (!FARM_LIST.length) {
    h += UI.empty(FARM_FILTER.kind || FARM_FILTER.status || FARM_FILTER.min_age || FARM_FILTER.q
      ? 'В этом срезе ресурсов нет' : 'Ферма пуста — создайте первые ресурсы на вкладке «Создание»');
    return h;
  }
  return h + FARM_LIST.map(_farmRow).join('') + _farmPager();
}

const _farmPager=()=>UI.more({shown:FARM_LIST.length,total:FARM_TOTAL,fn:'farmMore'});

function _farmFilters() {
  const st = {warming:'Отлёживается',ready:'Готово',reserved:'В заказах',transferring:'Передаётся',
    transferred:'Передано',confirmed:'Подтверждено',failed:'Ошибка'};
  const kinds = {channel:'Канал',group:'Группа',bot:'Бот'};
  const sel = (id, opts, val, all) => '<select id="' + id + '" onchange="farmApplyFilter()" style="' + FARM_INP + ';flex:1 1 30%">' +
    '<option value="">' + UI.esc(all) + '</option>' +
    Object.keys(opts).filter(k => k !== 'creating').map(k => '<option value="' + UI.esc(k) + '"' + (k === val ? ' selected' : '') + '>' + UI.esc(opts[k]) + '</option>').join('') +
    '</select>';
  const sorts = { created_desc: 'Сначала новые', created_asc: 'Сначала старые', readiness_desc: 'По готовности',
    last_post_desc: 'По последнему посту', status: 'По статусу' };
  return '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">' +
    sel('farm-f-kind', kinds, FARM_FILTER.kind, 'Все типы') +
    sel('farm-f-status', st, FARM_FILTER.status, 'Все статусы') +
    '<select id="farm-f-sort" onchange="farmApplyFilter()" style="' + FARM_INP + ';flex:1 1 30%">' +
      Object.keys(sorts).map(k => '<option value="' + k + '"' + (k === FARM_FILTER.sort ? ' selected' : '') + '>' + sorts[k] + '</option>').join('') +
    '</select>' +
    '<input id="farm-f-age" type="number" min="0" placeholder="Возраст от, дн." value="' + (FARM_FILTER.min_age || '') + '" onchange="farmApplyFilter()" style="' + FARM_INP + ';flex:1 1 40%">' +
    '<input id="farm-f-q" type="search" placeholder="Название, @ник, получатель" value="' + UI.esc(FARM_FILTER.q) + '" onchange="farmApplyFilter()" style="' + FARM_INP + ';flex:1 1 55%">' +
    '</div><div style="display:flex;gap:6px;margin-bottom:10px">' +
    UI.button('⬇️ Выгрузить CSV', 'farmExport') + '</div>';
}

function _farmRow(r) {
  const link = r.username ? '@' + r.username : (r.bot_username ? '@' + r.bot_username : '');
  const bar = '<div style="height:4px;border-radius:2px;background:var(--bg3);margin-top:4px"><div style="height:4px;border-radius:2px;width:' +
    Math.max(0, Math.min(100, r.readiness || 0)) + '%;background:' + (r.status === 'ready' ? 'var(--green)' : 'var(--accent)') + '"></div></div>';
  const meta = [
    (FARM_STATUS_ICO[r.status] || '') + ' ' + (r.status_label || r.status),
    'возраст ' + UI.num(r.age_days) + ' дн.',
    'постов ' + UI.num(r.posts_total),
    r.members ? 'флот в ресурсе ' + UI.num(r.members) : '',
    r.recipient ? '→ @' + r.recipient : '',
  ].filter(Boolean).join(' · ');
  const publicName = r.username || r.bot_username;
  const publicLink = /^[A-Za-z0-9_]{4,32}$/.test(publicName || '')
    ? '<a class="btn btn-s" target="_blank" rel="noopener noreferrer" href="https://t.me/' + publicName + '">Открыть в Telegram</a>'
    : '<span class="field-note">Публичный адрес не записан.</span>';
  return '<details class="farm-resource"><summary class="row" style="align-items:flex-start">'  +
    '<div class="row-ico">' + (FARM_KIND_ICO[r.kind] || '•') + '</div>' +
    '<div class="row-body"><div class="row-name">' + UI.esc(r.title || ('#' + r.id)) + (link ? ' <span style="color:var(--hint)">' + UI.esc(link) + '</span>' : '') + '</div>' +
    '<div class="row-val">' + UI.esc(meta) + '</div>' +
    '<div class="row-val" style="color:var(--hint)">создан ' + UI.esc((r.created_at || '').slice(0, 10)) +
      (r.creator_phone ? ' · аккаунт ' + UI.esc(r.creator_username ? '@' + r.creator_username : r.creator_phone) : '') +
      ' · готовность ' + UI.num(r.readiness) + '%</div>' + bar +
    (r.last_error && r.status !== 'confirmed' ? '<div class="row-val" style="color:var(--yellow)">⚠️ ' + UI.esc(r.last_error) + '</div>' : '') +
    '</div></summary><div class="field-note">' + publicLink + '</div>' + '</details>';
}

function farmSetStatus(st) { FARM_FILTER.status = st; FARM_TAB = 'res'; farmRender(); }

function farmApplyFilter() {
  FARM_FILTER = {
    kind: (document.getElementById('farm-f-kind') || {}).value || '',
    status: (document.getElementById('farm-f-status') || {}).value || '',
    sort: (document.getElementById('farm-f-sort') || {}).value || 'created_desc',
    min_age: parseInt((document.getElementById('farm-f-age') || {}).value || '0', 10) || 0,
    q: ((document.getElementById('farm-f-q') || {}).value || '').trim(),
  };
  farmRender();
}

async function farmMore() {
  const pager=document.querySelector('#farm-body>.ui-more'), read=FARM_READ, scope=FARM_SCOPE;
  if (!pager || FARM_MORE || !_farmCurrent(read,scope)) return;
  FARM_MORE = true;
  try {
    const list = await _farmResourcePage(FARM_LIST.length);
    if (!_farmCurrent(read,scope)) return;
    const ids=FARM_LIST.concat(list.items).map(r=>r.resource_id_text||(Number.isSafeInteger(r.id)&&String(r.id)));
    if (!list.items.length||ids.includes(false)||new Set(ids).size!==ids.length) return toast('Обновите Ферму.');
    const last=pager.contains(document.activeElement)&&pager.previousElementSibling;
    pager.insertAdjacentHTML('beforebegin',list.items.map(_farmRow).join(''));
    FARM_LIST.push(...list.items); FARM_TOTAL = list.total;
    pager.outerHTML=_farmPager();
    last?.nextElementSibling?.firstElementChild?.focus();
  } catch (e) {
    if (_farmCurrent(read,scope)) toast(errRu(e, 'Не загрузилось'));
  } finally {
    if (_farmCurrent(read,scope)) FARM_MORE = false;
  }
}

async function farmExport() {
  try {
    const d = await api('/api/miniapp/farm/export?' + _farmQuery(0));
    const blob = new Blob(['﻿' + (d.csv || '')], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'ферма-ресурсы.csv';
    document.body.appendChild(a); a.click(); a.remove();
  } catch (e) { toast(errRu(e, 'Выгрузка не удалась')); }
}

// ── Создание ─────────────────────────────────────────────────────────────────

async function _farmCreate() {
  const [jobs, profs] = await Promise.all([api('/api/miniapp/farm/jobs'), api('/api/miniapp/farm/profiles')]);
  const accs = (FARM_META && FARM_META.accounts) || [];
  const prem = accs.filter(a => a.is_premium).length;
  let h = UI.block('Новое задание',
    '<div style="font-size:12px;color:var(--hint);margin-bottom:8px">Ресурсы создаются по кругу: по одному с каждого аккаунта. ' +
    'Аккаунт на паузе Telegram (FloodWait, «подождите» от BotFather) пропускается до её конца — работает следующий. ' +
    'Ботов: до 20 на Premium-аккаунт, до 10 без Premium.</div>' +
    '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
    '<select id="farm-c-kind" style="' + FARM_INP + ';flex:1 1 45%"><option value="channel">📡 Каналы</option><option value="group">👥 Группы</option><option value="bot">🤖 Боты</option></select>' +
    '<input id="farm-c-count" type="number" min="1" max="5000" placeholder="Сколько создать" style="' + FARM_INP + ';flex:1 1 45%">' +
    '<input id="farm-c-cap" type="number" min="1" max="200" value="25" title="Предел в сутки на аккаунт" style="' + FARM_INP + ';flex:1 1 45%">' +
    '<input id="farm-c-par" type="number" min="1" max="50" value="3" title="Аккаунтов одновременно" style="' + FARM_INP + ';flex:1 1 45%">' +
    '<div style="font-size:11px;color:var(--hint);flex:1 1 100%">Выше: предел созданий в сутки на один аккаунт · сколько аккаунтов работают одновременно</div>' +
    '<input id="farm-c-base" placeholder="Тема или основа названий (ИИ придумает уникальные)" style="' + FARM_INP + ';flex:1 1 100%">' +
    '<select id="farm-c-prof" style="' + FARM_INP + ';flex:1 1 100%"><option value="">Без профиля контента (средний пресет)</option>' +
      (profs.items || []).map(p => '<option value="' + p.id + '">' + UI.esc(p.name) + '</option>').join('') + '</select>' +
    '</div>' +
    '<div style="margin:8px 0;font-size:13px">' +
      '<label style="display:block;padding:4px 0"><input type="checkbox" id="farm-c-ava" checked> Аватар</label>' +
      '<label style="display:block;padding:4px 0"><input type="checkbox" id="farm-c-pub"> Публичный @username (у владельца лимит публичных)</label>' +
      '<label style="display:block;padding:4px 0"><input type="checkbox" id="farm-c-disc"> Группа обсуждения к каналу</label>' +
    '</div>' +
    '<div style="font-size:12px;color:var(--hint);margin-bottom:6px">Аккаунты: все живые (' + UI.num(accs.length) + ', Premium ' + UI.num(prem) + '). ' +
      'Чтобы взять только часть — отметьте ниже.</div>' +
    '<div style="max-height:180px;overflow:auto;margin-bottom:8px">' +
      accs.map(a => '<label style="display:block;font-size:12px;padding:3px 0"><input type="checkbox" class="farm-c-acc" value="' + a.id + '"> ' +
        UI.esc(a.username ? '@' + a.username : (a.phone || ('#' + a.id))) + (a.is_premium ? ' ⭐' : '') + (a.twofa_saved ? ' 🔐' : '') + '</label>').join('') +
    '</div>' +
    UI.button('🚀 Запустить создание', 'farmCreateJob'));
  const items = jobs.items || [];
  h += UI.block('Задания', items.length ? items.map(j =>
    '<div class="row"><div class="row-ico">' + (FARM_KIND_ICO[j.kind] || '•') + '</div><div class="row-body">' +
    '<div class="row-name">#' + j.id + ' · ' + UI.num(j.made) + ' из ' + UI.num(j.requested) + (j.failed ? ' · ошибок ' + UI.num(j.failed) : '') + '</div>' +
    '<div class="row-val">' + UI.esc({ active: 'Идёт', paused: 'На паузе', done: 'Выполнено', cancelled: 'Отменено' }[j.status] || j.status) +
    ' · до ' + UI.num(j.daily_cap) + ' в сутки на аккаунт · одновременно ' + UI.num(j.concurrency) + '</div>' +
    '</div><div class="row-right">' +
      (j.status === 'active' ? UI.button('⏸', 'farmJobStatus', j.id, 'paused') : '') +
      (j.status === 'paused' ? UI.button('▶️', 'farmJobStatus', j.id, 'active') : '') +
      (['active', 'paused'].includes(j.status) ? UI.button('✖️', 'farmJobStatus', j.id, 'cancelled') : '') +
    '</div></div>').join('') : UI.empty('Заданий пока нет'));
  return h;
}

async function farmCreateJob() {
  const v = id => (document.getElementById(id) || {}).value;
  const ch = id => !!(document.getElementById(id) || {}).checked;
  const accIds = Array.from(document.querySelectorAll('.farm-c-acc:checked')).map(x => parseInt(x.value, 10));
  const body = {
    kind: v('farm-c-kind'), count: parseInt(v('farm-c-count') || '0', 10),
    daily_cap: parseInt(v('farm-c-cap') || '25', 10), concurrency: parseInt(v('farm-c-par') || '3', 10),
    title_base: v('farm-c-base') || '', profile_id: v('farm-c-prof') ? parseInt(v('farm-c-prof'), 10) : null,
    with_avatar: ch('farm-c-ava'), make_public: ch('farm-c-pub'), with_discussion: ch('farm-c-disc'),
    account_ids: accIds,
  };
  if (!body.count) { toast('Укажите, сколько ресурсов создать'); return; }
  try {
    await api('/api/miniapp/farm/jobs', { method: 'POST', body: JSON.stringify(body) });
    toast('Задание запущено');
    farmRender();
  } catch (e) { toast(errRu(e, 'Задание не создано')); }
}

async function farmJobStatus(id, status) {
  if (status === 'cancelled' && !await askConfirm('Отменить задание? Уже созданные ресурсы останутся на ферме.')) return;
  try {
    await api('/api/miniapp/farm/jobs/' + id + '/status', { method: 'POST', body: JSON.stringify({ status }) });
    farmRender();
  } catch (e) { toast(errRu(e, 'Не изменилось')); }
}

// ── Выдача ───────────────────────────────────────────────────────────────────

async function _farmOrders() {
  const d = await api('/api/miniapp/farm/orders');
  const paces = (FARM_META && FARM_META.paces) || { careful: 'Бережный', normal: 'Обычный', fast: 'Быстрый' };
  let h = UI.block('Новый заказ на выдачу',
    '<div style="font-size:12px;color:var(--hint);margin-bottom:8px">Система подберёт готовые ресурсы нужного возраста, ' +
    'поделит поровну между получателями и передаст владельца сама, вводя пароль 2FA. Передачи разносятся во времени ' +
    'по отправителю, получателю и всему флоту. Первые 3 — пробные: если не прошли, заказ встанет на паузу с причиной.</div>' +
    '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
    '<select id="farm-o-kind" style="' + FARM_INP + ';flex:1 1 45%"><option value="channel">📡 Каналы</option><option value="group">👥 Группы</option><option value="bot">🤖 Боты</option></select>' +
    '<input id="farm-o-qty" type="number" min="1" placeholder="Сколько нужно" style="' + FARM_INP + ';flex:1 1 45%">' +
    '<input id="farm-o-age" type="number" min="21" value="21" title="Возраст от, дней" style="' + FARM_INP + ';flex:1 1 45%">' +
    '<select id="farm-o-pace" style="' + FARM_INP + ';flex:1 1 45%">' + Object.keys(paces).map(k => '<option value="' + k + '">Темп: ' + UI.esc(paces[k]) + '</option>').join('') + '</select>' +
    '<div style="font-size:11px;color:var(--hint);flex:1 1 100%">Возраст от, дней: 30 — от месяца, 365 — от года (не меньше 21)</div>' +
    '<textarea id="farm-o-rcp" rows="4" placeholder="Получатели: @ники или ссылки t.me, по одному в строке" style="' + FARM_INP + ';flex:1 1 100%"></textarea>' +
    '<input id="farm-o-cap" type="number" min="1" value="450" title="Не больше на одного получателя" style="' + FARM_INP + ';flex:1 1 45%">' +
    '<label style="flex:1 1 45%;font-size:12px;padding:8px 0"><input type="checkbox" id="farm-o-fill" checked> Дособирать по мере созревания</label>' +
    '</div>' + UI.button('📦 Создать заказ', 'farmCreateOrder'));
  const items = d.items || [];
  h += UI.block('Заказы', items.length ? items.map(o =>
    '<div class="row" onclick="farmOpenOrder(' + o.id + ')" style="cursor:pointer"><div class="row-ico">' + (FARM_KIND_ICO[o.kind] || '•') + '</div><div class="row-body">' +
    '<div class="row-name">#' + o.id + ' · ' + UI.num(o.quantity) + ' шт. от ' + UI.num(o.min_age_days) + ' дн. → ' + UI.num(o.recipients_n) + ' получателей</div>' +
    '<div class="row-val">' + UI.esc(o.status_label) + ' · передано ' + UI.num(o.done_n) + ' · подтверждено ' + UI.num(o.confirmed_n) +
    ' · в очереди ' + UI.num(o.pending_n) + (o.failed_n ? ' · ошибок ' + UI.num(o.failed_n) : '') + '</div>' +
    (o.stop_reason ? '<div class="row-val" style="color:var(--yellow)">⚠️ ' + UI.esc(o.stop_reason) + '</div>' : '') +
    '</div><div class="row-right">›</div></div>').join('') : UI.empty('Заказов пока нет'));
  return h;
}

async function farmCreateOrder() {
  const v = id => (document.getElementById(id) || {}).value;
  const body = {
    kind: v('farm-o-kind'), quantity: parseInt(v('farm-o-qty') || '0', 10),
    min_age_days: parseInt(v('farm-o-age') || '21', 10), pace: v('farm-o-pace'),
    recipients: v('farm-o-rcp') || '', per_recipient_cap: parseInt(v('farm-o-cap') || '450', 10),
    auto_fill: !!(document.getElementById('farm-o-fill') || {}).checked,
  };
  if (!body.quantity) { toast('Укажите количество'); return; }
  try {
    const r = await api('/api/miniapp/farm/orders', { method: 'POST', body: JSON.stringify(body) });
    toast('Заказ создан: подобрано ' + (r.reserved || 0) + ' из ' + body.quantity +
      (r.bad && r.bad.length ? '. Не распознано получателей: ' + r.bad.length : ''));
    FARM_ORDER_OPEN = r.order && r.order.id || 0;
    farmRender();
  } catch (e) { toast(errRu(e, 'Заказ не создан')); }
}

function farmOpenOrder(id) { FARM_ORDER_OPEN = id; farmRender(); }
function farmCloseOrder() { FARM_ORDER_OPEN = 0; farmRender(); }

async function _farmOrderDetail(id) {
  const d = (await api('/api/miniapp/farm/orders/' + id)).order;
  const c = d.counts || {};
  const L = d.item_labels || {};
  let h = '<button class="btn btn-s" style="width:100%;font-size:13px;padding:9px 6px;margin-bottom:8px" onclick="farmCloseOrder()">← Все заказы</button>';
  h += '<div style="font-size:15px;font-weight:600">Заказ #' + d.id + ' · ' + UI.esc(d.status_label) + '</div>';
  if (d.stop_reason) h += UI.alert({ severity: 'high', title: 'Заказ остановлен', detail: d.stop_reason });
  h += UI.stats([
    { ico: '⏳', label: 'В очереди', value: UI.num((c.planned || 0) + (c.transferring || 0)) },
    { ico: '🔗', label: 'Ждут вступления', value: UI.num(c.awaiting_join || 0) },
    { ico: '📤', label: 'Переданы', value: UI.num(c.transferred || 0) },
    { ico: '🤝', label: 'Подтверждены', value: UI.num(c.confirmed || 0) },
  ]);
  if (d.shortfall) h += '<div style="font-size:12px;color:var(--hint);margin:6px 2px">Не хватает готовых ресурсов: ' + UI.num(d.shortfall) +
    (d.auto_fill ? ' — дособерутся по мере созревания' : '') + '</div>';
  h += '<div style="display:flex;gap:6px;flex-wrap:wrap;margin:8px 0">' +
    (d.status === 'running' ? UI.button('⏸ Пауза', 'farmOrderStatus', d.id, 'paused') : '') +
    (d.status === 'paused' ? UI.button('▶️ Продолжить', 'farmOrderStatus', d.id, 'running') : '') +
    (c.transferred ? UI.button('✅ Подтвердить все полученные', 'farmConfirmOrder', d.id) : '') +
    (['running', 'paused'].includes(d.status) ? UI.button('✖️ Отменить', 'farmOrderStatus', d.id, 'cancelled') : '') + '</div>';
  h += UI.block('Получатели', (d.recipients || []).map(r =>
    '<div class="row"><div class="row-body"><div class="row-name">@' + UI.esc(r.username) + (r.is_full ? ' · заполнен' : '') + '</div>' +
    '<div class="row-val">положено ' + UI.num(r.quota) + ' · получено ' + UI.num(r.received) + ' · подтверждено ' + UI.num(r.confirmed) +
    ' · в очереди ' + UI.num(r.pending) + '</div></div><div class="row-right">' +
    (r.received > r.confirmed ? UI.button('✅', 'farmConfirmRecipient', r.id) : '') + '</div></div>').join(''));
  if ((d.awaiting_join || []).length) {
    h += UI.block('Ждут вступления получателя', '<div style="font-size:12px;color:var(--hint);margin-bottom:6px">' +
      'Приватность получателя не даёт назначить его админом. Откройте ссылку с аккаунта-получателя — передача продолжится сама.</div>' +
      d.awaiting_join.map(w => '<div class="row"><div class="row-body"><div class="row-name">@' + UI.esc(w.username) + ' · ' + UI.esc(w.title) + '</div>' +
        '<div class="row-val" style="word-break:break-all">' + UI.esc(w.invite_link || 'ссылка готовится') + '</div></div></div>').join(''));
  }
  h += '<div style="font-size:11px;color:var(--hint);margin-top:6px">' + Object.keys(L).map(k => UI.esc(L[k]) + ': ' + UI.num(c[k] || 0)).join(' · ') + '</div>';
  return h;
}

async function farmOrderStatus(id, status) {
  if (status === 'cancelled' && !await askConfirm('Отменить заказ? Невыданные ресурсы вернутся на ферму.')) return;
  try {
    await api('/api/miniapp/farm/orders/' + id + '/status', { method: 'POST', body: JSON.stringify({ status }) });
    farmRender();
  } catch (e) { toast(errRu(e, 'Не изменилось')); }
}

async function farmConfirmOrder(id) {
  if (!await askConfirm('Подтвердить получение всех переданных по заказу? После этого аккаунты-создатели выйдут из этих ресурсов.')) return;
  try {
    const r = await api('/api/miniapp/farm/confirm', { method: 'POST', body: JSON.stringify({ order_id: id }) });
    toast('Подтверждено: ' + (r.confirmed || 0));
    farmRender();
  } catch (e) { toast(errRu(e, 'Не подтвердилось')); }
}

async function farmConfirmRecipient(rid) {
  if (!await askConfirm('Подтвердить получение всех переданных этому получателю? После этого аккаунты-создатели выйдут из этих ресурсов.')) return;
  try {
    const r = await api('/api/miniapp/farm/confirm', { method: 'POST', body: JSON.stringify({ order_id: FARM_ORDER_OPEN, recipient_id: rid }) });
    toast('Подтверждено: ' + (r.confirmed || 0));
    farmRender();
  } catch (e) { toast(errRu(e, 'Не подтвердилось')); }
}

// ── Контент: профили (тема, пресет, доля ИИ, живость) и заготовки ─────────────

async function _farmContent() {
  const d = await api('/api/miniapp/farm/profiles');
  const presets = (FARM_META && FARM_META.presets) || {};
  const act = (FARM_META && FARM_META.activity) || {};
  const p = FARM_PROFILE_EDIT || { name: '', preset: 'medium', topic: '', ai_prompt: '', ai_share: 50, activity: 'normal', templates: [] };
  const opt = (o, val) => Object.keys(o).map(k => '<option value="' + k + '"' + (k === val ? ' selected' : '') + '>' + UI.esc(o[k]) + '</option>').join('');
  let h = UI.block(p.id ? 'Профиль #' + p.id : 'Новый профиль контента',
    '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
    '<input id="farm-p-name" placeholder="Название профиля" value="' + UI.esc(p.name) + '" style="' + FARM_INP + ';flex:1 1 100%">' +
    '<select id="farm-p-preset" style="' + FARM_INP + ';flex:1 1 45%">' + opt(Object.fromEntries(Object.entries(presets).map(([k, v]) => [k, 'Пресет: ' + v])), p.preset) + '</select>' +
    '<select id="farm-p-act" style="' + FARM_INP + ';flex:1 1 45%">' + opt(Object.fromEntries(Object.entries(act).map(([k, v]) => [k, 'Живость: ' + v])), p.activity) + '</select>' +
    '<input id="farm-p-topic" placeholder="Тема (о чём ресурсы)" value="' + UI.esc(p.topic) + '" style="' + FARM_INP + ';flex:1 1 100%">' +
    '<textarea id="farm-p-prompt" rows="2" placeholder="Пожелания к ИИ: тон, формат, рубрики" style="' + FARM_INP + ';flex:1 1 100%">' + UI.esc(p.ai_prompt) + '</textarea>' +
    '<label style="flex:1 1 100%;font-size:12px">Доля постов от ИИ: <b id="farm-p-share-v">' + (p.ai_share) + '%</b>' +
      '<input id="farm-p-share" type="range" min="0" max="100" step="10" value="' + p.ai_share + '" oninput="document.getElementById(\'farm-p-share-v\').textContent=this.value+\'%\'" style="width:100%"></label>' +
    '<textarea id="farm-p-tpl" rows="6" placeholder="Заготовки постов, разделяйте пустой строкой с тремя дефисами (---). Можно {вариант1|вариант2}." style="' + FARM_INP + ';flex:1 1 100%">' +
      UI.esc((p.templates || []).join('\n---\n')) + '</textarea>' +
    '</div>' + UI.button('💾 Сохранить профиль', 'farmSaveProfile') + (p.id ? UI.button('Новый', 'farmNewProfile') : ''));
  h += UI.block('Профили', (d.items || []).length ? d.items.map(x =>
    '<div class="row"><div class="row-body" onclick="farmEditProfile(' + x.id + ')" style="cursor:pointer"><div class="row-name">' + UI.esc(x.name) + '</div>' +
    '<div class="row-val">' + UI.esc((presets[x.preset] || x.preset) + ' · ИИ ' + x.ai_share + '% · заготовок ' + x.templates_n + ' · ресурсов ' + x.resources_n) + '</div></div>' +
    '<div class="row-right">' + UI.button('🗑', 'farmDeleteProfile', x.id) + '</div></div>').join('') : UI.empty('Профилей пока нет'));
  return h;
}

async function farmEditProfile(id) {
  try { FARM_PROFILE_EDIT = (await api('/api/miniapp/farm/profiles/' + id)).profile; farmRender(); }
  catch (e) { toast(errRu(e, 'Профиль не загрузился')); }
}

function farmNewProfile() { FARM_PROFILE_EDIT = null; farmRender(); }

async function farmSaveProfile() {
  const v = id => (document.getElementById(id) || {}).value || '';
  const body = {
    id: FARM_PROFILE_EDIT && FARM_PROFILE_EDIT.id || null,
    name: v('farm-p-name'), preset: v('farm-p-preset'), activity: v('farm-p-act'),
    topic: v('farm-p-topic'), ai_prompt: v('farm-p-prompt'), ai_share: parseInt(v('farm-p-share') || '50', 10),
    templates: v('farm-p-tpl').split(/\n-{3,}\n/).map(s => s.trim()).filter(Boolean),
  };
  try {
    const r = await api('/api/miniapp/farm/profiles', { method: 'POST', body: JSON.stringify(body) });
    FARM_PROFILE_EDIT = null;
    toast('Профиль сохранён');
    farmRender();
    return r;
  } catch (e) { toast(errRu(e, 'Не сохранено')); }
}

async function farmDeleteProfile(id) {
  if (!await askConfirm('Удалить профиль? Ресурсы останутся, но перейдут на средний пресет без заготовок.')) return;
  try { await api('/api/miniapp/farm/profiles/' + id, { method: 'DELETE' }); farmRender(); }
  catch (e) { toast(errRu(e, 'Не удалено')); }
}
