// Offline Chromium checks of the production-lazy build using controlled synthetic catalogue responses.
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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'bot-stats-scope-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.BOT_STATS_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,variant) {
  const paired=variant==='paired-renewal';
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[];
  const requests=[], authPaths=[]; let authCount=0, renewReply;
  const pendingAuth=()=>renewReply;
  const next = async () => {
    for(let i=0; i<200 && !requests.length; i++) await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected a catalogue request');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(['/api/miniapp/auth','/api/miniapp/pair/exchange'].includes(route)) {
      authPaths.push(route);
      const token=++authCount===1?'offline-owner':'offline-renewed';
      if(authCount===2 && variant==='during-renewal-replacement'){
        await new Promise(resolve=>{renewReply=async ()=>{
          await r.fulfill({json:{token}});
          resolve();
        };});
      } else await r.fulfill({json:{token}});
      return;
    }
    if(route==='/api/miniapp/bot/73201')return r.fulfill({json:{ok:true,
      bot:{id:73201,bot_id:73201,username:'fixture_bot',is_active:true,is_owned:true},
      active_subscribers:0,total_subscribers:0,active_funnels:0,auto_replies:0}});
    if(/^\/api\/miniapp\/bot\/[0-9]+\/stats$/.test(route)) {
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>requests.push({u,auth:req.headers().authorization,reply:async (json,status=200)=>{
        await r.fulfill({status,json});
        resolve();
      }}));
      return;
    }
    if(route.startsWith('/api/')) {
      if(req.method()!=='GET' && !['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route)) writes.push(route);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(({width,paired})=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    if(paired) localStorage.setItem('ig_device_token','fixture-paired-device');
    const wa={initData:paired?'':'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },{width,paired});
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  await p.evaluate(()=>{window.copied=[];window.jumps=[];window.copyToClipboard=s=>copied.push(s);});
  return {p,writes,next,requests,authPaths,pendingAuth};
}


for(const width of [320,390]){
  test(width+' stats: a late old-owner response cannot paint or copy',async t=>{
    const {p,next,writes}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.read=openBotStats(101,'Private Alpha');});
    const r=await next();
    await p.evaluate(()=>{tg.initData='other-proof';});
    await r.reply({aud_total:9876});
    await p.evaluate(()=>window.read);
    assert.doesNotMatch(await p.locator('#s-botstats').innerText(),/Private Alpha|9.?876/);
    await p.evaluate(()=>botStatsCopy());
    assert.deepEqual(await p.evaluate(()=>copied),[]);
    assert.deepEqual(writes,[]);
  });
  test(width+' stats: a rendered view retires, and same-proof 401 still renews',async t=>{
    const {p,next,writes,requests}=await fixture(t,width,'renewal');
    await p.evaluate(()=>{window.read=openBotStats(101,'Private Alpha');});
    const r=await next();
    await r.reply({error:'Expired'},401);
    const renewed=await next();
    assert.equal(renewed.auth,'Bearer offline-renewed');
    await renewed.reply({aud_total:12345});
    await p.evaluate(()=>window.read);
    assert.equal(await p.evaluate(()=>window._bstatsLast?.aud_total),12345,
      'the verified retry must populate the current statistics even after token renewal');
    await p.locator('#bstatsDetails button[onclick="botStatsCopy()"]').click();
    assert.match(await p.evaluate(()=>copied[0]),/Private Alpha/);
    await p.evaluate(()=>{window.openRelay=(id)=>jumps.push(id);tg.initData='other-proof';window.dispatchEvent(new Event('focus'));});
    assert.doesNotMatch(await p.locator('#s-botstats').innerText(),/Private Alpha|12.?345/);
    await p.evaluate(()=>{botStatsCopy();bstatsGo('relay');});
    assert.deepEqual(await p.evaluate(()=>[copied.length,jumps.length]),[1,0]);
    await p.evaluate(()=>{openBotStats(101,'Private Alpha');});
    assert.equal(requests.length,0,'stale bearer cannot reopen stats after observed proof switch');
    assert.deepEqual(writes,[]);
  });
  test(width+' stats: changed proof during 401 cannot replay or render',async t=>{
    const {p,next,requests,pendingAuth}=await fixture(t,width,'during-renewal-replacement');
    await p.evaluate(()=>{window.read=openBotStats(101,'Private Alpha');});
    const r=await next(); await r.reply({error:'Expired'},401);
    await p.waitForFunction(()=>_reAuthInFlight!==null);
    for(let i=0;i<150&&!pendingAuth();i++) await new Promise(r=>setTimeout(r,10));
    assert.ok(pendingAuth());
    await p.evaluate(()=>{tg.initData='other-proof';window.dispatchEvent(new Event('focus'));});
    await pendingAuth()();
    await p.evaluate(()=>window.read);
    assert.equal(requests.length,0);
    assert.doesNotMatch(await p.locator('#s-botstats').innerText(),/Private Alpha/);
  });
  test(width+' stats: first entry refuses a bearer from the previous proof',async t=>{
    const {p,requests}=await fixture(t,width,'normal');
    await p.evaluate(()=>{
      tg.initData='other-proof';
      window.readFinished=false;
      window.read=openBotStats(101,'Private Alpha').finally(()=>{window.readFinished=true;});
    });
    for(let i=0;i<160&&!requests.length&&!await p.evaluate(()=>window.readFinished);i++)
      await new Promise(r=>setTimeout(r,10));
    assert.equal(requests.length,0);
    assert.equal(await p.evaluate(()=>window.readFinished),true,'the stale entry must settle');
    assert.doesNotMatch(await p.locator('#s-botstats').textContent(),/Private Alpha/);
  });
  test(width+' stats: paired-device proof can renew without losing the view',async t=>{
    const {p,next,authPaths}=await fixture(t,width,'paired-renewal');
    await p.evaluate(()=>{window.read=openBotStats(101,'Paired Fixture');});
    const r=await next(); await r.reply({error:'Expired'},401);
    const renewed=await next(); await renewed.reply({aud_total:17});
    await p.evaluate(()=>window.read);
    assert.deepEqual(authPaths,['/api/miniapp/pair/exchange','/api/miniapp/pair/exchange']);
    assert.match(await p.locator('#s-botstats').innerText(),/Paired Fixture/);
  });
  test(width+' stats: current error can retry without reviving a popped response',async t=>{
    const {p,next,writes}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.read=openBotStats(101,'Retired Fixture');});
    const previous=await next();
    await p.evaluate(()=>{window.previous=window.read;back();window.read=openBotStats(202,'Current Fixture');});
    const current=await next();
    assert.match(current.u.pathname,/202\/stats$/);
    await current.reply({error:'Fixture rejected'},422);
    await p.evaluate(()=>window.read);
    await p.locator('#bstatsGrid button').click();
    const retry=await next();
    assert.match(retry.u.pathname,/202\/stats$/);
    await retry.reply({aud_total:24680});
    await p.waitForFunction(()=>window._bstatsLast?.aud_total===24680);
    await previous.reply({aud_total:98765});
    await p.evaluate(()=>window.previous);
    assert.equal(await p.evaluate(()=>window._bstatsLast?.aud_total),24680);
    assert.doesNotMatch(await p.locator('#s-botstats').innerText(),/Retired Fixture|98.?765/);
    assert.deepEqual(writes,[]);
  });
  test(width+' stats: a covered view receives its result but cannot copy until Back',async t=>{
    const {p,next}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.read=openBotStats(101,'Private Alpha');});
    const r=await next();
    await p.evaluate(()=>{push('s-botsubs');});
    await r.reply({aud_total:45678});
    await p.evaluate(()=>window.read);
    await p.evaluate(()=>botStatsCopy());
    assert.deepEqual(await p.evaluate(()=>copied),[]);
    await p.evaluate(()=>back());
    assert.equal(await p.evaluate(()=>window._bstatsLast?.aud_total),45678);
    await p.locator('#bstatsDetails button[onclick="botStatsCopy()"]').click();
    assert.match(await p.evaluate(()=>copied[0]),/Private Alpha/);
  });
  test(width+' stats: a changed proof retires even a covered view',async t=>{
    const {p,next}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.read=openBotStats(101,'Previous Owner');});
    const r=await next();
    await p.evaluate(()=>{push('s-botsubs');tg.initData='other-proof';window.dispatchEvent(new Event('focus'));});
    await r.reply({aud_total:45678});
    await p.evaluate(()=>window.read);
    await p.evaluate(()=>back());
    assert.equal(await p.evaluate(()=>window._bstatsLast),null);
    assert.doesNotMatch(await p.locator('#s-botstats').innerText(),/Previous Owner|45.?678/);
  });
  test(width+' stats: Back retires only the popped stats screen',async t=>{
    const {p,next}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.read=openBotStats(101,'Private Alpha');});
    const r=await next();
    await r.reply({aud_total:12345});
    await p.evaluate(()=>window.read);
    await p.evaluate(()=>{push('s-botsubs');back();});
    assert.match(await p.locator('#s-botstats').innerText(),/Private Alpha/);
    await p.evaluate(()=>back());
    assert.equal(await p.locator('#bstatsDetails').textContent(),'');
    assert.equal(await p.evaluate(()=>window._bstatsLast),null);
    await p.evaluate(()=>{window.read=openBotStats(101,'Private Alpha');});
    const second=await next();
    await second.reply({aud_total:12345});
    await p.evaluate(()=>window.read);
    await p.evaluate(()=>{push('s-botsubs');goTab('home');});
    assert.equal(await p.locator('#bstatsDetails').textContent(),'');
    assert.equal(await p.evaluate(()=>window._bstatsLast),null);
  });
}


