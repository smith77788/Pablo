// Production-lazy visibility regression. No real Telegram or customer data.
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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'fleet-live-visibility-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    process.env.FLEET_VIS_SOURCE_DIR||path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});

async function fixture(t,width){
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  const errors=[],writes=[]; let liveReads=0;
  p.on('pageerror',e=>errors.push(e.message));
  t.after(async()=>{await p.close();assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);});
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fleet-vis.invalid')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'synthetic-visibility'}});
    if(route==='/api/miniapp/dashboard/live'){
      assert.equal(req.method(),'GET'); liveReads++;
      return r.fulfill({json:{fleet:{total:1,online:1},pulse:{score:100},ops:{},active:[],events:[]}});
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))writes.push(route);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(()=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const WA={initData:'synthetic-proof',initDataUnsafe:{user:{id:1}},colorScheme:'dark',
      themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:WA}),set:noop});
  });
  await p.goto('https://fleet-vis.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,errors,writes,liveReads:()=>liveReads};
}

for(const width of [320,390]){
  test(width+' dismissing the initial lazy screen must not load the fleet dashboard',async t=>{
    const {p,errors,liveReads}=await fixture(t,width);
    assert.equal(await p.evaluate(()=>window.__lzTrace?.includes('_flVisible')||false),false);
    assert.deepEqual(errors,[]);
    // Actual navigation fires hidden visibilitychange while the page is being dismissed.
    // The headless shell target close alone does not reliably fire that event.
    await p.goto('about:blank');
    assert.deepEqual(errors,[]);
    assert.equal(liveReads(),0);
  });
  test(width+' dashboard still refreshes on visible return with auto mode enabled',async t=>{
    const {p,liveReads}=await fixture(t,width);
    await p.evaluate(()=>openUnifiedDashboard());
    await p.locator('#flClock').waitFor({state:'visible'});
    assert.equal(liveReads(),1);
    assert.equal(await p.evaluate(()=>document.hidden),false);
    await p.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    for(let i=0;i<100&&liveReads()<2;i++)await new Promise(r=>setTimeout(r,20));
    assert.equal(liveReads(),2);
    await p.locator('#flClock').waitFor({state:'visible'});
    await p.goto('about:blank');
    assert.equal(liveReads(),2);
  });
}
