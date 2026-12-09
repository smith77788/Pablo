// Existing restriction-check launcher and real production-lazy UI, with a fully
// synthetic queue + journal and no live requests or durable production writes.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const entry='/api/miniapp/check_owned_restrictions';
const base='/api/miniapp/operation/';
const created='2026-12-06T10:00:01+00:00';
const started='2026-12-06T10:00:06+00:00';
const finished='2026-12-06T10:00:29+00:00';
const seconds=(from,to)=>(Date.parse(to)-Date.parse(from))/1000;
const outcomes={
  done:{name:'Завершена',done:3,ok:3,bad:0,width:320},
  partial:{name:'Частичный результат',done:3,ok:2,bad:1,width:390},
  failed:{name:'Ошибка',done:1,ok:0,bad:1,width:320},
};
const toLabel={done:'Готово',partial:'Частично',failed:'Ошибка'};
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'operation-launch-acceptance-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
const defer=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {resolve,promise};};
async function fixture(t,width, id) {
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,timezoneId:'UTC',serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const observed=[],writes=[];
  const store=new Map(), journal=new Map();
  const launchSeen=defer(),launchRelease=defer();
  let readFail=false,blocks=0;
  await p.route('**/*',async r=>{
    const req=r.request(), u=new URL(req.url()), route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') {blocks++;return r.abort();}
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'synthetic-owner'}});
    if(route===entry+'/targets') return r.fulfill({json:{channels:3,bots:0,total:3}});
    if(route===entry && req.method()==='POST') {
      writes.push({route,method:req.method(),body:req.postDataJSON(),auth:req.headers()['authorization']});
      launchSeen.resolve();
      await launchRelease.promise;
      store.set(id,{operation_id:id,id:Number(id),op_type:'check_owned_restrictions',status:'pending',lifecycle:'waiting',
        label:'Проверка ограничений',created_at:created,total_items:3,done_items:0});
      observed.push('accepted');
      return r.fulfill({status:200,json:{op_id:id}});
    }
    if(route===base+id) {
      assert.equal(req.method(),'GET');
      const row=store.get(id);
      if(readFail) {
        readFail=false;observed.push('GET:failed_transport');
        return r.fulfill({status:500,json:{error:'offline fixture error'}});
      }
      if (!row) return r.fulfill({status:404,json:{error:'Не найдено'}});
      observed.push('GET:'+row.status);
      return r.fulfill({json:row});
    }
    if(route===base+id+'/log') {
      assert.equal(req.method(),'GET');
      const logs=journal.get(id)||[];
      observed.push('journal:'+logs.length);
      return r.fulfill({json:{logs,total:logs.length,counts:{
        ok:logs.filter(x=>x.status==='ok').length,error:logs.filter(x=>x.status==='error').length,
      }}});
    }
    if(route==='/api/miniapp/operations'&&u.searchParams.get('op_type')==='check_owned_restrictions') {
      return r.fulfill({json:{operations:[...store.values()],total:store.size}});
    }
    if(route.startsWith('/api/')) {
      if((route.startsWith(base)||route===entry)&&req.method()!=='GET') writes.push({route,method:req.method()});
      return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(({width,created})=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    window.fixtureNow=Date.parse(created);
    Date.now=()=>window.fixtureNow;
    const set=window.setTimeout,clear=window.clearTimeout,timers=new Map();
    let seq=90000;
    window.setTimeout=(fn,ms,...args)=>{
      if(ms!==8000) return set(fn,ms,...args);
      const id=++seq;timers.set(id,()=>fn(...args));return id;
    };
    window.clearTimeout=id=>{if(!timers.delete(id)) clear(id);};
    window.pollCount=()=>timers.size;
    window.tickOp=()=>{
      const selected=timers.entries().next().value;
      if(!selected) throw Error('operation poll not scheduled');
      timers.delete(selected[0]);return selected[1]();
    };
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:fn=>{window.fixtureBack=fn;}}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },{width,created});
  const showLauncher=async()=>{
    await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
    await p.evaluate(()=>openShieldCheck());
    await p.locator('#shRunBtn').waitFor();
  };
  await p.goto('https://fixture.invalid/miniapp/');
  await showLauncher();
  const running=()=>Object.assign(store.get(id),{status:'running',lifecycle:'running',started_at:started,duration_s:2,done_items:1});
  const terminal=(phase,o)=>{
    const err=phase==='done'?'':phase==='partial'?'Одна цель не подтверждена':'Проверка прервана';
    Object.assign(store.get(id),{status:phase,lifecycle:phase,finished_at:finished,duration_s:seconds(started,finished),
      done_items:o.done,error_msg:err,summary:err||'Проверка завершена',
      targets:{total:3,states:[
        {key:'done',label:'Выполнены',n:o.ok},{key:'failed',label:'Ошибка',n:o.bad},
      ]}});
    journal.set(id,Array.from({length:o.done},(_,i)=>({id:i+1,target:'Тестовая сущность '+(i+1),
      status:i<o.ok?'ok':'error',message:i<o.ok?'Подтверждено':err,created_at:finished})));
    observed.push('fixture_persist:'+phase);
  };
  return {p,writes,observed,launchSeen,launchRelease,showLauncher,running,terminal,
    failRead:()=>{readFail=true;},blocked:()=>blocks};
}
const detail=p=>p.locator('#s-opdetail.show');
const live=p=>detail(p).locator('#opdetLive');
const badge=p=>detail(p).locator('#opdetBadge');
const wall=p=>detail(p).locator('[data-op-wall]');
const attempt=p=>detail(p).locator('[data-op-attempt]');
const timer=p=>p.waitForFunction(()=>window.pollCount()===1);
const tick=p=>p.evaluate(()=>window.tickOp());
const row=(p,name)=>detail(p).getByText(name,{exact:true}).locator('..').locator('.row-val');

