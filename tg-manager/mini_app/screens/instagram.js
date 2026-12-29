// Имя аккаунта с собачкой; пустое имя не печатается как «@undefined».
function igAt(u){return u?'@'+u:'Аккаунт без имени';}
// Instagram: Direct и CRM. Числовые id здесь — записи Infragram, не Telegram.
'use strict';

function igGetState() {
  return igState || (igState = {accounts:[], threads:[], selected:new Set(), account:'', stage:'', search:'', waiting:false,
  load:0, list:0, detail:0, thread:null, preview:null, maxRecipients:3, oauth:false, busy:new Set(), pending:new Map()});
}


let igState;

function igLabels(kind) {
  return {stages:{lead:'Новый', contact:'На связи', proposal:'Предложение', negotiation:'Переговоры', won:'Успех', lost:'Отказ'},messages:{received:'Получено', sending:'Отправляется', sent:'Отправлено', failed:'Не отправлено', unknown:'Доставка не подтверждена'},priorities:{low:'Низкий',normal:'Обычный',high:'Высокий'},outcomes:{sent:'Отправлено',failed:'Ошибка',skipped:'Пропущено',uncertain:'Доставка не подтверждена'}}[kind];
}

function igEnsureStyles() {
  if (document.getElementById('igStyles')) return;
  const style=document.createElement('style');
  style.id='igStyles';
  /* Instagram: формы, список контактов и переписка используют общие токены. */
  style.textContent=`
.ig-form{display:flex;flex-direction:column;gap:var(--ui-s2);min-width:0}
.ig-form label{font-size:var(--ui-fs-sm);color:var(--ui-muted)}
.ig-form .inp{box-sizing:border-box;max-width:100%;min-width:0;width:100%}
.ig-form [hidden]{display:none}
.ig-muted{font-size:var(--ui-fs-sm);color:var(--ui-muted);line-height:1.5;overflow-wrap:anywhere}
.ig-check{display:flex;align-items:center;gap:var(--ui-s2);padding:var(--ui-s2) 0}
.ig-thread-row{display:flex;align-items:center;gap:var(--ui-s2);border-bottom:1px solid var(--ui-line);padding:var(--ui-s2) 0}
.ig-select{padding:var(--ui-s2);flex-shrink:0}
.ig-thread-open{border:0;background:var(--ui-surface);color:var(--ui-text);border-radius:var(--ui-r-sm);padding:var(--ui-s3);text-align:left;min-width:0;flex:1;cursor:pointer}
.ig-thread-open strong,.ig-thread-open span{display:block;overflow-wrap:anywhere}
.ig-thread-open span{font-size:var(--ui-fs-sm);color:var(--ui-muted);margin-top:var(--ui-s1)}
.ig-message{max-width:88%;box-sizing:border-box;margin:var(--ui-s2) auto var(--ui-s2) 0;padding:var(--ui-s3);border:1px solid var(--ui-line);border-radius:var(--ui-r);background:var(--ui-surface)}
.ig-message.is-out{margin-left:auto;margin-right:0;background:var(--ui-surface-2)}
.ig-message-text{white-space:pre-wrap;overflow-wrap:anywhere;color:var(--ui-text);font-size:var(--ui-fs)}
.ig-message small{display:block;margin-top:var(--ui-s2);font-size:var(--ui-fs-xs);color:var(--ui-muted)}
#s-instagram .ui-block:last-child,#s-instagram-thread .ui-block:last-child{padding-bottom:var(--ui-s5)}
#s-instagram .ui-alert-body .ui-btn{white-space:normal}
#s-instagram .ui-btn,#s-instagram-sync .ui-btn{min-height:44px;white-space:normal}
#s-instagram-sync .back{min-width:44px;min-height:44px}
#igCampaignText{box-sizing:border-box;width:100%;max-width:100%;min-width:0}
`;
  document.head.appendChild(style);
}

