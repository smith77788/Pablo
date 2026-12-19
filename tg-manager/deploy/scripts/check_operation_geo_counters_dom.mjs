// Offline production-lazy simulation. Counts and owner operations are all synthetic.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
const exact='9007199254741007', other='987';
const counts={
  scope:'whole_plan',total:25,remote_verified:false,
  partitions:{created_confirmed:6,existing_confirmed:2,failed:4,pending:9,in_progress:1,cancelled:1,unresolved:2},
  attempt:{state:'not_observed',submitted_count:null},failed_with_asset:2,ledger_done_or_failed:11,
};
const packet=(counters=counts)=>({ok:true,version:1,counters});
const defer=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'geo-counters-ui-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,live=false) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const queries=[],asset=[],writes=[];
  let behavior=async()=>({json:packet()}), opStatus=live?'running':'partial';
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-owner'}});
    const m=route.match(/^\/api\/miniapp\/operation\/(\d+)(\/geo_counters|\/log)?$/);
    if(m) {
      if(req.method()!=='GET') writes.push(req.method());
      const id=m[1],kind=m[2];
      if(kind==='/log') return r.fulfill({json:{logs:[],total:0}});
      if(kind==='/geo_counters') {
        queries.push([id,u.search,req.method(),req.headers()['authorization']]);
        return r.fulfill(await behavior(id));
      }
      return r.fulfill({json:{id:Number(id),operation_id:id,label:'Операция '+id,op_type:id===other?'test':'global_presence_channel',
        status:opStatus,lifecycle:opStatus==='cancelled'?'stopped':opStatus,total_items:25,done_items:11}});
    }
    if(route.startsWith('/api/')) return r.fulfill({json:{ok:true,rows:[],items:[],stats:{}}});
    if(route.endsWith('/geo_plan_counters_view.js')) asset.push(route);
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const setTimeoutNative=window.setTimeout, clearTimeoutNative=window.clearTimeout;
    window.setTimeout=(fn,wait,...args)=>wait===8000
      ? (window.geoCounterPoll=()=>fn(...args),90001) : setTimeoutNative(fn,wait,...args);
    window.clearTimeout=id=>id===90001 ? (window.geoCounterPoll=null) : clearTimeoutNative(id);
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
  await p.evaluate(id=>openOpDetail(id),exact);
  return {p,queries,asset,writes,set:f=>{behavior=f;},setStatus:s=>{opStatus=s;}};
}
const part=p=>p.locator('#opdetGeoCounters');
const summary=p=>part(p).locator('summary');
const status=p=>part(p).getByRole('status');
const values=p=>part(p).locator('dl').evaluate(e=>Array.from(e.children,n=>n.textContent));
for (const width of [320,390]) {
  test(width+'px: one explicit signed read; created/failed/pending are whole-plan not attempt',async t=>{
    const {p,queries,asset,writes}=await fixture(t,width);
    assert.equal(await part(p).getAttribute('open'),null);
    assert.deepEqual(queries,[]);
    assert.deepEqual(asset,[]);
    assert.ok((await summary(p).boundingBox()).height>=44);
    await summary(p).focus();
    await p.keyboard.press('Enter');
    await part(p).getByText('Целей во всём плане: 25',{exact:true}).waitFor();
    assert.deepEqual(await values(p),['Создано по журналу','6','Подключено существующих','2','С ошибкой','4','Ожидают','9',
      'В работе по журналу','1','Отменено','1','Нужна сверка','2']);
    assert.match(await part(p).textContent(),/У целей с ошибкой тоже есть запись о ресурсе: 2/);
    assert.match(await part(p).textContent(),/Доступность ресурсов в Telegram не проверялась.*Сколько целей было в этой попытке, неизвестно/);
    assert.doesNotMatch(await part(p).textContent(),/11|%/);
    assert.match(await part(p).textContent(),/Время снимка неизвестно/);
    assert.equal(await part(p).getByRole('button',{name:'Обновить сводку'}).count(),1);
    await summary(p).press('Space');
    await summary(p).press('Enter');
    assert.deepEqual(queries,[[exact,'','GET','Bearer offline-owner']]);
    assert.equal(asset.length,1);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(writes,[]);
  });
}
test('404/unavailable and malformed data never render an empty plan; explicit retry can prove zero',async t=>{
  const {p,queries,writes,set}=await fixture(t,320);
  const retry=part(p).getByRole('button',{name:'Повторить чтение'});
  set(async()=>({status:404,json:{ok:false,error:'plan_not_found'}}));
  await summary(p).tap();
  await status(p).getByText('Журнал плана недоступен для этой операции.').waitFor();
  assert.equal(await part(p).locator('dl').count(),0);
  set(async()=>({status:503,json:{ok:false,error:'counters_unavailable'}}));
  await retry.tap();
  await status(p).getByText(/Число целей неизвестно/).waitFor();
  assert.equal(queries.length,2);
  set(async()=>({json:packet({...counts,total:24})}));
  await retry.tap();
  await status(p).getByText(/Число целей неизвестно/).waitFor();
  assert.equal(await part(p).locator('dl').count(),0);
  set(async()=>({json:packet({...counts,total:0,failed_with_asset:0,
    partitions:Object.fromEntries(Object.keys(counts.partitions).map(key=>[key,0]))})}));
  await retry.tap();
  await status(p).getByText('В плане пока нет целей.').waitFor();
  assert.equal(queries.length,4);
  assert.deepEqual(writes,[]);
});
test('delayed result cannot repaint another operation; unsupported operation has no disclosure',async t=>{
  const {p,queries,writes,set}=await fixture(t,390);
  const arrived=defer(),release=defer();
  set(async()=>{arrived.resolve();await release.promise;return {json:packet()};});
  await summary(p).tap();
  await arrived.promise;
  try {
    await p.evaluate(id=>openOpDetail(id),other);
    assert.equal(await part(p).count(),0);
  } finally {release.resolve();}
  await p.waitForLoadState('networkidle');
  assert.equal(await part(p).count(),0);
  assert.equal(queries.length,1);
  assert.deepEqual(writes,[]);
});

