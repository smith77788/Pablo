// Production lazy Mini App; synthetic read-only session list from a notification.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
let browser,temp;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'account-session-action-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.OPS_LIST_SOURCE||path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
for (const width of [320,390]) {
 test(width+'px does not apply session actions to another card or force navigation', async t=>{
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block',timezoneId:'UTC'});
  t.after(()=>p.close());
  p.setDefaultTimeout(9000);
  const ids=['9007199254740995','9007199254740997'];
  const releases=[], gets=[], pinChecks=[];
  const hash='-9223372036854770001';
  let canClose=true, auth=0;
  const drain=()=>p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'synthetic-owner-'+(++auth)}});
    if(['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))
      return r.fulfill({json:{ok:true}});
    if(route==='/api/miniapp/owner/guard/verify'){
      const reply=await new Promise(resolve=>pinChecks.push(resolve));
      return r.fulfill(reply);
    }
    if(route.endsWith('/sessions')){
      const id=route.split('/')[4];
      gets.push(id);
      return r.fulfill({json:{ok:true,can_close:canClose,sessions:[{hash,device:id===ids[0]?'Устройство A':'Устройство B',trusted:false,official:true}]}});
    }
    if(route.startsWith('/api/miniapp/') && req.method()!=='GET'){
      if(!/\/(?:session\/(?:trust|close)|security\/close_foreign)$/.test(route)) return r.abort();
      const reply=await new Promise(resolve=>releases.push({route,body:req.postDataJSON(),bearer:req.headers().authorization,resolve}));
      return r.fulfill(reply);
    }
    if (route.startsWith('/api/')) return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    window.fixtureHaptics=[];
    const noop=()=>{};
    const wa={initData:'offline',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',showConfirm:(text,resolve)=>{window.fixtureConfirm={text,resolve};},ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop,notificationOccurred:x=>window.fixtureHaptics.push(x)},
      BackButton:{show:noop,hide:noop,onClick:fn=>{window.fixtureBack=fn;}}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request > 0 && !window.loadSummary.pending);
  const list=p.locator('#s-accsessions.show #accsess-body');
  const open=id=>p.evaluate(id=>openAccSessions(id),id);
  const trust=list.getByRole('button',{name:/Это я/i});
  const closeOne=list.getByRole('button',{name:/Завершить$/,exact:false});
  const closeAll=list.getByRole('button',{name:/Завершить все чужие сеансы/});
  const confirmations=()=>p.waitForFunction(()=>Boolean(window.fixtureConfirm));
  const reply=ok=>p.evaluate(ok=>{const f=window.fixtureConfirm;delete window.fixtureConfirm;f.resolve(ok);},ok);
  const next=async n=>{
    const end=Date.now()+3500;
    while(releases.length<n&&Date.now()<end) await new Promise(r=>setTimeout(r,10));
    assert.equal(releases.length,n);
    return releases[n-1];
  };
  const settle=async (req,status=200,json=status===200?{ok:true}:{error:'Нет доступа к действию'})=>{
    const response=p.waitForResponse(r=>new URL(r.url()).pathname===req.route&&r.status()===status);
    req.resolve({status,json});
    await (await response).finished();
    await drain();
  };
  await open(ids[0]);
  await closeOne.tap();
  await confirmations();
  await open(ids[1]);
  await list.getByText('Устройство B',{exact:false}).waitFor();
  await reply(true);
  await drain();
  assert.equal(releases.length,0,'native confirmation for A must not reach B or A after switching');
  await open(ids[0]);
  await closeOne.tap();
  await confirmations();
  await p.evaluate(()=>back());
  await open(ids[0]);
  await list.getByText('Устройство A',{exact:false}).waitFor();
  await reply(true);
  await drain();
  assert.equal(releases.length,0,'Back revokes confirmation even if the same account is reopened');

  await trust.tap();
  const a=await next(1);
  await closeOne.tap();
  assert.equal(await p.evaluate(()=>Boolean(window.fixtureConfirm)),false);
  assert.deepEqual(a.body,{hash,trust:true});
  assert.match(a.route,new RegExp(ids[0]+'/session/trust$'));
  await open(ids[1]);
  await list.getByText('Устройство B',{exact:false}).waitFor();
  const reads=gets.length;
  await settle(a);
  assert.equal(gets.length,reads,'a completed action must not reload a different account');
  await list.getByText('Устройство B',{exact:false}).waitFor();

  await open(ids[0]);
  await closeOne.tap();
  await confirmations();
  await open(ids[1]);
  await list.getByText('Устройство B',{exact:false}).waitFor();
  await reply(true);
  await drain();
  assert.equal(releases.length,1,'a modal answer cannot apply to a replaced account');

  await open(ids[0]);
  await trust.tap();
  const hidden=await next(2);
  await p.evaluate(()=>push('s-notifications'));
  await settle(hidden);
  assert.equal(await p.locator('#s-notifications.show').count(),1);
  await p.evaluate(()=>back());
  await list.getByRole('button',{name:/Повторить/}).tap();
  await list.getByText('Устройство A',{exact:false}).waitFor();
  assert.equal(gets.at(-1),ids[0]);

  // Denied same-card mutation keeps the live controls usable; no GET is repeated.
  await trust.tap();
  const denied=await next(3);
  const beforeDenied=gets.length;
  await settle(denied,403);
  assert.equal(gets.length,beforeDenied);
  assert.equal(await trust.isEnabled(),true);

  await closeOne.tap();
  await confirmations();
  await reply(false);
  await drain();
  assert.equal(releases.length,3,'cancelled confirmation must not send a write');
  assert.equal(await closeOne.isEnabled(),true);

  // Valid same-card confirmation uses the original account and exact signed hash.
  await closeOne.tap();
  await confirmations();
  await reply(true);
  const permitted=await next(4);
  assert.match(permitted.route,new RegExp(ids[0]+'/session/close$'));
  assert.deepEqual(permitted.body,{hash});
  await settle(permitted);
  assert.ok(await p.evaluate(()=>window.fixtureHaptics.includes('success')));
  await list.getByText('Устройство A',{exact:false}).waitFor();

  // Native confirmation may return after the Mini App token is replaced.
  await closeAll.tap();
  await confirmations();
  await p.evaluate(()=>{TK='fixture-after-renewal';});
  await reply(true);
  await drain();
  assert.equal(releases.length,4);
  canClose=undefined;
  await open(ids[0]);
  await list.getByText('Устройство A',{exact:false}).waitFor();
  assert.equal(await closeOne.isDisabled(),true);
  assert.equal(await closeAll.count(),0);
  assert.equal(await trust.isEnabled(),true);

  await trust.tap();
  const noReceipt=await next(5);
  await settle(noReceipt,200,{});
  await list.getByRole('button',{name:/Повторить/}).tap();
  await trust.tap();
  const expired=await next(6);
  await settle(expired,401);
  await list.getByRole('button',{name:/Повторить/}).waitFor({timeout:2300});
  assert.equal(releases.length,6,'expired session must not resend a confirmed mutation');
  canClose=true;
  await list.getByRole('button',{name:/Повторить/}).tap();
  await list.getByText('Устройство A',{exact:false}).waitFor();
  await closeOne.tap();
  await confirmations();
  await reply(true);
  await settle(await next(7),403,{need_pin:true});
  await p.locator('#_apf').fill('123456');
  await p.locator('#_apo').tap();
  const deadline=Date.now()+2200;
  while(!pinChecks.length && Date.now()<deadline) await new Promise(r=>setTimeout(r,15));
  assert.equal(pinChecks.length,1);
  await open(ids[1]);
  await list.getByText('Устройство B',{exact:false}).waitFor();
  const pinResponse=p.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/guard/verify'));
  pinChecks[0]({status:200,json:{ok:true}});
  await (await pinResponse).finished();
  await drain();
  assert.equal(releases.length,7,'successful PIN must not resume the action after account switch');
  await list.getByText('Устройство B',{exact:false}).waitFor();

  await closeOne.tap();
  await confirmations();
  await reply(true);
  const firstB=await next(8);
  await settle(firstB,403,{need_pin:true});
  await p.locator('#_apf').fill('123456');
  await p.locator('#_apo').tap();
  const deadlineB=Date.now()+2200;
  while(pinChecks.length<2 && Date.now()<deadlineB) await new Promise(r=>setTimeout(r,15));
  assert.equal(pinChecks.length,2);
  pinChecks[1]({status:200,json:{ok:true}});
  const afterPin=await next(9);
  assert.equal(afterPin.route,firstB.route);
  assert.match(afterPin.route,new RegExp(ids[1]+'/session/close$'));
  assert.deepEqual(afterPin.body,firstB.body);
  assert.equal(afterPin.bearer,firstB.bearer);
  await settle(afterPin);
  await list.getByText('Устройство B',{exact:false}).waitFor();

  // Same verified proof can renew between native prompt and answer. This does
  // not allow the previous 401 request to replay; this is a newly confirmed write.
  await closeOne.tap();
  await confirmations();
  const previous=await p.evaluate(()=>TK);
  const renewed=await p.evaluate(async()=>{await _reAuth();return TK;});
  assert.notEqual(renewed,previous);
  await reply(true);
  const current=await next(10);
  assert.equal(current.bearer,'Bearer '+renewed);
  assert.equal(current.route,firstB.route);
  assert.deepEqual(current.body,{hash});
  await settle(current);
  await list.getByText('Устройство B',{exact:false}).waitFor();
  assert.equal(releases.length,10);

  await closeOne.tap();
  await confirmations();
  await reply(true);
  const lost=await next(11);
  await settle(lost,400,{error:'Аккаунт не ответил за 30с'});
  assert.equal(await closeOne.count(),0,'ambiguous 400 cannot leave an old destructive control');
  assert.equal(releases.length,11);
  await list.getByRole('button',{name:/Повторить/}).tap();
  await list.getByText('Устройство B',{exact:false}).waitFor();
  assert.equal(releases.length,11,'refresh after unknown result is a read only');

  await closeAll.tap();
  await confirmations();
  await reply(true);
  const none=await next(12);
  assert.match(none.route,new RegExp(ids[1]+'/security/close_foreign$'));
  await settle(none,200,{ok:true,closed:0,total:0});
  assert.equal(releases.length,12);
  await list.getByText('Устройство B',{exact:false}).waitFor();

  await closeOne.tap();
  await confirmations();
  await reply(true);
  const held=await next(13);
  await p.evaluate(()=>back());
  await open(ids[1]);
  await list.getByText('Устройство B',{exact:false}).waitFor();
  await trust.tap();
  await drain();
  assert.equal(releases.length,13,'same-account reopen cannot enter a pending write');
  await settle(held,400,{error:'Аккаунт не ответил за 30с'});
  await list.getByRole('button',{name:/Повторить/}).waitFor();
  assert.equal(await closeOne.count(),0,'rows loaded before same-account settlement must be retired');
  assert.equal(releases.length,13);
 });
}