if(process.env.BOT_STATS_RECEIPT_FILE){
  const receipts=JSON.parse(fs.readFileSync(process.env.BOT_STATS_RECEIPT_FILE,'utf8'));
  for(const width of [320,390])test(width+' actual receipt: bot stats taps render counted growth and reject unavailable reads',async t=>{
    const {p,next,writes}=await fixture(t,width,'normal');
    await p.evaluate(()=>openBot(73201));
    const stats=p.getByRole('group',{name:'Основные действия бота'}).getByRole('button',{name:/Статистика/});
    await stats.tap();
    const good=await next();
    assert.match(good.u.pathname,/73201\/stats$/);
    await good.reply(receipts.good.data,receipts.good.status);
    const grid=p.locator('#bstatsGrid');
    await grid.getByRole('button',{name:/11 Аудитория/}).waitFor();
    await grid.getByRole('button',{name:/14 Рассылок/}).waitFor();
    await grid.getByRole('button',{name:/15 Отправлено/}).waitFor();
    await p.locator('#bstatsChart').getByText('24.12',{exact:true}).waitFor();
    await p.locator('#bstatsChart').getByText('4',{exact:true}).waitFor();
    await p.locator('#bstatsDetails button[onclick="botStatsCopy()"]').tap();
    assert.equal(await p.evaluate(()=>copied.length),1);
    await p.evaluate(()=>back());
    await stats.tap();
    const bad=await next();
    await bad.reply(receipts.failed.data,receipts.failed.status);
    await p.waitForFunction(()=>document.querySelector('#bstatsGrid .err-msg')!==null);
    assert.equal(await p.locator('#bstatsChart').textContent(),'');
    assert.equal(await p.locator('#bstatsDetails').textContent(),'');
    assert.equal(await p.evaluate(()=>window._bstatsLast),null);
    assert.equal(await grid.getByRole('button',{name:/Аудитория/}).count(),0);
    assert.equal(await p.evaluate(()=>{botStatsCopy();return copied.length;}),1);
    assert.deepEqual(writes,[]);
  });
}
