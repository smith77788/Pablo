// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-inventory-'));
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

    const traffic=[];
    let downloads=0;
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='inventory.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname === '/miniapp/network_inventory.js' && ++downloads === 1)
        return route.fulfill({status:503, body:''});
      if (url.pathname.startsWith('/api/')) {
        if(url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        traffic.push([req.method(),url.pathname]);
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

    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});

    await page.evaluate(()=>{ openNetworkBuilder(); });
    assert.equal(downloads, 0, 'Подгрузка только по нажатию');
    const button = page.getByRole('button',{name:'Сверить сетку'});
    await button.click();
    await page.getByText('Не загрузилась сверка. Повторите.', {exact:true}).waitFor();
    assert.equal(downloads, 1);
    await button.click();
    const screen = page.locator('#s-network-inventory');
    await screen.waitFor();
    assert.equal(downloads, 2, 'После 503 повторная загрузка удалась');
    // Wait for startup to finish; the planner itself must make no requests.
    await page.waitForTimeout(250);
    traffic.length = 0;
    const current = screen.getByRole('textbox',{name:'Что уже есть'});
    const desired = screen.getByRole('textbox',{name:'Что должно быть'});
    const go = screen.getByRole('button',{name:'Сверить', exact:true});
    const report = screen.locator('[data-inventory-report]');
    const make = (start, end) => Array.from({length:end-start},(_, k)=>{
      const i = start+k;
      return ['channel','key-'+i,'Ресурс '+i,'Портфель-'+i].join('\t');
    }).join('\n');
    const t0=Date.now();
    await current.fill(make(0, 1000));
    await desired.fill(make(20, 1020));
    await go.click();
    await report.getByRole('list').waitFor();
    assert.equal(await report.getByRole('listitem').count(),30);
    assert.match(await report.textContent(), /Нет в текущем списке · 20/);
    assert.match(await report.textContent(), /Нет в плане · 20/);
    let status = report.getByRole('combobox');
    await status.selectOption('desired');
    assert.equal(await report.getByRole('listitem').count(),20);
    await report.getByRole('searchbox').fill('портфель-1019');
    assert.equal(await report.getByRole('listitem').count(),1);
    await report.getByRole('searchbox').fill('Не найдено');
    assert.equal(await report.getByRole('listitem').count(),0);

    await desired.fill('<img src=x onerror=alert(1)>');
    assert.equal(await report.getByRole('listitem').count(),0);
    await go.click();
    assert.match(await report.textContent(), /План. Строка 1/);
    await desired.fill('channel\tkey-a\t<img src=x onerror=alert(1)>\tРовно');
    await go.click();
    assert.equal(await report.locator('img').count(), 0);
    assert.match(await report.textContent(), /<img src=x onerror=alert\(1\)>/);

    const bounds = await screen.evaluate(el=>({client:el.clientWidth,scroll:el.scrollWidth, outside:[...el.querySelectorAll('*')].map(e=>[e.tagName,e.className,e.getBoundingClientRect().left,e.getBoundingClientRect().right,e.clientWidth,e.scrollWidth]).filter(x=>x[2]<0||x[3]>el.getBoundingClientRect().right+1||x[5]>x[4]+2).slice(0,10)}));
    assert.ok(bounds.scroll <= bounds.client+1, JSON.stringify(bounds));
    assert.deepEqual(traffic,[]);
    assert.deepEqual(errors,[]);
    console.log(width, theme, '1000+1000 строк, 30 DOM-строк на страницу; 0 запросов; 0 ошибок', Date.now()-t0, 'мс со всеми действиями');
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
