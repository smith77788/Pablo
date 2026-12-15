import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
const root=fileURLToPath(new URL('../',import.meta.url));
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'community-archive-'));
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
  await page.addScriptTag({content:"\nconst calls=[],notices=[];let auth={},confirmAnswer=false,delayBrain=null;\nfunction _editorAuth(){return auth;}\nfunction toast(s){notices.push(s);} async function askConfirm(){return confirmAnswer;}\nasync function api(url,opt={}){\n calls.push({url,opt});\n if(url.endsWith('/brain')&&delayBrain)return await new Promise(r=>delayBrain=r);\n if(url.endsWith('/brain'))return {stats:{retention_days:30},brain_sections:[],experts:[],imports:[]};\n if(url.endsWith('/config'))return {config:JSON.parse(opt.body).config};\n if(url.endsWith('/preview'))return {items:[],counts:{update:1}};\n if(url.endsWith('/brain/import'))return {import:{added:2}};\n if(url.endsWith('/ops'))return {ops:[]};\n return {ok:true};\n}\n"});
  await page.evaluate(async source=>eval('(async()=>{'+source+'})()'),"\nCB.com={id:10,status:'deployed',title:'Тест',config:{group:{title:'Чат'},sections:[]}};\nCB.cfg=structuredClone(CB.com.config);CB.tab='brain';\n_cbScreen('s-cbc');push('s-cbc');cbRender();\nawait cbPaneBrain();\nif(!document.querySelector('#cb-brain-files'))throw Error('Upload hidden');\nconst files=document.querySelector('#cb-brain-files'), dt=new DataTransfer();\ndt.items.add(new File(['{\"messages\":[]}'],'result.json',{type:'application/json'}));files.files=dt.files;\nconst button=document.querySelector('button[onclick=\"cbBrainUploadArchive(this)\"]');\nawait cbBrainUploadArchive(button);\nif(calls.some(x=>x.url.endsWith('/brain/import')))throw Error('Missing permission accepted');\ndocument.querySelector('#cb-brain-consent').checked=true;\nawait cbBrainUploadArchive(button);\nconst uploaded=calls.find(x=>x.url.endsWith('/brain/import'));\nif(!(uploaded.opt.body instanceof FormData)||uploaded.opt.body.get('file').name!=='result.json')throw Error('File not submitted');\nawait cbBrainScheduleArchive(document.createElement('button'));\nif(calls.some(x=>x.url.endsWith('/schedule')))throw Error('Cancelled model consent sent');\nconfirmAnswer=true;\nawait cbBrainScheduleArchive(document.createElement('button'));\nif(calls.filter(x=>x.url.endsWith('/schedule')).length!==1)throw Error('Model consent missing');\nCB.tab='structure'; cbRender();\nif(document.querySelectorAll('.filter-chips > button').length!==4)throw Error('Primary navigation not compact');\nif(document.querySelectorAll('details.cb-advanced').length!==4)throw Error('Advanced settings not collapsible');\nif(document.querySelectorAll('.filter-chips select option').length<10)throw Error('Secondary modules lost');\nCB.preview={old:true};CB.force=['danger'];cbSetGroup('title','Новое имя');\nif(CB.preview||CB.force.length)throw Error('Old preview/force survived edits');\nconst before=calls.length;\nawait cbReviewChanges();\nconst writes=calls.slice(before).filter(x=>['PUT','POST'].includes(x.opt.method));\nif(writes.length!==2||!writes[0].url.endsWith('/config')||!writes[1].url.endsWith('/preview'))throw Error('Save-review sequence broken');\nif(writes.some(x=>x.url.endsWith('/deploy')))throw Error('Preview deployed without approval');\nif(CB.cfg.group.title!=='Новое имя')throw Error('Config lost');\nclearInterval(CB.opsTimer);CB.opsTimer=null;\n// Multiple config writes cannot race, and typing during save survives.\nCB.tab='structure'; cbSetGroup('title','Сохранённая версия');\nlet releaseSave,configRequests=0;\nconst configApi=api;\napi=async(url,opt={})=>{\n if(url.endsWith('/config')){configRequests++;const cfg=JSON.parse(opt.body).config;return await new Promise(r=>releaseSave=()=>r({config:cfg}));}\n return configApi(url,opt);\n};\nconst saving=cbSaveConfig();\nawait cbSaveConfig();await cbReviewChanges();\nif(configRequests!==1)throw Error('Concurrent config write allowed');\ncbSetGroup('title','Новая несохранённая правка');\nreleaseSave();await saving;\nif(!CB.dirty||CB.cfg.group.title!=='Новая несохранённая правка')throw Error('Save overwrote typing');\napi=configApi;cbDiscard();\n// A parts change invalidates an in-flight review preview too.\nconst originalApi=api;let finishPreview;\napi=async(url,opt={})=>url.endsWith('/preview')?await new Promise(r=>finishPreview=r):originalApi(url,opt);\nCB.preview=null;const waiting=cbReviewChanges();cbTogglePart('topics');\nfinishPreview({items:[],counts:{create:1}});await waiting;\nif(CB.preview)throw Error('Old parts preview accepted');\napi=originalApi;\nCB.tab='brain';delayBrain=true;const old=cbPaneBrain();\nCB.com={...CB.com,id:11};auth={};\ndocument.querySelector('#cb-pane').textContent='Другой владелец';\ndelayBrain({stats:{},imports:[{title:'ЧУЖОЙ АРХИВ'}],experts:[]});await old;\nif(document.querySelector('#cb-pane').textContent!=='Другой владелец')throw Error('Stale owner data displayed');\n");
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow at '+width);
  await page.close();
 }
 console.log('Production-lazy Community Builder: 320/390 passed');
} finally {await browser.close();fs.rmSync(temp,{recursive:true,force:true});}
