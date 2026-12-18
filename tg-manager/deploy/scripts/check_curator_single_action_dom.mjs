import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
const {LAUNCH,chromiumOf}=await import(path.resolve('deploy/scripts/_chrome.mjs'));
const output=fs.mkdtempSync(path.join(os.tmpdir(),'curator-receipts-'));
execFileSync(process.env.PYTHON,['-c','from services.miniapp_lazy import build_dir;import sys; build_dir("mini_app",sys.argv[1])',output]);
const browser=await (await chromiumOf()).launch(LAUNCH);
let failures=0;
try {
for(const [width,height,theme] of [[320,620,'dark'],[390,844,'light']]) {
for(const mode of ['valid','failed','401','changed','replaced','cancel','empty','other','conflict','reject','reject-false','body-empty','body-invalid','body-stale']) {
 const page=await browser.newPage({viewport:{width,height},serviceWorkers:'block'});
 page.setDefaultTimeout(3500);
 const writes=[], errors=[]; let reads=0, auth=0;
 page.on('pageerror',e=>errors.push(e.message));
 try {
 const action=id=>({id,community_id:27,agent_key:'knowledge_curator',kind:['changed','replaced','cancel'].includes(mode)?'intro':'kb_candidate'});
 await page.route('**/*',async r=>{
  const u=new URL(r.request().url()),p=u.pathname;
  if(u.hostname!=='compact.test')return r.abort();
  if(p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
  if(p==='/api/miniapp/auth'){auth++;return r.fulfill({json:{token:'stub',user_id:1}});}
  if(p==='/api/miniapp/cb/community/27')return r.fulfill({json:{community:{id:27,title:'Тестовое сообщество',config:{}}}});
  if(p.endsWith('/27/agents')){reads++;return r.fulfill({json:{actions:[1,2].map(id=>({...action(id),agent:'Куратор',kind_label:'Черновик',title:'Тестовый материал '+id,body:'Нейтральный материал',status:'proposed',status_label:'Предложено',can_apply:true})),agents:[],statuses:{},actions_total:2}});}
  if(p.includes('/27/agent_action/')){
   const id=Number(p.split('/').at(-1)); writes.push([id,r.request().postDataJSON().decision]);
   if(writes.length===1&&mode==='401')return r.fulfill({status:401,json:{error:'synthetic expired'}});
   if(mode==='empty')return r.fulfill({json:{}});
   if(mode==='body-empty')return r.fulfill({status:204});
   if(mode==='body-invalid'||mode==='body-stale')return r.fulfill({status:200,
     headers:{'content-type':'application/json','x-synthetic-late-receipt':mode},body:'{'});

   if(mode.startsWith('reject'))return r.fulfill({json:{ok:mode==='reject'}});
   const status=mode==='failed'||mode==='conflict'?'failed':'applied';
   return r.fulfill({json:{ok:mode!=='failed',action:{...action(mode==='other'?2:id),status,result:'Синтетический итог'}}});
  }
  if(p.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],total:0}});
  const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
  if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return r.fulfill({status:404});
  return r.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
 });
 await page.addInitScript(({colorScheme,mode})=>{
  window.__lzNoIdle=true; const n=()=>{};
  const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme,themeParams:{},
   platform:'android',version:'8.0',ready:n,expand:n,onEvent:n,offEvent:n,setHeaderColor:n,setBackgroundColor:n,setBottomBarColor:n,
   showConfirm:(_,done)=>{if(['changed','replaced','cancel'].includes(mode))window.finishConfirm=done;else done(true);},BackButton:{show:n,hide:n,onClick:n},HapticFeedback:{impactOccurred:n,notificationOccurred:n}};
  Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:n});
  localStorage.setItem('infragram_session_token','stub');
  const parse=Response.prototype.json;
  Response.prototype.json=async function() {
   if(this.headers.get('x-synthetic-late-receipt')==='body-stale')
    await new Promise(resolve=>{window.finishReceipt=resolve;});
   return parse.call(this);
  };
 },{colorScheme:theme,mode});
 await page.goto('http://compact.test/miniapp/');
 await page.evaluate(()=>openCbCommunity(27,'agents'));
 const button=page.getByRole('button',{name:mode.startsWith('reject')?/Отклонить$/:/Применить$/}).first();
 await page.evaluate(()=>{const paint=toast;window.receiptToasts=[];toast=s=>{window.receiptToasts.push(s);paint(s);};});
 await button.waitFor();
 const before=auth;
 if(['changed','replaced','cancel'].includes(mode)){
   await button.click();
   await page.waitForFunction(()=>typeof window.finishConfirm==='function');
   await page.evaluate(mode=>{
     if(mode==='changed')window.Telegram.WebApp.initData='new-synthetic-proof';
     if(mode==='replaced')document.getElementById('cb-pane').innerHTML='<div>Другой экран</div>';
     window.finishConfirm(mode!=='cancel');
   },mode);
   await page.evaluate(()=>new Promise(r=>setTimeout(r,250)));
   assert.deepEqual(writes,[]);
   if(mode==='replaced')assert.equal(await page.locator('#cb-pane').innerText(),'Другой экран');
 } else {
   await button.click();
   if(mode==='401')await page.waitForFunction(()=>document.body.textContent.includes('Вход истёк'));
   else if(mode==='body-stale'){
     await page.waitForFunction(()=>typeof window.finishReceipt==='function');
     await page.evaluate(()=>{window.Telegram.WebApp.initData='new-synthetic-proof';window.finishReceipt();});
     await page.evaluate(()=>new Promise(r=>setTimeout(r,250)));
     assert.equal(reads,1,'stale body cannot refresh');
     assert.deepEqual(await page.evaluate(()=>window.receiptToasts),[]);
   } else {
     for(let i=0; reads<2&&i<200; i++)await new Promise(r=>setTimeout(r,10));
     assert.equal(reads,2,'receipt refreshes the same journal without a write retry');
     const toasts=await page.evaluate(()=>window.receiptToasts);
     if(['empty','other','conflict','reject-false','body-empty','body-invalid'].includes(mode)){
       assert.ok(toasts.some(s=>s.includes('Результат не подтверждён')),JSON.stringify(toasts));
       assert.ok(!toasts.some(s=>s==='Отклонено'||s.startsWith('✅ ')),JSON.stringify(toasts));
     } else assert.ok(toasts.includes(mode==='reject'?'Отклонено':(mode==='failed'?'⚠️ ':'✅ ')+'Синтетический итог'),JSON.stringify(toasts));
   }
   assert.deepEqual(writes,[[1,mode.startsWith('reject')?'reject':'apply']]);
   assert.equal(auth,before);
 }
 assert.deepEqual(errors,[]);
 console.log('GREEN',width,mode);
 } catch(e){failures++;console.error('RED',width,mode,e.message,'writes',JSON.stringify(writes),'reads',reads,'auth',auth);}
 finally{await page.close();}
}
}
} finally {await browser.close();fs.rmSync(output,{recursive:true,force:true});}
if(failures)process.exitCode=1;
