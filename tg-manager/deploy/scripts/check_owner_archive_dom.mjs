// Synthetic archive tickets and a Telegram bridge; no real Telegram or credentials.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const out = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-owner-archive-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.ARCHIVE_SOURCE || 'mini_app', out]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, color] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width,height:844}});
    const errors = [], tickets = [];
    const host = 'https://archive.test';
    let hold = null, started = false, imports = 0;
    page.setDefaultTimeout(7000);
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== host) return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname === '/api/miniapp/url_ticket') {
        const data = req.postDataJSON();
        if (data.path === '/api/miniapp/my_data/export') {
          tickets.push(data);
          if (hold) { started = true; await hold; }
        }
        return route.fulfill({json:{ticket:'fake-path-only-ticket',ttl:120}});
      }
      if (url.pathname.startsWith('/api/')) {
        return route.fulfill({json:url.pathname.endsWith('/auth') ? {token:'stub-current-owner',user_id:17} : {ok:true}});
      }
      if (url.pathname === '/miniapp/owner_archive.js') imports++;
      const file = path.resolve(out, url.pathname.replace(/^\/miniapp\//,'') || 'index.html');
      if (!(file.startsWith(out+path.sep) && fs.existsSync(file))) return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(theme => {
      if (window.top !== window.self) return;
      const noop = () => {};
      window.__lzNoIdle = true;
      window.downloads = [];
      window.external = 0;
      window.teleConfirm = [];
      const wa = {initData:'stub',initDataUnsafe:{user:{id:17,first_name:'Test'}},colorScheme:theme,
        themeParams:{},platform:'android',version:'8.0',isVersionAtLeast:()=>true,
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,
        BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        openLink:()=>window.external++,
        downloadFile:(opts, callback)=>{window.downloads.push(opts);window.nativeResult=callback;}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub-current-owner');
    }, color);
    await page.goto(host+'/miniapp/');
    await page.evaluate(() => { openSettings(); });
    const btn = page.getByRole('button',{name:/Выгрузить мои данные/});
    await btn.waitFor();
    await btn.scrollIntoViewIfNeeded();
    const shots = process.env.ARCHIVE_SHOTS;
    if (shots && process.env.ARCHIVE_BASELINE) await page.screenshot({path:path.join(shots,'archive-before-'+width+'.png')});
    await page.evaluate(() => { askConfirm = s => new Promise(resolve => {window.teleConfirm.push(s);window.confirmResult=resolve;}); });
    assert.equal(imports,0);
    if (process.env.ARCHIVE_BASELINE) {
      await btn.click();
      await page.waitForFunction(()=>window.external===1);
      assert.equal(await page.evaluate(()=>window.downloads.length),0);
      console.log(width,color,{native:0,external:1});
      await page.close();
      continue;
    }
    await btn.focus();
    await btn.press('Enter');
    const save = page.getByRole('button',{name:'Скачать ZIP в Telegram'});
    await save.waitFor();
    const buttonShape = await save.boundingBox();
    assert.ok(buttonShape.height >= 44 && buttonShape.x >= 0 && buttonShape.x + buttonShape.width <= width);
    if (shots) await page.screenshot({path:path.join(shots,'archive-after-'+width+'.png')});
    assert.equal(await page.evaluate(()=>window.downloads.length),0);
    await save.press('Enter');
    await page.waitForFunction(()=>window.downloads.length===1);
    assert.equal(imports,1);
    assert.deepEqual(tickets,[{path:'/api/miniapp/my_data/export'}]);
    assert.deepEqual(await page.evaluate(()=>window.downloads[0]),{
      url:host+'/api/miniapp/my_data/export?ticket=fake-path-only-ticket',file_name:'infragram_my_data.zip'});
    await page.evaluate(()=>window.nativeResult(false));
    await page.getByText('Скачивание не началось.',{exact:true}).waitFor();
    assert.equal(await btn.getAttribute('aria-disabled'),null);
    await btn.click();
    await save.click();
    await page.waitForFunction(()=>window.downloads.length===2);
    await page.evaluate(()=>window.nativeResult(true));
    await page.getByText('Telegram начал скачивание.',{exact:true}).waitFor();
    let release;
    hold = new Promise(r=>{release=r;});
    await btn.click();
    await page.waitForFunction(()=>document.querySelector('[onclick="exportMyData()"]').getAttribute('aria-disabled')==='true');
    const startedUntil = Date.now() + 5000;
    while (!started && Date.now() < startedUntil) await new Promise(r=>setTimeout(r,10));
    assert.ok(started, 'Request was held before leaving');
    await page.evaluate(()=>goTab('home'));
    release();
    hold = null;
    await page.waitForFunction(()=>!document.querySelector('[onclick="exportMyData()"]').hasAttribute('aria-disabled'));
    assert.equal(await page.evaluate(()=>window.teleConfirm.length),0);
    assert.equal(await page.evaluate(()=>window.downloads.length),2);
    assert.equal(await page.evaluate(()=>window.external),0);
    await page.evaluate(()=>{ Telegram.WebApp.isVersionAtLeast = () => false; openSettings(); });
    await btn.click();
    await page.getByText('Обновите Telegram или получите архив командой /my_data в боте.',{exact:true}).waitFor();
    assert.equal(tickets.length,3,'Old Telegram never requests a ticket');
    assert.deepEqual(errors,[]);
    console.log(width,color,{native:2,external:0,cancelAndNavigate:true,heldRequestObserved:started});
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(out,{force:true,recursive:true});
}
