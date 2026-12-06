// Real production-lazy operation UI; fixture-driven browser visibility and status GETs.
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
let browser,temp;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'operation-poll-visibility-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,open=true,targets=false) {
  const p=await browser.newPage({viewport:{width,height:810},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const reads=[],views=[],writes=[],journals=[];
  let blocked, blockedJournal, state='running', journalStatus=200, authCalls=0;
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url());
    if (u.pathname.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if (u.hostname!=='fixture.invalid') return r.abort();
    if(u.pathname==='/api/miniapp/auth') return r.fulfill({json:{token:'synthetic-owner-'+(++authCalls)}});
    const m=u.pathname.match(/^\/api\/miniapp\/operation\/(\d+)(\/log)?$/);
    if(m) {
      if(req.method()!=='GET') writes.push([u.pathname,req.method()]);
      if(m[2]) {
        const request={offset:Number(u.searchParams.get('offset')),filter:u.searchParams.get('status')};
        journals.push(request);
        const hold=blockedJournal;
        if(hold) {blockedJournal=null;hold.arrive();await hold.wait;}
        if(journalStatus!==200) {
          const status=journalStatus;
          if(status===401) journalStatus=200;
          return r.fulfill({status,json:{error:'Журнал недоступен'}});
        }
        const title=request.offset?'Вторая запись':request.filter?'Только ошибка':'Первая запись';
        return r.fulfill({json:{logs:[{target:title,status:request.filter?'error':'ok'}],
          total:request.filter?1:2,counts:{ok:1,error:1}}});
      }
      const op=m[1], serial=reads.push(op);
      views.push(u.searchParams.get('view'));
      const hold=blocked;
      if(hold) {blocked=null;hold.arrive();await hold.wait;}
      return r.fulfill({json:{operation_id:op,id:Number(op),label:'Проверка '+op,op_type:'test',
        status:state,lifecycle:state,total_items:100,done_items:serial,
        ...(targets?{targets:{total:2,states:[{key:'failed',label:'Ошибки целей',n:1,filter:'error'}]}}:{})}});
    }
    if(u.pathname.startsWith('/api/')) return r.fulfill({json:{ok:true,rows:[],items:[],stats:{}}});
    const f=path.resolve(temp,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(()=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const set=window.setTimeout,clear=window.clearTimeout,timers=new Map();
    let hidden=false, clockId=90000;
    Object.defineProperty(document,'hidden',{get:()=>hidden});
    Object.defineProperty(document,'visibilityState',{get:()=>hidden?'hidden':'visible'});
    window.setDocumentHidden=value=>{
      if(hidden===value) return;
      hidden=value;
      document.dispatchEvent(new Event('visibilitychange'));
    };
    window.setTimeout=(cb,ms,...args)=>{
      if(ms!==8000) return set(cb,ms,...args);
      const id=++clockId;timers.set(id,()=>cb(...args));return id;
    };
    window.clearTimeout=id=>{if(!timers.delete(id)) clear(id);};
    window.pendingPolls=()=>timers.size;
    window.onePoll=()=>{
      const picked=timers.entries().next().value;
      if(!picked) return;
      timers.delete(picked[0]);
      return picked[1]();
    };
    const noop=()=>{};
    const wa={initData:'offline',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:fn=>{window.fixtureBack=fn;}}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request > 0 && !window.loadSummary.pending);
  if(open) await p.evaluate(()=>openOpDetail('987'));
  return {p,reads,views,writes,journals,setJournalStatus:value=>{journalStatus=value;},
    open:()=>p.evaluate(()=>openOpDetail('987')),
    setStatus:value=>{state=value;},hold:()=>gate(h=>{blocked=h;}),holdJournal:()=>gate(h=>{blockedJournal=h;})};
  function gate(set) {
    let arrive,release;
    const arrived=new Promise(r=>{arrive=r;}),wait=new Promise(r=>{release=r;});
    set({arrive,wait});
    return {arrived,release};
  }
}
const hidden=(p,value)=>p.evaluate(v=>window.setDocumentHidden(v),value);
const expire=p=>p.evaluate(()=>window.onePoll());
const timerCount=p=>p.evaluate(()=>window.pendingPolls());
const detail=p=>p.locator('#s-opdetail.show');

for(const width of [320,390]) {
  test(width+'px: no status GET while browser tab hidden; one catch-up on return',async t=>{
    const {p,reads,views,writes}=await fixture(t,width);
    assert.deepEqual(reads,['987']);
    assert.equal(await timerCount(p),1);
    await hidden(p,true);
    for(let i=0;i<3;i++) await expire(p);
    if(baseline) {
      assert.deepEqual(reads,['987','987','987','987']);
      assert.equal(await timerCount(p),1);
      t.diagnostic('hidden GETs: 3');
      return;
    }
    assert.deepEqual(reads,['987']);
    assert.equal(await timerCount(p),0);
    await hidden(p,false);
    await p.waitForFunction(()=>window.pendingPolls()===1);
    assert.deepEqual(reads,['987','987']);
    assert.deepEqual(views,[null,'live']);
    await p.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(r)));
    assert.equal(reads.length,2);
    assert.deepEqual(writes,[]);
    t.diagnostic('hidden GETs: 0; foreground catch-up GETs: 1');
  });
}
if(!baseline) {
  test('unchanged live refresh stays narrow; a status change loads full detail once',async t=>{
    const {p,views,writes,setStatus}=await fixture(t,390);
    await expire(p);
    assert.deepEqual(views,[null,'live']);
    assert.match(await detail(p).locator('#opdetLive').textContent(),/2\s*из 100/);
    setStatus('done');
    await expire(p);
    await detail(p).locator('#opdetBadge').getByText(/Завершена/).waitFor();
    assert.deepEqual(views,[null,'live','live',null]);
    assert.equal(await timerCount(p),0);
    assert.deepEqual(writes,[]);
  });
  test('an in-flight status poll is not duplicated by hiding and showing the same operation',async t=>{
    const {p,reads,writes,hold}=await fixture(t,320);
    const pending=hold();
    await p.evaluate(()=>{window.stalePoll=window.onePoll();});
    await pending.arrived;
    try {
      await hidden(p,true);
      await hidden(p,false);
      assert.deepEqual(reads,['987','987']);
      assert.equal(await timerCount(p),0);
    } finally {pending.release();}
    await p.evaluate(()=>window.stalePoll);
    assert.equal(await timerCount(p),1);
    assert.deepEqual(reads,['987','987']);
    assert.deepEqual(writes,[]);
  });
  test('closing during a poll and opening another operation cannot repaint or restart the old one',async t=>{
    const {p,reads,writes,hold}=await fixture(t,390);
    const pending=hold();
    await p.evaluate(()=>{window.stalePoll=window.onePoll();});
    await pending.arrived;
    try {
      await p.evaluate(()=>window.fixtureBack());
      await p.locator('#s-home.show').waitFor();
      assert.equal(await timerCount(p),0);
      await p.evaluate(()=>openOpDetail('988'));
      await detail(p).getByText('Проверка 988 · #988').waitFor();
      assert.deepEqual(reads,['987','987','988']);
    } finally {pending.release();}
    await p.evaluate(()=>window.stalePoll);
    assert.equal(await timerCount(p),1);
    assert.match(await detail(p).locator('#opdetLive').textContent(),/3\s*из 100/);
    await p.evaluate(()=>goTab('bots'));
    await p.locator('#s-bots.show').waitFor();
    await p.waitForFunction(()=>window.pendingPolls()===0);
    await hidden(p,true);
    await hidden(p,false);
    await expire(p);
    assert.deepEqual(reads,['987','987','988']);
    assert.deepEqual(writes,[]);
  });
  test('another screen covering the card pauses it; Back resumes the existing card once',async t=>{
    const {p,reads,writes}=await fixture(t,320);
    await p.evaluate(()=>openWorkspaces());
    await p.locator('#s-workspaces.show').waitFor();
    await p.waitForFunction(()=>window.pendingPolls()===0);
    await expire(p);
    assert.deepEqual(reads,['987']);
    await p.evaluate(()=>window.fixtureBack());
    await detail(p).waitFor();
    await p.waitForFunction(()=>window.pendingPolls()===1);
    assert.deepEqual(reads,['987','987']);
    assert.deepEqual(writes,[]);
  });
}

