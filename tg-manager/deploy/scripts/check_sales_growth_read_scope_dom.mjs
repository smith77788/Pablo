import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {chromiumOf,LAUNCH} from './_chrome.mjs';
const out=fs.mkdtempSync(path.join(os.tmpdir(),'growth-scope-'));
execFileSync(process.env.PYTHON||'python',['-c','from services.miniapp_lazy import build_dir;import sys;build_dir("mini_app",sys.argv[1])',out]);
const browser=await (await chromiumOf()).launch(LAUNCH);
let failed=0;
const kinds=['summary','sources','hours'];
const ids=['growthKpi','growthSources','growthHours'];
const data=(kind,v)=>kind==='summary'?{waiting:v,yesterday:{orders:v,money:{}},sources:{}}:
 kind==='sources'?{sources:[{name:'Report '+v,people:v}]}:
 {measured:true,top:[{day:'Report '+v,hour:7,dialogs:v,orders:0,cents:0,currency:'USD'}]};
try{
for(const width of [320,390])for(const mode of ['race','proof','pending-proof','closed','return-proof','return-same','hook','401','401-proof','retry']){
 const page=await browser.newPage({viewport:{width,height:800},serviceWorkers:'block'});
 page.setDefaultTimeout(4500);
 const pending=[],writes=[],errors=[],counts={summary:0,sources:0,hours:0};let auth=0;
 page.on('pageerror',e=>errors.push(e.message));
 try{
 await page.route('**/*',async r=>{
  const u=new URL(r.request().url()),p=u.pathname;
  if(u.hostname!=='growth.test')return r.abort();
  if(p.endsWith('/telegram-web-app.js'))return r.fulfill({body:'',contentType:'application/javascript'});
  if(p==='/api/miniapp/auth'){auth++;return r.fulfill({json:{token:'stub'+auth,user_id:1}});}
  const kind=p.split('/').at(-1);
  if(p.startsWith('/api/miniapp/sales_growth/')&&kinds.includes(kind)){
   if(r.request().method()!=='GET')writes.push(p);
   const n=++counts[kind];
   if(mode==='retry'&&n===1)return r.fulfill({status:400,json:{error:'synthetic unavailable'}});
   if(mode==='401'&&n===1)return r.fulfill({status:401,json:{error:'synthetic expired'}});
   if(['race','pending-proof','closed','401-proof'].includes(mode)&&n===1)
     await new Promise(resolve=>pending.push(resolve));
   if(mode==='401-proof'&&n===1)return r.fulfill({status:401,json:{error:'synthetic expired'}});
   return r.fulfill({json:data(kind,n===1?111:222)});
  }
  if(p.startsWith('/api/')){return r.fulfill({json:{ok:true,items:[],total:0}});}
  const file=path.resolve(out,p.replace(/^\/miniapp\//,'')||'index.html');
  if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return r.fulfill({status:404});
  return r.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
 });
 await page.addInitScript(()=>{
  if(window!==window.top)return;
  window.__lzNoIdle=true; const n=()=>{};
  const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme:'light',themeParams:{},platform:'android',version:'8.0',ready:n,expand:n,onEvent:n,offEvent:n,setHeaderColor:n,setBackgroundColor:n,setBottomBarColor:n,
    BackButton:{show:n,hide:n,onClick:n},HapticFeedback:{impactOccurred:n,notificationOccurred:n}};
  Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:n});
  localStorage.setItem('infragram_session_token','stub');
 });
 await page.goto('http://growth.test/miniapp/');
 await page.waitForFunction(()=>!!TK && !!_deviceProof);
 const beginWrites=writes.length,initialAuth=auth;
 await page.evaluate(()=>openSalesGrowth());
 const wait=async fn=>{for(let i=0;i<300&&!fn();i++)await new Promise(r=>setTimeout(r,10));assert.ok(fn());};
 await wait(()=>kinds.every(k=>counts[k]>=1));
 const check=async v=>{
  for(const id of ids)await page.locator('#'+id).getByText(String(v),{exact:false}).first().waitFor();
 };
 if(mode==='race'){
  await page.evaluate(()=>openSalesGrowth());
  await check(222);
  pending.splice(0).forEach(f=>f());
  await page.waitForTimeout(250);
  for(const id of ids){const t=await page.locator('#'+id).innerText();assert.match(t,/222/);assert.doesNotMatch(t,/111/);}
 }else if(mode==='pending-proof'||mode==='closed'||mode==='401-proof'){
  if(mode!=='closed')await page.evaluate(()=>{Telegram.WebApp.initData='other-proof';window.dispatchEvent(new Event('focus'));});
  else await page.evaluate(()=>back());
  pending.splice(0).forEach(f=>f());
  await page.waitForTimeout(250);
  for(const id of ids)assert.doesNotMatch(await page.locator('#'+id).textContent(),/111/);
  assert.equal(auth,initialAuth,'stale read must not re-authenticate');
  assert.ok(kinds.every(k=>counts[k]===1),'stale read must not replay');
 }else if(mode==='proof'||mode==='hook'||mode==='return-proof'||mode==='return-same'){
  await check(111);
  if(mode.startsWith('return-'))await page.evaluate(mode=>{push('s-ops');if(mode==='return-proof')Telegram.WebApp.initData='other-proof';back();},mode);
  else if(mode==='hook')await page.evaluate(()=>{Telegram.WebApp.initData='other-proof';_editorAuth();});
  else await page.evaluate(()=>{Telegram.WebApp.initData='other-proof';window.dispatchEvent(new Event('focus'));});
  await page.waitForTimeout(100);
  if(mode==='return-same')await check(111);else for(const id of ids)assert.doesNotMatch(await page.locator('#'+id).textContent(),/111/);
  assert.ok(kinds.every(k=>counts[k]===1));
 }else if(mode==='retry'){
  await page.locator('#growthKpi').getByText('Цифры сейчас не',{exact:false}).waitFor();
  for(const id of ids.slice(1))await page.locator('#'+id+' .err-msg button').click();
  for(const id of ids.slice(1))await page.locator('#'+id).getByText('222',{exact:false}).first().waitFor();
  assert.equal(counts.summary,1);assert.equal(counts.sources,2);assert.equal(counts.hours,2);
 }else{await check(222);assert.equal(auth,initialAuth+1);assert.ok(kinds.every(k=>counts[k]===2));}
 assert.equal(writes.length,beginWrites,'growth reads must never perform app mutation');
 assert.deepEqual(errors,[]);
 console.log('GREEN',width,mode);
 }catch(e){failed++;console.log('RED',width,mode,String(e));}
 finally{pending.splice(0).forEach(f=>f());await page.close();}
}
}finally{await browser.close();fs.rmSync(out,{recursive:true,force:true});}
if(failed)process.exitCode=1;
