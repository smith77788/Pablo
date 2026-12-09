import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const out = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-manual-complaint-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', out]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [320,390,1280].flatMap(w=>['dark','light'].map(t=>[w,t]))) {
    const page = await browser.newPage({viewport:{width,height:844}, serviceWorkers:'block'});
    page.setDefaultTimeout(8000);
    const writes = [];
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route=>{
      const req = route.request(), url = new URL(req.url()), p = url.pathname;
      if (url.hostname !== 'infr-test.test') return route.abort();
      if (p.endsWith("/telegram-web-app.js")) return route.fulfill({contentType:"application/javascript",body:""});
      if (p.startsWith('/api/')) {
        if (req.method() !== 'GET' && !['/api/miniapp/auth','/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(p)) writes.push(p);
        if (p.endsWith('/auth')) return route.fulfill({json:{token:'fixture',user_id:1}});
        if (p.endsWith('/report_channels')) return route.fulfill({json:{categories:[{key:'spam',label:'Спам'}]}});
        return route.fulfill({json:{ok:true,email:[]}});
      }
      const file = path.resolve(out, p.replace(/^\/miniapp\//,'') || 'index.html');
      if (!file.startsWith(out+path.sep) || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript',
        '.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(color=>{
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'fixture',initDataUnsafe:{user:{id:1,first_name:'Test'}},
        colorScheme:color, themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop,
        onEvent:noop, offEvent:noop, setHeaderColor:noop, setBackgroundColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop},
        openTelegramLink:url=>{window.fixtureOpened = url;}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      Object.defineProperty(navigator,'clipboard',{configurable:true,get:()=>({writeText:async value=>{
        window.fixtureCopied = value;
      }})});
      localStorage.setItem('infragram_session_token','fixture');
    },theme);
    await page.goto('http://infr-test.test/miniapp/');
    await page.evaluate(()=>openStrike());
    await page.getByRole('button',{name:'Подготовить жалобу для Telegram'}).click();
    await page.locator('#cmpCategory option[value=spam]').waitFor({state:'attached'});
    await page.getByLabel('Ресурс или сообщение').fill('https://t.me/example_test/41');
    await page.getByLabel('Категория нарушения').selectOption('spam');
    await page.getByLabel('Что произошло и что проверить').fill('Проверяемое описание возможного нарушения <img src=x>.');
    await page.getByRole('button',{name:'Подготовить черновик'}).click();
    await page.getByText('Черновик · не отправлен.',{exact:false}).waitFor();
    assert.equal(await page.evaluate(()=>window.fixtureOpened),undefined);
    assert.equal(await page.locator(':focus').getAttribute('id'),'cmpOpenEvidence');
    await page.getByRole('button',{name:'Скопировать текст'}).click();
    assert.match(await page.evaluate(()=>window.fixtureCopied),/<img src=x>/);
    await page.getByRole('button',{name:'Открыть сообщение в Telegram'}).click();
    assert.equal(await page.evaluate(()=>window.fixtureOpened),'https://t.me/example_test/41');
    await page.getByLabel('Ссылки на сообщения, по одной в строке').fill('https://t.me/different/42');
    assert.equal(await page.locator('#cmpResult').isVisible(),false);
    await page.getByRole('button',{name:'Подготовить черновик'}).click();
    assert.match(await page.locator('#complaintErr').textContent(),/другой ресурс/);
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(width,theme,'manual draft, safe handoff, no writes');
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(out,{recursive:true,force:true});
}
