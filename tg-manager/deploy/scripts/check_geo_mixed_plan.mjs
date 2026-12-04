import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
process.chdir(fileURLToPath(new URL('../../',import.meta.url)));
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'geo-adopt-ui-'));
let browser;
try{
  execFileSync(process.env.PYTHON || 'python3',['-c',
   'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390,1280]){
    const page=await browser.newPage({viewport:{width,height:800},serviceWorkers:'block'});
    page.setDefaultTimeout(12000);
    let writes=[],errors=[], large=false;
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
        if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts:[{id:9,first_name:'Fixture owner',is_active:true}],page:{has_more:false}}});
        if(p==='/api/miniapp/global_presence' && req.method()==='POST')return route.fulfill({json:{plan_id:'9007199254741010',targets:4,reused_targets:1,new_targets:3}});
        if(p.endsWith('9007199254741010')) {
          const retained={city:'Old City',country:'UA',status:'done',source:'existing',planned_name:'Fixture channel',final_username:'fixture_owned'};
          return route.fulfill({json:{
            plan:{id:'9007199254741010',status:'pending',asset_type:'channel',geo_selection:{channel_source:'mixed',new_count:3}},
            targets:large ? Array.from({length:100},()=>retained) :
              [retained,{city:'New City',country:'CA',source:'new',status:'pending',planned_name:'Planned channel'}],
            targets_total:large?103:4,
          }});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      const candidate=fs.existsSync(file)?file:path.resolve('mini_app',name);
      if(!fs.existsSync(candidate))return route.fulfill({status:404});
      return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      const noop=()=>{};
      window.__lzNoIdle=true;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(message,callback)=>{window.lastConfirm=message;callback(window.allowConfirm!==false)},BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}}}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    });
    await page.goto('http://fixture.test/miniapp/');
    await page.evaluate(()=>openGpCreateModal('channel'));
    await page.getByRole('button',{name:'Свои + новые'}).click();
    await page.locator('#gpGeoPreset').selectOption('__custom');
    const custom=page.locator('#gpCustomCities');
    await custom.fill('Old City, Ukraine, UA\nNew City, Canada, CA');
    await page.getByRole('button',{name:'Подобрать каналы'}).click();
    await page.getByRole('combobox',{name:'Каналов на город'}).selectOption('2');
    await page.getByRole('checkbox',{name:'Fixture channel · @fixture_owned'}).check();
    await page.getByRole('button',{name:'Проверить раскладку'}).click();
    await page.getByText('Свои: 1 · новых: 3 · городов: 2').waitFor();
    assert.equal(await page.getByText('Будет создан новый канал',{exact:true}).count(),3);
    await page.getByRole('button',{name:'К настройкам новых'}).click();
    await page.getByRole('button',{name:'Новые ресурсы'}).click();
    await page.locator('#gpSeedCount').evaluate(e=>e.value='12');
    await page.locator('#gpEngageCount').evaluate(e=>e.value='27');
    await page.getByRole('button',{name:'Свои + новые'}).click();
    assert.equal(await page.locator('#gpSeedCount').isDisabled(),true);
    assert.equal(await page.locator('#gpEngageCount').isDisabled(),true);
    await page.getByRole('button',{name:'Новые ресурсы'}).click();
    assert.equal(await page.locator('#gpSeedCount').inputValue(),'12');
    assert.equal(await page.locator('#gpEngageCount').inputValue(),'27');
    await page.getByRole('button',{name:'Свои + новые'}).click();
    await page.locator('#gpNamePattern').fill('New {{CITY_NAME}}');
    await page.getByText('Fixture owner',{exact:true}).click();
    await custom.fill('Changed City, Ukraine, UA\nNew City, Canada, CA');
    await page.getByRole('button',{name:'Сохранить план',exact:true}).click();
    await page.getByText('Проверьте раскладку своих и новых каналов.').waitFor();
    assert.deepEqual(writes,[]);
    await custom.fill('Old City, Ukraine, UA\nNew City, Canada, CA');
    await page.evaluate(()=>{window.allowConfirm=false});
    await page.getByRole('button',{name:'Сохранить план',exact:true}).click();
    assert.deepEqual(writes,[]);
    await page.evaluate(()=>{window.allowConfirm=true});
    await page.getByRole('button',{name:'Сохранить план',exact:true}).click();
    await page.waitForFunction(()=>!document.getElementById('mo-gp-create').classList.contains('show'));
    const detail=page.locator('#gpdetail-body');
    await detail.getByText('Свой канал',{exact:false}).waitFor();
    await detail.getByText('Новый канал',{exact:false}).waitFor();
    assert.equal(await detail.getByText('без аватара',{exact:false}).count(),0);
    large=true;
    await page.evaluate(()=>openGpDetail('9007199254741010','Large mixed'));
    await detail.getByText('показаны 100 из 103',{exact:false}).waitFor();
    assert.equal(await detail.getByText('Новый канал',{exact:false}).count(),0);
    assert.equal(await detail.getByRole('button',{name:'Запустить только новые'}).isVisible(),true);
    assert.equal(writes.length,1);
    const [[endpoint,payload]]=writes;
    assert.equal(endpoint,'/api/miniapp/global_presence');
    assert.equal(payload.asset_type,'channel');
    assert.equal(payload.per_city,2);
    assert.equal(payload.seed_count,0);
    assert.equal(payload.engage_count,0);
    assert.deepEqual(payload.existing_assignments,[{city_index:0,slot:0,managed_id:'9007199254741007'}]);
    assert.equal(payload.name_pattern,'New {{CITY_NAME}}');
    assert.deepEqual(payload.account_ids,['9']);
    assert.match(await page.evaluate(()=>window.lastConfirm),/Свои каналы: 1.*Новые: 3/s);
    assert.deepEqual(errors,[]);
    console.log(width,'actual lazy mixed: 1 existing + 3 new, stage review, mode toggle retains picks, stale/cancel do not POST, one save, no launch');
    await page.close();
  }
}finally{if(browser)await browser.close();fs.rmSync(output,{recursive:true,force:true});}
