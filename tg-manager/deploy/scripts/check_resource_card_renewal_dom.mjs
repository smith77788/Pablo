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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'channel-card-identity-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.CHANNEL_CARD_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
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
    if(/^\/api\/miniapp\/(?:channel|bot|account)\/-?[0-9]+$/.test(route)) {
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
  return {p,writes,next,requests,authPaths,pendingAuth};
}


for(const width of [320,390]) {
  for(const kind of ['channel','bot','account']) {
    for(const variant of ['normal','renewal','paired-renewal','replacement','during-renewal-replacement','reopen']) {
      test(width+' '+kind+' '+variant,{timeout:15000},async t=>{
        const {p,next,writes,requests,authPaths,pendingAuth}=await fixture(t,width,variant);
        const label='Fresh fixture '+kind;
        const obsolete='Obsolete fixture '+kind;
        const details=title=>kind==='account'?{account:{id:45,first_name:title,is_active:true}}:kind==='channel'?{channel:{channel_id:45,channel_id_text:'45',title,type:'channel',role:'owner'}}:{bot:{bot_id:45,bot_id_text:'45',first_name:title,is_active:true},total_subscribers:1,active_subscribers:1,recent_users:[]};
        const payload=details(label);
        await p.evaluate(k=>{window.opening=({channel:openChannel,bot:openBot,account:openAccount}[k])('45');},kind);
        const req=await next();
        assert.equal(req.auth,'Bearer offline-owner');
        if(variant==='renewal'||variant==='paired-renewal'){
          await req.reply({error:'Expired'},401);
          const second=await next();
          assert.equal(second.u.pathname,req.u.pathname);
          assert.equal(second.auth,'Bearer offline-renewed');
          await second.reply(payload);
          const endpoint=variant==='paired-renewal'?'/api/miniapp/pair/exchange':'/api/miniapp/auth';
          assert.deepEqual(authPaths,[endpoint,endpoint]);
        }else if(variant==='during-renewal-replacement'){
          await req.reply({error:'Expired'},401);
          for(let attempt=0; attempt<200 && !pendingAuth(); attempt++) await new Promise(r=>setTimeout(r,10));
          assert.ok(pendingAuth(),'Expected a delayed auth refresh');
          // Changing proof alone invalidates the result even before the bearer changes.
          await p.evaluate(()=>{tg.initData='replacement-fixture-proof';});
          await pendingAuth()();
        }else if(variant==='reopen'){
          await p.evaluate(k=>{
            window.priorOpening=window.opening;
            back();
            window.opening=({channel:openChannel,bot:openBot,account:openAccount}[k])('45');
          },kind);
          const second=await next();
          assert.equal(second.u.pathname,req.u.pathname);
          await second.reply(payload);
          await p.evaluate(()=>window.opening);
          await req.reply(details(obsolete));
          await p.evaluate(()=>window.priorOpening);
        }else{
          if(variant==='replacement')await p.evaluate(()=>{ TK='replacement-fixture-token'; });
          await req.reply(payload);
        }
        await p.evaluate(()=>window.opening);
        assert.deepEqual(requests,[]);
        assert.deepEqual(writes,[]);
        if(variant==='during-renewal-replacement') assert.equal(await p.evaluate(()=>TK),'offline-owner');
        const body=p.locator({channel:'#chd-body',bot:'#bd-body',account:'#acd-body'}[kind]);
        const spin=await body.locator('.spin-wrap').count();
        const shown=await body.getByText(label,{exact:true}).count();
        assert.equal(await body.getByText(obsolete,{exact:true}).count(),0);
        console.log(JSON.stringify({width,kind,variant,spin,shown}));
        if(variant.endsWith('replacement')){
          assert.equal(shown,0);
          assert.equal(spin,0);
          assert.equal(await body.getByText('Сеанс изменился. Откройте карточку заново из списка.').count(),1);
          const actions=body.getByRole('button');
          assert.equal(await actions.count(),1);
          assert.match(await actions.first().innerText(),/Назад/);
          assert.equal(await actions.first().getAttribute('onclick'),'back()');
        }
        else {assert.equal(spin,0,'Card spinner must clear after settled successful response'); assert.ok(shown);}
      });
    }
  }
}
