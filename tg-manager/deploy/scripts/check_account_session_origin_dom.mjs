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
  out=fs.mkdtempSync(path.join(os.tmpdir(),'account-session-origin-'));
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
  let holdWrite=false;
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
    if(/^\/api\/miniapp\/account\/\d+\/sessions$/.test(route) && q.method()==='GET'){
      calls.push(route);
      await new Promise(resolve=>pending.push({route,reply:async(json,status=200)=>{
        await r.fulfill({status,json});resolve();
      }}));return;
    }
    if(route.startsWith('/api/')){
      if(q.method()!=='GET'&&(!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))){
        writes.push(route);
        if(holdWrite){
          await new Promise(resolve=>pendingWrites.push({reply:async()=>{
            await r.fulfill({json:{ok:true}});resolve();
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
  return {p,take,calls,writes,auth,hold:()=>{holdWrite=true;},takeWrite:()=>takeFrom(pendingWrites)};
}
const device=(name)=>({can_close:true,sessions:[{hash:'9001',device:name,app:'fixture',trusted:false,country:'Условная страна'}]});
const body=p=>p.locator('#accsess-body');
const settle=p=>p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
for(const width of [320,390]){
  test(`${width}px replacing the session card withdraws an earlier pending confirmation`,async t=>{
    const {p,take,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.a=openAccSessions(32);});
    await (await take()).reply(device('Первое устройство'));
    await p.evaluate(()=>window.a);
    await body(p).getByText(/Первое устройство/).waitFor();
    await p.evaluate(()=>{
      window.askConfirm=()=>new Promise(resolve=>window.confirmOld=resolve);
      const old=document.querySelector('#accsess-body button[onclick^="accSessClose("]');
      window.held=accSessClose('9001',old);
    });
    await p.waitForFunction(()=>typeof window.confirmOld==='function');
    await p.evaluate(()=>{window.b=openAccSessions(35);});
    await (await take()).reply(device('Другое устройство'));
    await p.evaluate(()=>window.b);
    await p.evaluate(()=>{window.confirmOld(true);});
    await settle(p);
    assert.deepEqual(writes,[]);
    assert.ok(await body(p).getByText(/Другое устройство/).isVisible());
  });

  test(`${width}px Back withdraws an earlier session list after a scope change`,async t=>{
    const {p,take,calls,writes,auth}=await fixture(t,width);
    await p.evaluate(()=>{window.a=openAccSessions(32);});
    await (await take()).reply(device('Старое личное устройство'));
    await p.evaluate(()=>window.a);
    await body(p).getByText(/Старое личное устройство/).waitFor();
    await p.evaluate(()=>{push('s-bots');back();});
    assert.ok(await body(p).getByText(/Старое личное устройство/).isVisible());
    const initial=auth.length;
    await p.evaluate(()=>{push('s-bots');TK='fixture-new-owner';back();});
    assert.doesNotMatch(await body(p).textContent(),/Старое личное устройство/);
    assert.match(await body(p).textContent(),/Сеанс изменился/);
    assert.deepEqual(writes,[]);
    assert.deepEqual(calls,['/api/miniapp/account/32/sessions']);
    assert.equal(auth.length,initial);
  });

  test(`${width}px unchanged session submit uses its original exact account`,async t=>{
    const {p,take,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.a=openAccSessions(32);});
    await (await take()).reply(device('Моё устройство'));
    await p.evaluate(()=>window.a);
    const btn=body(p).getByRole('button',{name:/Это я/});
    await btn.click();
    const next=await take();
    assert.equal(next.route,'/api/miniapp/account/32/sessions');
    await next.reply(device('Обновлённое устройство'));
    await body(p).getByText(/Обновлённое устройство/).waitFor();
    assert.deepEqual(writes,['/api/miniapp/account/32/session/trust']);
  });
}

for(const width of [320,390])test(`${width}px an admitted response under a covered session card refreshes only on Back`,async t=>{
  const {p,take,calls,writes,hold,takeWrite}=await fixture(t,width);
  await p.evaluate(()=>{window.a=openAccSessions(32);});
  await (await take()).reply(device('Моё устройство'));
  await p.evaluate(()=>window.a);
  hold();
  await p.evaluate(()=>{
    const button=document.querySelector('#accsess-body button[onclick^="accSessTrust("]');
    window.admitted=accSessTrust('9001',true,button);
  });
  const write=await takeWrite();
  await p.evaluate(()=>push('s-bots'));
  await write.reply();
  await p.evaluate(()=>window.admitted);
  assert.deepEqual(calls,['/api/miniapp/account/32/sessions']);
  assert.deepEqual(writes,['/api/miniapp/account/32/session/trust']);
  await p.evaluate(()=>back());
  const read=await take();
  assert.equal(read.route,'/api/miniapp/account/32/sessions');
  await read.reply(device('Устройство после возврата'));
  await body(p).getByText(/Устройство после возврата/).waitFor();
  assert.equal(writes.length,1);
  assert.equal(calls.length,2);
  assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
});
