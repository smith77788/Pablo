'use strict';
/* Присутствие и экосистемы: пакеты присутствия, Global Presence, массовые операции, экосистемы, фабрика каналов, позиции в поиске.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Presence Pack — detail/edit ─────────────────────────────────
function _ppGroupTypes(t) { return t==='megagroup' || t==='supergroup' || t==='group'; }

async function openPpDetail(packId, packName) {
  PP_DETAIL_ID = packId;
  push('s-pp-detail');
  document.getElementById('ppDetail-name').textContent = '📦 ' + packName;
  txt('ppDetailErr','');
  txt('ppDetailBot','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('ppDetailChannels','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('ppDetailGroups','');
  try {
    const [pack, botsD, chD] = await Promise.all([
      api(`/api/miniapp/presence_pack/${packId}`),
      api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT),
      api('/api/miniapp/channels'),
    ]);
    PP_BOT_SEL = pack.bot_id || null;
    PP_CH_SEL = new Set(pack.channel_ids||[]);
    PP_GR_SEL = new Set(pack.group_ids||[]);
    const bots = botsD.bots||[];
    txt('ppDetailBot', bots.length ? bots.map(b=>`
      <div class="row tap" onclick="_ppPickBot(${b.bot_id})">
        <div class="row-ico" id="ppb-${b.bot_id}" style="background:${PP_BOT_SEL===b.bot_id?'rgba(52,211,153,.16)':'rgba(96,165,250,.16)'}">${PP_BOT_SEL===b.bot_id?'✅':'🤖'}</div>
        <div class="row-body"><div class="row-name">${b.username?'@'+esc(b.username):esc(b.first_name||'Бот')}</div></div>
      </div>
    `).join('') : empty('🤖','Нет ботов',''));
    const chans = (chD.channels||[]).filter(c=>!_ppGroupTypes(c.type));
    const groups = (chD.channels||[]).filter(c=>_ppGroupTypes(c.type));
    const rowHtml = (c, sel, kind) => `
      <div class="row tap" onclick="_ppToggle(${c.id},'${kind}')">
        <div class="row-ico" id="pp${kind}-${c.id}" style="background:${sel.has(c.id)?'rgba(52,211,153,.16)':'rgba(96,165,250,.16)'}">${sel.has(c.id)?'✅':(kind==='ch'?'📢':'👥')}</div>
        <div class="row-body"><div class="row-name">${esc(c.title||c.username||('#'+c.id))}</div></div>
      </div>`;
    txt('ppDetailChannels', chans.length ? chans.map(c=>rowHtml(c,PP_CH_SEL,'ch')).join('') : empty('📢','Нет каналов',''));
    txt('ppDetailGroups', groups.length ? groups.map(c=>rowHtml(c,PP_GR_SEL,'gr')).join('') : empty('👥','Нет групп',''));
    txt('ppChCount', PP_CH_SEL.size);
    txt('ppGrCount', PP_GR_SEL.size);
  } catch(e) {
    txt('ppDetailChannels', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openPpDetail', packId, packName)}));
    txt('ppDetailBot', empty('🤖','Не загрузилось',''));
  }
}

function _ppPickBot(botId) {
  PP_BOT_SEL = botId;
  document.querySelectorAll('#ppDetailBot .row-ico').forEach(el=>{
    const id = parseInt(el.id.replace('ppb-',''));
    el.style.background = id===botId ? 'rgba(52,211,153,.16)' : 'rgba(96,165,250,.16)';
    el.textContent = id===botId ? '✅' : '🤖';
  });
}

function _ppToggle(id, kind) {
  const sel = kind==='ch' ? PP_CH_SEL : PP_GR_SEL;
  const ico = document.getElementById(`pp${kind}-${id}`);
  if (sel.has(id)) { sel.delete(id); if(ico){ico.style.background='rgba(96,165,250,.16)'; ico.textContent=kind==='ch'?'📢':'👥';} }
  else { sel.add(id); if(ico){ico.style.background='rgba(52,211,153,.16)'; ico.textContent='✅';} }
  txt(kind==='ch'?'ppChCount':'ppGrCount', sel.size);
}

async function savePresencePackConfig() {
  if (!PP_DETAIL_ID) return;
  const btn = document.getElementById('ppSaveBtn');
  btn.disabled = true; const old = btn.textContent; btn.textContent = '⏳ Сохраняю…';
  txt('ppDetailErr','');
  try {
    await api(`/api/miniapp/presence_pack/${PP_DETAIL_ID}/config`,{method:'PUT',body:JSON.stringify({
      bot_id: PP_BOT_SEL, channel_ids:[...PP_CH_SEL], group_ids:[...PP_GR_SEL],
    })});
    toast('✅ Сохранено');
  } catch(e) { document.getElementById('ppDetailErr').textContent = errRu(e); }
  finally { btn.disabled = false; btn.textContent = old; }
}

async function seedPresencePack() {
  if (!PP_DETAIL_ID) return;
  txt('ppDetailErr','');
  try {
    const r = await launchWithPreview(`/api/miniapp/presence_pack/${PP_DETAIL_ID}/seed`,{method:'POST'},
      'Засеять посты в каналы пакета? Публикации появятся в Telegram.');
    if (!r) return;
    toast(`⏳ Посев поставлен в очередь (#${r.op_id})`);
  } catch(e) { document.getElementById('ppDetailErr').textContent = errRu(e); }
}

async function promotePresencePack() {
  if (!PP_DETAIL_ID) return;
  txt('ppDetailErr','');
  try {
    const r = await launchWithPreview(`/api/miniapp/presence_pack/${PP_DETAIL_ID}/promote`,{method:'POST'},
      'Назначить бота пакета администратором во всех его каналах и группах?');
    if (!r) return;
    toast(`⏳ Назначение бота поставлено в очередь (#${r.op_id})`);
  } catch(e) { document.getElementById('ppDetailErr').textContent = errRu(e); }
}

// ── Global Presence ─────────────────────────────────────────────
async function openPresenceMap() {
  push('s-presencemap');
  txt('pmGeo','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('pmGaps',''); txt('pmTotals','');
  try {
    const d = await api('/api/miniapp/presence/map');
    const a = d.assets||{}; const cov = d.coverage||{};
    const cl = _PM_COV[cov.level]||['—','var(--hint)'];
    // Плитки были просто числами. Теперь каждая ведёт туда, где с этим числом
    // можно что-то сделать: к аккаунтам, каналам, ботам, планам присутствия.
    txt('pmTotals', `
      <div class="kpi-chip" onclick="pmCoverageHelp('${escJs(String(cov.level||''))}')" role="button" tabindex="0"><div class="kpi-chip-val" style="color:${cl[1]}">${cl[0]}</div><div class="kpi-chip-lbl">охват гео</div></div>
      <div class="kpi-chip" onclick="goTab('accounts')" role="button" tabindex="0"><div class="kpi-chip-val">${num(cov.distinct_geo||0)}</div><div class="kpi-chip-lbl">стран флота</div></div>
      <div class="kpi-chip" onclick="goTab('channels')" role="button" tabindex="0"><div class="kpi-chip-val">${num(a.channels||0)}</div><div class="kpi-chip-lbl">каналов</div></div>
      <div class="kpi-chip" onclick="goTab('bots')" role="button" tabindex="0"><div class="kpi-chip-val">${num(a.bots||0)}</div><div class="kpi-chip-lbl">ботов</div></div>`);
    // Сервер отдаёт страны с русским названием и раздельным счётом; старый
    // by_country (код → число активных) остаётся запасным вариантом.
    let list = (d.geo&&d.geo.countries)||[];
    if (!list.length) {
      const by = (d.geo&&d.geo.by_country)||{};
      list = Object.entries(by).sort((x,y)=>y[1]-x[1]).map(([cc,n])=>({
        code:cc, title:(cc==='UNKNOWN'?'🌐 Без гео-прокси':cc), accounts:n, active:n}));
    }
    const mx = Math.max(1, ...list.map(c=>c.accounts||0));
    txt('pmGeo', list.length ? list.map(c=>{
      const w = Math.round(((c.accounts||0)/mx)*100);
      const dead = (c.accounts||0) - (c.active||0);
      return `<div class="li tap" style="flex-direction:column;align-items:stretch" onclick="pmOpenCountry('${escJs(String(c.code||''))}','${escJs(String(c.title||c.name||c.code||''))}')" role="button" tabindex="0">
        <div style="display:flex;justify-content:space-between;font-size:var(--fs-md);margin-bottom:4px;gap:8px"><b>${esc(c.title||c.code||'')}</b><span style="color:var(--hint);white-space:nowrap">${num(c.accounts||0)} ${plural(c.accounts||0,'аккаунт','аккаунта','аккаунтов')}${dead>0?' · '+num(dead)+' не в строю':''} ›</span></div>
        <div style="height:8px;background:var(--bg2);border-radius:6px;overflow:hidden"><div style="height:100%;width:${w}%;background:var(--accent)"></div></div>
      </div>`;
    }).join('') : empty('🌐','География неизвестна',
      'Страна аккаунта определяется по его прокси — пока прокси не привязаны, карта пуста',
      {label:'🌐 К прокси', fn:'openProxies()'}));
    const gaps = (d.presence&&d.presence.gaps)||[];
    txt('pmGaps', gaps.length ? gaps.map(cc=>{
      const c = (d.presence.countries||{})[cc]||{};
      // Пробел растёт из плана присутствия — строка открывает сам план.
      const pl = (c.plans||[])[0];
      const go = pl ? ` onclick="openGpDetail(${Number(pl.id)},'${escJs(String(pl.name||''))}')" role="button" tabindex="0"` : '';
      return `<div class="row${pl?' tap':''}"${go}><div class="row-ico" style="background:var(--bg-yellow-16)">📍</div>
        <div class="row-body"><div class="row-name">${esc(c.title||c.name_ru||c.name||cc)}</div><div class="row-val">развёрнуто ${num(c.done||0)} из ${num(c.planned||0)} — ${num(c.pending||0)} в очереди${pl?' · '+esc(String(pl.name||'план')):''}</div></div>${pl?'<span class="chev">›</span>':''}</div>`;
    }).join('') : empty('✅','Пробелов нет','Всё запланированное присутствие развёрнуто. Новые страны добавляются планом гео-сети.',
      {label:'🌍 К планам гео-сети', fn:'openGlobalPresence()'}));
  } catch(e) {
    // Экран из трёх блоков: раньше ошибка падала только в средний, а плитки и
    // пробелы оставались пустыми — выглядело как «данных нет».
    txt('pmTotals','');
    txt('pmGeo', errHtml(errRu(e, 'Не удалось загрузить'), 'openPresenceMap()'));
    txt('pmGaps','');
  }
}

// Срез флота по стране: та же вкладка аккаунтов, но показаны аккаунты одной
// страны, и баннер говорит, какой именно.
function pmOpenCountry(cc, title) {
  if (!cc) return;
  ACC_GEO_FILTER = cc;
  ACC_GEO_TITLE = title || (cc === 'UNKNOWN' ? '🌐 Без гео-прокси' : cc);
  ACC_POOL_FILTER = '';
  ACC_FILTER = 'all'; ACC_STAGE_FILTER = '';
  goTab('accounts');
  accPoolBanner();
  document.querySelectorAll('#accKpi .acc-kpi-card').forEach(x => {
    x.classList.toggle('on', x.getAttribute('data-filter') === ACC_FILTER);
  });
  reloadAccounts();
}

function pmCoverageHelp(level) {
  const t = level === 'wide'
    ? 'Широко: флот больше чем в трёх странах — гео-блокировки и разом упавший провайдер не остановят работу.'
    : level === 'moderate'
    ? 'Умеренно: флот в двух-трёх странах. Запас есть, но одна страна всё ещё тянет много.'
    : 'Узко: весь флот в одной стране. Блокировка провайдера или гео-ограничение остановят всё сразу — стоит развести прокси по странам.';
  toast(t);
}

async function _gpLoadAccs(q, reset = false) {
  const box = document.getElementById('gpAccountsList');
  const query = document.getElementById('gpAccountsList__q');
  if (reset && query) query.value = '';
  try {
    const {createGeoAccountPicker} = await import(new URL('geo_account_picker.js', document.baseURI));
    _gpAccounts ||= createGeoAccountPicker({
      list: box, load: term => accPickerLoad('', term), currentQuery: () => query?.value.trim() || '',
      statusNote: (data, excluded) => accPickerSetNote('gpAccountsList',
        [accPickerNote(data), excluded ? 'Недоступные аккаунты сняты: ' + excluded : ''].filter(Boolean).join(' ')),
      showError: err => { box.innerHTML = errHtml(errRu(err), '_gpLoadAccs()'); }
    });
    if (reset) _gpAccounts.reset();
    _gpAccounts.search(q ?? query?.value.trim() ?? '');
  } catch (err) { box.innerHTML = errHtml(errRu(err), '_gpLoadAccs()'); }
}

async function gpResetDraft() {
  const root=document.getElementById('mo-gp-create');
  const guard=await loadFactoryLaunchGuard();
  return guard.resetGeoDraft(root,message=>askConfirm(message),type=>openGpCreateModal(type));
}

function gpClearLocalDraft() {
  window._factoryGuard.clearGeoDraft(document.getElementById('mo-gp-create'));
}

async function openGpCreateModal(presetAssetType) {
  const root=document.getElementById('mo-gp-create');
  const guard=await loadFactoryLaunchGuard().catch(()=>null);
  if (!guard) { toast('Не удалось открыть Гео-сеть. Повторите.'); return; }
  const draft=await guard.prepareGeoDraft(root,presetAssetType,(title,options)=>askChoice(title,options));
  if (!draft) return;
  draft.step='geo';
  document.getElementById('gpAssetType').value=draft.entryType;
  gpSetSource(false);
  gpAvatarStylesLoad();
  gpGeoToggle();
  document.getElementById('gpCreateErr').textContent='';
  root.querySelector('.modal').scrollTop=0;
  loadGpGeoPresets(draft);
  accPickerSearchBox('gpAccountsList', _gpLoadAccs);
  _gpAccounts?.reset();
  _gpLoadAccs('', true);
  document.getElementById('gpEcoPick').textContent='Без экосистемы';
}

function gpApplyReference() {
  const refName = document.getElementById('gpRefName').value.trim();
  const refUser = document.getElementById('gpRefUsername').value.trim();
  const refCity = document.getElementById('gpRefCity').value.trim();
  if (!refCity) { toast('❗ Укажите город-образец'); return; }
  // Та же логика, что серверный derive_pattern_from_reference (регистронезависимая замена).
  const rx = new RegExp(refCity.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'), 'ig');
  if (refName) document.getElementById('gpNamePattern').value = refName.replace(rx, '{{CITY_NAME}}');
  if (refUser) document.getElementById('gpUsernamePattern').value = refUser.replace(rx, '{{CITY_SLUG}}');
  toast('✨ Паттерны собраны — проверьте ниже');
}

async function loadGpGeoPresets(draft) {
  try {
    const d = await api('/api/miniapp/geo_presets');
    if (document.getElementById('mo-gp-create').geoDraft!==draft) return;
    const sel = document.getElementById('gpGeoPreset');
    const chosen=sel.value;
    const custom = '<option value="__custom">✍️ Свой список городов</option>';
    sel.innerHTML = '<option value="">— выберите пресет или свои города —</option>'
      + (d.presets||[]).map(p=>`<option value="${esc(p.key)}">${esc(p.label)} (${p.count})</option>`).join('')
      + custom;
    sel.value=chosen;
  } catch(e) {
    // Свой список городов остаётся доступен — работа не встаёт, но видно, что
    // пресетов нет не потому, что их не существует.
    if (document.getElementById('mo-gp-create').geoDraft!==draft) return;
    const sel = document.getElementById('gpGeoPreset');
    const chosen=sel.value;
    if (sel) sel.innerHTML = '<option value="">⚠️ Пресеты не загрузились</option>'
      + '<option value="__custom">✍️ Свой список городов</option>';
    if(chosen==='__custom') sel.value=chosen;
  }
}

function gpSetSource(source) {
  const el=id=>document.getElementById(id);
  const draft=el('mo-gp-create').geoDraft ||= {};
  const mix=source===2, wasMixed=draft.source===2;
  draft.source=source;
  if (!el('gpSourceMixed')) {
    const existing=el('gpSourceExisting'), picker=el('gpExistingPicker');
    const button=document.createElement('button'), host=document.createElement('div');
    button.type='button'; button.id='gpSourceMixed'; button.textContent='Свои + новые';
    button.onclick=()=>gpSetSource(2);
    existing.after(button);
    existing.parentElement.style.gridTemplateColumns='repeat(3,minmax(0,1fr))';
    host.id='gpMixedPicker'; picker.after(host);
  }
  const type=el('gpAssetType'), count=el('gpPerCity');
  if (mix && !wasMixed) {
    draft.standard=[type.value,count.value];
    type.value='channel';
  } else if (!mix && wasMixed) [type.value,count.value]=draft.standard;
  if (mix) count.value=String(draft.review?.()?.perCity || 1);
  type.dispatchEvent(new Event('change'));
  gpRenderStep();
  el('gpExistingPicker').hidden=mix;
  el('gpMixedPicker').hidden=!mix;
  for (const [id,active] of [['gpSourceNew',!source],['gpSourceExisting',source===true],['gpSourceMixed',mix]]) {
    const button=el(id);
    button.className='btn '+(active?'btn-p':'btn-s');
    button.setAttribute('aria-pressed',String(active));
  }
  for (const id of ['gpAssetType','gpPerCity','gpSeedCount','gpEngageCount']) el(id).disabled=mix;
  const growth=el('gpSeedCount').parentElement.parentElement;
  growth.style.display=mix?'none':'flex';
  growth.nextElementSibling.hidden=mix;
  const growthTitle=growth.closest('details').firstElementChild;
  growthTitle.dataset.original ||= growthTitle.textContent;
  growthTitle.textContent=mix?'Первый пост для новых каналов':growthTitle.dataset.original;
  gpUpdateCityCount();
}

async function openGpExistingChannels() {
  const root=document.getElementById('mo-gp-create');
  const draft=root.geoDraft;
  if (!draft?.source || draft.step!=='assign') return;
  const mixed = draft.source===2;
  const host = document.getElementById(mixed?'gpMixedPicker':'gpExistingPicker');
  try {
    const {geoExistingScope, mountGeoExistingPicker} = await import(new URL('geo_existing_picker.js', document.baseURI));
    if (root.geoDraft!==draft || draft.step!=='assign' || draft.source!==(mixed?2:true) || !root.classList.contains('show')) return;
    const readScope = () => root.geoDraft!==draft || draft.source!==(mixed?2:true) ? null : geoExistingScope(document.getElementById('gpGeoPreset').value,
      document.getElementById('gpCustomCities').value, GP_GEO_PICKER.selected);
    const scope = readScope();
    if (!scope?.cities.length) {
      gpGoStep('geo');
      document.getElementById('gpCreateErr').textContent='Проверьте названия городов, затем подберите каналы.';
      document.getElementById('gpGeoPreset').focus();
      return;
    }
    mountGeoExistingPicker(host, {scope, readScope, api, confirm: askConfirm, showError: errRu,
      onMixedReview: mixed ? get=>{
        if (root.geoDraft!==draft || draft.source!==2 || draft.step!=='assign') return;
        draft.review=get;
        gpSetSource(2);
        gpGoStep('settings');
      } : null,
      onReviewChanged: mixed ? ()=>{
        draft.review=null;
        if (root.geoDraft===draft && draft.source===2 && draft.step==='settings') gpGoStep('assign');
      } : null,
      onSaved: (id, name) => { gpClearLocalDraft(); closeModal('mo-gp-create'); return openGpDetail(id,name); }});
  } catch (e) { host.textContent = errRu(e,'Не удалось открыть подбор каналов'); }
}

async function submitGpCreate(){
  const root=document.getElementById('mo-gp-create'), draft=root.geoDraft;
  let guard;
  try { guard=window._factoryGuard || await loadFactoryLaunchGuard(); }
  catch(e) { return toast(errRu(e,'Проверка недоступна.')); }
  if (!draft || draft.step!=='settings' || draft!==root.geoDraft || !root.classList.contains('show')) return;
  return guard.submitGeoFactory(root,{accounts:()=>_gpAccounts?.ids(),cities:()=>gpSelectedCitySlugs(),labels:GP_TYPES,
    save:(form,spec)=>guardFactoryWrite(form,spec),errRu:(e,f)=>errRu(e,f),
    request:payload=>api('/api/miniapp/global_presence',{method:'POST',body:JSON.stringify(payload)}),
    wrote:(id,name)=>{gpClearLocalDraft();closeModal('mo-gp-create');return openGpDetail(id,name);}
  });
}

// Shared by the unsaved draft and the saved-plan repair.
function gpPickDestination(anchor, here) {
  return new Promise(resolve => {
    const bg=document.createElement('div');
    bg.id='gpEcoPicker';
    bg.className='mbg show';
    bg.style.zIndex='9999';
    bg.innerHTML=`<div class="modal" role="dialog" aria-modal="true" aria-labelledby="gpEcoTitle">
      <div class="modal-title" id="gpEcoTitle">Выберите экосистему</div>
      <input class="inp" type="search" aria-label="Поиск экосистем" maxlength="100" placeholder="Название, регион или ID">
      <div class="field-note" role="status"></div>
      <div style="overflow:auto;max-height:34vh"></div>
      <button class="btn btn-s" style="width:100%;min-height:44px">Без экосистемы</button>
      <button class="btn btn-d" style="width:100%;min-height:44px">Отмена</button></div>`;
    document.body.append(bg);
    const [query,status,list,none,cancel]=[...bg.firstElementChild.children].slice(1);
    let turn=0,timer;
    const done=value=>{
      clearTimeout(timer);
      bg.remove();
      if(here()) anchor.focus();
      resolve(value);
    };
    const row=(label,action)=>{
      const b=document.createElement('button');
      b.className='btn btn-s';
      b.style='display:block;text-align:left;width:100%;min-height:44px;overflow-wrap:anywhere;margin-bottom:4px';
      b.textContent=label;
      b.onclick=action;
      list.append(b);
    };
    async function refresh(offset=0) {
      const version=++turn;
      status.textContent='Ищем…';
      list.replaceChildren();
      try {
        const page=await api('/api/miniapp/ecosystems?geo_choices=1&limit=30&offset='+offset+'&q='+encodeURIComponent(query.value.trim()));
        if(!bg.isConnected || version!==turn) return;
        if(!here()) return done(null);
        const items=listOf(page,'ecosystems');
        let n=0;
        for(const e of items) {
          const value=_gpOperationId(e.id_text);
          if(!value) continue;
          const label=e.name || 'Экосистема #'+value;
          row(label+' · '+[e.region,'#'+value].filter(Boolean).join(' · '),()=>done({value,label}));
          n++;
        }
        status.textContent=n?'':'Активные экосистемы не найдены';
        if(offset) row('Предыдущая страница',()=>refresh(Math.max(0,offset-30)));
        if(page.page?.has_more && items.length) row('Следующая страница',()=>refresh(offset+items.length));
      } catch(e) {
        if(!bg.isConnected || version!==turn) return;
        if(!here()) return done(null);
        status.textContent=errRu(e,'Экосистемы не загрузились');
        row('Повторить поиск',()=>refresh(offset));
      }
    }
    query.oninput=()=>{
      turn++;
      clearTimeout(timer);
      list.replaceChildren();
      status.textContent='Ищем…';
      timer=setTimeout(()=>refresh(),220);
    };
    query.onkeydown=e=>{
      if(e.key==='Enter') {e.preventDefault();clearTimeout(timer);refresh();}
    };
    bg.dismiss=cancel.onclick=()=>done(null);
    none.onclick=()=>done({value:'',label:'Без экосистемы'});
    bg.onkeydown=e=>{
      if(e.key==='Escape') {e.preventDefault();e.stopPropagation();done(null);}
      if(e.key==='Tab') {
        const edge=e.shiftKey?query:cancel;
        if(document.activeElement===edge) {e.preventDefault();(e.shiftKey?cancel:query).focus();}
      }
    };
    bg.onclick=e=>{if(e.target===bg)done(null);};
    cancel.focus();
    refresh();
  });
}

async function gpChooseDestination(btn) {
  const root=document.getElementById('mo-gp-create'), draft=root.geoDraft;
  const here=()=>root.geoDraft===draft && root.classList.contains('show');
  if(document.getElementById('gpEcoPicker')) return;
  const chosen=await gpPickDestination(btn,here);
  if(!chosen || !here()) return;
  document.getElementById('gpEcosystem').value=chosen.value;
  btn.textContent=chosen.label;
}

async function gpRepairDestination(btn) {
  const request=_GPD_ARGS, error=btn.nextElementSibling;
  const here=()=>btn.isConnected && _GPD_ARGS===request && STACK.at(-1)==='s-gpdetail';
  error.textContent='';
  btn.disabled=true;
  try {
    const chosen=await gpPickDestination(btn,here);
    if(!chosen || !here()) return;
    await api(`/api/miniapp/global_presence/${request[0]}/ecosystem`,{
      method:'PUT',body:JSON.stringify({ecosystem_id:chosen.value||null}),
    });
    if(here()) return openGpDetail(...request);
  } catch(e) { if(here()) error.textContent=errRu(e); }
  finally { btn.disabled=false; if(here()) btn.focus(); }
}

async function openGpDetailMore() {
  if (!_GPD_ARGS) return;
  GPD_OFFSET = GPD_ROWS.length;
  await openGpDetail(_GPD_ARGS[0], _GPD_ARGS[1], true);
}

function gpFilterTargets() {
  const form = document.getElementById('gpTargetFilter');
  if (!_GPD_ARGS || STACK.at(-1) !== 's-gpdetail') return;
  GPD_FILTER = new URLSearchParams(new FormData(form)).toString();
  openGpDetail(..._GPD_ARGS);
}

async function gpRestoreMembership(button, revision, count) {
  const view = _GPD_ARGS, session = TK;
  const active = () => session === TK && view === _GPD_ARGS && STACK[STACK.length - 1] === 's-gpdetail' && button.isConnected;
  if (!view || button.disabled || !active()) return;
  button.disabled = true;
  try {
    if (!await askConfirm(`Добавить связей: ${num(count)}? В Telegram ничего не изменится.`) || !active()) return;
    const result = await api('/api/miniapp/global_presence/'+view[0]+'/ecosystem/members',
      {method:'POST',body:JSON.stringify({revision})});
    if (!active()) return;
    toast(result.added ? `Добавлено связей: ${num(result.added)}` : 'Все доступные ресурсы уже связаны');
    await openGpDetail(...view);
  } catch(e) {
    if (active()) {
      toast(errRu(e,'Не удалось сохранить связи'));
      await openGpDetail(...view);
    }
  } finally { button.disabled=false; }
}

async function gpRetryVa(planId) {
  try {
    const r = await api(`/api/miniapp/global_presence/${planId}/virtual_admin/retry`, {method:'POST'});
    toast(`Администратор подключён: ${r.installed}. Ошибок: ${r.failed}.${r.more?' Повторите для следующих каналов.':''}`);
    openGpDetail(planId, document.getElementById('gpdetail-name').textContent);
  } catch(e) { toast(errRu(e,'Не удалось подключить администратора')); }
}

async function gpBulkApply(planId, action) {
  const label = GP_BULK_LABELS[action] || action;
  if (!await askConfirm(`Применить ${label} ко всем созданным объектам проекта?`)) return;
  // Свой шаблон описания. Ручка принимала `about_template` с самого начала
  // (исполнитель раскрывает в нём {{CITY_NAME}} и прочие плейсхолдеры по
  // каждому объекту), но спросить его было негде: «📝 Описания» всегда
  // ставили АВТОМАТИЧЕСКОЕ описание, и переписать сеть своими словами
  // владелец не мог вовсе. Пустой ответ = прежнее поведение.
  let about = '';
  if (action === 'about' || action === 'both') {
    const raw = await askPrompt('Своё описание (необязательно)', {
      multiline: true,
      placeholder: 'Например: Новости {{CITY_NAME}} — главное за день. Пусто — описание соберётся автоматически.',
    });
    if (raw === null) return;
    about = String(raw).trim().slice(0, 500);
  }
  try {
    const body = {action};
    if (about) body.about_template = about;
    const r = await api(`/api/miniapp/global_presence/${planId}/bulk_apply`,
                        {method:'POST', body: JSON.stringify(body)});
    toast(`🧰 Операция #${r.op_id}: ${label} для ${r.targets} объектов`);
    openGpDetail(planId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function launchGpPlan(planId, confirmed_destination, titleRevision="", duplicates=0) {
  const key = String(planId);
  if (_GP_LAUNCHING.has(key)) return;
  _GP_LAUNCHING.add(key);
  const reviewedScreen = _GPD_ARGS;
  const stillHere = () => STACK[STACK.length - 1] === 's-gpdetail' &&
    String(_GPD_ARGS?.[0]) === key && _GPD_ARGS === reviewedScreen;
  try {
    const confirmation = titleRevision && duplicates>0
      ? 'В плане есть одинаковые названия. Дополнительных объектов с такими названиями: '+num(duplicates)+'. Запустить с одинаковыми названиями?'
      : 'Запустить создание объектов? Процесс может занять время.';
    if (!await askConfirm(confirmation)) return;
    if (!stillHere()) return;
    const route = `/api/miniapp/global_presence/${key}`;
    try {
      const result = await api(route+'/launch', {method:'POST',body:JSON.stringify({
        confirmed_destination, confirmed_title_review:titleRevision||undefined,
      })});
      const operationId = _gpOperationId(result.operation_id);
      if (stillHere() && operationId) openOpDetail(operationId);
    } catch(e) {
      if (!stillHere()) return;
      // Ответ на POST мог потеряться, хотя операция уже поставлена в очередь.
      // Восстанавливаем её одним чтением. POST автоматически не повторяем.
      try {
        const state = await api(route+'?limit=1');
        const operationId = _gpOperationId(state.creation_operation?.id);
        if (operationId) {
          if (stillHere()) openOpDetail(operationId);
          return;
        }
        if (stillHere() && (state.title_review?.revision||'')!==titleRevision) {
          toast('Названия в плане изменились. Проверьте их и подтвердите запуск снова.');
          return openGpDetail(...reviewedScreen);
        }
        if (stillHere() && (state.ecosystem_unavailable || confirmed_destination!==undefined
            && (state.ecosystem_destination||'')!==confirmed_destination)) return openGpDetail(...reviewedScreen);
      } catch(_) {
        if (stillHere()) toast('⚠️ Не удалось проверить запуск. Обновите карточку плана.');
        return;
      }
      if (stillHere()) toast('⚠️ '+errRu(e,'Ошибка'));
    }
  } finally { _GP_LAUNCHING.delete(key); }
}

// ── Mass Ops ────────────────────────────────────────────────────
// Разовая рассылка в ЛС — операция bulk_dm_adhoc, как в боте.
// Рассылка в ЛС уходит живым людям и не отменяется, а до нажатия автор видел
// только исходный шаблон: что развернёт spintax и что встанет вместо {name},
// выяснялось уже после отправки. Рендер делает сервер теми же функциями, что и
// исполнитель, — иначе предпросмотр показывал бы не то, что уйдёт.
async function _dmRender(text) {
  return api('/api/miniapp/dm/preview', {method:'POST', body:JSON.stringify({text})});
}

async function dmPreview() {
  const box = document.getElementById('daPreview');
  const errEl = document.getElementById('daErr');
  errEl.textContent = '';
  const text = (document.getElementById('daText')?.value || '').trim();
  if (!text) { errEl.textContent = 'Введите текст сообщения'; return; }
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let r;
  try { r = await _dmRender(text); }
  catch(e) { box.innerHTML = ''; errEl.textContent = errRu(e,'Ошибка'); return; }
  const warn = r.same_for_everyone
    ? `<div class="field-note" style="color:var(--red)">Текст не меняется: каждый получит буква-в-букву одно и то же. Это самая заметная спам-сигнатура — добавьте варианты через {А|Б}.</div>`
    : `<div class="field-note">Текст различается: ${num(r.distinct)} ${plural(r.distinct,'вариант','варианта','вариантов')} на восемь проб.</div>`;
  const pers = r.personalized
    ? `<div class="field-note">Имя подставляется. В примере — «${esc(r.name_used)}».</div>`
    : `<div class="field-note">Обращения по имени нет. Можно добавить {name}.</div>`;
  box.innerHTML = `<div class="sec" style="margin:0 0 4px">Так это увидит получатель</div>`
    + (r.variants||[]).map((v,i)=>`<div class="lst" style="padding:9px 11px;margin-bottom:6px;white-space:pre-wrap;font-size:var(--fs-base)"><span style="color:var(--hint);font-size:var(--fs-sm)">Вариант ${i+1}</span>\n${esc(v)}</div>`).join('')
    + warn + pers;
}

async function submitDmAdhoc() {
  const errEl = document.getElementById('daErr');
  errEl.textContent = '';
  const raw = (document.getElementById('daUsers')?.value || '').trim();
  const usernames = raw.split(/[\s,;]+/).map(s=>s.trim()).filter(Boolean);
  const text = (document.getElementById('daText')?.value || '').trim();
  const delay = parseInt(document.getElementById('daDelay')?.value) || 30;
  const perAccCap = parseInt(document.getElementById('daPerAcc')?.value) || 0;
  if (!usernames.length) { errEl.textContent = 'Укажите хотя бы один @username'; return; }
  if (!text) { errEl.textContent = 'Введите текст сообщения'; return; }
  const accIds = [...document.querySelectorAll('.mj-acc-cb:checked')].map(cb=>+cb.value);
  // Уникальных — столько же посчитает сервер (дубли схлопываются): показывать
  // до подтверждения нужно честное число и честный срок. Отправка идёт
  // последовательно, поэтому число аккаунтов срок не сокращает.
  const uniq = [...new Set(usernames.map(u=>u.replace(/^@/,'').toLowerCase()))];
  const dupNote = uniq.length < usernames.length
    ? `\nДублей в списке: ${usernames.length-uniq.length} — будут отправлены один раз.` : '';
  const capNote = uniq.length > 1000
    ? `\n⚠️ За раз уйдёт только первая 1000 из ${uniq.length}.` : '';
  const willSend = Math.min(uniq.length, 1000);
  // Один отрендеренный пример прямо в подтверждении: человек видит то, что
  // уйдёт, а не свой шаблон. Не отрендерилось — отправку не блокируем, но и
  // примера не выдумываем.
  let sampleNote = '', sameNote = '';
  try {
    const pv = await _dmRender(text);
    if (pv && pv.variants && pv.variants.length) {
      sampleNote = `\n\nПример того, что уйдёт:\n«${pv.variants[0]}»`;
    }
    if (pv && pv.same_for_everyone) {
      sameNote = `\n\n⚠️ Текст одинаковый для всех — самая заметная спам-сигнатура.`;
    }
  } catch(_) {}
  if (!await askConfirm(
      `Разослать сообщение ${willSend} получателям?\n\n`+
      `Сообщения уйдут реальным людям — отменить отправку нельзя.\n`+
      `Задержка: ${delay}с · займёт около ${humanDur(willSend*delay)}.`+
      dupNote + capNote + sampleNote + sameNote)) return;
  try {
    const r = await api('/api/miniapp/dm/adhoc_send', {method:'POST', body:JSON.stringify({
      usernames, text, delay, account_ids: accIds,
      per_account_cap: perAccCap || null,
    })});
    toast(`✉️ Рассылка запущена · ${r.recipients} получателей × ${r.accounts} акк. · ~${humanDur(r.eta_seconds||0)} · #${r.op_id}`);
    if (r.op_id) pollOpResult(r.op_id, 'Рассылка в ЛС');
    // Подтверждение честно предупреждало «за раз уйдёт только первая 1000 из
    // 1500» — и поле очищалось, то есть пятьсот оставшихся адресатов исчезали
    // вместе с текстом, а «следующего раза» взяться было неоткуда. Сервер
    // присылает их число в `truncated`: оставляем неотправленных в поле.
    const _sentN = r.recipients || willSend;
    const _keep = uniq.slice(_sentN);
    if (r.truncated > 0 && _keep.length) {
      const _keepSet = new Set(_keep);
      document.getElementById('daUsers').value = usernames
        .filter(u => _keepSet.has(u.replace(/^@/,'').toLowerCase()))
        .join('\n');
      toast(`📋 Осталось в поле: ${num(_keep.length)} ${plural(_keep.length,'получатель','получателя','получателей')} — отправьте следующей партией`);
    } else {
      document.getElementById('daUsers').value = '';
      openMassOps();
    }
  } catch(e) { errEl.textContent = errRu(e,'Ошибка'); }
}

// Пост во все каналы аккаунта — операция bulk_post_chans, как в боте.
async function submitBulkPostChans() {
  const errEl = document.getElementById('bpcErr');
  errEl.textContent = '';
  const accId = document.getElementById('bpAccount')?.value;
  const text = (document.getElementById('bpText')?.value || '').trim();
  if (!accId) { errEl.textContent = 'Выберите аккаунт'; return; }
  if (!text) { errEl.textContent = 'Введите текст поста'; return; }
  // Масштаб называем ДО нажатия: раньше число каналов приходило только в тосте,
  // когда посты уже ушли в Telegram.
  const bpT = await massTargets('bulk_post_chans', accId);
  if (bpT && bpT.total === 0) {
    errEl.textContent = 'У этого аккаунта нет каналов — сначала импортируйте их';
    return;
  }
  const bpWho = (bpT && bpT.sample.length) ? '\n\n' + _mpChList(bpT.sample, 5) : '';
  // Совет редактора (screens/editorial.js) — подсказка на подтверждении, не запрет.
  const bpEd = (typeof editorialReviewForConfirm === 'function') ? await editorialReviewForConfirm(text) : null;
  const bpEdNote = (bpEd && bpEd.needs_review && (bpEd.reasons||[]).length)
    ? '✍️ Редактор советует проверить:\n' + bpEd.reasons.map(function(x){return '• '+x;}).join('\n') + '\n\n'
    : '';
  if (!await askConfirm(bpEdNote + 'Опубликовать во все каналы этого аккаунта'
      + massScale(bpT, 'канал', 'канала', 'каналов') + '?' + bpWho
      + '\n\nПосты появятся в Telegram — массово отменить нельзя.')) return;
  try {
    const r = await api('/api/miniapp/channels/bulk_post', {method:'POST', body:JSON.stringify({
      acc_id: +accId, text,
    })});
    toast(`📤 Публикация запущена · каналов: ${r.channels} · операция #${r.op_id}`);
    if (r.op_id) pollOpResult(r.op_id, 'Пост во все каналы');
    document.getElementById('bpText').value = '';
    openMassOps();
  } catch(e) { errEl.textContent = errRu(e,'Ошибка'); }
}

// Массовая жалоба — операция mass_report. Самая рискованная после Strike.
async function submitMassReport() {
  const errEl = document.getElementById('mrErr');
  errEl.textContent = '';
  const target = (document.getElementById('mrTarget')?.value || '').trim();
  const reason = document.getElementById('mrReason')?.value || 'spam';
  const reportText = (document.getElementById('mrText')?.value || '').trim();
  const mode = document.getElementById('mrMode')?.value === 'msg' ? 'msg' : 'peer';
  const rawIds = (document.getElementById('mrMsgIds')?.value || '').trim();
  if (!target) { errEl.textContent = 'Укажите цель жалобы'; return; }
  const msgIds = [];
  if (mode === 'msg') {
    rawIds.split(/[\s,;]+/).forEach(part => {
      if (!part) return;
      const range = /^(\d+)\s*-\s*(\d+)$/.exec(part);
      if (range) {
        const lo = Number(range[1]), hi = Number(range[2]);
        if (lo > 0 && hi >= lo && hi - lo < 50) {
          for (let i = lo; i <= hi; i++) msgIds.push(i);
        }
      } else if (/^\d+$/.test(part) && Number(part) > 0) {
        msgIds.push(Number(part));
      }
    });
    if (!msgIds.length) { errEl.textContent = 'Укажите ID сообщений (12, 15 или 120-130)'; return; }
  }
  const accIds = [...document.querySelectorAll('.mj-acc-cb:checked')].map(cb=>+cb.value);
  const scope = accIds.length ? `${accIds.length} ${plural(accIds.length,'выбранному аккаунту','выбранным аккаунтам','выбранным аккаунтам')}` : 'ВСЕХ ваших активных аккаунтов';
  if (!await askConfirm(`Отправить жалобы на ${target} с ${scope}?\n\nРежим: ${mode==='msg' ? 'сообщения ('+msgIds.length+' шт.)' : 'профиль/канал'}\n\nЭто рискованная операция: жалобы идут с реальных аккаунтов и могут привести к ограничениям. Отменить отправленные жалобы нельзя. Решение о блокировке принимает Telegram.`)) return;
  try {
    const r = await api('/api/miniapp/mass_report', {method:'POST', body:JSON.stringify({
      target, reason, report_text: reportText, account_ids: accIds, mode,
      msg_ids: mode === 'msg' ? msgIds : [],
    })});
    toast(`🚨 Жалобы запущены · ${r.accounts} акк. · операция #${r.op_id}`+(r.note?' · '+r.note:''));
    if (r.op_id) pollOpResult(r.op_id, 'Массовая жалоба');
    document.getElementById('mrTarget').value = '';
    openMassOps();
  } catch(e) { errEl.textContent = errRu(e,'Ошибка'); }
}

async function submitBulkEdit() {
  const errEl = document.getElementById('beErr');
  errEl.textContent = '';
  const target = document.getElementById('beTarget').value;
  const field = document.getElementById('beField').value;
  const value = (document.getElementById('beValue').value || '').trim();
  if (!value) { errEl.textContent = 'Введите новое значение'; return; }
  const url = target==='bots' ? '/api/miniapp/bots/bulk_edit'
            : target==='channels' ? '/api/miniapp/channels/bulk_edit'
            : '/api/miniapp/accounts/bulk_profile';
  try {
    let payload = {field, value};
    let r;
    if (target === 'channels') {
      r = await api(url, {method:'POST', body:JSON.stringify(payload)});
      const sample = (r.sample||[]).slice(0,8).map(x=>`• ${x.old||'#'+x.channel_id} → ${x.new}`).join('\n');
      const more = r.total > 8 ? `\n…и ещё ${r.total-8}` : '';
      if (!await askConfirm(`Проверьте ${r.total} изменений:\n\n${sample}${more}\n\nПосле этого названия изменятся в Telegram.`)) return;
      payload.approval_token = r.approval_token;
      r = await api(url, {method:'POST', body:JSON.stringify(payload)});
    } else {
      const what = target==='bots' ? 'всех ваших ботов' : 'профили всех активных аккаунтов';
      if (!await askConfirm(`Изменить «${field}» у ${what}?\n\nНовое значение: ${value}`)) return;
      r = await api(url, {method:'POST', body:JSON.stringify(payload)});
    }
    toast(`✏️ Изменение «${r.field}» запущено · ${r.total} шт. · операция #${r.op_id}`);
    if (r.op_id) pollOpResult(r.op_id, 'Массовое редактирование');
    document.getElementById('beValue').value = '';
    openMassOps();
  } catch(e) { errEl.textContent = errRu(e,'Ошибка'); }
}

// Объявление во все группы аккаунта — операция group_announce, как в боте.
// Потолок суток на аккаунт владелец задаёт сам (поле рядом с текстом); сервер
// всё равно не пустит выше своего предела.
// Потолок суток на аккаунт: спрашиваем ТОЛЬКО когда он решает дело — групп
// больше, чем можно отправить сегодня. Поле в разметку не добавляем: страница
// первого открытия может только сокращаться.
async function _gaAskPerDay(plan) {
  if (!plan || !plan.rest) return plan.cap || 0;
  const v = await askPrompt('Групп в сутки с этого аккаунта (1–'
    + (plan.cap_max || 80) + '). Больше — выше риск флуда и бана в группах.',
    {value: String(plan.cap || 30)});
  if (v === null) return null;
  const n = parseInt(v, 10);
  return Number.isFinite(n) && n > 0 ? Math.min(n, plan.cap_max || 80) : (plan.cap || 0);
}

async function submitGroupAnnounce() {
  const errEl = document.getElementById('gaErr');
  errEl.textContent = '';
  const accId = document.getElementById('gaAccount')?.value;
  const text = (document.getElementById('gaText')?.value || '').trim();
  if (!accId) { errEl.textContent = 'Выберите аккаунт'; return; }
  if (!text) { errEl.textContent = 'Введите текст объявления'; return; }
  // Сообщения уйдут живым людям — число групп человек обязан видеть ДО нажатия,
  // а не узнавать из тоста после запуска.
  const gaT = await massTargets('group_announce', accId);
  if (gaT && gaT.total === 0) {
    errEl.textContent = 'У этого аккаунта нет групп — сначала импортируйте их';
    return;
  }
  const gaWho = (gaT && gaT.sample.length) ? '\n\n' + _mpChList(gaT.sample, 5) : '';
  // Исполнитель держит суточный потолок на аккаунт и продолжает назавтра:
  // обещать все группы «сегодня» нельзя. Спрашиваем план ДО подтверждения.
  let plan = null;
  try {
    plan = await api('/api/miniapp/groups/announce/preview', {method:'POST',
      body: JSON.stringify({acc_id: +accId})});
  } catch (e) { errEl.textContent = errRu(e, 'Не удалось посчитать темп'); return; }
  if (plan && plan.account_ready === false) {
    errEl.textContent = 'Аккаунт неактивен или без сессии — выберите другой';
    return;
  }
  let perDay = plan ? (plan.cap || 0) : 0;
  if (plan && plan.rest) {
    const chosen = await _gaAskPerDay(plan);
    if (chosen === null) return;
    if (chosen !== plan.cap) {
      try {
        plan = await api('/api/miniapp/groups/announce/preview', {method:'POST',
          body: JSON.stringify({acc_id: +accId, per_day: chosen})});
      } catch (e) { errEl.textContent = errRu(e, 'Не удалось посчитать темп'); return; }
    }
    perDay = chosen;
  }
  const gaPlan = plan && plan.words ? '\n\n' + plan.words + '.' : '';
  if (!await askConfirm('Разослать объявление во все группы этого аккаунта'
      + massScale(gaT, 'группа', 'группы', 'групп') + '?' + gaWho + gaPlan
      + '\n\nСообщения уйдут реальным людям — отменить отправку нельзя.')) return;
  try {
    const r = await api('/api/miniapp/groups/announce', {method:'POST', body:JSON.stringify({
      acc_id: +accId, text, per_day: perDay,
    })});
    toast('📣 Объявление поставлено · ' + (r.words || ('групп: ' + r.groups))
      + ' · операция #' + r.op_id);
    if (r.op_id) pollOpResult(r.op_id, 'Объявление в группы');
    document.getElementById('gaText').value = '';
    openMassOps();
  } catch(e) { errEl.textContent = errRu(e,'Ошибка'); }
}

// Импорт каналов/групп со всех активных аккаунтов (операции channel_import_all /
// group_import_all — те же, что в боте). Неразрушающая: только обнаруживает уже
// существующие ресурсы и заводит их в БД, поэтому подтверждения не просим.
async function importAllResources(kind, editorActive) {
  const isCh = kind === 'channels';
  const url = isCh ? '/api/miniapp/channels/import_all'
                   : '/api/miniapp/groups/import_all';
  try {
    const r = await api(url, {method:'POST', editorActive});
    toast(`📥 Импорт ${isCh?'каналов':'групп'} запущен · ${r.accounts} акк. · операция #${r.op_id}`);
    if (r.op_id) pollOpResult(r.op_id, isCh ? 'Импорт каналов' : 'Импорт групп');
  } catch(e) {
    if (!editorActive || editorActive()) toast('⚠️ ' + errRu(e,'Ошибка'));
  }
}

// Действие каталога живо, пока владелец на том же срезе списка каналов.
function _channelCatalogOrigin() {
  const token = TK, nav = STACK_REV, generation = CH_GENERATION, query = _chQuery(0);
  return () => Boolean(token) && TK === token && nav === STACK_REV && STACK.at(-1) === 's-channels' &&
    _chCurrent(generation, query);
}

async function chooseChannelCatalogImport() {
  const current = _channelCatalogOrigin();
  if (CH_IMPORT_CHOOSING || !current()) return;
  CH_IMPORT_CHOOSING = true;
  try {
    const v = await askChoice('Импорт в каталог', [
      {value:'channels', label:'📥 Каналы', sub:'Где ваш аккаунт владелец или администратор'},
      {value:'groups', label:'💬 Группы', sub:'Где состоят ваши подключённые аккаунты'},
    ], {dismissOnNavigation:true});
    if (current() && (v === 'channels' || v === 'groups')) await importAllResources(v,current);
  } finally { CH_IMPORT_CHOOSING = false; }
}

async function chMoreActions() {
  const v = await askChoice('Ещё по каналам', [
    {value: 'welcome', label: '👋 Изменить приветствие', sub: 'Приветствие новым подписчикам в одном или нескольких каналах'},
    {value: 'imp_ch', label: '📥 Импорт каналов с аккаунтов', sub: 'Найти каналы, где ваш аккаунт создатель или админ, и завести их сюда'},
    {value: 'imp_gr', label: '📥 Импорт групп', sub: 'Найти группы, где состоят ваши аккаунты, и завести их сюда'},
    {value: 'refresh', label: '🔄 Обновить данные из Telegram', sub: 'Имя, ссылка и число участников. Ничего не удаляет'},
    {value: 'mine', label: '🧹 Только мои (убрать чужие)', sub: 'Убрать карточки только при подтверждённой роли участника у всех проверенных аккаунтов'},
    {value: 'problems', label: '🛡 Убрать проблемные', sub: 'Открыть очистку каталога по результатам проверки'},
    {value: 'removed', label: '🗑 Удалённые и недоступные', sub: 'Что вы удалили и что пропало в Telegram'},
    {value: 'cat_imp', label: '📥 Импорт каталога', sub: 'Подтянуть каналы и группы из аккаунтов в каталог'},
    {value: 'export', label: '📤 Экспорт своих каналов', sub: 'Файл или список ссылок на каналы, где вы владелец или админ'},
    {value: 'plan', label: '📝 План описаний', sub: 'Описания каналов по шаблону и нише'},
  ]);
  if (v === 'welcome') return openChWelcome();
  if (v === 'imp_ch') return importAllResources('channels');
  if (v === 'imp_gr') return importAllResources('groups');
  if (v === 'refresh') return refreshChannelsMeta();
  if (v === 'mine') return reclassifyChannels();
  if (v === 'problems') return openRestrictionCleanup(0);
  if (v === 'removed') return openRemovedChannels();
  if (v === 'cat_imp') return chooseChannelCatalogImport();
  if (v === 'export') return exportMyChannels();
  if (v === 'plan') return openChannelDescriptionPlan();
}

// Экспорт своих каналов и ссылок на них. Собирает СЕРВЕР
// (/api/miniapp/channels/export) по всей базе, а не по загруженной странице
// списка: у кого каналов больше страницы, файл с экрана был бы неполным.
async function exportMyChannels() {
  const v = await askChoice('Экспорт своих каналов', [
    {value: 'csv', label: '📄 Файл CSV — каналы', sub: 'Название, ссылка, роль, участники. Открывается в Excel и Google Таблицах'},
    {value: 'csv_all', label: '📄 Файл CSV — каналы и группы', sub: 'То же, вместе с группами, где вы владелец или админ'},
    {value: 'copy', label: '📋 Скопировать ссылки', sub: 'Список ссылок на каналы — по одной в строке'},
  ]);
  if (v === 'csv') return exportCSV('/api/miniapp/channels/export?kind=channel');
  if (v === 'csv_all') return exportCSV('/api/miniapp/channels/export?kind=all');
  if (v !== 'copy') return;
  let r;
  try { r = await api('/api/miniapp/channels/export?kind=channel&format=json'); }
  catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось собрать список')); return; }
  const items = (r && r.items) || [];
  const links = items.map(it => it.link).filter(Boolean);
  if (!links.length) {
    toast(items.length ? '⚠️ У ваших каналов нет сохранённых ссылок' : '⚠️ Своих каналов пока нет');
    return;
  }
  const text = items.filter(it => it.link)
    .map(it => (it.title ? it.title + ' — ' : '') + it.link).join('\n');
  const skipped = items.length - links.length;
  const msg = `📋 Скопировано ссылок: ${links.length}` + (skipped ? ` · без ссылки: ${skipped}` : '')
    + (r.truncated ? ' · список неполный' : '');
  // Буфер обмена Telegram пускает только в ответ на касание, а список пришёл
  // запросом — касание могло «остыть». Тогда спрашиваем: «Да» — новое касание.
  if (await copyToClipboard(text, msg)) return;
  if (await askConfirm(`Список готов: ${links.length} ${plural(links.length,'ссылка','ссылки','ссылок')}. Скопировать?`))
    await copyToClipboard(text, msg);
}

async function reclassifyChannels() {
  if (!await askConfirm('Проверить роль во всех каналах/группах и убрать чужие (где аккаунт только подписчик)?\n\nУбираются только карточки без подтверждённых прав, когда все аккаунты подтвердили роль участника. При неполной проверке карточки сохраняются. В Telegram ничего не удаляется.')) return;
  try {
    const r = await api('/api/miniapp/channels/reclassify', {method:'POST', body:JSON.stringify({prune:true})});
    toast(`🔄 Проверка инфраструктуры запущена · ${r.accounts} акк. · операция #${r.op_id}`);
    if (r.op_id) pollOpResult(r.op_id, 'Переопределение инфраструктуры', ()=>openChannels());
  } catch(e) { toast('⚠️ ' + errRu(e,'Ошибка')); }
}

// Подтянуть карточки каналов из Telegram: имя, ссылку, число участников, роль.
// Та же операция reclassify_channels, но prune:false — НИЧЕГО не удаляет. Нужна,
// когда канал переименовали/сменили ссылку не через Infragram: сам по себе список
// обновляется фоновым обходом раз в несколько часов.
async function refreshChannelsMeta() {
  const current = _channelCatalogOrigin();
  if (!current()) return;
  try {
    const r = await api('/api/miniapp/channels/reclassify', {method:'POST', body:JSON.stringify({prune:false})});
    toast(`🔄 Обновление запущено · ${r.accounts} акк. · операция #${r.op_id}`);
    if (r.op_id) pollOpResult(r.op_id, 'Обновление списка каналов', ()=>{
      // Не возвращаем пользователя со страницы, куда он уже ушёл, и
      // не сбрасываем новый срез или сделанный им выбор.
      if (current() && !CH_SEL_MODE) void reloadChannels();
    });
  } catch(e) { toast('⚠️ ' + errRu(e,'Ошибка')); }
}

// Массовое вступление/выход — те же операции bulk_join/bulk_leave, что в боте.
async function submitMassMembership(kind) {
  const errEl = document.getElementById('mjErr');
  errEl.textContent = '';
  const raw = (document.getElementById('mjTargets')?.value || '').trim();
  const targets = raw.split(/[\s,;]+/).map(s=>s.trim()).filter(Boolean);
  if (!targets.length) { errEl.textContent = 'Укажите хотя бы один канал/группу'; return; }
  const accIds = [...document.querySelectorAll('.mj-acc-cb:checked')].map(cb=>+cb.value);
  if (!accIds.length) { errEl.textContent = 'Выберите хотя бы один аккаунт'; return; }
  const delay = document.getElementById('mjDelay')?.value || 'smart';
  const isJoin = kind === 'join';
  const word = isJoin ? 'вступить в' : 'выйти из';
  // Прогноз ДО подтверждения: сколько займёт и чем рискует. Считает сервер
  // той же дверью, что и бот (capacity_planner), по тем же аккаунтам, что
  // возьмёт сам запуск. Сбой прогноза не выдаём за согласие владельца.
  let plan;
  try {
    plan = await api('/api/miniapp/channels/bulk_membership/preview', {method:'POST',
      body: JSON.stringify({kind, targets, account_ids: accIds})});
  } catch(e) { errEl.textContent = errRu(e,'Не удалось рассчитать прогноз'); return; }
  const skipped = Number(plan.skipped_accounts || 0);
  // Действие затрагивает реальные аккаунты и обратимо только вручную → подтверждаем.
  if (!await askConfirm(`Массово ${word} ${targets.length} ${plural(targets.length,'чате','чатах','чатах')} с ${plan.accounts} ${plural(plan.accounts,'аккаунта','аккаунтов','аккаунтов')}?\n\nТемп: ${document.getElementById('mjDelay').selectedOptions[0].textContent}\nВсего действий: ${plan.total_items}\nПрогноз: ${plan.words}`
      + (skipped ? `\nНе возьмём аккаунтов: ${skipped} (выключены или без сессии)` : '')
      + (plan.note ? `\n${plan.note}` : ''))) return;
  try {
    // URL пишем целиком, а не склейкой: статические гейты (мёртвые роуты)
    // не умеют разрешать динамические пути, да и грепается так честнее.
    const url = isJoin ? '/api/miniapp/channels/bulk_join'
                       : '/api/miniapp/channels/bulk_leave';
    const r = await api(url, {
      method:'POST',
      body: JSON.stringify({ targets, account_ids: accIds, delay_mode: delay }),
    });
    toast(`${isJoin?'🔗':'🚪'} Операция #${r.op_id} запущена · ${r.targets} чатов × ${r.accounts} акк.`+(r.note?' · '+r.note:''));
    if (r.op_id) pollOpResult(r.op_id, isJoin ? 'Массовое вступление' : 'Массовый выход');
    document.getElementById('mjTargets').value = '';
    openMassOps();
  } catch(e) { errEl.textContent = errRu(e,'Ошибка'); }
}

// ── Ecosystems ──────────────────────────────────────────────────
async function ecoLoadRecs() {
  const box = document.getElementById('ecoRecs');
  if (!box) return;
  try {
    const d = await api('/api/miniapp/ecosystem_recommendations');
    const recs = d.recommendations || [];
    if (!recs.length) { box.innerHTML = ''; return; }
    box.innerHTML = '<div class="sec">Что стоит сделать</div>' +
      '<div style="display:flex;flex-direction:column;gap:8px;padding:0 16px">' +
      recs.map(r=>{
        const t = typeof r === 'string' ? r : (r.text||'');
        const g = (typeof r === 'object' && r.go) ? ECO_REC_GO[r.go] : null;
        return `<div style="background:var(--bg2);border-left:3px solid var(--accent,#7c3aed);border-radius:0 10px 10px 0;padding:9px 12px">
          <div style="font-size:var(--fs-sm);line-height:1.45">${esc(t)}</div>
          ${g?`<button class="btn btn-s" style="margin-top:7px;font-size:var(--fs-sm);padding:6px 12px" onclick="${g.fn}">${esc(g.label)}</button>`:''}
        </div>`;
      }).join('') + '</div>';
  } catch (e) {
    // «Делать нечего» и «совет не загрузился» выглядели одинаково.
    box.innerHTML = '<div class="sec">Что стоит сделать</div>'
      + errHtml(errRu(e, 'Советы не загрузились'), retryCall('ecoLoadRecs'));
  }
}

async function openEcosystems() {
  push('s-ecosystems');
  txt('ecoList','<div class="spin-wrap"><div class="spin"></div></div>');
  ecoLoadRecs();
  ecoLoadSnooze();
  try {
    const d = await api('/api/miniapp/ecosystems?limit=30&offset=0');
    ECO_ROWS = listOf(d, 'ecosystems');
    ECO_PAGE = (d && !Array.isArray(d) && d.page) ? d.page : null;
    openEcosystemsRender();
  } catch(e) { txt('ecoList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openEcosystems')})); }
}

async function ecoLoadSnooze() {
  try {
    const d = await api('/api/miniapp/ecosystem/alerts_snooze');
    ECO_SNOOZE_OPTS = d.options || [];
    txt('ecoSnooze', d.snoozed
      ? `<div class="lst"><div class="row"><div class="row-body">
           <div class="row-name">🔕 Оповещения отложены</div>
           <div class="row-val" style="color:var(--hint)">вернутся ${ago(d.until)}</div>
         </div><div class="row-right tap" role="button" tabindex="0" style="min-height:30px;line-height:30px;color:var(--blue);cursor:pointer" onclick="ecoSnoozeSet(0)">🔔 Присылать снова</div></div></div>`
      : `<div class="lst"><div class="row tap" role="button" tabindex="0" onclick="ecoSnoozePick()"><div class="row-body">
           <div class="row-name">🔔 Оповещения по экосистемам приходят</div>
           <div class="row-val" style="color:var(--hint)">деградация, перегрузка и нехватка ресурсов</div>
         </div><div class="row-right">🔕 Отложить</div></div></div>`);
  } catch(e) { txt('ecoSnooze', ''); }
}

async function ecoSnoozePick() {
  const opts = ECO_SNOOZE_OPTS.length ? ECO_SNOOZE_OPTS : [{hours:24, label:'24 часа'}];
  const h = await askChoice('На сколько отложить оповещения',
    opts.map(o => ({label: o.label, value: String(o.hours)})));
  if (!h) return;
  await ecoSnoozeSet(Number(h));
}

async function ecoSnoozeSet(hours) {
  try {
    const r = await api('/api/miniapp/ecosystem/alerts_snooze',
      {method:'POST', body: JSON.stringify({hours: Number(hours)})});
    toast(r.message || 'Готово');
    ecoLoadSnooze();
  } catch(e) { toast('❗ ' + errRu(e)); }
}

// Отрисовка списка экосистем: читает глобалы, поэтому догрузка не
// перезапрашивает первую страницу и не схлопывает уже показанное.
// Срез по состоянию: архивные сети приходят вместе с живыми и терялись среди
// них — пометка была, а отобрать одни архивные нечем.
function ecoFilterSet(v) { window._ECOF = v; openEcosystemsRender(); }

function ecoFilterHtml() {
  const cur = window._ECOF || 'all';
  const chip = (v, label) => '<div class="chip' + (cur === v ? ' on' : '')
    + '" role="button" tabindex="0" onclick="ecoFilterSet(' + JSON.stringify(v) + ')">'
    + label + '</div>';
  const arch = ECO_ROWS.filter(ecoArch).length;
  return '<div class="filter-chips">' + chip('all', 'Все · ' + ECO_ROWS.length)
    + chip('active', 'Активные · ' + (ECO_ROWS.length - arch))
    + chip('archived', 'В архиве · ' + arch) + '</div>';
}

function openEcosystemsRender() {
  const _f = window._ECOF || 'all';
  const _rows = _f === 'all' ? ECO_ROWS
    : ECO_ROWS.filter(r => ecoArch(r) === (_f === 'archived'));
  if (!ECO_ROWS.length) {
    txt('ecoList', empty('🌐','Экосистем нет','Объедините активы в управляемую сеть',{label:'➕ Создать экосистему',fn:'openEcosystemModal()'}));
    const _el = document.getElementById('m-eco-val');
    if (_el) _el.textContent = '0 экосистем';
    return;
  }
  if (!_rows.length) {
    txt('ecoList', ecoFilterHtml() + empty('🗄', _f === 'archived'
      ? 'Архивных экосистем нет' : 'Активных экосистем нет',
      'Архив — это не удаление: убранная сеть ждёт вместе со своими объектами',
      {label: 'Показать все', fn: "ecoFilterSet('all')"}));
    return;
  }
  txt('ecoList', ecoFilterHtml() + _rows.map(r => `
      <div class="row tap" onclick="openEcoDetail(${r.id},'${escJs(r.name)}')">
        <div class="row-ico" style="background:var(--bg-green-16)">${[...(ECO_TYPES[r.ecosystem_type]||'🌐')][0]}</div>
        <div class="row-body">
          <div class="row-name">${esc(r.name)}${ecoArch(r)?' <span class="badge b-gy">в архиве</span>':''}</div>
          <div class="row-val">${ECO_TYPES[r.ecosystem_type]||r.ecosystem_type||'—'} · ${RISK_LABEL[r.risk_level]||r.risk_level||'—'}</div>
          <div class="row-val">Участников: ${r.member_count||0} · Здоровье: ${((r.health_score||1)*100).toFixed(0)}%</div>
          ${r.region?`<div class="row-val" style="color:var(--hint)">📍 ${esc(r.region)}</div>`:''}
        </div>
        <div class="row-right" style="display:flex;gap:6px;align-items:center">
          ${ecoArchBtn(r)}
          <button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);color:var(--red)" onclick="event.stopPropagation();deleteEcosystem(${r.id},this)" aria-label="Удалить">✕</button>
          <span class="chev">›</span>
        </div>
      </div>
    `).join('')
      + UI.more({shown: _rows.length, total: _f === 'all' && ECO_PAGE ? ECO_PAGE.total : null,
                 maybeMore: !!(ECO_PAGE && ECO_PAGE.has_more), fn: 'ecoMore',
                 allLabel: 'Показаны все экосистемы'}));
  const _ecoTotal = ECO_PAGE && ECO_PAGE.total != null ? ECO_PAGE.total : ECO_ROWS.length;
  const _ecoEl = document.getElementById('m-eco-val');
  if (_ecoEl) _ecoEl.textContent = num(_ecoTotal)+' экосистем';
}

// Догрузка экосистем. Кнопка UI.more звала ecoMore, а функции не было:
// нажатие бросало ReferenceError и не делало НИЧЕГО — то есть «Загрузить ещё»
// был нарисованной кнопкой. Поймал сторож кнопок без функции.
// Архив экосистемы. На экране была ровно одна дверь на выход — крестик,
// который стирает сеть вместе со связями насовсем; обратимое «в архив»
// умел только бот. Статус база отдавала и раньше, но его никто не показывал:
// архивная сеть выглядела как живая.
function ecoArch(r) { return String((r && r.status) || '') === 'archived'; }

function ecoArchBtn(r) {
  const on = ecoArch(r);
  return '<button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm)"'
    + ' aria-label="' + (on ? 'Вернуть из архива' : 'В архив') + '"'
    + ' onclick="event.stopPropagation();ecoArchSet(' + Number(r.id) + ','
    + (on ? 'false' : 'true') + ')">' + (on ? '↩︎' : '🗄') + '</button>';
}

async function ecoArchSet(id, archived) {
  if (archived && !await askConfirm('Убрать экосистему в архив? Активы останутся на месте, '
      + 'связи сохранятся. Вернуть сеть можно в любой момент — это не удаление.')) return;
  try {
    const r = await api('/api/miniapp/ecosystem/' + Number(id) + '/archive',
      {method:'POST', body: JSON.stringify({archived: !!archived})});
    toast(r.message || 'Готово');
    const row = ECO_ROWS.find(x => Number(x.id) === Number(id));
    if (row) row.status = r.status || (archived ? 'archived' : 'active');
    openEcosystemsRender();
  } catch(e) { toast('❗ ' + errRu(e, 'Не удалось изменить состояние экосистемы')); }
}

async function ecoMore() {
  try {
    const d = await api('/api/miniapp/ecosystems?limit=30&offset=' + ECO_ROWS.length);
    ECO_ROWS = ECO_ROWS.concat(listOf(d, 'ecosystems'));
    ECO_PAGE = (d && !Array.isArray(d) && d.page) ? d.page : null;
    openEcosystemsRender();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось подгрузить экосистемы')); }
}

function ecoObjRu(t) { return ECO_OBJ_RU[String(t||'').toLowerCase()] || (t||'объект'); }

function ecoRoleRu(r) { return ECO_ROLE_RU[String(r||'').toLowerCase()] || (r||'участник'); }

function ecoEvRu(e) { return ECO_EV_RU[String(e||'').toLowerCase()] || (e||'событие'); }

// Переход к самому объекту: из состава экосистемы видно аккаунт, канал и бота.
function ecoOpenMember(type, id) {
  const t = String(type||'').toLowerCase();
  if (t === 'account') return openAccount(id);
  if (t === 'bot') return openBot(id);
  if (t === 'channel' || t === 'group') return openChannel(id);
  toast('⚠️ Для этого типа объекта нет отдельного экрана');
}

async function ecoDropMember(type, id, name) {
  if (!CUR_ECO_ID) return;
  if (!await askConfirm(`Убрать ${ecoObjRu(type).toLowerCase()} «${name||id}» из экосистемы?\n\nСам объект останется — уйдёт только привязка.`)) return;
  try {
    await api(`/api/miniapp/ecosystem/${CUR_ECO_ID}/member/drop`, {method:'POST',
      body: JSON.stringify({object_type:type, object_id:id})});
    toast('✅ Убран из экосистемы');
    openEcoDetail(CUR_ECO_ID, document.getElementById('ecodetail-name').textContent);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function ecoAutoDiscover() {
  if (!CUR_ECO_ID) return;
  if (!await askConfirm('Авто-наполнить экосистему подходящими аккаунтами/каналами/ботами?')) return;
  toast('🔎 Подбираю объекты…');
  try {
    const r = await api(`/api/miniapp/ecosystem/${CUR_ECO_ID}/auto_discover`, {method:'POST'});
    const parts = Object.entries(r.added||{}).filter(([k,v])=>v>0).map(([k,v])=>`${ECO_OBJ_RU[k]||k}: ${v}`);
    toast(r.total>0 ? `✅ Добавлено ${r.total} (${parts.join(', ')})` : 'Новых подходящих объектов не найдено');
    openEcoDetail(CUR_ECO_ID, document.getElementById('ecodetail-name').textContent);
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function ecoEdit() {
  const e = CUR_ECO; if (!e || !CUR_ECO_ID) return;
  const name = await askPrompt('Название экосистемы', {value: e.name || ''});
  if (name == null) return;
  if (!name.trim()) { toast('⚠️ Название не может быть пустым'); return; }
  const description = await askPrompt('Описание (можно оставить пустым)', {value: e.description || ''});
  if (description == null) return;
  try {
    await api('/api/miniapp/ecosystem/' + Number(CUR_ECO_ID), {method:'PUT',
      body: JSON.stringify({name: name.trim(), description: description.trim()})});
    toast('💾 Сохранено');
    back();
    openEcoDetail(CUR_ECO_ID, name.trim());
  } catch(err) { toast('⚠️ ' + errRu(err, 'Не удалось сохранить')); }
}

async function openEcoDetail(ecoId, ecoName, more) {
  CUR_ECO_ID = ecoId;
  if (!more) {
    push('s-ecodetail');
    ECO_MEMBERS = [];
    document.getElementById('ecodetail-name').textContent = ecoName||'Экосистема';
    txt('ecodetail-body','<div class="spin-wrap"><div class="spin"></div></div>');
  }
  try {
    const _off = more ? ECO_MEMBERS.length : 0;
    const d = await api(`/api/miniapp/ecosystem/${ecoId}?limit=50&offset=${_off}`);
    const e = d.eco;
    ECO_MEMBERS = _off ? ECO_MEMBERS.concat(listOf(d, 'members')) : listOf(d, 'members');
    const members = ECO_MEMBERS;
    const total = d.members_total != null ? d.members_total : members.length;
    const events = d.events||[];
    const sevCls = {info:'b-bl',warning:'b-or',error:'b-rd',critical:'b-rd'};
    const health = Math.round((e.health_score==null?1:e.health_score)*100);
    CUR_ECO = e;
    let html = `
      <div class="lst" style="margin:12px 16px 0">
        <div class="row"><div class="row-body"><div class="row-name">Тип</div><div class="row-val">${ECO_TYPES[e.ecosystem_type]||e.ecosystem_type||'—'}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Статус</div><div class="row-val">${stb(e.status)[1]}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Риск</div><div class="row-val">${RISK_LABEL[e.risk_level]||e.risk_level||'—'}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Здоровье</div>
          <div class="row-val" style="color:${health>=80?'var(--green)':(health>=50?'var(--orange,#f59e0b)':'var(--red)')}">${health}%</div></div></div>
        ${e.description?`<div class="row"><div class="row-body"><div class="row-name">Описание</div><div class="row-val">${esc(e.description)}</div></div></div>`:''}
      </div>
      <div style="margin:12px 16px 0;display:flex;gap:8px">
        <button class="btn btn-p" style="flex:2" onclick="ecoAutoDiscover()">🔎 Авто-наполнить участников</button>
        <button class="btn btn-s" style="flex:1" onclick="ecoEdit()">✏️ Изменить</button>
      </div>
      <!-- Авто-управление: opt-in флаг, который читает фоновый цикл
           ecosystem_brain.run_auto_management. Переключатель был ТОЛЬКО в боте,
           то есть из приложения нельзя было ни включить его, ни узнать, включён
           ли он. Подпись честно называет, что именно цикл делает. -->
      <div class="lst" style="margin:8px 16px 0"><div class="row"><div class="row-body">
        <label class="chk-row" style="display:flex;align-items:center;gap:8px;font-size:var(--fs-base)">
          <input type="checkbox" id="ecoAutoManage" ${d.auto_manage ? 'checked' : ''}
                 onchange="ecoSetAutoManage(this)"> Вести экосистему самостоятельно
        </label>
        <div class="row-val" style="white-space:normal;line-height:1.4;color:var(--hint)">
          Раз в шесть часов система сама добавит сюда ваши новые каналы и уберёт те,
          что перестали публиковать. Ничего не публикует и операций не создаёт.
        </div>
      </div></div></div>
      <div class="lst" style="margin:12px 16px 0"><div class="row"><div class="row-body">
        <div class="row-name">🤖 Авто-управление: ${d.auto_manage?'включено':'выключено'}</div>
        <div class="row-val">Раз в 6 часов добавляет ваши новые каналы и убирает из экосистемы те, что не постят больше 30 дней (сами каналы не удаляются)</div></div>
        <button class="btn btn-s" onclick="ecoAutoManage(${!d.auto_manage})">${d.auto_manage?'Выключить':'Включить'}</button></div></div>
      <div class="sec" style="margin-top:8px">Участники${total?' ('+num(total)+')':''}</div>
      <div class="lst" style="margin:0 16px">`;
    if (!members.length) {
      html += empty('👥','Пока никого','Нажмите «Авто-наполнить» — система подберёт аккаунты, каналы и ботов сама',
                    {label:'🔎 Авто-наполнить', fn:'ecoAutoDiscover()'});
    } else {
      html += members.map(m=>{
        const t = String(m.object_type||'').toLowerCase();
        const nm = m.name ? m.name : (ecoObjRu(t)+' #'+m.object_id);
        return `<div class="row tap" onclick="ecoOpenMember('${escJs(t)}',${Number(m.object_id)})">
          <div class="row-ico" style="background:var(--bg-blue-16)">${ECO_OBJ_ICO[t]||'🌐'}</div>
          <div class="row-body">
            <div class="row-name">${esc(nm)}</div>
            <div class="row-val">${esc(ecoObjRu(t))} · ${esc(ecoRoleRu(m.role))} · ${ago(m.added_at)}</div>
          </div>
          <div class="row-right" style="display:flex;gap:6px;align-items:center">
            <button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);color:var(--red)"
              onclick="event.stopPropagation();ecoDropMember('${escJs(t)}',${Number(m.object_id)},'${escJs(nm)}')"
              aria-label="Убрать из экосистемы">✕</button>
            <span class="chev">›</span>
          </div></div>`;
      }).join('');
      html += moreBtn(members.length, total,
        `openEcoDetail(${Number(ecoId)}, '${escJs(String(ecoName||''))}', 1)`);
    }
    html += `</div>
      <div class="sec" style="margin-top:8px">События${events.length?' ('+events.length+')':''}</div>
      <div class="lst" style="margin:0 16px">`;
    if (!events.length) {
      html += empty('📋','Событий пока нет','Здесь будет видно, что система делала с экосистемой: наполнение, пересчёт метрик, клонирование');
    } else {
      html += events.map(ev=>`
          <div class="row"><div class="row-body">
            <div class="row-name"><span class="badge ${sevCls[ev.severity]||'b-gy'}">${esc(sevRu(ev.severity))}</span> ${esc(ev.title)}</div>
            <div class="row-val">${esc(ecoEvRu(ev.event_type))} · ${ago(ev.occurred_at)}</div>
          </div></div>`).join('');
    }
    html += `</div>
      <div class="sec" style="margin-top:8px">Отклонения</div>
      <div id="ecoDrift" style="margin:0 16px">
        <button class="btn btn-s" style="width:100%" onclick="ecoDrift()">🔀 Проверить, что в экосистеме не так</button>
      </div>
      <div class="sec" style="margin-top:8px">Пересчёт</div>
      <div style="padding:0 16px;font-size:var(--fs-sm);color:var(--hint);line-height:1.45">
        Здоровье, давление и риск выше — это сохранённые числа, а не живой замер.
        Пересчёт обновляет их по текущему состоянию участников. Сверка состава
        убирает из экосистемы объекты, которых в базе больше нет, и называет те,
        с которыми что-то не так.
      </div>
      <div style="display:flex;gap:8px;padding:8px 16px 0">
        <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="ecoResync('scores')">🔄 Пересчитать метрики</button>
        <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="ecoResync('members')">🧹 Сверить состав</button>
      </div>
      <div id="ecoResyncBox" style="margin:8px 16px 0"></div>
      <div class="sec" style="margin-top:8px">ДНК экосистемы</div>
      <div style="padding:0 16px;font-size:var(--fs-sm);color:var(--hint);line-height:1.45">
        Слепок — это настройки удачной экосистемы (тип, регион, описание), снятые
        один раз и применяемые к остальным. Состав участников слепок не переносит:
        для копии вместе с составом есть «Клонировать».
      </div>
      <div style="display:flex;gap:8px;padding:8px 16px 0">
        <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="ecoDnaCapture()">🧬 Снять слепок</button>
        <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="ecoDnaPick()">🧪 Применить слепок</button>
      </div>
      <div id="ecoDnaBox" style="margin:8px 16px 0"></div>
      <div style="display:flex;gap:8px;padding:12px 16px 20px">
        <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="openEcoOverlaps(${ecoId})">🔀 Пересечения</button>
        <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="ecoClone()">📑 Клонировать</button>
        <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:10px 6px" onclick="goTab('accounts')">📱 Все аккаунты</button>
      </div>`;
    txt('ecodetail-body', html);
  } catch(e) { txt('ecodetail-body', errHtml(errRu(e), `openEcoDetail(${ecoId})`)); }
}

// Пересчёт метрик и сверка состава. Оба умения (`sync_ecosystem_scores`,
// `sync_ecosystem_members`) жили ТОЛЬКО в боте, хотя карточка экосистемы в
// мини-аппе показывала именно те числа, которые они обновляют: здоровье
// старело до того дня, когда владелец зайдёт в бота, и карточка уверенно
// показывала здоровье экосистемы, половина аккаунтов которой уже забанена.
async function ecoAutoManage(on) {
  if (!CUR_ECO_ID) return;
  try {
    await api('/api/miniapp/ecosystem/' + CUR_ECO_ID + '/auto_manage', {method: 'POST', body: JSON.stringify({enabled: on})});
    toast(on ? '🤖 Авто-управление включено' : 'Авто-управление выключено');
    await openEcoDetail(CUR_ECO_ID);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось переключить')); }
}

async function ecoResync(mode) {
  if (!CUR_ECO_ID) return;
  if (mode === 'members' && !await askConfirm('Сверить состав экосистемы?\n\nОбъекты, которых в базе больше нет, выпадут из экосистемы. Сами аккаунты, каналы и прокси не удаляются — только их связь с этой экосистемой.')) return;
  const box = document.getElementById('ecoResyncBox');
  if (box) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/ecosystem/' + CUR_ECO_ID + '/resync',
      {method: 'POST', body: JSON.stringify({mode: mode})});
    // Текст серверный: числа знает только он.
    toast(d.message || '🔄 Готово');
    if (box) {
      const stale = listOf(d, 'stale');
      box.innerHTML = stale.length
        ? '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:4px">С этими участниками что-то не так:</div>'
          + stale.map(m => '<div style="font-size:var(--fs-md);padding:4px 0;border-bottom:1px solid var(--border)">'
              + '<b>' + esc(m.type_ru || '') + '</b> ' + esc(m.label || '')
              + '<div style="font-size:var(--fs-sm);color:var(--red)">' + esc(m.issue || '') + '</div></div>').join('')
        : '';
    }
    // Числа в карточке только что изменились — перечитываем её, иначе экран
    // показывает старое здоровье рядом с тостом «пересчитано».
    if (mode === 'scores') await openEcoDetail(CUR_ECO_ID);
  } catch (e) {
    if (box) box.innerHTML = '';
    toast('⚠️ ' + errRu(e, 'Пересчёт не удался'));
  }
}

async function ecoDnaCapture() {
  if (!CUR_ECO_ID) return;
  // askPrompt, а не нативный prompt: внутри Telegram WebView его может не
  // быть вовсе, и кнопка тогда просто ничего не делает.
  const name = ((await askPrompt('Как назвать слепок?',
                                 {placeholder:'По имени его потом и выбирают'})) || '').trim();
  if (!name) return;
  try {
    const d = await api(`/api/miniapp/ecosystem/${Number(CUR_ECO_ID)}/dna/capture`,
                        {method:'POST', body: JSON.stringify({name, dna_type:'custom'})});
    toast('🧬 ' + (d && d.message ? d.message : 'Слепок снят'));
    ecoDnaPick();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Слепок не снялся')); }
}

async function ecoDnaPick(append) {
  const box = document.getElementById('ecoDnaBox');
  if (!box) return;
  if (!append) ECO_DNA_OFFSET = 0;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/ecosystem_dna?limit=' + ECO_DNA_PAGE + '&offset=' + ECO_DNA_OFFSET);
    const rows = listOf(d, 'items');
    const dnaTotal = totalOf(d, rows);
    if (!rows.length && !ECO_DNA_OFFSET) {
      box.innerHTML = empty('🧬','Слепков пока нет',
        'Снимите слепок с экосистемы, которая вас устраивает, — и применяйте его к остальным');
      return;
    }
    box.innerHTML = '<div class="lst">' + rows.map(r => `
      <div class="row"><div class="row-body">
        <div class="row-name">${esc(r.name || ('Слепок #' + r.id))}</div>
        <div class="row-val">${esc(r.type_ru || '')}${r.mine ? '' : ' · общий'} · ${ago(r.created_at)}</div>
      </div>
      <div class="row-right" style="display:flex;gap:6px;align-items:center">
        <button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm)" onclick="ecoDnaApply(${Number(r.id)},'${escJs(r.name||'')}')">Применить</button>
        ${r.mine ? `<button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);color:var(--red)" onclick="ecoDnaDelete(${Number(r.id)},'${escJs(r.name||'')}')" aria-label="Удалить слепок">✕</button>` : ''}
      </div></div>`).join('') + '</div>'
      + moreBtn(rows.length, dnaTotal, 'ecoDnaMore()');
  } catch(e) {
    // Пустой блок читался бы как «слепков нет», а их могло быть сколько угодно.
    box.innerHTML = errHtml(errRu(e, 'Слепки не загрузились'), retryCall('ecoDnaPick'));
  }
}

function ecoDnaMore() { ECO_DNA_OFFSET += ECO_DNA_PAGE; ecoDnaPick(true); }

async function ecoDnaApply(dnaId, name) {
  if (!CUR_ECO_ID) return;
  if (!(await askConfirm('Применить слепок «' + (name||('#'+dnaId)) + '» к этой экосистеме? Изменятся её настройки: тип, регион, описание. Состав участников не тронется.'))) return;
  try {
    const d = await api(`/api/miniapp/ecosystem/${Number(CUR_ECO_ID)}/dna/apply`,
                        {method:'POST', body: JSON.stringify({dna_id: Number(dnaId)})});
    // Что именно изменилось, называет сервер и по-русски: экран не должен
    // печатать имена столбцов.
    toast('🧪 ' + (d && d.message ? d.message : 'Слепок применён'));
    openEcoDetail(CUR_ECO_ID, (CUR_ECO && CUR_ECO.name) || '');
  } catch(e) { toast('⚠️ ' + errRu(e, 'Слепок не применился')); }
}

async function ecoDnaDelete(dnaId, name) {
  if (!(await askConfirm('Удалить слепок «' + (name||('#'+dnaId)) + '»? Экосистемы, к которым он уже применён, не изменятся.'))) return;
  try {
    await api('/api/miniapp/ecosystem_dna/' + Number(dnaId), {method:'DELETE'});
    toast('🗑 Слепок удалён');
    ecoDnaPick();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Слепок не удалился')); }
}

async function ecoClone() {
  if (!CUR_ECO_ID) return;
  const base = (CUR_ECO && CUR_ECO.name) || 'Экосистема';
  const name = ((await askPrompt('Название копии',
                                 {value: base + ' — копия'})) || '').trim();
  if (!name) return;
  try {
    const d = await api(`/api/miniapp/ecosystem/${Number(CUR_ECO_ID)}/clone`,
                        {method:'POST', body: JSON.stringify({name})});
    toast('📑 ' + (d && d.message ? d.message : 'Копия создана'));
    if (d && d.eco_id) openEcoDetail(Number(d.eco_id), name);
  } catch(e) { toast('⚠️ ' + errRu(e, 'Копия не создалась')); }
}

// Разбор экосистемы на отклонения. Весь ecosystem_brain (здоровье, давление,
// риск, дрейф) жил ТОЛЬКО в Telegram-боте, и там печатал пять отклонений из
// сколько угодно; в мини-аппе карточка показывала состав и события, то есть
// что в экосистеме ЕСТЬ, и молчала о том, что в ней не так. Подписи видов
// приходят с сервера — список один для бота и мини-аппа.
async function ecoDrift() {
  if (!CUR_ECO_ID) return;
  txt('ecoDrift', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api(`/api/miniapp/ecosystem/${Number(CUR_ECO_ID)}/drift`);
    const items = listOf(d, 'items'), hist = (d && d.history) || [];
    let out = '';
    if (!items.length) {
      out = empty('✅','Отклонений нет','Состав и настройки экосистемы в порядке');
    } else {
      out = '<div class="lst">' + items.map(r => `
        <div class="row">
          <div class="row-body">
            <div class="row-name">${esc(r.label||'⚠️ Отклонение')}</div>
            <div class="row-val">${esc(r.description||'')}</div>
            ${r.suggested_fix?`<div class="row-val" style="color:var(--hint)">💡 ${esc(r.suggested_fix)}</div>`:''}
          </div>
        </div>`).join('') + '</div>';
    }
    // Сколько это висит: по одному разбору не отличить новое отклонение от
    // того, что не лечат неделю. Журнал движок писал всегда, читать было нечем.
    const old = hist.filter(h => h.times > 1);
    if (old.length) {
      out += `<div class="sec" style="margin-top:8px">Повторяется</div><div class="lst">`
        + old.slice(0, 10).map(h => `
        <div class="row"><div class="row-body">
          <div class="row-name">${esc(h.label||'⚠️ Отклонение')}</div>
          <div class="row-val">${esc(h.description||'')}</div>
          <div class="row-val" style="color:var(--hint)">замечено ${num(h.times)} ${plural(h.times,'раз','раза','раз')} · впервые ${ago(h.first_seen)}</div>
        </div></div>`).join('') + '</div>';
    }
    out += `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="ecoDrift()">↺ Проверить снова</button>`;
    txt('ecoDrift', out);
  } catch (e) {
    txt('ecoDrift', errHtml(errRu(e, 'Не удалось разобрать экосистему'), 'ecoDrift()'));
  }
}

// ── Channel Factory ─────────────────────────────────────────────
// Мост к Гео-сети: создать каналы/группы по гео. Тип актива — по чекбоксу
// «группа/канал» на экране фабрики. Гео-создание идёт пайплайном гео-сети.
function cfOpenGeo() {
  const g = document.getElementById('cfIsGroup');
  openGpCreateModal(g && g.checked ? 'group' : 'channel');
}

function cfAccAll(on) { window._cfDraft.selectChannelAccounts(on); }

async function loadCfRecentMore() { CFR_OFFSET = CFR_ROWS.length; await loadCfRecent(true); }

// Живой предпросмотр генерируемых имён/@ до создания. prefix: 'cf' (каналы) | 'bf' (боты).
async function previewFactoryNames(prefix) {
  try {
    const version=document.getElementById('s-chanfactory').cfVersion;
    const {renderFactoryNamePreview} = await import(new URL('factory_name_preview.js', document.baseURI));
    await renderFactoryNamePreview(prefix, '/api/miniapp/factory/name_preview', api, esc, errRu, version);
  } catch(e) { toast('Не удалось открыть предпросмотр @'); }
}

async function submitChannelFactory() {
  const receipt=document.getElementById('cfReceipt').factoryReceipt;
  if (!receipt || receipt.blocked()) return;
  const title = document.getElementById('cfTitle').value.trim();
  const about = document.getElementById('cfAbout').value.trim();
  const errEl = document.getElementById('cfErr');
  errEl.textContent='';
  const accts = [...document.querySelectorAll('#cfAccts .ca-acc-cb:checked')].map(cb => +cb.value);
  const isGroup = !!document.getElementById('cfIsGroup')?.checked;
  const count = Number(document.getElementById('cfCount')?.value);
  const nameMode = document.getElementById('cfNameMode')?.value || 'num';
  const usernameTpl = (document.getElementById('cfUname')?.value || '').trim();
  const firstPost = (document.getElementById('cfFirstPost')?.value || '').trim();
  const pinFirst = !!document.getElementById('cfPinFirst')?.checked;
  const seedCount = Math.max(0, parseInt(document.getElementById('cfSeed')?.value) || 0);
  const engageCount = Math.max(0, parseInt(document.getElementById('cfEngage')?.value) || 0);
  if (!title) { errEl.textContent='Укажите название'; return; }
  if (!accts.length) { errEl.textContent='Выберите хотя бы один аккаунт'; return; }
  if (!Number.isInteger(count) || count < 1 || count > 20) {
    errEl.textContent='Укажите целое число ресурсов на аккаунт: от 1 до 20';
    document.getElementById('cfCount')?.focus();
    return;
  }
  const total = accts.length * count;
  const what = isGroup ? 'групп' : 'каналов';
  // Необратимо — каналы/группы реально появятся в Telegram.
  let _extra = '';
  if (firstPost) _extra += `\n• первый пост${pinFirst?' + закреп':''}`;
  if (seedCount>0) _extra += `\n• автопосев: +${seedCount} подписчиков на каждый`;
  if (engageCount>0) _extra += `\n• оживление: реакции и просмотры от ${engageCount} аккаунтов`;
  const payload = {
      account_ids: accts, channel_count: count, title, about, is_group: isGroup, name_mode: nameMode,
      username_template: usernameTpl, username_exact: !!document.getElementById('cfExactUname')?.checked,
      first_post: firstPost, pin_first_post: pinFirst, seed_count: seedCount,
      engage_count: engageCount,
  };
  const root=document.getElementById('s-chanfactory');
  await guardFactoryWrite(root,{
    extra:()=>root.cfVersion,
    summary:`Создать ${total} ${what} на ${accts.length} ${plural(accts.length,'аккаунте','аккаунтах','аккаунтах')}?${_extra?('\nПосле создания:'+_extra):''}\nОни реально появятся в Telegram — отменить создание нельзя.`,
    perform:()=>receipt.submit(payload),
    success:r=>{
    if (!r) return;
    receipt.acknowledge(r);
    const id=r.operation_id||r.op_id;
    toast(`🏭 В очереди: ${r.count || total} ${what} · #${id}`);
    if (id) pollOpResult(id,'Создание '+what);
    window._cfDraft.clearChannelDraft(root);
    loadCfRecent();
    },
    failure:e=>{errEl.textContent=errRu(e,'Ошибка');},
    stale:()=>{errEl.textContent='Настройки изменились. Подтвердите заново.';},
  });
}

// ── Позиции каналов в поиске ────────────────────────────────────
// Выпадашка каналов принадлежит одному посещению экрана: поздний ответ
// прошлого открытия или другого сеанса не подменяет список (перенос #524).
async function loadChannelRanks(offset=0,focus=false) {
  clearTimeout(crTimer);
  const seq=++crSeq,q=document.getElementById('crQuery').value.trim();
  const current=()=>seq===crSeq && document.getElementById('s-chranks').classList.contains('show');
  txt('crPage','Загрузка…'); txt('crList','');
  try {
    const d=await api('/api/miniapp/channel_rankings?'+new URLSearchParams({q,offset,limit:60}));
    if(!current()) return;
    // `page` без `total` печатался как «1–25 из undefined»: число в подписи
    // берём, только если оно пришло числом, иначе говорим один диапазон.
    const rows=d.keywords||[],p=d.page||{};
    if(offset && !rows.length) return loadChannelRanks();
    txt('crList',rows.map(k=>channelRankRow(k)).join('') || '<p>Нет совпадений</p>');
    const btn=(label,n)=>`<button class="btn btn-s" onclick="loadChannelRanks(${n},true)">${label}</button>`;
    // «из ${p.total}» печатало «из undefined»: общий конверт страницы
    // (`_page_meta`) НАМЕРЕННО не кладёт total, когда счёт по всей выборке
    // дорог, и это законная форма ответа. Неизвестный итог не выдумываем и
    // не превращаем в ноль — просто не обещаем его. Найдено рендером.
    txt('crPage',rows.length ? `${offset+1}–${offset+rows.length}`
      +(p && p.total!=null ? ` из ${num(p.total)}` : '')
      +(offset?btn('Назад',offset-60):'')+(p.has_more?btn('Дальше',offset+rows.length):''):'');
    if(focus) document.getElementById('crPage').focus();
  } catch(e) {
    if(!current()) return;
    txt('crPage',''); txt('crList',errHtml(errRu(e),retryCall('loadChannelRanks',offset)));
  }
}
function channelRankRow(k) {
  const found=k.observation==='position_recorded';
  const status=found?'#'+Number(k.position):k.checked_at?'Позиция не записана':'Нет замера';
  const move=found && k.prev_position ? k.prev_position-k.position : 0;
  return `<div class="row"><div class="row-body">
    <div class="row-name">${esc(k.title)}</div><div class="row-val">${esc(k.keyword)}</div>
    <p>${status}${move>0?' ▲':move<0?' ▼':''}${k.checked_at?' · '+dt(k.checked_at):''}</p></div>
    <button class="btn btn-s" onclick="removeChannelKeyword(${Number(k.id)},this)" aria-label="Удалить ключ">✕</button></div>`;
}

function filterChannelRanks() {
  ++crSeq;
  clearTimeout(crTimer);
  txt('crPage',''); txt('crList','');
  crTimer=setTimeout(()=>loadChannelRanks(),250);
}

async function addChannelKeyword() {
  const errEl = document.getElementById('crErr'); errEl.textContent='';
  const channel_id = document.getElementById('crChannel').value;
  const keyword = document.getElementById('crKeyword').value.trim();
  if (!channel_id) { errEl.textContent='Выберите канал'; return; }
  if (!keyword) { errEl.textContent='Введите ключевое слово'; return; }
  try {
    await api('/api/miniapp/channel_rankings/add', {method:'POST', body:JSON.stringify({channel_id, keyword})});
    document.getElementById('crKeyword').value='';
    toast('✅ Ключ добавлен');
    loadChannelRanks();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
}

async function removeChannelKeyword(id, _el) {
  if (!await confirmDelete('Снять с отслеживания ключ', _el)) return;
  try {
    await api('/api/miniapp/channel_rankings/remove', {method:'POST', body:JSON.stringify({id})});
    loadChannelRanks();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function checkChannelRanks() {
  try {
    const r = await api('/api/miniapp/channel_rankings/check', {method:'POST', body:'{}'});
    toast('🔄 Замер запущен · операция #'+(r.op_id||''));
    if (r.op_id) pollOpResult(r.op_id, 'Замер позиций');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Включить/выключить авто-ведение экосистемы. Флажок возвращаем на место при
// отказе: иначе экран показывал бы включённым то, что сервер не принял.
async function ecoSetAutoManage(box) {
  if (!box || CUR_ECO_ID == null) return;
  const want = !!box.checked;
  box.disabled = true;
  try {
    const r = await api(`/api/miniapp/ecosystem/${Number(CUR_ECO_ID)}/auto_manage`,
      {method:'POST', body:JSON.stringify({enabled: want})});
    box.checked = !!(r && r.auto_manage);
    toast(box.checked ? '✅ Система будет вести экосистему сама'
                      : '⏹ Сама вести не буду');
  } catch(e) {
    box.checked = !want;
    toast('⚠️ ' + errRu(e, 'Ошибка'));
  } finally { box.disabled = false; }
}
