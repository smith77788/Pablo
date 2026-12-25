// Шаблоны, персонализация, расписание и честные отчёты Instagram.
'use strict';

function igGetTemplatesState() {
  return igTemplatesState || (igTemplatesState = {rows:[],version:0,edit:null});
}

function igGetCampaignsState() {
  return igCampaignsState || (igCampaignsState = {offset:0,version:0,report:0,op:null,controls:new Map(),controlNotice:null});
}


let igTemplatesState;
let igCampaignsState;

function igQuickReplyForm(){
  return '<label for="igQuickReplyTemplate">Сохранённый ответ</label><select class="inp" id="igQuickReplyTemplate"><option value="">Загружаем шаблоны…</option></select><button class="ui-btn" type="button" onclick="igApplyQuickReply()">Вставить шаблон в ответ</button><p class="ig-muted">Шаблон заменит текст ответа. Отправка — только отдельной кнопкой после вашей проверки.</p><div id="igQuickReplyStatus" role="status"></div>';
}
async function igLoadQuickReplies(threadId,detailVersion){
  try{
    const data=await api('/api/miniapp/instagram/templates');
    if(detailVersion!==igGetState().detail||!igGetState().thread||igGetState().thread.id!==threadId)return;
    igEl('igQuickReplyTemplate').innerHTML=igOptions({'':'Выберите шаблон',...Object.fromEntries((data.templates||[]).map(t=>[t.id,t.name]))},'');
    if(!(data.templates||[]).length)igEl('igQuickReplyStatus').textContent='Шаблонов пока нет. Создайте их в разделе «Шаблоны сообщений».';
  }catch(error){if(detailVersion===igGetState().detail&&igGetState().thread&&igGetState().thread.id===threadId)igError('igQuickReplyStatus',error);}
}
async function igApplyQuickReply(){
  const thread=igGetState().thread;
  if(!thread||!thread.can_reply||igGetState().busy.has('quickreply'))return;
  const templateId=Number(igValue('igQuickReplyTemplate'));
  if(!templateId){igEl('igQuickReplyStatus').textContent='Выберите сохранённый шаблон.';return;}
  const version=igGetState().detail,draft=igEl('igReplyText').value;
  igGetState().busy.add('quickreply');
  igEl('igQuickReplyStatus').textContent='Подставляем данные контакта…';
  try{
    const data=await igPost('/api/miniapp/instagram/templates/preview',{template_id:templateId,thread_id:thread.id});
    if(version!==igGetState().detail||!igGetState().thread||igGetState().thread.id!==thread.id||Number(igValue('igQuickReplyTemplate'))!==templateId)return;
    if(igEl('igReplyText').value!==draft){igEl('igQuickReplyStatus').textContent='Текст ответа изменился во время загрузки. Шаблон не подставлен — повторите действие, если хотите заменить текст.';return;}
    if(typeof data.text!=='string'||!data.text.trim()||data.text.length>1000)throw new Error('Не удалось подготовить текст шаблона. Проверьте его настройки.');
    igEl('igReplyText').value=data.text;
    igPending('reply',thread.id,{text:data.text.trim()});
    igEl('igQuickReplyStatus').textContent='Текст подставлен. Проверьте его и нажмите «Отправить ответ», когда будете готовы.';
  }catch(error){if(version===igGetState().detail&&igGetState().thread&&igGetState().thread.id===thread.id)igError('igQuickReplyStatus',error);}finally{igGetState().busy.delete('quickreply');}
}