function igEl(id) { return document.getElementById(id); }
function igValue(id) { const el = igEl(id); return el ? el.value.trim() : ''; }
function igOptions(values, selected) {
  return Object.entries(values).map(([key,label]) => '<option value="'+UI.esc(key)+'"'+(String(selected)===key?' selected':'')+'>'+UI.esc(label)+'</option>').join('');
}
// Разбор времени один на всё приложение (`dt` в index.html): своя проверка
// здесь повторяла бы ту же логику — и однажды разошлась бы с ней.
function igWhen(value) { return dt(value); }
function igError(id, error) {
  const el=igEl(id);
  if (el) el.innerHTML=UI.alert({severity:'high', title:'Не удалось выполнить действие', detail:errRu(error)});
}
function igPost(path, body) { return api(path, {method:'POST',body:JSON.stringify(body)}); }
function igProfileLink(username) {
  if (!/^[a-zA-Z0-9._]{1,30}$/.test(username || '')) return '';
  return '<a class="ui-btn" href="https://www.instagram.com/'+encodeURIComponent(username)+'/" target="_blank" rel="noopener noreferrer">Открыть в Instagram ↗</a>';
}

function igCreateScreen(id,title,refresh) {
  igEnsureStyles();
  let screen=igEl(id);
  if (screen) return igEl(id+'-body');
  screen=document.createElement('div');
  screen.id=id;
  screen.className='screen';
  screen.innerHTML='<div class="hdr"><div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div><div class="hdr-title">'+UI.esc(title)+'</div>'+UI.button('Обновить',refresh)+'</div><div class="sub-sb" id="'+id+'-body" aria-live="polite"></div>';
  document.body.appendChild(screen);
  return igEl(id+'-body');
}
async function igDownloadCsv(path,filename) {
  const response=await fetchT(path,{headers:{'Authorization':'Bearer '+TK},credentials:'same-origin'},30000);
  if (!response.ok) {
    let detail='Не удалось выгрузить файл. Обновите приложение и повторите.';
    try { const data=await response.json(); detail=data.error||detail; } catch(_) {}
    throw new Error(errRu(new Error(detail)));
  }
  const objectUrl=URL.createObjectURL(await response.blob());
  const anchor=document.createElement('a');
  anchor.href=objectUrl;anchor.download=filename;
  document.body.appendChild(anchor);anchor.click();anchor.remove();
  setTimeout(()=>URL.revokeObjectURL(objectUrl),30000);
}
async function igStartOAuth() {
  if (igGetState().busy.has('oauth')) return;
  igGetState().busy.add('oauth');
  igEl('igOAuthStatus').textContent='Открываем вход Instagram…';
  try {
    const data=await igPost('/api/miniapp/instagram/oauth/start',{});
    const url=new URL(data.authorization_url);
    if (url.protocol!=='https:' || !['instagram.com','www.instagram.com'].includes(url.hostname) || url.username || url.password) throw new Error('Сервер вернул неизвестный адрес входа. Повторите позже.');
    // Тот же браузер сохраняет HttpOnly-cookie, связывающий вход с владельцем.
    window.location.assign(url.href);
  } catch(error) { igError('igOAuthStatus',error); }
  finally { igGetState().busy.delete('oauth'); }
}
async function igRefreshAccess(accountId) {
  const key='refresh:'+accountId;
  if (igGetState().busy.has(key)) return;
  igGetState().busy.add(key);
  try { await igPost('/api/miniapp/instagram/oauth/refresh',{account_id:accountId}); toast('Доступ обновлён'); await openInstagram(); }
  catch(error) { toast(errRu(error)); }
  finally { igGetState().busy.delete(key); }
}
function igAttachmentsHtml(items,direction) {
  const labels={image:'Фото',video:'Видео',audio:'Аудио',file:'Файл',share:'Публикация',ig_post:'Публикация',ig_reel:'Reels',reel:'Reels',story_mention:'Упоминание в истории'};
  return (Array.isArray(items)?items.slice(0,10):[]).map(item=>{
    let url;
    try {
      url=new URL(item.url);
      const host=url.hostname.toLowerCase();
      const allowed=direction==='outgoing'||['instagram.com','www.instagram.com'].includes(host)||['fbcdn.net','cdninstagram.com','fbsbx.com'].some(domain=>host===domain||host.endsWith('.'+domain));
      if (!allowed || url.protocol!=='https:' || url.username || url.password || (url.port&&url.port!=='443')) url=null;
    } catch(_) { url=null; }
    const title=labels[item.type]||'Вложение';
    return url?'<a class="ui-btn" href="'+UI.esc(url.href)+'" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">'+UI.esc(title+(item.title?' · '+item.title:''))+' ↗</a>':'<p class="ig-muted">'+UI.esc(title)+': ссылка недоступна</p>';
  }).join('');
}
function igMediaForm() {
  return '<details class="ig-media-form"><summary>Отправить фото, видео или аудио</summary><p class="ig-muted">Нужна прямая публичная HTTPS-ссылка на файл. Вложение и текст отправляются отдельными сообщениями.</p><form class="ig-form" onsubmit="igSendMedia(event)"><label for="igMediaType">Вложение</label><select class="inp" id="igMediaType">'+igOptions({image:'Фото',video:'Видео',audio:'Аудио'},'image')+'</select><label for="igMediaUrl">Прямая ссылка на файл</label><input class="inp" type="url" id="igMediaUrl" maxlength="4096" required placeholder="https://"><button class="ui-btn" type="submit">Отправить вложение</button><div id="igMediaStatus" role="status"></div></form></details>';
}
async function igSendMedia(event) {
  event.preventDefault();
  const thread=igGetState().thread;
  if (!thread||!thread.can_reply) return;
  const key='media:'+thread.id;
  if (igGetState().busy.has(key)) return;
  const attachment={type:igValue('igMediaType'),url:igValue('igMediaUrl')};
  try { const url=new URL(attachment.url); if (url.protocol!=='https:'||url.username||url.password) throw Error(); }
  catch(_) { igEl('igMediaStatus').textContent='Укажите публичную HTTPS-ссылку без логина и пароля.'; return; }
  igGetState().busy.add(key);
  const pending=igPending('media',thread.id,{attachment});
  igEl('igMediaStatus').textContent='Отправляем вложение…';
  try {
    const data=await igPost('/api/miniapp/instagram/reply',{thread_id:thread.id,text:'',attachment,request_id:pending.request_id});
    if (data.message&&data.message.status==='sent') { igPending('media',thread.id,null); toast('Вложение отправлено'); }
    else toast('Доставка вложения не подтверждена. Проверьте переписку.');
    if (igGetState().thread&&igGetState().thread.id===thread.id) await igOpenThread(thread.id);
  } catch(error) { if (igGetState().thread&&igGetState().thread.id===thread.id) igError('igMediaStatus',error); }
  finally { igGetState().busy.delete(key); }
}

