import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'geo-adopt-ui-'));
let browser;
try{
  execFileSync(process.env.PYTHON || 'python3',['-c',
   'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390,1280]){
    const page=await browser.newPage({viewport:{width,height:800},colorScheme:width===390?"light":"dark",serviceWorkers:'block'});
    page.setDefaultTimeout(12000);
    let writes=[],errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='fixture.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(req.method()==='POST'&&p.includes('global_presence'))writes.push([p,req.postDataJSON()]);
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
        if(p==='/api/miniapp/geo_presets')return route.fulfill({json:{presets:[]}});
        if(p.endsWith('existing_channels'))return route.fulfill({json:{channels:[{managed_id:'9007199254741007',title:'Fixture channel',username:'fixture_owned'}],page:{has_more:false}}});
        if(p.endsWith('from_existing'))return route.fulfill({json:{ok:true,plan_id:'9007199254741010',targets:1,reused:false}});
        if(p.endsWith('9007199254741010')) return route.fulfill({json:{plan:{status:'done',asset_type:'channel'},targets:[{city:'Old City',country:'UA',status:'done',planned_name:'Fixture channel',username:'fixture_owned'}],targets_total:1}});
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      const candidate=fs.existsSync(file)?file:path.resolve('mini_app',name);
      if(!fs.existsSync(candidate))return route.fulfill({status:404});
      return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
    });
    await page.addInitScript(scheme=>{
      if(window.top!==window.self)return;
      const noop=()=>{};
      window.__lzNoIdle=true;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:scheme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(_,callback)=>callback(true),BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}}}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },width===390?'light':'dark');
    await page.goto('http://fixture.test/miniapp/');
    await page.evaluate(()=>openGpCreateModal('channel'));
    await page.locator('#gpGeoPreset').selectOption('__custom');
    await page.locator('#gpCustomCities').fill('Old City, Ukraine, UA');
    await page.getByRole('button',{name:'Свои каналы',exact:true}).click();
    assert.equal(await page.locator('#gpAssetType').isVisible(),false);
    assert.equal(await page.locator('#gpAccountsList').isVisible(),false);
    await page.getByRole('button',{name:'К подбору каналов',exact:true}).click();
    await page.getByRole('button',{name:'Подобрать каналы',exact:true}).click();
    await page.getByRole('checkbox',{name:'Fixture channel · @fixture_owned'}).check();
    if (process.env.SCREENSHOT_DIR) await page.locator('.gep').screenshot({path:path.join(process.env.SCREENSHOT_DIR,`geo-${width}-choose.png`)});
    await page.getByRole('button',{name:'Проверить раскладку'}).click();
    await page.getByLabel('Пары городов и каналов').getByText('Old City').waitFor();
    assert.equal(await page.getByRole('textbox',{name:'Поиск каналов'}).isVisible(),false);
    if (process.env.SCREENSHOT_DIR) await page.locator('.gep').screenshot({path:path.join(process.env.SCREENSHOT_DIR,`geo-${width}-review.png`)});
    await page.getByRole('button',{name:'Сохранить гео-сеть'}).click();
    await page.waitForFunction(()=>!document.getElementById('mo-gp-create').classList.contains('show'));
    assert.deepEqual(writes,[['/api/miniapp/global_presence/from_existing',{
      custom_cities:'Old City, Ukraine, UA',assignments:[{city_index:0,managed_id:'9007199254741007'}],
      name_pattern:'Гео-сеть из своих каналов',
    }]]);
    assert.deepEqual(errors,[]);
    console.log(width,'actual lazy application: Geo modal → existing catalog → final plan (one POST, no launch)');
    await page.close();
  }
}finally{if(browser)await browser.close();fs.rmSync(output,{recursive:true,force:true});}
