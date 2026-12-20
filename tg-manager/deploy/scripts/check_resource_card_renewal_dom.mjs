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
      const token=++authCount===1?'offline-owner':authCount===2?'offline-renewed':'offline-renewed-'+authCount;
      if(authCount===2 && variant==='during-renewal-replacement'){
        await new Promise(resolve=>{renewReply=async ()=>{
          await r.fulfill({json:{token}});
          resolve();
        };});
      } else await r.fulfill({json:{token}});
      return;
    }
    if(variant==='mismatch-before-open' && ['/api/miniapp/account/45','/api/miniapp/account/45/ban_risk'].includes(route)){
      requests.push({u});
      return r.fulfill({json:{account:{id:45,first_name:'Previous synthetic account'}}});
    }
    if((variant==='risk-shape' && route==='/api/miniapp/account/45/ban_risk')||route==='/api/miniapp/catalog_counters'||/^\/api\/miniapp\/(?:channel|bot|account)\/-?[0-9]+(?:\/channels)?$/.test(route)) {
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


for(const width of [320,390]) {
  test(width+' account channel list keeps the newer visible account',{timeout:15000},async t=>{
    const {p,next,writes,requests}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.priorOpening=openAccountChannels(11);});
    const prior=await next();
    assert.equal(prior.u.pathname,'/api/miniapp/account/11/channels');
    await p.evaluate(()=>{back();window.opening=openAccountChannels(22);});
    const current=await next();
    assert.equal(current.u.pathname,'/api/miniapp/account/22/channels');
    const wide='-9223372036854775808';
    await current.reply({channels:[
      {channel_id_text:wide,channel_id:Number(wide),title:'Current channel',type:'channel',member_count:3},
      {channel_id:9007199254740992,title:'Channel without exact ID',type:'group',member_count:1},
    ],total:501});
    await p.evaluate(()=>window.opening);
    await prior.reply({channels:[{channel_id:154,title:'Previous channel',type:'channel',member_count:5}],total:1});
    await p.evaluate(()=>window.priorOpening);
    const list=p.locator('#acchanList'), card=list.getByRole('button',{name:/Current channel/});
    assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
    assert.equal(await list.getByText('Previous channel',{exact:true}).count(),0);
    assert.equal(await card.count(),1);
    assert.equal(await list.getByText('Нет точного ID',{exact:true}).count(),1);
    assert.equal(await list.getByText(/Показаны 2 из 501/).count(),1);
    await card.focus();await p.keyboard.press('Enter');
    const opened=await next();
    assert.equal(opened.u.pathname,'/api/miniapp/channel/'+wide);
    await opened.reply({channel:{channel_id:Number(wide),channel_id_text:wide,title:'Current channel',type:'channel',role:'owner'}});
    await p.locator('#s-chdetail.show').waitFor();
    await p.evaluate(()=>back());
    assert.equal(await card.count(),1);
    assert.deepEqual(writes,[]);assert.deepEqual(requests,[]);
  });

  test(width+' account channel list refuses stale session and retries current failure',{timeout:15000},async t=>{
    const {p,next,writes,requests}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.opening=openAccountChannels(11);});
    const stale=await next();
    await p.evaluate(()=>{TK='replacement-fixture-token';});
    await stale.reply({channels:[{channel_id:144,title:'Prior session channel',type:'channel'}],total:1});
    await p.evaluate(()=>window.opening);
    const list=p.locator('#acchanList');
    assert.equal(await list.getByText('Prior session channel',{exact:true}).count(),0);
    assert.equal(await list.locator('.spin-wrap').count(),0);
    assert.equal(await list.getByRole('button',{name:/Назад/}).count(),1);

    await p.evaluate(()=>{back();window.opening=openAccountChannels(22);});
    const broken=await next();
    await broken.reply({error:'Не удалось прочитать список'},422);
    await p.evaluate(()=>window.opening);
    assert.equal(await list.getByText('У аккаунта нет каналов/чатов',{exact:true}).count(),0);
    await list.getByRole('button',{name:/Повторить/}).click();
    const retry=await next();
    assert.equal(retry.u.pathname,'/api/miniapp/account/22/channels');
    assert.equal(retry.auth,'Bearer replacement-fixture-token');
    await retry.reply({channels:[],total:0});
    await list.getByText('У аккаунта нет каналов/чатов',{exact:true}).waitFor();
    assert.deepEqual(writes,[]);assert.deepEqual(requests,[]);
  });
}


