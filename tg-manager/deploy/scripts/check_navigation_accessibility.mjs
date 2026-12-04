// Production-bundle regression for narrow and wide navigation. No real Telegram.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'nav-a11y-'));
const screenshots = process.env.NAV_SCREENSHOT_DIR;
const screenshotOnly = process.env.NAV_SCREENSHOTS_ONLY === '1';
if (screenshots) fs.mkdirSync(screenshots, {recursive:true});
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ ok:true, items:[], rows:[], stats:{}, total:0 }));
  }
  const file = path.resolve(dir, url.pathname.replace(/^\/miniapp\//, '') || 'index.html');
  if (!file.startsWith(dir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.writeHead(404); return res.end();
  }
  res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'application/javascript'
    : file.endsWith('.css') ? 'text/css' : 'text/html' });
  res.end(fs.readFileSync(file));
});

let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.NAV_SOURCE_DIR || path.join(root, 'mini_app'), dir], { cwd: root });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320, 390]) for (const theme of ['dark', 'light']) {
    const context = await browser.newContext({ viewport: {width, height:844}, colorScheme:theme, reducedMotion:'reduce' });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.hostname !== '127.0.0.1') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) {
        return route.fulfill({ contentType:'application/javascript', body:'' });
      }
      return route.continue();
    });
    await page.addInitScript(theme => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = { initData:'stub', initDataUnsafe:{user:{id:1,first_name:'Тест'}},
        colorScheme:theme, themeParams:{}, platform:'android', version:'8.0',
        isVersionAtLeast:()=>true, ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop}, BackButton:{show:noop,hide:noop,onClick:noop} };
      Object.defineProperty(window, 'Telegram', {get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);
    await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
    await page.waitForFunction(() => typeof window.openDrawer === 'function');
    const menu = page.locator('#s-home .hdr-burger');
    const drawer = page.locator('#navDrawer');
    const close = page.locator('#navClose');
    const search = page.locator('#navFind');
    const clear = page.locator('#navClear');
    const capture = name => screenshots && page.screenshot({path:path.join(screenshots,`${name}-${width}-${theme}.png`)});
    if (screenshotOnly) {
      await menu.click();
      await page.locator('#navDrawer.on #navBody .nav-item').first().waitFor();
      await capture('mobile');
      await page.setViewportSize({width:1280,height:844});
      await page.waitForFunction(() => document.body.classList.contains('wide'));
      await capture('desktop');
      await context.close();
      continue;
    }
    const focused = loc => loc.evaluate(el => el === document.activeElement);
    assert.equal(await drawer.isVisible(), false);
    assert.equal(await drawer.getAttribute('inert'), '');
    await page.keyboard.press('Tab');
    assert.equal(await drawer.evaluate(el => el.contains(document.activeElement)), false);
    await menu.focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => document.activeElement.id === 'navClose').catch(async err => {
      console.error({errors, state:await page.evaluate(() => ({
        active:document.activeElement.outerHTML.slice(0,180), drawer:document.querySelector('#navDrawer').outerHTML.slice(0,160),
        wide:document.body.classList.contains('wide'),
      }))});
      throw err;
    });
    assert.equal(await menu.getAttribute('aria-expanded'), 'true');
    assert.equal(await drawer.locator('[data-tab=home]').getAttribute('aria-current'), 'page');
    await capture('mobile');
    await page.keyboard.press('Tab');
    assert.equal(await focused(search), true);
    await search.fill('нет такого раздела 123');
    await page.locator('#navMatchCount').getByText('Найдено: 0').waitFor();
    assert.equal(await page.locator('#navFindEmpty').isVisible(), true);
    await page.keyboard.press('Tab');
    assert.equal(await focused(clear), true);
    await page.keyboard.press('Tab');
    assert.equal(await focused(close), true);
    await page.keyboard.press('Shift+Tab');
    assert.equal(await focused(clear), true);
    await page.keyboard.press('Enter');
    assert.equal(await search.inputValue(), '');
    assert.equal(await focused(search), true);
    await page.keyboard.press('Escape');
    assert.equal(await drawer.isVisible(), false);
    assert.equal(await menu.getAttribute('aria-expanded'), 'false');
    assert.equal(await focused(menu), true);
    await page.keyboard.press('Space');
    await page.waitForFunction(() => document.activeElement.id === 'navClose');
    await page.setViewportSize({width:1280,height:844});
    await page.waitForFunction(() => document.body.classList.contains('wide'));
    assert.equal(await drawer.isVisible(), true);
    assert.equal(await drawer.getAttribute('inert'), null);
    assert.equal(await drawer.evaluate(el => el.classList.contains('on')), false);
    await capture('desktop');
    await search.focus();
    await page.setViewportSize({width,height:844});
    await page.waitForFunction(() => !document.body.classList.contains('wide'));
    assert.equal(await drawer.isVisible(), false);
    assert.equal(await drawer.getAttribute('inert'), '');
    assert.equal(await focused(menu), true);
    await menu.click();
    await drawer.locator('[data-tab=more]').click();
    await page.locator('#s-more').waitFor({state:'visible'});
    assert.equal(await drawer.isVisible(), false);
    assert.equal(await drawer.locator('[data-tab=more]').getAttribute('aria-current'), 'page');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);
    assert.deepEqual(errors, []);
    console.log(`OK ${width}px ${theme} → desktop → mobile`);
    await context.close();
  }
} finally {
  await browser?.close();
  if (server.listening) await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  fs.rmSync(dir, { recursive: true, force: true });
}
