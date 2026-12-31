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
let FARM_READ = 0, FARM_SCOPE = null, FARM_MORE = null;
let FARM_SUM = null, FARM_FIRST = false;
let FARM_PIN_SCOPE = null, FARM_JOB_REVIEW = null;

const FARM_LABEL = {warming:'Отлёживается',ready:'Срок выдержан',reserved:'В заказах',transferring:'Передаётся',
    transferred:'Передано',confirmed:'Подтверждено',failed:'Ошибка'};
const FARM_STATUS_ICO = { warming: '🌱', ready: '✅', reserved: '📦', transferring: '🔄',
  transferred: '📤', confirmed: '🤝', failed: '⚠️', creating: '⏳' };
const FARM_KINDS = {channel:'Канал',group:'Группа',bot:'Бот'};
const FARM_KIND_ICO = { channel: '📡', group: '👥', bot: '🤖' };

function _farmScreen() {
  const body=_mountClassicScreen('s-farm','🌾 Ферма отлёжки',()=>farmRender(),{burger:true}).querySelector('#s-farm-body');
  if(body){
    body.id='farm-body';
    body.insertAdjacentHTML('beforebegin','<div id="farm-tabs" style="padding:6px 0"></div>');
  }
}

function _farmCurrent(read, scope) {
  return read === FARM_READ && STACK.at(-1) === 's-farm' && scope === _editorAuth() && scope.token && scope.proof===_deviceProof;
}

function openResourceFarm(tab) {
  FARM_TAB = ['create','orders','content'].includes(tab) ? tab : 'res';
  _farmScreen();
  push('s-farm');
  return farmRender();
}

function farmTab(t) { FARM_TAB = t; return farmRender(); }

function _farmView(read,scope) {
  const rev=STACK_REV;
  return ()=>rev===STACK_REV && _farmCurrent(read,scope);
}

function _farmSummary(scope,active) {
  api('/api/miniapp/farm/summary',{editorScope:scope,editorActive:active}).catch(()=>false).then(sum=>{
    if(active()) { FARM_SUM=sum; txt('farm-summary',_farmOverview()); }
  });
  _farmPosting(scope,active);
}

// Как идёт НАПОЛНЕНИЕ ресурсов: журнал постов фермы не читал ни один экран, и
// «отлёживается» выглядело одинаково и когда посты идут, и когда их нет вовсе.
// Пустой ресурс Telegram считает свежим — тогда вся отлёжка впустую.
// GET /api/miniapp/farm/posting
function _farmPosting(scope,active) {
  api('/api/miniapp/farm/posting?days=' + (window._FARM_POST_DAYS || 7),
      {editorScope:scope,editorActive:active})
    .catch(()=>false)
    .then(d=>{ if(active()) { window._FARM_POST=d; txt('farm-posting',_farmPostingHtml()); } });
}

function farmPostingDays(days) {
  window._FARM_POST_DAYS = parseInt(days, 10) || 7;
  txt('farm-posting', '<div role="status" class="field-note">Загрузка…</div>');
  // Тот же сторож сеанса, что и у сводки: ответ на старый сеанс не рисуем.
  _farmPosting(FARM_SCOPE, _farmView(FARM_READ, FARM_SCOPE));
}

function _farmPostingHtml() {
  const d = window._FARM_POST;
  if (d === false) return '<div class="field-note">Журнал наполнения недоступен — '
    + 'это не «постов нет».</div>';
  if (!d || d.ok !== true) return '';
  const head = '<div class="sec">📝 Как идёт наполнение</div>'
    + UI.segmented([{value:'7',label:'7 дней'},{value:'30',label:'30 дней'},
                    {value:'90',label:'90 дней'}], String(d.days||7), 'farmPostingDays');
  let h = head + '<div class="field-note">' + UI.esc(d.words || '') + '</div>';
  if ((d.failures||[]).length) {
    h += '<div class="lst">' + d.failures.map(f=>'<div class="row">'
      + '<div class="row-ico">🔴</div><div class="row-body">'
      + '<div class="row-name">' + UI.esc(f.title) + '</div>'
      + '<div class="row-val">' + UI.esc(f.words) + '</div></div></div>').join('')
      + '</div>';
    if (d.failed_total > d.failures.length) {
      h += '<div class="field-note">Показаны последние ' + UI.num(d.failures.length)
        + ' из ' + UI.num(d.failed_total) + ' отказов.</div>';
    }
  }
  return h + '<div class="field-note">' + UI.esc(d.note || '') + '</div>';
}

function _farmResume() {
  const scope=FARM_SCOPE, read=FARM_READ;
  if(!_farmCurrent(read,scope)) {
    const body=document.getElementById('farm-body');
    if(body) body.textContent='Заново откройте Mini App.';
    return;
  }
  if(FARM_FIRST) return farmRender();
  if(FARM_TAB!=='res') return;
  if(FARM_SUM===null && document.getElementById('farm-summary')) _farmSummary(scope,_farmView(read,scope));
}

