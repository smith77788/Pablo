import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
const root=fileURLToPath(new URL('../',import.meta.url));
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'community-title-'));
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
const calls=[],notices=[];let auth={},allow=false,delay=false,finish=null,bad=false;
function _editorAuth(){return auth;}
function toast(s){notices.push(s);}
async function askConfirm(){return allow;}
async function api(url,opt={}){
 calls.push({url,opt});
 if(url.endsWith('/translate')){
   const p=JSON.parse(opt.body);
   if(p.mode!=='titles_ru')throw Error('Unexpected translation mode');
   const rows=p.items.map(x=>({key:x.key,before:x.title,after:x.key==='*'?'Русское сообщество':'Общий чат'}));
   if(bad)return {ok:false,items:rows};
   if(delay)return await new Promise(r=>finish=()=>r({ok:true,items:rows}));
   return {ok:true,items:rows};
 }
 if(url.endsWith('/brain'))return {stats:{retention_days:30},brain_sections:[],experts:[],imports:[]};
 if(url.endsWith('/ops'))return {ops:[]};
 return {ok:true,items:[]};
}
`});
  await page.evaluate(async()=>{
   CB.com={id:10,status:'deployed',title:'Example Society',config:{group:{title:'Example Society',description:'Keep description'},lang:'ru',sections:[{key:'general',title:'General chat',description:'Keep section description',lang:'en',rules:['Keep rule'],posts:[]}]}};
   CB.cfg=structuredClone(CB.com.config);CB.tab='structure';
   _cbScreen('s-cbc');push('s-cbc');cbRender();cbPaneStructure();
   let root=document.getElementById('cb-title-translation');
   const pause=()=>new Promise(r=>setTimeout(r,0));
   const controls=()=>({preview:root.querySelector('[data-title-preview]'),apply:root.querySelector('[data-title-apply]')});
   if(!root||!controls().apply.disabled)throw Error('Missing confirmed preview gate');
   let before=JSON.stringify(CB.cfg);
   controls().preview.click();await pause();
   if(calls.some(x=>x.url.endsWith('/translate')))throw Error('Consent rejected reached provider');
   allow=true;bad=true;controls().preview.click();await pause();
   if(!controls().apply.disabled||JSON.stringify(CB.cfg)!==before)throw Error('Malformed receipt applied');
   bad=false;delay=true;controls().preview.click();await pause();
   cbSetGroup('title','Edited while translating');finish();await pause();
   if(!controls().apply.disabled||CB.cfg.group.title!=='Edited while translating')throw Error('Stale result applied');
   cbSetGroup('title','Example Society');
   delay=false;controls().preview.click();await pause();
   if(controls().apply.disabled||JSON.stringify(CB.cfg)!==before)throw Error('Preview changed draft or absent');
   const call=calls.filter(x=>x.url.endsWith('/translate')).at(-1);
   const payload=JSON.parse(call.opt.body);
   if(JSON.stringify(Object.keys(payload).sort())!==JSON.stringify(['consent_ai','items','mode'])||
      payload.items.length!==2||payload.items.some(x=>Object.keys(x).sort().join()!=='key,title'))throw Error('Unrelated configuration sent');
   root.querySelector('[data-title-result="0"]').checked=false;
   CB.reviewBusy=true;controls().apply.click();await pause();
   if(JSON.stringify(CB.cfg)!==before)throw Error('Applied during concurrent review');
   CB.reviewBusy=false;controls().apply.click();await pause();
   if(CB.cfg.group.title!=='Example Society'||CB.cfg.sections[0].title!=='Общий чат'||
      CB.cfg.group.description!=='Keep description'||CB.cfg.sections[0].description!=='Keep section description'||
      CB.cfg.sections[0].lang!=='en'||CB.cfg.lang!=='ru'||CB.cfg.sections[0].key!=='general')throw Error('Titles not isolated');
   if(calls.some(x=>x.opt.method==='PUT'||x.url.endsWith('/deploy')))throw Error('Applied directly to Telegram or persisted draft');
   root=document.getElementById('cb-title-translation');
   const topic=root.querySelector('[data-title-select][value="general"]');
   topic.checked=false;topic.dispatchEvent(new Event('change'));
   delay=false;controls().preview.click();await pause();
   if(controls().apply.disabled)throw Error('Community-only translation unavailable');
   controls().apply.click();await pause();
   if(CB.cfg.group.title!=='Русское сообщество'||CB.cfg.sections[0].title!=='Общий чат'||CB.cfg.group.description!=='Keep description')throw Error('Community title not applied independently');
   root=document.getElementById('cb-title-translation');
   delay=true;controls().preview.click();await pause();
   CB.com={...CB.com,id:11};auth={};document.querySelector('#cb-pane').textContent='Другой владелец';
   finish();await pause();
   if(document.querySelector('#cb-pane').textContent!=='Другой владелец')throw Error('Stale owner result rendered');
   CB.tab='structure';cbPaneStructure();root=document.getElementById('cb-title-translation');
   for(const b of root.querySelectorAll('button'))if(b.getBoundingClientRect().height<44)throw Error('Small tap target '+b.textContent);
   if(document.documentElement.scrollWidth>innerWidth)throw Error('Horizontal overflow');
  });
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow at '+width);
  await page.close();
 }
 console.log('Production-lazy title translation: 320/390 passed');
} finally {await browser.close();fs.rmSync(temp,{recursive:true,force:true});}
