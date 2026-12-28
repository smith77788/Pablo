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
  const v=ai.view, r=document.querySelector('#lab-ai');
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
    const f=document.querySelector('#lab-text');
    if(!v.text||!f||f.disabled) return;
    const p=f.selectionStart;
    if(f.value.length+v.text.length>f.maxLength) return toast('Лимит текста');
    f.setRangeText(v.text,p,p,'end');
    f.dispatchEvent(new Event('input',{bubbles:true}));
    return Z();
  }
  if(A!=='request') return;
  if(ai.pending===s) return toast('Запрос…');
  const theme=G('theme').value, t=document.querySelector('#lab-ref');
  if(t&&!t.value) return toast('Нужен ресурс');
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
