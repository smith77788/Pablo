// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-exact-username-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  const undersized=[];
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => {
      if (!error.message.includes('Service worker is disabled because the context is sandboxed')) errors.push(error.message);
    });

    let preview, submissions=0;
    const farmWrites=[];
    const expected = ['Brand_01','Brand_02'];
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/factory/name_preview') && req.method()==='POST'){
          preview=req.postDataJSON();
          return route.fulfill({json:{items:expected.map(username=>({title:'Сеть',username:'@'+username}))}});
        }
        if(p.endsWith('/channels/bulk_create') && req.method()==='POST'){
          submissions++;
          return route.fulfill({json:{ok:true,count:2,operation_id:98}});
        }
        if(p.startsWith('/api/miniapp/farm/')&&req.method()!=='GET')farmWrites.push(p);
        if(p==='/api/miniapp/farm/meta')return route.fulfill({json:{accounts:[{id:7,username:'fixture'}]}});
        if(p==='/api/miniapp/farm/resources')return route.fulfill({json:{
          items:[{id:8,resource_id_text:'8',kind:'channel',status:'ready',title:'Ресурс для теста',posts_total:0,readiness:100}],
          total:1,limit:100,offset:0
        }});
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts:[{id:7,first_name:'Fixture',is_active:true,has_session:true}]}});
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
        showConfirm:(msg,callback)=>{ window.fixtureConfirm=callback; },
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{ window.fixtureTelegramBack=fn; }}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);


    await page.goto('https://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const measure = async id => {
      const input=page.locator(id.startsWith('.')||id.startsWith('[')?id:'#'+id),label=input.locator('..');
      await label.waitFor();
      const box=await label.boundingBox();
      const check=await input.boundingBox();
      console.log(JSON.stringify({width,id,target:box.height,checkbox:check.height}));
      if(box.height<40||check.width<18||check.height<18){ undersized.push({width,id,box,check});return; }
      const initial=await input.isChecked();
      await label.click({position:{x:box.width-8,y:box.height/2}});
      assert.equal(await input.isChecked(),!initial,'touching the row applies its setting');
      await input.focus();
      await input.press('Space');
      assert.equal(await input.isChecked(),initial,'keyboard toggles the same setting');
      assert.ok(await label.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    };
    await page.evaluate(()=>openChannelFactory(false));
    await measure('cfExactUname');
    await page.evaluate(async()=>{await openGlobalPresence(); await openGpCreateModal('channel');});
    await page.locator('#gpGeoPreset').selectOption('__custom');
    await page.locator('#gpCustomCities').fill('Тестовый город');
    await page.locator('#gpStepNext').click();
    await page.locator('#gpNewFlow').waitFor();
    await page.locator('#gpExactUname').locator('xpath=ancestor::details/summary').click();
    await measure('gpExactUname');
    await page.evaluate(()=>openResourceFarm('create'));
    for(const selector of ['farm-c-ava','farm-c-pub','farm-c-disc','.farm-c-acc'])await measure(selector);
    await page.evaluate(()=>farmTab('orders'));
    await measure('farm-o-fill');
    await page.evaluate(()=>farmTab('res'));
    await page.locator('#s-farm summary').filter({hasText:'Ресурс для теста'}).click();
    await measure('[name="farm-pick"]');
    assert.deepEqual(farmWrites,[]);
    assert.equal(submissions,0);
    assert.equal(preview,undefined);
    assert.deepEqual(errors,[]);
    await page.close();
  }
  assert.deepEqual(undersized,[],'factory checkbox row must be at least 40px and checkbox 18px');
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
