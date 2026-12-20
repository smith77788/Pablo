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
    const restore=buttons.includes(focused)&&[document.body,focused].includes(document.activeElement);
    render(status);
    if (restore) (el.querySelector('button')||label).focus();
  } catch (_) {
    if (editorActive()) {
      unlock=false;
      label.textContent=_farmJobState(before)+' · изменение не подтверждено';
      const retry=document.createElement('button');
      retry.className='btn btn-s'; retry.type='button'; retry.textContent='Проверить статус';
      el.querySelector('.row-right').append(retry);
      retry.onclick=async()=>{
        if (!editorActive()||!retry.isConnected||retry.disabled) return;
        retry.disabled=true;
        try {
          const d=await api('/api/miniapp/farm/jobs',{editorScope,editorActive,noAuthReplay:true});
          if (!editorActive()) return;
          const s=d.items?.find(x=>x.id===id)?.status;
          if (!['active','paused','cancelled','done'].includes(s)) throw Error();
          delete el.dataset.busy;
          render(s);
          (el.querySelector('button')||label).focus();
        } catch (_) { if (editorActive()) toast('Статус не получен. При истёкшем входе откройте Mini App заново.'); }
        finally { retry.disabled=false; }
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
