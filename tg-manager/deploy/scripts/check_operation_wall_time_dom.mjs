// Actual Mini App build; operation timestamps/counts are synthetic snapshots.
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
const stamp=time=>'2026-12-06T'+time+'+00:00';
const base={id:987,operation_id:'987',label:'Региональный проект',op_type:'global_presence_channel',
  status:'running',lifecycle:'running',created_at:stamp('09:00:00'),started_at:stamp('09:57:00'),
  total_items:25,done_items:7,duration_s:180};
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'operation-wall-time-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,{fakeStream=false}={}) {
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,timezoneId:'UTC',serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[];
  let response=base, liveResponse=null, tickets=0, listResponse=null;
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'synthetic-owner'}});
    if(fakeStream && route==='/api/miniapp/url_ticket') return r.fulfill({json:{ticket:'stream-'+(++tickets)}});
    if(route.startsWith('/api/miniapp/operation')&&req.method()!=='GET') writes.push(req.method());
    if(route==='/api/miniapp/operations') return r.fulfill({json:listResponse||{operations:[response],total:1}});
    if(route==='/api/miniapp/operation/987') return r.fulfill({json:u.searchParams.get('view')==='live' && liveResponse || response});
    if(route==='/api/miniapp/operation/987/log') return r.fulfill({json:{logs:[],total:0}});
    if(route.startsWith('/api/')) return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(({width,fakeStream})=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    if(fakeStream) {
      window.fixtureStreams=[];
      window.EventSource=class {
        constructor() { this.handlers=new Map(); this.closed=0; window.fixtureStreams.push(this); }
        addEventListener(name,fn) { this.handlers.set(name,fn); }
        emit(name,data) { this.handlers.get(name)({data:JSON.stringify(data)}); }
        close() { ++this.closed; }
      };
    }
    window.fixtureNow=Date.parse('2026-12-06T10:00:00Z');
    Date.now=()=>window.fixtureNow;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:fn=>{window.fixtureBack=fn;}}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },{width,fakeStream});
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  await p.evaluate(()=>openOps());
  await p.locator('#op-row-987').waitFor();
  await p.locator('#op-row-987 .li-name').tap();
  await p.locator('#opdetBadge').waitFor();
  return {p,writes,setLive:row=>{liveResponse=row;},updateList:async operations=>{
    listResponse={operations,total:41};
    await p.evaluate(()=>{window.fixtureBack();openOps();});
  },update:async row=>{
    response=row;
    await p.evaluate(()=>openOpDetail('987'));
  }};
}
const screen=p=>p.locator('#s-opdetail.show');
const wall=p=>screen(p).locator('[data-op-wall]');
const attempt=p=>screen(p).locator('[data-op-attempt]');
const count=p=>screen(p).locator('[data-op-cnt="987"]');

