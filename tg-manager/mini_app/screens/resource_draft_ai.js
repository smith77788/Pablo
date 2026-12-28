// Explicit manual suggestion only. Nothing here is a saved or approved draft.
'use strict';
function labDo(name, ...args) {
  const kit=LAB_KIT||(LAB_KIT=_labBuild());
  if(name!=='ai') return kit[name](...args);
  const action=args[0], LAB_AI=kit.ai||(kit.ai={});
  if(!action) {
    LAB_AI.view={scope:_editorAuth(),rev:STACK_REV,turn:0,suggestion:null};
    return `<details class="ui-block" id="lab-ai"><summary>ИИ: короткий черновик</summary><label class="rl-edit">Тип текста<select id="lab-ai-theme" class="inp" onchange="labDo('ai','reset')"><option value="general">Нейтральное</option><option value="learning">Обучение</option><option value="nature">Природа</option><option value="creativity">Творчество</option></select></label><div class="field-note">2–5 слов по запросу. Текст и данные ресурса не отправляются.</div><button type="button" class="btn" id="lab-ai-request" onclick="labDo('ai','request')">Запросить черновик</button><div id="lab-ai-result" role="status" class="field-note"></div><button type="button" class="btn" id="lab-ai-insert" disabled onclick="labDo('ai','insert')">Вставить в текст</button></details>`;
  }
  const v=LAB_AI.view, root=document.getElementById('lab-ai');
  const visible=()=>v&&v===LAB_AI.view&&root?.isConnected&&STACK.at(-1)==='s-lab-draft'&&v.rev===STACK_REV;
  if(!visible()) return;
  const current=()=>visible()&&v.scope===_editorAuth()&&v.scope.token&&v.scope.proof===_deviceProof;
  const request=root.querySelector('#lab-ai-request'), result=root.querySelector('#lab-ai-result'), insert=root.querySelector('#lab-ai-insert');
  const retire=()=>{v.suggestion=null;request.disabled=insert.disabled=true;result.textContent='Сеанс изменился. Откройте редактор заново.';};
  if(!current()) return retire();
  const reset=()=>{v.turn++;v.suggestion=null;result.textContent='';insert.disabled=true;};
  if(action==='reset') return reset();
  if(action==='insert') {
    const field=document.getElementById('lab-text');
    if(!v.suggestion||!field||field.disabled) return;
    const offset=field.selectionStart;
    if(field.value.length+v.suggestion.length>field.maxLength) return toast('Слишком длинный текст');
    field.setRangeText(v.suggestion,offset,offset,'end');
    field.dispatchEvent(new Event('input',{bubbles:true}));
    return reset();
  }
  if(action!=='request') return;
  if(LAB_AI.pending===v.scope) return toast('Запрос ещё выполняется');
  const theme=root.querySelector('#lab-ai-theme').value, ref=document.getElementById('lab-ref');
  if(ref&&!ref.value) return toast('Выберите ресурс');
  if(!['general','learning','nature','creativity'].includes(theme)) return;
  reset();
  const turn=v.turn, live=()=>current()&&v.turn===turn;
  request.disabled=true; LAB_AI.pending=v.scope; result.textContent='Запрос…';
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
        result.textContent=response.status===429?'Лимит ручных запросов исчерпан. Текст не изменён.':'Черновик недоступен. Текст не изменён.';
        return;
      }
      const d=await response.json();
      if(!live()) return;
      const text=d?.suggestion;
      if(d?.ok!==true||typeof text!=='string'||text.length>80||!/^[А-Яа-яЁё]{1,20}( [А-Яа-яЁё]{1,20}){1,4}$/u.test(text))
        throw Error();
      v.suggestion=text;result.textContent=text;insert.disabled=false;
    } catch(_) { if(live()) result.textContent='Черновик недоступен. Текст не изменён.'; }
    finally {
      if(LAB_AI.pending===v.scope) LAB_AI.pending=null;
      if(current()) request.disabled=false; else if(visible()) retire();
    }
  })();
}
