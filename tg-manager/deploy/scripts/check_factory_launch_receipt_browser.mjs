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
  for (const [width, theme] of [320,390,1280].flatMap(width=>['dark','light'].map(theme=>[width,theme]))) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => {
      // The production splitter's opaque sandbox iframe cannot run service workers.
      if (!error.message.includes("Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed")) errors.push(error.message);
    });

    let writes=0, reads=0, closes=0, accepted, mode='normal', owner=1;
    const normalId='9007199254740993', recoveredId='9007199254740997';
    const detailReads=[];
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='localhost')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(req.method()==='POST' && /(?:\/channels\/bulk_create|\/bot_factory\/create_new)$/.test(p)){
          const body=req.postDataJSON();
          if(body.receipt_only){reads++; return accepted === body.request_id ?
            route.fulfill({json:{operation_id:recoveredId,count:1}}) :
            route.fulfill({status:404,json:{error:'Подтверждение пока не найдено'}});}
          if(body.abandon_request){closes++; return route.fulfill({json:{abandoned:true}});}
          writes++;
          assert.match(body.request_id,/^[0-9a-f-]{36}$/);
          if(mode==='normal') return route.fulfill({json:{operation_id:normalId,count:1}});
          if(mode==='abandon') return route.fulfill({json:{operation_id:'not-confirmed'}});
          if(mode==='recover') accepted=body.request_id;
          return route.abort();
        }
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:owner}});
        const match=p.match(/^\/api\/miniapp\/operation\/(\d+)$/);
        if(match){
          detailReads.push(match[1]);
          return route.fulfill({json:{operation_id:match[1],status:'done',label:'Тестовая операция',total_items:1,done_items:1}});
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
      const wa = {initData:'stub', initDataUnsafe:{user:{id:sessionStorage.fixtureOwner ? +sessionStorage.fixtureOwner : 1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        showConfirm:(msg,callback)=>{ window.fixtureConfirm=callback; },
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{ window.fixtureTelegramBack=fn; }}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);


    await page.goto('http://localhost/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    for(const [kind,panel,flow] of [['channel','cfReceipt','normal'],['bot','bfReceipt','recover'],['channel','cfReceipt','abandon']]){
      mode=flow;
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
      if(mode==='normal'){
        const open=()=>banner.getByRole('button',{name:'Открыть операцию'});
        await open().waitFor();
        if(process.env.CAPTURE_DIR) await page.screenshot({path:path.join(process.env.CAPTURE_DIR,`receipt-after-${width}-${theme}.png`)});
        assert.equal(await banner.getByRole('status').innerText(),`Запуск принят · №${normalId}. Итог будет в операции.`);
        assert.equal(detailReads.length,0);
        await open().click();
        await page.locator('#opdetTitle').getByText(`Тестовая операция · #${normalId}`,{exact:true}).waitFor();
        assert.equal(detailReads[0],normalId);
        await page.reload();
        await launch();
        await open().waitFor();
        assert.equal(writes,baseWrites+1);
        continue;
      }
      await banner.getByText('Ответ на запуск не получен.',{exact:false}).waitFor();
      assert.equal(writes,baseWrites+1);
      await page.reload();
      await launch();
      await banner.getByRole('button',{name:'Проверить запуск'}).waitFor();
      assert.equal(await banner.evaluate(e=>e.getBoundingClientRect().right<=innerWidth && e.scrollWidth<=e.clientWidth),true);
      await banner.getByRole('button',{name:'Проверить запуск'}).click();
      if(mode==='abandon'){
        await banner.getByRole('button',{name:'Закрыть запрос без запуска'}).click();
        await banner.getByText('Запрос закрыт.',{exact:false}).waitFor();
      }else{
        const open=banner.getByRole('button',{name:'Открыть операцию'});
        await open.waitFor();
        assert.equal(await open.evaluate(e=>e===document.activeElement),true);
        assert.equal(await open.evaluate(e=>e.getBoundingClientRect().height>=44),true);
        assert.equal(detailReads.includes(recoveredId),false);
        await page.keyboard.press('Enter');
        await page.locator('#opdetTitle').getByText(`Тестовая операция · #${recoveredId}`,{exact:true}).waitFor();
        assert.equal(detailReads.at(-1),recoveredId);
        await page.evaluate(()=>{sessionStorage.fixtureOwner='2';});
        owner=2;
        await page.reload();
        await launch();
        assert.equal(await banner.isVisible(),false,'another owner never sees a receipt');
        await page.evaluate(()=>{delete sessionStorage.fixtureOwner;});
        owner=1;
        await page.reload();
      }
      assert.equal(writes,baseWrites+1);
    }
    console.log(width,theme,{attemptedWrites:writes,receiptReads:reads,abandoned:closes,errors});
    assert.equal(writes,3); assert.equal(reads,2); assert.equal(closes,1);
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
