// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-network-recovery-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [320,390,1280].flatMap(w => ['dark','light'].map(t=>[w,t]))) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    let queued=0, receipts=0;
    const exact='9007199254740993', token='synthetic-approval';
    const plan={ready:true,create:1,wire:0,steps:[{kind:'create',text:'Создать канал'}],
      requires_account:true,executor:{id:31,label:'Исполнитель'},approval:token};
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/deploy')&&req.method()==='POST'){queued++;return route.abort();}
        if(p.endsWith('/deploy_receipt')&&req.method()==='POST'){
          receipts++;
          assert.deepEqual(req.postDataJSON(),{account_id:31,approval:token});
          return route.fulfill({json:{operation_id:exact,in_flight:false}});
        }
        if(p==='/api/miniapp/operation/'+exact)return route.fulfill({json:{
          operation_id:exact,label:'Создание сетки',op_type:'deploy_network',status:'cancelled',total_items:1,done_items:0
        }});
        if(p.endsWith('/deploy_plan'))return route.fulfill({json:plan});
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p.endsWith('/networks/7'))return route.fulfill({json:{id:7,name:'Сетка',nodes:[],edges:[],topology_history:[]}});
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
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
        showConfirm:(msg,callback)=>{ window.fixtureConfirm={msg,callback}; },
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{ window.fixtureTelegramBack=fn; }}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);


    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(async()=>{openNetworkBuilder();await selectNetwork(7);await showNetDeployPlan();});
    const pane=page.locator('#netDeployPlan');
    const action=pane.getByRole('button',{name:'Развернуть связку'});
    await pane.getByText(/Создать:/).waitFor();
    await action.click();
    await page.waitForFunction(()=>!!window.fixtureConfirm);
    await page.evaluate(()=>window.fixtureConfirm.callback(true));
    await page.locator('#opdetTitle').getByText('Создание сетки · #' + exact).waitFor();
    await page.locator('#opdetBadge').getByText(/отменен[ао]/i).waitFor();
    assert.equal(queued,1);
    assert.equal(receipts,1);
    assert.equal(await page.locator('#netActiveLaunch').getAttribute('data-op'),'');
    assert.deepEqual(errors,[]);
    console.log(width,theme,'opened exact cancelled operation after one lost launch POST');
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