async function farmRender() {
  const scope = _editorAuth(), read = ++FARM_READ, tab = FARM_TAB;
  const active=_farmView(read,scope);
  const visible=tab==='orders'?()=>_farmCurrent(read,scope):active;
  FARM_MORE = null; FARM_FIRST=false;
  if (scope !== FARM_SCOPE) {
    FARM_SCOPE = scope;
    FARM_META = FARM_SUM = FARM_PROFILE_EDIT = null;
    FARM_LIST = []; FARM_TOTAL = FARM_ORDER_OPEN = 0;
    FARM_FILTER = {kind:'',status:'',min_age:0,sort:'created_desc',q:''};
  }
  const tabs = document.getElementById('farm-tabs'), body = document.getElementById('farm-body');
  if (!body)return;
  if(!_farmCurrent(read,scope)) {
    body.textContent='Заново откройте Mini App.';return;
  }
  if (tabs) tabs.innerHTML = UI.segmented([
    { value: 'res', label: 'Ресурсы' }, { value: 'create', label: 'Создание' },
    { value: 'orders', label: 'Выдача' }, { value: 'content', label: 'Контент' },
  ], tab, 'farmTab');
  body.innerHTML = UI.skeleton(4);
  FARM_FIRST=tab!=='orders';
  try {
    if (tab === 'res') {
      FARM_SUM = null; FARM_FIRST=true;
      _farmSummary(scope,active);
      const list = await _farmResourcePage(0,active);
      if (!active()) return;
      FARM_FIRST=false;
      FARM_LIST = list.items;
      FARM_TOTAL = list.total;
      body.innerHTML = _farmResources();
      return;
    }
    if (!FARM_META) {
      const meta = await api('/api/miniapp/farm/meta',{editorScope:scope,
        editorActive:tab==='orders'?undefined:active});
      if (!visible()) return;
      FARM_META = meta;
    }
    const html = tab === 'create' ? await _farmCreate(scope,active) :
      tab === 'orders' ? await (FARM_ORDER_OPEN ? _farmOrderDetail(FARM_ORDER_OPEN) : _farmOrders()) :
      await _farmContent(scope,active);
    if (visible()) {
      FARM_FIRST=false;
      body.innerHTML = html;
    }
  } catch (e) {
    if (visible()) {
      FARM_FIRST=false;
      body.innerHTML = errHtml(errRu(e, 'Ферма не загрузилась'), 'farmRender()');
    }
  }
}

// ── Ресурсы ──────────────────────────────────────────────────────────────────

function _farmQuery(offset) {
  const p=new URLSearchParams({limit:100,offset:offset||0});
  for(const [key,value] of Object.entries(FARM_FILTER)) if(value) p.set(key,value);
  return p.toString();
}

async function _farmResourcePage(offset, editorActive) {
  const list = await api('/api/miniapp/farm/resources?' + _farmQuery(offset),{editorScope:FARM_SCOPE,editorActive});
  if (!Array.isArray(list.items) || !Number.isSafeInteger(list.total) || list.total < 0 || list.offset !== offset)
    throw Error('Список не подтверждён');
  return list;
}

function _farmOverview() {
  if (!FARM_SUM) return '<div role="status" class="field-note">' +
    (FARM_SUM === false ? 'Сводка недоступна.' : 'Загрузка сводки…') + '</div>';
  const h = UI.stats(Object.entries(FARM_LABEL).map(([k,label])=>({
    ico:FARM_STATUS_ICO[k],label,value:UI.num(FARM_SUM.totals?.[k]||0),fn:'farmSetStatus',args:[k],
  })));
  const ra = FARM_SUM.ready_age || {};
  const ageLine=Object.entries(FARM_KINDS).map(([k,label])=>label+': выдержано от месяца '+UI.num(ra[k]?.m1||0)+
    ', от года '+UI.num(ra[k]?.y1||0)).join(' · ');
  return h + '<div style="font-size:var(--fs-sm);color:var(--hint);margin:6px 2px 10px">' + UI.esc(ageLine) + '</div>';
}

function _farmResources() {
  const h = '<div class="ui-block" style="display:flex;gap:6px;flex-wrap:wrap">' + UI.button('Готовность и причины', 'openResourceLifecycle') +
    UI.button('Лаборатория: черновики и варианты', 'openResourceLab') + '</div>' +
    '<div id="farm-summary">' + _farmOverview() + '</div>'
    + '<div id="farm-posting"></div>' + _farmFilters();
  if (!FARM_LIST.length) return h + UI.empty(FARM_FILTER.kind || FARM_FILTER.status || FARM_FILTER.min_age || FARM_FILTER.q
    ? 'Нет подходящих ресурсов' : 'Ферма пуста. Откройте «Создание».');
  return h + '<button class="btn btn-s" type="button" onclick="farmAddPicked()">Сохранить в «Каналы и чаты»</button>' +
    FARM_LIST.map(_farmRow).join('') + _farmPager();
}

const _farmPager=()=>UI.more({shown:FARM_LIST.length,total:FARM_TOTAL,fn:'farmMore'});

