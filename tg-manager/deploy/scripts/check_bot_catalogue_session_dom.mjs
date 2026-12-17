// Verify fetched bot identity before showing controls. The fixture has no live credentials.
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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'bot-catalogue-session-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    process.env.BOT_CATALOGUE_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});

const bots=(title,id,total=1)=>({bots:[{bot_id:id,bot_id_text:String(id),first_name:title,is_active:true}],total});
const list=p=>p.locator('#botList');

async function enterBots(p,next,initial) {
  await p.evaluate(()=>goTab('bots'));
  const nav=await next();
  assert.equal(nav.offset,'0');
  await nav.reply({...initial,bots:initial.bots.map(b=>({...b,fixtureEntered:true}))});
  await p.waitForFunction(()=>BOTS[0]?.fixtureEntered===true);
}


async function fixture(t,width,paired,cached) {
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,colorScheme:width===320?'dark':'light',serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(5500);
  const reads=[],writes=[],auth=[];
  const next=async()=>{
    for(let i=0;i<350&&!reads.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(reads.length,'Expected a bot catalogue GET');
    return reads.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(['/api/miniapp/auth','/api/miniapp/pair/exchange'].includes(route)){
      auth.push(route);
      return r.fulfill({json:{token:auth.length===1?'fixture-initial':'fixture-renewed'}});
    }
    if(route==='/api/miniapp/bots'&&req.method()==='GET'){
      await new Promise(resolve=>reads.push({
        offset:u.searchParams.get('offset'),sort:u.searchParams.get('sort'),auth:req.headers().authorization,
        reply:async (json,status=200)=>{await r.fulfill({status,json});resolve();},
      }));
      return;
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))writes.push(route);
      return r.fulfill({json:{ok:true,items:[],rows:[],stats:{},bots:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(({width,paired,cached})=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    if(paired)localStorage.setItem('ig_device_token','fixture-paired-device');
    if(cached)localStorage.setItem('infragram_cache_bots',JSON.stringify({ts:Date.now(),data:cached}));
    const wa={initData:paired?'':'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
      HapticFeedback:{impactOccurred:noop,selectionChanged:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },{width,paired,cached});
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,next,reads,writes,auth};
}

for(const width of [320,390]){
  for(const paired of [false,true]){
    test(`${width}px ${paired?'paired':'Telegram'}: renewed read completes, pages and survives a refresh failure`,async t=>{
      const {p,next,reads,writes,auth}=await fixture(t,width,paired);
      const first=await next();
      assert.equal(first.offset,'0');
      assert.equal(first.auth,'Bearer fixture-initial');
      await first.reply({error:'Expired'},401);
      const renewed=await next();
      assert.equal(renewed.offset,'0');
      assert.equal(renewed.auth,'Bearer fixture-renewed');
      await renewed.reply(bots('Fixture first bot',45,2));
      // Wait until the boot fetch has finished before navigating into the catalogue.
      await list(p).getByText('Fixture first bot',{exact:true}).waitFor({state:'attached'});
      await enterBots(p,next,bots('Fixture first bot',45,2));
      await list(p).getByText('Fixture first bot',{exact:true}).waitFor();
      const retryAuth=paired?'/api/miniapp/pair/exchange':'/api/miniapp/auth';
      assert.deepEqual(auth,[retryAuth,retryAuth]);

      await p.getByRole('button',{name:/Загрузить ещё/}).click();
      const more=await next();
      assert.equal(more.offset,'1');
      assert.equal(more.auth,'Bearer fixture-renewed');
      await more.reply(bots('Fixture second bot',46,2));
      await list(p).getByText('Fixture second bot',{exact:true}).waitFor();
      assert.equal(await list(p).getByText('Fixture first bot',{exact:true}).count(),1);
      assert.equal(await p.getByRole('button',{name:/Загрузить ещё/}).count(),0);

      await p.evaluate(()=>{goTab('home');goTab('bots');});
      await list(p).getByText('Fixture second bot',{exact:true}).waitFor();
      await p.evaluate(()=>{window.refreshCatalogue=loadBots();});
      const failing=await next();
      assert.equal(failing.offset,'0');
      await failing.reply({error:'Fixture failure'},500);
      await p.evaluate(()=>window.refreshCatalogue);
      await list(p).getByText('Fixture first bot',{exact:true}).waitFor();
      await list(p).getByText('Fixture second bot',{exact:true}).waitFor();
      assert.deepEqual(writes,[]);
    });
  }

  test(`${width}px: a newer legitimate catalogue refresh wins over an older read`,async t=>{
    const {p,next,reads,writes}=await fixture(t,width,false);
    const boot=await next();
    await boot.reply(bots('Initial fixture bot',45));
    await list(p).getByText('Initial fixture bot',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,bots('Initial fixture bot',45));
    await p.evaluate(()=>{window.olderCatalogue=loadBots();});
    const older=await next();
    await p.evaluate(()=>{window.newerCatalogue=loadBots();});
    const newer=await next();
    await newer.reply(bots('Current fixture bot',47));
    await p.evaluate(()=>window.newerCatalogue);
    await list(p).getByText('Current fixture bot',{exact:true}).waitFor();
    await older.reply(bots('Superseded fixture bot',46));
    await p.evaluate(()=>window.olderCatalogue);
    assert.deepEqual(await p.evaluate(()=>BOTS.map(bot=>bot.bot_id)),[47]);
    assert.equal(await list(p).getByText('Superseded fixture bot',{exact:true}).count(),0);
    assert.ok(await list(p).getByText('Current fixture bot',{exact:true}).isVisible());
    assert.deepEqual(writes,[]);
  });
  test(`${width}px: reloading first page discards a delayed page from the old list`,async t=>{
    const {p,next,reads,writes}=await fixture(t,width,false);
    const initial=bots('Fixture original page',45,2);
    await (await next()).reply(initial);
    await list(p).getByText('Fixture original page',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,initial);
    await p.evaluate(()=>{window.oldPage=loadMoreBots();});
    const delayed=await next();
    assert.equal(delayed.offset,'1');
    await p.evaluate(()=>{window.freshList=loadBots();});
    const firstPage=await next();
    assert.equal(firstPage.offset,'0');
    await firstPage.reply(bots('Fixture refreshed page',47));
    await p.evaluate(()=>window.freshList);
    await list(p).getByText('Fixture refreshed page',{exact:true}).waitFor();
    await delayed.reply(bots('Fixture obsolete page',46,2));
    await p.evaluate(()=>window.oldPage);
    assert.deepEqual(await p.evaluate(()=>BOTS.map(bot=>bot.bot_id)),[47]);
    assert.equal(await list(p).getByText('Fixture obsolete page',{exact:true}).count(),0);
    assert.equal(await p.getByRole('button',{name:/Загрузить ещё/}).count(),0);
    assert.deepEqual(writes,[]);
  });
  test(`${width}px: a failed reload restores usable paging after it cancels the old page`,async t=>{
    const {p,next,reads,writes}=await fixture(t,width,false);
    const initial=bots('Fixture retained bot',45,2);
    await (await next()).reply(initial);
    await list(p).getByText('Fixture retained bot',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,initial);
    const pager=p.getByRole('button',{name:/Загрузить ещё/});
    // A visible pager remains invokable after the older append is invalidated.
    await p.evaluate(()=>{window.invalidatedPage=loadMoreBots();});
    const oldPage=await next();
    assert.equal(oldPage.offset,'1');
    await p.evaluate(()=>{window.failedList=loadBots();});
    const failing=await next();
    assert.equal(failing.offset,'0');
    await failing.reply({error:'Fixture failure'},500);
    await p.evaluate(()=>window.failedList);
    await oldPage.reply(bots('Fixture invalidated append',46,2));
    await p.evaluate(()=>window.invalidatedPage);
    assert.deepEqual(await p.evaluate(()=>BOTS.map(bot=>bot.bot_id)),[45]);
    await list(p).getByText('Fixture retained bot',{exact:true}).waitFor();
    assert.equal(await list(p).getByText('Fixture invalidated append',{exact:true}).count(),0);
    const notice=p.locator('#toast.show .toast-x');
    if(await notice.isVisible()) await notice.click();
    await pager.click();
    const retry=await next();
    assert.equal(retry.offset,'1');
    await retry.reply(bots('Fixture retried append',46,2));
    await list(p).getByText('Fixture retried append',{exact:true}).waitFor();
    assert.deepEqual(writes,[]);
  });
  test(`${width}px: a failed sort change never mixes old offsets with the new order`,async t=>{
    const {p,next,reads,writes}=await fixture(t,width,false);
    const initial=bots('Fixture original order',45,2);
    await (await next()).reply(initial);
    await list(p).getByText('Fixture original order',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,initial);
    await p.getByRole('combobox',{name:'Сортировка списка'}).selectOption('name');
    const newSort=await next();
    assert.equal(newSort.offset,'0');
    assert.equal(newSort.sort,'name');
    await newSort.reply({error:'Fixture failure'},500);
    await p.getByText('Показан прежний порядок списка.').waitFor();
    assert.equal(await p.getByRole('button',{name:/Загрузить ещё/}).count(),0);
    await p.evaluate(()=>loadMoreBots());
    assert.deepEqual(reads,[]);
    await p.locator('#botLoadMore').getByRole('button',{name:/Повторить/}).click();
    const retry=await next();
    assert.equal(retry.offset,'0');
    assert.equal(retry.sort,'name');
    await retry.reply(bots('Fixture new order',47,2));
    await list(p).getByText('Fixture new order',{exact:true}).waitFor();
    await p.getByRole('button',{name:/Загрузить ещё/}).click();
    const nextPage=await next();
    assert.equal(nextPage.offset,'1');
    assert.equal(nextPage.sort,'name');
    await nextPage.reply(bots('Fixture new-order page 2',48,2));
    await list(p).getByText('Fixture new-order page 2',{exact:true}).waitFor();
    assert.deepEqual(writes,[]);
  });
  test(`${width}px: a cold catalogue never restores or persists an old saved list`,async t=>{
    const saved=bots('Fixture saved row',45,2);
    const {p,next,reads,writes}=await fixture(t,width,false,saved);
    await (await next()).reply({error:'Fixture offline'},500);
    await p.evaluate(()=>goTab('bots'));
    await (await next()).reply({error:'Fixture offline'},500);
    const retry=list(p).getByRole('button',{name:/Повторить/});
    await retry.waitFor();
    assert.equal(await list(p).getByText('Fixture saved row',{exact:true}).count(),0);
    assert.equal(await p.evaluate(()=>localStorage.getItem('infragram_cache_bots')),null);
    assert.equal(await p.getByRole('button',{name:/Загрузить ещё/}).count(),0);
    await p.evaluate(()=>loadMoreBots());
    assert.deepEqual(reads,[]);
    await retry.click();
    const ready=await next();
    assert.equal(ready.offset,'0');
    await ready.reply(bots('Fixture verified order',46,2));
    await list(p).getByText('Fixture verified order',{exact:true}).waitFor();
    await p.getByRole('button',{name:/Загрузить ещё/}).click();
    const second=await next();
    assert.equal(second.offset,'1');
    await second.reply(bots('Fixture verified page 2',47,2));
    await list(p).getByText('Fixture verified page 2',{exact:true}).waitFor();
    assert.equal(await p.evaluate(()=>localStorage.getItem('infragram_cache_bots')),null);
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px: bot paging keeps keyboard focus through status, retry and final page`,async t=>{
    const {p,next,reads,writes}=await fixture(t,width,false);
    const first=bots('Fixture kept bot',45,3);
    await (await next()).reply(first);
    await list(p).getByText('Fixture kept bot',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,first);
    const nextButton=p.getByRole('button',{name:/Загрузить ещё/});
    await nextButton.focus();
    await p.keyboard.press('Enter');
    const fail=await next();
    assert.equal(fail.offset,'1');
    const loading=p.locator('#botLoadMore').getByRole('status');
    await loading.getByText('Загружаем ещё…',{exact:true}).waitFor();
    assert.ok(await loading.evaluate(el=>el===document.activeElement));
    // The local lock still blocks re-entry while this page is pending.
    await p.evaluate(()=>loadMoreBots());
    assert.deepEqual(reads,[]);
    await fail.reply({error:'offline'},500);
    const retry=p.getByRole('button',{name:/Повторить загрузку/});
    await retry.waitFor();
    assert.ok(await retry.evaluate(el=>el===document.activeElement));
    await p.keyboard.press('Enter');
    const page2=await next();
    assert.equal(page2.offset,'1');
    const search=p.locator('#botSearch');
    await search.focus();
    await page2.reply(bots('Fixture second bot',46,3));
    await list(p).getByText('Fixture second bot',{exact:true}).waitFor();
    assert.ok(await search.evaluate(el=>el===document.activeElement));
    await nextButton.focus();
    await p.keyboard.press('Enter');
    const page3=await next();
    assert.equal(page3.offset,'2');
    // An exhausted page after a concurrent deletion should not strand focus.
    await page3.reply({bots:[],total:2});
    await p.waitForFunction(()=>document.activeElement?.id==='bots-title');
    assert.equal(await nextButton.count(),0);
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px: rotated proof retires mounted catalogue and delayed page`,async t=>{
    const {p,next,reads,writes}=await fixture(t,width,false);
    const initial=bots('Previous signed catalogue',45,2);
    await (await next()).reply(initial);
    await list(p).getByText('Previous signed catalogue',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,initial);
    await list(p).getByText('Previous signed catalogue',{exact:true}).waitFor();
    await p.evaluate(()=>{ window.oldProofPage=loadMoreBots(); });
    const pending=await next();
    assert.equal(pending.offset,'1');
    await p.evaluate(()=>{ tg.initData='replacement-proof'; window.dispatchEvent(new Event('focus')); });
    const hidden=await p.evaluate(()=>BOTS.length===0 && !document.getElementById('botList').textContent.includes('Previous signed catalogue'));
    await pending.reply(bots('Retired delayed page',46,2));
    await p.evaluate(()=>window.oldProofPage);
    assert.equal(hidden,true,'a known proof rotation must retire existing cards before the old response');
    assert.deepEqual(await p.evaluate(()=>BOTS),[]);
    assert.equal(await list(p).getByText('Retired delayed page',{exact:true}).count(),0);
    await p.evaluate(()=>loadBots());
    assert.deepEqual(reads,[],'do not send old bearer when it no longer matches the current proof');
    await p.evaluate(()=>{ TK='fixture-replacement'; _deviceProof=_editorProof(); window.newProofPage=loadBots(); });
    const fresh=await next();
    assert.equal(fresh.offset,'0');
    assert.equal(fresh.auth,'Bearer fixture-replacement');
    await fresh.reply(bots('New signed catalogue',47));
    await p.evaluate(()=>window.newProofPage);
    await list(p).getByText('New signed catalogue',{exact:true}).waitFor();
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  test(`${width}px: search keeps the in-flight bot page visible and does not steal focus`,async t=>{
    const {p,next,reads,writes}=await fixture(t,width,false);
    const initial=bots('Fixture Alpha',45,3);
    await (await next()).reply(initial);
    await list(p).getByText('Fixture Alpha',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,initial);
    const query=p.locator('#botSearch'), pager=p.locator('#botLoadMore');
    await pager.getByRole('button',{name:/Загрузить ещё/}).click();
    const delayed=await next();
    assert.equal(delayed.offset,'1');
    await query.fill('Beta');
    await list(p).getByText('Ничего не найдено',{exact:true}).waitFor();
    const status=pager.getByRole('status');
    assert.equal(await status.count(),1,'search replaced active page status with an inert button');
    assert.equal(await pager.getByRole('button').count(),0);
    await p.evaluate(()=>loadMoreBots());
    assert.deepEqual(reads,[]);
    await delayed.reply(bots('Fixture Beta',46,3));
    await list(p).getByText('Fixture Beta',{exact:true}).waitFor();
    assert.equal(await query.evaluate(el=>el===document.activeElement),true);
    assert.equal(await status.count(),0);
    await pager.getByRole('button',{name:/Загрузить ещё/}).click();
    const failing=await next();
    assert.equal(failing.offset,'2');
    await query.fill('Gamma');
    await list(p).getByText('Ничего не найдено',{exact:true}).waitFor();
    assert.equal(await status.count(),1);
    await failing.reply({error:'Fixture outage'},503);
    // The shared GET helper already makes two bounded transport retries.
    // Keep the same busy state through both, then require an explicit retry.
    for (let attempt=0;attempt<2;attempt++) {
      const transportRetry=await next();
      assert.equal(transportRetry.offset,'2');
      assert.equal(await status.count(),1);
      assert.equal(await pager.getByRole('button').count(),0);
      await transportRetry.reply({error:'Fixture outage'},503);
    }
    const retry=pager.getByRole('button',{name:/Повторить загрузку/});
    await retry.waitFor();
    assert.equal(await query.evaluate(el=>el===document.activeElement),true);
    const notice=p.locator('#toast.show .toast-x');
    if(await notice.isVisible()) await notice.click();
    await retry.click();
    const sameOffset=await next();
    assert.equal(sameOffset.offset,'2');
    await sameOffset.reply(bots('Fixture Gamma',47,3));
    await list(p).getByText('Fixture Gamma',{exact:true}).waitFor();
    assert.equal(await pager.getByRole('button').count(),0);
    assert.deepEqual(writes,[]);
  });
}


for(const width of [320,390])test(`${width}px discovered bot management follows its exact visible origin`,async t=>{
  const {p,next,writes}=await fixture(t,width,false);
  const ready=bots('Owned fixture bot',45);
  await(await next()).reply(ready);
  await enterBots(p,next,ready);
  const finds=[];
  await p.route('**/api/miniapp/bots/discovered?*',route=>route.fulfill({json:{
    bots:[{username:'fixture_owned_bot',connected:true}],total:1,connected:1,
  }}));
  await p.route('**/api/miniapp/find?*',route=>new Promise(resolve=>{
    const req=route.request(),q=new URL(req.url()).searchParams;
    assert.equal(req.method(),'GET');
    assert.equal(q.get('scope'),'own_bots');assert.equal(q.get('q'),'fixture_owned_bot');assert.equal(q.get('exact'),'1');
    finds.push(async(json,status=200)=>{await route.fulfill({status,json});resolve();});
  }));
  const open=async()=>{
    await p.evaluate(()=>showDiscoveredBots());
    await p.getByRole('button',{name:/Управление/}).waitFor();
  };
  await open();
  await p.evaluate(()=>{
    window.fixtureCards=[];window.fixtureToasts=[];
    openBot=id=>window.fixtureCards.push(String(id));
    toast=content=>window.fixtureToasts.push(String(content));
    const lookup=openBotByUsername;
    openBotByUsername=(...args)=>(window.fixtureFindFinished=lookup(...args));
  });
  const click=async n=>{
    await p.getByRole('button',{name:/Управление/}).click();
    for(let i=0;i<200&&finds.length<n;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(finds.length,n);
    return finds[n-1];
  };
  const response={items:[{id:'45'}],page:{total:1}};
  const late=await click(1);
  await p.evaluate(()=>back());
  await late(response);
  await p.evaluate(()=>window.fixtureFindFinished);
  assert.deepEqual(await p.evaluate(()=>window.fixtureCards),[],'Back must not open late bot');
  assert.deepEqual(await p.evaluate(()=>window.fixtureToasts),[]);
  await open();
  const staleFailure=await click(2);
  await p.evaluate(()=>back());
  await open();
  await staleFailure({error:'Fixture source unavailable'},500);
  await p.evaluate(()=>window.fixtureFindFinished);
  assert.deepEqual(await p.evaluate(()=>window.fixtureToasts),[],'reopened list must not show stale error');
  const replaced=await click(3);
  await p.evaluate(()=>{const button=document.querySelector('#foundBotsList button');button.replaceWith(button.cloneNode(true));});
  await replaced(response);
  await p.evaluate(()=>window.fixtureFindFinished);
  assert.deepEqual(await p.evaluate(()=>window.fixtureCards),[],'repainted button cannot open late bot');
  const current=await click(4);
  await current(response);
  await p.evaluate(()=>window.fixtureFindFinished);
  assert.deepEqual(await p.evaluate(()=>window.fixtureCards),['45'],'active owned exact match opens same bot');
  const proofChanged=await click(5);
  const before=await p.evaluate(()=>TK);
  await p.evaluate(()=>{tg.initData='fixture-new-proof';});
  await proofChanged(response);
  await p.evaluate(()=>window.fixtureFindFinished);
  assert.equal(await p.evaluate(()=>TK),before,'fixture changed the proof, not the bearer');
  assert.deepEqual(await p.evaluate(()=>window.fixtureCards),['45'],'same bearer with different proof cannot open late result');
  assert.deepEqual(writes,[]);
});
