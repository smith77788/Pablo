import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
const root=fileURLToPath(new URL('../',import.meta.url));
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'community-sources-'));
execFileSync(process.env.PYTHON||'python3',['-m','services.miniapp_lazy',temp],{cwd:root});
const browser=await (await chromiumOf()).launch({...LAUNCH,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
try {
 for(const width of [320,390]){
  const page=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
  await page.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if(u.pathname.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(u.pathname==='/api/miniapp/auth')return r.fulfill({json:{token:'offline-fixture'}});
    if(u.pathname.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],rows:[],stats:{},bots:[],accounts:[],recent_activity:[],suggestions:[]}});
    const file=path.resolve(temp,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
    if(!file.startsWith(temp+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())return r.fulfill({status:404});
    return r.fulfill({path:file});
  });
  await page.addInitScript(()=>{
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'offline',initDataUnsafe:{user:{id:1,first_name:'Тест'}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',isVersionAtLeast:()=>true,ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await page.goto('https://fixture.invalid/miniapp/');
  await page.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  await page.addScriptTag({content:`
const calls=[];let auth={},finishPreview=null,finishConfirm=null,delay=false,committing=false,items=[],badPreview=false,badSave=false,badList=false;
function _editorAuth(){return auth;}
function toast(){}
async function api(url,opt={}){
 calls.push({url,opt});
 if(url.endsWith('/brain'))return {stats:{retention_days:30},brain_sections:[],experts:[],imports:[]};
 if(url.endsWith('/source-catalog/preview')){
   const result={ok:true,items:[{url:'https://example.org/',title:'🟢'.repeat(100),kind:'website'}],duplicates:0,fingerprint:'a'.repeat(64)};
   if(badPreview)return {ok:true,items:[{title:'Неверный источник'}],fingerprint:'bad',duplicates:0};
   if(delay)return await new Promise(r=>finishPreview=()=>r(result));
   return result;
 }
 if(url.endsWith('/source-catalog')&&opt.method==='POST'){
   if(badSave)return {ok:false,added:1,existing:0,duplicates:0};
   if(committing)return await new Promise(r=>finishConfirm=()=>{items=[{title:'Источник',url:'https://example.org/',kind:'website',status:'nominated',studied:false}];r({ok:true,added:1,existing:0,duplicates:0});});
   return {ok:true,added:0,existing:1,duplicates:0};
 }
 if(url.endsWith('/source-catalog'))return badList?{ok:false,items:[]}: {ok:true,items};
 return {ok:true,items:[]};
}
`});
  await page.evaluate(async()=>{
   CB.com={id:10,status:'deployed',title:'Тест',config:{group:{title:'Чат'},sections:[]}};
   CB.cfg=structuredClone(CB.com.config);CB.tab='brain';
   _cbScreen('s-cbc');push('s-cbc');cbRender();await cbPaneBrain();
   const root=document.getElementById('cb-source-catalog');
   if(!root)throw Error('Missing catalog');
   const input=root.querySelector('textarea'),preview=root.querySelector('[data-catalog-preview]'),submit=root.querySelector('[data-catalog-confirm]');
   const pause=()=>new Promise(r=>setTimeout(r,0));
   const type=s=>{input.value=s;input.dispatchEvent(new Event('input'));};
   if(!submit.disabled)throw Error('Submit without preview');
   badList=true;root.querySelector('[data-catalog-refresh]').click();await pause();
   if(root.textContent.includes('Источников пока нет.'))throw Error('Malformed list shown empty');
   badList=false;root.querySelector('[data-catalog-refresh]').click();await pause();
   badPreview=true;type('https://example.com/');preview.click();await pause();
   if(!submit.disabled)throw Error('Malformed preview permits write');
   badPreview=false;type('https://example.org/');preview.click();await pause();
   badSave=true;submit.click();await pause();await pause();
   if(input.value!=='https://example.org/'||root.textContent.includes('Добавлено источников: 1'))throw Error('Malformed receipt treated as saved');
   badSave=false;calls.length=0;

   delay=true;type('https://example.com/');preview.click();await pause();
   type('https://example.org/');finishPreview();await pause();
   if(!submit.disabled)throw Error('Stale text preview accepted');
   delay=false;preview.click();await pause();
   if(submit.disabled)throw Error('Current preview unavailable');
   committing=true;submit.click();submit.click();await pause();
   const writes=calls.filter(x=>x.url.endsWith('/source-catalog')&&x.opt.method==='POST');
   if(writes.length!==1||!JSON.parse(writes[0].opt.body).confirmed||JSON.parse(writes[0].opt.body).text!=='https://example.org/')throw Error('Duplicate/wrong confirmation');
   finishConfirm();await pause();await pause();
   if(!root.textContent.includes('не изучено')||!root.textContent.includes('не изучен')||!submit.disabled)throw Error('Incorrect study status');
   delay=true;type('https://example.com/');preview.click();await pause();
   CB.com={...CB.com,id:11};auth={};document.querySelector('#cb-pane').textContent='Другой владелец';
   finishPreview();await pause();
   if(document.querySelector('#cb-pane').textContent!=='Другой владелец')throw Error('Stale owner response rendered');
   CB.tab='brain';await cbPaneBrain();
   if(document.documentElement.scrollWidth>innerWidth)throw Error('Horizontal overflow');
   const box=document.querySelector('#cb-source-catalog');
   for(const b of box.querySelectorAll('button'))if(b.getBoundingClientRect().height<44)throw Error('Small tap target '+b.textContent+' '+JSON.stringify(b.getBoundingClientRect().toJSON())+' '+getComputedStyle(b).display+' '+getComputedStyle(b).minHeight);
  });
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow at '+width);
  await page.close();
 }
 console.log('Production-lazy source catalogue: 320/390 passed');
} finally {await browser.close();fs.rmSync(temp,{recursive:true,force:true});}
