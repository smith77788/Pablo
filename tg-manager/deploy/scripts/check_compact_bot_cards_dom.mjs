// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-exact-username-'));
let browser;
const baseline = process.argv.includes('--baseline');
const bots = Array.from({length:76}, (_, i) => ({bot_id:i + 10, bot_id_text:String(i + 10), is_owned:i !== 2,
  username:'fixture_' + i, first_name:i === 0 ? 'Синтетический бот с очень длинным названием для проверки' : 'Пример ' + i,
  is_active:i !== 1, subscriber_count:i + 2}));
const jpeg = '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwCtRRRX2h4J/9k=';

try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    const requests = [];
    let inFlight = 0, peak = 0;
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p==='/api/miniapp/bots') return route.fulfill({json:{bots,total:bots.length,resource_menu:true}});
        if(p.endsWith('/avatar')) {
          assert.match(req.headers().authorization, /^Bearer stub/);
          requests.push(p);inFlight++;peak=Math.max(peak,inFlight);
          await new Promise(r=>setTimeout(r,100));
          inFlight--;
          return route.fulfill({json:{avatar:p.endsWith('/10/avatar')?jpeg:null}});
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


    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>goTab('bots'));
    const card = page.locator(baseline ? '.bot-card' : '.bc-card').first();
    await card.waitFor();
    const stats = await page.evaluate(old => {
      const selector = old ? '.bot-card' : '.bc-card';
      const list = [...document.querySelectorAll(selector)];
      const viewport = document.getElementById('botsBody').getBoundingClientRect();
      const edge = Math.min(viewport.bottom, innerHeight);
      return {height:Math.round(list[0].getBoundingClientRect().height),visible:list.filter(row => {
        const r=row.getBoundingClientRect(); return r.top >= viewport.top && r.bottom <= edge;
      }).length};
    }, baseline);
    if (!baseline){
      await page.locator('.bc-open[data-bot-id="11"]').getByText('На паузе', {exact:true}).waitFor();
      await card.locator('img').waitFor();
      await page.waitForFunction(() => document.querySelector('.bc-ava img')?.naturalWidth === 8);
      assert.equal(await page.locator('.bot-card-del').count(),0);
      assert.ok(requests.length < bots.length);
      assert.ok(peak <= 3);
      assert.ok(!requests.some(url=>url.endsWith('/12/avatar')));
      const menu = card.locator('[data-resource-menu]');
      const ava = await card.locator('.bc-ava').boundingBox(), more = await menu.boundingBox();
      assert.ok(ava.x + ava.width <= more.x);
      await menu.focus();
      await page.keyboard.press('Enter');
      await page.locator('#resourceActionsMore summary').click();
      await page.getByText('Поставить на паузу', {exact:true}).click();
      await page.waitForFunction(() => !!window.fixtureConfirm);
      await page.evaluate(() => { window.fixtureConfirm(false); window.fixtureConfirm = null; });
      await page.evaluate(()=>toggleBotSelMode());
      await page.locator('.bc-open').first().click();
      await page.waitForFunction(()=>document.querySelector('.bc-open')?.getAttribute('aria-pressed') === 'true');
      await page.locator('.bc-open').nth(3).click({modifiers:['Shift']});
      await page.waitForFunction(() => [...document.querySelectorAll('.bc-open')].slice(0, 5)
        .map(button => button.getAttribute('aria-pressed')).join(',') === 'true,true,true,true,false');
    }
    assert.deepEqual(errors,[]);
    console.log(width,theme,JSON.stringify({...stats,requests:requests.length,peak}));
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
