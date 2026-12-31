// Account survival on the production lazy bundle, using synthetic reads only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'account-survival-'));
let browser;
before(async()=>{
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();fs.rmSync(out,{recursive:true,force:true});});
function data(pct){
  const w={base:10,lost:0,lost_pct:0,restricted:0,recovered:0,survival_pct:pct};
  return {windows:{7:w,30:w},verdict:{level:'good'}};
}

for(const width of [320,390]) test(width+'px: delayed survival reads stay in the latest owner view',async t=>{
  const p=await browser.newPage({viewport:{width,height:800},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  p.setDefaultTimeout(4000);
  const pending=[], errors=[];
  let initial=true, auth=0;
  p.on('pageerror',e=>errors.push(e.message));
  await p.addInitScript(()=>{
    if(window.top!==window.self)return;
    const noop=()=>{};
    const app={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},
      colorScheme:'light',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,
      onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
      HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    window.__lzNoIdle=true;
    window.survivalApp=app;
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:app}),set:noop});
    localStorage.setItem('infragram_session_token','stub');
  });
  await p.route('**/*',r=>{
    const req=r.request(),u=new URL(req.url()),name=u.pathname;
    if(u.hostname!=='survival.test')return r.abort();
    if(name.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(name==='/api/miniapp/auth'){auth++;return r.fulfill({json:{token:'stub',user_id:1}});}
    if(name==='/api/miniapp/accounts')return r.fulfill({json:{accounts:[{id:32,first_name:'Synthetic',is_active:true,acc_status:'active'}],page:{offset:0,limit:100,filtered_total:1,has_more:false}}});
    if(name==='/api/miniapp/accounts/survival'){
      assert.equal(req.method(),'GET');
      if(initial){initial=false;return r.fulfill({json:data(35)});}
      return new Promise(resolve=>pending.push(async(status,payload)=>{
        try{await r.fulfill({status,json:payload});}finally{resolve();}
      }));
    }
    if(name.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],total:0}});
    const file=path.resolve(out,name.replace(/^\/miniapp\//,'')||'index.html');
    if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return r.fulfill({status:404});
    return r.fulfill({path:file});
  });
  t.after(async()=>{for(const reply of pending.splice(0))await reply(503,{message:'cleanup'}).catch(()=>{});await p.close();});
  await p.goto('http://survival.test/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  await p.locator('#t-accounts').click();
  const box=p.locator('#accSurvival');
  await p.waitForFunction(()=>document.getElementById('accSurvival').textContent.includes('35%'));
  assert.equal(await box.isVisible(),true);

  const start=async key=>{
    await p.evaluate(k=>{window[k]=loadAccSurvival();},key);
    for(let i=0;i<100&&!pending.length;i++)await new Promise(resolve=>setTimeout(resolve,15));
    assert.ok(pending.length,'no held survival request for '+key);
    return pending.shift();
  };
  const finish=async(key,cb,status,json)=>{
    await cb(status,json);
    await p.evaluate(k=>window[k],key);
  };
  for(const [oldCode,oldBody] of [[200,data(9)],[503,{error:'fixture'}],[401,{error:'old auth'}]]){
    const old=await start('old'), newer=await start('newer'), prior=auth;
    await finish('newer',newer,200,data(76));
    await finish('old',old,oldCode,oldBody);
    assert.equal(await box.isVisible(),true);
    assert.match(await box.textContent(),/76%/);
    assert.equal(auth,prior,'old 401 must not reauthenticate');
  }
  const same=await start('same');
  await p.evaluate(()=>{_editorAuth().token='stub-renewed';TK='stub-renewed';window.dispatchEvent(new Event('focus'));});
  await finish('same',same,200,data(64));
  assert.match(await box.textContent(),/64%/);

  const fail=await start('fail');
  await finish('fail',fail,500,{error:'current failure'});
  assert.equal(await box.isVisible(),false);
  const active=await start('active');
  await finish('active',active,200,data(81));
  const retired=await start('retired'), prior=auth;
  await p.evaluate(()=>{window.survivalApp.initData='unverified-successor';window.dispatchEvent(new Event('focus'));});
  assert.equal(await box.isVisible(),false);
  assert.equal(await box.textContent(),'');
  await finish('retired',retired,200,data(99));
  assert.equal(await box.isVisible(),false);
  assert.equal(await box.textContent(),'');
  assert.equal(auth,prior);
  assert.deepEqual(errors,[]);
  assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
});
