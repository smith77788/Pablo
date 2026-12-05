// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const firstId = '-9007199254741011', secondId = '-9007199254741013';
const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-find-'));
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

    let release;
    const requests=[], detailReads=[], mutations=[];
    const result=(q,title,id)=>({q,found:1,direct:true,groups:[{key:'channels',icon:'📡',label:'Каналы и чаты',
      items:[{fn:'openChannel',title,subtitle:q,arg:id}]}],failed:[]});
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url()), u=url, pathname=u.pathname;
      if (u.hostname!=='find.test') return route.abort();
      if (pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (pathname.startsWith('/api/')) {
        if(pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(pathname))
          return route.fulfill({json:{}}); // existing Mini App boot telemetry, not resource work
        if (req.method()!=='GET') {
          mutations.push(pathname);
          return route.fulfill({status:405,json:{}});
        }
        if (pathname==='/api/miniapp/search/everything') {
          const q=u.searchParams.get('q');
          requests.push(q);
          if (q==='https://t.me/Region_Desk/73') return route.fulfill({json:result('@region_desk','Первая редакция',firstId)});
          if (q==='@second_desk') return route.fulfill({json:result('@second_desk','Вторая редакция',secondId)});
            return route.fulfill({json:{q:'@missing_desk',direct:true,groups:[],failed:[],found:0}});
        }
        if (pathname.startsWith('/api/miniapp/channel/')) {
          const id=pathname.split('/').pop();
          if (id==='identity_history') return route.fulfill({json:{items:[],total:0}});
          detailReads.push(id);
          if (id===firstId) await new Promise(r=>{release=r;});
          const title=id===secondId ? 'Вторая редакция <img>' : 'Задержанная первая редакция';
          return route.fulfill({json:{channel:{channel_id:Number(id),channel_id_text:id,title,
            type:'channel', username:id===secondId?'second_desk':'region_desk'},recent_ops:[],history:[]}});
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
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{window.testTelegramBack=fn;}}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://find.test/miniapp/');
    await page.evaluate(()=>{openFindAll('');});
    const screen=page.locator('#s-findall'), field=screen.getByRole('searchbox');
    await field.fill('https://t.me/Region_Desk/73?start=abcdef#private');
    const original=screen.getByRole('button',{name:/Первая редакция/});
    await original.waitFor();
    if (process.env.FIND_SCREENSHOT_DIR) {
      fs.mkdirSync(process.env.FIND_SCREENSHOT_DIR,{recursive:true});
      await page.screenshot({path:path.join(process.env.FIND_SCREENSHOT_DIR,`search-${width}.png`)});
    }
    await original.press('Enter');
    for(let i=0;!release&&i<100;i++) await page.waitForTimeout(25);
    assert.ok(release,'the exact channel detail should be requested');
    assert.equal(await page.locator('#s-chdetail.show').count(),1);
    await page.evaluate(()=>window.testTelegramBack());
    await field.fill('@second_desk');
    await screen.getByRole('button',{name:/Вторая редакция/}).click();
    const card=page.locator('#s-chdetail.show');
    await card.getByText('Вторая редакция <img>',{exact:true}).first().waitFor();
    assert.equal(await page.locator('#chd-name img').count(),0);
    const late=page.waitForResponse(r=>r.url().endsWith(firstId));
    release();
    await (await late).finished();
    await page.waitForTimeout(100);
    assert.equal(await card.getByText('Задержанная первая редакция').count(),0);
    assert.equal(await card.locator('#chd-name').innerText(),'Вторая редакция <img>');
    assert.deepEqual(detailReads,[firstId,secondId]);
    await page.evaluate(()=>window.testTelegramBack());
    await field.fill('@missing_desk');
    await screen.getByText('@missing_desk не найден у вас').waitFor();
    await field.fill('t.me/+InviteFixture');
    await screen.getByText('Вставьте публичную ссылку или @имя').waitFor();
    await field.fill('t.me/c/187654/91');
    await screen.getByText('Вставьте публичную ссылку или @имя').waitFor();
    assert.deepEqual(requests,['https://t.me/Region_Desk/73','@second_desk','@missing_desk']);
    assert.deepEqual(await page.evaluate(()=>JSON.parse(localStorage.getItem('infragram_find_history'))),
      ['@second_desk','@region_desk']);
    assert.deepEqual(mutations,[]);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,theme,exactIds:detailReads,staleDiscarded:true,mutations:0}));
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