for(const width of [320,390]) {
  test(width+'px: hours since creation are separate from the latest attempt, not a plan percentage',async t=>{
    const {p,writes,update}=await fixture(t,width);
    if(baseline) {
      const text=await screen(p).textContent();
      assert.match(text,/С последнего запуска\s*3 мин/);
      assert.match(text,/28%/);
      assert.doesNotMatch(text,/Всего с создания/);
      return;
    }
    assert.match(await wall(p).textContent(),/Всего с создания: 1 ч 0 мин.*включая ожидание/);
    assert.match(await attempt(p).textContent(),/Текущая попытка: 3 мин/);
    assert.match(await count(p).textContent(),/7\s*\/\s*25/);
    assert.match(await screen(p).textContent(),/может включать предыдущие попытки.*исходный объём не подтверждён/i);
    assert.doesNotMatch(await screen(p).textContent(),/28%|≈ ещё|в час|в мин/);
    await p.evaluate(()=>{window.fixtureNow=Date.parse('2026-12-06T10:07:00Z');});
    await update({...base,status:'pending',lifecycle:'waiting',scheduled_for:stamp('10:10:00'),duration_s:0});
    assert.match(await wall(p).textContent(),/1 ч 7 мин/);
    assert.equal(await attempt(p).count(),0);
    assert.match(await count(p).textContent(),/7\s*\/\s*25/);
    assert.match(await screen(p).locator('#opdetNow').textContent(),/Не раньше.*10:10/i);
    await p.evaluate(()=>window.fixtureBack());
    await p.evaluate(()=>openOps());
    const row=p.locator('#op-row-987');
    await row.getByText(/Всего с создания: 1 ч 7 мин/).waitFor();
    assert.match(await row.textContent(),/7\/25.*не раньше/i);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(writes,[]);
  });
}
if(!baseline) test('a reopened running operation has no finish forecast, including after live progress',async t=>{
  const {p,writes,update}=await fixture(t,390);
  const card=screen(p);
  assert.match(await card.textContent(),/время завершения не подтверждены/i);
  assert.doesNotMatch(await card.textContent(),/≈ ещё|меньше минуты/);
  await update({...base,targets:{total:8,states:[{key:'done',n:2,label:'Выполнены'}]}});
  const targetBar=card.locator('#opdetLive .prog-fill');
  assert.equal(await targetBar.evaluate(el=>el.style.width),'25%');
  await p.evaluate(()=>liveOpRows([{id:987,total:25,done:25,pct:100}]));
  assert.equal(await targetBar.evaluate(el=>el.style.width),'25%');
  assert.match(await count(p).textContent(),/25 \/ 25/);
  await p.evaluate(()=>liveOpRows([{id:987,total:0,done:25,pct:80}]));
  assert.equal(await count(p).textContent(),'—');
  await p.evaluate(()=>liveOpRows([{id:987,total:25,done:7,pct:28}]));
  assert.equal(await count(p).textContent(),'7 / 25');
  await p.evaluate(()=>{window.fixtureBack(); return openOps();});
  const row=p.locator('#op-row-987');
  assert.match(await row.textContent(),/Время завершения неизвестно/);
  assert.doesNotMatch(await row.textContent(),/≈ ещё|меньше минуты/);
  await p.evaluate(()=>{
    const snapshot={id:987,label:'Региональный проект',total:25,done:25,pct:100,started_at:'2026-12-06T09:57:00Z'};
    renderOpProgress([snapshot]);
    renderOpLiveBar(snapshot);
    liveOpRows([snapshot]);
  });
  assert.equal(await row.locator('.prog-fill').evaluate(el=>el.style.width),'99%');
  assert.match(await p.locator('#opLiveBar').getAttribute('aria-label'),/Итог ещё не подтверждён/);
  assert.match(await p.locator('#opProgress').textContent(),/Итог не подтверждён/);
  assert.deepEqual(writes,[]);
});

if(!baseline) for(const width of [320,390]) {
  test(width+'px: unconfirmed stop count cannot be mistaken for confirmed cancellations',async t=>{
    const {p,writes,update}=await fixture(t,width);
    const stop={...base,status:'cancelled',lifecycle:'stopping',total_items:5,done_items:3};
    const known=[{key:'done',n:1,label:'Выполнены',filter:'ok'},
      {key:'needs_check',n:1,label:'Нужна сверка',filter:'started'},
      {key:'unlogged',n:1,label:'Обработаны без записи по цели',filter:''}];
    await update({...stop,targets:{total:5,states:[...known,{key:'stop_pending',n:2,label:'Остановка не подтверждена',filter:''}]}});
    const pending=screen(p).locator('.lf-chip[title="Остановка не подтверждена"]');
    assert.match(await pending.textContent(),/Остановка не подтверждена 2/);
    assert.equal(await pending.getAttribute('role'),null);
    assert.equal(await screen(p).locator('.lf-chip[title="Отменены до выполнения"]').count(),0);
    await update({...stop,lifecycle:'stopped',targets:{total:5,states:[...known,{key:'cancelled',n:2,label:'Отменены до выполнения',filter:''}]}});
    assert.equal(await pending.count(),0);
    assert.match(await screen(p).locator('.lf-chip[title="Отменены до выполнения"]').textContent(),/2/);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(writes,[]);
  });
}

