'use strict';

function _farmJobState(s) {return ({active:'Идёт',paused:'На паузе',done:'Выполнено',cancelled:'Отменено'})[s]||s;}
function _farmJobControls(id,s) {
  if (!Number.isSafeInteger(id)||id<1||!['active','paused'].includes(s)) return '';
  const button=(state,ico,label)=>'<button type="button" class="btn btn-s" aria-label="'+label+
    '" onclick="farmJobStatus('+id+',\''+state+'\')">'+ico+'</button>';
  return (s==='active'?button('paused','⏸','Поставить на паузу'):button('active','▶️','Продолжить'))+
    button('cancelled','✖️','Отменить задание');
}
async function farmJobStatus(id, status) {
  if (!Number.isSafeInteger(id)||id<1||!['paused','active','cancelled'].includes(status)) return;
  const el=document.getElementById('farm-j-'+id),editorScope=FARM_SCOPE;
  const active=_farmView(FARM_READ,editorScope), before=el?.dataset.status;
  const editorActive=()=>el?.isConnected && FARM_TAB==='create' && active() && el.dataset.status===before;
  if (!editorScope||!editorActive()||el.dataset.busy||!_farmJobControls(id,before)||status===before) return;
  el.dataset.busy='1';
  const buttons=[...el.querySelectorAll('button')], focused=document.activeElement;
  const label=el.querySelector('.row-val span');
  const ownsFocus=origin=>[origin,document.body].includes(document.activeElement);
  const focusResult=()=>(el.querySelector('button')||label).focus();
  buttons.forEach(b=>b.disabled=true);
  const render=s=>{
    el.dataset.status=s;
    label.textContent=_farmJobState(s);
    el.querySelector('.row-right').innerHTML=_farmJobControls(id,s);
  };
  let unlock=true;
  try {
    if (status==='cancelled'&&!await askConfirm('Отменить задание? Уже созданные ресурсы останутся на ферме.')) return;
    if (!editorActive()) return;
    const r=await api('/api/miniapp/farm/jobs/'+id+'/status',{
      method:'POST',body:JSON.stringify({status}),editorScope,editorActive,noAuthReplay:true,
    });
    if (!editorActive()) return;
    if (r?.ok!==true) throw Error();
    const restore=buttons.includes(focused)&&ownsFocus(focused);
    render(status);
    if (restore) focusResult();
  } catch (_) {
    if (editorActive()) {
      unlock=false;
      label.textContent=_farmJobState(before)+' · изменение не подтверждено';
      const retry=document.createElement('button');
      retry.className='btn btn-s'; retry.type='button'; retry.textContent='Проверить статус';
      el.querySelector('.row-right').append(retry);
      if (buttons.includes(focused)&&ownsFocus(focused)) retry.focus();
      retry.onclick=async()=>{
        if (!editorActive()||!retry.isConnected||retry.disabled) return;
        const focusedRetry=document.activeElement===retry;
        retry.disabled=true;
        try {
          const d=await api('/api/miniapp/farm/jobs',{editorScope,editorActive,noAuthReplay:true});
          if (!editorActive()) return;
          const s=d.items?.find(x=>x.id===id)?.status;
          if (!['active','paused','cancelled','done'].includes(s)) throw Error();
          const restore=focusedRetry&&ownsFocus(retry);
          delete el.dataset.busy;
          render(s);
          if (restore) focusResult();
        } catch (_) { if (editorActive()) toast('Статус не получен. При истёкшем входе откройте Mini App заново.'); }
        finally {
          retry.disabled=false;
          if (focusedRetry&&editorActive()&&retry.isConnected&&ownsFocus(retry)) retry.focus();
        }
      };
    }
  } finally {
    if (unlock) {
      delete el.dataset.busy;
      buttons.forEach(b=>b.disabled=false);
      if (editorActive()&&buttons.includes(focused)&&document.activeElement===document.body) focused.focus();
    }
  }
}

function _farmReceiptId(id) {
  return Number.isSafeInteger(id)?id>0:_farmValidId(id);
}
async function farmConfirmJob() {
  const r=FARM_JOB_REVIEW;
  if(!r?.confirmation||r.sending||!r.current()) return;
  if(r.frozen!==JSON.stringify(_farmJobForm())) {
    farmCloseJobReview(); toast('План изменился. Проверьте снова.'); return;
  }
  r.sending=true;
  const unknown=msg=>{
    // Keep the consumed local review locked until the operator opens the list.
    r.el.innerHTML='<p role="status" tabindex="-1">'+UI.esc(msg)+'</p>'+
      '<button class="btn btn-s" type="button" id="farm-receipt-check">Проверить это задание</button>'+
      UI.button('Проверить список заданий','farmRender');
    const check=r.el.querySelector('button'), status=r.el.firstElementChild;
    check.onclick=async()=>{
      if(!r.current()||!check.isConnected||check.disabled||!r.confirmation) return;
      const focus=document.activeElement===check;
      check.disabled=true;
      try {
        const res=await api('/api/miniapp/farm/jobs/receipt',{
          method:'POST',body:JSON.stringify({confirmation:r.confirmation}),
          editorScope:r.scope,editorActive:r.current,noAuthReplay:true,
        });
        if(!r.current()) return;
        if(res?.ok===true&&res.state==='saved'&&_farmValidId(res.job_id)) {
          status.textContent='Задание #'+res.job_id+' сохранено. Запуск не подтверждён.';
          r.confirmation=null;
          check.remove();
          if(focus&&document.activeElement===document.body) status.focus();
        } else status.textContent='Сохранение не подтверждено. Не запускайте задание повторно без проверки.';
      } catch (_) {
        if(r.current()) status.textContent='Не удалось проверить это задание. Не запускайте его повторно без проверки.';
      } finally {
        check.disabled=false;
        if(focus&&r.current()&&check.isConnected&&document.activeElement===document.body) check.focus();
      }
    };
    if(document.activeElement===document.body) check.focus();
    toast('⚠️ '+msg);
  };
  try {
    const result=await api('/api/miniapp/farm/jobs',{
      method:'POST',body:JSON.stringify({plan:r.plan,confirmation:r.confirmation}),
      editorScope:r.scope,editorActive:r.current,noAuthReplay:true,
    });
    if(!r.current()) return;
    if(result?.ok!==true||!_farmReceiptId(result.job?.id)) {
      unknown('Сохранение не подтверждено. Проверьте список заданий перед повторным запуском.'); return;
    }
    farmCloseJobReview();
    toast(result.already_confirmed===true?'Задание уже сохранено.':
      _farmReceiptId(result.op_id)?'Задание сохранено. Операция поставлена в очередь.':
      'Задание сохранено. Очередь не подтверждена.');
    farmRender();
  } catch(e) {
    if(!r.current()) return;
    if(e.status===409||e.cancelled===true) {
      r.sending=false; farmCloseJobReview(); toast(errRu(e,'План не принят. Проверьте его снова.')); return;
    }
    unknown(e.status===401?'Вход истёк. Откройте Mini App заново и проверьте список заданий перед повтором.':
      'Сохранение не подтверждено. Проверьте список заданий перед повторным запуском.');
  }
}
