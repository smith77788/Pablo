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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'channel-catalog-race-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.CHANNEL_CATALOG_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,shortcuts=false) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[];
  const requests=[];
  const statusReads=[];
  let metaId=70;
  async function nextStatus(){
    for(let i=0;i<220&&!statusReads.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(statusReads.length,'Expected status request');
    return statusReads.shift();
  }
  const next = async (steps=200) => {
    for(let i=0; i<steps && !requests.length; i++) await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected a catalogue request');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-owner'}});
    if(route==='/api/miniapp/channels') {
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>requests.push({u,reply:async (channels,total=channels.length,status=200,extra={})=>{
        await r.fulfill({status,json:status===503?{error:'Каталог каналов временно недоступен'}:{channels,total,detail:'Тестовый сбой',counts:{all:8,channel:4,group:4},...extra}});
        resolve();
      }}));
      return;
    }
    if(shortcuts&&route==='/api/miniapp/channels/reclassify'){
      assert.equal(req.method(),'POST');assert.deepEqual(req.postDataJSON(),{prune:false});
      writes.push(route);return r.fulfill({json:{accounts:1,op_id:++metaId}});
    }
    if(shortcuts&&/^\/api\/miniapp\/operation\/7[1-9]$/.test(route)){
      const id=route.split('/').at(-1);
      await new Promise(resolve=>statusReads.push({reply:async (state='done')=>{
        await r.fulfill({json:{id:Number(id),operation_id:id,status:state,lifecycle:state,summary:'Проверка завершена'}});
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
  await p.addInitScript(width=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    if (width < 0) {
      const timer=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>timer(fn,ms===2500?20:ms,...args);
    }
    width=Math.abs(width);
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },shortcuts?-width:width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,writes,next,requests,nextStatus};
}

const row=(id,title,type='channel')=>({channel_id:id,title,type,role:'owner'});
const names=p=>p.locator('#chList .li-name').allTextContents();
const spin=p=>p.locator('#chList .spin');
async function flush(p) {
  // Promise settlement and redraw are in the same continuation; observe a
  // subsequent animation frame (two to include the prior frame's paint).
  await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
}
for(const width of [320,390]) test(`${width}px: older first page cannot replace the newer filter`,async t=>{
  const {p,next,writes}=await fixture(t,width);
  await p.evaluate(()=>{openChannels();});
  const older=await next();
  await p.evaluate(()=>filterChannels('group'));
  const newer=await next();
  assert.equal(newer.u.searchParams.get('kind'),'group');
  await newer.reply([row(-201,'Current group','supergroup')]);
  await p.getByText('Current group',{exact:true}).waitFor();
  const responded=p.waitForResponse(r=>r.url()===older.u.href);
  await older.reply([row(-101,'Outdated channel')]);
  await responded;await flush(p);
  assert.deepEqual(await names(p),['Current group']);
  assert.equal(await p.locator('#chFilterChips [aria-pressed=true]').textContent(),'Группы 4');
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.deepEqual(writes,[]);
});
test('search invalidates the previous response before its debounce finishes, including an empty result',async t=>{
  const {p,next}=await fixture(t,390);
  await p.evaluate(()=>{openChannels();});
  const old=await next();
  await p.locator('#chSearch').fill('NO MATCH');
  const responded=p.waitForResponse(r=>r.url()===old.u.href);
  await old.reply([row(-101,'Outdated channel')]);
  await responded;await flush(p);
  assert.deepEqual(await names(p),[]);
  await spin(p).waitFor();
  const search=await next();
  assert.equal(search.u.searchParams.get('search'),'no match');
  await search.reply([]);
  await p.locator('#chList').getByText('Ничего не найдено',{exact:true}).waitFor();
  assert.equal(await p.locator('#chLoadMore button').count(),0);
});
test('failed old paging and whole-slice selection never affect a newer filter; current failure remains retryable',async t=>{
  const {p,next,writes}=await fixture(t,320);
  await p.evaluate(()=>{openChannels();});
  await (await next()).reply([row(-101,'Original channel')],3);
  await p.getByText('Original channel',{exact:true}).waitFor();
  await p.locator('#chSelToggle').click();
  await p.locator('#chSelBar').getByText('Весь срез',{exact:true}).click();
  const oldPage=await next();
  assert.equal(oldPage.u.searchParams.get('offset'),'1');
  await p.evaluate(()=>filterChannels('group'));
  await (await next()).reply([row(-201,'Current group','supergroup')],2);
  await p.getByText('Current group',{exact:true}).waitFor();
  await p.locator('#chLoadMore button').click();
  const newPage=await next();
  const responded=p.waitForResponse(r=>r.url()===oldPage.u.href);
  await oldPage.reply([],0,500);
  await responded;await flush(p);
  assert.equal(await p.locator('#chLoadMore .spin').count(),1);
  assert.equal(await p.locator('#chSelCount').textContent(),'Выбрано: 0');
  await newPage.reply([],0,500);
  await p.getByRole('button',{name:/Повторить загрузку/}).click();
  await (await next()).reply([row(-202,'Next group','supergroup')],2);
  await p.getByText('Next group',{exact:true}).waitFor();
  assert.deepEqual(await names(p),['Current group','Next group']);
  await p.locator('#chSelBar').getByText('Весь срез',{exact:true}).click();
  assert.equal(await p.locator('#chSelCount').textContent(),'Выбрано: 2');
  assert.deepEqual(writes,[]);
});
test('clearing selection while paging stays cleared after the response',async t=>{
  const {p,next}=await fixture(t,390);
  await p.evaluate(()=>{openChannels();});
  await (await next()).reply([row(-101,'First channel')],2);
  await p.getByText('First channel',{exact:true}).waitFor();
  await p.locator('#chSelToggle').click();
  const bar=p.locator('#chSelBar');
  await bar.getByText('Весь срез',{exact:true}).click();
  const page=await next();
  await bar.getByText('Сброс',{exact:true}).click();
  await page.reply([row(-102,'Second channel')],2);
  await p.getByText('Second channel',{exact:true}).waitFor();
  assert.equal(await p.locator('#chSelCount').textContent(),'Выбрано: 0');
});
test('failed or unexpectedly empty pages do not silently select part of a slice',async t=>{
  const {p,next}=await fixture(t,390);
  await p.evaluate(()=>{openChannels();});
  await (await next()).reply([row(-101,'First channel')],2);
  await p.getByText('First channel',{exact:true}).waitFor();
  await p.locator('#chSelToggle').click();
  const whole=p.locator('#chSelBar').getByText('Весь срез',{exact:true});
  await whole.click();
  await (await next()).reply([],0,500);
  await p.getByRole('button',{name:/Повторить загрузку/}).waitFor();
  assert.equal(await p.locator('#chSelCount').textContent(),'Выбрано: 0');
  await whole.click();
  await (await next()).reply([],2);
  await p.locator('#chLoadMore button').waitFor({state:'detached'});
  assert.equal(await p.locator('#chSelCount').textContent(),'Выбрано: 0');
  assert.deepEqual(await names(p),['First channel']);
});

for(const width of [320,390]) test(width+'px catalogue refresh keeps the current screen and import requires a fresh choice', {timeout:18000}, async t=>{
  const {p,next,writes,requests,nextStatus}=await fixture(t,width,true);
  await p.evaluate(()=>{openChannels();});
  await (await next()).reply([row(-111,'Initial catalogue')]);
  // Редкие действия каталога живут в «⋯ Ещё»; здесь их зовут напрямую, как пункт меню.
  const imp={tap:()=>p.evaluate(()=>{void chooseChannelCatalogImport();})};
  const refresh={tap:()=>p.evaluate(()=>{void refreshChannelsMeta();})};
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await imp.tap();
  const chooser=p.getByRole('dialog',{name:'Импорт в каталог',exact:true});
  assert.equal(await chooser.getByRole('button').count(),3);
  assert.deepEqual(writes,[]);
  await chooser.getByRole('button',{name:'Отмена',exact:true}).tap();
  await imp.tap();
  await p.evaluate(()=>back());
  assert.equal(await p.locator('#s-channels.show').isVisible(),true);
  assert.equal(await chooser.count(),0);
  await imp.tap();
  await chooser.getByRole('button',{name:'Отмена',exact:true}).tap();
  assert.deepEqual(writes,[]);
  await refresh.tap();
  const pending=await nextStatus();
  assert.deepEqual(writes,['/api/miniapp/channels/reclassify']);
  await p.evaluate(()=>{openOps();});
  await p.locator('#s-ops.show').waitFor();
  await pending.reply('partial');await flush(p);
  assert.equal(await p.locator('#s-ops.show').isVisible(),true);
  assert.equal(requests.length,0);

  await p.evaluate(()=>{openChannels();});
  await (await next()).reply([row(-112,'Catalogue after explicit return')]);
  await imp.tap();
  const stale=await chooser.getByRole('button',{name:/Группы/}).elementHandle();
  await p.evaluate(()=>{openOps();});
  assert.equal(await chooser.count(),0);
  // Return without resolving the stale UI; a new choice must open and an old
  // saved handler must remain inert even back on the original screen.
  await p.evaluate(()=>back());
  await imp.tap();
  await stale.evaluate(button=>button.click());
  assert.equal(await chooser.count(),1);
  await chooser.getByRole('button',{name:'Отмена',exact:true}).tap();
  await flush(p);
  assert.deepEqual(writes,['/api/miniapp/channels/reclassify']);

  await p.evaluate(()=>{openChannels();});
  await (await next()).reply([row(-113,'Current catalogue')]);
  await imp.tap();
  const oldChoice=await chooser.getByRole('button',{name:/Группы/}).elementHandle();
  await p.evaluate(()=>{ TK='different-offline-session'; });
  await oldChoice.evaluate(button=>button.click());
  await flush(p);
  assert.deepEqual(writes,['/api/miniapp/channels/reclassify']);
  await imp.tap();
  await imp.tap();
  assert.equal(await chooser.count(),1);
  const importSent=p.waitForResponse(r=>r.url().endsWith('/channels/import_all'));
  await chooser.getByRole('button',{name:/Каналы/}).tap();
  await importSent;
  assert.deepEqual(writes,['/api/miniapp/channels/reclassify','/api/miniapp/channels/import_all']);
  await refresh.tap();
  const allowed=await nextStatus();
  const stack=await p.evaluate(()=>STACK.slice());
  await allowed.reply();
  await (await next()).reply([row(-114,'Reloaded current catalogue')]);
  await p.getByText('Reloaded current catalogue',{exact:true}).waitFor();
  assert.deepEqual(await p.evaluate(()=>STACK.slice()),stack);
  await refresh.tap();
  const obsolete=await nextStatus();
  await p.locator('#chFilterChips').getByRole('button',{name:'Группы 4',exact:true}).tap();
  const groups=await next();
  assert.equal(groups.u.searchParams.get('kind'),'group');
  await groups.reply([row(-115,'Selected groups only','supergroup')]);
  await p.getByText('Selected groups only',{exact:true}).waitFor();
  await obsolete.reply('partial');await flush(p);
  assert.equal(requests.length,0);
  assert.equal(await p.locator('#chFilterChips [aria-pressed=true]').textContent(),'Группы 4');
  assert.deepEqual(await names(p),['Selected groups only']);

  await refresh.tap();
  const beforeSelection=await nextStatus();
  await p.locator('#chSelToggle').tap();
  await p.evaluate(()=>toggleChSel(-115));
  assert.equal(await p.locator('#chSelCount').textContent(),'Выбрано: 1');
  await beforeSelection.reply();await flush(p);
  assert.equal(requests.length,0);
  assert.equal(await p.locator('#chSelCount').textContent(),'Выбрано: 1');
  assert.equal(writes.filter(x=>x.endsWith('/groups/import_all')).length,0);
});

for(const width of [320,390]) test(width+'px catalogue 503 shows retry; genuine empty remains distinct',async t=>{
  const {p,next,writes}=await fixture(t,width);
  await p.evaluate(()=>{openChannels();});
  const first=await next();
  await first.reply([],0,503);
  for(let i=0;i<2;i++){
    const repeated=await next(450);
    assert.equal(repeated.u.href,first.u.href);
    await repeated.reply([],0,503);
  }
  await p.locator('#chList button').first().waitFor();
  assert.equal(await p.locator('#chList').getByText('Нет каналов и чатов',{exact:true}).count(),0);
  assert.equal(await p.locator('#ch-cnt').textContent(),'');
  await p.locator('#chList button').first().click();
  await (await next()).reply([row(-501,'Recovered catalogue')],2);
  await p.getByText('Recovered catalogue',{exact:true}).waitFor();
  await p.locator('#chLoadMore button').click();
  const failed=await next();
  assert.equal(failed.u.searchParams.get('offset'),'1');
  await failed.reply([],0,503);
  for(let i=0;i<2;i++){
    const repeated=await next(450);
    assert.equal(repeated.u.href,failed.u.href);
    await repeated.reply([],0,503);
  }
  await p.getByRole('button',{name:/Повторить загрузку/}).waitFor();
  assert.deepEqual(await names(p),['Recovered catalogue']);
  assert.equal(await p.locator('#ch-cnt').textContent(),'Найдено: 2');
  await p.getByRole('button',{name:/Повторить загрузку/}).click();
  const retry=await next();
  assert.equal(retry.u.searchParams.get('offset'),'1');
  await retry.reply([row(-502,'Recovered second page')],2);
  await p.getByText('Recovered second page',{exact:true}).waitFor();
  assert.deepEqual(await names(p),['Recovered catalogue','Recovered second page']);
  await p.evaluate(()=>{void reloadChannels();});
  await (await next()).reply([],0);
  await p.getByText('Нет каналов и чатов',{exact:true}).waitFor();
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px catalogue retry retires previous chip and block receipts',async t=>{
  const {p,next,writes}=await fixture(t,width);
  await p.evaluate(()=>{openChannels();});
  await (await next()).reply([row(-501,'Prior page')],8,200,{blocks:{blocked:7}});
  await p.getByText('Prior page',{exact:true}).waitFor();
  assert.match(await p.locator('#chBlocks').textContent(),/7/);
  assert.match(await p.locator('#chFilterChips').textContent(),/8/);
  await p.evaluate(()=>{void filterChannels('group');});
  const failed=await next();
  assert.equal(failed.u.searchParams.get('kind'),'group');
  await failed.reply([],0,503);
  for(let i=0;i<2;i++) await (await next(450)).reply([],0,503);
  await p.locator('#chList button').first().waitFor();
  assert.equal(await p.locator('#chBlocks').textContent(),'');
  assert.doesNotMatch(await p.locator('#chFilterChips').textContent(),/\d/);
  assert.match(await p.locator('#chFilterChips [aria-pressed=true]').textContent(),/Группы/);
  await p.locator('#chList button').first().click();
  await (await next()).reply([row(-502,'Current page','supergroup')],1,200,{counts:{all:1,channel:0,group:1,mine:1,foreign:0},blocks:{blocked:0}});
  await p.getByText('Current page',{exact:true}).waitFor();
  assert.match(await p.locator('#chFilterChips [aria-pressed=true]').textContent(),/1/);
  assert.equal(await p.locator('#chBlocks').textContent(),'');
  assert.deepEqual(writes,[]);
});
