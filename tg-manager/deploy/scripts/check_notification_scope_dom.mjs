import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
let out,browser;
before(async()=>{
  out=fs.mkdtempSync(path.join(os.tmpdir(),'notification-scope-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    path.join(root,'mini_app'),out],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(out)fs.rmSync(out,{recursive:true,force:true});});
async function fixture(t,width){
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(4000);
  const pending=[],calls=[],writes=[],auth=[],pendingWrites=[];
  let holdRead=false;
  const takeFrom=async(queue)=>{
    for(let i=0;i<200&&!queue.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(queue.length,'expected an account GET');
    return queue.shift();
  };
  const take=()=>takeFrom(pending);
  await p.route('**/*',async r=>{
    const q=r.request(),u=new URL(q.url()),route=u.pathname;
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(route==='/api/miniapp/auth'){
      auth.push(q.method());
      return r.fulfill({json:{token:'fixture-token-'+auth.length,user_id:1}});
    }
    if((route==='/api/miniapp/notifications' || /^\/api\/miniapp\/account\/\d+\/sessions$/.test(route)) && q.method()==='GET'){
      calls.push(route);
      await new Promise(resolve=>pending.push({route,reply:async(json,status=200)=>{
        await r.fulfill({status,json});resolve();
      }}));return;
    }
    if(route.startsWith('/api/')){
      if(q.method()!=='GET'&&(!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))){
        writes.push(route);
        if(route==='/api/miniapp/notifications/read'&&holdRead){
          await new Promise(resolve=>pendingWrites.push({reply:async json=>{
            await r.fulfill({json});resolve();
          }}));return;
        }
      }
      return r.fulfill({json:{ok:true,items:[],accounts:[],bots:[],risk_score:15}});
    }
    const f=path.resolve(out,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(out+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(()=>{
    if(window!==window.top)return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,take,calls,writes,auth,hold:()=>{holdRead=true;},takeRead:()=>takeFrom(pendingWrites)};
}
const row=(name,id='9')=>({id:9,id_text:id,title:name,kind:'Защита',body:'Синтетическая запись',
  unread:true,link:{fn:'openAccountSessions',arg:'32'}});
const pack=item=>({items:[item],unread:1,kinds:[],page:{has_more:false}});
for(const width of [320,390]){
  test(`${width}px stale notices and navigation are withdrawn after changing scope`,async t=>{
    const {p,take,calls,writes}=await fixture(t,width);
    await p.evaluate(()=>openNotificationsFeed());
    await (await take()).reply(pack(row('Старая частная запись')));
    const feed=p.locator('#nfList');
    await feed.locator('.li-name').filter({hasText:'Старая частная запись'}).waitFor();
    await p.evaluate(()=>{document.querySelector('#nfList details').open=true;});
    const old=await feed.getByRole('button',{name:/Проверить сеансы/}).elementHandle();
    await p.evaluate(()=>{push('s-bots');back();});
    assert.ok(await feed.locator('.li-name').filter({hasText:'Старая частная запись'}).isVisible());
    await p.evaluate(()=>{push('s-bots');TK='different-fixture-token';back();});
    assert.doesNotMatch(await feed.textContent(),/Старая частная запись/);
    await old.evaluate(e=>e.click());
    assert.deepEqual(calls,['/api/miniapp/notifications']);
    assert.deepEqual(writes,[]);
    assert.equal(await p.locator('#s-accsessions.show').count(),0);
  });

  test(`${width}px current notice opens the exact session view without a session mutation`,async t=>{
    const {p,take,calls,writes}=await fixture(t,width);
    await p.evaluate(()=>openNotificationsFeed());
    const nf=await take(),item=row('Новое устройство');
    item.link.arg='9007199254740995';
    await nf.reply(pack(item));
    const feed=p.locator('#nfList');
    await feed.locator('.li-name').filter({hasText:'Новое устройство'}).waitFor();
    await p.evaluate(()=>{document.querySelector('#nfList details').open=true;});
    await feed.getByRole('button',{name:/Проверить сеансы/}).click();
    const detail=await take();
    assert.equal(detail.route,'/api/miniapp/account/9007199254740995/sessions');
    await detail.reply({sessions:[]});
    await p.locator('#accsess-body').getByText('Чужих сеансов нет',{exact:true}).waitFor();
    assert.deepEqual(writes,['/api/miniapp/notifications/read']);
    assert.equal(calls.length,2);
  });
}

for(const width of [320,390])test(`${width}px old notice fetch cannot replace the new-scope feed or its actions`,async t=>{
  const {p,take,writes}=await fixture(t,width);
  await p.evaluate(()=>{push('s-notifications');window.pendingOld=loadNotificationsFeed();});
  const old=await take();
  await p.evaluate(()=>{push('s-bots');TK='new-test-identity';back();window.pendingNew=loadNotificationsFeed();});
  const current=await take();
  await current.reply(pack(row('Данные текущего сеанса')));
  await p.evaluate(()=>window.pendingNew);
  await old.reply(pack(row('Запоздавшая запись','11')));
  await p.evaluate(()=>window.pendingOld);
  const host=p.locator('#nfList');
  assert.match(await host.textContent(),/Данные текущего сеанса/);
  assert.doesNotMatch(await host.textContent(),/Запоздавшая запись/);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]){
  test(`${width}px opening a notice during its pending append still records one read`,async t=>{
    const {p,take,writes}=await fixture(t,width);
    await p.evaluate(()=>openNotificationsFeed());
    const page=pack(row('Основная запись'));
    page.page.has_more=true;
    await (await take()).reply(page);
    const feed=p.locator('#nfList');
    await feed.locator('.li-name').filter({hasText:'Основная запись'}).waitFor();
    await p.getByRole('button',{name:'Загрузить ещё',exact:true}).click();
    const append=await take();
    await p.evaluate(()=>{document.querySelector('#nfList details').open=true;});
    await feed.getByRole('button',{name:/Проверить сеансы/}).click();
    const destination=await take();
    assert.equal(destination.route,'/api/miniapp/account/32/sessions');
    await destination.reply({sessions:[]});
    await append.reply({items:[],unread:1,kinds:[],page:{has_more:false}});
    await p.waitForFunction(()=>document.querySelector('#s-accsessions.show #accsess-body')?.textContent.includes('Чужих сеансов нет'));
    for(let i=0;i<100&&!writes.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.deepEqual(writes,['/api/miniapp/notifications/read']);
  });

  test(`${width}px old mark-all response cannot overwrite a reopened feed in the same session`,async t=>{
    const {p,take,writes,hold,takeRead}=await fixture(t,width);
    hold();
    await p.evaluate(()=>openNotificationsFeed());
    await (await take()).reply(pack(row('Старая версия')));
    await p.locator('#nfList .li-name').filter({hasText:'Старая версия'}).waitFor();
    await p.evaluate(()=>{window.oldMark=nfReadAll();});
    const oldMark=await takeRead();
    await p.evaluate(()=>{back();openNotificationsFeed();});
    await (await take()).reply(pack(row('Новые непрочитанные')));
    const feed=p.locator('#nfList');
    await feed.locator('.li-name').filter({hasText:'Новые непрочитанные'}).waitFor();
    await oldMark.reply({unread:0});
    await p.evaluate(()=>window.oldMark);
    assert.match(await feed.textContent(),/Новые непрочитанные/);
    assert.equal(await p.locator('#homeNotifBadge').textContent(),'1');
    assert.deepEqual(writes,['/api/miniapp/notifications/read']);
  });

  test(`${width}px mark-all confirmed while covered refreshes the same feed on Back`,async t=>{
    const {p,take,writes,hold,takeRead}=await fixture(t,width);
    hold();
    await p.evaluate(()=>openNotificationsFeed());
    await (await take()).reply(pack(row('Запись до отметки')));
    await p.locator('#nfList .li-name').filter({hasText:'Запись до отметки'}).waitFor();
    await p.evaluate(()=>{window.pendingMark=nfReadAll();});
    const oldMark=await takeRead();
    await p.evaluate(()=>push('s-bots'));
    await oldMark.reply({unread:0});
    await p.evaluate(()=>window.pendingMark);
    await p.evaluate(()=>back());
    const refreshed=await take();
    await refreshed.reply(pack({...row('Запись после отметки'),unread:false}));
    await p.locator('#nfList .li-name').filter({hasText:'Запись после отметки'}).waitFor();
    assert.deepEqual(writes,['/api/miniapp/notifications/read']);
  });
}
