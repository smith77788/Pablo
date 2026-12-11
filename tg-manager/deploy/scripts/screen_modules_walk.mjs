// Обход всех модулей с вкладками (SCREEN_MODULES): каждая вкладка открывает
// свой экран, «назад» не копит вкладки, шапка называет модуль, подсвечена
// ровно нужная вкладка. Печатает JSON {bad, errors}. Пути к Playwright и
// Chromium — как у screens_smoke.mjs (PLAYWRIGHT_JS, CHROME_BIN).
import { createRequire } from 'module';
const require = createRequire(import.meta.url);
const path = require('path');
const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..', '..');
const { LAUNCH, chromiumOf } = await import('./_chrome.mjs');
const chromium = await chromiumOf();
const b = await chromium.launch(LAUNCH);
const p = await b.newPage({viewport:{width:390,height:800}});
const errs=[]; p.on('pageerror',e=>errs.push(e.message));
const {serveSyntheticMiniApp}=await import('./_synthetic_miniapp.mjs');
const origin=await serveSyntheticMiniApp(p,path.join(ROOT,'mini_app'),
  url=>url.pathname==='/api/miniapp/auth' ? {ok:true,token:'fixture-module-token'} :
    {ok:true,accounts:[],bots:[],channels:[],items:[],rows:[],stats:{},total:0});
await p.addInitScript(()=>{
  const noop=()=>{};
  Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{
    initData:'fixture-module-init',initDataUnsafe:{user:{id:1}},platform:'android',
    version:'8.0',colorScheme:'dark',themeParams:{},ready:noop,expand:noop,
    onEvent:noop,offEvent:noop,BackButton:{show:noop,hide:noop,onClick:noop},
    HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
  }}),set:noop});
});
await p.goto(origin);
await p.waitForFunction(()=>window.__appBooted===true && TK==='fixture-module-token');
const r = await p.evaluate(async()=>{
 const bad=[];
 for (const [mod,m] of Object.entries(SCREEN_MODULES)) {
   for (const t of m.tabs) {
     modTab(mod,t.key);
     const stop=performance.now()+4000;
     while(performance.now()<stop&&
       (STACK.at(-1)!==t.sid||!document.getElementById(t.sid)?.querySelector('.mod-tabs .chip.on')))
       await new Promise(r=>setTimeout(r,20));
     const top=STACK[STACK.length-1]; const el=document.getElementById(top);
     const chips=el?el.querySelectorAll('.mod-tabs .chip'):[];
     const on=[...(el?el.querySelectorAll('.mod-tabs .chip.on'):[])].map(c=>c.dataset.key);
     const title=el?.querySelector('.hdr-title')?.textContent.trim();
     // Эмодзи в шапке — часть подписи модуля, но textContent в headless
     // иногда отдаёт её без символа. Сверяем текст после эмодзи.
     const norm = s => (s||'').replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu,'').replace(/\s+/g,' ').trim();
     if (top!==t.sid||STACK.length!==1||chips.length!==m.tabs.length||on.join()!==t.key||norm(title)!==norm(m.title))
       bad.push({mod,key:t.key,top,len:STACK.length,chips:chips.length,on,title});
   }
   while(STACK.length) back();
 }
 return bad;});
console.log(JSON.stringify({bad: r, errors: errs})); await b.close();
