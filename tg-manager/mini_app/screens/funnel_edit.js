// Правка воронки, которой не было в мини-аппе, а в боте была (эпик S3):
// порядок шагов и удаление воронки целиком. Экран — s-funneldetail
// (app_operations.js), общие помощники funnelDetailAction и lockFunnelEditor
// там же.
// Порядок шагов, как «⬆️/⬇️» в боте: шаг меняется местами с соседом — текст
// и задержка, номера остаются (кто стоит на шаге N, получит новый шаг N).
async function moveFunnelStep(stepId, dir) {
  const ctx=funnelDetailAction();
  if(!ctx||ctx.view.busy)return;
  const {view,id,scope,active}=ctx, key='funnel-step:'+id;
  if(scope.pending.has(key)||!CUR_FUNNEL_STEPS.some(s=>s.id===stepId))return;
  if(document.getElementById('fsText').value.trim()||FS_EDIT_ID!==null){toast('Сначала сохраните или очистите черновик');return;}
  const title=document.getElementById('fd-name').textContent, unlock=lockFunnelEditor(view);
  try {
    const request=_apiRaw('/api/miniapp/funnel/step/'+stepId+'/move',
      {method:'POST',body:JSON.stringify({dir}),editorScope:scope,editorActive:active});
    scope.pending.set(key,request);
    let r;
    try{r=await request;}finally{scope.pending.delete(key);}
    if(!active())return;
    if(r?.ok!==true)throw Error('Изменение не подтверждено. Проверьте список шагов.');
    return openFunnelDetail(id,title);
  } catch(e){if(active())toast('⚠️ '+errRu(e,'Ошибка'));}
  finally{unlock();}
}

// Удаление воронки целиком (в боте: «🗑 Удалить»). Шаги и прохождения уходят
// вместе с ней: кто сейчас идёт по цепочке, следующих сообщений не получит.
async function deleteFunnel() {
  const ctx=funnelDetailAction();
  if(!ctx||ctx.view.busy)return;
  const {view,id,scope,active}=ctx, key='funnel-step:'+id;
  if(scope.pending.has(key))return;
  const unlock=lockFunnelEditor(view);
  try {
    if(!await confirmDelete('Удалить воронку «'+document.getElementById('fd-name').textContent+'»',null,'Шаги и прохождения удалятся: кто сейчас идёт по ней, следующих сообщений не получит.'))return;
    if(!active()||scope.pending.has(key))return;
    const request=_apiRaw('/api/miniapp/funnel/'+id,{method:'DELETE',editorScope:scope,editorActive:active});
    scope.pending.set(key,request);
    let r;
    try{r=await request;}finally{scope.pending.delete(key);}
    if(r?.ok!==true)throw Error('Удаление не подтверждено. Откройте список воронок заново.');
    toast('✅ Воронка удалена');
    if(!active())return;
    back();
    document.querySelectorAll('#bfList .li').forEach(li=>{
      if((li.getAttribute('onclick')||'').startsWith('openFunnelDetail('+id+','))li.remove();
    });
  } catch(e){if(active())toast('⚠️ '+errRu(e,'Ошибка'));}
  finally{unlock();}
}

// Переключатель воронки в списке воронок бота (перенесён из app_operations.js
// без изменений: там кончился потолок модуля).
function paintBotFunnelSwitch(el,on) {
  if(!el)return;
  const known=typeof on==='boolean';
  el.className=known?'toggle '+(on?'on':'off'):'btn btn-s';
  el.textContent=known?'':'Проверить статус';
  el.setAttribute('aria-label',known?'Статус воронки':'Проверить статус');
  if(known){el.setAttribute('role','switch');el.setAttribute('aria-checked',String(on));}
  else{el.removeAttribute('role');el.removeAttribute('aria-checked');}
}
