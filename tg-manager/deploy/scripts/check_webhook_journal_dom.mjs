// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-journal-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));

    const ep = (id, name) => ({id, name, kind:'http', url:'https://'+name+'.invalid', is_active:true});
    const a = ep(71,'Own'), b = ep(72,'Other');
    const row = (id, status, summary) => ({id,status,summary,attempts:1,created_at:'2026-12-01T00:00:00Z'});
    let reads=0, writes=0, release, noFailures=false;
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='journal.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname.includes('/webhook') && route.request().method() !== 'GET') writes++;
        if (url.pathname==='/api/miniapp/integrations') return route.fulfill({json:{endpoints:[a,b]}});
        if (url.pathname==='/api/miniapp/webhooks/71/deliveries') {
          reads++;
          if (reads===1) await new Promise(resolve=>{release=resolve;});
          const filtered=url.searchParams.has('failed') && !process.env.JOURNAL_BASELINE;
          const deliveries=filtered ? (noFailures ? [] : [row(1,'failed','Older incident')]) : [row(2,'delivered','Latest delivery')];
          return route.fulfill({json:{endpoint:a,total:101,failed:noFailures ? 0 : 1,deliveries}});
        }
        if (url.pathname==='/api/miniapp/webhooks/72/deliveries') {
          return route.fulfill({json:{endpoint:b,total:0,failed:0,deliveries:[]}});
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
        showConfirm:(text,done)=>{(window.settingConfirms ||= []).push({text,done});},
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);



    await page.goto('http://journal.test/miniapp/');
    await page.evaluate(()=>openIntegrations());
    await page.locator('#s-integrations .row').filter({hasText:'Own'}).click();
    await page.waitForFunction(()=>document.querySelector('#s-ig-wh.show'));
    await page.evaluate(()=>{openWebhook(72);});
    const body=page.locator('#s-ig-wh-body');
    await body.getByText('Other',{exact:true}).waitFor();
    assert.ok(release);
    const late=page.waitForResponse(r=>r.url().endsWith('/71/deliveries'));
    release();
    await (await late).finished();
    if (process.env.JOURNAL_BASELINE) {
      await body.getByText('Own',{exact:true}).waitFor();
      await page.evaluate(()=>openWebhook(71));
      await body.getByText('Latest delivery',{exact:true}).waitFor();
      assert.equal(await body.getByText(/Только неудачные/).count(),0);
      console.log(`BEFORE ${width} ${theme}: stale response replaced the destination; hidden incident has no filter`);
      await page.close();
      continue;
    }
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await body.getByText('Other',{exact:true}).count(),1);
    await page.evaluate(()=>openWebhook(71));
    await body.getByText('Latest delivery',{exact:true}).waitFor();
    const filter=body.getByRole('button',{name:'Только сбои (1)'});
    await filter.focus();
    await page.keyboard.press('Enter');
    await body.getByText('Older incident',{exact:true}).waitFor();
    assert.equal(await body.getByText('Latest delivery',{exact:true}).count(),0);
    assert.equal(await filter.getAttribute('aria-pressed'),'true');
    assert.ok(await filter.evaluate(el=>el===document.activeElement));
    assert.equal(await body.getByText('Журнал доставок · 1 из 1').count(),1);
    assert.equal(await body.getByRole('button',{name:'Повторить сбои из списка'}).count(),1);
    noFailures=true;
    await page.evaluate(()=>openWebhook(71));
    await body.getByText('Сбоев нет',{exact:true}).waitFor();
    assert.equal(await body.getByRole('button',{name:'Повторить сбои из списка'}).count(),0);
    const filterZero=body.getByRole('button',{name:'Только сбои (0)'});
    await filterZero.click();
    await body.getByText('Latest delivery',{exact:true}).waitFor();
    assert.equal(await filterZero.getAttribute('aria-pressed'),'false');
    assert.ok(await body.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert.equal(writes,0);
    assert.deepEqual(errors,[]);
    console.log(`AFTER ${width} ${theme}: visible older failure, correct empty state, keyboard focus, no writes`);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
