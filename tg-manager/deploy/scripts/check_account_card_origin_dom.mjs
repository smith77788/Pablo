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
  out=fs.mkdtempSync(path.join(os.tmpdir(),'account-card-origin-'));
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
  const pending=[],risk=[],calls=[],riskCalls=[],writes=[],auth=[];
  let holdRisk=false;
  const takeFrom=async(queue)=>{
    for(let i=0;i<200&&!queue.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(queue.length,'expected an account GET');
    return queue.shift();
  };
  const take=()=>takeFrom(pending);
  const takeRisk=()=>takeFrom(risk);
  await p.route('**/*',async r=>{
    const q=r.request(),u=new URL(q.url()),route=u.pathname;
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(route==='/api/miniapp/auth'){
      auth.push(q.method());
      return r.fulfill({json:{token:'fixture-token-'+auth.length,user_id:1}});
    }
    if(/^\/api\/miniapp\/account\/\d+$/.test(route) && q.method()==='GET'){
      calls.push(route);
      await new Promise(resolve=>pending.push({route,reply:async(json,status=200)=>{
        await r.fulfill({status,json});resolve();
      }}));return;
    }
    if(/^\/api\/miniapp\/account\/\d+\/ban_risk$/.test(route) && q.method()==='GET'){
      riskCalls.push(route);
      if(holdRisk){
        await new Promise(resolve=>risk.push({route,reply:async(json,status=200)=>{
          await r.fulfill({status,json});resolve();
        }}));return;
      }
      return r.fulfill({json:{risk_score:15}});
    }
    if(route.startsWith('/api/')){
      if(q.method()!=='GET'&&(!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route)))writes.push(route);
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
  return {p,take,calls,writes,auth,takeRisk,riskCalls,holdRisk:()=>{holdRisk=true;}};
}
const sample=(name,id=32)=>({account:{id,first_name:name,is_active:true,acc_status:'active',trust_score:70}});
const flush=p=>p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
for(const width of [320,390]){
  test(`${width}px clears a settled account card and its previously opened menu only after scope changes`,async t=>{
    const {p,take,calls,writes,auth}=await fixture(t,width);
    await p.evaluate(()=>{window.fixtureCard=openAccount(32);});
    await (await take()).reply(sample('Старый частный профиль'));
    await p.evaluate(()=>window.fixtureCard);
    const card=p.locator('#s-accdetail'),body=card.locator('#acd-body'),menu=card.locator('#acd-resource-menu');
    await body.getByText('Старый частный профиль',{exact:true}).waitFor();
    await menu.click();
    const dialog=p.locator('#resourceActions');
    assert.match(await dialog.locator('h2').textContent(),/Старый частный профиль/);
    const action=await dialog.locator('#resourceActionsPrimary button, #resourceActionsSecondary button').first().elementHandle();
    await p.evaluate(()=>{back();push('s-bots');back();});
    assert.ok(await body.getByText('Старый частный профиль',{exact:true}).isVisible());
    assert.ok(await menu.isVisible());
    const initial=auth.length;
    await p.evaluate(()=>{push('s-bots');TK='another-fixture-owner';back();});
    await flush(p);
    assert.doesNotMatch(await card.textContent(),/Старый частный профиль/);
    assert.match(await body.textContent(),/Сеанс изменился/);
    assert.doesNotMatch(await dialog.textContent(),/Старый частный профиль/);
    assert.equal(await action.evaluate(b=>b.isConnected),false);
    assert.equal(await p.evaluate(()=>window._accDetail),null);
    assert.ok(await menu.isHidden());
    assert.deepEqual(calls,['/api/miniapp/account/32']);
    assert.deepEqual(writes,[]);
    assert.equal(auth.length,initial);
  });

  test(`${width}px one exact reload on Back when a covered account detail had a 401`,async t=>{
    const {p,take,calls,writes,auth}=await fixture(t,width);
    await p.evaluate(()=>{window.fixtureCard=openAccount(32);});
    const first=await take(),initial=auth.length;
    await p.evaluate(()=>push('s-bots'));
    await first.reply({},401);
    await p.evaluate(()=>window.fixtureCard);
    assert.equal(auth.length,initial);
    await p.evaluate(()=>back());
    const resumed=await take();
    assert.equal(resumed.route,first.route);
    await resumed.reply(sample('Профиль после возврата'));
    await p.locator('#acd-body').getByText('Профиль после возврата',{exact:true}).waitFor();
    assert.deepEqual(calls,[first.route,first.route]);
    assert.deepEqual(writes,[]);
    assert.equal(auth.length,initial);
  });

  test(`${width}px pending same-scope account GET is not duplicated by Back`,async t=>{
    const {p,take,calls,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.fixtureCard=openAccount(32);});
    const first=await take();
    await p.evaluate(()=>{push('s-bots');back();});
    await first.reply(sample('Прежний запрос'));
    await p.evaluate(()=>window.fixtureCard);
    await p.locator('#acd-body').getByText('Прежний запрос',{exact:true}).waitFor();
    assert.deepEqual(calls,[first.route]);
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px covered risk reload does not replace a current account card or renew hidden scope`,async t=>{
    const {p,take,calls,writes,auth,holdRisk,takeRisk,riskCalls}=await fixture(t,width);
    holdRisk();
    await p.evaluate(()=>{window.fixtureCard=openAccount(32);});
    const detail=await take();
    await detail.reply(sample('Мой профиль'));
    const initialRisk=await takeRisk(), initialAuth=auth.length;
    await p.evaluate(()=>push('s-bots'));
    await initialRisk.reply({},401);
    await p.evaluate(()=>window.fixtureCard);
    // Classification of a locally rejected hidden request can await backoff.
    // Do not hold a baseline unauthorized retry until the global timeout.
    const route=initialRisk.route;
    await p.waitForTimeout(3650);
    assert.equal(auth.length,initialAuth);
    assert.deepEqual(riskCalls,[route]);
    await p.evaluate(()=>back());
    const retriedRisk=await takeRisk();
    assert.equal(retriedRisk.route,route);
    await retriedRisk.reply({risk_score:22,risk_label:'Низкий'});
    await p.locator('#acdBanRisk').getByText(/22\/100/).waitFor();
    assert.ok(await p.locator('#acd-body').getByText('Мой профиль',{exact:true}).isVisible());
    assert.deepEqual(calls,[detail.route]);
    assert.deepEqual(riskCalls,[route,route]);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px leaving by tab retires prior console card, while visible 401 renews the exact read`,async t=>{
    const {p,take,calls,writes,auth}=await fixture(t,width);
    const initial=auth.length;
    await p.evaluate(()=>{window.fixtureCard=openAccount(32);});
    const before=await take();
    await before.reply({},401);
    const after=await take();
    assert.equal(before.route,after.route);
    await after.reply(sample('Профиль с обновлённым сеансом'));
    await p.evaluate(()=>window.fixtureCard);
    const card=p.locator('#s-accdetail'),body=card.locator('#acd-body');
    await body.getByText('Профиль с обновлённым сеансом',{exact:true}).waitFor();
    assert.equal(auth.length,initial+1);
    await p.evaluate(()=>goTab('bots'));
    await flush(p);
    assert.ok(await card.isHidden());
    assert.equal(await body.textContent(),'');
    assert.equal(await p.evaluate(()=>window._accDetail),null);
    assert.deepEqual(calls,[before.route,before.route]);
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  for(const changed of [false,true])test(`${width}px nested account path restores only the earlier exact same-scope card (changed=${changed})`,async t=>{
    const {p,take,calls,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.a=openAccount(32);});
    await (await take()).reply(sample('Скрытый первый профиль',32));
    await p.evaluate(()=>window.a);
    await p.evaluate(()=>{push('s-opdetail');window.b=openAccount(35);});
    await (await take()).reply(sample('Второй профиль',35));
    await p.evaluate(()=>window.b);
    await p.evaluate(change=>{back();if(change)TK='changed-owner';back();},changed);
    const card=p.locator('#acd-body');
    assert.equal(await card.getByText('Второй профиль',{exact:true}).count(),0);
    if(changed){
      await card.getByText(/Сеанс изменился/).waitFor();
      assert.equal(await card.getByText('Скрытый первый профиль',{exact:true}).count(),0);
      assert.equal(calls.length,2);
    }else{
      const a=await take();
      assert.equal(a.route,'/api/miniapp/account/32');
      await a.reply(sample('Точный первый профиль',32));
      await card.getByText('Точный первый профиль',{exact:true}).waitFor();
      assert.equal(calls.length,3);
    }
    assert.deepEqual(writes,[]);
  });
}
