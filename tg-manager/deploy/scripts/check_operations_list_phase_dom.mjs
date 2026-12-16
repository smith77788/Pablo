// Production lazy Mini App; synthetic read-only list, detail and journal fixtures.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
const baseline=process.argv.includes('--baseline');
const waiting={id:987,status:'pending',lifecycle:'waiting',total_items:25,done_items:7,
  label:'Серия региональных каналов',scheduled_for:'2099-11-02T10:35:00+00:00',error_msg:'Перенесено очередью'};
const partial={id:654,status:'partial',lifecycle:'partial',total_items:8,done_items:6,label:'Частичная проверка'};
const stopping={id:321,status:'cancelled',lifecycle:'stopping',total_items:5,done_items:2,label:'Остановка в обработке'};
const date='2026-12-06T10:00:00+00:00';
let browser,temp;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'ops-list-phase-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.OPS_LIST_SOURCE||path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
const defer=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {resolve,promise};};
async function fixture(t,width, onList) {
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block',timezoneId:'UTC'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const requests=[],writes=[];
  const listReady=defer(),listPending=defer(),detailReady=defer(),detailPending=defer(),journalReady=defer(),journalPending=defer();
  let partialDetail=0,partialLog=0;
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if (route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if (u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'synthetic-owner'}});
    if(/^\/api\/miniapp\/operations?(?:\/|$)/.test(route)) {
      requests.push([route,req.method()]);
      if(req.method()!=='GET') writes.push(route);
    }
    const base={op_type:'global_presence_channel',created_at:date};
    if(route==='/api/miniapp/operations') {
      if (onList) return onList(r,u.searchParams,base);
      listPending.resolve();await listReady.promise;
      return r.fulfill({json:{operations:[waiting,partial,stopping].map(row=>({...base,...row})),
        counts:{pending:1,partial:1,cancelled:1},total:3}});
    }
    if(route==='/api/miniapp/operation/987') return r.fulfill({json:{...base,...waiting,operation_id:'987'}});
    if(route==='/api/miniapp/operation/654') {
      if(++partialDetail===1) {detailPending.resolve();await detailReady.promise;return r.fulfill({status:500,json:{error:'Fixture'}});}
      return r.fulfill({json:{...base,...partial,operation_id:'654',
        targets:{total:8,states:[{key:'done',label:'Выполнены',n:4},{key:'failed',label:'Ошибка',n:2}]}}});
    }
    if(route==='/api/miniapp/operation/654/log') {
      if(++partialLog===1) {journalPending.resolve();await journalReady.promise;return r.fulfill({status:500,json:{error:'Fixture'}});}
      return r.fulfill({json:{logs:[{id:88,status:'ok',target:'Подтверждённая запись'}],total:1,counts:{ok:1}}});
    }
    if(route.endsWith('/log')) return r.fulfill({json:{logs:[],total:0}});
    if (route.startsWith('/api/')) return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'offline',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:fn=>{window.fixtureBack=fn;}}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request > 0 && !window.loadSummary.pending);
  await p.evaluate(()=>openOps());
  return {p,requests,writes,listReady,listPending,detailReady,detailPending,journalReady,journalPending};
}
for(const width of [320,390]) {
  test(width+'px: mixed queue preserves progress through detail, delayed errors and journal retry',async t=>{
    const {p,requests,writes,listReady,listPending,detailReady,detailPending,journalReady,journalPending}=await fixture(t,width);
    await listPending.promise;
    assert.equal(await p.locator('#opsList .spin').isVisible(),true);
    listReady.resolve();
    const w=p.locator('#op-row-987'), x=p.locator('#op-row-654'), s=p.locator('#op-row-321');
    await w.waitFor();
    assert.match(await x.textContent(),/6\/8/);
    if(baseline) {
      assert.match(await w.textContent(),/запланировано на/);
      assert.doesNotMatch(await w.textContent(),/7\/25/);
      assert.match(await s.textContent(),/Отменено/);
      t.diagnostic('Scheduled row hid 7/25 and stopping appeared cancelled');
    } else {
      assert.match(await w.textContent(),/7\/25.*не раньше/i);
      assert.match(await w.locator('.badge').textContent(),/Отложена/);
      assert.match(await s.locator('.badge').textContent(),/Остановка запрошена/);
      assert.match(await x.locator('.badge').textContent(),/Частичный результат/);
      assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    }
    await w.locator('.li-name').tap();
    const detail=p.locator('#s-opdetail.show');
    await detail.locator('#opdetLive').getByText('Обработано',{exact:true}).waitFor();
    assert.match(await detail.locator('#opdetLive').textContent(),/7\s*из 25/);
    await p.evaluate(()=>window.fixtureBack());
    const list=p.locator('#s-ops.show');
    await list.waitFor();
    await x.getByText(partial.label,{exact:true}).tap();
    await detailPending.promise;
    assert.equal(await detail.locator('#opdetBody .spin').isVisible(),true);
    detailReady.resolve();
    const retry=detail.locator('#opdetBody').getByRole('button',{name:/Повторить/});
    await retry.tap();
    await journalPending.promise;
    assert.match(await detail.locator('#opdetLive').textContent(),/4\s*из 8/);
    assert.match(await detail.locator('#opdetBody [data-op-cnt="654"]').textContent(),/6\s*\/\s*8/);
    journalReady.resolve();
    await detail.getByRole('button',{name:'Повторить загрузку журнала'}).tap();
    await detail.getByText('Подтверждённая запись',{exact:true}).waitFor();
    await p.evaluate(()=>window.fixtureBack());
    await list.waitFor();
    assert.match(await x.textContent(),/6\/8/);
    assert.deepEqual(writes,[]);
    assert.deepEqual(requests.filter(([url])=>url==='/api/miniapp/operation/654'||url==='/api/miniapp/operation/654/log'),[
      ['/api/miniapp/operation/654','GET'],['/api/miniapp/operation/654','GET'],
      ['/api/miniapp/operation/654/log','GET'],['/api/miniapp/operation/654/log','GET'],
    ]);
  });
}

