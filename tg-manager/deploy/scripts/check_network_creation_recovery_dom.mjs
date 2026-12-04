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
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    const fixtures = JSON.parse(execFileSync(process.env.PYTHON || 'python3',['-c',`
import json
from services.network_builder import plan_deployment
a={'id':1,'type':'channel','label':'Проверяемый <канал>','status':'creation_unconfirmed'}
b={'id':2,'type':'channel','label':'Следующий канал'}
print(json.dumps([plan_deployment([a,b],[]),plan_deployment([{**a,'object_id':9007199254740993},b],[])]))
`],{encoding:'utf8'}));
    let deployed=0, writes=0, bound=false;
    const exact='9007199254740993';
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/deploy')&&req.method()==='POST')deployed++;
        if(p.endsWith('/reconcile_creation')){
          if(req.method()==='GET'){
            assert.equal(url.searchParams.get('node_id'),'1');
            return route.fulfill({json:{items:[{id:exact,title:'Канал <проверка>',username:'fixture'}],more:false}});
          }
          writes++;
          assert.deepEqual(req.postDataJSON(),{node_id:1,resource_id:exact});
          bound=true;
          return route.fulfill({json:{ok:true,resource_id:exact}});
        }
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p.endsWith('/deploy_plan'))return route.fulfill({json:fixtures[bound ? 1 : 0]});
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
    assert.equal(await action.count(),0);
    await pane.getByText('Проверяемый <канал>',{exact:false}).waitFor();
    assert.equal(await pane.locator('img').count(),0);
    const verify=pane.getByRole('button',{name:'Сверить узел'});
    async function choose(){
      await verify.click();
      await page.locator('#_apf').fill('@fixture');
      await page.locator('#_apo').click();
      await page.getByRole('button',{name:/Канал <проверка>/}).click();
      await page.waitForFunction(()=>!!window.fixtureConfirm);
      assert.match(await page.evaluate(()=>window.fixtureConfirm.msg),new RegExp(exact));
    }
    await choose();
    await page.evaluate(()=>{window.fixtureConfirm.callback(false);delete window.fixtureConfirm;});
    assert.equal(writes,0);
    await choose();
    await page.evaluate(()=>{window.fixtureConfirm.callback(true);delete window.fixtureConfirm;});
    await action.waitFor();
    assert.equal(await verify.count(),0);
    await pane.getByText(/Создать Следующий канал/).waitFor();
    const shots=process.env.DEPLOY_TRUTH_SHOTS;
    if(shots){await pane.scrollIntoViewIfNeeded();await page.screenshot({path:path.join(shots,'reconciled-'+width+'.png')});}
    assert.ok(await pane.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert.deepEqual(errors,[]);
    assert.equal(writes,1);
    assert.equal(deployed,0);
    console.log(width,theme,{writes,queuedAutomatically:deployed,remaining:1});
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