for (const width of [320,390]) {
  test(width+' catalog counters retire an unconfirmed number',{timeout:20000},async t=>{
    const {p,next,writes}=await fixture(t,width,'normal');
    await p.locator('#t-more').click();
    const tile=p.locator('#m-bots-cnt');
    const notices=p.locator('#m-notif-cnt');
    const seed=await next();
    await seed.reply({counters:{bots:{total:5},notif:{unread:3}}});
    await p.waitForFunction(()=>document.querySelector('#m-bots-cnt').textContent==='5 ботов');
    await p.evaluate(()=>{window.beforePartial=loadCatalogCounters(true);});
    const old=await next();
    await p.evaluate(()=>{window.partial=loadCatalogCounters(true);});
    const partial=await next();
    await partial.reply({counters:{notif:{unread:0}}});
    await p.evaluate(()=>window.partial);
    assert.equal(await tile.textContent(),'');
    assert.equal(await notices.textContent(),'всё прочитано');
    await old.reply({counters:{bots:{total:9},notif:{unread:6}}});
    await p.evaluate(()=>window.beforePartial);
    assert.equal(await tile.textContent(),'');
    assert.equal(await notices.textContent(),'всё прочитано');
    await p.evaluate(()=>{window.zero=loadCatalogCounters(true);});
    const zero=await next();
    await zero.reply({counters:{bots:{total:0}}});
    await p.evaluate(()=>window.zero);
    assert.equal(await tile.textContent(),'ботов нет');
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  test(width+' account channel list retires rendered rows after proof replacement',{timeout:15000},async t=>{
    const {p,next,writes,requests}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.opening=openAccountChannels(22);});
    const current=await next();
    await current.reply({channels:[{channel_id_text:'551',title:'Private fixture channel',type:'channel'}],total:1});
    await p.evaluate(()=>window.opening);
    const list=p.locator('#acchanList');
    const row=list.getByRole('button',{name:/Private fixture channel/});
    assert.equal(await row.count(),1);
    await p.evaluate(()=>{window.retiredChannelRow=document.querySelector('#acchanList [data-account-channel]');window.dispatchEvent(new Event('focus'));});
    assert.equal(await row.count(),1,'same scope must preserve a visible list');
    await p.evaluate(()=>{Telegram.WebApp.initData='different-proof';window.dispatchEvent(new Event('focus'));});
    assert.equal(await row.count(),0,'older private rows must leave the DOM on a scope change');
    assert.equal(await list.getByText(/Сеанс изменился/).count(),1);
    await p.evaluate(()=>window.retiredChannelRow.click());
    assert.deepEqual(requests,[]); assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  test(width+' account channel list refuses an obsolete toolbar confirmation',{timeout:15000},async t=>{
    const {p,next,writes}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.opening=openAccountChannels(22);});
    await (await next()).reply({channels:[],total:0});
    await p.evaluate(()=>window.opening);
    await p.evaluate(()=>{askConfirm=()=>new Promise(resolve=>{window.resolveChannelConfirmation=resolve;});});
    const scan=p.locator('#s-accchannels').getByRole('button',{name:/Скан ресурсов/});
    await scan.click();
    await p.waitForFunction(()=>typeof window.resolveChannelConfirmation==='function');
    await p.evaluate(async()=>{
      Telegram.WebApp.initData='other-fixture';
      _editorAuth();
      window.resolveChannelConfirmation(true);
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    });
    assert.deepEqual(writes,[],'confirmation from a retired view cannot admit a request');
    assert.equal(await scan.count(),0,'actions from a replaced account session must not be visible');
  });
}


test('account channel list does not use an obsolete operation receipt',{timeout:5000},async()=>{
  const actions=fs.readFileSync(path.join(root,'mini_app/screens/accounts_list.js'),'utf8');
  const action=actions.slice(actions.indexOf('async function accAction'),actions.indexOf('async function checkAccount'));
  const editorScope={}, messages=[], polls=[], apiCalls=[];
  let active=true, complete, notifyEntry;
  const entered=new Promise(resolve=>notifyEntry=resolve);
  const scope={editorScope,editorActive:()=>active};
  const accAction=runInNewContext(action+'\naccAction',{
    askConfirm:async()=>true, _editorAuth:()=>editorScope, _API_INFLIGHT:new Map(),
    api:(url,opts)=>{apiCalls.push([url,opts.editorScope]);return new Promise(resolve=>{complete=resolve;notifyEntry();});},
    toast:value=>messages.push(value), pollOpResult:(...args)=>polls.push(args),
  });
  const pending=accAction(22,'scan','Synthetic confirmation',scope);
  await entered;
  assert.deepEqual(apiCalls,[['/api/miniapp/account/22/action/scan',editorScope]]);
  active=false;
  complete({op_id:771});
  await pending;
  assert.deepEqual(messages,[]); assert.deepEqual(polls,[]);
});

