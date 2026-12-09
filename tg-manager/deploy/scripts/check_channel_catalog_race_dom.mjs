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
async function fixture(t,width) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[];
  const requests=[];
  const next = async () => {
    for(let i=0; i<200 && !requests.length; i++) await new Promise(r=>setTimeout(r,10));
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
      await new Promise(resolve=>requests.push({u,reply:async (channels,total=channels.length,status=200)=>{
        await r.fulfill({status,json:{channels,total,detail:'Тестовый сбой',counts:{all:8,channel:4,group:4}}});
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
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,writes,next,requests};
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