function _farmFilters() {
  const sel = (id, opts, val, all) => '<select id="' + id + '" onchange="farmApplyFilter()" class="inp" style="flex:1 1 30%">' +
    (all ? '<option value="">' + UI.esc(all) + '</option>' : '') +
    Object.keys(opts).map(k => '<option value="' + UI.esc(k) + '"' + (k === val ? ' selected' : '') + '>' + UI.esc(opts[k]) + '</option>').join('') +
    '</select>';
  const sorts = { created_desc: 'Сначала новые', created_asc: 'Сначала старые', readiness_desc: 'По сроку отлёжки',
    last_post_desc: 'По последнему посту', status: 'По статусу' };
  return '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">' +
    sel('farm-f-kind', FARM_KINDS, FARM_FILTER.kind, 'Все типы') +
    sel('farm-f-status', FARM_LABEL, FARM_FILTER.status, 'Все статусы') +
    sel('farm-f-sort', sorts, FARM_FILTER.sort) +
    '<input id="farm-f-age" type="number" min="0" placeholder="Возраст от, дн." value="' + (FARM_FILTER.min_age || '') + '" onchange="farmApplyFilter()" class="inp" style="flex:1 1 40%">' +
    '<input id="farm-f-q" type="search" placeholder="Название, @ник, кому" value="' + UI.esc(FARM_FILTER.q) + '" onchange="farmApplyFilter()" class="inp" style="flex:1 1 55%">' +
    '</div><div style="display:flex;margin-bottom:10px">' +
    UI.button('⬇️ Выгрузить CSV', 'farmExport') + '</div>';
}

function _farmRow(r) {
  const link = r.username ? '@' + r.username : (r.bot_username ? '@' + r.bot_username : '');
  const bar = '<div class="prog"><div class="prog-fill" style="width:' +
    Math.max(0, Math.min(100, r.readiness || 0)) + '%;background:' + (r.status === 'ready' ? 'var(--green)' : 'var(--accent)') + '"></div></div>';
  const meta = [
    (FARM_STATUS_ICO[r.status] || '') + ' ' + (r.status_label || r.status),
    'возраст ' + UI.num(r.age_days) + ' дн.',
    'постов ' + UI.num(r.posts_total),
    r.members ? 'флот в ресурсе ' + UI.num(r.members) : '',
    r.recipient ? '→ @' + r.recipient : '',
  ].filter(Boolean).join(' · ');
  const publicLink = _farmPublicLink(r.username || r.bot_username) || 'Публичный адрес не записан.';
  const id = r.resource_id_text;
  const choice = _farmValidId(id) && ['channel','group'].includes(r.kind) && ['warming','ready'].includes(r.status)
    ? '<label class="chk-row tap-label"><input type="checkbox" name="farm-pick" value="'+id+'"> Выбрать для каталога</label>' : '';
  return '<details class="farm-resource"><summary class="row" style="align-items:flex-start">'  +
    '<div class="row-ico">' + (FARM_KIND_ICO[r.kind] || '•') + '</div>' +
    '<div class="row-body"><div class="row-name">' + UI.esc(r.title || ('#' + r.id)) + (link ? ' <span style="color:var(--hint)">' + UI.esc(link) + '</span>' : '') + '</div>' +
    '<div class="row-val">' + UI.esc(meta) + '</div>' +
    '<div class="row-val" style="color:var(--hint)">создан ' + UI.esc((r.created_at || '').slice(0, 10)) +
      (r.creator_phone ? ' · аккаунт ' + UI.esc(r.creator_username ? '@' + r.creator_username : r.creator_phone) : '') +
      ' · срок отлёжки ' + UI.num(r.readiness) + '%</div>' + bar +
    (r.last_error && r.status !== 'confirmed' ? '<div class="row-val" style="color:var(--yellow)">⚠️ ' + UI.esc(r.last_error) + '</div>' : '') +
    '</div></summary><div class="field-note">' + publicLink + '</div>' + choice +
    (_farmValidId(id) ? '<div class="ui-block">' + UI.button('Паспорт и настройки', 'openResourcePassport', 'farm', id) + '</div>' : '') + '</details>';
}

function farmSetStatus(st) { FARM_FILTER.status = st; FARM_TAB = 'res'; farmRender(); }

function farmApplyFilter() {
  const v=key=>document.getElementById('farm-f-'+key)?.value||'';
  FARM_FILTER = {kind:v('kind'),status:v('status'),sort:v('sort')||'created_desc',
    min_age:parseInt(v('age'),10)||0,q:v('q').trim()};
  farmRender();
}

async function farmMore() {
  const pager=document.querySelector('#farm-body>.ui-more'), read=FARM_READ, scope=FARM_SCOPE;
  const rev=STACK_REV;
  if (!pager || FARM_MORE?.rev===rev || !_farmCurrent(read,scope)) return;
  const flight=FARM_MORE={rev};
  const active=()=>FARM_MORE===flight && STACK_REV===rev && _farmCurrent(read,scope);
  try {
    const list = await _farmResourcePage(FARM_LIST.length,active);
    if (!active()) return;
    const rows=FARM_LIST.concat(list.items);
    const ids=rows.map(r=>r.resource_id_text||(Number.isSafeInteger(r.id)&&String(r.id)));
    if (!list.items.length||ids.includes(false)||new Set(ids).size!==ids.length) return toast('Обновите Ферму.');
    const last=pager.contains(document.activeElement)&&pager.previousElementSibling;
    pager.insertAdjacentHTML('beforebegin',list.items.map(_farmRow).join(''));
    FARM_LIST=rows; FARM_TOTAL=list.total;
    pager.outerHTML=_farmPager();
    last?.nextElementSibling?.firstElementChild?.focus();
  } catch (e) {
    if (active()) toast(errRu(e, 'Не загрузилось'));
  } finally {
    if (FARM_MORE===flight) FARM_MORE = null;
  }
}

