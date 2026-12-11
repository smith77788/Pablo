// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-bot-delivery-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[2], sys.argv[1])', output, process.env.BOT_DELIVERY_SOURCE || "mini_app"]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [320,390,1280].flatMap(w=>['light','dark'].map(t=>[w,t]))) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));

    const name = 'Свой бот ' + 'Сверхдлинный_'.repeat(12);
    const owned = {bot_id:101, first_name:name, is_active:true, is_owned:true};
    const secret = 'SYNTHETIC_PRIVATE_PATH';
    const apiData = {url:'https://receiver.example/' + secret, pending_update_count:9,
      last_error_message:'Ошибка: https://receiver.example/' + secret + ' <img onerror=alert(1)>',
      last_error_date:1733140800, allowed_updates:['message'], max_connections:30};
    let mode = 'live', resolveSlow, requestCount = 0, apiWrites = [];
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='projects.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname === '/api/miniapp/bot/101') {
          return route.fulfill({json:{bot:owned,active_subscribers:0,total_subscribers:0,active_funnels:0,auto_replies:0}});
        }
        const match = url.pathname.match(/^\/api\/miniapp\/bot\/(\d+)\/webhook$/);
        if (match) {
          const id = Number(match[1]);
          if (route.request().method() === 'DELETE') {
            apiWrites.push(id);
            return route.fulfill({json:{ok:mode==='accepted'}});
          }
          requestCount++;
          if (id===101 && mode==='slow') await new Promise(resolve=>{resolveSlow=resolve;});
          if (id===202) return route.fulfill({json:{url:'', pending_update_count:0}});
          if (mode==='fail') {
            if(process.env.BOT_DELIVERY_BASE==='1') return route.fulfill({json:{url:'',pending_update_count:0}});
            return route.fulfill({status:502,json:{error:'Telegram не подтвердил статус'}});
          }
          if (mode==='accepted') return route.fulfill({json:{url:'',pending_update_count:9}});
          return route.fulfill({json:apiData});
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
      window.testDeliveryWebApp=wa;
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);


    page.setDefaultTimeout(8000);
    await page.goto('http://projects.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const open = (id, name) => page.evaluate(([a,b])=>openBotWebhook(a,b),[id,name]);
    const screen = page.locator('#s-webhook');
    const shots = process.env.BOT_DELIVERY_SHOTS;
    await page.evaluate(bot=>{BOTS=[bot];return openBot(bot.bot_id);},owned);
    await page.locator('#s-botdetail summary').filter({hasText:/^Инструменты/}).click();
    await page.locator('#s-botdetail').getByText('Вебхук',{exact:true}).click();
    if (process.env.BOT_DELIVERY_BASE==='1') {
      await screen.getByText('Ожидающих обновлений').waitFor();
      assert.match(await screen.textContent(),new RegExp(secret));
      if(shots) await page.screenshot({path:path.join(shots,'before-'+width+'-'+theme+'.png')});
      mode='fail';
      await open(101,name);
      await screen.getByText('Вебхук не установлен.',{exact:false}).waitFor();
      mode='slow';
      const stale = open(101,name);
      const limit = Date.now()+3000;
      while(!resolveSlow && Date.now()<limit) await new Promise(resolve=>setTimeout(resolve,20));
      assert.equal(typeof resolveSlow,'function');
      await open(202,'Другой бот');
      resolveSlow();
      await stale;
      await screen.getByText('Ожидающих обновлений',{exact:true}).waitFor();
      assert.match(await screen.locator('#webhook-title').textContent(),/Другой бот/);
      console.log({width,theme,baselineAddressVisible:true,falseDisconnected:true,staleCard:true});
      await page.close();
      continue;
    }
    await screen.getByRole('status').getByText('Вебхук настроен',{exact:true}).waitFor();
    await screen.getByText('Ожидают доставки: 9',{exact:true}).waitFor();
    await screen.getByText(/Последняя ошибка Telegram ·/).waitFor();
    assert.doesNotMatch(await screen.textContent(), new RegExp(secret));
    assert.equal(await screen.locator('#webhookBody img').count(),0);
    if(shots) await page.screenshot({path:path.join(shots,'after-'+width+'-'+theme+'.png')});
    const details = screen.getByText('Адрес и параметры',{exact:true});
    await details.press('Enter');
    await screen.getByText(apiData.url,{exact:true}).waitFor();
    await page.evaluate(()=>{copyToClipboard=text=>{window.copiedWebhook=text;};});
    await screen.getByRole('button',{name:'Скопировать адрес'}).press('Enter');
    assert.equal(await page.evaluate(()=>window.copiedWebhook),apiData.url);
    await details.press('Enter');
    await page.waitForFunction(value=>!document.querySelector('#webhookBody').textContent.includes(value),secret);

    const refresh = screen.getByRole('button',{name:'Проверить снова'});
    mode='fail';
    await refresh.click();
    await screen.getByRole('status').getByText('Не удалось узнать статус. Проверьте снова.').waitFor();
    assert.doesNotMatch(await screen.textContent(), /Ожидают доставки: 0|Вебхук не установлен/);
    mode='live';
    await refresh.press('Enter');
    await screen.getByRole('status').getByText('Вебхук настроен',{exact:true}).waitFor();

    const stop = screen.getByRole('button',{name:'Отключить вебхук'});
    await stop.press('Enter');
    const confirmation = await page.evaluate(()=>window.settingConfirms.at(-1).text);
    assert.match(confirmation,/Свой бот.*#101/);
    assert.ok(confirmation.length<=256);
    assert.equal(await stop.isEnabled(),false);
    await page.evaluate(()=>window.settingConfirms.at(-1).done(true));
    await screen.getByText(/Ответ на отключение не подтверждён/).waitFor();
    assert.deepEqual(apiWrites,[101]);
    assert.equal(await stop.count(),0);
    await refresh.press('Enter');
    await stop.waitFor();
    await stop.press('Enter');
    await open(202,'Другой бот');
    await page.evaluate(()=>window.settingConfirms.at(-1).done(true));
    await screen.getByRole('status').getByText('Вебхук не установлен',{exact:true}).waitFor();
    assert.deepEqual(apiWrites,[101]);

    mode='slow';
    const before = requestCount;
    const slow = open(101,name);
    const until = Date.now()+3000;
    while(!resolveSlow && Date.now()<until) await new Promise(resolve=>setTimeout(resolve,20));
    assert.equal(typeof resolveSlow,'function');
    await open(202,'Другой бот');
    resolveSlow();
    await slow;
    assert.equal(requestCount-before,2);
    assert.doesNotMatch(await screen.textContent(),/Ожидают доставки: 9/);
    assert.match(await screen.locator('#webhook-title').textContent(),/Другой бот/);

    mode='live';
    await open(101,name);
    await stop.press('Enter');
    mode='accepted';
    await page.evaluate(()=>window.settingConfirms.at(-1).done(true));
    await screen.getByText('Telegram подтвердил отключение.',{exact:true}).waitFor();
    await screen.getByText('Ожидают доставки: 9',{exact:true}).waitFor();
    assert.equal(await refresh.evaluate(e=>e===document.activeElement),true);
    assert.deepEqual(apiWrites,[101,101]);

    mode='live';
    await open(101,name);
    await details.press('Enter');
    await screen.getByText(apiData.url,{exact:true}).waitFor();
    await stop.press('Enter');
    await page.evaluate(()=>{
      window.testDeliveryWebApp.initData='different-synthetic-proof';
      window.dispatchEvent(new Event('focus'));
    });
    assert.doesNotMatch(await screen.textContent(),new RegExp(secret));
    assert.match(await screen.textContent(),/Сеанс изменился/);
    await page.evaluate(()=>window.settingConfirms.at(-1).done(true));
    assert.deepEqual(apiWrites,[101,101]);
    assert.equal(await stop.count(),0);
    await open(202,'Другой бот');
    await screen.getByRole('status').getByText('Вебхук не установлен',{exact:true}).waitFor();
    assert.doesNotMatch(await screen.textContent(),new RegExp(secret));
    assert.deepEqual(apiWrites,[101,101]);
    mode='live';
    await open(101,name);
    await stop.press('Enter');
    await page.evaluate(()=>{
      window.testDeliveryWebApp.initData='third-synthetic-proof';
      window.settingConfirms.at(-1).done(true);
    });
    await screen.getByText(/Сеанс изменился/).waitFor();
    await open(101,name);
    assert.deepEqual(apiWrites,[101,101]);
    await details.press('Enter');
    await screen.getByText(apiData.url,{exact:true}).waitFor();
    await page.evaluate(()=>back());
    assert.doesNotMatch(await screen.textContent(),new RegExp(secret));
    assert.equal(await screen.isVisible(),false);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    assert.deepEqual(errors,[]);
    console.log({width,theme,baselineAddressVisible:false,falseDisconnected:false,confirmedQueue:9});
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
