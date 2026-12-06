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
async function fixture(t,width) {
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