function _farmValidId(id) { return typeof id==='string' && /^[1-9][0-9]{0,18}$/.test(id); }
function _farmPublicLink(name) {
  return /^[A-Za-z0-9_]{4,32}$/.test(name || '') ?
    '<a href="https://t.me/'+name+'" target="_blank" rel="noopener noreferrer">Открыть в Telegram</a>' : '';
}
function _farmPicked() {
  return [...document.querySelectorAll('#farm-body [name=farm-pick]:checked')].map(el=>el.value);
}
function farmScopeChanged(scope) {
  if (FARM_SCOPE && FARM_SCOPE!==scope) {
    FARM_JOB_REVIEW=null;
    txt('farm-body','Обновите Ферму.');
    FARM_LIST=[]; FARM_META=FARM_SUM=FARM_PROFILE_EDIT=null;
  }
  if (FARM_PIN_SCOPE && FARM_PIN_SCOPE!==scope) {
    const box=document.getElementById('chFarmPins');
    if(box){box.hidden=true;box.replaceChildren();}
    FARM_PIN_SCOPE=null;
  }
}
for(const event of ['focus','pageshow','storage']) window.addEventListener(event,()=>{if(FARM_SCOPE||FARM_PIN_SCOPE)_editorAuth();});
async function _farmPin(ids,pinned,scope,active) {
  if (!active() || !await askConfirm(pinned?'Сохранить ссылки в «Каналы и чаты»?':'Убрать ссылку из каталога?') || !active()) return;
  try {
    const r=await api('/api/miniapp/farm/catalogue',{method:'PUT',editorScope:scope,editorActive:active,
      body:JSON.stringify({ids,pinned})});
    if (active() && r.ok===true) {
      if (pinned) { toast(r.changed?'Добавлено в каталог: '+r.changed:'Уже в каталоге'); farmRender(); }
      else reloadChannels();
    }
  } catch(e) { if (active()) toast(errRu(e,'Проверьте, сохранились ли ссылки.')); }
}
function farmAddPicked() {
  const read=FARM_READ, scope=FARM_SCOPE, ids=_farmPicked();
  if(!ids.length || ids.length>50) { toast('Выберите 1–50 ресурсов'); return; }
  return _farmPin(ids,true,scope,()=>_farmCurrent(read,scope)&&ids.join()===_farmPicked().join());
}
async function farmCatalogueLoad(generation,query,filter,search) {
  const box=document.getElementById('chFarmPins'), scope=_editorAuth();
  if (!box || ['mine','foreign'].includes(filter) || !scope.token || scope.proof!==_deviceProof)return;
  const current=()=>_chCurrent(generation,query)&&scope===_editorAuth();
  let retry;
  async function loadFarmCatalogue(){
    const rev=STACK_REV, active=()=>rev===STACK_REV&&STACK.at(-1)==='s-channels'&&current();
    if(!active()) return;
    try {
      const d=await api('/api/miniapp/farm/catalogue?'+new URLSearchParams({q:search,kind:filter}),{editorScope:scope,editorActive:active});
      if(!active()) return;
      if(!Array.isArray(d.items)||d.items.some(r=>!_farmValidId(r?.id))) throw Error();
      const focus=document.activeElement===retry;
      const rows=d.items.map(r=>'<div class="row">'+UI.esc(r.title||'Канал')+
        ' · '+_farmPublicLink(r.username)+' <button class="btn btn-s" data-pin="'+r.id+
        '" onclick="farmRemoveBookmark(this)">Убрать</button></div>').join('');
      FARM_PIN_SCOPE=scope;
      box.hidden=!rows;
      box.innerHTML=rows?UI.block('Из Фермы','<p>Только ссылки.</p>'+rows+
        (d.more?'<p>До 100; уточните поиск.</p>':'')):'';
      if(focus)(box.querySelector('a,button')||document.getElementById('chSearch'))?.focus();
    }catch(_){
      if(!active()||retry) return;
      FARM_PIN_SCOPE=scope;
      box.innerHTML='<p role="status">Ссылки Фермы не загрузились.</p><button class="btn btn-s">Повторить</button>';
      box.hidden=false;
      retry=box.querySelector('button');
      retry.onclick=async()=>{
        if(!current()||!retry.isConnected||retry.hasAttribute('aria-disabled'))return;
        retry.setAttribute('aria-disabled','true');
        try{await loadFarmCatalogue();}finally{retry.removeAttribute('aria-disabled');}
      };
    }
  }
  await loadFarmCatalogue();
}
function farmRemoveBookmark(button) {
  const scope=FARM_PIN_SCOPE, id=button.dataset.pin;
  if (!_farmValidId(id)) return;
  return _farmPin([id],false,scope,()=>STACK.at(-1)==='s-channels'&&scope===_editorAuth()&&
    document.getElementById('chFarmPins')?.contains(button));
}

async function farmExport() {
  const read=FARM_READ, scope=FARM_SCOPE, rev=STACK_REV;
  const active=()=>rev===STACK_REV&&_farmCurrent(read,scope);
  if(!active()) return;
  try {
    const d=await api('/api/miniapp/farm/export?'+_farmQuery(0),{cache:'no-store',editorScope:scope,editorActive:active});
    if(!active()) return;
    if(typeof d?.csv!=='string') throw Error();
    const a=document.createElement('a');
    const url=URL.createObjectURL(new Blob(['﻿'+d.csv],{type:'text/csv;charset=utf-8'}));
    a.href=url; a.download='ферма-ресурсы.csv';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  } catch(e) { if(active()) toast(errRu(e,'Выгрузка не удалась')); }
}

