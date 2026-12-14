// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const baseline = Boolean(process.env.REVIEW_SOURCE);
const shots = process.env.REVIEW_SHOTS;
if (shots) fs.mkdirSync(shots,{recursive:true});
const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-operation-journal-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[2], sys.argv[1])', output, process.env.REVIEW_SOURCE || "mini_app"]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [320,390,1280].flatMap(w=>['dark','light'].map(theme=>[w,theme]))) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    let journalHits=0, writes=0, mode='counts';
    const exact='9007199254741007';
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url()), p=url.pathname;
      if(url.hostname!=='inventory.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if (req.method() !== 'GET' && /\/operations?\b/.test(p)) writes++;
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p.endsWith('/operation/'+exact)) return route.fulfill({json:{operation_id:exact,label:'Проверка своих ресурсов',status:'partial',op_type:'test',
          done_items:4000,total_items:4000,params_view:Array.from({length:70},(_,i)=>({label:`Параметр ${i+1}`,value:'Настройка безопасной проверки'}))}});
        if(p.endsWith('/operation/'+exact+'/log')) {
          ++journalHits;
          if(mode==='fail') return route.fulfill({status:500,json:{error:'Сбой базы'}});
          if(mode==='pruned') return route.fulfill({json:{logs:[],total:0,journal_pruned:true}});
          const type=url.searchParams.get('status');
          if(mode==='empty') return route.fulfill({json:{logs:[],total:0,counts:{}}});
          return route.fulfill({json:{total:4000,counts:{error:3,timeout:1,flood:1,ok:3995},
            logs:type==='error' ? [{target:'Точная ошибка в конце',status:'failed',message:'Сверьте права'}]
              : type==='timeout' ? [{target:'Точный таймаут',status:'timeout'}]
              : type==='flood' ? [{target:'Ограничение Telegram',status:'flood'}]
              : [{target:'Обычная запись',status:'ok'}]}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{ window.fixtureTelegramBack=fn; }}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
      Object.defineProperty(navigator,'clipboard',{configurable:true,get:()=>({writeText:async text=>{
        if(window.rejectCopy) throw new Error('permission');
        window.copiedReason=text;
      }})});
    }, theme);


    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(id=>openOpDetail(id),exact);
    const body=page.locator('#opdetBody');
    const measure = async locator=>Math.round(await locator.evaluate(el=>el.getBoundingClientRect().top-document.getElementById('opdetTitle').getBoundingClientRect().bottom));
    // The journal is in the Targets panel. Start on Overview for the shortcut.
    const tab=name=>page.getByRole('tab',{name,exact:true}).click();
    await body.getByText('Обычная запись',{exact:true}).waitFor({state:baseline?'visible':'attached'});

    if (baseline) {
      const old=page.locator('#oplogChips').getByText(/Ошибка 3/);
      const y=await measure(old);
      assert.ok(y>2500);
      if (shots) await page.screenshot({path:path.join(shots,`before-${width}-${theme}.png`)});
      console.log(width,theme,'old trigger distance',y);
      await old.click();
      await body.getByText('Точная ошибка в конце',{exact:true}).waitFor();
    } else {
      const top=page.locator('#opdetReview');
      const error=top.getByRole('button',{name:'Ошибки · 3'});
      await error.waitFor();
      const y=await measure(error);
      assert.ok(y>0 && y<350, width+" "+theme+" distance="+y);
      if (shots) await page.screenshot({path:path.join(shots,`after-${width}-${theme}.png`)});
      assert.equal(journalHits,1);
      await error.focus();
      await error.press('Enter');
      await body.getByText('Точная ошибка в конце',{exact:true}).waitFor();
      assert.equal(await page.locator(':focus').getAttribute('id'),'oplogSec');
      assert.equal(await body.getByText('Обычная запись',{exact:true}).count(),0);
      await tab('Обзор');
      await top.getByRole('button',{name:'Таймауты · 1'}).click();
      await body.getByText('Точный таймаут',{exact:true}).waitFor();
      await tab('Обзор');
      await top.getByRole('button',{name:'Ожидание Telegram · 1'}).click();
      await body.getByText('Ограничение Telegram',{exact:true}).waitFor();
      assert.equal(journalHits,4);
      console.log(width,theme,'new trigger distance',y);
      mode='fail';
      await page.evaluate(id=>openOpDetail(id),exact);
      await tab('Обзор');
      await top.getByText('Причины пока недоступны:',{exact:false}).waitFor();
      assert.equal(await top.getByRole('button',{name:'Ошибки · 3'}).count(),0);
      await top.getByRole('button',{name:'К повтору загрузки журнала'}).click();
      assert.equal(await page.locator(':focus').getAttribute('id'),'opdetJournal');
      mode='pruned';
      await body.getByRole('button',{name:'Повторить загрузку журнала'}).click();
      await tab('Обзор');
      await top.getByText('Причины больше недоступны: срок хранения журнала истёк.',{exact:true}).waitFor();
      assert.equal(await top.getByRole('button').count(),0);
      mode='empty';
      await page.evaluate(id=>openOpDetail(id),exact);
      await top.getByText('В журнале нет записей об ошибках.',{exact:false}).waitFor();
      assert.equal(await top.getByRole('button').count(),0);
    }
    assert.equal(writes,0);
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
