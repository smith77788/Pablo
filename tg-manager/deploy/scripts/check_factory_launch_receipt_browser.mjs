// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-exact-username-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => {
      // The production splitter's opaque sandbox iframe cannot run service workers.
      if (!error.message.includes("Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed")) errors.push(error.message);
    });

    let writes=0, reads=0, closes=0, accepted, abandonMode=false;
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='localhost')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(req.method()==='POST' && /(?:\/channels\/bulk_create|\/bot_factory\/create_new)$/.test(p)){
          const body=req.postDataJSON();
          if(body.receipt_only){reads++; return accepted === body.request_id ?
            route.fulfill({json:{operation_id:'2147001234',count:1}}) :
            route.fulfill({status:404,json:{error:'Подтверждение пока не найдено'}});}
          if(body.abandon_request){closes++; return route.fulfill({json:{abandoned:true}});}
          writes++;
          assert.match(body.request_id,/^[0-9a-f-]{36}$/);
          if(!abandonMode) accepted=body.request_id;
          return route.abort();
        }
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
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
        showConfirm:(msg,callback)=>{ window.fixtureConfirm=callback; },
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{ window.fixtureTelegramBack=fn; }}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);


    await page.goto('http://localhost/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    for(const [kind,panel] of [['channel','cfReceipt'],['bot','bfReceipt']]){
      abandonMode=(kind==='bot');
      const baseWrites=writes;
      const screen=kind==='bot'?'s-botfactory':'s-chanfactory';
      const launch=async()=>{
        await page.evaluate(()=>{goTab('more'); return openFactory();});
        const studio=page.locator('#mo-factory-studio');
        await studio.waitFor();
        await studio.locator('input[name="resource"][value="'+kind+'"]').check();
        await studio.locator('button[type=submit]').click();
        await page.locator('#'+screen+'.show').waitFor();
        await page.waitForFunction(id=>!!document.getElementById(id).factoryReceipt,panel);
      };
      await launch();
      await page.evaluate(kind=>{
        const elt=document.getElementById(kind==='bot'?'bfName':'cfTitle');
        elt.value='Тестовый ресурс';
        const accounts=document.getElementById(kind==='bot'?'bfAccts':'cfAccts');
        accounts.innerHTML='<input class="ca-acc-cb" type="checkbox" value="12" checked>';
      },kind);
      await page.locator('#'+screen+' [data-main]').click();
      await page.waitForFunction(()=>typeof window.fixtureConfirm === 'function');
      await page.evaluate(()=>window.fixtureConfirm(true));
      const banner=page.locator('#'+panel);
      await banner.getByText('Ответ на запуск не получен.',{exact:false}).waitFor();
      assert.equal(writes,baseWrites+1);
      await page.reload();
      await launch();
      await banner.getByRole('button',{name:'Проверить запуск'}).waitFor();
      assert.equal(await banner.evaluate(e=>e.getBoundingClientRect().right<=innerWidth),true);
      await page.evaluate(()=>{ window.operationOpened=null; window.openOpDetail=id=>{window.operationOpened=id;}; });
      await banner.getByRole('button',{name:'Проверить запуск'}).click();
      if(abandonMode){
        await banner.getByRole('button',{name:'Закрыть запрос без запуска'}).click();
        await banner.getByText('Запрос закрыт.',{exact:false}).waitFor();
      }else{
        await page.waitForFunction(()=>window.operationOpened==='2147001234');
        assert.equal(await banner.isVisible(),false);
      }
      assert.equal(writes,baseWrites+1);
    }
    console.log(width,theme,{attemptedWrites:writes,receiptReads:reads,abandoned:closes,errors});
    assert.equal(writes,2); assert.equal(reads,2); assert.equal(closes,1);
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
