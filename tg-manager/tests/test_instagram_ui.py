"""Работающий JS экрана: гонки переписок, безопасный вывод и повторы отправки."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.miniapp_source import shared_helpers_js

ROOT = Path(__file__).resolve().parents[1]
PROBE = r"""
const fs=require('fs'), vm=require('vm');
const store=new Map();
function harness() {
  const elements=new Map();
  const context={console,URL,URLSearchParams,Set,Map,Date,setTimeout,window:{location:{assign(){}}},crypto:require('crypto').webcrypto,
    document:{getElementById(id){if(!elements.has(id))elements.set(id,{innerHTML:'',textContent:'',value:'',checked:false});return elements.get(id)}},
    sessionStorage:{getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)},
    push(){},toast(){},errRu:e=>e.message,askConfirm:async()=>true,
    api:async()=>({})};
  vm.createContext(context);
  // Общие двери разбора времени и чисел объявлены в index.html: экран зовёт
  // их по имени, и без них проба падала бы там, где в браузере всё работает.
  vm.runInContext(process.argv[3],context);
  vm.runInContext(fs.readFileSync(process.argv[2]+'/mini_app/screens/ui_kit.js','utf8'),context);
  vm.runInContext(fs.readFileSync(process.argv[2]+'/mini_app/screens/instagram.js','utf8'),context);
  vm.runInContext(fs.readFileSync(process.argv[2]+'/mini_app/screens/instagram_crm.js','utf8'),context);
  vm.runInContext(fs.readFileSync(process.argv[2]+'/mini_app/screens/instagram_campaigns.js','utf8'),context);
  return {c:context,el:id=>context.document.getElementById(id),run:s=>vm.runInContext(s,context)};
}
function deferred(){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return{resolve,reject,promise}}
(async()=>{
  const h=harness(),out={};
  out.stateWaitsForFirstUse=h.run("typeof igState==='undefined' && typeof igCrmState==='undefined' && typeof igTemplatesState==='undefined' && typeof igCampaignsState==='undefined'");
  for(const [opener,state] of [['openInstagramCrm','igGetCrmState'],['openInstagramTemplates','igGetTemplatesState'],['openInstagramCampaigns','igGetCampaignsState']]) {
    const direct=harness();
    await direct.c[opener]();
    out[opener+'InitializesState']=!!direct.c[state]() && !!direct.c.igGetState();
  }

  // Тот же запрос после перезагрузки вкладки получает тот же ключ операции.
  const first=h.c.igPending('reply',1,{text:'Здравствуйте'});
  const reloaded=harness().c.igPending('reply',1,{text:'Здравствуйте'});
  out.stableAfterReload=first.request_id===reloaded.request_id;
  out.changedTextNewId=first.request_id!==h.c.igPending('reply',1,{text:'Другой ответ'}).request_id;
  h.c.igPending('reply',1,null);
  out.confirmedCanSendAgain=first.request_id!==h.c.igPending('reply',1,{text:'Здравствуйте'}).request_id;
  // Приватный режим, запрещающий storage, всё равно сохраняет идемпотентность.
  h.c.sessionStorage={getItem(){throw Error('blocked')},setItem(){throw Error('blocked')},removeItem(){}};
  out.memoryFallback=h.c.igPending('reply',8,{text:'Ответ'}).request_id===h.c.igPending('reply',8,{text:'Ответ'}).request_id;
  // Ответ первого запроса не может заменить уже открытый второй разговор.
  const a=deferred(),b=deferred();
  h.c.api=path=>path.includes('thread_id=1')?a.promise:path.includes('thread_id=2')?b.promise:Promise.resolve({});
  const openA=h.c.igOpenThread(1),openB=h.c.igOpenThread(2);
  b.resolve({thread:{id:2,peer_name:'Второй',peer_username:'safe.name',kind:'personal',tags:[]},messages:[{text:'<img src=x onerror=alert(1)>',direction:'incoming',status:'received'}]});
  await openB;
  const body=h.el('igThreadBody').innerHTML;
  a.resolve({thread:{id:1,peer_name:'Первый',tags:[]},messages:[]});await openA;
  out.latestThreadWins=h.el('igThreadTitle').textContent==='Второй'&&h.el('igThreadBody').innerHTML===body;
  out.untrustedMessageEscaped=body.includes('&lt;img')&&!body.includes('<img');
  out.unsafeProfileRejected=h.c.igProfileLink('x/../../javascript:alert(1)')==='';
  // Неопределённый сетевой результат: повторяем только с тем же request_id.
  h.run('igGetState().thread={id:7,can_reply:true};');
  h.el('igReplyText').value='Ответ клиенту';
  const calls=[];
  h.c.api=async(path,opts)=>{calls.push(JSON.parse(opts.body));throw Error('Нет соединения')};
  await h.c.igSendReply({preventDefault(){}});await h.c.igSendReply({preventDefault(){}});
  out.retrySameRequest=calls.length===2&&calls[0].request_id===calls[1].request_id;
  // Изменившийся текст после проверки требует новой проверки получателей.
  h.run("igGetState().selected.add(7);igGetState().preview={payload:{thread_ids:[7],text:'Старый'},signature:JSON.stringify({thread_ids:[7],text:'Старый'})}");
  h.el('igCampaignText').value='Новый';let campaignCalls=0;
  h.c.api=async()=>{campaignCalls++;return{op_id:10}};
  await h.c.igSubmitCampaign();out.changedCampaignNotSent=campaignCalls===0;
  // Пагинация: кнопка реального ответа API запрашивает его курсор,
  // общий объём не подменяется размером одной страницы.
  const p=harness(),paths=[];
  p.c.api=async(path)=>{
    if(!path.includes('/messages?'))return{ok:true};
    paths.push(path);
    return {thread:{id:12,peer_username:'client',tags:[]},
      messages:[{id:451,text:'Последнее',direction:'incoming',status:'received'}],
      total:451,next_before_id:path.includes('before_id=451')?null:451};
  };
  await p.c.igOpenThread(12);
  let page=p.el('igThreadBody').innerHTML;
  out.pageShowsTotal=page.includes('На странице 1 из 451 сообщений');
  const older=page.match(/onclick="([^"]+)"[^>]*>Предыдущие сообщения</);
  out.olderPageButton=!!older;
  if(older)await p.run(older[1]);
  page=p.el('igThreadBody').innerHTML;
  out.cursorSent=paths[1]==='/api/miniapp/instagram/messages?thread_id=12&before_id=451';
  const latest=page.match(/onclick="([^"]+)"[^>]*>К последним</);
  out.lastPageHasNoOlder=!page.includes('Предыдущие сообщения')&&!!latest;
  if(latest)await p.run(latest[1]);
  out.returnToLatest=paths[2]==='/api/miniapp/instagram/messages?thread_id=12'&&!p.el('igThreadBody').innerHTML.includes('К последним');
  const oauth=harness();let destination='';
  oauth.c.window.location.assign=url=>{destination=url};
  oauth.c.api=async()=>({authorization_url:'https://www.instagram.com/oauth/authorize?state=sample'});
  await oauth.c.igStartOAuth();out.oauthSameContext=destination.startsWith('https://www.instagram.com/oauth/authorize');
  destination='';oauth.c.api=async()=>({authorization_url:'https://instagram.com.evil.example/oauth'});
  await oauth.c.igStartOAuth();out.oauthUnknownHostBlocked=destination===''&&oauth.el('igOAuthStatus').innerHTML.includes('Не удалось');
  const crm=harness(),crmPaths=[];
  crm.run("igGetCrmState().filters={tag:'VIP'}");
  crm.c.api=async path=>{crmPaths.push(path);const older=path.includes('offset=50');return{threads:[{id:older?8:7,peer_name:'Анна',tags:[],stage:'lead',account_username:'mine'}],stats:{unread:1,due:0},total:51,next_offset:older?null:50};};
  await crm.c.igCrmLoadPage(0);
  const next=crm.el('igCrmResults').innerHTML.match(/onclick="([^"]+)"[^>]*>Следующая страница</);
  if(next)await crm.run(next[1]);
  out.crmServerPages=!!next&&crmPaths[1].includes('offset=50')&&crmPaths[1].includes('tag=VIP')&&crm.el('igCrmResults').innerHTML.includes('из 51');
  const late=deferred(),newer=deferred();
  crm.c.api=path=>path.includes('offset=0')?late.promise:newer.promise;
  const latePage=crm.c.igCrmLoadPage(0),newerPage=crm.c.igCrmLoadPage(50);
  newer.resolve({threads:[{id:9,peer_name:'Новая страница',tags:[]}],stats:{},total:51,next_offset:null});await newerPage;
  late.resolve({threads:[{id:7,peer_name:'Устаревшая страница',tags:[]}],stats:{},total:51,next_offset:50});await latePage;
  out.crmLatestPageWins=crm.el('igCrmResults').innerHTML.includes('Новая страница')&&!crm.el('igCrmResults').innerHTML.includes('Устаревшая');
  const imp=harness();let imports=0;
  imp.el('igCrmImportAccount').value='1';imp.el('igCrmCsv').value='username\nanna';
  imp.c.api=async path=>{if(path.endsWith('/import')){imports++;return{inserted:1,existing:0,duplicates:0}}if(path.includes('/contacts?'))return{threads:[],stats:{},total:0,next_offset:null};return{preview_hash:'signed-csv',counts:{new:1,existing:0,duplicates:0,invalid:0,total:1},rows:[{username:'anna',name:'Анна'}]};};
  await imp.c.igCrmPreviewImport();imp.el('igCrmCsv').value='username\nbella';await imp.c.igCrmApplyImport();
  out.changedImportNeedsPreview=imports===0;
  await imp.c.igCrmPreviewImport();await imp.c.igCrmApplyImport();out.importConfirmationWrites=imports===1&&imp.el('igCrmImportStatus').innerHTML.includes('Добавлено: 1');
  const media=harness(),mediaCalls=[];
  media.run('igGetState().thread={id:7,can_reply:true}');media.el('igMediaType').value='image';media.el('igMediaUrl').value='https://cdn.example.org/photo.jpg';
  media.c.api=async(path,opts)=>{mediaCalls.push(JSON.parse(opts.body));throw Error('Нет соединения')};
  await media.c.igSendMedia({preventDefault(){}});await media.c.igSendMedia({preventDefault(){}});
  out.mediaStableRetry=mediaCalls.length===2&&mediaCalls[0].request_id===mediaCalls[1].request_id&&mediaCalls[0].text===''&&mediaCalls[0].attachment.type==='image';
  out.mediaSeparateIdentity=media.c.igPending('reply',7,{text:'Ответ'}).request_id!==mediaCalls[0].request_id;
  const unsafe=media.c.igAttachmentsHtml([{type:'image',url:'https://fbcdn.net.evil.example/x',title:'<img src=x>'},{type:'video',url:'javascript:alert(1)'}],'incoming');
  const safe=media.c.igAttachmentsHtml([{type:'image',url:'https://scontent.fbcdn.net/photo.jpg?sig=123',title:'<Анна>'}],'incoming');
  out.mediaSafeLinks=!unsafe.includes('href=')&&safe.includes('rel="noopener noreferrer"')&&safe.includes('&lt;Анна&gt;');
  const scheduled=harness();scheduled.run('igGetState().selected.add(7)');scheduled.el('igCampaignText').value='Здравствуйте';scheduled.el('igCampaignTemplate').value='12';scheduled.el('igCampaignSchedule').value='2026-11-25T12:30';
  const scheduledBody=scheduled.c.igCampaignPayload();
  out.scheduleCarriesTimezone=scheduledBody.template_id===12&&scheduledBody.scheduled_for===new Date('2026-11-25T12:30').toISOString();
  let submits=0;scheduled.c.api=async(path)=>{if(path.endsWith('/campaign'))submits++;return{eligible:[{thread_id:7,name:'Анна',rendered_text:'<img src=x> Здравствуйте, Анна!'}],skipped:[],preview_hash:'snapshot',max_recipients:3};};
  await scheduled.c.igPreviewCampaign();out.personalizedPreviewEscaped=scheduled.el('igCampaignStatus').innerHTML.includes('&lt;img')&&!scheduled.el('igCampaignStatus').innerHTML.includes('<img');
  scheduled.el('igCampaignSchedule').value='2026-11-26T12:30';await scheduled.c.igSubmitCampaign();out.changedScheduleNeedsPreview=submits===0;
  const confirmed=[];
  scheduled.c.api=async(path,opts)=>{if(path.endsWith('/campaign')){confirmed.push(JSON.parse(opts.body));throw Error('Нет соединения')};return{eligible:[{thread_id:7,rendered_text:'Здравствуйте, Анна!'}],skipped:[],preview_hash:'immutable-snapshot'};};
  await scheduled.c.igPreviewCampaign();await scheduled.c.igSubmitCampaign();await scheduled.c.igSubmitCampaign();
  out.snapshotSurvivesRetry=confirmed.length===2&&confirmed[0].preview_hash==='immutable-snapshot'&&confirmed[0].request_id===confirmed[1].request_id;
  const reminder=harness();reminder.run('igGetState().thread={id:7,can_reply:true}');reminder.el('igContactFollowup').value='invalid';let reminderWrites=0;reminder.c.api=async()=>{reminderWrites++;return{}};
  await reminder.c.igSaveContact({preventDefault(){}});out.badReminderNotSent=reminderWrites===0&&reminder.el('igCrmStatus').innerHTML.includes('Не удалось');
  const unread=harness();let unreadPath='';
  unread.run('igGetState().waiting=true');
  unread.c.api=async path=>{
    unreadPath=path;
    const filtered=path.includes('/threads?')&&new URLSearchParams(path.split('?')[1]).get('unread')==='true';
    return {threads:[filtered?{id:101,peer_name:'Старый непрочитанный',unread:1}:{id:1,peer_name:'Прочитанный',unread:0}],total:1};
  };
  await unread.c.igLoadThreads();
  out.unreadFilteredBeforePage=unreadPath.includes('/threads?')&&unread.el('igThreads').innerHTML.includes('Старый непрочитанный');
  console.log(JSON.stringify(out));
})().catch(error=>{console.error(error);process.exit(1)});
"""


def test_instagram_screen_behaviour(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("нет node")
    probe = tmp_path / "instagram_probe.js"
    probe.write_text(PROBE, encoding="utf-8")
    result = subprocess.run(
        [node, str(probe), str(ROOT), shared_helpers_js()],
        check=False, text=True, capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout.strip().splitlines()[-1])
    assert len(outcomes) == 33
    assert all(outcomes.values()), outcomes
