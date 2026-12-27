// Готовность и паспорта ресурсов (services/resource_lifecycle, /api/miniapp/lifecycle/*).
// Паспорт показывает замысел рядом с тем, что подтвердил Telegram. Готовность — вывод из
// проверяемых требований: возраст и активность в неё не входят.
'use strict';

// Всё устройство экранов живёт внутри одной функции: на старте приложения грузятся только имена входов.
let RL_KIT = null;
function _rlKit() { return RL_KIT||(RL_KIT=_rlBuild()); }
function rlDo(name, ...args) { return _rlKit()[name](...args); }
function rlOrigin(value) { return rlDo('rlPickOrigin',value); }
function openResourceLifecycle(origin) { return rlDo('rlShowOverview',origin); }
function openResourcePassport(origin, ref) { return rlDo('rlShowPassport',origin,ref); }
function openProfileHistory(id) { return rlDo('rlShowHistory',id); }

function _rlBuild() {
  const RL_MARK = {ready:'✅', not_ready:'⛔', unknown:'❔'};
  const RL_STATE = {confirmed:'✅', exists:'🗂', planned:'▫️', missing:'⛔', unknown:'❔'};
  const RL_REQUEST = {pending:'в очереди', running:'выполняется', done:'выполнено', partial:'выполнено не всё',
    failed:'не выполнено', unknown:'исход не подтверждён', cancelled:'отменено'};
  const RL_TURN = {};
  let RL_ORIGIN = 'farm', RL_SEEN = null, RL_FILTER = null, RL_CARD = null, RL_REF = ['farm','0'], RL_FIELDS = [], RL_PROFILE = 0, RL_BASE = 0;
  const RL_STALE = new Set();

  // Стили нужны только этим экранам, поэтому не входят в первое открытие приложения.
  function _rlStyles() {
    if (document.getElementById('rl-styles')) return;
    const el=document.createElement('style');
    el.id='rl-styles';
    el.textContent=`
  .rl-row{align-items:flex-start}
  .rl-wrap{white-space:normal;overflow:visible;overflow-wrap:anywhere}
  .rl-actions{display:flex;flex-wrap:wrap;gap:var(--ui-s2)}
  .rl-row .ui-btn,.rl-actions .ui-btn{min-height:40px}
  .rl-edit{display:block;margin-bottom:var(--ui-s3);font-size:var(--ui-fs-sm);color:var(--ui-muted);overflow-wrap:anywhere}
  .rl-edit .inp{display:block;width:100%;box-sizing:border-box;margin-top:var(--ui-s1)}
  .rl-edit .field-note{display:block}
  .rl-preview{white-space:pre-wrap;overflow-wrap:anywhere;padding:var(--ui-s3);background:var(--ui-surface);border:1px solid var(--ui-line);border-radius:var(--ui-r)}
  .rl-table{width:100%;border-collapse:collapse;font-size:var(--ui-fs-sm)}
  .rl-table th,.rl-table td{padding:var(--ui-s2) var(--ui-s1);border-bottom:1px solid var(--ui-line);text-align:center}
  .rl-table th[scope=row]{text-align:left;font-weight:400}`;
    document.head.append(el);
  }

  // Список позади карточки устаревает после записи, поэтому при возврате «назад» он перечитывается.
  function _rlScreen(id, title, refresh) {
    _rlStyles();
    if (!document.getElementById(id)) {
      const el=_mountClassicScreen(id,title,refresh,{burger:true});
      new MutationObserver(()=>{ if (STACK.at(-1)===id && RL_STALE.delete(id)) refresh(); })
        .observe(el,{attributes:true,attributeFilter:['class']});
    }
    RL_STALE.delete(id);
    delete document.getElementById(id+'-body').dataset.ready;
    if (STACK.at(-1)!==id) push(id);
    return refresh();
  }

  // Ответ, пришедший после ухода с экрана или смены владельца, не рисуем и не считаем успехом.
  function _rlLive(sid) {
    const scope=_editorAuth(), turn=RL_TURN[sid]=(RL_TURN[sid]||0)+1;
    return {editorScope:scope, editorActive:()=>turn===RL_TURN[sid] && STACK.at(-1)===sid && scope===_editorAuth()};
  }
  async function _rlLoad(sid, path, retry, paint) {
    const box=document.getElementById(sid+'-body'), live=_rlLive(sid);
    if (!box) return;
    if (!box.dataset.ready) box.innerHTML=UI.skeleton(4);
    try {
      const d=await (path.body?api(path.path,{...live,method:'POST',body:JSON.stringify(path.body)}):api(path, live));
      if (!live.editorActive()) return;
      box.innerHTML=paint(d);
      box.dataset.ready='1';
    } catch(e) {
      if (live.editorActive()) { delete box.dataset.ready; box.innerHTML=errHtml(errRu(e,'Не загрузилось'), retry); }
    }
  }
  // Запись: один запрос за раз. После обрыва результат неизвестен, поэтому экран перечитывается, а не повторяет.
  async function _rlSend(sid, path, body, done, refresh) {
    const box=document.getElementById(sid+'-body');
    if (!box || box.dataset.busy) return;
    const scope=_editorAuth(), live=()=>STACK.at(-1)===sid && scope===_editorAuth();
    box.dataset.busy='1';
    try {
      const d=await api(path,
        {method:'POST', body:JSON.stringify(body||{}), editorScope:scope, editorActive:live, noAuthReplay:true});
      if (!live()) return;
      if (d?.ok!==true) throw Error('Результат не подтверждён. Обновите экран.');
      for (const id of ['s-rl','s-lab']) if (id!==sid) RL_STALE.add(id);
      if (done) toast(typeof done==='function'?done(d):done);
      if (refresh) await refresh(d);
      return d;
    } catch(e) {
      if (live()) toast(errRu(e,'Результат не подтверждён. Обновите экран.'));
    } finally { delete box.dataset.busy; }
  }
  function _rlWhen(iso) {
    const d=new Date(iso||'');
    return isNaN(d) ? '' : d.toLocaleString('ru-RU',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'});
  }
  const _rlRow=(name,lines,right='')=>'<div class="row rl-row"><div class="row-body"><div class="row-name rl-wrap">'+name+'</div>'+
    lines.filter(Boolean).map(x=>'<div class="row-val rl-wrap">'+x+'</div>').join('')+'</div>'+
    (right?'<div class="row-right">'+right+'</div>':'')+'</div>';

  // ── Обзор: сначала вывод и причины, потом список ─────────────────────────────

  function rlShowOverview(origin) {
    RL_ORIGIN=['channel','bot'].includes(origin)?origin:'farm';
    RL_FILTER=null;
    return _rlScreen('s-rl','Готовность ресурсов',()=>rlOverview());
  }
  function rlPickOrigin(value) { RL_ORIGIN=value; RL_FILTER=null; return rlOverview(); }
  function rlOverview() {
    return _rlLoad('s-rl','/api/miniapp/lifecycle/overview?origin='+RL_ORIGIN,"rlDo('rlOverview')",d=>{ RL_SEEN=d; return _rlOverviewHtml(); });
  }
  function rlVerdict(key) { RL_FILTER=RL_FILTER?.verdict===key?null:{verdict:key}; txt('s-rl-body',_rlOverviewHtml()); }
  function rlCause(i) {
    const cause=RL_SEEN?.causes[i];
    if (!cause) return;
    RL_FILTER={keys:new Set(cause.resources),title:cause.title};
    txt('s-rl-body',_rlOverviewHtml());
    document.getElementById('rl-list')?.scrollIntoView({block:'start'});
  }
  function rlVerifyAll() {
    // Потолок пачки называется ДО запуска: раньше экран молча брал первые сто
    // и отчитывался только о них, а остаток выглядел пропавшим.
    const all=RL_SEEN.items.filter(i=>i.verdict==='unknown').map(i=>i.ref);
    const refs=all.slice(0,LIFECYCLE_VERIFY_MAX);
    const rest=all.length-refs.length;
    const tail=rest?' Осталось вне этой пачки: '+num(rest)
      +' — за раз сверяется не больше '+num(LIFECYCLE_VERIFY_MAX)
      +', запустите ещё раз.':'';
    return _rlSend('s-rl','/api/miniapp/lifecycle/verify',{origin:RL_ORIGIN,refs},
      d=>(d.queued?'На сверку поставлено: '+d.queued+'. До 20 за проход, проход раз в 15 минут.':'Эти ресурсы уже в очереди на сверку')+tail,rlOverview);
  }
  function rlAll() { RL_FILTER=null; txt('s-rl-body',_rlOverviewHtml()); }
  function _rlOverviewHtml() {
    const d=RL_SEEN, f=RL_FILTER;
    const ru=n=>UI.num(n)+' '+plural(n,'ресурс','ресурса','ресурсов');
    const items=d.items.filter(i=>!f||(f.verdict?i.verdict===f.verdict:f.keys.has(i.key)));
    let h='<div class="ui-block">'+UI.segmented(Object.entries(d.origins).map(([value,label])=>({value,label})),d.origin,'rlOrigin')+
      UI.stats(Object.entries(d.labels).map(([k,label])=>({ico:RL_MARK[k],label,value:UI.num(d.counts[k]),fn:'rlDo',args:['rlVerdict',k]})))+
      '<div class="field-note">Готовность — это выполненные требования с доказательством. Возраст и активность не считаются.</div>'+
      (d.counts.unknown?UI.button('Сверить неизвестные: '+UI.num(Math.min(d.counts.unknown,100)),'rlDo','rlVerifyAll'):'')+'</div>';
    if (d.causes.length) h+=UI.block('Что мешает',d.causes.slice(0,8).map((c,i)=>UI.alert({
      severity:c.severity==='not_ready'?'high':'medium',title:c.title+' · '+ru(c.resources.length),
      detail:c.why,buttonHtml:UI.button('Показать','rlDo','rlCause',i)})).join(''));
    if (d.single_points.length) h+=UI.block('Держатся на одном аккаунте',d.single_points.slice(0,5).map(s=>UI.alert({
      severity:'medium',title:'Аккаунт #'+s.account+' · '+ru(s.resources.length),
      detail:'Если он пропадёт, вести эти ресурсы будет некому. Назначьте резервного администратора.'})).join(''));
    h+='<div id="rl-list">'+UI.block(f?(f.title||d.labels[f.verdict]):'Ресурсы',items.length?items.map(i=>
      '<div class="row rl-row" role="button" tabindex="0" onclick="'+UI.call('openResourcePassport',i.origin,i.ref)+'">'+
      '<div class="row-ico" aria-label="'+UI.esc(i.label)+'">'+RL_MARK[i.verdict]+'</div><div class="row-body">'+
      '<div class="row-name rl-wrap">'+UI.esc(i.title||'Без названия')+'</div><div class="row-val rl-wrap">'+
      UI.esc(i.first||'Требования выполнены: '+i.met+' из '+i.of)+'</div></div><div class="row-right">›</div></div>').join(''):
      UI.empty(d.total?'Таких ресурсов нет':'Здесь пока нет ресурсов'),f?{label:'Все',fn:'rlDo',args:['rlAll']}:null)+'</div>';
    if (d.shown<d.total) h+='<div class="field-note ui-block">Проверены '+UI.num(d.shown)+' из '+UI.num(d.total)+'. Выводы относятся только к ним.</div>';
    return h;
  }

  // ── Паспорт одного ресурса ───────────────────────────────────────────────────

  function rlShowPassport(origin, ref) {
    if (!/^[a-z]+$/.test(origin)||!/^[1-9][0-9]{0,17}$/.test(String(ref))) return;
    RL_REF=[origin,String(ref)]; RL_CARD=null;
    return _rlScreen('s-rl-card','Паспорт ресурса',()=>rlCard());
  }
  const _rlPath=tail=>'/api/miniapp/lifecycle/resources/'+RL_REF.join('/')+(tail||'');
  function rlCard() {
    return _rlLoad('s-rl-card',_rlPath(),"rlDo('rlCard')",d=>{
      const p=d?.passport;
      if (d?.ok!==true||p?.origin!==RL_REF[0]||p.ref!==RL_REF[1]||p.key!==RL_REF.join(':')) throw Error();
      RL_CARD=p; RL_FIELDS=d.fields; return _rlCardHtml(p);
    });
  }
  function _rlCardHtml(p) {
    const a=p.assessment, open=a.requirements.filter(r=>r.ok!==true), fix=open.filter(r=>r.fix==='repair');
    const request=p.requests[0], waiting=request&&['pending','running'].includes(request.status);
    let h='<div class="ui-block"><div class="ui-block-title">'+UI.esc(p.title||'Без названия')+'</div><div class="field-note">'+
      UI.esc([p.address,p.status_label,p.origin_label].filter(Boolean).join(' · '))+'</div>'+
      UI.alert({severity:a.verdict==='ready'?'':a.verdict==='unknown'?'medium':'high',
        title:RL_MARK[a.verdict]+' '+a.label,detail:'Требований выполнено: '+a.met+' из '+a.total,
        buttonHtml:p.can_verify&&!waiting?UI.button('Сверить с Telegram','rlDo','rlVerify')+
          (fix.length&&p.can_repair?' '+UI.button('Исправить: '+fix.map(r=>r.title.toLowerCase()).join(', '),'rlDo','rlRepair'):''):''})+
      (request?'<div class="field-note" role="status">'+(request.kind==='repair'?'Исправление':'Сверка')+': '+
        UI.esc((RL_REQUEST[request.status]||request.status)+(request.note?'. '+request.note:''))+' · '+_rlWhen(request.at)+
        (request.status==='pending'?' '+UI.button('Отменить','rlDo','rlCancel',request.id):'')+'</div>':'')+'</div>';
    if (open.length) h+=UI.block('Что не выполнено',open.map(r=>_rlRow((r.ok===false?'⛔ ':'❔ ')+UI.esc(r.title),[UI.esc(r.why)])).join(''));
    if (p.conflicts.length) h+=UI.block('Настройки мешают друг другу',p.conflicts.map(c=>
      UI.alert({severity:'medium',title:c.text})).join(''));
    h+=UI.block('Замысел и факт',p.facts.map(f=>_rlRow((f.matches===false?'⚠️':RL_STATE[f.state])+' '+UI.esc(f.label),[
      f.want!==null?'Задано: '+UI.esc(f.want):'', f.have!==null?'В Telegram: '+UI.esc(f.have):'',
      f.matches===false?'Не совпадает с заданным':'', UI.esc(f.state_label+(f.reason?': '+f.reason:'')+(f.at?' · '+f.source+', '+_rlWhen(f.at):''))])).join(''));
    h+=UI.block('Настройки ресурса',p.config.map(c=>'<div id="rl-set-'+UI.esc(c.field)+'">'+_rlSetting(c)+'</div>').join('')+
      '<div class="field-note">Своё значение сильнее профиля. Telegram меняется только после «Исправить».</div>');
    h+=UI.block('История настроек',p.revisions.length?_rlRevisions(p.revisions,'rlRestore'):UI.empty('Своих настроек ещё не было'));
    h+='<div class="ui-block">'+UI.resourceFold('Журнал наблюдений','Последние 50',p.events.length?p.events.map(e=>
      _rlRow((e.ok?'':'⚠️ ')+UI.esc(e.label),[UI.esc(e.text),UI.esc(e.source+' · ')+_rlWhen(e.at)])).join(''):UI.empty('Наблюдений ещё нет'))+'</div>';
    return h;
  }
  function _rlSetting(c) {
    const other=c.shadowed.filter(s=>s.text!==c.text);
    const hidden=other.length?'Вместо: '+other.map(s=>s.text+' ('+s.layer.toLowerCase()+')').join(', '):'';
    return _rlRow(UI.esc(c.label),[UI.esc(c.text)+(c.layer?' · <b>'+UI.esc(c.layer)+'</b>':''),UI.esc(hidden),
      c.since?'С версии '+c.since.rev+', '+_rlWhen(c.since.at):''],c.editable?UI.button('Изменить','rlDo','rlEdit',c.field):'');
  }
  function _rlRevisions(list, fn) {
    return list.map((r,i)=>_rlRow('Версия '+r.rev+(i?'':' · действует'),[UI.esc(r.note||''),_rlWhen(r.at),
      ...r.changes.map(c=>UI.esc(c.label+': '+c.before+' → '+c.after))],i?UI.button('Вернуть','rlDo',fn,r.rev):'')).join('');
  }
  function _rlControl(field, value) {
    const v=value===null||value===undefined?'':value, attrs='id="rl-value" class="inp" aria-label="'+UI.esc(field.label)+'"';
    if (field.type==='bool') return '<select '+attrs+'><option value="1"'+(v===true?' selected':'')+'>да</option><option value=""'+(v===true?'':' selected')+'>нет</option></select>';
    if (field.type==='enum') return '<select '+attrs+'>'+Object.entries(field.choices).map(([k,l])=>
      '<option value="'+UI.esc(k)+'"'+(k===v?' selected':'')+'>'+UI.esc(l)+'</option>').join('')+'</select>';
    if (field.type==='int') return '<input '+attrs+' type="number" min="'+field.low+'" max="'+field.high+'" value="'+UI.esc(v)+'">';
    if (field.type==='list') return '<textarea '+attrs+' rows="5" placeholder="Заготовки через строку ---">'+UI.esc((v||[]).join('\n---\n'))+'</textarea>';
    return field.limit>100?'<textarea '+attrs+' rows="4">'+UI.esc(v)+'</textarea>':'<input '+attrs+' value="'+UI.esc(v)+'">';
  }
  function rlEdit(key) {
    const c=RL_CARD?.config.find(x=>x.field===key), field=RL_FIELDS.find(x=>x.key===key);
    if (!c||!field) return;
    if (document.getElementById('rl-value')) rlEditClose();
    const box=document.getElementById('rl-set-'+key);
    box.innerHTML='<label class="rl-edit">'+UI.esc(c.label)+_rlControl(field,c.value)+'</label><div class="rl-actions">'+
      UI.button('Сохранить','rlDo','rlSave',key)+(c.own?UI.button('Вернуть общее','rlDo','rlInherit',key):'')+UI.button('Отмена','rlDo','rlEditClose')+'</div>';
    document.getElementById('rl-value').focus();
  }
  function rlEditClose() {
    const box=document.getElementById('rl-value')?.closest('[id^=rl-set-]');
    const c=box&&RL_CARD.config.find(x=>'rl-set-'+x.field===box.id);
    if (c) box.innerHTML=_rlSetting(c);
  }
  function _rlValue(field, raw) {
    if (field.type==='bool') return raw==='1';
    if (field.type==='int') return raw.trim()===''?null:Number(raw);
    if (field.type==='list') return raw.split(/\n-{3,}\n/).map(s=>s.trim()).filter(Boolean);
    return raw.trim();
  }
  const _rlConfigure=(key,value)=>_rlSend('s-rl-card',_rlPath('/settings'),{changes:{[key]:value},base_rev:RL_CARD.rev},'Настройка сохранена',rlCard);
  function rlSave(key) {
    const field=RL_FIELDS.find(x=>x.key===key), el=document.getElementById('rl-value');
    if (!field||!el) return;
    const value=_rlValue(field,el.value);
    if (field.type==='int'&&!Number.isInteger(value)) { toast('Введите целое число'); return; }
    return _rlConfigure(key,value);
  }
  function rlInherit(key) { return _rlConfigure(key,null); }
  async function rlRestore(rev) {
    const base=RL_CARD.rev;
    if (!await askConfirm('Вернуть настройки версии '+rev+'? Текущие останутся в истории.')) return;
    return _rlSend('s-rl-card',_rlPath('/restore'),{rev,base_rev:base},'Настройки восстановлены',rlCard);
  }
  const _rlQueued=d=>d.already?'Такой запрос уже в очереди':d.started?'Запущено. Обновите паспорт через минуту.':'В очереди. Выполнится в ближайший проход, обычно до 15 минут.';
  function rlVerify() { return _rlSend('s-rl-card',_rlPath('/verify'),{},_rlQueued,rlCard); }
  async function rlRepair() {
    const fix=RL_CARD.assessment.requirements.filter(r=>r.fix==='repair');
    const path=_rlPath('/repair');
    if (!fix.length||!await askConfirm('Изменить в Telegram?\n'+fix.map(r=>r.title+'. '+r.why).join('\n'))) return;
    return _rlSend('s-rl-card',path,{fields:fix.map(r=>r.key)},_rlQueued,rlCard);
  }
  function rlCancel(id) { return _rlSend('s-rl-card','/api/miniapp/lifecycle/requests/'+Number(id)+'/cancel',{},'Запрос отменён',rlCard); }

  // ── История профиля фермы ────────────────────────────────────────────────────

  function rlShowHistory(id) {
    if (!Number.isSafeInteger(id)||id<1) return;
    RL_PROFILE=id;
    return _rlScreen('s-rl-profile','История профиля',()=>rlProfile());
  }
  function rlProfile() {
    return _rlLoad('s-rl-profile','/api/miniapp/lifecycle/profiles/'+RL_PROFILE+'/history',"rlDo('rlProfile')",({profile:p})=>{
      RL_BASE=p.revisions[0]?.rev||0;
      return UI.block(p.name,'<div class="field-note">Профиль ведёт '+UI.num(p.resources)+' '+
        plural(p.resources,'ресурс','ресурса','ресурсов')+'. Возврат версии изменит их дальнейшие публикации.</div>'+
        _rlRevisions(p.revisions,'rlProfileRestore'));
    });
  }
  async function rlProfileRestore(rev) {
    const id=RL_PROFILE, base=RL_BASE;
    if (!await askConfirm('Вернуть версию '+rev+' профиля? Текущая останется в истории.')||id!==RL_PROFILE) return;
    return _rlSend('s-rl-profile','/api/miniapp/lifecycle/profiles/'+id+'/restore',{rev,base_rev:base},'Профиль восстановлен',rlProfile);
  }

  return {rlShowOverview, rlShowPassport, rlShowHistory, rlPickOrigin, rlOverview, rlVerdict, rlCause, rlAll, rlVerifyAll, rlCard, rlEdit, rlEditClose, rlSave, rlInherit, rlRestore, rlVerify, rlRepair, rlCancel, rlProfile, rlProfileRestore,
    screen:_rlScreen, load:_rlLoad, send:_rlSend, when:_rlWhen, row:_rlRow, mark:RL_MARK};
}