function igCampaignFormExtras(){
  return '<div class="ig-form"><label for="igCampaignTemplate">Текст или шаблон</label><select class="inp" id="igCampaignTemplate" onchange="igComposerTemplateChanged()"><option value="">Свой текст</option></select><p class="ig-muted">В шаблонах доступны {name} и {username}. Перед отправкой проверьте текст для каждого контакта.</p><label for="igCampaignSchedule">Когда отправить · время устройства</label><input type="datetime-local" class="inp" id="igCampaignSchedule" oninput="igInvalidatePreview()"><p class="ig-muted">Пустое время — сразу. Расписание доступно на ближайшие 30 дней. Перед отправкой окно Direct проверится повторно.</p></div>';
}
async function igLoadComposerTemplates(loadVersion){
  try{
    const data=await api('/api/miniapp/instagram/templates');
    if(loadVersion!==igGetState().load||!igEl('igCampaignTemplate'))return;
    igGetTemplatesState().rows=data.templates||[];
    igEl('igCampaignTemplate').innerHTML=igOptions({'':'Свой текст',...Object.fromEntries(igGetTemplatesState().rows.map(t=>[t.id,t.name]))},'');
  }catch(error){if(loadVersion===igGetState().load&&igEl('igCampaignStatus'))igError('igCampaignStatus',error);}
}
function igComposerTemplateChanged(){
  igInvalidatePreview();
  const template=igGetTemplatesState().rows.find(t=>String(t.id)===igValue('igCampaignTemplate'));
  const text=igEl('igCampaignText');
  // Экран кампании мог уже смениться (владелец ушёл, пока менялся шаблон):
  // запись в несуществующий узел роняла обработчик целиком.
  if(!text)return;
  text.disabled=!!template;
  text.value=template?oneOf(template.text):'';
}
function igCampaignPayload(){
  const body={thread_ids:Array.from(igGetState().selected).sort((a,b)=>a-b),text:igValue('igCampaignText')};
  const template=igValue('igCampaignTemplate');
  if(template)body.template_id=Number(template);
  const schedule=igValue('igCampaignSchedule');
  if(schedule)body.scheduled_for=igDateInput(schedule);
  return body;
}
async function openInstagramTemplates(){
  igCreateScreen('s-instagram-templates','Instagram · Шаблоны','openInstagramTemplates');
  push('s-instagram-templates');
  const version=++igGetTemplatesState().version;
  igEl('s-instagram-templates-body').innerHTML=UI.block('Шаблоны',UI.skeleton(2));
  try{
    const data=await api('/api/miniapp/instagram/templates');
    if(version!==igGetTemplatesState().version)return;
    igGetTemplatesState().rows=data.templates||[];igGetTemplatesState().edit=null;
    igEl('s-instagram-templates-body').innerHTML=UI.block('Сохранённые шаблоны',igGetTemplatesState().rows.map(t=>UI.alert({title:t.name,detail:t.text,buttonHtml:UI.button('Изменить','igEditTemplate',Number(t.id))+' '+UI.button('Удалить','igDeleteTemplate',Number(t.id))})).join('')||UI.empty('Сохранённых шаблонов пока нет. Создайте первый ниже.'))+
      UI.block('Редактор','<form class="ig-form" onsubmit="igSaveTemplate(event)"><p id="igTemplateEditLabel" class="ig-muted">Новый шаблон</p><label for="igTemplateName">Название</label><input class="inp" id="igTemplateName" maxlength="100" required><label for="igTemplateText">Текст</label><textarea class="inp" id="igTemplateText" rows="5" maxlength="1000" required></textarea><p class="ig-muted">Подстановки: {name} — имя, {username} — ник. Остальные фигурные скобки пишите как {{ и }}. Текст хранится зашифрованным.</p><button class="ui-btn" type="submit">Сохранить шаблон</button><button class="ui-btn" type="button" onclick="igEditTemplate(0)">Новый шаблон</button><div id="igTemplateStatus" role="status"></div></form>')+
      UI.block('Проверить подстановку','<form class="ig-form" onsubmit="igPreviewTemplate(event)"><label for="igTemplatePreviewSelect">Шаблон</label><select class="inp" id="igTemplatePreviewSelect">'+igOptions(Object.fromEntries(igGetTemplatesState().rows.map(t=>[t.id,t.name])),'')+'</select><label for="igTemplatePreviewThread">Номер контакта Instagram</label><input class="inp" type="number" id="igTemplatePreviewThread" min="1" required><p class="ig-muted">Номер контакта показан в карточке переписки. Проверка не отправляет сообщение.</p><button class="ui-btn" type="submit">Показать точный текст</button><div id="igTemplatePreviewStatus" role="status"></div></form>');
  }catch(error){if(version===igGetTemplatesState().version)igError('s-instagram-templates-body',error);}
}
function igEditTemplate(id){
  const template=igGetTemplatesState().rows.find(t=>t.id===id);
  igGetTemplatesState().edit=template?template.id:null;
  igEl('igTemplateEditLabel').textContent=template?'Редактирование: '+template.name:'Новый шаблон';
  igEl('igTemplateName').value=template?template.name:'';igEl('igTemplateText').value=template?template.text:'';
  igEl('igTemplateName').scrollIntoView({behavior:'smooth',block:'center'});
}
async function igSaveTemplate(event){
  event.preventDefault();if(igGetState().busy.has('template'))return;
  const body={name:igValue('igTemplateName'),text:igValue('igTemplateText')};
  if(igGetTemplatesState().edit)body.template_id=igGetTemplatesState().edit;
  igGetState().busy.add('template');
  try{await igPost('/api/miniapp/instagram/templates',body);toast('Шаблон сохранён');await openInstagramTemplates();}
  catch(error){igError('igTemplateStatus',error);}finally{igGetState().busy.delete('template');}
}
async function igDeleteTemplate(id){
  if(!await askConfirm('Удалить шаблон? Уже поставленные рассылки сохранят свой текст.'))return;
  if(igGetState().busy.has('template'))return;igGetState().busy.add('template');
  try{await igPost('/api/miniapp/instagram/templates/delete',{template_id:id});await openInstagramTemplates();}
  catch(error){toast(errRu(error));}finally{igGetState().busy.delete('template');}
}
async function igPreviewTemplate(event){
  event.preventDefault();if(igGetState().busy.has('templatepreview'))return;
  const template_id=Number(igValue('igTemplatePreviewSelect')),thread_id=Number(igValue('igTemplatePreviewThread'));
  igGetState().busy.add('templatepreview');
  try{
    const data=await igPost('/api/miniapp/instagram/templates/preview',{template_id,thread_id});
    if(template_id===Number(igValue('igTemplatePreviewSelect'))&&thread_id===Number(igValue('igTemplatePreviewThread')))igEl('igTemplatePreviewStatus').innerHTML=UI.alert({title:'Сообщение для контакта #'+thread_id,detail:data.text});
  }catch(error){igError('igTemplatePreviewStatus',error);}finally{igGetState().busy.delete('templatepreview');}
}
function igCampaignCounts(counts){
  return Object.entries(igLabels('outcomes')).map(([key,label])=>label+': '+Number((counts||{})[key]||0)).join(' · ');
}
function igCampaignControls(campaign,context){
  const allowed=Array.isArray(campaign.allowed_actions)?campaign.allowed_actions:[];
  igGetCampaignsState().controls.set(context+':'+campaign.id,{status:campaign.status,pause_requested:!!campaign.pause_requested,allowed_actions:allowed});
  const labels={pause:'Приостановить',resume:'Возобновить',cancel:'Отменить рассылку'};
  const notice=igGetCampaignsState().controlNotice;
  return allowed.filter(action=>Object.hasOwn(labels,action)).map(action=>UI.button(labels[action],'igControlCampaign',Number(campaign.id),action,context)).join(' ')+
    '<div id="igCampaignControlStatus_'+context+'_'+Number(campaign.id)+'" role="status">'+(notice&&notice.opId===campaign.id?UI.alert({title:'Состояние обновлено',detail:notice.message}):'')+'</div>';
}
async function igControlCampaign(opId,action,context){
  const target='igCampaignControlStatus_'+context+'_'+Number(opId);
  const igControlSnapshot=igGetCampaignsState().controls.get(context+':'+opId);
  if(!igControlSnapshot||!igControlSnapshot.allowed_actions.includes(action)){igError(target,new Error('Действие недоступно. Обновите состояние рассылки.'));return;}
  const key='campaigncontrol:'+opId;
  if(igGetState().busy.has(key))return;
  igGetState().busy.add(key);
  try{
    if(action==='cancel'&&!await askConfirm('Отменить рассылку №'+opId+'? Уже отправленные сообщения останутся у получателей.'))return;
    igEl(target).textContent='Обновляем состояние…';
    const data=await igPost('/api/miniapp/instagram/campaigns/control',{op_id:Number(opId),action,expected_status:igControlSnapshot.status,expected_pause_requested:igControlSnapshot.pause_requested});
    if(!data.ok||!data.campaign)throw new Error(data.message||'Состояние не подтверждено. Обновите отчёт перед повтором.');
    igGetCampaignsState().controlNotice={opId:Number(opId),message:data.message||'Состояние рассылки обновлено.'};
    if(context==='report'&&igGetCampaignsState().op===Number(opId))await openInstagramCampaignReport(opId);
    else if(context==='list')await openInstagramCampaigns(igGetCampaignsState().offset);
  }catch(error){igError(target,error);}finally{igGetState().busy.delete(key);}
}
async function openInstagramCampaigns(offset){
  igCreateScreen('s-instagram-campaigns','Instagram · Рассылки','openInstagramCampaigns');
  push('s-instagram-campaigns');
  if(offset!==undefined)igGetCampaignsState().offset=Number(offset);
  const version=++igGetCampaignsState().version;
  igEl('s-instagram-campaigns-body').innerHTML=UI.block('История рассылок',UI.skeleton(2));
  try{
    const data=await api('/api/miniapp/instagram/campaigns?limit=20&offset='+igGetCampaignsState().offset);
    if(version!==igGetCampaignsState().version)return;
    const rows=data.campaigns||[];
    igEl('s-instagram-campaigns-body').innerHTML=UI.block('История рассылок','<p class="ig-muted">Всего: '+Number(data.total||0)+'. Подтверждённая доставка учитывается отдельно от ошибок и неизвестного результата.</p>'+rows.map(row=>UI.alert({title:'№'+row.id+' · '+(row.status_label||'Состояние неизвестно'),detail:igCampaignCounts(row.counts)+(row.scheduled_for?' · Запланировано: '+igWhen(row.scheduled_for):'')+' · Осталось: '+Number(row.remaining||0),buttonHtml:UI.button('Отчёт по получателям','openInstagramCampaignReport',Number(row.id))+' '+igCampaignControls(row,'list')})).join('')+(rows.length?'':UI.empty('Рассылок пока нет. Выберите контакты на основном экране Instagram и проверьте получателей.'))+
      (igGetCampaignsState().offset>0?UI.button('Предыдущая страница','openInstagramCampaigns',Math.max(0,igGetCampaignsState().offset-20)):'')+
      (igGetCampaignsState().offset+rows.length<Number(data.total)?UI.button('Следующая страница','openInstagramCampaigns',igGetCampaignsState().offset+20):''));
  }catch(error){if(version===igGetCampaignsState().version)igError('s-instagram-campaigns-body',error);}
}
async function openInstagramCampaignReport(opId){
  igCreateScreen('s-instagram-report','Instagram · Отчёт','igRefreshCampaignReport');push('s-instagram-report');
  igGetCampaignsState().op=Number(opId);
  const version=++igGetCampaignsState().report;
  igEl('s-instagram-report-body').innerHTML=UI.block('Отчёт',UI.skeleton(2));
  try{
    const data=await api('/api/miniapp/instagram/campaigns/report?op_id='+Number(opId));
    if(version!==igGetCampaignsState().report)return;
    const campaign=data.campaign||{};
    igEl('s-instagram-report-body').innerHTML=UI.block('Рассылка №'+Number(opId),UI.alert({title:campaign.status_label||'Состояние неизвестно',detail:igCampaignCounts(data.counts)+' · Осталось: '+Number(campaign.remaining||0)+(campaign.scheduled_for?' · Отправка: '+igWhen(campaign.scheduled_for):''),buttonHtml:UI.button('Скачать CSV','igExportCampaignReport',Number(opId))+' '+igCampaignControls(campaign,'report')})+'<div id="igReportExportStatus" role="status"></div>')+
      // Получателя называем по имени и нику (сервер отдаёт их в `peer_label`),
      // номер переписки остаётся последним опознавательным знаком, а кнопка
      // «Открыть переписку» появляется только когда есть что открывать.
      // Соседняя ветка закрывала здесь же «Контакт #undefined» — та же находка.
      UI.block('Результат каждого получателя',(data.targets||[]).map(row=>UI.alert({title:igTargetWho(row)+' · '+(igLabels('outcomes')[row.status]||'Результат неизвестен'),detail:(row.message||'')+' · '+igWhen(row.created_at),buttonHtml:Number(row.thread_id)?UI.button('Открыть переписку','igOpenThread',Number(row.thread_id)):''})).join('')||UI.empty('Результатов пока нет: задача ещё не дошла до получателей.'));
  }catch(error){if(version===igGetCampaignsState().report)igError('s-instagram-report-body',error);}
}
// Кто получатель. Отчёт называл человека внутренним номером диалога
// («Контакт #412»), а когда номера не было — словом «Контакт #undefined»
// (поймано обходом экранов 14.12.2026). Имя и ник теперь приходят с сервера
// (`peer_label`), номер остаётся только как последний опознавательный знак.
function igTargetWho(row) {
  const who = oneOf(row.peer_label, row.peer_name, row.peer_username ? '@' + row.peer_username : '');
  if (who) return who;
  return Number(row.thread_id) ? 'Контакт #' + Number(row.thread_id) : 'Получатель без имени';
}
function igRefreshCampaignReport(){if(igGetCampaignsState().op)return openInstagramCampaignReport(igGetCampaignsState().op);}
async function igExportCampaignReport(opId){
  if(igGetState().busy.has('reportexport'))return;igGetState().busy.add('reportexport');
  try{await igDownloadCsv('/api/miniapp/instagram/campaigns/report.csv?op_id='+Number(opId),'instagram-'+Number(opId)+'.csv');igEl('igReportExportStatus').textContent='Файл подготовлен к скачиванию.';}
  catch(error){igError('igReportExportStatus',error);}finally{igGetState().busy.delete('reportexport');}
}