// ── Создание ─────────────────────────────────────────────────────────────────

async function _farmCreate(editorScope,editorActive) {
  const opts={editorScope,editorActive};
  const [jobs, profs] = await Promise.all([api('/api/miniapp/farm/jobs',opts), api('/api/miniapp/farm/profiles',opts)]);
  const accs = (FARM_META && FARM_META.accounts) || [];
  const prem = accs.filter(a => a.is_premium).length;
  const field=(id,attrs,wide=false)=>'<input id="farm-c-'+id+'" class="inp" style="flex:1 1 '+
    (wide?100:45)+'%" '+attrs+'>';
  let h = UI.block('Новое задание',
    '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:8px">1 ресурс на аккаунт за круг. Лимит ботов: 10, с Premium — 20.</div>' +
    '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
    '<select id="farm-c-kind" onchange="document.getElementById(\'farm-c-short\').hidden=this.value!==\'bot\'" class="inp" style="flex:1 1 45%"><option value="channel">📡 Каналы</option><option value="group">👥 Группы</option><option value="bot">🤖 Боты</option></select>' +
    field('count','type="number" min="1" max="5000" placeholder="Сколько создать"') +
    field('cap','type="number" min="1" max="200" value="25" title="Предел в сутки на аккаунт"') +
    field('par','type="number" min="1" max="50" value="3" title="Аккаунтов одновременно"') +
    '<div style="font-size:var(--fs-xs);color:var(--hint);flex:1 1 100%">Лимит в сутки · параллельно</div>' +
    field('base','aria-label="Пример названия" placeholder="Название для одного, пример для нескольких" maxlength="60"',true) +
    '<label style="width:100%">Описание ресурсов (255, бот: 512)<textarea id="farm-c-desc" class="inp"></textarea></label>' +
    '<label id="farm-c-short" hidden style="width:100%">Краткая информация о боте (120)<input id="farm-c-info" class="inp"></label>' +
    '<select id="farm-c-prof" class="inp" style="flex:1 1 100%"><option value="">Без профиля (средний пресет)</option>' +
      (profs.items || []).map(p => '<option value="' + p.id + '">' + UI.esc(p.name) + '</option>').join('') + '</select>' +
    '<small style="flex:1 1 100%;color:var(--hint)">Посты и ИИ: вкладка «Контент».</small>' +
    '</div>' +
    '<div style="margin:8px 0;font-size:var(--fs-md)">' +
      '<label class="chk-row tap-label" style="padding:4px 0"><input type="checkbox" id="farm-c-ava" checked> Аватар</label>' +
      '<label class="chk-row tap-label" style="padding:4px 0"><input type="checkbox" id="farm-c-pub"> Публичный адрес канала или группы</label>' +
      '<label class="chk-row tap-label" style="padding:4px 0"><input type="checkbox" id="farm-c-disc"> Группа обсуждения к каналу</label>' +
    '</div>' +
    '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:6px">Аккаунты: ' + UI.num(accs.length) + ' (Premium: ' + UI.num(prem) + '). Без выбора — все.</div>' +
    '<div style="max-height:180px;overflow:auto;margin-bottom:8px">' +
      accs.map(a => '<label class="chk-row tap-label" style="font-size:var(--fs-sm);padding:3px 0"><input type="checkbox" class="farm-c-acc" value="' + a.id + '"> ' +
        UI.esc(a.username ? '@' + a.username : (a.phone || ('#' + a.id))) + (a.is_premium ? ' ⭐' : '') + (a.twofa_saved ? ' 🔐' : '') + '</label>').join('') +
    '</div>' +
    UI.button('Посмотреть план', 'farmCreateJob') + '<div id="farm-job-review"></div>');
  const items = jobs.items || [];
  h += UI.block('Задания', items.length ? items.map(j =>
    '<div class="row" id="farm-j-'+Number(j.id)+'" data-status="'+UI.esc(j.status)+'"><div class="row-ico">'+
    (FARM_KIND_ICO[j.kind] || '•') + '</div><div class="row-body">' +
    '<div class="row-name">#' + j.id + ' · ' + UI.num(j.made) + ' из ' + UI.num(j.requested) + (j.failed ? ' · ошибок ' + UI.num(j.failed) : '') + '</div>' +
    '<div class="row-val"><span aria-live="polite" tabindex="-1">' + UI.esc(_farmJobState(j.status)) + '</span>' +
    ' · до ' + UI.num(j.daily_cap) + ' в сутки на аккаунт · одновременно ' + UI.num(j.concurrency) + '</div>' +
    '</div><div class="row-right">'+_farmJobControls(j.id,j.status)+'</div></div>').join('') : UI.empty('Заданий пока нет'));
  return h;
}

// Форма создания, заполненная выбранным в лаборатории вариантом. Запуск — только через обычную проверку плана.
async function openFarmCreateFrom(v) {
  await openResourceFarm('create');
  const kind=document.getElementById('farm-c-kind'), prof=document.getElementById('farm-c-prof');
  if (!kind || !prof) return;
  kind.value=v.kind; kind.dispatchEvent(new Event('change'));
  prof.value=v.profile;
  for (const [id,on] of [['ava',v.avatar],['pub',v.public],['disc',v.discussion]]) document.getElementById('farm-c-'+id).checked=!!on;
  document.getElementById('farm-c-count').focus();
  toast(prof.value===v.profile?'Настройки варианта подставлены. Укажите количество.':'Профиль варианта не найден. Выберите его в списке.');
}