async function openInstagram() {
  igEnsureStyles();
  push('s-instagram');
  const version=++igGetState().load;
  ++igGetState().list;
  igEl('igBody').innerHTML=UI.block('Instagram',UI.skeleton(2));
  try {
    const data=await api('/api/miniapp/instagram/accounts');
    if (version!==igGetState().load) return;
    igGetState().accounts=data.accounts||[];
    igGetState().oauth=!!(data.capabilities&&data.capabilities.oauth_configured);
    igGetState().maxRecipients=Number(data.capabilities && data.capabilities.campaign_max_recipients)||3;
    if (!igGetState().accounts.some(a=>String(a.id)===igGetState().account)) igGetState().account='';
    igGetState().selected.clear();
    igGetState().preview=null;
    const accountOptions={'':'Все аккаунты'};
    igGetState().accounts.forEach(a=>{accountOptions[a.id]=igAt(a.username)+(a.kind==='personal'?' · вручную':'');});
    const cards=igGetState().accounts.map(a=>UI.alert({title:igAt(a.username),
      detail:a.kind==='personal'?'Личный · CRM и общение вручную в Instagram. Импорт истории через Meta недоступен':(a.status==='active'?'Профессиональный · Direct через Meta':'Профессиональный · требуется переподключение'),
      buttonHtml:igProfileLink(a.username)+(a.kind==='professional'&&a.status==='active'?' <button class="ui-btn" onclick="openInstagramSync('+Number(a.id)+')">История переписки</button>':'')+(a.kind==='professional'&&a.status==='active'&&a.token_expires_at?'<p class="ig-muted">Доступ до '+UI.esc(igWhen(a.token_expires_at))+'</p><button class="ui-btn" onclick="igRefreshAccess('+Number(a.id)+')">Обновить доступ</button>':'')+' <button class="ui-btn" onclick="igDisconnect('+Number(a.id)+')">Отключить</button>'})).join('');
    igEl('igBody').innerHTML=UI.block('Инструменты',UI.button('Помощник по контенту и ответам','openInstagramTools')+' '+UI.button('CRM и последующие контакты','openInstagramCrm')+' '+UI.button('Шаблоны сообщений','openInstagramTemplates')+' '+UI.button('История рассылок','openInstagramCampaigns'))+UI.block('Мои аккаунты',cards||UI.empty('Подключите аккаунт, чтобы начать работу с аудиторией.'))+
      (data.capabilities && !data.capabilities.webhook_configured ? UI.block('Входящие сообщения',UI.alert({severity:'medium',title:'Приём сообщений ещё не настроен',detail:'Администратору нужно настроить вебхук Meta. До этого новые сообщения из Instagram здесь не появятся.'})) : '')+
      UI.block('Подключить аккаунт',(igGetState().oauth?'<button class="ui-btn" onclick="igStartOAuth()">Подключить профессиональный аккаунт через Instagram</button><p class="ig-muted">Вход откроется в этой вкладке на сайте Instagram. После подключения вернитесь в Infragram и обновите список.</p>':'<p class="ig-muted">Вход через Instagram ещё не настроен. Профессиональный аккаунт можно подключить токеном Meta ниже; личный — для ручной работы с CRM.</p>')+'<div id="igOAuthStatus" role="status"></div><form id="igConnectForm" onsubmit="igConnect(event)" autocomplete="off" class="ig-form">'+
        '<label for="igKind">Тип аккаунта</label><select class="inp" id="igKind" onchange="igKindChanged()">'+igOptions({personal:'Личный — CRM и ручное общение',professional:'Профессиональный — Direct через Meta'},'personal')+'</select>'+
        '<label for="igUsername">Имя пользователя Instagram</label><input class="inp" id="igUsername" maxlength="31" placeholder="@username" required autocapitalize="none" autocomplete="off">'+
        '<div id="igTokenField" hidden><label for="igToken">Токен доступа Meta</label><input class="inp" id="igToken" type="password" autocomplete="new-password" autocapitalize="none"><p class="ig-muted">Нужен токен Instagram с доступом к переписке. Аккаунт проверяется через Meta; токен хранится зашифрованным.</p></div>'+
        '<p id="igPersonalHint" class="ig-muted">Для личного аккаунта доступны CRM и переход в Instagram. Автоматическое чтение и отправка сообщений недоступны.</p>'+
        '<button class="ui-btn" type="submit">Подключить</button><div id="igConnectStatus" role="status"></div></form>')+
      UI.block('Контакты и переписка','<div class="ig-form"><label for="igAccountFilter">Аккаунт</label><select id="igAccountFilter" class="inp" onchange="igFiltersChanged()">'+igOptions(accountOptions,igGetState().account)+'</select>'+
        '<label for="igStageFilter">Этап CRM</label><select id="igStageFilter" class="inp" onchange="igFiltersChanged()">'+igOptions({'':'Все этапы',...igLabels('stages')},igGetState().stage)+'</select>'+
        '<label for="igSearch">Поиск контакта</label><input id="igSearch" class="inp" value="'+UI.esc(igGetState().search)+'" placeholder="Имя или ник"><button class="ui-btn" onclick="igFiltersChanged()">Найти</button>'+
        '<label class="ig-check chk-row"><input type="checkbox" id="igWaiting" onchange="igFiltersChanged()"'+(igGetState().waiting?' checked':'')+'> Только непрочитанные</label></div><div id="igThreads"></div>')+
      UI.block('Новый контакт','<form class="ig-form" onsubmit="igAddContact(event)"><label for="igContactAccount">Ваш аккаунт</label><select class="inp" id="igContactAccount" required>'+igOptions(Object.fromEntries(igGetState().accounts.map(a=>[a.id,igAt(a.username)])),igGetState().account)+'</select>'+
        '<label for="igContactUsername">Ник контакта</label><input class="inp" id="igContactUsername" maxlength="31" required placeholder="@username" autocapitalize="none">'+
        '<label for="igContactName">Имя</label><input class="inp" id="igContactName" maxlength="200"><button class="ui-btn" type="submit"'+(!igGetState().accounts.length?' disabled':'')+'>Добавить в CRM</button><div id="igContactStatus" role="status"></div></form>')+
      UI.block('Сообщение выбранным контактам','<p class="ig-muted">Выберите контакты в списке. Сервер проверит возможность отправки каждому: личный аккаунт, отказ от сообщений и закрытое окно ответа будут пропущены. Текст должен соответствовать цели текущего диалога.</p>'+
        (typeof igCampaignFormExtras==='function'?igCampaignFormExtras():'')+'<label for="igCampaignText">Текст сообщения</label><textarea class="inp" id="igCampaignText" maxlength="1000" oninput="igInvalidatePreview()" rows="4"></textarea><p id="igSelectedCount" class="ig-muted">Выбрано: 0 · предел: '+igGetState().maxRecipients+'</p>'+
        '<button class="ui-btn" onclick="igPreviewCampaign()">Проверить получателей</button><div id="igCampaignStatus" role="status"></div>');
    await igLoadThreads();
    if (typeof igLoadComposerTemplates==='function') igLoadComposerTemplates(version);
  } catch(error) {
    if (version===igGetState().load) igEl('igBody').innerHTML=UI.block('Instagram',UI.alert({severity:'high',title:'Не удалось загрузить Instagram',detail:errRu(error),buttonHtml:UI.button('Повторить','openInstagram')}));
  }
}

