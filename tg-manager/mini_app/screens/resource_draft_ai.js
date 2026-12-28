// Explicit manual suggestion only. Nothing here is a saved or approved draft.
'use strict';
function labDo(name, ...args) {
  const kit=LAB_KIT||(LAB_KIT=_labBuild());
  if(name!=='ai') return kit[name](...args);
  const action=args[0], ai=kit.ai||(kit.ai={});
  if(!action) {
    ai.view={scope:_editorAuth(),rev:STACK_REV,turn:0,text:null};
    return `<details class="ui-block" id="lab-ai"><summary>ИИ: короткий черновик</summary><label class="rl-edit">Тема<select id="lab-ai-theme" class="inp" onchange="labDo('ai','reset')"><option value="general">Нейтральное</option><option value="learning">Обучение</option><option value="nature">Природа</option><option value="creativity">Творчество</option></select></label><div class="field-note">2–5 слов. Текст и данные не передаются.</div><button type="button" class="btn" id="lab-ai-request" onclick="labDo('ai','request')">Запросить черновик</button><div id="lab-ai-result" role="status" class="field-note"></div><button type="button" class="btn" id="lab-ai-insert" disabled onclick="labDo('ai','insert')">Вставить в текст</button></details>`;
  }
  const v=ai.view, root=document.getElementById('lab-ai');
  const visible=()=>v&&v===ai.view&&root?.isConnected&&STACK.at(-1)==='s-lab-draft'&&v.rev===STACK_REV;
  if(!visible()) return;
  const current=()=>visible()&&v.scope===_editorAuth()&&v.scope.token&&v.scope.proof===_deviceProof;
  const get=id=>root.querySelector('#lab-ai-'+id), btn=get('request'), result=get('result'), insert=get('insert');
  const reset=()=>{v.turn++;v.text=null;result.textContent='';insert.disabled=true;};
  const retire=()=>{reset();btn.disabled=true;result.textContent='Сеанс изменился. Откройте снова.';};
  if(!current()) return retire();
  if(action==='reset') return reset();
  if(action==='insert') {
    const field=document.getElementById('lab-text');
    if(!v.text||!field||field.disabled) return;
    const offset=field.selectionStart;
    if(field.value.length+v.text.length>field.maxLength) return toast('Лимит текста');
    field.setRangeText(v.text,offset,offset,'end');
    field.dispatchEvent(new Event('input',{bubbles:true}));
    return reset();
  }
  if(action!=='request') return;
  if(ai.pending===v.scope) return toast('Запрос…');
  const theme=get('theme').value, ref=document.getElementById('lab-ref');
  if(ref&&!ref.value) return toast('Выберите ресурс');
  if(!['general','learning','nature','creativity'].includes(theme)) return;
  reset();
  const turn=v.turn, live=()=>current()&&v.turn===turn;
  btn.disabled=true; ai.pending=v.scope; result.textContent='Запрос…';
  return (async()=>{
    try {
      const request_id=Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
      if(!live()) return;
      const response=await fetchT('/api/miniapp/lifecycle/drafts/suggest',{
        method:'POST',credentials:'same-origin',cache:'no-store',redirect:'error',
        headers:{'Authorization':'Bearer '+v.scope.token,'Content-Type':'application/json'},
        body:JSON.stringify({theme,request_id})
      });
      if(!live()) return;
      if(!response.ok) {
        result.textContent=response.status===429?'Лимит ручных запросов исчерпан.':'Черновик недоступен.';
        return;
      }
      const d=await response.json();
      if(!live()) return;
      const text=d?.suggestion;
      if(d?.ok!==true||typeof text!=='string'||text.length>80||!/^[А-Яа-яЁё]{1,20}( [А-Яа-яЁё]{1,20}){1,4}$/u.test(text))
        throw Error();
      v.text=text;result.textContent=text;insert.disabled=false;
    } catch(_) { if(live()) result.textContent='Черновик недоступен.'; }
    finally {
      if(ai.pending===v.scope) ai.pending=null;
      if(current()) btn.disabled=false; else if(visible()) retire();
    }
  })();
}
