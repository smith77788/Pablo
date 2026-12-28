// Actual production-lazy Mini App, synthetic read-only receipts only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
let browser,temp;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'ops-failure-receipt-'));
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});
const receipt=(days=7, fields={})=>({days,finished:8,failed:0,groups:[],groups_total:0,has_more:false,...fields});
const row=(label='Подтверждённая причина',count=2)=>({op_type:'publication',error:label,count,last_at:'2026-12-25T10:00:00Z'});
const partial=(days=7,label,fields={})=>receipt(days,{finished:24,failed:17,groups:[row(label),...Array.from({length:14},(_,i)=>row('Причина '+i,1))],groups_total:16,has_more:true,...fields});
const defer=()=>{let resolve;let promise=new Promise(r=>resolve=r);return {promise,resolve};};
async function fixture(t,width,onRead){
  const p=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());p.setDefaultTimeout(7000);
  const reads=[],writes=[],errors=[];p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'synthetic-owner'}});
    if(route.startsWith('/api/miniapp/operations')){
      if(req.method()!=='GET'){writes.push(route);return r.abort();}
      if(route==='/api/miniapp/operations/failures'){
        const days=Number(u.searchParams.get('days'));reads.push(days);return onRead(r,days,reads.length);
      }
      if(route==='/api/miniapp/operations')return r.fulfill({json:{operations:[],counts:{},total:0}});
    }
    if(route.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(()=>{
    if(window.top!==window.self)return;window.__lzNoIdle=true;const noop=()=>{};
    const wa={initData:'offline',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  await p.evaluate(()=>openOps());
  const section=p.locator('#opsFailures'),body=section.locator('#opsFailBody'),days=section.locator('#opsFailDays');
  await section.locator('summary').tap();
  return {p,body,days,reads,writes,errors};
}
for(const width of [320,390])test(width+'px operation failures require confirmed consistent totals',async t=>{
  const bad=[receipt(7,{failed:2}),{days:7,failed:0,finished:8},receipt(30),receipt(7,{finished:1,failed:2,groups:[row()],groups_total:1}),receipt(7,{failed:1,groups:[row()],groups_total:1}),
    receipt(7,{failed:5,groups:[row()],groups_total:3,has_more:true}),receipt(7,{failed:5,groups:[row()],groups_total:1}),
    partial(7,undefined,{failed:16}),receipt(7,{failed:2,groups:[{...row(),last_at:'bad'}],groups_total:1}),
    partial(7,undefined,{finished:30000,failed:20001,groups_total:10001})];
  const {p,body,reads,writes,errors}=await fixture(t,width,(r,days,n)=>r.fulfill({json:n<=bad.length?bad[n-1]:n===bad.length+1?receipt(days):days===1?receipt(days,{finished:0}):days===7?receipt(days,{failed:2,groups:[row()],groups_total:1}):n===bad.length+3?partial(days):receipt(days,{finished:25000,failed:20001,groups:[row('Предел выборки',20000)],groups_total:1})}));
  for(let i=0;i<bad.length;i++){
    await body.getByText(/Повторить|сорвавшихся операций нет|не завершилось ни одной|Сорвалось/).first().waitFor();
    assert.doesNotMatch(await body.innerText(),/сорвавшихся операций нет|не завершилось ни одной|Сорвалось/);
    await body.getByRole('button',{name:/Повторить/}).tap();
  }
  await body.getByText(/сорвавшихся операций нет/).waitFor();
  await p.locator('#opsFailDays').selectOption('1');
  await body.getByText(/не завершилось ни одной операции/).waitFor();
  await p.locator('#opsFailDays').selectOption('30');
  await body.getByText('Подтверждённая причина',{exact:true}).waitFor();
  assert.match(await body.innerText(),/Сорвалось 17 из 24/);
  assert.match(await body.innerText(),/Показаны 15 частых причин из 16/);
  assert.equal(await body.getByRole('button',{name:'Показать такие операции'}).count(),15);
  await p.locator('#opsFailDays').selectOption('7');
  await body.getByText('Подтверждённая причина',{exact:true}).waitFor();
  assert.match(await body.innerText(),/Сорвалось 2 из 8/);
  await p.locator('#opsFailDays').selectOption('30');
  await body.getByText('Предел выборки',{exact:true}).waitFor();
  assert.match(await body.innerText(),/выборк/);
  assert.deepEqual(reads,[...Array(bad.length+1).fill(7),1,30,7,30]);assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
});
for(const width of [320,390])test(width+'px late old period cannot replace current failure digest',async t=>{
  const started=defer(),release=defer();
  const {p,body,days,reads,writes,errors}=await fixture(t,width,async(r,d)=>{
    if(d===7){started.resolve();await release.promise;return r.fulfill({json:partial(7,'Устаревшая причина')});}
    return r.fulfill({json:partial(d,'Текущая причина')});
  });
  await started.promise;
  try{
    await days.selectOption('30');await body.getByText('Текущая причина',{exact:true}).waitFor();
    release.resolve();await p.waitForTimeout(350);
    assert.match(await body.innerText(),/Текущая причина/);assert.doesNotMatch(await body.innerText(),/Устаревшая причина/);
    assert.deepEqual(reads,[7,30]);assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
  }finally{release.resolve();}
});
for(const width of [320,390])test(width+'px retired owner read cannot paint failure evidence',async t=>{
  const started=defer(),release=defer();
  const {p,body,days,reads,writes,errors}=await fixture(t,width,async(r,d)=>{
    if(d===7){started.resolve();await release.promise;return r.fulfill({json:partial(7,'OLD_OWNER_RECEIPT')});}
    return r.fulfill({json:partial(d,'Новая сводка')});
  });
  await started.promise;
  try{
    await p.evaluate(()=>{TK='replacement-synthetic-owner';});
    release.resolve();await p.waitForTimeout(350);
    assert.doesNotMatch(await body.innerText(),/OLD_OWNER_RECEIPT/);
    await days.selectOption('30');await body.getByText('Новая сводка',{exact:true}).waitFor();
    assert.doesNotMatch(await body.innerText(),/OLD_OWNER_RECEIPT/);
    assert.deepEqual(reads,[7,30]);assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
  }finally{release.resolve();}
});
