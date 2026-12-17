// CRM Instagram: серверные фильтры и страницы, последующий контакт, CSV.
'use strict';

function igGetCrmState() {
  return igCrmState || (igCrmState = {version:0,offset:0,filters:{},selected:new Set(),rows:[],csvPreview:null,csvVersion:0,activity:0,segments:[],segmentId:null,segmentVersion:0});
}


let igCrmState;

function igLocalDate(value) {
  const date=value&&new Date(value);
  return date&&Number.isFinite(date.getTime())?new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16):'';
}
function igDateInput(value) {
  if (!value) return null;
  const date=new Date(value);
  if (!Number.isFinite(date.getTime())) throw new Error('Проверьте дату и время.');
  return date.toISOString();
}
function igCrmContactFields(thread) {
  return '<label for="igContactPeerName">Имя контакта</label><input class="inp" id="igContactPeerName" maxlength="200" value="'+UI.esc(thread.peer_name||'')+'">'+
    '<label for="igContactPriority">Приоритет</label><select id="igContactPriority" class="inp">'+igOptions(igLabels('priorities'),thread.priority||'normal')+'</select>'+
    '<label for="igContactFollowup">Следующий контакт · время устройства</label><input class="inp" type="datetime-local" id="igContactFollowup" value="'+UI.esc(igLocalDate(thread.followup_at))+'"><p class="ig-muted">Пустая дата снимает напоминание. Просроченные контакты доступны отдельным фильтром CRM.</p>';
}
function igCrmContactPayload() {
  return {peer_name:igValue('igContactPeerName'),priority:igValue('igContactPriority')||'normal',followup_at:igDateInput(igValue('igContactFollowup'))};
}
function igCrmQuery() {
  const params=new URLSearchParams();
  Object.entries(igGetCrmState().filters).forEach(([key,value])=>{if(value!=='')params.set(key,value);});
  return params;
}
function igCrmSetFilterFields(){
  const names={account_id:'igCrmAccount',stage:'igCrmStage',tag:'igCrmTag',priority:'igCrmPriority',search:'igCrmSearch',unread:'igCrmUnread',overdue:'igCrmOverdue',opted_out:'igCrmOptout'};
  Object.entries(names).forEach(([key,id])=>{if(igEl(id))igEl(id).value=String(igGetCrmState().filters[key]??'');});
}
async function igCrmLoadSegments(){
  const version=++igGetCrmState().segmentVersion;
  try{
    const data=await api('/api/miniapp/instagram/crm/segments');
    if(version!==igGetCrmState().segmentVersion||!igEl('igCrmSegments'))return;
    igGetCrmState().segments=data.segments||[];
    igEl('igCrmSegments').innerHTML='<div class="ig-form"><label for="igCrmSegmentSelect">Сохранённый набор фильтров</label><select class="inp" id="igCrmSegmentSelect">'+igOptions({'':'Выберите сегмент',...Object.fromEntries(igGetCrmState().segments.map(segment=>[segment.id,segment.name+' · '+Number(segment.count||0)+(segment.available===false?' · Недоступен':'')]))},igGetCrmState().segmentId||'')+'</select><div>'+UI.button('Показать контакты','igCrmChooseSegment')+' '+UI.button('Удалить сегмент','igCrmDeleteSegment')+'</div><label for="igCrmSegmentName">Название для применённых фильтров</label><input class="inp" id="igCrmSegmentName" maxlength="80" placeholder="Например: Нужен ответ"><div>'+UI.button('Сохранить новый сегмент','igCrmSaveSegment',0)+' '+UI.button('Обновить выбранный сегмент','igCrmSaveSegment',1)+'</div><p class="ig-muted">Сегмент сохраняет фильтры и пересчитывается при открытии. Контакты выбираются вручную; сохранение сегмента ничего не отправляет.</p><div id="igCrmSegmentStatus" role="status"></div></div>';
  }catch(error){if(version===igGetCrmState().segmentVersion)igError('igCrmSegments',error);}
}
async function igCrmChooseSegment(){
  const id=Number(igValue('igCrmSegmentSelect'));
  if(!id){igEl('igCrmSegmentStatus').textContent='Выберите сохранённый сегмент.';return;}
  const segment=igGetCrmState().segments.find(row=>row.id===id);
  if(!segment||segment.available===false){igEl('igCrmSegmentStatus').textContent=segment&&segment.notice||'Сегмент недоступен. Обновите список или выберите другой.';return;}
  igGetCrmState().segmentId=id;
  igGetCrmState().selected.clear();igCrmUpdateSelected();
  igEl('igCrmSegmentName').value=segment.name;
  igEl('igCrmSegmentStatus').textContent=segment.notice||'Список обновлён по фильтрам сегмента. Выберите нужные контакты вручную.';
  await igCrmLoadPage(0);
}
async function igCrmSaveSegment(overwrite){
  if(igGetState().busy.has('segment'))return;
  const body={name:igValue('igCrmSegmentName'),filters:{...igGetCrmState().filters}};
  if(!body.name){igEl('igCrmSegmentStatus').textContent='Введите название сегмента.';return;}
  if(overwrite){
    const id=Number(igValue('igCrmSegmentSelect'));
    if(!id){igEl('igCrmSegmentStatus').textContent='Выберите сегмент для обновления.';return;}
    body.segment_id=id;
  }
  igGetState().busy.add('segment');
  try{
    const data=await igPost('/api/miniapp/instagram/crm/segments',body);
    igGetCrmState().segmentId=data.segment.id;
    await igCrmLoadSegments();
    igEl('igCrmSegmentStatus').textContent='Фильтры сохранены. Сообщения не отправлялись.';
  }catch(error){igError('igCrmSegmentStatus',error);}finally{igGetState().busy.delete('segment');}
}
// Удаление сегмента было привязано к кнопке напрямую и спрашивало НИЧЕГО:
// одно касание — и сохранённый набор фильтров исчезал. Восстановить его
// можно только собрав фильтры заново, то есть действие необратимо.
async function igCrmDeleteSegment(){
  const id=Number(igValue('igCrmSegmentSelect'));
  if(!id){igEl('igCrmSegmentStatus').textContent='Выберите сегмент для удаления.';return;}
  const chosen=(igGetCrmState().segments||[]).find(segment=>Number(segment.id)===id);
  if(!await askConfirm('Удалить сегмент'+(chosen&&chosen.name?' «'+chosen.name+'»':'')+
    '?\n\nНабор фильтров исчезнет — собрать его заново придётся вручную. Карточки контактов сохранятся.'))return;
  if(igGetState().busy.has('segment'))return;
  igGetState().busy.add('segment');
  try{
    await igPost('/api/miniapp/instagram/crm/segments/delete',{segment_id:id});
    if(igGetCrmState().segmentId===id)igGetCrmState().segmentId=null;
    await igCrmLoadSegments();
    igEl('igCrmSegmentStatus').textContent='Сегмент удалён. Карточки контактов сохранены.';
  }catch(error){igError('igCrmSegmentStatus',error);}finally{igGetState().busy.delete('segment');}
}
async function openInstagramCrm() {
  igCreateScreen('s-instagram-crm','Instagram · CRM','openInstagramCrm');
  push('s-instagram-crm');
  const body=igEl('s-instagram-crm-body');
  const accounts={'':'Все аккаунты'};
  igGetState().accounts.forEach(a=>{accounts[a.id]=igAt(a.username);});
  const f=igGetCrmState().filters;
  body.innerHTML=UI.block('Сохранённые сегменты','<div id="igCrmSegments">'+UI.skeleton(1)+'</div>')+UI.block('Фильтры','<details id="igCrmFilterDetails"><summary>Настроить фильтры контактов</summary><form class="ig-form" onsubmit="igCrmApplyFilters(event)">'+
    '<label for="igCrmAccount">Аккаунт</label><select class="inp" id="igCrmAccount">'+igOptions(accounts,f.account_id||'')+'</select>'+
    '<label for="igCrmStage">Этап</label><select class="inp" id="igCrmStage">'+igOptions({'':'Все этапы',...igLabels('stages')},f.stage||'')+'</select>'+
    '<label for="igCrmTag">Тег</label><input class="inp" id="igCrmTag" maxlength="50" value="'+UI.esc(f.tag||'')+'">'+
    '<label for="igCrmPriority">Приоритет</label><select class="inp" id="igCrmPriority">'+igOptions({'':'Любой',...igLabels('priorities')},f.priority||'')+'</select>'+
    '<label for="igCrmSearch">Поиск по имени, нику и заметке</label><input class="inp" id="igCrmSearch" maxlength="200" value="'+UI.esc(f.search||'')+'">'+
    '<label for="igCrmUnread">Сообщения</label><select class="inp" id="igCrmUnread">'+igOptions({'':'Все','true':'Есть непрочитанные','false':'Без непрочитанных'},f.unread??'')+'</select>'+
    '<label for="igCrmOverdue">Следующий контакт</label><select class="inp" id="igCrmOverdue">'+igOptions({'':'Все','true':'Просрочен','false':'Не просрочен'},f.overdue??'')+'</select>'+
    '<label for="igCrmOptout">Исключение из сообщений</label><select class="inp" id="igCrmOptout">'+igOptions({'':'Все','true':'Исключён','false':'Не исключён'},f.opted_out??'')+'</select><button class="ui-btn" type="submit">Применить фильтры</button></form></details>')+
    UI.block('Контакты','<div id="igCrmResults"></div>')+
    UI.block('Выбранные контакты','<p id="igCrmSelected" class="ig-muted"></p><form class="ig-form" onsubmit="igCrmBulk(event)"><label for="igCrmBulkAction">Действие</label><select class="inp" id="igCrmBulkAction" onchange="igCrmBulkFields()">'+igOptions({stage:'Изменить этап',add_tag:'Добавить тег',remove_tag:'Снять тег',optout:'Изменить исключение из сообщений'},'stage')+'</select><div id="igCrmBulkFields"></div><button class="ui-btn" type="submit">Применить к выбранным</button><div id="igCrmBulkStatus" role="status"></div></form>'+UI.button('Подготовить сообщение выбранным','igCrmToCampaign'))+
    UI.block('Выгрузка CSV','<p class="ig-muted">Выгрузка выбранных контактов или всего списка по текущим фильтрам. Доступно до 5000 строк за раз; при большем списке уточните фильтры.</p>'+UI.button('Скачать выбранных','igCrmExport','selected')+' '+UI.button('Скачать по фильтрам','igCrmExport','filtered')+'<div id="igCrmExportStatus" role="status"></div>')+
    UI.block('Импорт CSV','<p class="ig-muted">До 500 строк и 1 МБ. Обязательный столбец: username. Дополнительные: name,tags,note,stage,account,opted_out,followup_at,priority. Теги разделяйте точкой с запятой. Собственную выгрузку можно загрузить обратно в тот же аккаунт. Импорт добавляет новые карточки; существующие не изменяет и сообщения не отправляет.</p><div class="ig-form"><label for="igCrmImportAccount">Аккаунт для импорта</label><select class="inp" id="igCrmImportAccount" onchange="igCrmInvalidateImport()">'+igOptions(Object.fromEntries(igGetState().accounts.filter(a=>a.status==='active').map(a=>[a.id,igAt(a.username)])),f.account_id||'')+'</select><label for="igCrmImportFile">Файл CSV</label><input type="file" id="igCrmImportFile" accept=".csv,text/csv" style="min-height:32px" onchange="igCrmReadFile(event)"><label for="igCrmCsv">Содержимое CSV</label><textarea class="inp" id="igCrmCsv" rows="5" oninput="igCrmInvalidateImport()" placeholder="username,name,tags,note,stage"></textarea><button class="ui-btn" onclick="igCrmPreviewImport()">Проверить импорт</button><div id="igCrmImportStatus" role="status"></div></div>');
  igCrmBulkFields();
  igCrmUpdateSelected();
  await igCrmLoadPage(igGetCrmState().offset);
  igCrmLoadSegments();
}
function igCrmApplyFilters(event) {
  event.preventDefault();
  igGetCrmState().segmentId=null;
  igGetCrmState().filters={account_id:igValue('igCrmAccount'),stage:igValue('igCrmStage'),tag:igValue('igCrmTag'),priority:igValue('igCrmPriority'),search:igValue('igCrmSearch'),unread:igValue('igCrmUnread'),overdue:igValue('igCrmOverdue'),opted_out:igValue('igCrmOptout')};
  igGetCrmState().selected.clear();igCrmUpdateSelected();
  igEl('igCrmFilterDetails').open=false;
  igCrmLoadPage(0);
}
async function igCrmLoadPage(offset=0) {
  const version=++igGetCrmState().version;
  igGetCrmState().offset=Number(offset);
  const params=igGetCrmState().segmentId?new URLSearchParams({segment_id:igGetCrmState().segmentId}):igCrmQuery();params.set('offset',offset);params.set('limit',50);
  igEl('igCrmResults').innerHTML=UI.skeleton(2);
  try {
    const data=igGetCrmState().segmentId?await api('/api/miniapp/instagram/crm/segments/contacts?'+params):await api('/api/miniapp/instagram/crm/contacts?'+params);
    if (version!==igGetCrmState().version) return;
    if(data.segment){igGetCrmState().filters={...data.segment.filters};igCrmSetFilterFields();}
    igGetCrmState().rows=data.threads||[];
    const stats=data.stats||{};
    const rows=igGetCrmState().rows.map(t=>'<div class="ig-thread-row"><label class="ig-select chk-row"><input type="checkbox" aria-label="Выбрать '+UI.esc(t.peer_name||t.peer_username||'Контакт #'+t.id)+'" onchange="igCrmSelect('+Number(t.id)+',this.checked)"'+(igGetCrmState().selected.has(Number(t.id))?' checked':'')+'></label><button class="ig-thread-open" onclick="igOpenThread('+Number(t.id)+')"><strong>'+UI.esc(t.peer_name||t.peer_username||'Контакт #'+t.id)+'</strong><span>'+UI.esc(igAt(t.account_username)+' · '+(igLabels('stages')[t.stage]||'Новый')+' · '+(igLabels('priorities')[t.priority]||'Обычный'))+'</span><span>'+UI.esc((t.tags||[]).join(' · '))+'</span>'+(t.followup_at?'<span>Следующий контакт: '+UI.esc(igWhen(t.followup_at))+'</span>':'')+'<span>'+UI.esc(t.opted_out?'Исключён из сообщений':t.can_reply?'Можно ответить':t.reply_reason||'Отправка недоступна')+'</span></button></div>').join('');
    igEl('igCrmResults').innerHTML=UI.stats([{label:'По фильтрам',value:data.total},{label:'Непрочитанные',value:stats.unread},{label:'Просроченные',value:stats.due}])+
      (data.segment?'<p class="ig-muted">Сегмент: '+UI.esc(data.segment.name)+(data.segment.notice?' · '+UI.esc(data.segment.notice):'')+'</p>':'')+'<p class="ig-muted">'+(data.total?'Показано '+(Number(offset)+1)+'–'+(Number(offset)+igGetCrmState().rows.length)+' из '+data.total:'По этим фильтрам контактов нет.')+'</p>'+rows+
      (Number(offset)>0?UI.button('Предыдущая страница','igCrmLoadPage',Math.max(0,Number(offset)-50)):'')+
      (data.next_offset!==null&&data.next_offset!==undefined?UI.button('Следующая страница','igCrmLoadPage',Number(data.next_offset)):'');
  } catch(error) { if(version===igGetCrmState().version)igError('igCrmResults',error); }
}
function igCrmSelect(id,checked) {
  if(checked)igGetCrmState().selected.add(id);else igGetCrmState().selected.delete(id);
  igCrmUpdateSelected();
}
function igCrmUpdateSelected() { if(igEl('igCrmSelected'))igEl('igCrmSelected').textContent='Выбрано: '+igGetCrmState().selected.size+' · до 100 за одно изменение'; }
function igCrmBulkFields() {
  const action=igValue('igCrmBulkAction');
  igEl('igCrmBulkFields').innerHTML=action==='stage'?'<label for="igCrmBulkValue">Этап</label><select class="inp" id="igCrmBulkValue">'+igOptions(igLabels('stages'),'lead')+'</select>':action==='optout'?'<label for="igCrmBulkValue">Исключение</label><select class="inp" id="igCrmBulkValue">'+igOptions({'true':'Исключить из сообщений','false':'Снять исключение'},'true')+'</select>':'<label for="igCrmBulkValue">Тег</label><input class="inp" id="igCrmBulkValue" maxlength="50" required>';
}
async function igCrmBulk(event) {
  event.preventDefault();
  if(igGetState().busy.has('crmbulk'))return;
  const ids=Array.from(igGetCrmState().selected);
  if(!ids.length||ids.length>100){igEl('igCrmBulkStatus').textContent='Выберите от 1 до 100 контактов.';return;}
  const action=igValue('igCrmBulkAction');const raw=igValue('igCrmBulkValue');
  const payload={thread_ids:ids,action,value:action==='optout'?raw==='true':raw};
  if(!await askConfirm('Применить изменение к '+ids.length+' выбранным контактам?'))return;
  if(igGetState().busy.has('crmbulk'))return;
  igGetState().busy.add('crmbulk');
  try {
    const data=await igPost('/api/miniapp/instagram/crm/bulk',payload);
    igEl('igCrmBulkStatus').innerHTML=UI.ok('Изменено: '+data.updated+' · Уже в этом состоянии: '+data.unchanged+' · Недоступно: '+data.not_found);
    ids.forEach(id=>igGetCrmState().selected.delete(id));igCrmUpdateSelected();
    await igCrmLoadPage(igGetCrmState().offset);
  }catch(error){igError('igCrmBulkStatus',error);}finally{igGetState().busy.delete('crmbulk');}
}
async function igCrmToCampaign() {
  const ids=Array.from(igGetCrmState().selected);
  if(!ids.length){toast('Выберите контакты CRM.');return;}
  if(ids.length>igGetState().maxRecipients){toast('Предел отправки: '+igGetState().maxRecipients+' получателей. Уменьшите выбор.');return;}
  await openInstagram();
  if(!igEl('igCampaignText')){toast('Не удалось открыть подготовку сообщения. Повторите позже.');return;}
  igGetState().selected=new Set(ids);igInvalidatePreview();
  igEl('igCampaignText').scrollIntoView({behavior:'smooth',block:'center'});
}
async function igCrmExport(mode) {
  if(igGetState().busy.has('crmexport'))return;
  const params=igCrmQuery();
  if(mode==='selected'){
    if(!igGetCrmState().selected.size){igEl('igCrmExportStatus').textContent='Сначала выберите контакты.';return;}
    params.set('thread_ids',Array.from(igGetCrmState().selected).join(','));
  }
  igGetState().busy.add('crmexport');
  try{await igDownloadCsv('/api/miniapp/instagram/crm/export?'+params,'instagram-contacts.csv');igEl('igCrmExportStatus').textContent='Файл подготовлен к скачиванию.';}
  catch(error){igError('igCrmExportStatus',error);}finally{igGetState().busy.delete('crmexport');}
}
function igCrmInvalidateImport(){++igGetCrmState().csvVersion;igGetCrmState().csvPreview=null;if(igEl('igCrmImportStatus'))igEl('igCrmImportStatus').innerHTML='';}
async function igCrmReadFile(event){
  igCrmInvalidateImport();const version=igGetCrmState().csvVersion;
  const file=event.target.files&&event.target.files[0];if(!file)return;
  if(file.size>1000000){igEl('igCrmImportStatus').textContent='Размер CSV должен быть до 1 МБ.';return;}
  try{const csv=await file.text();if(version===igGetCrmState().csvVersion)igEl('igCrmCsv').value=csv;}
  catch(error){if(version===igGetCrmState().csvVersion)igError('igCrmImportStatus',error);}
}
function igCrmImportBody(){return{account_id:Number(igValue('igCrmImportAccount')),csv:igEl('igCrmCsv').value};}
async function igCrmPreviewImport(){
  const version=++igGetCrmState().csvVersion;igGetCrmState().csvPreview=null;
  const payload=igCrmImportBody();igEl('igCrmImportStatus').textContent='Проверяем CSV…';
  try{
    const data=await igPost('/api/miniapp/instagram/crm/import_preview',payload);
    if(version!==igGetCrmState().csvVersion||JSON.stringify(payload)!==JSON.stringify(igCrmImportBody()))return;
    const counts=data.counts||{};igGetCrmState().csvPreview={payload,hash:data.preview_hash};
    igEl('igCrmImportStatus').innerHTML=UI.alert({title:'Новых: '+counts.new+' · Существующих: '+counts.existing,detail:'Всего строк: '+counts.total+' · Дубли: '+counts.duplicates+' · Ошибки: '+counts.invalid,buttonHtml:!counts.invalid&&counts.new?UI.button('Подтвердить импорт','igCrmApplyImport'):''})+
      (data.errors||[]).map(row=>'<p class="ig-muted">Строка '+Number(row.line)+': '+UI.esc(row.error)+'</p>').join('')+
      (data.rows||[]).slice(0,10).map(row=>'<p class="ig-muted">'+UI.esc(igAt(row.username)+' · '+row.name+' · '+(row.existing?'Уже существует':'Будет добавлен'))+'</p>').join('');
  }catch(error){if(version===igGetCrmState().csvVersion)igError('igCrmImportStatus',error);}
}
async function igCrmApplyImport(){
  const preview=igGetCrmState().csvPreview;
  if(!preview||igGetState().busy.has('crmimport'))return;
  if(JSON.stringify(preview.payload)!==JSON.stringify(igCrmImportBody())){igCrmInvalidateImport();return;}
  igGetState().busy.add('crmimport');
  try{
    const data=await igPost('/api/miniapp/instagram/crm/import',{...preview.payload,preview_hash:preview.hash});
    igGetCrmState().csvPreview=null;
    igEl('igCrmImportStatus').innerHTML=UI.ok('Добавлено: '+data.inserted+' · Существующих без изменений: '+data.existing+' · Дубли: '+data.duplicates);
    await igCrmLoadPage(0);
  }catch(error){igError('igCrmImportStatus',error);}finally{igGetState().busy.delete('crmimport');}
}
function igCrmActivityValue(key,value){
  if(value===null||value==='')return 'Не задано';
  if(key==='stage')return igLabels('stages')[value]||'Неизвестный этап';
  if(key==='priority')return igLabels('priorities')[value]||'Неизвестный приоритет';
  if(key==='opted_out')return value?'Исключён':'Не исключён';
  if(key==='followup_at')return igWhen(value);
  if(Array.isArray(value))return value.join(', ');
  return String(value).slice(0,500);
}
async function igCrmLoadActivity(threadId,beforeId=0){
  const version=++igGetCrmState().activity;
  const labels={created:'Карточка создана',stage:'Этап',tags:'Теги',note:'Заметка',opted_out:'Исключение из сообщений',followup_at:'Следующий контакт',priority:'Приоритет',peer_name:'Имя'};
  igEl('igCrmActivity').innerHTML=UI.skeleton(1);
  try{
    const data=await api('/api/miniapp/instagram/crm/activity?thread_id='+Number(threadId)+(beforeId?'&before_id='+Number(beforeId):''));
    if(version!==igGetCrmState().activity||!igGetState().thread||igGetState().thread.id!==threadId)return;
    igEl('igCrmActivity').innerHTML=(data.activities||[]).map(event=>UI.alert({title:igWhen(event.created_at),detail:Object.entries(event.changes||{}).map(([key,change])=>key==='created'?'Карточка создана':(labels[key]||'Поле карточки')+': '+igCrmActivityValue(key,change.before)+' → '+igCrmActivityValue(key,change.after)).join(' · ')})).join('')||UI.empty('Изменений карточки пока нет.');
    if(data.next_before_id)igEl('igCrmActivity').innerHTML+=UI.button('Более ранние изменения','igCrmLoadActivity',Number(threadId),Number(data.next_before_id));
    if(beforeId)igEl('igCrmActivity').innerHTML+=UI.button('Последние изменения','igCrmLoadActivity',Number(threadId));
  }catch(error){if(version===igGetCrmState().activity&&igGetState().thread&&igGetState().thread.id===threadId)igError('igCrmActivity',error);}
}