function _farmJobForm() {
  const v = id => (document.getElementById(id) || {}).value;
  const ch = id => !!(document.getElementById(id) || {}).checked;
  const accIds = Array.from(document.querySelectorAll('.farm-c-acc:checked')).map(x => parseInt(x.value, 10));
  return {
    kind: v('farm-c-kind'), count: parseInt(v('farm-c-count') || '0', 10),
    daily_cap: parseInt(v('farm-c-cap') || '25', 10), concurrency: parseInt(v('farm-c-par') || '3', 10),
    title_base: v('farm-c-base') || '', profile_id: v('farm-c-prof') ? parseInt(v('farm-c-prof'), 10) : null,
    with_avatar: ch('farm-c-ava'), make_public: ch('farm-c-pub'), with_discussion: ch('farm-c-disc'),
    account_ids: accIds, resource_description:v('farm-c-desc')||'',
    resource_short_info:v('farm-c-kind')==='bot'?v('farm-c-info')||'':'',
  };
}

function farmCloseJobReview() {
  FARM_JOB_REVIEW = null;
  const el = document.getElementById('farm-job-review');
  if (el) el.replaceChildren();
}

async function farmCreateJob() {
  const plan = _farmJobForm(), el = document.getElementById('farm-job-review'), scope = FARM_SCOPE;
  if (!el || !scope || (FARM_JOB_REVIEW?.el === el && FARM_JOB_REVIEW.sending)) return;
  if (!plan.count) { toast('Укажите, сколько ресурсов создать'); return; }
  const lim=plan.kind==='bot'?512:255, len=v=>[...v.trim()].length;
  const field=len(plan.resource_description)>lim?'desc':len(plan.resource_short_info)>120?'info':'';
  if (field) {
    farmCloseJobReview();
    document.getElementById('farm-c-'+field)?.focus();
    toast('Не более '+(field==='desc'?lim:120)+' символов.');
    return;
  }
  const ready = _farmView(FARM_READ, scope), frozen = JSON.stringify(plan);
  const review = FARM_JOB_REVIEW = {el, scope, frozen, plan};
  const current = review.current = () => ready() && el.isConnected && FARM_JOB_REVIEW === review;
  el.textContent = 'Проверяю план…';
  try {
    const info = await api('/api/miniapp/farm/jobs/preview', {
      method: 'POST', body: frozen, editorScope: scope, editorActive: current
    });
    if (!current()) return;
    if (frozen !== JSON.stringify(_farmJobForm())) { farmCloseJobReview(); return; }
    const p = info.plan;
    if (!Array.isArray(p?.accounts) || !p.accounts.length || !info.review_lines?.length || !info.confirmation) {
      throw new Error('Не удалось подтвердить план');
    }
    review.confirmation = info.confirmation;
    el.innerHTML = UI.block('Проверьте перед запуском',
      '<p>' + UI.esc(FARM_KINDS[p.kind] || p.kind) + ' · к созданию: ' + UI.num(p.count) + '</p>' +
      '<p>План: до ' + UI.num(p.daily_cap) + ' в сутки на аккаунт · одновременно ' +
      UI.num(p.concurrency) + '</p><p>Профиль: ' + UI.esc(p.profile_name || 'Средний пресет') +
      '</p>' + info.review_lines.map(x=>'<p>'+UI.esc(x)+'</p>').join('') + '<p>' +
      [p.with_avatar && 'Аватар',
       p.kind!=='bot'&&'Публичный адрес: '+(p.make_public?'запросить':'нет'),
       p.with_discussion && 'До ' + UI.num(p.count) + ' групп обсуждения'].filter(Boolean).join(' · ') +
      '</p><p>Аккаунты: ' + UI.num(p.accounts.length) +
      '. Доступность проверяется при запуске.</p>' +
      '<ul style="max-height:180px;overflow:auto;overflow-wrap:anywhere">' + p.accounts.map(a =>
        '<li>' + UI.esc(a.name) + ' · #' + UI.esc(a.id) + (a.premium ? ' ⭐' : '') + '</li>').join('') +
      '</ul>' + UI.button('Подтвердить и запустить', 'farmConfirmJob') +
      UI.button('Отмена', 'farmCloseJobReview'));
    el.scrollIntoView({block:'nearest'});
  } catch (e) {
    if (current()) { farmCloseJobReview(); toast(errRu(e, 'План не получен')); }
  }
}


// ── Выдача ───────────────────────────────────────────────────────────────────

