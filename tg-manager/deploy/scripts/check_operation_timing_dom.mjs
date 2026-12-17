// Offline Chromium checks of the production-lazy build using synthetic owner timing.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
const phase=(observed,unobserved,p50_ms=null,p95_ms=null)=>({observed,unobserved,p50_ms,p95_ms});
const row=(status,count,metric,queue=metric)=>({
  type:'global_presence_channel',size:'2_to_20',status,count,
  terminal_elapsed:metric, enqueue_to_claim:queue, claim_to_terminal:metric,
  recorded_schedule_to_claim:phase(0,count),queue_proxy:queue,queue_proxy_excluded:0,
  recorded_cancellation_elapsed:null,
});
const rows=[row('done',21,phase(20,1,2600,11320)),
  row('partial',2,phase(1,1,4000,4000)),
  {...row('cancelled',2,phase(0,2),phase(1,1,1000,1000)),recorded_cancellation_elapsed:phase(2,0,100,200)},
  row('running',1,phase(0,1),phase(1,0,1000,1000)),
  {...row('done',2,phase(2,0,9000,13000)),size:'21_to_100'},
];
const end=Date.parse('2026-12-06T05:00:00Z');
const serverIso=ms=>new Date(ms).toISOString().replace('.000Z','.123456Z');
const packet=u=>({ok:true,version:1,sample:{
  window_start:serverIso(end-Number(u.searchParams.get('days'))*86400000),window_end:serverIso(end),
  observed_at:serverIso(end),
  limit:1000,count:28,truncated:false,unknown_type_count:0,
},cohorts:rows});
const defer=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'operation-timing-ui-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,{enterJournal=true}={}) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const queries=[],asset=[],writes=[];
  let behavior=async u=>({json:packet(u)});
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-owner'}});
    if(route==='/api/miniapp/operation_timing') {
      if(req.method()!=='GET') writes.push(req.method());
      queries.push({u,method:req.method(),auth:req.headers()['authorization']});
      return r.fulfill(await behavior(u)).catch(()=>{});
    }
    if(route.startsWith('/api/')) return r.fulfill({json:{ok:true,rows:[],items:[],stats:{}}});
    if(route.endsWith('/operation_timing_view.js')) asset.push(route);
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
  if (enterJournal) await p.evaluate(()=>openOps());
  return {p,queries,asset,writes,set:f=>{behavior=f;}};
}
const part=p=>p.locator('#opsTiming');
const button=p=>part(p).getByRole('button',{name:'Рассчитать'});
const report=p=>p.locator('#opsTimingReport');
const status=p=>part(p).getByRole('status');
for (const width of [320,390]) {
  test(width+'px: home leaves the operations journal asleep until first open',async t=>{
    const {p,queries,asset,writes}=await fixture(t,width,{enterJournal:false});
    const journal=()=>p.evaluate(()=>window.__lzQuiet(()=>{
      const shell=document.querySelector('#s-ops');
      return {
        deferred:shell.hasAttribute('data-lz'),
        hasReport:!!shell.querySelector('#opsTiming'),
        requested:window.__lzTrace.includes('@s-ops'),
      };
    }));
    assert.deepEqual(await journal(),{deferred:true,hasReport:false,requested:false});
    await p.evaluate(()=>openOps());
    const disclosure=part(p).locator('summary');
    await disclosure.waitFor();
    assert.deepEqual(await journal(),{deferred:false,hasReport:true,requested:true});
    assert.deepEqual(queries,[]);
    assert.deepEqual(asset,[]);
    await disclosure.press('Enter');
    await button(p).press('Enter');
    await report(p).getByText('Операций в группе: 21.',{exact:true}).waitFor();
    assert.equal(queries.length,1);
    assert.deepEqual(writes,[]);
  });
  test(width+'px: explicit signed read, isolated outcomes and sizes, no automatic requests',async t=>{
    const {p,queries,asset,writes}=await fixture(t,width);
    await p.clock.setFixedTime(new Date('2080-01-01T00:00:00Z'));
    assert.deepEqual(queries,[]);
    assert.deepEqual(asset,[]);
    const disclosure=part(p).locator('summary').first();
    assert.ok((await disclosure.boundingBox()).height>=44);
    await disclosure.press('Enter');
    assert.equal(queries.length,0);
    await button(p).click();
    await report(p).getByText('Операций в группе: 21.',{exact:true}).waitFor();
    assert.equal(queries.length,1);
    assert.equal(queries[0].auth,'Bearer offline-owner');
    assert.equal(queries[0].method,'GET');
    assert.deepEqual([...queries[0].u.searchParams],[['days','7'],['limit','1000']]);
    assert.match(await report(p).locator('dd').first().textContent(),/Замеров: 20; без замера: 1.*p95: 11,32 с/);
    const select=report(p).getByLabel('Тип · размер · исход');
    assert.match(await select.locator('option:checked').textContent(),/Статус «Выполнено»/);
    assert.match(await report(p).textContent(),/до записи статуса «Выполнено»/);
    assert.match(await report(p).textContent(),/не подтверждает, что обработаны все цели/);
    assert.doesNotMatch(await report(p).textContent(),/сохранённого успешного результата/);
    await select.selectOption({index:1});
    assert.match(await report(p).locator('dd').first().textContent(),/Медиана: 9 с.*p95 требует/);
    await select.selectOption({index:2});
    assert.match(await report(p).textContent(),/не успех/);
    await select.selectOption({index:3});
    assert.match(await report(p).textContent(),/остановки неизвестен/);
    assert.match(await report(p).textContent(),/до отметки об отмене \(не до остановки\)/);
    await select.selectOption({index:4});
    assert.match(await report(p).textContent(),/не является сохранённым итогом/);
    assert.equal(queries.length,1);
    assert.equal(asset.length,1);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(writes,[]);
  });
}
test('project journal has no owner report; a late superseded window cannot render',async t=>{
  const {p,queries,set}=await fixture(t,390);
  await p.evaluate(()=>openOps(17,'test project'));
  assert.equal(await part(p).isVisible(),false);
  await p.evaluate(()=>openOps());
  await part(p).locator('summary').first().click();
  const signal=defer(), started=defer();
  set(async u=>{started.resolve();await signal.promise;return {json:packet(u)};});
  await button(p).click();
  await started.promise;
  assert.equal(queries.length,1);
  await p.locator('#opsTimingDays').selectOption('1');
  set(async u=>({json:{...packet(u),sample:{...packet(u).sample,count:0},cohorts:[]}}));
  await button(p).click();
  await report(p).getByText(/Операций, поставленных в очередь/).waitFor();
  const old=p.waitForResponse(r=>r.url()===queries[0].u.href);
  signal.resolve(); await old;
  assert.match(await report(p).textContent(),/Записей в выборке: 0/);
});
test('failed or inconsistent payload is not shown as zero; truncation is disclosed',async t=>{
  const {p,set}=await fixture(t,390);
  await part(p).locator('summary').first().click();
  set(async()=>({status:503}));
  await button(p).click();
  await status(p).getByText(/Отчёт недоступен/).waitFor();
  assert.equal(await report(p).textContent(),'');
  set(async u=>({json:{...packet(u),cohorts:[...rows,rows[0]]}}));
  await button(p).click();
  await status(p).getByText(/Отчёт недоступен/).waitFor();
  assert.equal(await report(p).textContent(),'');
  set(async u=>({json:{...packet(u),sample:{...packet(u).sample,window_start:packet(u).sample.window_start.replace('123456Z','123455Z')}}}));
  await button(p).click();
  await status(p).getByText(/Отчёт недоступен/).waitFor();
  assert.equal(await report(p).textContent(),'');
  set(async u=>({json:{...packet(u),sample:{...packet(u).sample,truncated:true,count:1000,unknown_type_count:972}}}));
  await button(p).click();
  await report(p).getByText(/это не полный отчёт/).waitFor();
  assert.match(await report(p).textContent(),/Без известного типа: 972/);
});

