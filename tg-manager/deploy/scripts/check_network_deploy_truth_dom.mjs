// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-deploy-truth-'));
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

    const fixture = JSON.parse(execFileSync(process.env.PYTHON || 'python3',['-c',`
import json
from services.network_builder import plan_deployment
nodes=[{'id':1,'type':'channel','label':'Новости'},
       {'id':2,'type':'bot','label':'Помощник <тест>'}]
edges=[{'from_id':2,'to_id':1,'type':'admin'}]
print(json.dumps(plan_deployment(nodes,edges)))
`],{encoding:'utf8'}));
    let posts=0;
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/deploy')&&req.method()==='POST')posts++;
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p.endsWith('/deploy_plan'))return route.fulfill({json:fixture});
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
    const baseline=!!process.env.DEPLOY_TRUTH_BASELINE;
    assert.equal(await action.count(),baseline?1:0);
    if(!baseline){
      await pane.getByText('Что мешает запуску · 2').waitFor();
      assert.match(await pane.textContent(),/Помощник <тест>: привяжите существующего бота/);
      assert.equal(await pane.getByRole('listitem').count(),2);
      assert.equal(await pane.locator('img').count(),0);
    }
    const shots=process.env.DEPLOY_TRUTH_SHOTS;
    if(shots){await pane.scrollIntoViewIfNeeded();await page.screenshot({path:path.join(shots,(baseline?'base':'candidate')+'-'+width+'.png')});}
    assert.ok(await pane.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert.deepEqual(errors,[]);
    assert.equal(posts,0);
    console.log(width,theme,{launchButton:await action.count(),blockers:fixture.blockers?.length||0});
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
