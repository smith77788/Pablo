// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-operation-journal-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[2], sys.argv[1])', output, process.env.OP_VIEW_SOURCE || "mini_app"]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [320,390].flatMap(w=>['dark','light'].map(theme=>[w,theme]))) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    let writes=0;
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if (req.method() !== 'GET' && /\/operations?\b/.test(p)) writes++;
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p.endsWith('/operation/22'))return route.fulfill({json:{id:22,label:'Контроль 22',status:'done',op_type:'test'}});
        if(p.endsWith('/operation/22/log'))return route.fulfill({json:{logs:[{id:1,target:'Цель 22',status:'ok',message:'Полная запись'}],total:1}});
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
    }, theme);


    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});

    await page.evaluate(()=>openOpDetail(22));
    await page.getByRole('tab',{name:/Цели/}).click();
    const row=page.getByRole('button',{name:/^Цель 22/});
    const dialog=page.getByRole('dialog');
    const stackDepth=await page.evaluate(()=>STACK.length);
    await row.focus();
    await page.keyboard.press('Enter');
    await dialog.getByRole('heading',{name:'Цель 22'}).waitFor();
    await page.evaluate(()=>window.fixtureTelegramBack());
    assert.equal(await page.evaluate(()=>STACK.length),stackDepth,'Telegram Back must not pop the underlying operation');
    await dialog.waitFor({state:'detached',timeout:1000});
    assert.equal(await row.evaluate(e=>e===document.activeElement),true,'focus returns to the journal row');
    await page.keyboard.press('Enter');
    await dialog.waitFor();
    await page.keyboard.press('Escape');
    await dialog.waitFor({state:'detached'});
    assert.equal(await row.evaluate(e=>e===document.activeElement),true);
    await page.evaluate(()=>window.fixtureTelegramBack());
    assert.equal(await page.evaluate(()=>STACK.length),stackDepth-1,'second Back still navigates normally');
    assert.deepEqual(errors,[]);
    assert.equal(writes,0);
    console.log(width,theme,{writes});
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