test('cancelled receipt evidence is separate from the request and not Telegram stop time',async t=>{
  const {p,set,queries,writes}=await fixture(t,320);
  await part(p).locator('summary').first().click();
  set(async u=>({json:{...packet(u),cohorts:rows.map(c=>c.status==='cancelled' ? {
    ...c,cancel_receipt_elapsed:phase(1,1,45000,45000),
    cancel_marker_to_receipt:phase(1,1,44800,44800),
  } : c)}}));
  await button(p).click();
  const picker=report(p).getByLabel('Тип · размер · исход');
  await picker.selectOption({index:3});
  await report(p).getByText('От очереди до сохранения итога отмены',{exact:true}).waitFor();
  assert.match(await report(p).textContent(),/Замеров: 1; без замера: 1\. Медиана: 45 с/);
  assert.match(await report(p).textContent(),/От отметки об отмене до сохранения итога/);
  assert.match(await report(p).textContent(),/не момент фактической остановки/);
  assert.equal(queries.length,1);
  assert.deepEqual(writes,[]);
  set(async u=>({json:{...packet(u),cohorts:rows.map(c=>c.status==='cancelled' ? {
    ...c,cancel_receipt_elapsed:phase(1,1,45000,45000),
    cancel_marker_to_receipt:phase(2,0,44800,44800),
  } : c)}}));
  await button(p).click();
  await status(p).getByText(/Отчёт недоступен/).waitFor();
});

