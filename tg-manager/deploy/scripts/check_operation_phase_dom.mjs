// Production operation detail and polls with deterministic synthetic replies.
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
const current='2026-12-06T10:08:00Z', future='2026-12-06T10:11:00+00:00', past='2026-12-06T10:07:30Z';
const base={id:987,operation_id:'987',op_type:'global_presence_channel',label:'Geo · проверка',
  status:'running',lifecycle:'running',total_items:25,done_items:1,duration_s:470,
  started_at:'2026-12-06T10:00:10Z',created_at:'2026-12-06T10:00:00Z',
  last_event:{age_s:3600,status:'ok',target:'Синтетический канал'},stall_min:90,
  executors:[{id:1,name:'Тестовый исполнитель',chosen:true,stopped:false,acc_status:'cooldown',floods:2,max_wait:480}],
};
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'operation-phase-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,start) {
  const p=await browser.newPage({viewport:{width,height:780},isMobile:true,hasTouch:true,timezoneId:'UTC',serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[];
  let response=start;
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url());
    if (u.pathname.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if (u.hostname!=='fixture.invalid') return r.abort();
    if(u.pathname==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-fixture'}});
    if (u.pathname.startsWith('/api/miniapp/operation') && req.method()!=='GET') writes.push(req.method());
    if (u.pathname==='/api/miniapp/operation/987') return r.fulfill({json:response});
    if (u.pathname==='/api/miniapp/operation/987/log') return r.fulfill({json:{logs:[],total:0}});
    if (u.pathname.startsWith('/api/')) return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    const f=path.resolve(temp,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
    if (!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(({width,current})=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    Date.now=()=>Date.parse(current);
    const native=window.setTimeout;
    window.setTimeout=(fn,ms,...args)=>ms===8000&&location.hostname==='fixture.invalid'
      ? (window.opPoll=()=>fn(...args),-42) : native(fn,ms,...args);
    const noop=()=>{};
    const wa={initData:'offline',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },{width,current});
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request > 0 && !window.loadSummary.pending);
  await p.evaluate(()=>openOpDetail('987'));
  return {p,writes,update:r=>{response=r;},poll:()=>p.evaluate(async()=>{await window.opPoll();})};
}
const line=p=>p.locator('#opdetLive');
const badge=p=>p.locator('#opdetBadge');

for(const width of [320,390]) {
  test(width+'px: current wait and historical FloodWait stay different',async t=>{
    const {p,writes,update,poll}=await fixture(t,width,base);
    if(baseline) {
      assert.match(await line(p).textContent(),/Во время паузы Telegram.*перезапущена/);
      assert.match(await line(p).textContent(),/аккаунтов в работе: 1/);
      update({...base,active_wait:{kind:'local_wait',until:future}});
      await poll();
      assert.match(await badge(p).textContent(),/Выполняется/);
      return;
    }
    assert.match(await line(p).textContent(),/Текущий шаг и время завершения не подтверждены/);
    assert.match(await line(p).textContent(),/Новых (событий|записей) нет/);
    assert.doesNotMatch(await line(p).textContent(),/пауза Telegram|перезапущена|аккаунтов в работе/);
    update({...base,done_items:7,active_wait:{kind:'local_wait',until:future}});
    await poll();
    assert.match(await badge(p).textContent(),/Внутренняя пауза/);
    assert.match(await line(p).textContent(),/Не раньше.*10:11/i);
    assert.doesNotMatch(await line(p).textContent(),/Telegram/);
    assert.equal(await p.locator('#opdetBody [data-op-eta]').count(),0);
    update({...base,active_wait:{kind:'telegram_limit',until:future}});
    await poll();
    assert.match(await badge(p).textContent(),/Ограничение Telegram/);
    assert.match(await line(p).textContent(),/Не раньше.*10:11/i);
    for (const active_wait of [{kind:'telegram_limit',until:past},{kind:'telegram_limit',until:'bad'},{kind:'untrusted_guess',until:future}]) {
      update({...base,active_wait});
      await poll();
      assert.match(await line(p).textContent(),/не подтверждены/);
      assert.doesNotMatch(await line(p).textContent(),/Не раньше|Ограничение Telegram/);
    }
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(writes,[]);
  });
}
if(!baseline) test('scheduled for is a not-before bound, and missed schedules do not create an ETA',async t=>{
  const queued={...base,status:'pending',lifecycle:'waiting',scheduled_for:future,error_msg:'Повтор поставлен в очередь'};
  const {p,writes,update,poll}=await fixture(t,320,queued);
  assert.match(await badge(p).textContent(),/Отложена/);
  assert.match(await line(p).textContent(),/Не раньше.*10:11/i);
  assert.match(await p.locator('#opdetBody').textContent(),/Повтор поставлен в очередь/);
  update({...queued,scheduled_for:past});
  await poll();
  assert.match(await badge(p).textContent(),/В очереди/);
  assert.match(await line(p).textContent(),/Ожидает исполнителя.*Время запуска не подтверждено/);
  assert.doesNotMatch(await line(p).textContent(),/ближайшие|10:07/);
  assert.deepEqual(writes,[]);
});

if(!baseline) test('failed identity refresh cannot keep an old wait looking current',async t=>{
  const {p,writes,update,poll}=await fixture(t,390,{...base,active_wait:{kind:'local_wait',until:future}});
  assert.match(await badge(p).textContent(),/Внутренняя пауза/);
  update({...base,id:988,operation_id:'988'});
  await poll();
  assert.equal(await badge(p).textContent(),'Не обновлено');
  assert.match(await line(p).textContent(),/Данные устарели.*не подтверждены/);
  assert.doesNotMatch(await line(p).textContent(),/10:11|внутренняя пауза/i);
  assert.deepEqual(writes,[]);
});
