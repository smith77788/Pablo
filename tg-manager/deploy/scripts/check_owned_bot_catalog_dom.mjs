// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-bot-catalog-'));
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



    const waits=new Map(), reads=[], requests=[];
    const wide='9007199254741001', title='Архивный бот <тест>';
    const basic={bot_id:45,username:'ordinary_bot',first_name:'Бот первой страницы',is_active:true};
    const loaded=[basic,...Array.from({length:499},(_,i)=>({bot_id:i+100,username:'fixture_'+i,first_name:'Обычный '+i,is_active:true}))];
    const found={id:wide,title,username:'owned_archive_bot',extra_username:'deep_alias',is_active:false};
    let downloads=0, error=true;
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.endsWith('/bot_catalog_search.js')&&++downloads===1)return route.fulfill({status:503,body:''});
      if(p.startsWith('/api/')){
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p==='/api/miniapp/bots')return route.fulfill({json:{bots:loaded,total:1601}});
        if(p==='/api/miniapp/find'){
          const q=url.searchParams.get('q'),scope=url.searchParams.get('scope'), offset=+url.searchParams.get('offset');
          reads.push({q,scope,offset});
          if(q==='старый')await new Promise(resolve=>waits.set(q,resolve));
          if(q==='сбой'&&error)return route.fulfill({status:400,json:{error:'Тестовый сбой каталога'}});
          const row=q==='старый'?{...found,title:'Запоздавший'}:offset?{...found,title:'Вторая страница'}:found;
          return route.fulfill({json:{items:[row],page:{total:offTotal(offset,q),has_more:q==='группа'&&!offset}}});
        }
        if(p==='/api/miniapp/bot/'+wide){
          requests.push(p);
          return route.fulfill({json:{bot:{bot_id:Number(wide),bot_id_text:wide,username:found.username,first_name:title,is_active:false},
            active_subscribers:0,total_subscribers:0,recent_users:[]}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    function offTotal(offset,q){return offset||q==='группа'?31:1;}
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
    await page.evaluate(()=>{goTab('bots');loadBots();});
    await page.getByText('Бот первой страницы',{exact:true}).waitFor();
    assert.equal(downloads,0);
    if(process.env.BOT_CATALOG_BASELINE) {
      await page.evaluate(async()=>await openBotByUsername('deep_alias'));
      assert.equal(requests.length,0);
      console.log(width,theme,'alias outside the loaded list did not open');
      await page.close();continue;
    }
    const button=page.getByRole('button',{name:'Поиск по всем своим ботам'});
    await button.click();
    await page.getByText('Не загрузился поиск. Повторите.',{exact:true}).waitFor();
    await button.click();
    const pane=page.locator('#s-bot-catalog'), input=pane.getByRole('searchbox');
    await input.fill('старый');
    for(let i=0;i<60&&!waits.has('старый');i++)await page.waitForTimeout(20);
    assert.equal(waits.has('старый'),true);
    await input.fill('группа');
    await pane.getByRole('button',{name:'Открыть '+title,exact:true}).waitFor();
    waits.get('старый')();
    await page.waitForTimeout(150);
    assert.equal(await pane.getByText('Запоздавший',{exact:true}).count(),0);
    await pane.getByRole('button',{name:'Дальше'}).click();
    await pane.getByText('Вторая страница',{exact:true}).waitFor();
    await pane.getByRole('button',{name:'Назад по списку'}).click();
    await pane.getByText(title,{exact:true}).waitFor();
    await input.fill('сбой');
    await pane.getByText('Тестовый сбой каталога',{exact:true}).waitFor();
    error=false;
    await pane.getByRole('button',{name:'Повторить'}).click();
    await pane.getByText(title,{exact:true}).waitFor();
    await pane.getByRole('combobox').selectOption('paused');
    await pane.getByRole('button',{name:'Открыть '+title,exact:true}).waitFor();
    assert.ok(await pane.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
    if(process.env.BOT_CATALOG_SHOTS)await page.screenshot({path:path.join(process.env.BOT_CATALOG_SHOTS,width+'.png')});
    await pane.getByRole('button',{name:'Открыть '+title,exact:true}).press('Enter');
    await page.locator('#s-botdetail.show .bot-phdr-name').waitFor();
    assert.deepEqual(requests,['/api/miniapp/bot/'+wide]);
    assert.ok(reads.every(r=>r.scope==='own_bots'));
    assert.equal(await page.evaluate(()=>BOTS.length),500);
    assert.deepEqual(errors,[]);
    console.log(width,theme,'all owned, cached list preserved, paused filter, exact card and no stale render');
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