test('account channel list stops reading an operation after scope retirement',async()=>{
  // pollOpResult lives in screens/app_operations.js; take the whole
  // top-level function (it ends at the first line that is just `}`).
  const html=fs.readFileSync(path.join(root,'mini_app/screens/app_operations.js'),'utf8');
  const i=html.indexOf('async function pollOpResult(');
  assert.ok(i>=0,'pollOpResult not found');
  const source=html.slice(i,html.indexOf('\n}\n',i)+2);
  const editorScope={}, messages=[], requests=[];
  let active=true;
  const scope={editorScope,editorActive:()=>active};
  const poll=runInNewContext(source+'\npollOpResult',{
    setTimeout:fn=>fn(), _editorAuth:()=>editorScope, toast:msg=>messages.push(msg),
    api:async(url,opts)=>{
      requests.push([url,opts.editorScope]);
      active=false;
      return {operation_id:'771',status:'done',lifecycle:'done',summary:'Older synthetic result'};
    },
  });
  await poll('771','Synthetic',undefined,scope);
  assert.deepEqual(requests,[['/api/miniapp/operation/771',editorScope]]);
  assert.deepEqual(messages,[]);
  await poll('771','Synthetic',undefined,scope);
  assert.equal(requests.length,1);
});

for (const width of [320,390]) {
  test(width+' account channel actions wait for an authorized readable catalogue',{timeout:15000},async t=>{
    const {p,next,writes,requests}=await fixture(t,width,'normal');
    const screen=p.locator('#s-accchannels'), tools=p.locator('#acchanTools');
    const channelList=p.locator('#acchanList');
    await p.evaluate(()=>{window.fixtureAccountConfirms=0;askConfirm=async()=>{window.fixtureAccountConfirms++;return false;};});
    const open=async id=>{
      await p.evaluate(id=>{window.opening=openAccountChannels(id);},id);
      const req=await next();
      assert.equal(req.u.pathname,`/api/miniapp/account/${id}/channels`);
      await tools.waitFor({state:'hidden',timeout:1200});
      const confirmations=await p.evaluate(()=>window.fixtureAccountConfirms);
      await tools.evaluate(node=>node.querySelector('[data-account-channel-scan]').click());
      assert.equal(await p.evaluate(()=>window.fixtureAccountConfirms),confirmations);
      assert.equal(await channelList.getByRole('status',{name:'Загрузка каналов и чатов'}).count(),1);
      return req;
    };
    await (await open(22)).reply({error:'Доступ недоступен'},403);
    await p.evaluate(()=>window.opening);
    assert.equal(await tools.isVisible(),false);
    const retry=channelList.getByRole('button',{name:/Повторить/});
    await retry.click();
    const invalid=await next();
    assert.equal(invalid.u.pathname,'/api/miniapp/account/22/channels');
    await invalid.reply({channels:[],total:1});
    await retry.waitFor();
    assert.equal(await tools.isVisible(),false);
    await retry.click();
    await (await next()).reply({channels:[],total:0});
    await screen.getByText('У аккаунта нет каналов/чатов',{exact:true}).waitFor();
    await tools.waitFor();
    await tools.getByRole('button',{name:/Скан ресурсов/}).click();
    assert.equal(await p.evaluate(()=>window.fixtureAccountConfirms),1);
    const different=await open(23);
    await different.reply({channels:[{channel_id_text:'950',title:'Other synthetic resource',type:'channel'}],total:1});
    await p.evaluate(()=>window.opening);
    await tools.waitFor();
    assert.equal(await channelList.getByRole('button',{name:/Other synthetic resource/}).count(),1);
    assert.deepEqual(writes,[]);assert.deepEqual(requests,[]);
  });
}


