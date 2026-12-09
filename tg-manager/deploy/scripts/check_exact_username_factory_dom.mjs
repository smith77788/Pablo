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
      if (!error.message.includes('Service worker is disabled because the context is sandboxed')) errors.push(error.message);
    });

    let preview, pendingPreview, submissions=0, submitted=null;
    const expected = ['Brand_01','Brand_02'];
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/factory/name_preview') && req.method()==='POST'){
          preview=req.postDataJSON();
          if(preview.username_template.startsWith('Pending')) await new Promise(r=>{pendingPreview=r;});
          return route.fulfill({json:{items:expected.map(username=>({title:'Сеть',username:'@'+username}))}});
        }
        if(p.endsWith('/channels/bulk_create') && req.method()==='POST'){
          submissions++;
          submitted=req.postDataJSON();
          return route.fulfill({json:{ok:true,count:2,operation_id:98}});
        }
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts:[{id:7,first_name:'Fixture',is_active:true,has_session:true}]}});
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


    await page.goto('https://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>openChannelFactory(false));
    await page.locator('#cfAccts input[value="7"]').check();
    await page.waitForFunction(()=>!!document.getElementById('cfReceipt').factoryReceipt);
    const username=page.locator('#cfUname');
    await page.locator('#cfTitle').fill('Синтетическая сеть');
    await page.locator('#cfCount').fill('2');
    await username.fill('Brand_{{INDEX:02}}');
    await page.locator('#cfExactUname').check();
    const previewBtn=page.locator('#s-chanfactory').getByRole('button',{name:/Предпросмотр имён/});
    await previewBtn.click();
    await page.locator('#cfPreview').getByText('@Brand_02',{exact:true}).waitFor();
    assert.equal(preview.username_exact,true);
    assert.equal(preview.exact_count,2);
    assert.equal(submissions,0);

    await username.fill('Pending_{{INDEX:02}}');
    await previewBtn.click();
    const until=Date.now()+5000;
    while(!pendingPreview && Date.now()<until)await new Promise(r=>setTimeout(r,25));
    assert.ok(pendingPreview,'fixture got held request');
    await username.fill('Brand_{{INDEX:02}}');
    pendingPreview();
    await page.locator('#cfPreview').getByText(/изменились/).waitFor();

    await page.locator('#s-chanfactory button[onclick="submitChannelFactory()"]').first().click();
    await page.waitForFunction(()=>!!window.fixtureConfirm);
    await page.evaluate(()=>{const cb=window.fixtureConfirm;window.fixtureConfirm=null;cb(false);});
    assert.equal(submissions,0);
    await page.locator('#s-chanfactory button[onclick="submitChannelFactory()"]').first().click();
    await page.waitForFunction(()=>!!window.fixtureConfirm);
    const submittedRequest=page.waitForResponse(r=>r.url().endsWith('/channels/bulk_create')&&r.request().method()==='POST');
    await page.evaluate(()=>{const cb=window.fixtureConfirm;window.fixtureConfirm=null;cb(true);});
    await submittedRequest;
    assert.equal(submitted.username_exact,true);
    assert.equal(submitted.username_template,'Brand_{{INDEX:02}}');
    assert.equal(submissions,1);
    await page.waitForFunction(()=>document.getElementById('cfTitle').value==='');
    assert.deepEqual(errors,[]);
    console.log(width,theme,{exact:true,samples:expected.length,writesBeforeApproval:0});
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
