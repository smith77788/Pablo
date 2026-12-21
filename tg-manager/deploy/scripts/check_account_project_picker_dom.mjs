// Offline Chromium checks of the production-lazy build using controlled synthetic catalogue responses.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {runInNewContext} from 'node:vm';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'account-project-picker-'));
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
      const token=++authCount===1?'offline-owner':authCount===2?'offline-renewed':'offline-renewed-'+authCount;
      if(authCount===2 && variant==='during-renewal-replacement'){
        await new Promise(resolve=>{renewReply=async ()=>{
          await r.fulfill({json:{token}});
          resolve();
        };});
      } else await r.fulfill({json:{token}});
      return;
    }
    if(route==='/api/miniapp/networks'||(variant==='risk-shape' && route==='/api/miniapp/account/45/ban_risk')||route==='/api/miniapp/catalog_counters'||/^\/api\/miniapp\/(?:channel|bot|account)\/-?[0-9]+(?:\/channels)?$/.test(route)) {
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>requests.push({u,auth:req.headers().authorization,reply:async (json,status=200)=>{
        await r.fulfill({status,json});
        resolve();
      }}));
      return;
    }
    if(['late-receipt','write-401'].includes(variant) && route==='/api/miniapp/networks/8/nodes') {
      assert.equal(req.method(),'POST');
      writes.push(route);
      await new Promise(resolve=>requests.push({u,reply:async (json,status=200)=>{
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



for (const width of [320,390]) for (const phase of ['pending-list','open-chooser','proof','current','renewal','retire-open','unrelated','cover-return','late-receipt','write-401','legacy-channel','legacy-bot']) {
  test(width+' account project picker '+phase,{timeout:18000},async t=>{
    const {p,next,writes,authPaths}=await fixture(t,width,phase);
    const kind=phase==='legacy-channel'?'channel':phase==='legacy-bot'?'bot':'account';
    await p.evaluate(k=>{window.opening=({account:openAccount,channel:openChannel,bot:openBot}[k])('45');},kind);
    const account=await next();
    assert.equal(account.u.pathname,'/api/miniapp/'+kind+'/45');
    await account.reply(kind==='channel'?{channel:{channel_id:45,channel_id_text:'45',title:'Fixture channel',type:'channel',role:'owner'}}:
      kind==='bot'?{bot:{bot_id:45,bot_id_text:'45',first_name:'Fixture bot',is_active:true,is_owned:true},recent_users:[]}:
      {account:{id:45,first_name:'Fixture account',is_active:true}});
    await p.evaluate(()=>window.opening);
    await p.locator({account:'#acd-resource-menu',channel:'#chd-resource-menu',bot:'#bd-resource-menu'}[kind]).click();
    const more=p.locator('#resourceActionsMore');
    if(!await more.evaluate(el=>el.open)) await more.locator('summary').click();
    await p.locator('#resourceActions').getByRole('button',{name:'Добавить в проект',exact:true}).click();
    let list=await next();
    assert.equal(list.u.pathname,'/api/miniapp/networks');
    const dialog=p.locator('.mbg.show .modal').filter({hasText:'Добавить ресурс в проект'});
    const row=dialog.getByRole('button',{name:/Fixture network/});
    if(phase==='renewal') {
      await list.reply({error:'Expired'},401);
      list=await next();
      assert.equal(list.auth,'Bearer offline-renewed');
    }
    if(phase==='pending-list')await p.evaluate(()=>goTab('home'));
    const revisit = () => p.evaluate(()=>{
      push('s-work-center');
      back();
      if(STACK.at(-1)!=='s-accdetail') throw Error('Fixture did not return to the account');
    });
    if(phase==='cover-return') await revisit();
    await list.reply({networks:[{id:8,name:'Fixture network'}]});
    if(['pending-list','cover-return'].includes(phase)) {
      // Drain the browser task queue after the intercepted GET has settled.
      await p.evaluate(()=>new Promise(resolve=>setTimeout(resolve,500)));
      assert.equal(await dialog.count(),0);
    } else {
      await row.waitFor();
      if(['retire-open','unrelated'].includes(phase)) {
        const other=p.locator('.mbg.show .modal').filter({hasText:'Другое окно'});
        if(phase==='unrelated') {
          await p.evaluate(()=>{window.unrelatedChoice=askChoice('Другое окно',[{value:1,label:'Нейтральный вариант'}]);});
          await other.waitFor();
        }
        await p.evaluate(()=>{
          tg.initData='different-proof';
          TK='replacement-fixture-token';
          window.dispatchEvent(new Event('focus'));
        });
        await p.locator('#acd-body').getByText(/Сеанс изменился/).waitFor();
        assert.equal(await dialog.count(),0);
        assert.equal(await p.getByText('Fixture network',{exact:true}).count(),0);
        if(phase==='unrelated') {
          assert.equal(await other.count(),1);
          await other.getByRole('button',{name:'Нейтральный вариант'}).click();
          assert.equal(await p.evaluate(()=>window.unrelatedChoice),1);
        }
      }
      if(phase==='open-chooser') await p.evaluate(()=>back());
      if(phase==='proof') await p.evaluate(()=>{tg.initData='different-proof';TK='replacement-fixture-token';});
      if(await row.count())await row.click();
      if(['late-receipt','write-401'].includes(phase)){
        const post=await next();
        assert.equal(post.u.pathname,'/api/miniapp/networks/8/nodes');
        const beforeAuth=authPaths.length;
        if(phase==='late-receipt') await revisit();
        if(phase==='write-401') {
          await post.reply({error:'Не удалось добавить ресурс в проект'},401);
          await p.getByText('Вход истёк. Обновите экран и проверьте результат действия.',{exact:true}).waitFor();
        } else await post.reply({ok:true});
        await p.evaluate(()=>new Promise(resolve=>setTimeout(resolve,500)));
        if(phase==='write-401') assert.equal(authPaths.length,beforeAuth);
        assert.equal(await p.getByText('Ресурс добавлен в проект',{exact:true}).count(),0);
      }
      if(['current','renewal','legacy-channel','legacy-bot'].includes(phase)) {
        await p.getByText('Ресурс добавлен в проект',{exact:true}).waitFor();
      } else await p.evaluate(()=>new Promise(resolve=>setTimeout(resolve,300)));
    }
    assert.deepEqual(writes,['current','renewal','late-receipt','write-401','legacy-channel','legacy-bot'].includes(phase)?['/api/miniapp/networks/8/nodes']:[]);
  });
}
