import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'chscheduled-receipts-'));
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',temp]);
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});
for(const width of [320,390]) test(width+'px: scheduled read rejects inconsistent receipts and retries',async t=>{
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(8000);
  let receipt={ok:true,items:[],total:1};
  const reads=[],writes=[],errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'offline-owner',user_id:1}});
    if(route==='/api/miniapp/channels/scheduled_posts'){
      reads.push([req.method(),u.search]);
      return r.fulfill({json:receipt});
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))writes.push(route);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[],total:0}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},platform:'android',version:'8.0',
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
      HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.__appBooted===true);
  const box=p.locator('#csUpcoming'),retry=box.getByRole('button',{name:'Повторить',exact:false});
  const row=i=>({id:i,channel_id:101,title:'Fixture',slot_at:'2030-01-01T00:00:00Z',text:'Synthetic '+i});
  const invalid=[{ok:true,items:[],total:1},{ok:true,items:[row(1)],total:0},{ok:true,items:[]},{ok:true,total:0},{ok:true,items:{},total:0},{ok:false,items:[],total:0},{items:[],total:0},null];
  for(const input of invalid){
    receipt=input;
    await p.evaluate(()=>openChScheduled([101]));
    await box.locator(':scope > *').first().waitFor();
    assert.equal(await retry.isVisible(),true,'malformed receipt must show a retry, not false empty');
    assert.equal(await box.getByText('Пока ничего не стоит.').count(),0);
    assert.equal(await box.getByRole('button',{name:'Снять ещё не вышедшие',exact:false}).count(),0);
    receipt={ok:true,items:[],total:0};
    await retry.click();
    await box.getByText('Пока ничего не стоит.').waitFor();
    assert.equal(await retry.count(),0);
  }
  receipt={ok:true,items:Array.from({length:200},(_,i)=>row(i)),total:201};
  await p.evaluate(()=>openChScheduled([101]));
  await box.getByText('Показаны ближайшие 30 из 201').waitFor();
  assert.equal(await box.locator('.li').count(),30);
  assert.ok(await box.getByText('Synthetic 0',{exact:true}).isVisible());
  assert.equal(await box.getByText('Synthetic 30',{exact:true}).count(),0);
  assert.equal(await box.getByRole('button',{name:'Снять ещё не вышедшие',exact:false}).count(),1);
  assert.deepEqual(reads,Array(17).fill(['GET','?limit=200&channel_id=101']));
  assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
});

for(const width of [320,390]) test(width+'px: scheduled preview retires on owner proof change',async t=>{
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());p.setDefaultTimeout(6000);
  const pending=[],writes=[],errors=[];
  let token=0;
  const next=async()=>{for(let i=0;i<450&&!pending.length;i++)await new Promise(r=>setTimeout(r,10));assert.ok(pending.length,'expected scheduled read');return pending.shift();};
  const row=(text,id=101)=>({id:1,channel_id:id,title:'Fixture',slot_at:'2030-01-01T00:00:00Z',text});
  p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'fixture-token-'+(++token),user_id:1}});
    if(route==='/api/miniapp/channels/scheduled_posts'){
      await new Promise(resolve=>pending.push({channel:u.searchParams.get('channel_id'),auth:req.headers().authorization,
        reply:async(json,status=200)=>{await r.fulfill({json,status});resolve();}}));return;
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))writes.push(route);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[],total:0}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window!==window.top)return;
    window.__lzNoIdle=true;const noop=()=>{};
    const wa={initData:'fixture-A',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},platform:'android',version:'8.0',
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
      HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.__appBooted===true);
  const modal=p.locator('#mo-ch-sched');
  const change=async label=>p.evaluate(label=>{tg.initData='fixture-'+label;TK='fixture-proof-'+label;_deviceProof=_editorProof();window.dispatchEvent(new Event('focus'));},label);
  await p.evaluate(()=>openChScheduled([101]));
  const first=await next();assert.equal(first.channel,'101');
  await change('B');
  await first.reply({ok:true,items:[row('PRIVATE-LATE-A')],total:1});
  await p.waitForTimeout(150);
  assert.doesNotMatch(await modal.textContent()||'',/PRIVATE-LATE-A/);
  await modal.getByText('Сеанс изменился. Откройте окно заново.').waitFor();
  assert.equal(await modal.locator('#csBtn').count(),0);
  assert.equal(await modal.getByRole('button',{name:/Снять ещё не вышедшие/}).count(),0);
  await p.evaluate(()=>openChScheduled([102]));
  let fresh=await next();assert.equal(fresh.channel,'102');
  await fresh.reply({ok:true,items:[row('PRIVATE-PAINTED-B',102)],total:1});
  await modal.getByText('PRIVATE-PAINTED-B',{exact:true}).waitFor();
  await change('C');
  assert.doesNotMatch(await modal.textContent()||'',/PRIVATE-PAINTED-B/);
  await modal.getByText('Сеанс изменился. Откройте окно заново.').waitFor();
  assert.equal(await modal.getByRole('button',{name:/Снять ещё не вышедшие/}).count(),0);
  // Same proof may renew its token without retiring the mounted read.
  await p.evaluate(()=>openChScheduled([103]));
  let expired=await next();await expired.reply({error:'Expired'},401);
  let renewed=await next();assert.equal(renewed.channel,'103');assert.notEqual(renewed.auth,expired.auth);
  await renewed.reply({ok:true,items:[row('FRESH-C',103)],total:1});
  await modal.getByText('FRESH-C',{exact:true}).waitFor();
  // Closing/reopening targets or retrying same attached box invalidates old receipts.
  await p.evaluate(()=>{window.oldSched=loadChScheduled(103,'csUpcoming');});
  const old=await next();
  await p.evaluate(()=>{window.newSched=loadChScheduled(103,'csUpcoming');});
  const newer=await next();
  await newer.reply({ok:true,items:[row('LATEST-C',103)],total:1});
  await p.evaluate(()=>window.newSched);
  await old.reply({error:'STALE-ERROR-C'},400);
  await p.evaluate(()=>window.oldSched);
  assert.match(await modal.textContent(),/LATEST-C/);assert.doesNotMatch(await modal.textContent(),/STALE-ERROR-C/);
  await p.evaluate(()=>{window.closedSched=loadChScheduled(103,'csUpcoming');closeModal('mo-ch-sched');openChScheduled([104]);});
  const closed=await next(),opened=await next();assert.equal(opened.channel,'104');
  await opened.reply({ok:true,items:[],total:0});
  await modal.getByText('Пока ничего не стоит.').waitFor();
  await closed.reply({ok:true,items:[row('DETACHED-C',103)],total:1});
  await p.evaluate(()=>window.closedSched);
  assert.doesNotMatch(await modal.textContent(),/DETACHED-C/);
  assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
});