async function cover(p) {
  await p.evaluate(()=>openWorkspaces());
  await p.locator('#s-workspaces.show').waitFor();
}
async function uncover(p) {
  await p.evaluate(()=>window.fixtureBack());
  await detail(p).waitFor();
}
for (const status of [200,401,503]) {
  test('covered operation retains the initial journal result ('+status+') on Back',async t=>{
    const {p,journals,writes,setJournalStatus,holdJournal}=await fixture(t,320,false);
    setJournalStatus(status);
    const hold=holdJournal();
    await p.evaluate(()=>{window.pendingJournal=openOpDetail('987');});
    await hold.arrived;
    try { await cover(p); } finally { hold.release(); }
    await p.evaluate(()=>window.pendingJournal);
    const settledReads=journals.length;
    await uncover(p);
    const journal=detail(p).locator('#opdetJournal');
    assert.doesNotMatch(await journal.textContent(),/Загружаем журнал/);
    if(status!==503) {
      assert.match(await journal.textContent(),/Первая запись/);
    } else {
      const retry=journal.getByRole('button',{name:'Повторить загрузку журнала'});
      assert.equal(await retry.count(),1);
      setJournalStatus(200);
      await retry.click();
      await journal.getByText('Первая запись',{exact:true}).waitFor();
    }
    assert.equal(journals.length,settledReads+Number(status===503),'Back does not restart the journal; manual retry reads once');
    assert.ok(journals.every(x=>x.offset===0&&x.filter===null));
    assert.deepEqual(writes,[]);
  });
}
test('covered operation retains the requested filter and page without stuck loading',async t=>{
  const {p,journals,writes,holdJournal}=await fixture(t,390);
  const journal=detail(p).locator('#opdetJournal');
  async function completeCovered(trigger) {
    const hold=holdJournal();
    await p.evaluate(trigger);
    await hold.arrived;
    try { await cover(p); } finally { hold.release(); }
    await p.evaluate(()=>window.pendingJournal);
    await uncover(p);
  }
  await completeCovered(()=>{window.pendingJournal=loadMoreOpLog();});
  assert.match(await journal.textContent(),/Вторая запись/);
  await completeCovered(()=>{window.pendingJournal=filterOpLog('error');});
  assert.match(await journal.textContent(),/Только ошибка/);
  assert.doesNotMatch(await journal.textContent(),/Первая запись|Вторая запись/);
  assert.deepEqual(journals,[{offset:0,filter:null},{offset:1,filter:null},{offset:0,filter:'error'}]);
  assert.deepEqual(writes,[]);
});

test('a target filter chosen before journal mount wins over the delayed unfiltered page',async t=>{
  const {p,journals,writes,holdJournal}=await fixture(t,390,false,true);
  const hold=holdJournal();
  await p.evaluate(()=>{window.pendingJournal=openOpDetail('987');});
  await hold.arrived;
  try {
    const filtered=p.waitForResponse(r=>r.url().includes('/log?')&&new URL(r.url()).searchParams.get('status')==='error');
    await detail(p).getByRole('button',{name:/Ошибки целей/}).click();
    await filtered;
    const journal=detail(p).locator('#opdetJournal');
    await journal.getByText('Только ошибка',{exact:true}).waitFor({timeout:3000});
  } finally {hold.release();}
  await p.evaluate(()=>window.pendingJournal);
  const result=await detail(p).locator('#opdetJournal').textContent();
  assert.match(result,/Только ошибка/);
  assert.doesNotMatch(result,/Первая запись/);
  assert.deepEqual(journals,[{offset:0,filter:null},{offset:0,filter:'error'}]);
  assert.deepEqual(writes,[]);
});
