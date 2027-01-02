// Explicit manual suggestion only. Nothing here is a saved or approved draft.
'use strict';
function labDo(name, ...args) {
  const k=LAB_KIT||= _labBuild();
  if(name!=='ai') return k[name](...args);
  // A = requested editor action; ai holds only this editor's ephemeral view.
  const [A]=args, ai=k.ai||={};
  if(!A) {
    ai.view={scope:_editorAuth(),rev:STACK_REV,turn:0,text:null};
    return `<details class=ui-block id=lab-ai><summary>ИИ: черновик</summary><label class=rl-edit>Тема<select id="lab-ai-theme" class=inp onchange="labDo('ai','reset')"><option value=general>Общее<option value=learning>Обучение<option value=nature>Природа<option value=creativity>Творчество</select></label><div class=field-note>2–5 слов, без личных данных.</div><button type=button class=btn id=lab-ai-request onclick="labDo('ai','request')">Запросить</button><div id=lab-ai-result role=status class=field-note></div><button type=button class=btn id=lab-ai-insert disabled onclick="labDo('ai','insert')">Вставить</button></details>`;
  }
  const v=ai.view, r=document.getElementById('lab-ai');
  // V = same visible draft generation, C = same bound owner/proof.
  const V=()=>v&&v===ai.view&&r?.isConnected&&STACK.at(-1)==='s-lab-draft'&&v.rev===STACK_REV;
  if(!V()) return;
  const s=v.scope, C=()=>V()&&s===_editorAuth()&&s.token&&s.proof===_deviceProof;
  // G looks up controls in this panel only; Z invalidates previous results.
  const G=id=>r.querySelector('#lab-ai-'+id), b=G('request'), o=G('result'), i=G('insert');
  const e='Черновик недоступен.';
  const Z=()=>{v.turn++;v.text=null;o.textContent='';i.disabled=true;};
  const ret=()=>{Z();b.disabled=true;o.textContent='Сеанс изменился.';};
  if(!C()) return ret();
  if(A==='reset') return Z();
  if(A==='insert') {
    const f=document.getElementById('lab-text');
    if(!v.text||!f||f.disabled) return;
    const p=f.selectionStart;
    if(f.value.length+v.text.length>f.maxLength) return toast('Лимит текста');
    f.setRangeText(v.text,p,p,'end');
    f.dispatchEvent(new Event('input',{bubbles:true}));
    return Z();
  }
  if(A!=='request') return;
  if(ai.pending===s) return toast('Запрос…');
  const theme=G('theme').value, t=document.getElementById('lab-ref');
  if(t&&!t.value) return toast('Выберите ресурс');
  if(!/^(general|learning|nature|creativity)$/.test(theme)) return;
  Z();
  // l fences both async responses and input/theme changes.
  const turn=v.turn, l=()=>C()&&v.turn===turn;
  b.disabled=true; ai.pending=s; o.textContent='Запрос…';
  return (async()=>{
    try {
      const request_id=crypto.randomUUID().replace(/-/g,'');
      if(!l()) return;
      const res=await fetchT('/api/miniapp/lifecycle/drafts/suggest',{
        method:'POST',credentials:'same-origin',cache:'no-store',redirect:'error',
        headers:{'Authorization':'Bearer '+s.token,'Content-Type':'application/json'},
        body:JSON.stringify({theme,request_id})
      });
      if(!l()) return;
      if(!res.ok) {o.textContent=res.status===429?'Лимит ИИ исчерпан.':e;return;}
      const d=await res.json(), text=d?.suggestion;
      if(!l()) return;
      if(d?.ok!==true||typeof text!=='string'||text.length>80||!/^[А-Яа-яЁё]{1,20}( [А-Яа-яЁё]{1,20}){1,4}$/.test(text))
        throw Error();
      v.text=text;o.textContent=text;i.disabled=false;
    } catch(_) { if(l()) o.textContent=e; }
    finally {
      if(ai.pending===s) ai.pending=null;
      if(C()) b.disabled=false; else if(V()) ret();
    }
  })();
}

// Лаборатория ресурсов: черновики с проверкой фактов и сравнение настроек на синтетической модели.
// Модель не обращается к Telegram; черновик выходит только после явного одобрения.


