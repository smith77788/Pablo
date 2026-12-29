// Actual production-lazy, synthetic read-only warning receipts.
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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'guard-warning-receipt-'));
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});
const row=user_id=>({user_id,warns:2,updated_at:'2026-12-25T10:00:00Z'});
const receipt=(warnings=[],total=warnings.length,offset=0)=>({warnings,total,page:{offset,limit:50,shown:warnings.length,has_more:offset+warnings.length<total,total}});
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
    if(route.startsWith('/api/miniapp/guard')){
      if(req.method()!=='GET'){writes.push(route);return r.abort();}
      if(route==='/api/miniapp/guard/chats')return r.fulfill({json:{chats:[{chat_id:-1001,title:'Чат A',settings:{},is_active:true},{chat_id:-1002,title:'Чат B',settings:{},is_active:true}],total:2,defaults:{}}});
      const id=Number(route.split('/')[5]),off=Number(u.searchParams.get('offset'));
      reads.push([id,off]);return onRead(r,id,off,reads.length);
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
  await p.evaluate(()=>openChatGuard());
  const body=p.locator('#guardBody'),box=p.locator('#guardWarnBox');
  async function open(name){await body.getByText(name,{exact:true}).tap();}
  async function read(){await body.getByRole('button',{name:/Предупреждения в этом чате/}).tap();}
  return {p,body,box,reads,writes,errors,open,read};
}
for(const width of [320,390])test(width+'px confirmed warning envelopes only',async t=>{
 const bad=[{},receipt([],1),receipt([row(111)],2),{...receipt([row(111)]),page:{offset:50,limit:50,shown:1,total:1,has_more:false}},
   receipt([{...row(111),updated_at:false}]),receipt([{...row(111),updated_at:{toString:null,valueOf:null}}]),receipt([{user_id:111,warns:2}]),receipt([{...row(111),updated_at:'bad'}]),
   ...['1','2026-12-25','2026-02-30T10:00:00Z','2025-02-29T10:00:00+00:00','2026-12-25T24:00:00Z','2026-12-25T10:00:00+24:00','2026-12-25T10:00:00','2026-12-25T10:00:00Z\n','1900-02-29T10:00:00Z','2026-13-01T10:00:00Z'].map(updated_at=>receipt([{...row(111),updated_at}]))];
 const fifty=Array.from({length:50},(_,i)=>row(200+i));
 fifty[0].updated_at=null;
 fifty[1].updated_at='2026-12-25T10:00:00.123456+00:00';
 fifty[2].updated_at='2026-12-25T10:00:00+02:00';
 fifty[3].updated_at='2024-02-29T10:00:00.000001Z';
 const {p,body,box,reads,writes,errors,open,read}=await fixture(t,width,(r,_id,off,n)=>r.fulfill({json:n<=bad.length?bad[n-1]:n===bad.length+1?receipt():off?(n===bad.length+5?receipt([row(998),row(999)],52,off):receipt([row(999)],51,off)):receipt(fifty,51)}));
 await open('Чат A');await read();
 for(let i=0;i<bad.length;i++){
   await box.getByText(/Повторить|Предупреждений ни у кого нет|Показано/).first().waitFor();
   assert.doesNotMatch(await box.innerText(),/Предупреждений ни у кого нет|Показано/);
   assert.equal(await box.getByRole('button',{name:'Снять'}).count(),0);
   await box.getByRole('button',{name:/Повторить/}).tap();
 }
 await box.getByText('Предупреждений ни у кого нет.').waitFor();
 await read();await box.getByText(/Показано 50 из 51/).waitFor();
 assert.match(await box.innerText(),/ID 200 · 2 предупреждения\s*Снять/);
 for(const id of [201,202,203]) assert.match(await box.innerText(),new RegExp('ID '+id+' · 2 предупреждения\\s+\\d+ дн назад'));
 await box.getByRole('button',{name:/Показать ещё/}).tap();
 await box.getByText(/ID 999/).waitFor();
 assert.match(await box.innerText(),/Показано 51 из 51/);
 await read();await box.getByText(/Показано 50 из 51/).waitFor();
 await box.getByRole('button',{name:/Показать ещё/}).tap();
 await box.getByRole('button',{name:/Повторить/}).waitFor();
 assert.equal(await box.getByRole('button',{name:'Снять'}).count(),0);
 await p.evaluate(()=>_guardRender());
 assert.equal(await box.getByRole('button',{name:'Снять'}).count(),0);
 assert.doesNotMatch(await box.innerText(),/Предупреждений ни у кого нет/);
 assert.deepEqual(reads,[...Array(bad.length+2).fill([-1001,0]),[-1001,50],[-1001,0],[-1001,50]]);
 assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
 assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
});
for(const width of [320,390])test(width+'px old chat success and error cannot contaminate current warning receipt',async t=>{
 const g=defer(),h=defer(),started=defer(),started2=defer();
 const {p,body,box,reads,writes,errors,open,read}=await fixture(t,width,async(r,id,off,n)=>{
   if(n===1){started.resolve();await g.promise;return r.fulfill({json:receipt([row(111)])});}
   if(n===3){started2.resolve();await h.promise;return r.fulfill({status:422,json:{error:'old error'}});}
   return r.fulfill({json:receipt([row(id===-1002?222:333)])});
 });
 await open('Чат A');await read();await started.promise;
 await body.getByRole('button',{name:/Все чаты/}).tap();await open('Чат B');await read();
 await box.getByText(/ID 222/).waitFor();
 g.resolve();await p.waitForTimeout(250);await p.evaluate(()=>_guardRender());
 assert.match(await box.innerText(),/ID 222/);assert.doesNotMatch(await box.innerText(),/ID 111/);
 await body.getByRole('button',{name:/Все чаты/}).tap();await open('Чат A');await read();await started2.promise;
 await body.getByRole('button',{name:/Все чаты/}).tap();await open('Чат B');await read();await box.getByText(/ID 222/).waitFor();
 h.resolve();await p.waitForTimeout(250);await p.evaluate(()=>_guardRender());
 assert.match(await box.innerText(),/ID 222/);assert.doesNotMatch(await box.innerText(),/old error/);
 assert.deepEqual(reads,[[-1001,0],[-1002,0],[-1001,0],[-1002,0]]);assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
});
for(const width of [320,390])test(width+'px retired owner warning receipt cannot paint',async t=>{
 const g=defer(),started=defer();
 const {p,box,reads,writes,errors,open,read}=await fixture(t,width,async(r,id,off,n)=>{
   if(n===1){started.resolve();await g.promise;return r.fulfill({json:receipt([row(111)])});}
   return r.fulfill({json:receipt([row(444)])});
 });
 await open('Чат A');await read();await started.promise;
 await p.evaluate(()=>{TK='synthetic-new-owner';});g.resolve();await p.waitForTimeout(250);
 assert.doesNotMatch(await box.innerText(),/ID 111/);
 await read();await box.getByText(/ID 444/).waitFor();
 assert.deepEqual(reads,[[-1001,0],[-1001,0]]);assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
});
