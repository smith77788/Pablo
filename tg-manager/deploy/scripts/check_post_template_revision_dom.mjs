// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-post-'));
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

    const baseline=!!process.env.TPL_BASELINE, proof='3'.repeat(32), writes=[];
    const row={id:7,name:'Шаблон владельца',revision:proof,template:{text:'Старый текст'}};
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='templates.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if(url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(url.pathname==='/api/miniapp/templates') return route.fulfill({json:{templates:[row],total:1}});
        if(['/api/miniapp/template/7','/api/miniapp/template'].includes(url.pathname)) {
          writes.push({path:url.pathname,body:req.postDataJSON(),method:req.method()});
          if(url.pathname.endsWith('/7')&&!baseline) return route.fulfill({status:409,json:{error:'Шаблон изменился'}});
          return route.fulfill({json:{ok:true,id:8}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=url.pathname.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file)) return route.fulfill({status:404});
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
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://templates.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>{openTemplates();});
    const screen=page.locator('#s-templates'), modal=page.locator('#tplMbg');
    await screen.getByRole('button',{name:'Изменить шаблон'}).click();
    await modal.locator('#tplText').fill('Мой новый черновик');
    await modal.locator('#tplBtn').click();
    const report=process.env.TPL_SHOTS;
    if(baseline) {
      await modal.waitFor({state:'hidden'});
      assert.equal(writes.length,1);
      assert.equal(writes[0].body.expected_revision,undefined);
      console.log(width,theme,{staleAccepted:true});
      await page.close();continue;
    }
    const copy=modal.getByRole('button',{name:'Сохранить копию'});
    await copy.waitFor();
    assert.equal(writes[0].body.expected_revision,proof);
    assert.equal(await modal.locator('#tplText').inputValue(),'Мой новый черновик');
    if(report) await page.screenshot({path:path.join(report,'conflict-'+width+'.png')});
    await copy.click();
    await modal.waitFor({state:'hidden'});
    assert.equal(writes.length,2);
    assert.equal(writes[1].method,'POST');
    assert.equal(writes[1].body.text,'Мой новый черновик');
    assert.equal(writes[1].path,'/api/miniapp/template');
    assert.deepEqual(errors,[]);
    console.log(width,theme,{staleAccepted:false,draftPreserved:true});
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