test('truncated reports split the exact server window and keep boundaries on going back',async t=>{
  const {p,queries,set,writes}=await fixture(t,320);
  await part(p).locator('summary').first().click();
  const respond = async u=>{
    const start=u.searchParams.get('start'), last=u.searchParams.get('end');
    const data=packet(new URL('https://fixture.invalid/?days=7'));
    if (!start) return {json:{...data,sample:{...data.sample,count:1000,truncated:true,unknown_type_count:972}}};
    const original = start === data.sample.window_start && last === data.sample.window_end;
    return {json:{...data,sample:{...data.sample,window_start:start,window_end:last,
      ...(original ? {count:1000,truncated:true,unknown_type_count:972} : {})}}};
  };
  set(respond);
  await button(p).click();
  const earlier=()=>report(p).getByRole('button',{name:/Ранняя половина/});
  const later=()=>report(p).getByRole('button',{name:/Поздняя половина/});
  const back=()=>report(p).getByRole('button',{name:'К предыдущему интервалу'});
  await earlier().click({timeout:3000});
  await back().waitFor();
  const left=Object.fromEntries(queries.at(-1).u.searchParams);
  assert.deepEqual(left,{start:serverIso(end-7*86400000),end:serverIso(end-3.5*86400000),limit:'1000'});
  assert.equal(await earlier().count(),0);
  set(async u=>{
    const reply=await respond(u);
    reply.json.sample.window_end=reply.json.sample.window_end.replace('123456Z','123457Z');
    return reply;
  });
  await button(p).click();
  await status(p).getByText(/Отчёт недоступен/).waitFor();
  assert.equal(await report(p).getByText(/Записей в выборке/).count(),0);
  assert.equal(await back().count(),1);
  set(respond);
  await button(p).click();
  await report(p).getByText(/Записей в выборке/).waitFor();
  assert.deepEqual(Object.fromEntries(queries.at(-1).u.searchParams),left);
  await back().click();
  await later().click();
  await back().waitFor();
  const parent=Object.fromEntries(queries.at(-2).u.searchParams);
  const right=Object.fromEntries(queries.at(-1).u.searchParams);
  assert.deepEqual(parent,{start:left.start,end:right.end,limit:'1000'});
  assert.equal(left.end,right.start);
  assert.equal(right.end,serverIso(end));
  assert.ok(queries.every(q=>q.auth==='Bearer offline-owner'&&q.method==='GET'));
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.deepEqual(writes,[]);
});