test('ordinary live status polls neither fetch the plan nor reload an opened snapshot',async t=>{
  const {p,queries,asset}=await fixture(t,320,true);
  assert.equal(await part(p).getAttribute('open'),null);
  await p.evaluate(()=>window.geoCounterPoll());
  assert.deepEqual(queries,[]);
  assert.deepEqual(asset,[]);
  await summary(p).tap();
  await part(p).getByText('Целей во всём плане: 25',{exact:true}).waitFor();
  await p.evaluate(()=>window.geoCounterPoll());
  assert.equal(queries.length,1);
  assert.equal(asset.length,1);
});

test('a labelled prior snapshot survives a blip; only explicit reads update it',async t=>{
  const {p,queries,set,setStatus,writes}=await fixture(t,320,true);
  set(async()=>({json:packet({...counts,observed_at:'2026-12-06T05:00:01.123456Z'})}));
  await summary(p).tap();
  await part(p).getByText(await p.evaluate(()=> 'Снимок журнала: '+new Date('2026-12-06T05:00:01.123456Z').toLocaleString('ru-RU')+'. Не обновляется автоматически.'), {exact:true}).waitFor();
  await p.evaluate(()=>window.geoCounterPoll());
  assert.equal(queries.length,1);
  set(async()=>({status:503,json:{ok:false}}));
  await part(p).getByRole('button',{name:'Обновить сводку'}).tap();
  await status(p).getByText(/Показан предыдущий снимок/).waitFor();
  await part(p).getByText(await p.evaluate(()=> 'Снимок журнала: '+new Date('2026-12-06T05:00:01.123456Z').toLocaleString('ru-RU')+'. Не обновляется автоматически.'), {exact:true}).waitFor();
  set(async()=>({json:packet({...counts,observed_at:'2026-12-06T05:02:03Z',
    partitions:{...counts.partitions,in_progress:0,cancelled:2}})}));
  await part(p).getByRole('button',{name:'Повторить чтение'}).tap();
  await part(p).getByText(await p.evaluate(()=> 'Снимок журнала: '+new Date('2026-12-06T05:02:03Z').toLocaleString('ru-RU')+'. Не обновляется автоматически.'), {exact:true}).waitFor();
  assert.equal(await part(p).locator('dl dd').nth(4).textContent(),'0');
  assert.equal(await part(p).locator('dl dd').nth(5).textContent(),'2');
  assert.equal(queries.length,3);
  setStatus('cancelled');
  await p.evaluate(()=>window.geoCounterPoll());
  await p.locator('#opdetBadge').getByText(/Остановлена/).waitFor();
  assert.equal(await part(p).getAttribute('open'),null);
  assert.equal(queries.length,3);
  await summary(p).tap();
  await part(p).getByText('Целей во всём плане: 25',{exact:true}).waitFor();
  assert.equal(queries.length,4);
  assert.deepEqual(writes,[]);
});