for (const width of [320,390]) {
  test(width+' account channel list requires an attested credential then accepts renewal',{timeout:15000},async t=>{
    const {p,next,writes,requests,authPaths}=await fixture(t,width,'normal');
    const list=p.locator('#acchanList'),tools=p.locator('#acchanTools');
    await p.evaluate(async()=>{
      Telegram.WebApp.initData='replacement-fixture';
      await openAccountChannels(22);
    });
    assert.equal(await list.getByText(/Сеанс изменился/).count(),1);
    assert.equal(await tools.isVisible(),false);
    assert.deepEqual(requests,[],'a stale bearer must not make a protected request');
    await p.evaluate(async()=>{await _reAuth();window.opening=openAccountChannels(22);});
    const current=await next();
    assert.equal(current.auth,'Bearer offline-renewed');
    await current.reply({error:'Expired'},401);
    const renewed=await next();
    assert.equal(renewed.u.pathname,current.u.pathname);
    assert.equal(renewed.auth,'Bearer offline-renewed-3');
    await renewed.reply({channels:[],total:0});
    await p.evaluate(()=>window.opening);
    assert.equal(authPaths.length,3);
    assert.equal(await list.getByText('У аккаунта нет каналов/чатов',{exact:true}).count(),1);
    assert.equal(await tools.isVisible(),true);
    assert.deepEqual(writes,[]);
  });
}

test('scoped account scan never joins an older pending receipt',async()=>{
  const actions=fs.readFileSync(path.join(root,'mini_app/screens/accounts_list.js'),'utf8');
  const action=actions.slice(actions.indexOf('async function accAction'),actions.indexOf('async function checkAccount'));
  const scope={},messages=[],calls=[],polls=[];
  const scanPath='/api/miniapp/account/22/action/scan';
  const previous=new Map([['POST '+scanPath+' ',Promise.resolve({op_id:901})]]);
  const run=runInNewContext(action+'\naccAction',{
    askConfirm:async()=>true,_editorAuth:()=>scope,_API_INFLIGHT:previous,
    api:async url=>{calls.push(url);return {op_id:902};},
    toast:v=>messages.push(v),pollOpResult:id=>polls.push(id),
  });
  const ctx={editorScope:scope,editorActive:()=>true};
  await run(22,'scan','Synthetic confirmation',ctx);
  assert.deepEqual(calls,[]);assert.deepEqual(polls,[]);
  assert.ok(messages.every(m=>!m.includes('901')));
  previous.clear();
  await run(22,'scan','Synthetic confirmation',ctx);
  assert.deepEqual(calls,[scanPath]);assert.deepEqual(polls,[902]);
});


for (const width of [320,390]) {
  test(width+' account risk accepts a complete receipt only',{timeout:20000},async t=>{
    const {p,next,writes,requests}=await fixture(t,width,'risk-shape');
    const risk=p.locator('#acdBanRisk');
    const normal={account_id:45,failed:false,risk_score:0,risk_label:'Низкий риск',reasons:[]};
    for (const [receipt,expected] of [
      [normal, 'Низкий риск · 0/100'],
      [{...normal,risk_score:0.4}, 'это не «риск низкий»'],
      [{...normal,risk_label:'  '}, 'это не «риск низкий»'],
      [{...normal,risk_label:null}, 'это не «риск низкий»'],
      [{...normal,account_id:46}, 'это не «риск низкий»'],
      [{...normal,risk_score:16,risk_label:'Низкий риск'}, 'Низкий риск · 16/100'],
    ]) {
      await p.evaluate(()=>{window.opening=openAccount('45');});
      const card=await next();
      assert.equal(card.u.pathname,'/api/miniapp/account/45');
      assert.equal(card.auth,'Bearer offline-owner');
      await card.reply({account:{id:45,first_name:'Synthetic account',is_active:true}});
      const score=await next();
      assert.equal(score.u.pathname,'/api/miniapp/account/45/ban_risk');
      assert.equal(score.auth,'Bearer offline-owner');
      await score.reply(receipt);
      await risk.getByText(expected,{exact:false}).waitFor({timeout:1800});
      if (expected.startsWith('это')) assert.doesNotMatch(await risk.textContent(), /\/100/);
    }
    assert.deepEqual(writes,[]);assert.deepEqual(requests,[]);
  });
}


