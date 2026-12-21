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
for(const mode of ['same','proof','hidden','return-same','return-proof','other-view','other-render','refresh','new-refresh','pending-selection','changed-selection']) {
 const page=await browser.newPage({viewport:{width,height},serviceWorkers:'block'});
 page.setDefaultTimeout(3500);
 const writes=[], errors=[]; let reads=0, auth=0, release;
 const held = new Promise(r=>release=r);
 page.on('pageerror',e=>errors.push(e.message));
 try {
 const action=id=>({id,community_id:27,agent_key:'knowledge_curator',kind:'kb_candidate'});
 await page.route('**/*',async r=>{
  const u=new URL(r.request().url()),p=u.pathname;
  if(u.hostname!=='compact.test')return r.abort();
  if(p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
  if(p==='/api/miniapp/auth'){auth++;return r.fulfill({json:{token:'stub',user_id:1}});}
  if(p==='/api/miniapp/cb/community/27')return r.fulfill({json:{community:{id:27,title:'Тестовое сообщество',config:{}}}});
  if(p.endsWith('/27/agents')){reads++;if(reads===2)await held;return r.fulfill({json:{actions:[1,2].map(id=>({...action(id),agent:'Куратор',kind_label:'Черновик',title:'Тестовый материал '+id,body:'Нейтральный материал',status:'proposed',status_label:'Предложено',can_apply:true})),agents:[],statuses:{},actions_total:2}});}
  if(p.includes('/27/agent_action/')){
   const id=Number(p.split('/').at(-1)); writes.push([id,r.request().postDataJSON().decision]);
   if(writes.length===1&&mode==='401')return r.fulfill({status:401,json:{error:'synthetic expired'}});
   if(writes.length===1&&mode==='empty')return r.fulfill({json:{}});
   return r.fulfill({json:{ok:true,action:{...action(mode==='other'?2:id),status:'applied'}}});
  }
  if(p.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],total:0}});
  const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
  if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return r.fulfill({status:404});
  return r.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
 });
 await page.addInitScript(colorScheme=>{
  if(window!==window.top)return;
  window.__lzNoIdle=true; const n=()=>{};
  const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme,themeParams:{},
   platform:'android',version:'8.0',ready:n,expand:n,onEvent:n,offEvent:n,setHeaderColor:n,setBackgroundColor:n,setBottomBarColor:n,
   showConfirm:(_,done)=>done(true),BackButton:{show:n,hide:n,onClick:n},HapticFeedback:{impactOccurred:n,notificationOccurred:n}};
  Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:n});
  localStorage.setItem('infragram_session_token','stub');
 },theme);
 await page.goto('http://compact.test/miniapp/');
 await page.evaluate(()=>openCbCommunity(27,'agents'));
 await page.getByRole('button',{name:'Выбрать видимые (до 20)'}).click();
 const body=page.locator('#cb-pane');
 await assert.doesNotReject(()=>body.getByText('Нейтральный материал').first().waitFor());
 if(mode==='changed-selection'){
   const rows=body.locator('[data-cb-knowledge-id]');
   await rows.nth(1).uncheck();
   await page.evaluate(()=>{
     Telegram.WebApp.showConfirm=(_,done)=>{window.curatorResolve=done;};
     window.curatorPending=document.querySelector('[data-cb-knowledge-apply]').onclick();
   });
   await page.waitForFunction(()=>typeof window.curatorResolve==='function');
   await rows.nth(0).uncheck();
   await rows.nth(1).check(); // Same count, different material.
   release();
   await page.evaluate(async()=>{window.curatorResolve(true);await window.curatorPending;});
   assert.deepEqual(writes,[],'changed selection needs fresh confirmation');
   assert.equal(reads,1);
   assert.match(await page.locator('body').innerText(),/Выбор изменился/);
   assert.equal(await rows.nth(1).isChecked(),true);
   const apply=body.getByRole('button',{name:'Применить выбранные'});
   assert.equal(await apply.isEnabled(),true);
   await page.evaluate(async()=>{
     Telegram.WebApp.showConfirm=(_,done)=>done(true);
     await document.querySelector('[data-cb-knowledge-apply]').onclick();
   });
   assert.deepEqual(writes,[[2,'apply_knowledge']]);
   assert.equal(reads,2);
   assert.deepEqual(errors,[]);
   console.log('GREEN',width,mode);
   continue;
 }
 if(mode==='pending-selection'){
   // Refresh the same journal while the old confirmation is still unresolved.
   await page.evaluate(()=>{
     window.Telegram.WebApp.showConfirm=(_,done)=>{window.curatorResolve=done;};
     window.curatorOldApply=document.querySelector('[data-cb-knowledge-apply]');
     window.curatorPending=window.curatorOldApply.onclick();
     void cbAgentsFilter('proposed');
   });
   release();
   await page.waitForFunction(()=>{
     const button=document.querySelector('[data-cb-knowledge-apply]');
     return button && button!==window.curatorOldApply;
   });
   const apply=body.getByRole('button',{name:'Применить выбранные'});
   await body.locator('[data-cb-knowledge-id]').first().check();
   assert.equal(await apply.isEnabled(),false);
   await page.evaluate(async()=>{window.curatorResolve(false);await window.curatorPending;});
   assert.equal(await apply.isEnabled(),true,'new selection remains disabled after old confirmation is dismissed');
   assert.equal(await body.locator('[data-cb-knowledge-id]:checked').count(),1);
   assert.equal(reads,2);
   assert.deepEqual(writes,[]);
   assert.deepEqual(errors,[]);
   console.log('GREEN',width,mode);
   continue;
 }
 if(mode.startsWith('return-')){
   const focusEvents=await page.evaluate(async mode=>{
     let focus=0;
     window.addEventListener('focus',()=>focus++);
     push('s-ops');
     assertCovered();
     if(mode==='return-proof')Telegram.WebApp.initData='new-synthetic-proof';
     back();
     if(!document.getElementById('s-cbc').classList.contains('show'))throw Error('Back did not return to curator');
     await new Promise(r=>requestAnimationFrame(r));
     return focus;
     function assertCovered(){
       if(document.getElementById('s-cbc').classList.contains('show'))throw Error('Curator was not covered');
     }
   },mode);
   assert.equal(focusEvents,0);
   const applying=body.getByRole('button',{name:'Применить выбранные'});
   if(mode==='return-proof'){
     assert.equal(await body.getByText('Нейтральный материал').count(),0,'Back revealed a previous-proof journal');
     assert.equal(await applying.count(),0);
     assert.match(await body.innerText(),/Сеанс изменился/);
   } else {
     assert.equal(await body.getByText('Нейтральный материал').count(),2);
     assert.equal(await applying.isEnabled(),true);
     assert.equal(await body.locator('[data-cb-knowledge-id]:checked').count(),2);
   }
   assert.equal(reads,1);
   assert.deepEqual(writes,[]);
   assert.deepEqual(errors,[]);
   console.log('GREEN',width,mode);
   continue;
 }
 if(mode==='hidden')await page.evaluate(()=>document.getElementById('cb-pane').closest('.screen').classList.remove('show'));
 if(mode==='other-view')await page.evaluate(()=>{CB.tab='overview';document.getElementById('cb-pane').textContent='Другая вкладка';});
 if(mode==='other-render')await page.evaluate(()=>{document.getElementById('cb-pane').innerHTML='<div>Другая вкладка</div>';});
 if(mode==='refresh'||mode==='new-refresh'){
   await page.evaluate(mode=>{
     if(mode==='new-refresh')window.Telegram.WebApp.initData='new-synthetic-proof';
     void cbAgentsFilter('proposed');
   },mode);
   for(let i=0; reads<2&&i<200; i++)await new Promise(r=>setTimeout(r,10));
   assert.equal(reads,2);
 }
 await page.evaluate(mode=>{
   if(mode!=='same')window.Telegram.WebApp.initData='new-synthetic-proof';
   window.dispatchEvent(new Event('focus'));
 },mode);
 if(['proof','hidden','refresh','new-refresh'].includes(mode)){
   assert.equal(await body.getByText('Нейтральный материал').count(),0);
   assert.equal(await body.getByRole('button',{name:'Применить выбранные'}).count(),0);
   assert.match(await body.innerText(),/Сеанс изменился/);
 } else if(mode==='other-view'||mode==='other-render') {
   assert.equal(await body.innerText(),'Другая вкладка');
 } else {
   assert.equal(await body.getByText('Нейтральный материал').count(),2);
   if(mode==='same')assert.equal(await body.getByRole('button',{name:'Применить выбранные'}).isEnabled(),true);
 }
 if(mode==='new-refresh'){release();await body.getByText('Нейтральный материал').first().waitFor();}
 if(mode==='refresh'){
   const reply=page.waitForResponse(r=>r.url().includes('/27/agents?'));
   release();await (await reply).finished();
   // The auth-fenced continuation must not repopulate the retired DOM.
   await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
   assert.match(await body.innerText(),/Сеанс изменился/);
 }
 assert.deepEqual(writes,[]);assert.equal(reads,mode.includes('refresh')?2:1);assert.deepEqual(errors,[]);
 console.log('GREEN',width,mode);
 } catch(e){failures++;console.error('RED',width,mode,e.message,'writes',JSON.stringify(writes),'reads',reads,'auth',auth);}
 finally{release();await page.close();}
}
}
} finally {await browser.close();fs.rmSync(output,{recursive:true,force:true});}
if(failures)process.exitCode=1;