function igKindChanged() {
  const pro=igValue('igKind')==='professional';
  igEl('igTokenField').hidden=!pro;
  igEl('igPersonalHint').hidden=pro;
  igEl('igToken').required=pro;
  if (!pro) igEl('igToken').value='';
}
async function igConnect(event) {
  event.preventDefault();
  if (igGetState().busy.has('connect')) return;
  igGetState().busy.add('connect');
  const token=igEl('igToken');
  const payload={kind:igValue('igKind'),username:igValue('igUsername'),token:token.value};
  token.value='';
  igEl('igConnectStatus').textContent='Проверяем подключение…';
  try { await igPost('/api/miniapp/instagram/accounts',payload); toast('Аккаунт подключён'); await openInstagram(); }
  catch(error) { igError('igConnectStatus',error); }
  finally { igGetState().busy.delete('connect'); }
}
async function igDisconnect(accountId) {
  const key='disconnect:'+accountId;
  if (igGetState().busy.has(key)) return;
  const confirmed=await askConfirm('Отключить аккаунт Instagram? Переписка останется в CRM, новые сообщения поступать не будут.');
  if (!confirmed) return;
  igGetState().busy.add(key);
  try { await igPost('/api/miniapp/instagram/disconnect',{account_id:accountId}); await openInstagram(); }
  catch(error) { toast(errRu(error)); }
  finally { igGetState().busy.delete(key); }
}
function igFiltersChanged() {
  igGetState().account=igValue('igAccountFilter');
  igGetState().stage=igValue('igStageFilter');
  igGetState().search=igValue('igSearch');
  igGetState().waiting=igEl('igWaiting').checked;
  igGetState().selected.clear();
  igInvalidatePreview();
  igLoadThreads();
}
async function igLoadThreads() {
  const version=++igGetState().list;
  const load=igGetState().load;
  igEl('igThreads').innerHTML=UI.skeleton(2);
  const query=new URLSearchParams({search:igGetState().search,stage:igGetState().stage,limit:'100'});
  if (igGetState().waiting) query.set('unread','true');
  if (igGetState().account) query.set('account_id',igGetState().account);
  try {
    const data=await api('/api/miniapp/instagram/threads?'+query);
    if (version!==igGetState().list || load!==igGetState().load) return;
    igGetState().threads=data.threads||[];
    const visible=igGetState().threads;
    const visibleIds=new Set(visible.map(t=>Number(t.id)));
    igGetState().selected.forEach(id=>{if (!visibleIds.has(id)) igGetState().selected.delete(id);});
    igEl('igThreads').innerHTML=visible.length?'<p class="ig-muted">Показано '+visible.length+' из '+Number(data.total??visible.length)+' контактов.</p>'+(Number(data.total)>visible.length?UI.button('Полный список и страницы в CRM','openInstagramCrm'):'')+visible.map(t=>'<div class="ig-thread-row">'+
      '<label class="ig-select chk-row"><input type="checkbox" aria-label="Выбрать контакт '+UI.esc(t.peer_name||t.peer_username||'Контакт Instagram #'+(t.peer_id||t.id))+'" onchange="igSelectThread('+Number(t.id)+',this.checked)"'+(igGetState().selected.has(Number(t.id))?' checked':'')+'></label>'+
      '<button class="ig-thread-open" onclick="igOpenThread('+Number(t.id)+')"><strong>'+UI.esc(t.peer_name||t.peer_username||'Контакт Instagram #'+(t.peer_id||t.id))+(t.unread?' · '+Number(t.unread)+' новых':'')+'</strong>'+
      '<span>'+UI.esc(igAt(t.account_username)+' · '+(igLabels('stages')[t.stage]||'Новый'))+'</span><span>'+UI.esc(t.can_reply?'Можно ответить':t.reply_reason||'Общение вручную')+'</span></button></div>').join(''):
      UI.empty(igGetState().waiting?'Непрочитанных сообщений нет.':'Контактов пока нет. Добавьте контакт вручную или дождитесь входящего сообщения на подключённый профессиональный аккаунт.');
    igUpdateSelection();
  } catch(error) { if (version===igGetState().list && load===igGetState().load) igError('igThreads',error); }
}
function igSelectThread(id, selected) {
  if (selected) igGetState().selected.add(id); else igGetState().selected.delete(id);
  igInvalidatePreview();
}
function igUpdateSelection() { if (igEl('igSelectedCount')) igEl('igSelectedCount').textContent='Выбрано: '+igGetState().selected.size+' · предел: '+igGetState().maxRecipients; }
function igInvalidatePreview() {
  igGetState().preview=null;
  if (igEl('igCampaignStatus')) igEl('igCampaignStatus').innerHTML='';
  igUpdateSelection();
}
async function igAddContact(event) {
  event.preventDefault();
  if (igGetState().busy.has('contact')) return;
  igGetState().busy.add('contact');
  try {
    await igPost('/api/miniapp/instagram/contact',{account_id:Number(igValue('igContactAccount')),username:igValue('igContactUsername'),name:igValue('igContactName')});
    igEl('igContactUsername').value=''; igEl('igContactName').value='';
    igEl('igContactStatus').textContent='Контакт доступен в CRM. Если он уже был добавлен, прежние поля сохранены. Для редактирования откройте карточку. Добавление по нику не открывает отправку через API.';
    await igLoadThreads();
  } catch(error) { igError('igContactStatus',error); }
  finally { igGetState().busy.delete('contact'); }
}