test('in-flight refresh is single-flight and cannot repaint another operation',async t=>{
  const {p,queries,writes,set}=await fixture(t,390);
  await summary(p).tap();
  await part(p).getByText('Целей во всём плане: 25',{exact:true}).waitFor();
  const arrived=defer(),release=defer();
  set(async()=>{arrived.resolve();await release.promise;return {json:packet()};});
  const refresh=part(p).getByRole('button',{name:'Обновить сводку'});
  await refresh.tap();
  await arrived.promise;
  try {
    assert.equal(await refresh.isDisabled(),true);
    await summary(p).tap();
    await summary(p).tap();
    assert.equal(queries.length,2);
    await p.evaluate(id=>openOpDetail(id),other);
    assert.equal(await part(p).count(),0);
  } finally { release.resolve(); }
  await p.waitForLoadState('networkidle');
  assert.equal(await part(p).count(),0);
  assert.equal(queries.length,2);
  assert.deepEqual(writes,[]);
});

for (const width of [320,390]) {
  test(width+'px: pending Geo counters are retired even before the bearer changes',async t=>{
    const {p,queries,set,writes}=await fixture(t,width);
    const arrived=defer(),release=defer();
    set(async()=>{arrived.resolve();await release.promise;return {json:packet()};});
    await summary(p).tap();
    await arrived.promise;
    const response=p.waitForResponse(r=>r.url().endsWith('/geo_counters'));
    try {
      await p.evaluate(()=>{
        tg.initData='new-synthetic-editor';
        // A different signed editor credential is observable before auth returns a new bearer.
        if(TK!=='offline-owner')throw Error('unexpected initial bearer');
      });
    } finally {release.resolve();}
    await (await response).finished();
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await part(p).locator('dl').count(),0,'a previous-proof result painted Geo counters');
    await p.locator('#opdetBody').getByText('Сеанс изменился. Откройте операцию заново.',{exact:true}).waitFor({timeout:2300});
    assert.equal(await part(p).count(),0);
    assert.deepEqual(queries,[[exact,'','GET','Bearer offline-owner']]);
    await p.evaluate(()=>{TK='new-owner';_deviceProof=_editorProof();});
    set(async()=>({json:packet()}));
    await p.evaluate(id=>openOpDetail(id),exact);
    await summary(p).tap();
    await part(p).getByText('Целей во всём плане: 25',{exact:true}).waitFor({timeout:2300});
    assert.deepEqual(queries,[[exact,'','GET','Bearer offline-owner'],[exact,'','GET','Bearer new-owner']]);
    assert.deepEqual(writes,[]);
  });

  test(width+'px: a disclosure from the previous proof admits no Geo read',async t=>{
    const {p,queries,asset,writes}=await fixture(t,width);
    await p.evaluate(()=>{tg.initData='pending-other-editor';});
    await summary(p).tap();
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.deepEqual(queries,[],'an old disclosure sent a signed GET');
    assert.deepEqual(asset,[]);
    await p.locator('#opdetBody').getByText('Сеанс изменился. Откройте операцию заново.',{exact:true}).waitFor({timeout:2300});
    assert.deepEqual(writes,[]);
  });

  test(width+'px: accepted same-proof token renewal uses the new bearer on explicit Geo read',async t=>{
    const {p,queries,writes}=await fixture(t,width);
    await p.evaluate(()=>{const scope=_editorAuth();TK='renewed-owner';scope.token=TK;});
    await summary(p).tap();
    await part(p).getByText('Целей во всём плане: 25',{exact:true}).waitFor({timeout:2300});
    assert.deepEqual(queries,[[exact,'','GET','Bearer renewed-owner']]);
    assert.deepEqual(writes,[]);
  });
}
