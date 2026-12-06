import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
process.chdir(fileURLToPath(new URL('../../',import.meta.url)));
const assets=fs.mkdtempSync(path.join(os.tmpdir(),'factory-confirm-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',assets]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390,1280]) {
    const page=await browser.newPage({viewport:{width,height:820},serviceWorkers:'block'});
    page.setDefaultTimeout(8000);
    const writes=[], errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{
      const req=route.request(), url=new URL(req.url()), p=url.pathname;
      if(url.hostname!=='factory.test')return route.abort();
      if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(req.method()==='POST'&&/global_presence|bulk_create|bot_factory\/create/.test(p)){
          writes.push([p,req.postDataJSON()]);
          return route.fulfill({json:{ok:true,op_id:17,plan_id:42,count:1}});
        }
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
        if(p==='/api/miniapp/geo_presets')return route.fulfill({json:{presets:[]}});
        if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts:[{id:9,first_name:'Account fixture',is_active:true}],page:{has_more:false}}});
        if(p.endsWith('/global_presence/42'))return route.fulfill({json:{plan:{id:42,status:'pending',asset_type:'channel'},targets:[{city:'Sample city',status:'pending',planned_name:'Example'}],targets_total:1}});
        return route.fulfill({json:{ok:true}});
      }
      const n=p.replace(/^\/miniapp\//,'')||'index.html', primary=path.resolve(assets,n), local=path.resolve('mini_app',n);
      const file=fs.existsSync(primary)?primary:local;
      return fs.existsSync(file)?route.fulfill({path:file,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(file)]}):route.fulfill({status:404});
    });
    await page.addInitScript(scheme=>{
      if(window.top!==window.self)return;
      const noop=()=>{};
      window.__lzNoIdle=true;
      window.confirmations=[];
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{
        initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:scheme,themeParams:{},platform:'android',version:'8',
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        showConfirm:(message,cb)=>window.confirmations.push({message,cb}),BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
      }}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },width===390?'light':'dark');
    const open=()=>page.goto('http://factory.test/miniapp/');
    await open();
    await page.evaluate(()=>openGpCreateModal('bot'));
    await page.locator('#gpGeoPreset').selectOption('__custom');
    await page.locator('#gpCustomCities').fill('Tallinn, Estonia, EE');
    await page.locator('#gpNamePattern').fill('Example');
    await page.getByText('Account fixture',{exact:true}).click();
    await page.evaluate(()=>{void submitGpCreate(); void submitGpCreate();});
    await page.waitForFunction(()=>window.confirmations.length===1);
    await page.locator('#gpBotSuffix').selectOption('_bot');
    await page.evaluate(()=>window.confirmations.shift().cb(true));
    await page.locator('#gpCreateErr').getByText(/изменились/i).waitFor();
    assert.equal(writes.length,0);
    await page.evaluate(()=>{void submitGpCreate();void submitGpCreate();});
    await page.waitForFunction(()=>window.confirmations.length===1);
    await page.evaluate(()=>window.confirmations.shift().cb(true));
    await page.locator('#gpdetail-body').getByText('Sample city',{exact:false}).waitFor();
    assert.equal(writes.length,1);
    assert.deepEqual(writes[0][0],'/api/miniapp/global_presence');
    assert.equal(writes[0][1].bot_username_suffix,'_bot');

    await open();
    await page.evaluate(()=>openChannelFactory(false));
    await page.locator('#cfTitle').fill('Fixture channel');
    await page.locator('#cfAccts .ca-acc-cb').first().check();
    await page.evaluate(()=>{void submitChannelFactory();void submitChannelFactory();});
    await page.waitForFunction(()=>window.confirmations.length===1);
    await page.locator('#cfExactUname').check();
    await page.evaluate(()=>window.confirmations.shift().cb(true));
    await page.locator('#cfErr').getByText(/изменились/i).waitFor();
    assert.equal(writes.length,1);
    await page.evaluate(()=>{void submitChannelFactory();void submitChannelFactory();});
    await page.waitForFunction(()=>window.confirmations.length===1);
    await page.evaluate(()=>window.confirmations.shift().cb(true));
    await page.waitForFunction(()=>document.getElementById('cfTitle').value==='');
    assert.equal(writes.length,2);
    assert.equal(writes[1][1].username_exact,true);
    assert.deepEqual(writes[1][1].account_ids,[9]);
    await open();
    await page.evaluate(async()=>{await openBotFactory();bfSetMode('new');});
    await page.locator('#bfName').fill('Fixture helper');
    await page.locator('#bfUsername').fill('fixture_helper');
    await page.locator('#bfAccts .ca-acc-cb').first().check();
    await page.evaluate(()=>{void submitBotFactory();void submitBotFactory();});
    await page.waitForFunction(()=>window.confirmations.length===1);
    await page.locator('#bfSuffix').selectOption('_bot');
    await page.evaluate(()=>window.confirmations.shift().cb(true));
    await page.locator('#bfErr').getByText(/изменились/i).waitFor();
    assert.equal(writes.length,2);
    await page.evaluate(()=>{void submitBotFactory();void submitBotFactory();});
    await page.waitForFunction(()=>window.confirmations.length===1);
    await page.evaluate(()=>window.confirmations.shift().cb(true));
    await page.waitForFunction(()=>document.querySelector('#toast').textContent.includes('В очереди'));
    assert.equal(writes.length,3);
    assert.equal(writes[2][0],'/api/miniapp/bot_factory/create_new');
    assert.equal(writes[2][1].bot_username_suffix,'_bot');
    assert.deepEqual(errors,[]);
    console.log(width,'Geo, channels/groups and bots: two taps, one prompt; changed settings block write; exact re-confirmation sends one POST');
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(assets,{recursive:true,force:true});
}