async function igOpenThread(id, beforeId=0) {
  igEnsureStyles();
  push('s-instagram-thread');
  const version=++igGetState().detail;
  igGetState().thread=null;
  igEl('igThreadBody').innerHTML=UI.block('Переписка',UI.skeleton(2));
  try {
    const data=await api('/api/miniapp/instagram/messages?thread_id='+Number(id)+(beforeId?'&before_id='+Number(beforeId):''));
    if (version!==igGetState().detail) return;
    const t=data.thread;
    igGetState().thread=t;
    igEl('igThreadTitle').textContent=t.peer_name||t.peer_username||'Контакт Instagram #'+(t.peer_id||t.id);
    const pageMessages=data.messages||[];
    const messages=pageMessages.map(m=>'<div class="ig-message'+(m.direction==='outgoing'?' is-out':'')+'"><div class="ig-message-text">'+UI.esc(m.text||((m.attachments||[]).length?'Вложение':'Сообщение без текста'))+'</div>'+igAttachmentsHtml(m.attachments,m.direction)+'<small>'+UI.esc(igWhen(m.created_at)+' · '+(igLabels('messages')[m.status]||'Статус неизвестен'))+'</small>'+(m.error?'<p class="ig-muted">'+UI.esc(m.error)+'</p>':'')+'</div>').join('');
    const paging='<p class="ig-muted">На странице '+pageMessages.length+' из '+Number(data.total??pageMessages.length)+' сообщений</p>'+
      (Number(data.next_before_id)>0?UI.button('Предыдущие сообщения','igOpenThread',Number(id),Number(data.next_before_id)):'')+
      (beforeId?UI.button('К последним','igOpenThread',Number(id)):'');
    igEl('igThreadBody').innerHTML=UI.block('Контакт',UI.alert({title:t.peer_name||t.peer_username||'Контакт Instagram #'+(t.peer_id||t.id),detail:(t.id?'Контакт #'+t.id:'Переписка без номера')+' · Ваш аккаунт: '+(t.account_username?'@'+t.account_username:'не указан'),buttonHtml:igProfileLink(t.peer_username)}))+
      UI.block('Переписка',paging+(messages||UI.empty('Переписки пока нет. Для личного аккаунта откройте профиль в Instagram.')))+
      UI.block('Ответить','<p class="ig-muted">'+UI.esc(t.can_reply?'Ответ доступен в текущем окне переписки. Перед отправкой сервер проверит его повторно.':t.reply_reason||'Отправка через API недоступна')+'</p>'+
        '<form onsubmit="igSendReply(event)" class="ig-form">'+(t.can_reply&&typeof igQuickReplyForm==='function'?igQuickReplyForm():'')+'<label for="igReplyText">Сообщение</label><textarea class="inp" id="igReplyText" maxlength="1000" rows="4" required'+(!t.can_reply?' disabled':'')+'></textarea><button class="ui-btn" type="submit"'+(!t.can_reply?' disabled':'')+'>Отправить ответ</button><div id="igReplyStatus" role="status"></div></form>'+(t.can_reply?igMediaForm():''))+
      UI.block('CRM','<form class="ig-form" onsubmit="igSaveContact(event)">'+(typeof igCrmContactFields==='function'?igCrmContactFields(t):'')+'<label for="igContactStage">Этап</label><select id="igContactStage" class="inp">'+igOptions(igLabels('stages'),t.stage)+'</select>'+
        '<label for="igContactTags">Теги через запятую</label><input id="igContactTags" class="inp" value="'+UI.esc((t.tags||[]).join(', '))+'" maxlength="1000">'+
        '<label for="igContactNote">Заметка</label><textarea class="inp" id="igContactNote" rows="4" maxlength="5000">'+UI.esc(t.note||'')+'</textarea>'+
        '<label class="ig-check chk-row"><input type="checkbox" id="igOptedOut"'+(t.opted_out?' checked':'')+'> Не отправлять сообщения этому контакту</label><button class="ui-btn" type="submit">Сохранить CRM</button><div id="igCrmStatus" role="status"></div></form>')+(typeof igCrmLoadActivity==='function'?UI.block('История карточки','<div id="igCrmActivity"></div>'):'');
    if (typeof igCrmLoadActivity==='function') igCrmLoadActivity(id);
    if(t.can_reply&&typeof igLoadQuickReplies==='function')igLoadQuickReplies(id,version);
    const mediaPending=igPending('media',id);
    if(mediaPending&&mediaPending.attachment&&t.can_reply){igEl('igMediaType').value=mediaPending.attachment.type;igEl('igMediaUrl').value=mediaPending.attachment.url;}
    const pending=igPending('reply',id);
    if (pending && t.can_reply) igEl('igReplyText').value=pending.text;
    igPost('/api/miniapp/instagram/read',{thread_id:id}).catch(()=>{});
  } catch(error) {
    if (version===igGetState().detail) igEl('igThreadBody').innerHTML=UI.block('Переписка',UI.alert({severity:'high',title:'Не удалось загрузить переписку',detail:errRu(error),buttonHtml:UI.button('Повторить','igOpenThread',Number(id),Number(beforeId))}));
  }
}
function igRefreshThread() { if (igGetState().thread) return igOpenThread(igGetState().thread.id); }

