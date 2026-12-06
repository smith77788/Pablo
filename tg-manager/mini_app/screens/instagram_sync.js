// История Direct: только чтение через Meta, запуск прохода — явное действие.
'use strict';

function igSyncState() {
  return igSyncState.value||(igSyncState.value={version:0,accounts:new Map()});
}

async function openInstagramSync(accountId) {
  const state=igSyncState();
  const id=Number(accountId||state.accountId);
  if (!Number.isSafeInteger(id)||id<=0) return;
  state.accountId=id;
  const version=++state.version;
  const entry=state.accounts.get(id)||{flight:null};
  state.accounts.set(id,entry);
  const body=igCreateScreen('s-instagram-sync','История переписки','openInstagramSync');
  const screen=igEl('s-instagram-sync');
  push('s-instagram-sync');
  const current=()=>state.version===version&&screen.classList.contains('show');
  const paragraph=text=>'<p class="ig-muted">'+UI.esc(text)+'</p>';
  const button=(label,key)=>'<button type="button" class="ui-btn" data-sync-action="'+key+'">'+UI.esc(label)+'</button>';
  const account=igGetState().accounts.find(item=>Number(item.id)===id);
  const intro=()=>UI.block(account?igAt(account.username):'Аккаунт Instagram',paragraph('Импорт доступной прежней переписки через официальный доступ Meta. Сообщения не отправляются. За проход — до 5 бесед, до 20 сообщений в каждой; доступность истории ограничена Meta.'));
  const wire=()=>{
    body.querySelectorAll('[data-sync-action]').forEach(node=>{
      node.onclick=()=>{
        if (!current()) return;
        if(node.dataset.syncAction==='refresh') return load(false);
        if(node.dataset.syncAction==='start') return load(true);
        if(node.dataset.syncAction==='operation'&&entry.data?.op_id) openOpDetail(Number(entry.data.op_id));
      };
    });
  };
  const render=(data,error)=>{
    const active=!!data?.active;
    const labels={queued:'В очереди',pending:'В очереди',running:'Импорт выполняется',paused:'Импорт на паузе',pause_requested:'Запрошена пауза',waiting:'Ожидание продолжения',retry:'Ожидание повтора',done:'Проход завершён',completed:'Проход завершён',partial:'Проход завершён частично',failed:'Проход завершился с ошибкой',cancelled:'Импорт остановлен',canceled:'Импорт остановлен'};
    let content=data?UI.alert({title:labels[data.status]||'Импорт ещё не запускался',detail:active?'Статус и счётчики обновляются кнопкой «Обновить статус».':data.finished_cycle?'Доступный сейчас цикл истории обработан. Новую проверку можно запустить вручную.':data.has_more?'Осталась доступная история. Для следующей части запустите ещё один проход.':'Полнота истории зависит от доступа Meta.'}):UI.empty('Статус пока не загружен. Повторите обновление.');
    if(data?.op_id) {
      const counts=data.counts||{};
      content+=paragraph('Результат текущего прохода: добавлено '+UI.num(counts.imported)+' · уже есть '+UI.num(counts.existing)+' · пропущено '+UI.num(counts.skipped)+' · ошибок '+UI.num(counts.errors));
      content+=button('Открыть операцию','operation')+paragraph(active?'Пауза, остановка и журнал доступны в карточке операции.':'Подробности и журнал доступны в карточке операции.');
    }
    if(data?.notice) content+=paragraph(data.notice);
    if(data?.last_sync_at) content+=paragraph('Последнее обновление: '+igWhen(data.last_sync_at));
    if(error) content+=UI.alert({severity:'high',title:'Не удалось обновить историю',detail:errRu(error)});
    content+=button('Обновить статус','refresh');
    if(!active&&(data||igPending('sync',id))) content+=' '+button(igPending('sync',id)?'Повторить запрос':data?.has_more?'Продолжить импорт':data?.op_id?'Проверить историю снова':'Импортировать доступную историю','start');
    body.innerHTML=intro()+UI.block('Синхронизация',content);
    wire();
  };
  const load=async start=>{
    if (!current()||entry.flight) return;
    body.innerHTML=intro()+UI.block('Синхронизация',UI.skeleton(2)+paragraph(start?'Передаём запрос в очередь…':'Загружаем статус…'));
    const request=start?igPending('sync',id,{}):null;
    const flight=start?igPost('/api/miniapp/instagram/sync',{account_id:id,request_id:request.request_id}):api('/api/miniapp/instagram/sync?account_id='+id);
    entry.flight=flight;
    try {
      const data=await flight;
      if(Number(data.account_id)!==id||(data.status!==null&&typeof data.status!=='string')) throw Error('Сервер вернул неполный статус. Обновите страницу и повторите.');
      if(start) {
        if(!Number.isSafeInteger(Number(data.op_id))||Number(data.op_id)<=0) throw Error('Постановка в очередь не подтверждена. Повторите запрос.');
        igPending('sync',id,null);
      }
      entry.data=data;
      if(current()) render(data);
    } catch(error) { if(current()) render(entry.data,error); }
    finally { if(entry.flight===flight) entry.flight=null; }
  };
  // Шапка обновляет текущий аккаунт через тот же single-flight, без таймеров.
  const refresh=screen.querySelector('.hdr .ui-btn');
  if(refresh) { refresh.removeAttribute('onclick'); refresh.onclick=()=>load(false); }
  if(account&&(account.kind!=='professional'||account.status!=='active')) {
    body.innerHTML=intro()+UI.block('Импорт недоступен',UI.empty(account.kind==='personal'?'Для личного аккаунта Meta не предоставляет чтение переписки. Доступны CRM и ручное общение в Instagram.':'Переподключите профессиональный аккаунт, чтобы восстановить доступ Meta.'));
    if(refresh) refresh.onclick=null;
    return;
  }
  if(entry.flight) {
    body.innerHTML=intro()+UI.block('Синхронизация',UI.skeleton(2)+paragraph('Ожидаем ответ предыдущего запроса…'));
    try { await entry.flight; } catch(_) {}
    if(current()) render(entry.data,entry.data?null:Error('Обновите статус, чтобы проверить результат запроса.'));
    return;
  }
  await load(false);
}
