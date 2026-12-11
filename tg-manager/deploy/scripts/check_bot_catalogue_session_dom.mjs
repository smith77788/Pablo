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
    const pending=await next();
    const leaked=await list(p).getByText('Fixture saved row',{exact:true}).count();
    await pending.reply({error:'Fixture offline'},500);
    assert.equal(leaked,0,'unscoped stored rows must not appear while the signed read is pending');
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
    const {p,next,writes}=await fixture(t,width,false);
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
for(const width of [320,390]){
  for(const http of [200,401])test(`${width}px proof change: a late catalogue page ${http} cannot render or renew`,async t=>{
    const {p,next,reads,auth,writes}=await fixture(t,width,false);
    await(await next()).reply(bots('Fixture owner A',45,2));
    await enterBots(p,next,bots('Fixture owner A',45,2));
    await list(p).getByText('Fixture owner A',{exact:true}).waitFor();
    await p.getByRole('button',{name:/Загрузить ещё/}).click();
    const late=await next();
    await p.evaluate(()=>{tg.initData='fixture-new-proof';});
    await late.reply(http===200?bots('Fixture retired page',46,2):{error:'Unauthorized'},http);
    await p.waitForFunction(()=>!BOT_LOADING);
    assert.equal(await list(p).getByText('Fixture retired page',{exact:true}).count(),0);
    assert.equal(await list(p).getByText('Fixture owner A',{exact:true}).count(),0);
    assert.deepEqual(reads,[]);
    assert.equal(auth.length,1);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px proof change: focus clears retained catalogue and menu before any new read`,async t=>{
    const {p,next,reads,auth,writes}=await fixture(t,width,false);
    const ready={...bots('Fixture owner A',45,2),resource_menu:true};
    await(await next()).reply(ready);
    await enterBots(p,next,ready);
    const root=list(p), dialog=p.locator('#resourceActions');
    await root.getByText('Fixture owner A',{exact:true}).waitFor();
    await root.locator('[data-resource-menu]').click();
    await dialog.waitFor();
    await p.evaluate(()=>{
      BOT_SEL.add(45);
      tg.initData='fixture-new-proof';
      window.dispatchEvent(new Event('focus'));
    });
    assert.equal(await root.getByText('Fixture owner A',{exact:true}).count(),0);
    assert.equal(await dialog.isVisible(),false);
    assert.equal(await p.evaluate(()=>BOT_SEL.size),0);
    await p.evaluate(()=>loadBots());
    assert.deepEqual(reads,[],'old token must not read under a new proof');
    assert.equal(auth.length,1);
    await p.evaluate(()=>{TK='fixture-bound-other';_deviceProof=_editorProof();window.verifiedCatalogue=loadBots();});
    const bound=await next();
    assert.equal(bound.auth,'Bearer fixture-bound-other');
    await bound.reply(bots('Fixture verified new owner',53));
    await p.evaluate(()=>window.verifiedCatalogue);
    await root.getByText('Fixture verified new owner',{exact:true}).waitFor();
    assert.equal(await root.getByText('Fixture owner A',{exact:true}).count(),0);
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) for (const retirement of ['proof','navigation','left-and-returned','none']) {
  test(`${width}px explicit bot removal confirm is bound to its originating view (${retirement})`,async t=>{
    const {p,next}=await fixture(t,width,false);
    const initial={...bots('Fixture selected bot',45),resource_menu:true};
    await(await next()).reply(initial);
    await list(p).getByText('Fixture selected bot',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,initial);
    const blocked=[];
    await p.route('**/api/miniapp/bots/bulk_delete', async route=>{
      blocked.push(route.request().postDataJSON());
      await route.fulfill({status:409,json:{error:'Synthetic test: no mutation'}});
    });
    await p.evaluate(()=>{tg.showConfirm=(_text,answer)=>{window.fixtureAnswerRemoval=answer;};});
    await p.locator('#botSelToggle').click();
    await list(p).getByText('Fixture selected bot',{exact:true}).click();
    const sel=p.locator('#botSelBar');
    await sel.getByRole('button',{name:/Действия/}).click();
    await p.locator('#resourceActionsMore summary').click();
    await p.locator('#resourceActions').getByRole('button',{name:'Убрать ботов из Infragram'}).click();
    await p.waitForFunction(()=>typeof window.fixtureAnswerRemoval==='function');
    const boundary=retirement==='none'?p.waitForResponse(r=>r.url().endsWith('/bulk_delete')&&r.status()===409):null;
    await p.evaluate(retirement=>{
      if(retirement==='proof'){tg.initData='fixture-new-proof';TK='fixture-bound-b';_deviceProof=_editorProof();}
      if(retirement==='navigation')goTab('home');
      if(retirement==='left-and-returned'){goTab('home');goTab('bots');}
      window.fixtureAnswerRemoval(true);
    },retirement);
    if(retirement==='none'){
      await boundary;
      assert.deepEqual(blocked,[{bot_ids:[45]}]);
    } else {
      await p.waitForTimeout(150);
      assert.deepEqual(blocked,[],'retired confirmation must never reach even the stopped synthetic call');
    }
  });
}

for (const width of [320,390]) test(`${width}px distinct proved views never share the same synthetic removal response`,async t=>{
  const {p,next}=await fixture(t,width,false);
  const first={...bots('Fixture old view',45),resource_menu:true};
  await(await next()).reply(first);
  await enterBots(p,next,first);
  const requests=[];
  await p.route('**/api/miniapp/bots/bulk_delete', route=>new Promise(resolve=>{
    requests.push({auth:route.request().headers().authorization, body:route.request().postDataJSON(),
      reply:async json=>{await route.fulfill({status:200,json});resolve();}});
  }));
  const select=async label=>{
    await p.locator('#botSelToggle').click();
    await list(p).getByText(label,{exact:true}).click();
  };
  const ask=async()=>{
    await p.evaluate(()=>{window.fixtureAnswerRemoval=null;tg.showConfirm=(_text,answer)=>{window.fixtureAnswerRemoval=answer;};});
    await p.locator('#botSelBar').getByRole('button',{name:/Действия/}).click();
    await p.locator('#resourceActionsMore summary').click();
    await p.locator('#resourceActions').getByRole('button',{name:'Убрать ботов из Infragram'}).click();
    await p.waitForFunction(()=>typeof window.fixtureAnswerRemoval==='function');
  };
  const waitCount=async n=>{
    for(let i=0;i<150&&requests.length<n;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(requests.length,n);
  };
  await select('Fixture old view');
  await ask();
  await p.evaluate(()=>{window.fixtureAnswerRemoval(true);window.fixtureAnswerRemoval(true);});
  await waitCount(1);
  await p.evaluate(()=>{
    tg.initData='fixture-new-proof';
    TK='fixture-bound-b'; _deviceProof=_editorProof();window.verifiedCatalogue=loadBots();
  });
  await (await next()).reply({...bots('Fixture new view',45),resource_menu:true});
  await p.evaluate(()=>window.verifiedCatalogue);
  await select('Fixture new view');
  await ask();
  await p.evaluate(()=>window.fixtureAnswerRemoval(true));
  try {
    await waitCount(2);
    assert.deepEqual(requests.map(r=>[r.auth,r.body]),[
      ['Bearer fixture-initial',{bot_ids:[45]}],['Bearer fixture-bound-b',{bot_ids:[45]}],
    ]);
  } finally {
    for(const [i,request] of requests.entries())await request.reply(i===0?{deleted:7,requested:7}:{deleted:1,requested:1});
  }
  await p.getByText(/Удалено: 1 из 1/).waitFor();
  assert.equal(await p.getByText(/Удалено: 7 из 7/).count(),0);
  await (await next()).reply(bots('Fixture refreshed view',46));
});

for (const width of [320,390]) for (const retirement of ['proof','left-and-returned','none']) {
  test(`${width}px catalogue cleanup confirmation cannot authorize a retired view (${retirement})`,async t=>{
    const {p,next}=await fixture(t,width,false);
    const initial=bots('Fixture cleanup catalogue',45);
    await(await next()).reply(initial);
    await list(p).getByText('Fixture cleanup catalogue',{exact:true}).waitFor({state:'attached'});
    await enterBots(p,next,initial);
    const seen=[];
    await p.route('**/api/miniapp/bots/cleanup_dead', async route=>{
      seen.push({body:route.request().postDataJSON(),auth:route.request().headers().authorization});
      await route.fulfill({status:409,json:{error:'Synthetic cleanup: no mutation'}});
    });
    await p.evaluate(()=>{tg.showConfirm=(_text,answer)=>{window.fixtureAnswerCleanup=answer;};});
    await p.locator('#botCleanupBtn').click();
    await p.waitForFunction(()=>typeof window.fixtureAnswerCleanup==='function');
    const boundary=retirement==='none'?
      p.waitForResponse(r=>r.url().endsWith('/cleanup_dead')&&r.status()===409):null;
    await p.evaluate(retirement=>{
      if(retirement==='proof'){tg.initData='fixture-proof-next';TK='fixture-b-bound';_deviceProof=_editorProof();}
      if(retirement==='left-and-returned'){goTab('home');goTab('bots');}
      window.fixtureAnswerCleanup(true);
    },retirement);
    if(boundary){
      await boundary;
      assert.deepEqual(seen,[{auth:'Bearer fixture-initial',body:{}}]);
    } else {
      await p.waitForTimeout(150);
      assert.deepEqual(seen,[]);
    }
  });
}

for (const width of [320,390]) test(`${width}px late cleanup receipt neither reuses nor unlocks a new proved view`,async t=>{
  const {p,next}=await fixture(t,width,false);
  const first=bots('Fixture cleanup A',45);
  await(await next()).reply(first);
  await enterBots(p,next,first);
  const requests=[];
  await p.route('**/api/miniapp/bots/cleanup_dead',route=>new Promise(resolve=>{
    requests.push({auth:route.request().headers().authorization,reply:async json=>{
      await route.fulfill({status:200,json});resolve();
    }});
  }));
  const button=p.locator('#botCleanupBtn');
  const confirm=async()=>{
    await p.evaluate(()=>{window.fixtureAnswerCleanup=null;tg.showConfirm=(_t,answer)=>{window.fixtureAnswerCleanup=answer;};});
    await button.click();
    await p.waitForFunction(()=>typeof window.fixtureAnswerCleanup==='function');
    await p.evaluate(()=>{window.fixtureAnswerCleanup(true);window.fixtureAnswerCleanup(true);});
  };
  const count=async n=>{
    for(let i=0;i<150&&requests.length<n;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(requests.length,n);
  };
  await confirm();
  await count(1);
  assert.ok(await button.isDisabled());
  await p.evaluate(()=>{
    tg.initData='fixture-proof-next';TK='fixture-b-bound';_deviceProof=_editorProof();
    window.fixtureCatalogueB=loadBots();
  });
  await (await next()).reply(bots('Fixture cleanup B',45));
  await p.evaluate(()=>window.fixtureCatalogueB);
  assert.ok(await button.isEnabled(),'old loader must not disable the new proved view');
  await confirm();
  await count(2);
  assert.deepEqual(requests.map(x=>x.auth),['Bearer fixture-initial','Bearer fixture-b-bound']);
  await requests[0].reply({checked:7,deleted:7});
  await p.waitForTimeout(100);
  assert.ok(await button.isDisabled(),'late receipt must not unlock the second request');
  assert.equal(await p.getByText(/удалено мёртвых: 7/).count(),0);
  await requests[1].reply({checked:3,deleted:2,unknown:1,changed_since_check:1});
  await p.getByText(/удалено мёртвых: 2 · не ответили: 1 · изменились за время проверки: 1/).waitFor();
  await (await next()).reply(bots('Fixture cleanup updated',46));
  await list(p).getByText('Fixture cleanup updated',{exact:true}).waitFor();
  assert.ok(await button.isEnabled());
});

for (const width of [320,390]) test(`${width}px catalogue cleanup cannot duplicate its admitted same-view request after navigation`,async t=>{
  const {p,next}=await fixture(t,width,false);
  const ready=bots('Fixture same scope cleanup',45);
  await(await next()).reply(ready);
  await enterBots(p,next,ready);
  const requests=[];
  await p.route('**/api/miniapp/bots/cleanup_dead',route=>new Promise(resolve=>{
    requests.push(async json=>{await route.fulfill({status:200,json});resolve();});
  }));
  const button=p.locator('#botCleanupBtn');
  await p.evaluate(()=>{tg.showConfirm=(_t,answer)=>{window.fixtureAnswerCleanup=answer;};});
  const confirm=async()=>{
    await p.waitForFunction(()=>typeof window.fixtureAnswerCleanup==='function');
    await p.evaluate(()=>{const cb=window.fixtureAnswerCleanup;window.fixtureAnswerCleanup=null;cb(true);});
  };
  const count=async n=>{
    for(let i=0;i<150&&requests.length<n;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(requests.length,n);
  };
  await button.click();
  await confirm();await count(1);
  await p.evaluate(()=>{goTab('home');goTab('bots');});
  await button.click();
  // In this offline fixture a broken implementation can offer a second
  // native callback. Accept it only to prove exact denied transport count.
  await p.evaluate(()=>{if(window.fixtureAnswerCleanup){
    const cb=window.fixtureAnswerCleanup;window.fixtureAnswerCleanup=null;cb(true);
  }});
  await p.waitForTimeout(100);
  await p.getByText('Дождитесь результата предыдущего действия с ботами.').waitFor();
  assert.equal(requests.length,1,'retiring the visible prompt must not retire the admitted-request latch');
  const arrived=p.waitForResponse(r=>r.url().endsWith('/cleanup_dead'));
  await requests[0]({checked:4});
  await arrived;
  await p.waitForTimeout(40);
  assert.equal(await p.getByText(/Проверено: 4/).count(),0);
  await button.click();
  await confirm(); await count(2);
  await requests[1]({checked:2,deleted:1});
  await p.getByText(/Проверено: 2 · удалено мёртвых: 1/).waitFor();
  await (await next()).reply(ready);
  await p.waitForFunction(()=>!document.getElementById('botCleanupBtn')?.disabled);
});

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

for(const width of [320,390])test(`${width}px bot funnel screen rejects stale data and controls`,async t=>{
  const {p,next,writes}=await fixture(t,width,false);
  const ready=bots('Fixture catalogue',45);
  await(await next()).reply(ready);
  await enterBots(p,next,ready);
  const held=[];
  await p.route('**/api/miniapp/bot/*/funnels',route=>new Promise(resolve=>{
    const req=route.request(),id=new URL(req.url()).pathname.split('/').at(-2);
    assert.equal(req.method(),'GET');
    held.push([id,async(json,status=200)=>{await route.fulfill({json,status});resolve();}]);
  }));
  async function open(id,n){
    await p.evaluate(id=>{CUR_BOT={id,name:'Owner bot '+id};window.fixtureFunnelRead=openBotFunnels(id,CUR_BOT.name);},id);
    return get(id,n);
  }
  async function get(id,n){
    for(let i=0;i<300&&held.length<n;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(held.length,n);assert.equal(held[n-1][0],String(id));
    return held[n-1][1];
  }
  const item=(name,id)=>({funnels:[{id,name,is_active:true}]});
  const list=p.locator('#bfList');
  const late=await open(11,1), current=await open(22,2);
  await current(item('Fixture Beta only',32));
  await list.getByText('Fixture Beta only',{exact:true}).waitFor();
  await late(item('Fixture stale Alpha',31));
  await p.waitForTimeout(40);
  assert.equal(await list.getByText('Fixture stale Alpha').count(),0);
  assert.equal(await list.getByText('Fixture Beta only').count(),1);
  const lateError=await open(11,3), second=await open(22,4);
  await second(item('Fixture Beta renewed',32));
  await list.getByText('Fixture Beta renewed',{exact:true}).waitFor();
  await lateError({error:'Fixture unavailable'},403);
  await p.waitForTimeout(40);
  await list.getByText('Fixture Beta renewed',{exact:true}).waitFor();
  assert.equal(await list.getByRole('button',{name:'Повторить',exact:true}).count(),0);
  const fail=await open(22,5);
  await fail({error:'Fixture unavailable'},403);
  await list.getByRole('button',{name:'Повторить',exact:true}).click();
  await(await get(22,6))(item('Fixture Beta retried',32));
  await list.getByText('Fixture Beta retried',{exact:true}).waitFor();
  const created=[];
  await p.route('**/api/miniapp/bot/*/funnel',route=>new Promise(resolve=>{
    const req=route.request();
    assert.equal(req.method(),'POST');
    assert.equal(new URL(req.url()).pathname,'/api/miniapp/bot/22/funnel');
    assert.equal(req.postDataJSON().name,'Synthetic funnel');
    created.push(async()=>{await route.fulfill({json:{ok:true,funnel_id:32}});resolve();});
  }));
  const submit=async n=>{
    await p.locator('#s-botfunnels .hdr-meta button').click();
    await p.locator('#fnName').fill('Synthetic funnel');
    await p.locator('#fnMsg').fill('Test fixture only');
    await p.evaluate(()=>{window.fixtureSavedFunnel=saveFunnel();saveFunnel();});
    for(let i=0;i<300&&created.length<n;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(created.length,n);
    return created[n-1];
  };
  const lateSave=await submit(1);
  await p.evaluate(()=>closeFunnelModal());
  await p.locator('#s-botfunnels .hdr-meta button').click();
  await p.locator('#fnName').fill('Synthetic funnel');
  await p.locator('#fnMsg').fill('Test fixture only');
  await p.evaluate(()=>saveFunnel());
  await p.locator('#fnErr').getByText(/Дождитесь ответа/).waitFor();
  assert.equal(created.length,1,'same bot and proof cannot duplicate a pending create after modal reopen');
  await(await open(11,7))(item('Fixture Alpha while save resolves',31));
  await list.getByText('Fixture Alpha while save resolves',{exact:true}).waitFor();
  await lateSave();
  await p.evaluate(()=>window.fixtureSavedFunnel);
  assert.equal(held.length,7,'saved old view does not request a repaint');
  await list.getByText('Fixture Alpha while save resolves',{exact:true}).waitFor();
  await(await open(22,8))(item('Fixture Beta ready for create',32));
  await list.getByText('Fixture Beta ready for create',{exact:true}).waitFor();
  const save=await submit(2);
  await save();
  await(await get(22,9))(item('Fixture Beta retried',32));
  await p.evaluate(()=>window.fixtureSavedFunnel);
  await list.getByText('Fixture Beta retried',{exact:true}).waitFor();
  await p.evaluate(()=>{
    window.fixtureFunnelActions=[];
    openFunnelDetail=(...args)=>{window.fixtureFunnelActions.push(args);push('s-funneldetail');};
    toggleFunnel=(...args)=>window.fixtureFunnelActions.push(args);
    openFunnelModal=()=>window.fixtureFunnelActions.push('create');
  });
  await list.getByText('Fixture Beta retried',{exact:true}).click();
  await p.locator('#s-funneldetail.show').waitFor();
  await p.evaluate(()=>back());
  await list.getByRole('switch',{name:'Активность воронки'}).click();
  const admitted=await p.evaluate(()=>window.fixtureFunnelActions.map((a,i)=>i===0?a:a[0]));
  assert.deepEqual(admitted,[[32,'Fixture Beta retried'],32],'Back preserves controls of the current owned list');
  const emptyOwned=await open(22,10);
  await emptyOwned({funnels:[]});
  const emptyCreate=list.getByRole('button',{name:'Создать воронку',exact:true});
  const staleCreate=await emptyCreate.elementHandle();
  await p.evaluate(()=>modernizeChrome(document.getElementById('bfList')));
  await emptyCreate.click();
  assert.equal(await p.evaluate(()=>window.fixtureFunnelActions.at(-1)),'create');
  const emptyOther=await open(11,11);
  await p.evaluate(()=>{CUR_BOT={id:22,name:'Owner bot 22'};});
  await emptyOther({funnels:[]});
  await list.getByText('Нет воронок',{exact:true}).waitFor();
  assert.equal(await emptyCreate.count(),0,'mismatched bot does not get a create CTA');
  await p.evaluate(()=>{window.fixtureFunnelActions=[];});
  await staleCreate.evaluate(btn=>btn.click());
  await p.evaluate(()=>document.querySelector('#s-botfunnels .hdr-meta button').click());
  assert.deepEqual(await p.evaluate(()=>window.fixtureFunnelActions),[],'neither stale CTA nor mismatched header opens a modal');
  await(await open(22,12))(item('Fixture Beta retried',32));
  await list.getByText('Fixture Beta retried',{exact:true}).waitFor();
  assert.equal(await p.locator('#s-botfunnels .hdr-meta button').isEnabled(),true);
  await staleCreate.evaluate(btn=>clickBotFunnelCreate(btn));
  assert.deepEqual(await p.evaluate(()=>window.fixtureFunnelActions),[],'detached CTA is denied even with an eligible fresh header');
  await list.getByText('Fixture Beta retried',{exact:true}).click();
  await p.locator('#s-funneldetail.show').waitFor();
  await p.evaluate(()=>{
    window.fixtureFunnelActions=[];
    tg.initData='fixture-replaced-funnel-proof';
    back();
  });
  await list.getByText(/Сеанс изменился/).waitFor();
  assert.equal(await list.getByText('Fixture Beta retried').count(),0);
  await p.evaluate(()=>document.querySelector('#s-botfunnels .hdr-meta button').click());
  assert.deepEqual(await p.evaluate(()=>window.fixtureFunnelActions),[]);
  assert.deepEqual(writes,[]);
});