async function _farmOrders() {
  const d = await api('/api/miniapp/farm/orders');
  const paces = (FARM_META && FARM_META.paces) || { careful: 'Бережный', normal: 'Обычный', fast: 'Быстрый' };
  let h = UI.block('Новый заказ на выдачу',
    '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:8px">Готовые ресурсы нужного возраста делятся поровну. Передача с 2FA учитывает паузы отправителя, получателя и флота. Первые 3 — пробные. Все не прошли — пауза с причиной.</div>' +
    '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
    '<select id="farm-o-kind" class="inp" style="flex:1 1 45%"><option value="channel">📡 Каналы</option><option value="group">👥 Группы</option><option value="bot">🤖 Боты</option></select>' +
    '<input id="farm-o-qty" type="number" min="1" placeholder="Сколько нужно" class="inp" style="flex:1 1 45%">' +
    '<input id="farm-o-age" type="number" min="21" value="21" title="Возраст от, дней" class="inp" style="flex:1 1 45%">' +
    '<select id="farm-o-pace" class="inp" style="flex:1 1 45%">' + Object.keys(paces).map(k => '<option value="' + k + '">Темп: ' + UI.esc(paces[k]) + '</option>').join('') + '</select>' +
    '<div style="font-size:var(--fs-xs);color:var(--hint);flex:1 1 100%">Возраст от 21 дня: 30 — месяц, 365 — год</div>' +
    '<textarea id="farm-o-rcp" rows="4" placeholder="@ники или t.me, по одному в строке" class="inp" style="flex:1 1 100%"></textarea>' +
    '<input id="farm-o-cap" type="number" min="1" value="450" title="Лимит на получателя" class="inp" style="flex:1 1 45%">' +
    '<label class="chk-row tap-label" style="flex:1 1 45%;font-size:var(--fs-sm);padding:8px 0"><input type="checkbox" id="farm-o-fill" checked> Дособирать по готовности</label>' +
    '<label class="chk-row tap-label" style="flex:1 1 100%;font-size:var(--fs-sm);padding:8px 0"><input type="checkbox" id="farm-o-ready" checked> Только готовые: доступны, права есть, всё как задано</label>' +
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
    only_ready: !!(document.getElementById('farm-o-ready') || {}).checked,
  };
  if (!body.quantity) { toast('Укажите количество'); return; }
  try {
    const r = await api('/api/miniapp/farm/orders', { method: 'POST', body: JSON.stringify(body) });
    toast('Заказ создан: подобрано ' + (r.reserved || 0) + ' из ' + body.quantity +
      (r.bad && r.bad.length ? '. Неверных получателей: ' + r.bad.length : ''));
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
  let h = '<button class="btn btn-s" style="width:100%;font-size:var(--fs-md);padding:9px 6px;margin-bottom:8px" onclick="farmCloseOrder()">← Все заказы</button>';
  h += '<div style="font-size:var(--fs-lg);font-weight:600">Заказ #' + d.id + ' · ' + UI.esc(d.status_label) + '</div>';
  if (d.stop_reason) h += UI.alert({ severity: 'high', title: 'Заказ остановлен', detail: d.stop_reason });
  h += UI.stats([
    { ico: '⏳', label: 'В очереди', value: UI.num((c.planned || 0) + (c.transferring || 0)) },
    { ico: '🔗', label: 'Ждут вступления', value: UI.num(c.awaiting_join || 0) },
    { ico: '📤', label: 'Переданы', value: UI.num(c.transferred || 0) },
    { ico: '🤝', label: 'Подтверждены', value: UI.num(c.confirmed || 0) },
  ]);
  if (d.held && (d.held.unknown || d.held.not_ready)) h += UI.block('Срок выдержан, но выдавать рано',
    '<div class="field-note">Не готовы: ' + UI.num(d.held.not_ready) + ' · ждут сверки с Telegram: ' + UI.num(d.held.unknown) +
    '. Сверка идёт сама, готовые попадут в заказ.</div>' + d.held.causes.map(x => UI.alert({ severity: 'medium',
      title: x.title + ' · ' + UI.num(x.count), detail: x.why })).join('') + UI.button('Открыть готовность', 'openResourceLifecycle', 'farm'));
  if (d.shortfall) h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin:6px 2px">Не хватает готовых ресурсов: ' + UI.num(d.shortfall) +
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
    h += UI.block('Ждут вступления получателя', '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:6px">' +
      'Приватность получателя не даёт назначить его админом. Откройте ссылку с аккаунта-получателя — передача продолжится сама.</div>' +
      d.awaiting_join.map(w => '<div class="row"><div class="row-body"><div class="row-name">@' + UI.esc(w.username) + ' · ' + UI.esc(w.title) + '</div>' +
        '<div class="row-val" style="word-break:break-all">' + UI.esc(w.invite_link || 'ссылка готовится') + '</div></div></div>').join(''));
  }
  h += '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px">' + Object.keys(L).map(k => UI.esc(L[k]) + ': ' + UI.num(c[k] || 0)).join(' · ') + '</div>';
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

async function _farmContent(editorScope,editorActive) {
  const d=await api('/api/miniapp/farm/profiles',{editorScope,editorActive});
  const presets = (FARM_META && FARM_META.presets) || {};
  const act = (FARM_META && FARM_META.activity) || {};
  const p = FARM_PROFILE_EDIT || { name: '', preset: 'medium', topic: '', ai_prompt: '', ai_share: 50, activity: 'normal', schedule_days: 0, templates: [],
    purpose: '', language: 'ru', backup_admin: false };
  const opt = (o, val) => Object.keys(o).map(k => '<option value="' + k + '"' + (k === val ? ' selected' : '') + '>' + UI.esc(o[k]) + '</option>').join('');
  let h = UI.block('Публикации', UI.button('Ручной план без ИИ', 'openResourceDraft', 'new')) + UI.block(p.id ? 'Профиль #' + p.id : 'Новый профиль',
    '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
    '<input id="farm-p-name" placeholder="Название профиля" value="' + UI.esc(p.name) + '" class="inp" style="flex:1 1 100%">' +
    '<select id="farm-p-preset" class="inp" style="flex:1 1 45%">' + opt(Object.fromEntries(Object.entries(presets).map(([k, v]) => [k, 'Пресет: ' + v])), p.preset) + '</select>' +
    '<select id="farm-p-act" class="inp" style="flex:1 1 45%">' + opt(Object.fromEntries(Object.entries(act).map(([k, v]) => [k, 'Живость: ' + v])), p.activity) + '</select>' +
    '<select id="farm-p-purpose" aria-label="Назначение" class="inp" style="flex:1 1 45%"><option value="">Назначение: по виду ресурса</option>' + opt((FARM_META && FARM_META.purposes) || {}, p.purpose) + '</select>' +
    '<select id="farm-p-lang" aria-label="Язык публикаций" class="inp" style="flex:1 1 45%">' + opt((FARM_META && FARM_META.languages) || {ru: 'Русский'}, p.language || 'ru') + '</select>' +
    '<label class="chk-row tap-label" style="flex:1 1 100%"><input type="checkbox" id="farm-p-backup"' + (p.backup_admin ? ' checked' : '') + '> Требовать резервного администратора</label>' +
    '<input id="farm-p-topic" placeholder="Тема ресурсов" value="' + UI.esc(p.topic) + '" class="inp" style="flex:1 1 100%">' +
    '<textarea id="farm-p-prompt" rows="2" placeholder="Тон, формат, рубрики" class="inp" style="flex:1 1 100%">' + UI.esc(p.ai_prompt) + '</textarea>' +
    '<label style="flex:1 1 100%;font-size:var(--fs-sm)">Доля постов от ИИ: <b id="farm-p-share-v">' + (p.ai_share) + '%</b>' +
      '<input id="farm-p-share" type="range" min="0" max="100" step="10" value="' + p.ai_share + '" oninput="document.getElementById(\'farm-p-share-v\').textContent=this.value+\'%\'" style="width:100%"></label>' +
    '<label style="flex:1 1 100%;font-size:var(--fs-sm)">Отложенные публикации: <b id="farm-p-sched-v">' + _farmSchedLabel(p.schedule_days || 0) + '</b>' +
      '<input id="farm-p-sched" type="range" min="0" max="60" step="1" value="' + (p.schedule_days || 0) + '" oninput="document.getElementById(\'farm-p-sched-v\').textContent=_farmSchedLabel(this.value)" style="width:100%">' +
      '<span class="muted" style="display:block">Посты ставятся в очередь Telegram. Частота по пресету, до 90 отложенных.</span></label>' +
    '<textarea id="farm-p-tpl" rows="6" placeholder="Заготовки через строку ---; варианты {а|б}." class="inp" style="flex:1 1 100%">' +
      UI.esc((p.templates || []).join('\n---\n')) + '</textarea>' +
    '</div>' + UI.button('💾 Сохранить профиль', 'farmSaveProfile') + (p.id ? UI.button('Новый', 'farmNewProfile') + UI.button('История', 'openProfileHistory', p.id) : ''));
  h += UI.block('Профили', (d.items || []).length ? d.items.map(x =>
    '<div class="row" id="farm-profile-' + UI.esc(x.id) + '"><div class="row-body" onclick="farmEditProfile(' + x.id + ',this)" style="cursor:pointer"><div class="row-name">' + UI.esc(x.name) + '</div>' +
    '<div class="row-val">' + UI.esc((presets[x.preset] || x.preset) + ' · ИИ ' + x.ai_share + '%' + (x.schedule_days ? ' · отложенные на ' + x.schedule_days + ' дн.' : '') + ' · заготовок ' + x.templates_n + ' · ресурсов ' + x.resources_n) + '</div>' +
    (x.resources_n && d.items.length > 1 ? '<select class="inp" data-heir aria-label="Кому передать ресурсы при удалении" onclick="event.stopPropagation()" hidden><option value="">Кому передать ресурсы?</option>' +
      d.items.filter(y => y.id !== x.id).map(y => '<option value="' + Number(y.id) + '">' + UI.esc(y.name) + '</option>').join('') + '</select>' : '') + '</div>' +
    '<div class="row-right">' + UI.button('🗑', 'farmDeleteProfile', x.id) + '</div></div>').join('') : UI.empty('Профилей пока нет'));
  return h;
}

function _farmSchedLabel(n) {
  n = parseInt(n, 10) || 0;
  return n ? 'на ' + n + ' дн. вперёд' : 'выключены — пост в момент слота';
}

async function farmEditProfile(id,row) {
  const scope=FARM_SCOPE, belongs=()=>FARM_TAB==='content'&&document.getElementById('farm-body')?.contains(row);
  if(!belongs()||!_farmCurrent(FARM_READ,scope))return;
  const visible=_farmView(++FARM_READ,scope), active=()=>belongs()&&visible();
  try {
    const {profile}=await api('/api/miniapp/farm/profiles/'+id,{editorScope:scope,editorActive:active});
    if(!active())return;
    if(String(profile?.id)!==String(id)||!Array.isArray(profile.templates))throw Error('Профиль не подтверждён');
    FARM_PROFILE_EDIT=profile;
    farmRender();
  } catch(e){if(active())toast(errRu(e,'Профиль не загрузился'));}
}

function farmNewProfile() { FARM_PROFILE_EDIT = null; farmRender(); }
