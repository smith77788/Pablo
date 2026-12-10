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



    const reads=[];
    let attempt=0, release, releaseNext, locked=false, empty=false, personalReads=0;
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p.startsWith('/api/miniapp/host_server/'))assert.equal(req.method(),'GET');
        if(p==='/api/miniapp/host_server/status')return route.fulfill({json:{has_access:!locked,kinds:['server','proxy']}});
        if(p==='/api/miniapp/host_server/my'){
          personalReads++;return route.fulfill({json:{offerings:[],incoming:[],outgoing:[]}});
        }
        if(p==='/api/miniapp/host_server/market'){
          const kind=url.searchParams.get('kind')||'', offset=+url.searchParams.get('offset');
          reads.push([kind,offset]);
          const row=(id,title)=>({id,title,kind:kind||'server',price_usd:5,period:'day'});
          if(empty)return route.fulfill({json:{offerings:[],page:{offset,limit:30,shown:0,total:0,has_more:false}}});
          if(!kind&&offset===30){
            if(++attempt===1)return route.fulfill({status:400,json:{error:'Failed fixture'}});
            if(attempt===2)await new Promise(resolve=>{release=resolve;});
            if(attempt===4)await new Promise(resolve=>{releaseNext=resolve;});
            if(attempt===5)return route.fulfill({status:403,json:{error:'Denied fixture'}});
          }
          const offers=kind?[row(kind==='proxy'?400:500,kind==='proxy'?'Только прокси':'Только серверы')]:
            offset?[row(31,'Старая страница')]:Array.from({length:30},(_,i)=>row(i+1,'Предложение '+(i+1)));
          return route.fulfill({json:{offerings:offers,page:{offset,limit:30,shown:offers.length,
            total:kind?1:31,has_more:!kind&&!offset}}});
        }
        return route.fulfill({json:{}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html',file=path.resolve(output,name);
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

    await page.evaluate(()=>{openHostMarket();});
    const host=page.locator('#s-hostmarket'),more=host.getByRole('button',{name:'Загрузить ещё',exact:true});
    const proxy=host.getByRole('button',{name:/Прокси$/});
    await host.getByText('Показано 30 из 31').waitFor();
    await more.click();
    await host.getByText('Не удалось догрузить предложения',{exact:false}).waitFor({timeout:2200});
    assert.equal(await host.getByText('Предложение 1',{exact:true}).count(),1);
    await more.click();
    for(let i=0;i<80&&!release;i++)await page.waitForTimeout(20);
    assert.equal(typeof release,'function');
    await more.click();
    assert.equal(attempt,2);
    await proxy.focus();await proxy.press('Enter');
    await host.getByText('Только прокси',{exact:true}).waitFor();
    release();await page.waitForTimeout(160);
    assert.equal(await host.getByText('Старая страница',{exact:true}).count(),0);
    assert.equal(await proxy.getAttribute('aria-pressed'),'true');
    await proxy.focus();await proxy.press('Space');
    await more.click();
    await host.getByText('Старая страница',{exact:true}).waitFor();
    assert.equal(await more.count(),0);
    await page.evaluate(()=>{openHostMarket();});
    await more.click();
    for(let i=0;i<80&&!releaseNext;i++)await page.waitForTimeout(20);
    assert.equal(typeof releaseNext,'function');
    await page.evaluate(()=>{back();openHostMarket();});
    await more.waitFor();
    releaseNext();await page.waitForTimeout(160);
    assert.equal(await host.getByText('Старая страница',{exact:true}).count(),0);
    await more.click();
    await host.getByText('Витрина больше недоступна').waitFor();
    assert.equal(await host.getByText('Предложение 1',{exact:true}).count(),0);
    assert.equal(personalReads,5,'pagination must not re-fetch private dashboard');
    empty=true;
    await page.evaluate(()=>{openHostMarket();});
    await host.getByText('Пока нечего арендовать',{exact:true}).waitFor();
    assert.equal(await more.count(),0);
    locked=true;
    await page.evaluate(()=>{openHostMarket();});
    await host.getByRole('button',{name:'Подключить модуль',exact:true}).waitFor();
    assert.equal(personalReads,6);
    assert.deepEqual(reads,[['',0],['',30],['',30],['proxy',0],['',0],['',30],['',0],['',30],['',0],['',30],['',0]]);
    assert.deepEqual(errors,[]);
    console.log('OK '+width+'px host market browse with stale/retry/scope guards, no writes');
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