let LAB_KIT = null;
function labTab(tab) { return labDo('labPickTab',tab); }
function labKind(kind) { return labDo('labPickKind',kind); }
function openResourceLab(tab) { return labDo('labShow',tab); }
function openResourceDraft(id) { return labDo('labShowDraft',id); }

function _labBuild() {
  const {screen,load,send,when,row,mark}=_rlKit();
  let LAB_TAB = 'drafts', LAB_META = null, LAB_KIND = 'channel', LAB_VARIANTS = [], LAB_RESULT = null, LAB_DRAFT = null, LAB_LOST = new Set();
  const LAB_FLAGS = ['public','backup_admin','avatar','discussion'];
  const LAB_NEW = () => [{name:'А',profile:'',flags:['public']},{name:'Б',profile:'',flags:['public','backup_admin']}];

  function labShow(tab) {
    LAB_TAB=['compare','outage'].includes(tab)?tab:'drafts';
    LAB_RESULT=null; LAB_VARIANTS=LAB_NEW(); LAB_LOST=new Set();
    return screen('s-lab','Лаборатория ресурсов',()=>labRender());
  }
  function labPickTab(tab) { LAB_TAB=tab; delete document.getElementById('s-lab-body').dataset.ready; return labRender(); }
  const _labTabs=()=>'<div class="ui-block">'+UI.segmented([{value:'drafts',label:'Черновики'},{value:'compare',label:'Варианты'},{value:'outage',label:'Потеря аккаунта'}],LAB_TAB,'labTab')+'</div>';
  function labRender() {
    if (LAB_TAB==='compare') return load('s-lab','/api/miniapp/lifecycle/lab',"labDo('labRender')",d=>{ LAB_META=d; return _labCompareHtml(); });
    if (LAB_TAB==='outage') return load('s-lab',{path:'/api/miniapp/lifecycle/lab/outage',body:{accounts:[...LAB_LOST]}},"labDo('labRender')",_labOutageHtml);
    return load('s-lab','/api/miniapp/lifecycle/drafts',"labDo('labRender')",d=>{
      const soon=x=>['draft','approved'].includes(x.status)&&x.publish_after;
      const plan=d.items.filter(soon).sort((a,b)=>new Date(a.publish_after)-new Date(b.publish_after));
      const ok=plan.filter(x=>x.status==='approved').length;
      return _labTabs()+(plan.length?UI.block('План выхода','<div class="field-note">Одобрено '+UI.num(ok)+' из '+UI.num(plan.length)+
        (ok<plan.length?'. Неодобренные не выйдут.':'')+'</div>'+_labList(plan)):'')+
        UI.block(plan.length?'Без даты и вышедшие':'Черновики',_labList(d.items.filter(x=>!soon(x)))+
        (d.items.length<d.total?'<div class="field-note">Показаны последние '+UI.num(d.items.length)+' из '+UI.num(d.total)+'</div>':'')+
        UI.button('Новый черновик или план','openResourceDraft','new'));
    });
  }
  const _labList=items=>items.length?items.map(x=>
      '<div class="row rl-row" role="button" tabindex="0" onclick="'+UI.call('openResourceDraft',x.id)+'"><div class="row-body">'+
      '<div class="row-name rl-wrap">'+UI.esc(x.head||'Пустой текст')+'</div><div class="row-val rl-wrap">'+
      UI.esc([x.publish_after&&'не раньше '+when(x.publish_after),x.resource,x.status_label].filter(Boolean).join(' · '))+'</div>'+
      (x.stale||x.note?'<div class="row-val rl-wrap">⚠️ '+UI.esc(x.stale||x.note)+'</div>':'')+
      '</div><div class="row-right">›</div></div>').join(''):UI.empty('Черновиков пока нет');

  // ── Черновик ─────────────────────────────────────────────────────────────────

  function labShowDraft(id) {
    LAB_DRAFT={id:/^[1-9][0-9]{0,17}$/.test(String(id))?String(id):''};
    txt('s-lab-draft-body','');
    return screen('s-lab-draft','Черновик публикации',()=>labDraft());
  }
  async function labDraft() {
    if (labDirty()&&!await askConfirm('Правки не сохранены. Загрузить черновик заново?')) return;
    if (LAB_DRAFT.id) return load('s-lab-draft','/api/miniapp/lifecycle/drafts/'+LAB_DRAFT.id,"labDo('labDraft')",d=>_labDraftHtml(d.draft));
    return load('s-lab-draft','/api/miniapp/lifecycle/overview?origin=farm',"labDo('labDraft')",d=>{
      const targets=d.items.filter(i=>i.kind!=='bot');
      return targets.length?_labDraftHtml({id:'',editable:true,body:'',versions:[],targets}):UI.empty('Нет каналов и групп на ферме');
    });
  }
  const _labLocal=iso=>{ const d=new Date(iso||''); return isNaN(d)?'':new Date(d-d.getTimezoneOffset()*6e4).toISOString().slice(0,16); };
  function _labDraftHtml(d) {
    LAB_DRAFT=d;
    const r=d.review, lock=d.editable?'':' disabled', el=(k,v)=>'<div class="field-note">'+k+': '+UI.esc(v)+'</div>';
    let h='<div class="ui-block"'+(d.id?'':' oninput="labDo(&#39;labSave&#39;,true)"')+'>'+(d.id?'<div class="ui-block-title">'+UI.esc(d.resource)+'</div>'+
        el('Статус',d.status_label+(d.stale||d.note?'. '+(d.stale||d.note):''))+
        el('Назначение',[d.purpose,d.topic,d.language].filter(Boolean).join(' · ')):
      '<label class="rl-edit">Куда<select id="lab-ref" class="inp"><option value="">Выберите ресурс</option>'+d.targets.map(t=>'<option value="'+UI.esc(t.ref)+'">'+UI.esc(t.title)+'</option>').join('')+'</select></label>')+
      '<label class="rl-edit">Текст<textarea id="lab-text" class="inp" rows="9" maxlength="10000"'+lock+'>'+UI.esc(d.body)+'</textarea></label>'+
      '<label class="rl-edit">Выпустить не раньше<input id="lab-after" class="inp" type="datetime-local" value="'+_labLocal(d.publish_after)+'"'+lock+'></label>'+
      (d.id?'':'<label class="rl-edit">Шаг плана, дней<input id="lab-step" class="inp" type="number" min="1" max="30" value="1">'+
        '<span class="field-note">2–30 разных непустых текстов через ---. Каждый одобряется отдельно. Даты «не раньше», не расписание Telegram.</span></label><div id="lab-plan" class="field-note" role="status"></div>')+'</div>';
    if(d.editable)h+=labDo('ai');
    if (r?.claims.length) h+=UI.block('Проверка фактов',r.claims.map(c=>'<label class="rl-edit">«'+UI.esc(c.text)+'»<span class="field-note">'+
      UI.esc(c.kinds.join(', '))+'</span><input class="inp" data-claim="'+UI.esc(c.id)+'" maxlength="500" placeholder="Откуда это известно: ссылка или источник" value="'+
      UI.esc(c.proof)+'"'+lock+'></label>').join(''));
    if (r) h+=UI.block('Замечания',r.issues.length?r.issues.map(i=>UI.alert({severity:i.blocking?'high':'medium',title:i.text,
      detail:i.blocking?'Одобрить нельзя, пока не исправлено':'Совет, одобрению не мешает'})).join(''):UI.ok('Замечаний нет'));
    if (d.id) h+=UI.block('Так увидит читатель','<div class="rl-preview">'+UI.esc(d.body)+'</div>');
    h+='<div class="ui-block rl-actions">'+(d.editable?UI.button(d.id?'Сохранить версию':'Сохранить черновик','labDo','labSave'):'')+
      (d.status==='draft'&&r.can_approve?UI.button('Одобрить к публикации','labDo','labApprove'):'')+
      (['draft','approved','refused'].includes(d.status)?UI.button('Снять','labDo','labWithdraw'):'')+'</div>';
    if (d.versions.length>1) h+='<div class="ui-block">'+UI.resourceFold('Версии','Всего '+d.versions.length,d.versions.map((v,i)=>
      row('Версия '+v.version+(i?'':' · текущая'),[when(v.at),UI.esc(v.body)],i&&d.editable?UI.button('Взять текст','labDo','labTake',v.version):'')).join(''))+'</div>';
    return h;
  }
  function _labForm() {
    const text=document.getElementById('lab-text');
    if (!text) return null;
    const after=document.getElementById('lab-after').value, proofs={...LAB_DRAFT.proofs};
    document.querySelectorAll('#s-lab-draft-body [data-claim]').forEach(x=>{ proofs[x.dataset.claim]=x.value.trim(); });
    return {body:text.value.trim(),proofs,publish_after:after?new Date(after).toISOString():null};
  }
  function labDirty() {
    const f=LAB_DRAFT?.editable&&_labForm(), old=LAB_DRAFT?.proofs||{};
    return !!f&&(f.body!==LAB_DRAFT.body||_labLocal(f.publish_after)!==_labLocal(LAB_DRAFT.publish_after)||
      Object.keys(f.proofs).some(k=>f.proofs[k]!==(old[k]||'')));
  }
  function labTake(version) {
    const v=LAB_DRAFT.versions.find(x=>x.version===version);
    if (!v) return;
    document.getElementById('lab-text').value=v.body;
    toast('Текст версии '+version+' в редакторе. Сохраните, чтобы применить.');
  }
  // Показываем ответ сервера: он уже содержит новую проверку текста.
  const _labShow=d=>txt('s-lab-draft-body',_labDraftHtml(d.draft));
  function labSave(preview) {
    const f=_labForm();
    if (!f) return;
    const ref=document.getElementById('lab-ref')?.value;
    const parts=LAB_DRAFT.id?[]:f.body.split(/^-{3,}$/m).map(s=>s.trim());
    const n=parts.length, step=Number(document.getElementById('lab-step')?.value), days=(n-1)*step;
    const valid=ref&&n<=30&&!parts.includes('')&&new Set(parts).size===n&&f.publish_after&&step%1===0&&step>=1&&step<=30;
    if(!LAB_DRAFT.id) txt('lab-plan',n>1?(valid?n+' черновиков · '+days+' дн. · '+_labLocal(f.publish_after)+' — '+_labLocal(Date.parse(f.publish_after)+days*864e5):'Проверьте план'):'');
    if(preview) return;
    if (!f.body) return toast('Напишите текст');
    if (!LAB_DRAFT.id&&!ref) return toast('Выберите ресурс');
    if (n>1) {
      if (!valid) return toast('Проверьте план');
      return send('s-lab-draft','/api/miniapp/lifecycle/drafts/plan',{ref,bodies:parts,start:f.publish_after,every_days:step},
        d=>'План создан, черновиков: '+d.created+'. Каждый нужно одобрить.',()=>{ LAB_DRAFT=null; txt('s-lab-draft-body',''); back(); });
    }
    if (!LAB_DRAFT.id) f.ref=ref; else f.version=LAB_DRAFT.version;
    return send('s-lab-draft','/api/miniapp/lifecycle/drafts'+(LAB_DRAFT.id?'/'+LAB_DRAFT.id:''),f,'Сохранено. Публикация — только после одобрения.',_labShow);
  }
  async function labApprove() {
    if (labDirty()) { toast('Сначала сохраните правки: одобряется сохранённая версия'); return; }
    const {id,version,resource}=LAB_DRAFT;
    if (!await askConfirm('Одобрить версию '+version+' для «'+resource+'»? Она выйдет в ближайший слот публикации.')||LAB_DRAFT.id!==id) return;
    return send('s-lab-draft','/api/miniapp/lifecycle/drafts/'+id+'/approve',{version},'Одобрено',_labShow);
  }
  function labWithdraw() { return send('s-lab-draft','/api/miniapp/lifecycle/drafts/'+LAB_DRAFT.id+'/withdraw',{},'Черновик снят',_labShow); }

  // ── Сравнение настроек ───────────────────────────────────────────────────────

  const _labFields=()=>LAB_META.fields.filter(f=>f.kinds.includes(LAB_KIND)&&f.layers.includes('resource'));
  function _labCompareHtml() {
    const flags=LAB_META.fields.filter(f=>LAB_FLAGS.includes(f.key)&&f.kinds.includes(LAB_KIND));
    return _labTabs()+'<div class="ui-block"><div class="field-note">Каждый вариант проживает создание и сбои на модели. Telegram и ваши ресурсы не затрагиваются.</div>'+
      UI.segmented(Object.entries(LAB_META.kinds).map(([value,label])=>({value,label})),LAB_KIND,'labKind')+'</div>'+
      LAB_VARIANTS.map((v,i)=>UI.block('Вариант '+v.name,'<select class="inp" aria-label="Профиль варианта '+v.name+'" onchange="labDo(\'labProfile\','+i+',this.value)">'+
        '<option value="">Настройки по умолчанию</option>'+LAB_META.profiles.map(p=>'<option value="'+Number(p.id)+'"'+
          (String(p.id)===v.profile?' selected':'')+'>'+UI.esc(p.name)+'</option>').join('')+'</select>'+
        flags.map(f=>'<label class="chk-row tap-label"><input type="checkbox"'+(v.flags.includes(f.key)?' checked':'')+
          ' onchange="labDo(\'labFlag\','+i+',\''+f.key+'\',this.checked)"> '+UI.esc(f.label)+'</label>').join(''),
        i>1?{label:'Убрать',fn:'labDo',args:['labDrop',i]}:null)).join('')+
      '<div class="ui-block rl-actions">'+UI.button('Сравнить','labDo','labRun')+(LAB_VARIANTS.length<4?UI.button('Добавить вариант','labDo','labAdd'):'')+'</div>'+
      '<div id="lab-result">'+(LAB_RESULT?_labResultHtml(LAB_RESULT):'')+'</div>';
  }
  function _labResultHtml(d) {
    const names=d.variants.map(v=>UI.esc(v.name));
    return UI.block('Что выдержит каждый вариант','<div class="field-note">'+d.variants.map(v=>UI.esc(v.name)+': '+v.survives+' из '+v.of).join(' · ')+'</div>'+
      '<table class="rl-table"><thead><tr><th scope="col">Сбой</th>'+names.map(n=>'<th scope="col">'+n+'</th>').join('')+'</tr></thead><tbody>'+
      d.faults.map((f,i)=>'<tr><th scope="row">'+UI.esc(f.label)+'</th>'+d.variants.map(v=>
        '<td><span role="img" aria-label="'+UI.esc(v.cells[i].label)+'">'+mark[v.cells[i].verdict]+'</span></td>').join('')+'</tr>').join('')+'</tbody></table>'+
      '<div class="field-note">✅ готов · ⛔ не готов · ❔ нужна сверка</div>')+
      '<div class="ui-block">'+d.variants.map(v=>UI.resourceFold('Вариант '+v.name,'Почему',
        v.conflicts.map(c=>row('⚠️ '+UI.esc(c.text),[])).join('')+
        UI.button('Создать ресурсы по варианту '+v.name,'labDo','labUse',LAB_VARIANTS.findIndex(x=>x.name===v.name))+
        v.cells.map((c,i)=>c.breaks.length?row(UI.esc(d.faults[i].label),c.breaks.map(b=>UI.esc(b.title+': '+b.why))):'').join(''))).join('')+'</div>';
  }
  // ── Что остановится без аккаунта ─────────────────────────────────────────────

  function _labOutageHtml(d) {
    const name=a=>'#'+a.id+(a.name?' @'+a.name:''), r=d.result, list=(rows,tail)=>rows.slice(0,50).map(x=>
      '<div class="row rl-row" role="button" tabindex="0" onclick="'+UI.call('openResourcePassport',x.origin,x.ref)+'"><div class="row-body"><div class="row-name rl-wrap">'+
      UI.esc(x.title)+'</div>'+(tail?'<div class="row-val">'+tail(x)+'</div>':'')+'</div><div class="row-right">›</div></div>').join('')+
      (rows.length>50?'<div class="field-note">И ещё '+UI.num(rows.length-50)+'</div>':'');
    let h=_labTabs()+UI.block('Какие аккаунты пропадут','<div class="field-note">Расчёт по вашим ресурсам: вид на копии, ничего не меняется.'+
      (d.shown<d.total?' Учтены '+UI.num(d.shown)+' из '+UI.num(d.total)+'.':'')+'</div>'+
      (d.accounts.length?d.accounts.slice(0,100).map(a=>'<label class="chk-row tap-label"><input type="checkbox"'+(LAB_LOST.has(a.id)?' checked':'')+
        ' onchange="labDo(\'labLose\','+Number(a.id)+',this.checked)"> '+UI.esc(name(a))+' · ведёт '+UI.num(a.resources)+', из них один '+UI.num(a.alone)+'</label>').join('')+
        UI.button('Показать последствия','labDo','labRender'):UI.empty('Ни один рабочий аккаунт не ведёт ресурсы')));
    if (!r) return h;
    h+=UI.block('Остановятся: '+UI.num(r.stopped.length),r.stopped.length?list(r.stopped):UI.ok('Все ресурсы продолжат работать'));
    if (r.kept.length) h+=UI.block('Подхватит резерв: '+UI.num(r.kept.length),list(r.kept,x=>'Аккаунт #'+Number(x.by)));
    return h+'<div class="ui-block field-note">'+Object.entries(r.labels).map(([k,l])=>UI.esc(l)+': '+UI.num(r.before[k])+' → '+UI.num(r.after[k])).join(' · ')+'</div>';
  }
  function labLose(id,on) { if (on) LAB_LOST.add(id); else LAB_LOST.delete(id); }

  // ── От варианта к ресурсам ───────────────────────────────────────────────────

  // Профиль хранит темы, тексты и резерв; адрес, аватар и обсуждение задаются в форме создания.
  async function labUse(i) {
    const v=LAB_VARIANTS[i];
    if (!v) return;
    const base=LAB_META.profiles.find(p=>String(p.id)===v.profile), backup=v.flags.includes('backup_admin');
    const go=profile=>openFarmCreateFrom({kind:LAB_KIND,profile:String(profile),avatar:v.flags.includes('avatar'),
      public:v.flags.includes('public'),discussion:v.flags.includes('discussion')});
    if (base&&(base.values.backup_admin===true)===backup||!base&&!backup) return go(v.profile);
    const name=((base?base.name:'Вариант '+v.name)+(backup?' · с резервом':' · без резерва')).slice(0,80);
    if (!await askConfirm('Сохранить настройки варианта как профиль «'+name+'»? Он понадобится для создания.')) return;
    return send('s-lab','/api/miniapp/farm/profiles',{...base?.values,name,backup_admin:backup},'Профиль сохранён',d=>go(d.profile.id));
  }
  function _labRedraw() { LAB_RESULT=null; txt('s-lab-body',_labCompareHtml()); }
  function labPickKind(kind) { LAB_KIND=kind; _labRedraw(); }
  function _labStale() { LAB_RESULT=null; txt('lab-result',''); }
  function labProfile(i,id) {
    const v=LAB_VARIANTS[i], p=LAB_META.profiles.find(x=>String(x.id)===id);
    v.profile=id;
    if (p&&'backup_admin' in p.values) v.flags=v.flags.filter(f=>f!=='backup_admin').concat(p.values.backup_admin?['backup_admin']:[]);
    _labRedraw();
  }
  function labFlag(i,key,on) { const v=LAB_VARIANTS[i]; v.flags=v.flags.filter(f=>f!==key).concat(on?[key]:[]); _labStale(); }
  function labAdd() { LAB_VARIANTS.push({name:'АБВГ'.split('').find(n=>!LAB_VARIANTS.some(v=>v.name===n)),profile:'',flags:['public']}); _labRedraw(); }
  function labDrop(i) { LAB_VARIANTS.splice(i,1); _labRedraw(); }
  function labRun() {
    const known=_labFields().map(f=>f.key);
    const variants=LAB_VARIANTS.map(v=>{
      const values={...LAB_META.profiles.find(p=>String(p.id)===v.profile)?.values};
      LAB_FLAGS.forEach(f=>{ values[f]=v.flags.includes(f); });
      return {name:v.name,values:Object.fromEntries(Object.entries(values).filter(([k])=>known.includes(k)))};
    });
    const asked=JSON.stringify([LAB_KIND,LAB_VARIANTS]);
    return send('s-lab','/api/miniapp/lifecycle/lab/simulate',{kind:LAB_KIND,variants},'',d=>{
      if (LAB_TAB!=='compare'||asked!==JSON.stringify([LAB_KIND,LAB_VARIANTS])) return;
      LAB_RESULT=d;
      txt('lab-result',_labResultHtml(d));
      document.getElementById('lab-result').scrollIntoView({block:'start'});
    });
  }

  return {labShow, labShowDraft, labPickTab, labRender, labDraft, labDirty, labTake, labSave, labApprove, labWithdraw, labPickKind, labProfile, labFlag, labAdd, labDrop, labRun, labLose, labUse};
}
