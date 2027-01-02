// Production-lazy scheduled-post receipt checks, offline and read-only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'ch-sched-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.CHANNEL_SCHEDULED_SOURCE_DIR||path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[], requests=[], errors=[]; let authCalls=0;
  p.on('pageerror',e=>errors.push(String(e)));
  const next=async()=>{
    for(let i=0;i<500&&!requests.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected scheduled-post GET');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'offline-owner-'+(++authCalls)}});
    if(route==='/api/miniapp/channels/scheduled_posts'){
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>requests.push({u,auth:req.headers().authorization,reply:async (json,status=200)=>{await r.fulfill({status,json});resolve();}}));
      return;
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))writes.push(route);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    const noop=()=>{}; window.__confirmCalls=[];
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      showConfirm:(msg,cb)=>{window.__confirmCalls.push(msg); if(window.__rotateOnConfirm){wa.initData='rotated-proof';cb(true);}else if(window.__closeOnConfirm){closeModal('mo-ch-sched');cb(true);}else cb(false);},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  const box=p.locator('#csUpcoming');
  const clear=box.locator('button[onclick^="clearChScheduled"]');
  const retry=box.getByRole('button',{name:'↺ Повторить'});
  const open=async(ids)=>{
    await p.evaluate(ids=>openChScheduled(ids),ids);
    const q=await next();
    assert.equal(q.u.searchParams.get('limit'),'200');
    assert.equal(q.u.searchParams.get('channel_id'),ids.length===1?String(ids[0]):null);
    return q;
  };
  const unavailable=async()=>{
    await retry.waitFor({state:'visible'});
    assert.equal(await clear.count(),0);
    assert.equal(await box.getByText('Пока ничего не стоит.').count(),0);
  };
  const checked=()=>{assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);assert.deepEqual(requests,[]);};
  return {p,next,box,clear,retry,open,unavailable,checked};
}
const post=(id,channel_id=101)=>({id,channel_id,title:'Fixture '+channel_id,slot_at:'2030-01-01T00:00:00Z',text:'Synthetic '+id});
const empty={ok:true,items:[],total:0};
for(const width of [320,390]){
  test(width+'px: contradictory receipt is unavailable and exact retry is read-only',async t=>{
    const {box,clear,retry,open,next,unavailable,checked}=await fixture(t,width);
    await (await open([101])).reply({ok:true,items:[],total:1});
    await unavailable();
    await retry.click();
    const q=await next();
    assert.equal(q.u.searchParams.get('channel_id'),'101');
    await q.reply(empty);
    await box.getByText('Пока ничего не стоит.').waitFor();
    assert.equal(await clear.count(),0);
    checked();
  });
  test(width+'px: real empty and valid 200/201 partial receipt',async t=>{
    const {box,clear,open,checked}=await fixture(t,width);
    await (await open([101])).reply(empty);
    await box.getByText('Пока ничего не стоит.').waitFor();
    assert.equal(await clear.count(),0);
    await (await open([101])).reply({ok:true,items:Array.from({length:200},(_,i)=>post(i+1)),total:201});
    await box.getByText('Показаны ближайшие 30 из 201').waitFor();
    assert.equal(await box.getByText('Synthetic 1',{exact:true}).count(),1);
    assert.equal(await box.getByText('Synthetic 31',{exact:true}).count(),0);
    assert.equal(await clear.getAttribute('onclick'),'clearChScheduled([101])');
    checked();
  });
  test(width+'px: false and malformed rows cannot expose clear action',async t=>{
    const {open,next,unavailable,checked}=await fixture(t,width);
    for(const malformed of [
      {ok:false,items:[],total:0},{ok:true,total:0},{ok:true,items:[]},null,
      {ok:true,items:[post(1)],total:0},{ok:true,items:[post(1)],total:2},
      {ok:true,items:[post(1,102)],total:1},
      {ok:true,items:[post(1,Number.MAX_SAFE_INTEGER+1)],total:1},
      {ok:true,items:[post(1),post(1)],total:2},
      {ok:true,items:[{...post(1),text:{}}],total:1},
      {ok:true,items:[{...post(1),slot_at:'not a date'}],total:1},
    ]){
      await (await open([101])).reply(malformed);
      await unavailable();
    }
    await (await open([101])).reply({detail:'Fixture denied'},503);
    for(let i=0;i<2;i++){
      const q=await next();
      assert.equal(q.u.searchParams.get('channel_id'),'101');
      await q.reply({detail:'Fixture denied'},503);
    }
    await unavailable();
    checked();
  });
  test(width+'px: global multi-selection page cannot clear unselected channel',async t=>{
    const {box,clear,open,p,checked}=await fixture(t,width);
    await (await open([101,102])).reply({ok:true,items:[post(1,101),post(2,103)],total:2});
    await box.getByText('Synthetic 2',{exact:true}).waitFor();
    assert.equal(await clear.getAttribute('onclick'),'clearChScheduled([101])');
    assert.match(await box.innerText(),/все каналы/i);
    await p.evaluate(()=>clearChScheduled([103]));
    assert.deepEqual(await p.evaluate(()=>window.__confirmCalls),[]);
    await (await open([101,102])).reply({ok:true,items:[post(3,103)],total:1});
    await box.getByText('Synthetic 3',{exact:true}).waitFor();
    assert.equal(await clear.count(),0);
    checked();
  });
  test(width+'px: old card receipt cannot replace new card scope',async t=>{
    const {box,clear,open,p,checked}=await fixture(t,width);
    const old=await open([101]);
    const current=await open([102]);
    await current.reply({ok:true,items:[post(2,102)],total:1});
    await box.getByText('Synthetic 2',{exact:true}).waitFor();
    await old.reply({ok:true,items:[post(1,101)],total:1});
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await clear.getAttribute('onclick'),'clearChScheduled([102])');
    assert.equal(await box.getByText('Synthetic 1',{exact:true}).count(),0);
    checked();
  });
  test(width+'px: changed proof retires pending read and confirmation before any write',async t=>{
    const {p,box,clear,open,checked}=await fixture(t,width);
    const pending=await open([101]);
    await p.evaluate(()=>{tg.initData='different-proof';});
    await pending.reply({ok:true,items:[post(1)],total:1});
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await box.getByText('Synthetic 1',{exact:true}).count(),0);
    assert.equal(await clear.count(),0);
    await (await open([101])).reply({ok:true,items:[post(2)],total:1});
    await box.getByText('Synthetic 2',{exact:true}).waitFor();
    await p.evaluate(()=>{window.__rotateOnConfirm=true;});
    // Fake confirm callback rotates the proof. No platform action or network POST is allowed.
    await p.evaluate(()=>clearChScheduled([101]));
    assert.equal(await p.evaluate(()=>window.__confirmCalls.length),1);
    assert.equal(await box.getByText('Synthetic 2',{exact:true}).count(),0);
    assert.equal(await p.locator('#mo-ch-sched').evaluate(el=>el.classList.contains('show')),false);
    await p.evaluate(()=>clearChScheduled([101]));
    assert.equal(await p.evaluate(()=>window.__confirmCalls.length),1);
    checked();
  });

  test(width+'px: closing during fake confirm retires the receipt before dispatch',async t=>{
    const {box,open,p,checked}=await fixture(t,width);
    await (await open([101])).reply({ok:true,items:[post(1)],total:1});
    await box.getByText('Synthetic 1',{exact:true}).waitFor();
    await p.evaluate(()=>{window.__closeOnConfirm=true;});
    await p.evaluate(()=>clearChScheduled([101]));
    assert.equal(await p.evaluate(()=>window.__confirmCalls.length),1);
    assert.equal(await p.locator('#mo-ch-sched').evaluate(el=>el.classList.contains('show')),false);
    checked();
  });
  test(width+'px: overlapping retry admits only the latest same-box receipt',async t=>{
    const {box,clear,open,next,retry,unavailable,p,checked}=await fixture(t,width);
    await (await open([101])).reply({ok:false,items:[],total:0});
    await unavailable();
    await retry.click();
    const older=await next();
    await retry.click();
    const newer=await next();
    await newer.reply({ok:true,items:[post(2)],total:1});
    await box.getByText('Synthetic 2',{exact:true}).waitFor();
    await older.reply({ok:true,items:[post(1)],total:1});
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await box.getByText('Synthetic 1',{exact:true}).count(),0);
    assert.equal(await box.getByText('Synthetic 2',{exact:true}).count(),1);
    assert.equal(await clear.getAttribute('onclick'),'clearChScheduled([101])');
    checked();
  });
  test(width+'px: closing while read is pending leaves the modal unpopulated',async t=>{
    const {box,clear,open,p,checked}=await fixture(t,width);
    const pending=await open([101]);
    await p.evaluate(()=>closeModal('mo-ch-sched'));
    await pending.reply({ok:true,items:[post(1)],total:1});
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await box.getByText('Synthetic 1',{exact:true}).count(),0);
    assert.equal(await clear.count(),0);
    checked();
  });

  test(width+'px: same-proof renewal preserves the live modal receipt',async t=>{
    const {box,clear,open,next,checked}=await fixture(t,width);
    const initial=await open([101]);
    await initial.reply({},401);
    const renewed=await next();
    assert.equal(renewed.u.searchParams.get('channel_id'),'101');
    assert.notEqual(renewed.auth,initial.auth);
    await renewed.reply({ok:true,items:[post(1)],total:1});
    await box.getByText('Synthetic 1',{exact:true}).waitFor();
    assert.equal(await clear.getAttribute('onclick'),'clearChScheduled([101])');
    checked();
  });
  test(width+'px: existing auth hook removes rendered scheduled rows on changed proof',async t=>{
    const {box,clear,open,p,checked}=await fixture(t,width);
    await (await open([101])).reply({ok:true,items:[post(1)],total:1});
    await box.getByText('Synthetic 1',{exact:true}).waitFor();
    await p.evaluate(()=>{tg.initData='retired-owner-proof';_editorAuth();});
    assert.equal(await box.getByText('Synthetic 1',{exact:true}).count(),0);
    assert.equal(await clear.count(),0);
    assert.equal(await p.locator('#mo-ch-sched').evaluate(el=>el.classList.contains('show')),false);
    checked();
  });

}
