// Real lazy Mini App with a synthetic owner change; no external destinations.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'notification-proof-'));
execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',output]);
const browser=await (await chromiumOf()).launch(LAUNCH);
try {
for(const width of [320,390]){
  const page=await browser.newPage({viewport:{width,height:840},serviceWorkers:'block'});
  page.setDefaultTimeout(6000);
  const writes=[],doors=[],feeds=[];
  let actor='A', release, requestSeen;
  let gate=false;
  await page.route('**/*',async route=>{
    const req=route.request(), url=new URL(req.url()), p=url.pathname;
    if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(url.hostname!=='fixture.test')return route.abort();
    if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'fixture-same-bearer',user_id:1}});
    if(p==='/api/miniapp/notifications'){
      const owner=actor;
      const append=url.searchParams.has('before');
      feeds.push([owner,append]);
      if(gate){gate=false; await new Promise(resolve=>{release=resolve;requestSeen();});}
      return route.fulfill({json:{items:[{id_text:'9',title:'Уведомление '+owner,body:'Личная деталь '+owner,
        icon:'🔔',kind:'Сеансы',unread:true, link:{fn:'openAccountSessions',arg:owner==='A'?'91811':'91822'}}],
        unread:owner==='A'?9:2,kinds:[],page:{has_more:owner==='B'&&!append,next_cursor:'test-before'}}});
    }
    if(p==='/api/miniapp/notifications/read'){
      writes.push(req.postDataJSON());
      return route.fulfill({json:{ok:true,unread:0}});
    }
    if(p.endsWith('/sessions')){
      doors.push(p);
      return route.fulfill({json:{ok:true,sessions:[],can_close:false}});
    }
    if(p.startsWith('/api/'))return route.fulfill({json:{ok:true}});
    const rel=p.replace(/^\/miniapp\//,'')||'index.html';
    const candidate=[path.resolve(output,rel),path.resolve('mini_app',rel)].find(f=>fs.existsSync(f)&&fs.statSync(f).isFile());
    if(!candidate)return route.fulfill({status:404});
    return route.fulfill({path:candidate,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(candidate)]});
  });
  await page.addInitScript(()=>{
    const noop=()=>{};
    window.__lzNoIdle=true;
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'proof-A',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},
      platform:'android',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,
      setBackgroundColor:noop,BackButton:{show:noop,hide:noop,onClick:noop}}}});
    localStorage.setItem('infragram_session_token','fixture-same-bearer');
  });
  await page.goto('http://fixture.test/miniapp/');
  await page.evaluate(()=>openNotificationsFeed());
  const list=page.locator('#nfList');
  await list.getByText('Уведомление A',{exact:false}).waitFor();
  await page.evaluate(()=>{ const d=document.querySelector('#nfList details'); d.open=true; window.retired=d.querySelector('[data-nf-open]');});
  const readStarted=new Promise(resolve=>{requestSeen=resolve;});
  gate=true;
  await page.getByRole('button',{name:'Обновить уведомления'}).click();
  await readStarted;
  actor='B';
  await page.evaluate(()=>{
    // Same bearer, distinct proof. React to natural browser scope event; no hidden endpoints.
    window.Telegram.WebApp.initData='proof-B';
    window.dispatchEvent(new Event('focus'));
    window.retired.click();
  });
  release();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  const snapshot={old:await list.getByText('Уведомление A',{exact:false}).count(),oldDoor:doors.length};
  if(process.env.NF_PROOF_BASELINE){
    assert.ok(snapshot.old||snapshot.oldDoor,JSON.stringify(snapshot));
    console.log(width,'RED: retired notification owner',snapshot);
    await page.close();
    continue;
  }
  assert.deepEqual(snapshot,{old:0,oldDoor:0});
  assert.deepEqual(writes,[]);
  const reload=list.getByRole('button',{name:'Загрузить уведомления'});
  await reload.click();
  assert.equal(await list.getByText('Уведомление B',{exact:false}).count(),0);
  assert.deepEqual(feeds,[['A',false],['A',false]],'unbound proof cannot issue a fresh request');
  await page.evaluate(()=>_reAuth());
  await reload.click();
  await list.getByText('Уведомление B',{exact:false}).waitFor();
  const appendStarted=new Promise(resolve=>{requestSeen=resolve;});
  gate=true;
  await page.getByRole('button',{name:'Загрузить ещё'}).click();
  await appendStarted;
  await page.locator('#nf-summary-9').click();
  await list.getByRole('button',{name:/Проверить сеансы/}).click();
  await page.locator('#s-accsessions.show').getByText('Чужих сеансов нет',{exact:true}).waitFor();
  assert.deepEqual(doors,['/api/miniapp/account/91822/sessions']);
  assert.deepEqual(writes,[]);
  release();
  await page.waitForResponse(r=>r.url().includes('/notifications/read'));
  assert.deepEqual(writes,[{ids:['9']}]);
  console.log(width,'GREEN: no stale content, write or destination; current exact action worked');
  await page.close();
}
} finally {await browser.close();fs.rmSync(output,{recursive:true,force:true});}
