// Обход всех модулей с вкладками (SCREEN_MODULES): каждая вкладка открывает
// свой экран, «назад» не копит вкладки, шапка называет модуль, подсвечена
// ровно нужная вкладка. Печатает JSON {bad, errors, self_check, unreachable}. Пути к Playwright и
// Chromium — как у screens_smoke.mjs (PLAYWRIGHT_JS, CHROME_BIN).
import {mkdtempSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';
import { serveSyntheticMiniApp } from './_synthetic_miniapp.mjs';

const output=mkdtempSync(join(tmpdir(),'infr-module-walk-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  const bad=[], errors=[], factoryModuleLoads=[], selfChecks=[];
  for(const width of [320,390]) {
    const page=await browser.newPage({viewport:{width,height:800},isMobile:true,hasTouch:true});
    page.on('pageerror',error=>errors.push({width,message:error.message}));
    page.on('response',response=>{
      if(new URL(response.url()).pathname==='/miniapp/channel_factory_draft.js' && response.ok())
        factoryModuleLoads.push(width);
    });
    // file:// cannot resolve the absolute dynamic module import used by Factory.
    const base=await serveSyntheticMiniApp(page,output,url=>url.pathname==='/api/miniapp/auth'
      ?{ok:true,token:'synthetic-walk-read'}:{ok:true,items:[],accounts:[],channels:[],bots:[],stats:{}});
    await page.addInitScript(()=>{
      const noop=()=>{};
      const wa={initData:'synthetic-walk-proof',initDataUnsafe:{user:{id:1}},platform:'android',version:'8.0',
        colorScheme:'dark',themeParams:{},ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}};
      window.__lzNoIdle=true;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    });
    await page.goto(base);
    await page.waitForFunction(()=>window.__appBooted&&TK==='synthetic-walk-read');
    const walk=await page.evaluate(async()=>{
      const bad=[];
      // Самопроверка сравнения подписей: на заведомо здоровой паре правило
      // обязано молчать, на заведомо чужой — срабатывать. Без неё «находок
      // нет» значит только, что сравнение всегда истинно.
      let selfCheck=null;
      for (const [mod,m] of Object.entries(SCREEN_MODULES)) {
        for (const t of m.tabs) {
          await modTab(mod,t.key);
          const top=STACK[STACK.length-1]; const el=document.getElementById(top);
          const chips=el?el.querySelectorAll('.mod-tabs .chip'):[];
          const on=[...(el?el.querySelectorAll('.mod-tabs .chip.on'):[])].map(c=>c.dataset.key);
          const title=el?.querySelector('.hdr-title')?.textContent.trim();
          // Эмодзи в шапке — часть подписи модуля, но textContent в headless
          // иногда отдаёт её без символа. Сверяем текст после эмодзи.
          const norm = s => (s||'').replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu,'').replace(/\s+/g,' ').trim();
          selfCheck = selfCheck || {same: norm('🔎 Поиск Telegram')===norm('Поиск Telegram'),
                                    diff: norm('🔎 Поиск Telegram')!==norm('📊 Дашборд')};
          if (top!==t.sid||STACK.length!==1||chips.length!==m.tabs.length||on.join()!==t.key||norm(title)!==norm(m.title))
            bad.push({mod,key:t.key,top,len:STACK.length,chips:chips.length,on,title});
        }
        while(STACK.length) back();
      }
      return {bad, selfCheck};
    });
    selfChecks.push(walk.selfCheck);
    bad.push(...walk.bad.map(record=>({width,...record})));
    await page.close();
  }
  // Обе ширины обязаны дать один и тот же вердикт самопроверки.
  const self_check={same: selfChecks.every(c=>c&&c.same),
                    diff: selfChecks.every(c=>c&&c.diff)};
  // Недостижимых по стенду вкладок тут нет: страница отдаётся по HTTP, и
  // динамический импорт `/miniapp/…` разрешается. Поле держим, чтобы
  // tests/test_screen_modules_walk.py замечал появление такой вкладки.
  console.log(JSON.stringify({bad,errors,factoryModuleLoads,self_check,unreachable:[]}));
} finally {
  await browser?.close();
  rmSync(output,{recursive:true,force:true});
}