if(!baseline) test('journal outage is distinguished from a verified empty journal',async t=>{
  const {p,writes,update}=await fixture(t,390);
  await update({...base,targets:null,journal_unavailable:true});
  const live=screen(p).locator('#opdetLive');
  assert.match(await live.textContent(),/Журнал временно недоступен/);
  assert.match(await live.textContent(),/7\s*из 25/);
  assert.doesNotMatch(await live.textContent(),/Последнее событие/);
  await update({...base,targets:{total:25,states:[{key:'done',n:2,label:'Выполнены'}]}});
  assert.doesNotMatch(await live.textContent(),/Журнал временно недоступен/);
  assert.match(await live.textContent(),/2\s*из 25/);
  assert.deepEqual(writes,[]);
});

if(!baseline) test('a terminal interval uses confirmed finish, never the current clock or last-attempt time',async t=>{
  const {p,writes,update}=await fixture(t,390);
  await p.evaluate(()=>{window.fixtureNow=Date.parse('2026-12-07T10:00:00Z');});
  await update({...base,status:'partial',lifecycle:'partial',finished_at:stamp('10:11:00'),duration_s:840,
    targets:{total:25,states:[{key:'done',n:5,label:'Выполнены'}]}});
  assert.match(await wall(p).textContent(),/1 ч 11 мин/);
  assert.doesNotMatch(await wall(p).textContent(),/1 д/);
  assert.equal(await attempt(p).count(),0);
  assert.match(await screen(p).locator('#opdetLive').textContent(),/5\s*из 25/);
  assert.match(await count(p).textContent(),/7\s*\/\s*25/);
  await update({...base,status:'failed',lifecycle:'failed',finished_at:null});
  assert.match(await wall(p).textContent(),/не подтверждено/i);
  await update({...base,active_wait:{kind:'local_wait',until:'2026-12-07T10:11:00+00:00'}});
  assert.equal(await attempt(p).count(),0);
  await update({...base,started_at:base.created_at});
  assert.equal(await attempt(p).count(),0);
  await update({...base,done_items:39});
  assert.match(await count(p).textContent(),/25\s*\/\s*25/);
  await update({...base,total_items:0});
  assert.equal(await count(p).textContent(),'—');
  assert.deepEqual(writes,[]);
});

if(!baseline) test('old stream events cannot close the new stream or paint stale operation counts',async t=>{
  const {p,writes}=await fixture(t,390,{fakeStream:true});
  await p.waitForFunction(()=>window.fixtureStreams.length===1);
  await p.evaluate(async()=>{
    window.fixtureStreams[0].onopen();
    await openSSE();
    const [old,current]=window.fixtureStreams;
    current.onopen();
    current.emit('op_progress',{items:[{id:987,total:25,done:8,pct:32}]});
    old.emit('op_progress',{items:[{id:987,total:25,done:1,pct:4}]});
    old.onerror();
    old.emit('auth_expired',{});
    old.emit('op_complete',{id:987,status:'done',summary:'Устаревший результат'});
  });
  assert.equal(await count(p).textContent(),'8 / 25');
  const evidence=await p.evaluate(()=>({
    old:window.fixtureStreams[0].closed,current:window.fixtureStreams[1].closed,
    timer:_sseTimer,complete:_opDoneBatch.length,
  }));
  assert.deepEqual(evidence,{old:1,current:0,timer:null,complete:0});
  assert.deepEqual(writes,[]);
});

