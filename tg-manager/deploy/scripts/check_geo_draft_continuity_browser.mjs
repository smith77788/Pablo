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
  for (const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
    const page=await browser.newPage({viewport:{width,height:800},serviceWorkers:'block'});
    page.setDefaultTimeout(12000);
    let writes=[],errors=[], catalogue=0, releaseExisting;
    const existingReply=new Promise(resolve=>{releaseExisting=resolve;});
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
        if(p.endsWith('existing_channels')){
          catalogue++;
          const channels=Array.from({length:40},(_,i)=>({managed_id:String(9007199254741007n+BigInt(i)),title:'Канал '+(i+1),username:'fixture_'+(i+1)}));
          return route.fulfill({json:{channels,page:{has_more:false}}});
        }
        if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts:[{id:9,first_name:'Fixture owner',is_active:true}],page:{has_more:false}}});
        if(p.endsWith('/from_existing') && req.method()==='POST'){
          await existingReply;
          return route.fulfill({json:{ok:true,plan_id:'9007199254741010'}});
        }
        if(p==='/api/miniapp/global_presence' && req.method()==='POST')return route.fulfill({json:{plan_id:'9007199254741010',targets:4,reused_targets:1,new_targets:3}});
        if(p.endsWith('9007199254741010')) return route.fulfill({json:{plan:{status:'done',asset_type:'channel'},targets:[{city:'Old City',country:'UA',status:'done',planned_name:'Fixture channel',username:'fixture_owned'}],targets_total:1}});
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      const candidate=fs.existsSync(file)?file:path.resolve('mini_app',name);
      if(!fs.existsSync(candidate))return route.fulfill({status:404});
      return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
    });
    await page.addInitScript(theme=>{
      if(window.top!==window.self)return;
      const noop=()=>{};
      window.__lzNoIdle=true;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(message,callback)=>{window.lastConfirm=message;if(window.deferConfirm)window.completeConfirm=callback;else callback(window.allowConfirm!==false)},BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}}}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },theme);
    await page.goto('http://fixture.test/miniapp/');
    await page.evaluate(()=>openGpCreateModal('channel'));
    await page.getByRole('button',{name:'Свои + новые'}).click();
    await page.locator('#gpGeoPreset').selectOption('__custom');
    const custom=page.locator('#gpCustomCities');
    const cities=Array.from({length:250},(_,i)=>'City '+(i+1)+', Ukraine, UA').join('\n');
    await custom.fill(cities);
    await page.getByRole('button',{name:'Подобрать каналы'}).click();
    await page.getByRole('combobox',{name:'Каналов на город'}).selectOption('2');
    await page.getByRole('button',{name:'Взять с этой страницы'}).click();
    await page.getByRole('button',{name:'Проверить раскладку'}).click();
    await page.getByText('Свои: 40 · новых: 460 · городов: 250').waitFor();
    await page.getByRole('button',{name:'Следующие города'}).click();
    await page.getByRole('button',{name:'К настройкам новых'}).click();
    await page.locator('#gpNamePattern').fill('New {{CITY_NAME}}');
    await page.locator('#gpDescription').fill('Fixture description');
    await page.getByText('Fixture owner',{exact:true}).click();
    await page.evaluate(()=>{closeModal('mo-gp-create');return openGpCreateModal('channel')});
    await page.locator('#gpResumed').waitFor();
    await page.getByText('Свои: 40 · новых: 460 · городов: 250').waitFor();
    assert.equal(await custom.inputValue(),cities);
    assert.equal(await page.locator('#gpNamePattern').inputValue(),'New {{CITY_NAME}}');
    assert.equal(await page.locator('#gpDescription').inputValue(),'Fixture description');
    assert.equal(await page.locator('#gpAccountsList .gp-acc-cb').isChecked(),true);
    assert.equal(await page.getByText('33–64 из 500',{exact:true}).isVisible(),true);
    assert.deepEqual(writes,[]);
    assert.equal(catalogue,1);
    await page.evaluate(()=>{window.allowConfirm=false});
    await page.getByRole('button',{name:'Начать заново'}).click();
    assert.equal(await custom.inputValue(),cities);
    await page.evaluate(()=>{window.deferConfirm=true});
    await page.getByRole('button',{name:'Начать заново'}).click();
    await page.waitForFunction(()=>typeof window.completeConfirm==='function');
    await page.evaluate(()=>{closeModal('mo-gp-create');return openGpCreateModal('channel');});
    await page.evaluate(()=>{window.completeConfirm(true);window.completeConfirm=null;});
    assert.equal(await custom.inputValue(),cities);
    await page.getByRole('button',{name:'Сохранить план',exact:true}).click();
    await page.waitForFunction(()=>typeof window.completeConfirm==='function');
    await page.evaluate(()=>{closeModal('mo-gp-create'); return openGpCreateModal('channel');});
    await page.evaluate(()=>{window.completeConfirm(true);window.completeConfirm=null;});
    assert.deepEqual(writes,[]);
    await page.evaluate(()=>{window.deferConfirm=false;window.allowConfirm=true;});
    await page.getByRole('button',{name:'Сохранить план',exact:true}).click();
    await page.waitForFunction(()=>!document.getElementById('mo-gp-create').classList.contains('show'));
    assert.equal(writes.length,1);
    const [[endpoint,payload]]=writes;
    assert.equal(endpoint,'/api/miniapp/global_presence');
    assert.equal(payload.per_city,2);
    assert.equal(payload.existing_assignments.length,40);
    assert.deepEqual(payload.existing_assignments[0],{city_index:0,slot:0,managed_id:'9007199254741007'});
    assert.equal(payload.name_pattern,'New {{CITY_NAME}}');
    assert.deepEqual(payload.account_ids,['9']);
    await page.evaluate(()=>openGpCreateModal('bot'));
    await page.locator('#gpAssetType').waitFor();
    assert.equal(await page.locator('#gpAssetType').inputValue(),'bot');
    assert.equal(await custom.inputValue(),'');
    assert.equal(await page.locator('#gpDescription').inputValue(),'');
    await page.getByRole('button',{name:'Свои каналы',exact:true}).click();
    await page.locator('#gpGeoPreset').selectOption('__custom');
    await custom.fill('One City, Ukraine, UA');
    await page.getByRole('button',{name:'Подобрать каналы'}).click();
    await page.getByRole('checkbox',{name:'Канал 1 · @fixture_1',exact:true}).check();
    await page.getByRole('button',{name:'Проверить раскладку'}).click();
    await page.getByRole('textbox',{name:'Название плана'}).fill('Мои каналы');
    await page.evaluate(()=>{window.deferConfirm=true;});
    const saveOwned=page.getByRole('button',{name:'Сохранить гео-сеть'});
    await saveOwned.click();
    await page.waitForFunction(()=>typeof window.completeConfirm==='function');
    await page.evaluate(()=>{closeModal('mo-gp-create');return openGpCreateModal('bot');});
    await page.evaluate(()=>{window.completeConfirm(true);window.completeConfirm=null;window.deferConfirm=false;});
    assert.equal(writes.length,1);
    assert.equal(await page.getByRole('textbox',{name:'Название плана'}).inputValue(),'Мои каналы');
    await saveOwned.click();
    await new Promise((ok,bad)=>{
      const timer=setInterval(()=>{if(writes.length===2){clearInterval(timer);clearTimeout(timeout);ok();}},10);
      const timeout=setTimeout(()=>{clearInterval(timer);bad(new Error('save not issued'));},3000);
    });
    await page.evaluate(()=>{closeModal('mo-gp-create');goTab('more');});
    releaseExisting();
    await page.evaluate(()=>openGpCreateModal('bot'));
    await page.getByRole('button',{name:'Открыть сохранённый план'}).waitFor();
    await page.getByRole('button',{name:'Открыть сохранённый план'}).click();
    await page.locator('#s-gpdetail.show').waitFor();
    assert.equal(writes.length,2);
    assert.deepEqual(errors,[]);
    console.log(width,theme,{cities:250,own:40,new:460,mixedDraftReadsOnResume:1,saves:writes.length,lateReply:'manual reopen'});
    await page.close();
  }
}finally{if(browser)await browser.close();fs.rmSync(output,{recursive:true,force:true});}