for(const [i,[phase,outcome]] of Object.entries(outcomes).entries()) {
  test(outcome.width+'px launch→accepted→running→durable '+phase+' through actual UI',async t=>{
    const id=String(701+i);
    const {p,writes,observed,launchSeen,launchRelease,showLauncher,running,terminal,failRead,blocked}=await fixture(t,outcome.width,id);
    const start=p.locator('#shRunBtn');
    await start.tap();
    await launchSeen.promise;
    assert.equal(await start.isDisabled(),true);
    assert.match((await start.textContent()).trim(),/Ставлю в очередь|^⏳$/);
    assert.equal(await detail(p).count(),0);
    assert.deepEqual(observed,[]);
    launchRelease.resolve();
    await badge(p).getByText(/В очереди/).waitFor();
    assert.match(await live(p).textContent(),/0\s*из 3/);
    assert.match(await row(p,'Создано').textContent(),/10:00:01/);
    assert.match(await wall(p).textContent(),/Всего с создания: 0 с/);
    assert.equal(await attempt(p).count(),0);
    assert.equal(await row(p,'Завершено').count(),0);
    await timer(p);
    running();
    await p.evaluate(at=>{window.fixtureNow=Date.parse(at)+2000;},started);
    await tick(p);
    await badge(p).getByText(/Выполняется/).waitFor();
    assert.match(await live(p).textContent(),/1\s*из 3/);
    assert.match(await wall(p).textContent(),/Всего с создания: 7 с/);
    assert.match(await attempt(p).textContent(),/Текущая попытка: 2 с\s*· с 10:00/);
    await timer(p);
    if(phase==='partial') {
      failRead();
      await tick(p);
      assert.equal(await badge(p).textContent(),'Не обновлено');
      assert.match(await live(p).textContent(),/состояние и сроки не подтверждены/);
      assert.equal(await row(p,'Завершено').count(),0);
      await detail(p).locator('#opdetFresh').getByText('Обновить',{exact:true}).tap();
      await badge(p).getByText(/Выполняется/).waitFor();
      await timer(p);
    }
    terminal(phase,outcome);
    await p.evaluate(at=>{window.fixtureNow=Date.parse(at)+86_400_000;},finished);
    await tick(p);
    await badge(p).getByText(new RegExp(outcome.name)).waitFor();
    assert.match(await row(p,'Завершено').textContent(),/10:00:29/);
    assert.match(await wall(p).textContent(),/Всего с создания: 28 с.*включая ожидание/);
    assert.equal(await attempt(p).count(),0);
    assert.match(await live(p).textContent(),new RegExp(outcome.ok+'\\s*из 3'));
    const journal=detail(p).locator('#opdetJournal');
    await journal.getByText('Тестовая сущность 1',{exact:true}).waitFor();
    assert.equal(await p.evaluate(()=>window.pollCount()),0);
    await p.reload();
    await p.evaluate(at=>{window.fixtureNow=Date.parse(at)+86_400_000;},finished);
    await showLauncher();
    const latest=p.locator('#shOpsList .li').first();
    await latest.getByText(toLabel[phase],{exact:false}).waitFor();
    await latest.locator('.li-name').tap();
    await badge(p).getByText(new RegExp(outcome.name)).waitFor();
    assert.match(await detail(p).locator('#opdetTitle').textContent(),new RegExp('#'+id+'$'));
    assert.match(await row(p,'Завершено').textContent(),/10:00:29/);
    assert.match(await wall(p).textContent(),/Всего с создания: 28 с/);
    assert.equal(await attempt(p).count(),0);
    await journal.getByText('Тестовая сущность 1',{exact:true}).waitFor();
    assert.deepEqual(writes,[{route:entry,method:'POST',body:{},auth:'Bearer synthetic-owner'}]);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    t.diagnostic(JSON.stringify({
      terminal:phase,fixtureQueueSeconds:seconds(created,started),fixtureExecutionSeconds:seconds(started,finished),
      fixtureCreatedToTerminalSeconds:seconds(created,finished),fixtureStatusReads:observed.filter(x=>x.startsWith('GET:')),
      persistedReload:true,mockLaunchPosts:1,abortedExternalRequests:blocked(),
    }));
  });
}