// Идентификатор сохраняется до подтверждённого результата, включая перезагрузку.
// Токены доступа сюда никогда не попадают. Хранилище ограничено текущей вкладкой.
function igPending(kind, id, body) {
  const key='infragram_ig_'+kind+'_'+id;
  let current=igGetState().pending.get(key)||null;
  try { current=JSON.parse(sessionStorage.getItem(key)||'null')||current; } catch(_) {}
  if (body===undefined) return current;
  if (body===null) { igGetState().pending.delete(key); try {sessionStorage.removeItem(key);} catch(_) {} return null; }
  const signature=JSON.stringify(body);
  if (current && current.signature===signature) return current;
  const request_id=crypto.randomUUID();
  current={...body,signature,request_id};
  igGetState().pending.set(key,current);
  try { sessionStorage.setItem(key,JSON.stringify(current)); } catch(_) {}
  return current;
}
async function igSendReply(event) {
  event.preventDefault();
  const thread=igGetState().thread;
  if (!thread || !thread.can_reply) return;
  const text=igValue('igReplyText');
  if (!text) return;
  const key='reply:'+thread.id;
  if (igGetState().busy.has(key)) return;
  igGetState().busy.add(key);
  const request=igPending('reply',thread.id,{text});
  igEl('igReplyStatus').textContent='Отправляем ответ…';
  try {
    const data=await igPost('/api/miniapp/instagram/reply',{thread_id:thread.id,text,request_id:request.request_id});
    if (data.message && data.message.status==='sent') {
      igPending('reply',thread.id,null);
      toast('Ответ отправлен');
    } else toast('Доставка не подтверждена. Проверьте статус в переписке.');
    if (igGetState().thread && igGetState().thread.id===thread.id) await igOpenThread(thread.id);
  } catch(error) { if (igGetState().thread && igGetState().thread.id===thread.id) igError('igReplyStatus',error); }
  finally { igGetState().busy.delete(key); }
}
async function igSaveContact(event) {
  event.preventDefault();
  const thread=igGetState().thread;
  if (!thread) return;
  const key='crm:'+thread.id;
  if (igGetState().busy.has(key)) return;
  igGetState().busy.add(key);
  try {
    const payload={thread_id:thread.id,...(typeof igCrmContactPayload==='function'?igCrmContactPayload():{}),stage:igValue('igContactStage'),tags:igValue('igContactTags').split(',').map(s=>s.trim()).filter(Boolean),note:igValue('igContactNote'),opted_out:igEl('igOptedOut').checked};
    await igPost('/api/miniapp/instagram/crm/contact',payload);
    toast('Карточка сохранена');
    if (igGetState().thread && igGetState().thread.id===thread.id) await igOpenThread(thread.id);
  } catch(error) { if (igGetState().thread && igGetState().thread.id===thread.id) igError('igCrmStatus',error); }
  finally { igGetState().busy.delete(key); }
}

