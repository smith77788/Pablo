import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'geo-compact-ui-'));
let browser;
try{
  execFileSync(process.env.PYTHON || 'python3',['-c',
   'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390,1280]){
    const page=await browser.newPage({viewport:{width,height:800},isMobile:width<600,hasTouch:width<600,colorScheme:width===390?"light":"dark",serviceWorkers:'block'});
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
    await page.locator('#gpCustomCities').fill('Old City, Ukraine, UA\nSecond City, Ukraine, UA');

    await page.getByRole('button',{name:'К настройкам',exact:true}).click();
    const modal=page.locator('#mo-gp-create .modal');
    const type=modal.locator('#gpAssetType'), qty=modal.locator('#gpPerCity');
    await type.waitFor();
    const geometry=await modal.evaluate(panel=>{
      const r=e=>{const b=e.getBoundingClientRect();return {left:b.left,right:b.right,top:b.top,bottom:b.bottom};};
      return {bounds:r(panel),type:r(panel.querySelector('#gpAssetType')),qty:r(panel.querySelector('#gpPerCity')),
        scroll:panel.scrollWidth,width:panel.clientWidth};
    });
    assert.ok(geometry.type.left>=geometry.bounds.left&&geometry.qty.right<=geometry.bounds.right+1,
      width+'px form spills past the modal: '+JSON.stringify(geometry));
    assert.ok(geometry.type.right<geometry.qty.left&&Math.abs(geometry.type.bottom-geometry.qty.bottom)<2,
      'fields should remain side by side');
    assert.ok(geometry.scroll<=geometry.width+1,'no horizontal scroll in the modal');
    assert.equal(await modal.getByLabel('Тип актива *',{exact:true}).getAttribute('id'),'gpAssetType');
    assert.equal(await modal.getByLabel('Ресурсов на город',{exact:true}).getAttribute('id'),'gpPerCity');
    await type.selectOption('full_package');
    await qty.fill('3');
    assert.match(await modal.locator('#gpCreateSummary').innerText(),/Городов: 2.*на город: 3.*целей: 6/);
    await qty.fill('51');
    assert.match(await modal.locator('#gpCreateSummary').innerText(),/от 1 до 50/);
    await qty.fill('3');
    await modal.locator('#gpStepBack').click();
    await modal.getByRole('button',{name:'К настройкам',exact:true}).click();
    assert.equal(await type.inputValue(),'full_package');
    assert.equal(await qty.inputValue(),'3');
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(width,'actual lazy app: compact resource settings fit, are labeled and preserve a two-city draft');
    await page.close();
  }
}finally{if(browser)await browser.close();fs.rmSync(output,{recursive:true,force:true});}
