// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-pool-'));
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

    let posts=[], mode='cancel', writes=0;
    const selection={count:2,unchanged:4,unavailable:1,label:'Тестовый пул'};
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='pool.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if(url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(url.pathname==='/api/miniapp/infra/pools') return route.fulfill({json:{pools:[{pool:'test',label:selection.label,total:4}]}});
        if(url.pathname==='/api/miniapp/accounts/mass') {
          const data=req.postDataJSON(); posts.push(data);
          if(data.pool_plan==='preview') return route.fulfill({json:{...selection,confirmation:'proof-id'}});
          assert.equal(data.confirmation,'proof-id');
          if(mode==='stale') return route.fulfill({status:409,json:{error:'Срез изменился'}});
          if(++writes===1) return route.abort(); // server applied, response lost
          return route.fulfill({json:{...selection,replayed:true}});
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

    await page.goto('http://pool.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const pick=async()=>{
      await page.evaluate(()=>{ACC_SEL_MODE=true; ACC_SEL.add(7); ACC_SEL.add(8);runAccPool();});
      await page.getByRole('button',{name:'Тестовый пул'}).click();
    };
    const wait=async fn=>{for(let i=0;i<140&&!fn();i++)await page.waitForTimeout(25);assert.ok(fn());};
    const confirm=async accept=>{
      let message;
      page.once('dialog',async d=>{message=d.message(); await (accept?d.accept():d.dismiss());});
      await pick();
      await wait(()=>message);
      assert.match(message,/изменить 2.*Без изменений: 4.*недоступно: 1/);
    };
    await confirm(false);
    assert.deepEqual(posts.map(p=>p.pool_plan),['preview']);
    mode='stale';
    await confirm(true);
    await page.getByText(/Срез изменился/).last().waitFor();
    assert.deepEqual(posts.map(p=>p.pool_plan),['preview','preview','apply']);
    assert.equal(await page.evaluate(()=>ACC_SEL.size),2);
    mode='recover';
    await confirm(true);
    await wait(()=>posts.length===6);
    assert.deepEqual(posts[4],posts[5]);
    await page.getByText(/Изменено: 2/).last().waitFor();
    assert.deepEqual(errors,[]);
    console.log(width,theme,{cancelWrites:0,staleWrites:1,recovered:true});
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