for(const width of [320,390]) test(width+'px: search invalidates old operation rows, bulk selection and pending pagination', {timeout:18000}, async t=>{
  const queries=[], oldPage=defer(), releaseOld=defer(), newPage=defer(), releaseNew=defer();
  let searchFailures=0;
  const {p,writes}=await fixture(t,width,async (route,q,base)=>{
    const key=q.get('q')||'', offset=Number(q.get('offset')), status=q.get('status')||'';
    queries.push([key,offset,status]);
    if (key==='Сбой') {
      if (++searchFailures===1) return route.fulfill({status:500,json:{error:'Временный сбой списка'}});
      return route.fulfill({json:{operations:[],total:0,counts:{}}});
    }
    let row={...waiting};
    if (!key && offset) {
      oldPage.resolve();await releaseOld.promise;
      row={...partial,label:'Поздняя страница'};
    } else if (key==='Итог' && !offset) {
      newPage.resolve();await releaseNew.promise;
      row={...partial,label:'Итог поиска'};
    } else if (key) {
      row={...stopping,label:'Ошибка нового среза'};
    }
    return route.fulfill({json:{operations:[{...base,...row}],total:!key?2:1,counts:{[row.status]:1}}});
  });
  await p.locator('#op-row-987').waitFor();
  await p.locator('#opsSelBtn').tap();
  await p.locator('#opsSelBar').getByRole('button',{name:'Выбрать все на экране'}).tap();
  assert.match(await p.locator('#opsSelBar').textContent(),/Выбрано: 1/);
  await p.locator('#opsLoadMore button').tap();
  await oldPage.promise;
  const search=p.locator('#opsSearch');
  // Observe in the same input event turn; browser timing cannot mask a stale UI.
  const immediate=await search.evaluate(el=>{
    el.value='Итог';
    el.dispatchEvent(new Event('input',{bubbles:true}));
    return {rows:document.querySelectorAll('#opsList .li').length,
      actions:document.querySelectorAll('#opsSelBar button:not([disabled])').length,
      page:document.querySelector('#opsLoadMore').textContent.trim()};
  });
  releaseOld.resolve();
  if (baseline) {
    await newPage.promise;releaseNew.resolve();
    assert.equal(immediate.rows,1);
    assert.ok(immediate.actions>0);
    t.diagnostic('Base keeps a prior-query row and active actions after input');
    return;
  }
  assert.equal(immediate.rows,0);
  assert.equal(immediate.actions,0);
  assert.equal(immediate.page,'');
  await newPage.promise;
  await p.locator('#opsSelBtn').tap();
  assert.equal(await p.locator('#opsList .spin').isVisible(),true);
  releaseNew.resolve();
  await p.locator('#opsList').getByText('Итог поиска',{exact:true}).waitFor();
  assert.doesNotMatch(await p.locator('#opsList').textContent(),/Поздняя страница/);
  await search.evaluate(el=>{
    el.value='Ошибка';
    el.dispatchEvent(new Event('input',{bubbles:true}));
    document.querySelector('#ops-seg [onclick*="failed"]').click();
  });
  await p.locator('#opsList').getByText('Ошибка нового среза',{exact:true}).waitFor();
  await p.waitForTimeout(450);
  assert.deepEqual(queries,[['',0,''],['',1,''],['Итог',0,''],['Ошибка',0,'failed']]);
  await search.fill('Сбой');
  const retry=p.locator('#opsList .err-retry');
  await retry.waitFor();
  await p.locator('#opsSelBtn').tap();
  assert.equal(await retry.isVisible(),true);
  assert.doesNotMatch(await p.locator('#opsList').textContent(),/Ничего не найдено/);
  await retry.tap();
  await p.locator('#opsList').getByText('Ничего не найдено',{exact:true}).waitFor();
  assert.deepEqual(queries.slice(4),[['Сбой',0,'failed'],['Сбой',0,'failed']]);
  await search.evaluate(el=>{
    el.value='Уход';
    el.dispatchEvent(new Event('input',{bubbles:true}));
    window.fixtureBack();
  });
  await p.waitForTimeout(450);
  assert.equal(queries.length,6);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px project export requests bounded target evidence from the current view',async t=>{
  const {p,writes}=await fixture(t,width,async r=>r.fulfill({json:{operations:[],total:0,counts:{}}}));
  const tickets=[];
  await p.route('**/api/miniapp/url_ticket',async r=>{
    tickets.push(r.request().postDataJSON());
    return r.fulfill({json:{ticket:'fixture-export-ticket'}});
  });
  await p.evaluate(()=>{
    window.fixtureExported=[];
    tg.openLink=url=>window.fixtureExported.push(url);
  });
  const click=async ()=>{
    await p.getByRole('button',{name:'Экспорт CSV'}).tap();
  };
  // First tap loads the real lazy export function before observing its promise.
  await click();
  await p.waitForFunction(()=>window.fixtureExported.length===1);
  await p.evaluate(()=>{
    const run=exportOpsCSV;
    exportOpsCSV=()=>window.fixtureExportPromise=run();
  });
  let result=await p.evaluate(()=>window.fixtureExported.map(value=>new URL(value).search));
  assert.deepEqual(result,['?ticket=fixture-export-ticket']);
  await p.evaluate(()=>openOps(17,'Fixture project'));
  await click();
  await p.evaluate(()=>window.fixtureExportPromise);
  result=await p.evaluate(()=>window.fixtureExported.map(value=>new URL(value).search));
  assert.deepEqual(result,['?ticket=fixture-export-ticket','?project_id=17&target_counts=1&ticket=fixture-export-ticket']);
  await p.evaluate(()=>{
    OPS_TOTAL=50001;
    askConfirm=()=>new Promise(resolve=>{window.fixtureExportDecision=resolve;});
  });
  await click();
  await p.waitForFunction(()=>typeof window.fixtureExportDecision==='function');
  await p.evaluate(()=>{openOps(19,'Replacement project');window.fixtureExportDecision(true);});
  await p.evaluate(()=>window.fixtureExportPromise);
  assert.equal(await p.evaluate(()=>window.fixtureExported.length),2);
  assert.deepEqual(tickets,[{path:'/api/miniapp/operations/export'},{path:'/api/miniapp/operations/export'}]);
  const pending=defer(), complete=defer(), proofPending=defer(), proofComplete=defer();
  let delayedReads=0;
  await p.route('**/api/miniapp/url_ticket',async r=>{
    const n=++delayedReads;
    if(n===1){pending.resolve();await complete.promise;}
    if(n===2){proofPending.resolve();await proofComplete.promise;}
    return r.fulfill({json:{ticket:'fixture-late-ticket'}});
  });
  await p.evaluate(()=>{OPS_TOTAL=20;});
  await click();
  await pending.promise;
  await p.evaluate(()=>{openOps(20,'Different project');openOps(19,'Original project again');});
  complete.resolve();
  await p.evaluate(()=>window.fixtureExportPromise);
  assert.equal(await p.evaluate(()=>window.fixtureExported.length),2,'retired project visit stays retired after A-B-A');
  await click();
  await proofPending.promise;
  await p.evaluate(()=>{tg.initData='changed-proof';});
  proofComplete.resolve();
  await p.evaluate(()=>window.fixtureExportPromise);
  assert.equal(await p.evaluate(()=>window.fixtureExported.length),2,'old ticket cannot open under changed proof');
  await click();
  await p.evaluate(()=>window.fixtureExportPromise);
  assert.equal(delayedReads,2,'unproved old bearer cannot request a new export');
  assert.deepEqual(writes,[]);
});