if(!baseline) test('an early cancellation timestamp never becomes a completion timestamp or total',async t=>{
  const {p,writes,update}=await fixture(t,390);
  const cancelled={...base,status:'cancelled',finished_at:stamp('10:02:00'),duration_s:300};
  await p.evaluate(()=>{window.fixtureNow=Date.parse('2026-12-06T10:07:00Z');});
  await update({...cancelled,lifecycle:'stopping'});
  assert.match(await wall(p).textContent(),/Прошло с создания к обновлению: 1 ч 7 мин/);
  assert.match(await screen(p).locator('#opdetBadge').textContent(),/Остановка запрошена/);
  const marker=screen(p).locator('[data-op-cancellation]');
  assert.match(await marker.textContent(),/Отметка об отмене: .*10:02/);
  assert.equal(await screen(p).getByText('Завершено',{exact:true}).count(),0);
  await p.evaluate(()=>{window.fixtureNow=Date.parse('2026-12-06T10:40:00Z');});
  await update({...cancelled,lifecycle:'stopped'});
  assert.match(await wall(p).textContent(),/Время окончательной остановки не записано/);
  assert.match(await screen(p).locator('#opdetBadge').textContent(),/Остановлена/);
  assert.match(await marker.textContent(),/Отметка об отмене: .*10:02/);
  assert.equal(await screen(p).getByText('Завершено',{exact:true}).count(),0);
  await p.evaluate(()=>window.fixtureBack());
  await p.evaluate(()=>openOps());
  const listrow=p.locator('#op-row-987');
  await listrow.getByText(/Остановлена/).waitFor();
  assert.doesNotMatch(await listrow.textContent(),/Всего с создания|1 ч 2 мин/);
  await update({...cancelled,lifecycle:undefined,finished_at:stamp('08:59:00')});
  assert.match(await wall(p).textContent(),/Время окончательной остановки не записано/);
  assert.equal(await marker.count(),0);
  await update({...base,status:'done',lifecycle:'done',finished_at:stamp('10:04:00')});
  assert.match(await wall(p).textContent(),/Всего с создания: 1 ч 4 мин/);
  await screen(p).getByText('Завершено',{exact:true}).waitFor();
  assert.equal(await marker.count(),0);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: operation detail never derives a total or percentage from partial evidence',async t=>{
  const {p,writes,update}=await fixture(t,width);
  const live=screen(p).locator('#opdetLive');
  const bar=live.locator('.prog-fill');
  await update({...base,op_type:'farm_tend',total_items:0,done_items:0,targets:{total:0,states:[]}});
  assert.match(await live.innerText(),/Объём не подтверждён/);
  assert.doesNotMatch(await live.innerText(),/0\s*из\s*0|\d%/);
  assert.equal(await bar.count(),0);
  // The API may derive a positive total from the number of journal events,
  // even though the queue still has no plan size. That cannot be a ratio.
  await update({...base,total_items:null,done_items:0,targets:{total:2,seen:2,states:[{key:'done',n:2,label:'Выполнены'}]}});
  assert.equal(await live.locator('[data-op-read-count]').innerText(),'2');
  assert.match(await live.innerText(),/Объём не подтверждён/);
  assert.doesNotMatch(await live.innerText(),/2\s*из\s*2/);
  assert.equal(await bar.count(),0);
  await update({...base,total_items:null,done_items:7,targets:null,journal_unavailable:true});
  assert.equal(await live.locator('[data-op-read-count]').innerText(),'7');
  assert.match(await live.innerText(),/Журнал временно недоступен/);
  assert.equal(await bar.count(),0);
  await update({...base,total_items:25,done_items:null,targets:null,journal_unavailable:true});
  assert.match(await live.innerText(),/Счётчик не подтверждён/);
  assert.doesNotMatch(await live.innerText(),/0\s*из\s*25/);
  assert.equal(await bar.count(),0);
  await update({...base,targets:{total:25,states:[null,{key:'done',n:8,label:'Выполнены'}]}});
  assert.match(await live.innerText(),/Счётчик не подтверждён/);
  assert.equal(await live.locator('.lf-chip').count(),0);
  assert.equal(await bar.count(),0);
  await update({...base,targets:{total:25,states:[
    {key:'done',n:2,label:'Выполнены'},{key:'done',n:8,label:'Выполнены'}]}});
  assert.match(await live.innerText(),/Счётчик не подтверждён/);
  assert.equal(await bar.count(),0);
  // A queue count and a deduplicated journal count are not one funnel.
  await update({...base,op_type:'check_accounts_health',total_items:31,done_items:10,
    targets:{total:31,seen:1,states:[{key:'waiting',label:'Ожидают',n:21},
      {key:'done',label:'Выполнены',n:1,filter:'ok'},
      {key:'unlogged',label:'Обработаны без записи по цели',n:9}]}});
  assert.equal(await live.locator('[data-op-read-count]').innerText(),'1');
  assert.match(await live.locator('[data-op-evidence-gap]').innerText(),/Счётчик очереди выше на 9/);
  assert.match(await live.innerText(),/Нет подтверждения в журнале 9/);
  assert.doesNotMatch(await live.innerText(),/1\s*из\s*31|Обработаны без записи по цели/);
  assert.equal(await bar.count(),0);
  // A complete next snapshot restores the normal count and queue bar.
  await update({...base,total_items:25,done_items:7,targets:null});
  assert.match(await live.innerText(),/7\s*из\s*25/);
  assert.equal(await bar.count(),1);
  assert.equal(await bar.getAttribute('style'),'width:28%');
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) {
  test(width+'px: catalogue scan counts account attempts rather than target outcomes',async t=>{
    const {p,writes,update}=await fixture(t,width);
    await update({...base,op_type:'reclassify_channels',status:'partial',lifecycle:'partial',
      total_items:31,done_items:31,summary:'Частичный результат',
      targets:{total:31,states:[{key:'unlogged',label:'Обработаны без записи по цели',n:31}]}});
    const card=screen(p);
    await card.locator('#opdetLive').getByText('Обработано аккаунтов',{exact:true}).waitFor({timeout:3500});
    assert.equal(await card.locator('[data-op-read-count]').textContent(),'31');
    assert.doesNotMatch(await card.locator('#opdetLive').textContent(),/Выполнено|Обработаны без записи по цели/);
    await p.evaluate(()=>opDetTab('targets'));
    await card.locator('#opdetJournal').getByText(/По отдельным целям записей нет/).waitFor();
    await p.evaluate(()=>opDetTab('overview'));
    await card.getByText('Частичный результат',{exact:true}).first().waitFor();
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]) {
  test(width+'px: catalogue scan keeps its count units on the narrow live response',async t=>{
    const {p,writes,update,setLive}=await fixture(t,width);
    const states=[{key:'unlogged',label:'Обработаны без записи по цели',n:11}];
    const live={...base,total_items:31,done_items:11,targets:{total:31,states}};
    delete live.op_type; // The production live projection intentionally omits the immutable type.
    const ready=p.waitForResponse(r=>r.url().endsWith('/operation/987?view=live'),{timeout:12000});
    setLive(live);
    await update({...live,op_type:'reclassify_channels',done_items:10});
    const panel=screen(p).locator('#opdetLive');
    assert.match(await panel.innerText(),/10\s*из\s*31/);
    await ready;
    await panel.getByText('11',{exact:true}).waitFor({timeout:3500});
    assert.match(await panel.innerText(),/Обработано аккаунтов/);
    assert.doesNotMatch(await panel.innerText(),/Выполнено|Обработаны без записи по цели/);
    assert.deepEqual(writes,[]);
  });
}

if(!baseline) for(const width of [320,390]) test(width+'px: quiet scheduled Farm receipts fold without hiding errors or history',async t=>{
  const {p,writes,update,updateList}=await fixture(t,width);
  await update({...base,op_type:'farm_tend',status:'done',lifecycle:'done'});
  await updateList([
    {id:987,op_type:'farm_tend',label:'Ферма: первая',status:'done',lifecycle:'done',farm_no_action_receipt:true},
    {id:990,op_type:'farm_tend',label:'Ферма: ошибка',status:'failed',lifecycle:'failed',farm_no_action_receipt:false},
    {id:988,op_type:'farm_tend',label:'Ферма: вторая',status:'done',lifecycle:'done',farm_no_action_receipt:true},
  ]);
  const group=p.locator('#opsList details[data-farm-run-group]');
  assert.match(await group.locator('summary').innerText(),/2 загруженных/);
  assert.equal(await group.locator('#op-row-987').isVisible(),false);
  await p.locator('#opsList > #op-row-990').waitFor({state:'visible'});
  await group.locator('summary').tap();
  assert.equal(await group.locator('#op-row-988').isVisible(),true);
  await p.evaluate(()=>renderOps());
  assert.equal(await group.locator('#op-row-987').isVisible(),true);
  await group.locator('#op-row-987 .li-name').tap();
  assert.match(await screen(p).locator('#opdetBadge').innerText(),/Завершена/);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: live operation refresh preserves only the matching journal focus',async t=>{
  const {p,writes,update,setLive}=await fixture(t,width);
  const snapshot=(n,filter='ok')=>({...base,targets:{total:25,states:[
    {key:'done',n,label:'Выполнены',filter}
  ]}});
  const chip=screen(p).locator('#opdetLive .lf-chip[title="Выполнены"]');
  setLive(snapshot(3));
  await update(snapshot(2));
  await chip.getByText(/Выполнены 2/).waitFor();
  await chip.focus();
  assert.ok(await chip.evaluate(el=>el===document.activeElement));
  await chip.getByText(/Выполнены 3/).waitFor({timeout:11000});
  assert.ok(await chip.evaluate(el=>el===document.activeElement),'same journal shortcut lost focus');
  const filtered=req=>{
    const url=new URL(req.url());
    return req.method()==='GET' && url.pathname==='/api/miniapp/operation/987/log' &&
      url.searchParams.get('status')==='ok';
  };
  const opened=[];
  const watch=req=>{ if(filtered(req)) opened.push(req); };
  p.on('request',watch);
  try {
    const ready=p.waitForResponse(r=>filtered(r.request()));
    await p.keyboard.press('Enter');
    await ready;
    assert.equal(opened.length,1);
  } finally { p.off('request',watch); }
  await chip.focus();
  setLive(snapshot(4,'error'));
  await chip.getByText(/Выполнены 4/).waitFor({timeout:11000});
  assert.equal(await chip.evaluate(el=>el===document.activeElement),false,'changed journal shortcut inherited focus');
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: unresolved community publication asks for review instead of replay',async t=>{
  const {p,writes,update,updateList}=await fixture(t,width);
  const held={...base,op_type:'community_publish',label:'Публикация в сообщество',
    status:'partial',lifecycle:'partial',publication_hold:true,total_items:1,done_items:0,
    project_review_message:'Сверьте публикацию в сообществе перед новым запуском.'};
  await update(held);
  const card=screen(p);
  await card.getByText(held.project_review_message,{exact:true}).waitFor();
  assert.equal(await card.locator('button[onclick*="retryOp("],button[onclick*="openOpClone("]').count(),0);
  await updateList([held,{...held,id:988,op_type:'farm_tend',status:'partial',
    label:'Другая операция',publication_hold:false}]);
  const first=p.locator('#op-row-987'), other=p.locator('#op-row-988');
  await other.waitFor();
  assert.equal(await first.getByText('↺ Целиком',{exact:true}).count(),0);
  await other.getByText('↺ Целиком',{exact:true}).waitFor();
  assert.deepEqual(writes,[]);
});
