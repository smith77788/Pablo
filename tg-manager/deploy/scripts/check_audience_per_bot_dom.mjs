// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-audience-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const pending = new Map();
    let heldBeta = null, waitBeta = false;
    let hold = false, failSegments = false, dropBot = false, empty = false;

    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'audience.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        const api = url.pathname.replace('/api/miniapp/', '');
        if (api === 'bots') return route.fulfill({json:{bots:[
          ...(dropBot ? [] : [{bot_id:101, first_name:'Альфа' + ' длинное имя'.repeat(18)}]),
          {bot_id:202, username:'beta'},
          ...(empty ? [{bot_id:303, username:'empty'}] : []),
        ]}});
        const match = api.match(/^audience\/(analyze|segment)\/(\d+)$/);
        if (match) {
          const [, kind, id] = match;
          if (hold && id === '101') await new Promise(resolve => pending.set(kind,resolve));
          if (id === '202' && kind === 'segment' && waitBeta) await new Promise(resolve => {heldBeta = resolve;});
          if (id === '202' && kind === 'segment' && failSegments) return route.fulfill({status:500,json:{error:'Недоступно'}});
          if (kind === 'analyze') return route.fulfill({json:{
            total_subscribers:{101:100,202:200,303:0}[id],
            active_users:{101:1,202:2,303:0}[id], active_rate:id === '202' ? 0.75 : 1,
            retention_7d:0.5, retention_30d:0, peak_hour:0, peak_day:'Пн', avg_session_duration_min:1.5,
          }});
          return route.fulfill({json:{segments:id === '303' ? [] : [{
            name:id === '101' ? 'Сегмент Альфы' : 'Сегмент Беты',
            user_count:1, percentage:0.5, avg_engagement:51.2, description:'Данные для стенда',
          }]}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name = url.pathname.replace(/^\/miniapp\//, '') || 'index.html';
      const file = path.resolve(output, name);
      if (!file.startsWith(output + path.sep) || !fs.existsSync(file)) return route.fulfill({status:404});
      const types = {'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://audience.test/miniapp/');
    await page.evaluate(() => openAudienceAnalytics());
    await page.getByRole('tab',{name:/По ботам/}).click();
    const body = page.locator('#apbBody');
    const shot = process.env.APB_SCREENSHOTS;
    await body.getByText('Сегмент Альфы',{exact:true}).waitFor({timeout:7000});

    if (process.env.APB_BASELINE) {
      assert.match(await body.innerText(), /100,0%/);
      assert.match(await body.innerText(), /50,0%/);
      assert.equal(await body.getByRole('combobox').count(),0);
      if (shot) await page.screenshot({path:path.join(shot,`before-${width}-${theme}.png`)});
      hold = true;
      await body.getByRole('button',{name:/^Альфа/}).click();
      await body.getByRole('button',{name:'@beta'}).click();
      await body.getByText('Сегмент Беты',{exact:true}).waitFor();
      assert.equal(pending.size,2);
      for (const resolve of pending.values()) resolve();
      await body.getByText('Сегмент Альфы',{exact:true}).waitFor();
      assert.equal(await body.locator('.chip.on').innerText(),'@beta');
      console.log(`REPRO ${width} ${theme}: 1%→100%, 0.5%→50%, late Alpha rows shown under Beta`);
      await page.close();
      continue;
    }

    const picker = body.getByRole('combobox',{name:'Выберите бота'});
    const metrics = body.locator('#apbMetrics');
    const groups = body.locator('#apbGroups');
    assert.equal(await picker.inputValue(),'101');
    assert.match(await metrics.innerText(), /Удержание за 7 дней: 0,5%/);
    assert.match(await metrics.innerText(), /Удержание за 30 дней: 0%/);
    assert.match(await metrics.innerText(), /Доля активных[\s\S]*1%|1%[\s\S]*Доля активных/);
    assert.match(await groups.innerText(), /0,5% · в среднем 51,2 сообщ\./);
    if (shot) await page.screenshot({path:path.join(shot,`after-${width}-${theme}.png`)});
    assert.ok(await body.evaluate(el => el.scrollWidth <= el.clientWidth+1));
    assert.ok(await groups.locator('.li-sub').first().evaluate(el => el.scrollWidth <= el.clientWidth+1));
    assert.ok((await picker.boundingBox()).height >= 44);
    hold = true;
    await page.evaluate(() => {window.apbOld = apbLoadBot(101)});
    await picker.focus();
    await picker.press('ArrowDown');
    await body.getByText('Сегмент Беты',{exact:true}).waitFor();
    assert.equal(await picker.inputValue(),'202');
    assert.equal(await picker.evaluate(el => el === document.activeElement),true);
    assert.match(await metrics.innerText(), /0,75%/);
    assert.equal(pending.size,2);
    for (const resolve of pending.values()) resolve();
    await page.evaluate(() => window.apbOld);
    assert.equal(await body.getByText('Сегмент Альфы',{exact:true}).count(),0);

    waitBeta = true;
    await page.evaluate(() => {window.apbCurrent = apbLoadBot(202)});
    await metrics.getByText('0,75%',{exact:true}).waitFor();
    await groups.getByRole('status',{name:'Загрузка'}).waitFor();
    assert.ok(heldBeta);
    waitBeta = false;
    heldBeta();
    await page.evaluate(() => window.apbCurrent);

    failSegments = true;
    await page.evaluate(() => apbLoadBot(202));
    assert.match(await metrics.innerText(), /0,75%/);
    await groups.getByRole('button',{name:/Повторить/}).waitFor();
    assert.equal(await groups.getByText('Сегментов пока нет',{exact:true}).count(),0);
    failSegments = false;
    await groups.getByRole('button',{name:/Повторить/}).click();
    await groups.getByText('Сегмент Беты',{exact:true}).waitFor();

    hold = false;
    dropBot = true;
    empty = true;
    await picker.selectOption('101');
    await groups.getByText('Сегмент Альфы',{exact:true}).waitFor();
    await page.locator('#s-audience-bot').getByRole('button',{name:'Обновить'}).click();
    await groups.getByText('Сегмент Беты',{exact:true}).waitFor();
    assert.equal(await picker.inputValue(),'202');
    await picker.selectOption('303');
    await groups.getByText('Сегментов пока нет',{exact:true}).waitFor();
    assert.match(await metrics.innerText(), /Удержание за 7 дней: —/);
    assert.doesNotMatch(await metrics.innerText(), /Пик активности/);
    assert.deepEqual(errors,[]);
    console.log(`OK ${width} ${theme}: exact values, keyboard focus, race, section retry, safe selection fallback, no fake zero`);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
