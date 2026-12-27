// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-press-'));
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



    const reads = [];
    let secondAttempt = 0, release, releaseList, holdList=false;
    const at = i => new Date(Date.UTC(2026,11,9,0,i)).toISOString();
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.hostname !== 'inventory.test') return route.abort();
      const p = url.pathname;
      if (p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (p.startsWith('/api/')) {
        if (p === '/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (p === '/api/miniapp/proxies' && holdList) {
          await new Promise(resolve=>{releaseList=resolve;});
          holdList=false;
          return route.fulfill({status:400,json:{error:'Fixture list read rejected'}});
        }
        if (p === '/api/miniapp/proxies') return route.fulfill({json:{proxies:[
          {id:41,label:'Fixture A',host:'first.test',port:1080,is_alive:true},
          {id:42,label:'Fixture B',host:'second.test',port:1080,is_alive:true}],total:2}});
        const match=p.match(/^\/api\/miniapp\/proxy\/(41|42)\/history$/);
        if (match) {
          assert.equal(req.method(),'GET');
          const id=+match[1], offset=+url.searchParams.get('offset');
          reads.push([id,offset]);
          if(id===41&&offset===60) {
            if (++secondAttempt===1) return route.fulfill({status:400,json:{error:'Test read rejected'}});
            if(secondAttempt===4)return route.fulfill({status:403,json:{error:'Denied fixture'}});
            await new Promise(resolve=>{release=resolve;});
          }
          const items=id===42?[]:offset>0?[{checked_at:at(60),success:false,error:'Fixture older row'}]:
            Array.from({length:60},(_,i)=>({checked_at:at(i),success:true,latency_ms:3}));
          const total=id===42?0:61;
          return route.fulfill({json:{items,total,fails:1,median_ms:3,page:{offset,limit:60,shown:items.length,total,has_more:offset+items.length<total}}});
        }
        return route.fulfill({json:{}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html', file=path.resolve(output,name);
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
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{ window.fixtureTelegramBack=fn; }}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);



    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});

    holdList=true;
    await page.evaluate(()=>{openProxies();});
    await page.locator('#proxyList .spin-wrap > .spin').waitFor();
    assert.equal(await page.locator('#proxyList').innerHTML(),'<div class="spin-wrap"><div class="spin"></div></div>');
    for(let i=0;i<80&&!releaseList;i++)await page.waitForTimeout(20);
    assert.equal(typeof releaseList,'function');
    releaseList();
    const retry=page.locator('#proxyList .err-retry');
    await retry.waitFor();
    assert.equal(await page.locator('#proxyList .spin-wrap').count(),0);
    await retry.click();
    const source=page.locator('#proxyList').getByLabel('История проверок прокси');
    await source.first().click();
    const dialog=page.getByRole('dialog',{name:'История проверок прокси'});
    // Локатор по классу UI.more, а не по имени: на время догрузки
    // uxMoreGuard меняет подпись на «Загружаю…» и ставит disabled, и третий
    // клик ниже должен попасть именно в эту, занятую кнопку.
    const more=dialog.locator('button.ui-more-btn');
    await dialog.getByText('Показано 60 из 61').waitFor();
    await more.waitFor();
    await more.click();
    await dialog.getByText('Не удалось догрузить историю',{exact:false}).waitFor({timeout:1800});
    assert.equal(await dialog.getByText('🟢 Ответил',{exact:true}).count(),60);
    await more.click();
    for(let i=0;i<80&&!release;i++)await page.waitForTimeout(20);
    assert.equal(typeof release,'function');
    // uxMoreGuard держит кнопку disabled («Загружаю…») — обычный click ждёт
    // enabled и падает по таймауту. force=click мимо; охранник обязан отбить.
    await more.click({force:true});
    assert.equal(secondAttempt,2);
    assert.equal(await more.isDisabled(), true, 'кнопка должна быть disabled на время догрузки');
    await dialog.getByRole('button',{name:'Закрыть',exact:true}).click();
    await source.nth(1).click();
    await dialog.getByText('Этот прокси ещё ни разу не проверялся',{exact:false}).waitFor();
    release();
    await page.waitForTimeout(220);
    assert.equal(await dialog.getByText('Fixture older row',{exact:false}).count(),0);
    await dialog.getByRole('button',{name:'Закрыть',exact:true}).click();
    await source.first().click();
    await more.click();
    for(let i=0;i<80&&secondAttempt<3;i++)await page.waitForTimeout(20);
    assert.equal(secondAttempt,3);
    release();
    await dialog.getByText('Fixture older row',{exact:false}).waitFor();
    assert.equal(await more.count(),0);
    await dialog.getByRole('button',{name:'Закрыть',exact:true}).click();
    await source.first().click();
    await more.click();
    await dialog.getByText('История этого прокси больше недоступна').waitFor();
    assert.equal(await dialog.getByText('🟢 Ответил',{exact:true}).count(),0);
    assert.equal(await more.count(),0);
    assert.deepEqual(reads,[[41,0],[41,60],[41,60],[42,0],[41,0],[41,60],[41,0],[41,60]]);
    assert.deepEqual(errors,[]);
    console.log('OK '+width+'px retry same offset, late close/switch ignored, terminal older row');
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