for (const width of [320,390]) for (const mode of ['return','owned-menu','unrelated-menu']) {
  test(width+' account settled card '+mode,{timeout:15000},async t=>{
    const {p,next,writes,requests}=await fixture(t,width,'normal');
    const secret='Previous account fixture';
    await p.evaluate(()=>{window.opening=openAccount(45);});
    const req=await next();
    await req.reply({account:{id:45,first_name:secret,username:'fixture_private',is_active:true}});
    await p.evaluate(()=>window.opening);
    const card=p.locator('#s-accdetail');
    const trigger=card.locator('#acd-resource-menu');
    const menu=p.locator('#resourceActions');
    assert.match(await card.innerText(),/Previous account fixture/);
    assert.equal(await p.evaluate(()=>window._accDetail?.id),45);
    assert.equal(await p.evaluate(()=>prepareResourceCardMenu.length),3);
    if(mode==='return'){
      const focus=await p.evaluate(async()=>{
        let events=0;
        window.addEventListener('focus',()=>events++);
        push('s-settings');back();
        await new Promise(r=>requestAnimationFrame(r));
        if(window._accDetail?.id!==45)throw Error('same proof cleared the card');
        push('s-settings');
        if(document.getElementById('s-accdetail').classList.contains('show'))throw Error('not covered');
        tg.initData='changed-synthetic-proof';
        back();
        await new Promise(r=>requestAnimationFrame(r));
        return events;
      });
      assert.equal(focus,0);
      await card.locator('#acd-body').getByText(/Сеанс изменился/).waitFor({timeout:1500});
    }else if(mode==='owned-menu'){
      await trigger.click();
      assert.match(await menu.innerText(),/Previous account fixture/);
      const copies=await p.evaluate(async()=>{
        const copied=[];
        window.copyText=s=>copied.push(s);
        const dialog=document.getElementById('resourceActions');
        const obsolete=[...dialog.querySelectorAll('button')].find(b=>b.textContent==='Копировать ссылку');
        if(!obsolete)throw Error('missing account link action');
        tg.initData='changed-synthetic-proof';
        // This click is in the same task, before window-focus/observer cleanup.
        obsolete.click();
        window.dispatchEvent(new Event('focus'));
        await new Promise(r=>requestAnimationFrame(r));
        return copied;
      });
      assert.deepEqual(copies,[]);
      assert.equal(await menu.evaluate(d=>d.open),false);
      assert.equal(await menu.locator('#resourceActionsTitle').textContent(),'');
      assert.equal(await menu.locator('#resourceActionsPrimary button,#resourceActionsSecondary button').count(),0);
    }else{
      await p.evaluate(()=>{
        showResourceActions('Other dialog fixture',{primary:[['Leave me in place',()=>{}]],secondary:[]});
        tg.initData='changed-synthetic-proof';
        window.dispatchEvent(new Event('focus'));
      });
      assert.equal(await menu.evaluate(d=>d.open),true);
      assert.match(await menu.innerText(),/Other dialog fixture/);
    }
    assert.doesNotMatch(await card.innerText(),/Previous account fixture|fixture_private/);
    assert.equal(await p.evaluate(()=>window._accDetail),null);
    assert.equal(await trigger.evaluate(b=>b.hidden && b.onclick===null),true);
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  test(width+' account settled card unaccepted-proof',{timeout:15000},async t=>{
    const {p,writes,requests}=await fixture(t,width,'mismatch-before-open');
    await p.evaluate(async()=>{
      tg.initData='new-unaccepted-synthetic-proof';
      await openAccount(45);
    });
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
    await p.locator('#acd-body').getByText(/Сеанс изменился/).waitFor({timeout:1500});
    assert.equal(await p.locator('#acd-resource-menu').evaluate(b=>b.hidden&&b.onclick===null),true);
  });
}
for (const width of [320,390]) {
  test(width+' account settled card inline-proof',{timeout:15000},async t=>{
    const {p,next,writes,authPaths}=await fixture(t,width,'normal');
    await p.evaluate(()=>{window.opening=openAccount('45');});
    const req=await next();
    assert.equal(req.u.pathname,'/api/miniapp/account/45');
    await req.reply({account:{id:45,first_name:'Synthetic',username:'fixture_user',is_active:true}});
    await p.evaluate(()=>window.opening);
    const counts=await p.evaluate(async()=>{
      const button=document.querySelector('#acd-body .profile-sub');
      if(!button) throw Error('Missing synthetic profile link');
      const parent=button.parentNode, counts=[];
      let called=0;
      window.openTgUser=()=>called++;
      button.click(); counts.push(called);
      await _reAuth();
      button.click(); counts.push(called);
      button.remove();
      button.click(); counts.push(called);
      parent.append(button);
      button.click(); counts.push(called);
      tg.initData='fresh-proof-different';
      // Same task: still mounted when clicked, before any observer can clear it.
      button.click(); counts.push(called);
      return counts;
    });
    assert.deepEqual(counts,[1,2,2,3,3],'only the connected current card can invoke its action');
    assert.deepEqual(authPaths,['/api/miniapp/auth','/api/miniapp/auth']);
    assert.deepEqual(writes,[]);
  });
}
