// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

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

    let release, fail=false, same=0;
    const requests=[];
    const qProject='Север_100%', title='Север_100%';
    const result=(q,title,id)=>({q,found:1,groups:[{key:'projects',icon:'📁',label:'Проекты',
      items:[{fn:'openNetworkBuilder',title,arg:id}]}],failed:[]});
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url()), u=url, pathname=u.pathname;
      if (u.hostname!=='find.test') return route.abort();
      if (pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (pathname.startsWith('/api/')) {
        if(pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (req.method()!=='GET' && !pathname.includes('/networks')) return route.fulfill({json:{ok:true}});
        assert.equal(req.method(),'GET');
        if (pathname=== '/api/miniapp/search/everything') {
          const q=u.searchParams.get('q');
          if (q==='failed') {
            if (fail) {
              fail=false;
              return route.fulfill({json:{q,groups:[],failed:['Проекты'],found:0}});
            }
            return route.fulfill({json:{q,groups:[],failed:[],found:0}});
          }
          if (q==='repeat' && ++same===1) {
            await new Promise(r=>{release=r;});
            return route.fulfill({status:400,json:{error:'Просроченный сбой'}});
          }
          return route.fulfill({json:result(q,q==='repeat'?'Новый ответ':title,27)});
        }
        if (pathname==='/api/miniapp/networks/27') {
          requests.push(pathname);
          return route.fulfill({json:{id:27,nodes:[{id:1,type:'channel',label:'Узел выбранного проекта'}],
            edges:[],project_pilot:true,topology_history:[]}});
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
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://find.test/miniapp/');
    await page.evaluate(()=>{openFindAll('');});
    const screen=page.locator('#s-findall'), field=screen.locator('#faQuery');
    const choose=screen.getByRole('button',{name:new RegExp(title)});
    await field.fill(qProject);
    await choose.click();
    await page.locator('#s-network-builder.show').getByText('Узел выбранного проекта').waitFor();
    assert.deepEqual(requests,['/api/miniapp/networks/27']);
    await page.evaluate(()=>{openFindAll('');});
    fail=true;
    await field.fill('failed');
    await screen.getByText('Не удалось проверить: Проекты').waitFor();
    assert.equal(await screen.getByText('Совпадений нет').count(),0);
    await screen.getByRole('button',{name:/Повторить/}).click();
    await screen.getByText('Совпадений нет').waitFor();
    await field.fill('repeat');
    for(let i=0;!release&&i<100;i++) await page.waitForTimeout(25);
    assert.ok(release);
    await field.fill('other');
    await choose.waitFor();
    await field.fill('repeat');
    await screen.getByText('Новый ответ',{exact:true}).waitFor();
    const stale=page.waitForResponse(r=>r.url().includes('q=repeat')&&r.status()===400);
    release();
    await (await stale).finished();
    await page.waitForTimeout(100);
    await screen.getByText('Новый ответ',{exact:true}).waitFor();
    assert.equal(await screen.getByText('Просроченный сбой').count(),0);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,theme,opened:27,recovered:true,staleDiscarded:true}));
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