async function igPreviewCampaign() {
  let payload;
  try { payload=igCampaignPayload(); } catch(error) { igError('igCampaignStatus',error); return; }
  const {text,thread_ids}=payload;
  if ((!text&&!payload.template_id) || !thread_ids.length) { igEl('igCampaignStatus').textContent='Выберите контакты и напишите сообщение.'; return; }
  if (thread_ids.length>igGetState().maxRecipients) { igEl('igCampaignStatus').textContent='Текущий предел: '+igGetState().maxRecipients+' получателей. Уменьшите выбор.'; return; }
  const signature=JSON.stringify(payload);
  igGetState().preview=null;
  igEl('igCampaignStatus').textContent='Проверяем возможность отправки…';
  try {
    const data=await igPost('/api/miniapp/instagram/campaign_preview',payload);
    if (JSON.stringify(igCampaignPayload())!==signature) return;
    igGetState().preview={payload,signature,preview_hash:data.preview_hash};
    const eligible=data.eligible||[], skipped=data.skipped||[];
    igEl('igCampaignStatus').innerHTML=UI.alert({title:'Можно отправить: '+eligible.length+' · Пропущено: '+skipped.length,
      detail:'Проверка повторится при исполнении. Задача учитывает результат каждого получателя.'+(data.max_recipients?' Текущий предел отправки: '+data.max_recipients+' получателей.':''),
      buttonHtml:eligible.length?'<button class="ui-btn" onclick="igSubmitCampaign()">Подтвердить отправку</button>':''})+
      eligible.map(t=>UI.alert({title:t.name||t.username||'Контакт #'+t.thread_id,detail:t.rendered_text||text})).join('')+(data.scheduling_notice?'<p class="ig-muted">'+UI.esc(data.scheduling_notice)+'</p>':'')+
      skipped.map(t=>'<p class="ig-muted">'+UI.esc(t.username||'Контакт #'+t.thread_id)+': '+UI.esc(t.reason||'Отправка недоступна')+'</p>').join('');
  } catch(error) { igError('igCampaignStatus',error); }
}
async function igSubmitCampaign() {
  const preview=igGetState().preview;
  if (!preview || igGetState().busy.has('campaign')) return;
  try { if (JSON.stringify(igCampaignPayload())!==preview.signature) { igInvalidatePreview(); return; } }
  catch(error) { igError('igCampaignStatus',error); return; }
  igGetState().busy.add('campaign');
  const confirmed={...preview.payload,...(preview.preview_hash?{preview_hash:preview.preview_hash}:{})};
  const request=igPending('campaign','current',confirmed);
  try {
    const data=await igPost('/api/miniapp/instagram/campaign',{...confirmed,request_id:request.request_id});
    igPending('campaign','current',null);
    igGetState().preview=null;
    igEl('igCampaignStatus').innerHTML=UI.ok('Задача №'+data.op_id+' поставлена в очередь. Это ещё не подтверждение доставки.')+UI.button('Открыть отчёт','openInstagramCampaignReport',Number(data.op_id));
  } catch(error) { igError('igCampaignStatus',error); }
  finally { igGetState().busy.delete('campaign'); }
}
