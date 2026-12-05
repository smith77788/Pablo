// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-press-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));


    const waits=new Map(), reads=[], detail=[];
    const first='9007199254741001', second='9007199254741002';
    let fixedError=true;
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p==='/api/miniapp/planner'){
          if(!url.searchParams.has('content_q'))return route.fulfill({json:{upcoming:[],history:[],counts:{}}});
          const q=url.searchParams.get('content_q'), scope=url.searchParams.get('scope'),off=+url.searchParams.get('offset');
          reads.push({q,scope,off});
          if(q==='поздний') await new Promise(resolve=>waits.set(q,resolve));
          if(q==='сбой'&&fixedError)return route.fulfill({status:400,json:{error:'Тестовый сбой поиска'}});
          if(q==='поздний')return route.fulfill({json:{items:[{id:first,title:'Старый ответ'}],page:{total:1}}});
          const row={id:scope==='history'?second:first,title:scope==='history'?'Ранний выпуск <план>':'Будущий выпуск',
            text:'Тестовый фрагмент',when:'2026-12-05T16:00:00Z',status:scope==='history'?'done':'scheduled'};
          return route.fulfill({json:{items:off?[{...row,title:'Следующая страница'}]:[row],
            page:{total:off?31:scope==='history'?31:1,has_more:!off&&scope==='history'}}});
        }
        if(p==='/api/miniapp/operation/'+second) {
          detail.push(p);
          return route.fulfill({json:{id:second,label:'Факт из журнала',status:'done',op_type:'quick_post',total_items:1,done_items:1}});
        }
        return route.fulfill({json:{logs:[],ok:true}});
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
    }, theme);



    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>{openPlanner();});
    const screen=page.locator('#s-planner'), button=screen.getByRole('button',{name:'Поиск публикаций'});
    await button.click();
    const pane=page.locator('#plFinder'), search=pane.getByRole('searchbox');
    assert.equal(await search.evaluate(e=>document.activeElement===e),true);
    await search.fill('поздний');
    for(let i=0;i<60&&!waits.has('поздний');i++)await page.waitForTimeout(20);
    assert.equal(waits.has('поздний'),true);
    await search.fill('[%_]');
    await pane.getByText('Будущий выпуск',{exact:true}).waitFor();
    waits.get('поздний')();
    await page.waitForTimeout(200);
    assert.equal(await pane.getByText('Старый ответ',{exact:true}).count(),0);
    await pane.getByRole('combobox').selectOption('history');
    await pane.getByText('Ранний выпуск <план>',{exact:true}).waitFor();
    await pane.getByRole('button',{name:'Дальше',exact:true}).click();
    await pane.getByText('Следующая страница',{exact:true}).waitFor();
    await pane.getByRole('button',{name:'Назад по списку'}).click();
    await pane.getByText('Ранний выпуск <план>',{exact:true}).waitFor();
    await search.fill('сбой');
    await pane.getByText('Тестовый сбой поиска').waitFor();
    fixedError=false;
    await pane.getByRole('button',{name:'Повторить'}).click();
    await pane.getByText('Ранний выпуск <план>',{exact:true}).waitFor();
    assert.ok(await screen.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
    if(process.env.PRESS_SHOTS)await page.screenshot({path:path.join(process.env.PRESS_SHOTS,width+'.png')});
    await pane.getByRole('button',{name:'Открыть',exact:true}).click();
    await page.locator('#opdetTitle').getByText('Факт из журнала',{exact:false}).waitFor();
    assert.deepEqual(detail,['/api/miniapp/operation/'+second]);
    assert.ok(reads.some(r=>r.q==='[%_]'&&r.scope==='history'&&r.off===30));
    assert.deepEqual(errors,[]);
    console.log(width,theme,'late response ignored, exact 64-bit ID, retry and history paging');
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
