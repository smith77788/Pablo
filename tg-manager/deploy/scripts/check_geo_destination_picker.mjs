// Chromium smoke test: production Mini App, synthetic API only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'geo-eco-picker-'));
const id='9007199254741099';
const name='Северная сеть 100%_';
const matched={id_text:id,name,region:'Полесье'};
execFileSync('python',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
const browser=await (await chromiumOf()).launch(LAUNCH);
try {
 for (const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
  const page=await browser.newPage({viewport:{width,height:850},serviceWorkers:'block'});
  page.setDefaultTimeout(10000);
  const queries=[], writes=[];
  let err, release, repaired=false;
  page.on('pageerror',e=>{if(!e.message.includes("Service worker is disabled because the context is sandboxed"))err=e;});
  await page.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),p=url.pathname;
    if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(url.hostname!=='fixture.test')return route.abort();
    if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
    if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts:[{id:9,first_name:'Владелец',is_active:true}],page:{has_more:false}}});
    if(p==='/api/miniapp/geo_presets')return route.fulfill({json:{presets:[]}});
    if(p==='/api/miniapp/ecosystems'){
      const q=url.searchParams.get('q') || '', offset=Number(url.searchParams.get('offset'));
      queries.push([url.searchParams.get('geo_choices'),q,offset]);
      if(q==='сбой' && queries.filter(t=>t[1]==='сбой').length===1)
        return route.fulfill({status:500,json:{error:'Временно недоступно'}});
      if(q==='медленно'){
        await new Promise(r=>{release=r;});
        return route.fulfill({json:{ecosystems:[{id_text:'88',name:'Устаревший ответ'}],page:{has_more:false}}});
      }
      const rows= q===''||q==='сбой' ? [{id_text:String(10+offset),name:'Недавняя сеть '+offset}]
        : [name,id].includes(q) ? [matched] : [];
      return route.fulfill({json:{ecosystems:rows,page:{has_more:false}}});
    }
    if(p.startsWith('/api/miniapp/global_presence')){
      if(req.method()==='POST'||req.method()==='PUT') {
        writes.push([p,req.postDataJSON()]);
        if(req.method()==='PUT') repaired=true;
        return route.fulfill({json:{plan_id:'45',ok:true}});
      }
      return route.fulfill({json:{plan:{status:'pending',asset_type:'channel',name_pattern:'Fixture'},
        ecosystem_unavailable:!repaired,ecosystem_name:repaired?name:null,ecosystem_id:repaired?id:null,
        targets:[{id:3,city:'Rivne',planned_name:'Fixture Rivne',status:'pending'}],targets_total:1}});
    }
    if(p.startsWith('/api/'))return route.fulfill({json:{ok:true}});
    const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
    const candidate=fs.existsSync(file)?file:path.resolve('mini_app',p.replace(/^\/miniapp\//,''));
    if(!fs.existsSync(candidate)||!fs.statSync(candidate).isFile())return route.fulfill({status:404});
    return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
  });
  await page.addInitScript(theme=>{
    if(window.top!==window.self)return;
    const noop=()=>{};
    window.__lzNoIdle=true;
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(message,callback)=>{window.confirmText=message;callback(true);},BackButton:{show:noop,hide:noop,onClick:f=>{window.backInTelegram=f;}},HapticFeedback:{impactOccurred:noop}}}});
    localStorage.setItem('infragram_session_token','stub');
  },theme);
  await page.goto('http://fixture.test/miniapp/');
  await page.evaluate(()=>openGpCreateModal('channel'));
  await page.locator('#gpGeoPreset').selectOption('__custom');
  await page.locator('#gpCustomCities').fill('Rivne, Ukraine, ua');
  await page.locator('#gpNamePattern').fill('Fixture {{CITY_NAME}}');
  await page.locator('#gpAccountsList').getByText('Владелец',{exact:true}).click();
  assert.equal(queries.length,0,'Opening a draft should not load the catalogue');
  const picker=page.getByRole('dialog',{name:'Выберите экосистему'});
  const field=picker.getByRole('searchbox',{name:'Поиск экосистем'});
  const choice=picker.getByRole('button',{name:new RegExp(id)});
  await page.locator('#gpEcoPick').click();
  await picker.getByText('Недавняя сеть 0').waitFor();
  await field.fill('сбой');
  await picker.getByRole('button',{name:'Повторить поиск'}).click();
  await picker.getByText('Недавняя сеть 0').waitFor();
  const pending=page.waitForRequest(req=>new URL(req.url()).searchParams.get('q')==='медленно');
  await field.fill('медленно');
  await pending;
  await field.fill(name);
  await choice.waitFor();
  release();
  await page.waitForLoadState('networkidle');
  assert.equal(await picker.getByText('Устаревший ответ').count(),0);
  assert.equal(await choice.evaluate(e=>e.offsetHeight>=44),true);
  assert.equal(await picker.evaluate(e=>e.scrollWidth<=e.clientWidth+1),true);
  await page.evaluate(()=>window.backInTelegram());
  assert.equal(await picker.count(),0);
  assert.equal(await page.locator('#gpEcosystem').inputValue(),'');
  await page.locator('#gpEcoPick').click();
  await field.fill(id);
  await choice.click();
  assert.equal(await page.locator('#gpEcosystem').inputValue(),id);
  await page.evaluate(()=>{closeModal('mo-gp-create');return openGpCreateModal('channel');});
  assert.equal(await page.locator('#gpEcosystem').inputValue(),id);
  await page.locator('#gpNewFlow [onclick="submitGpCreate()"]').click();
  await page.waitForFunction(()=>window.confirmText?.includes('#'+9007199254741099n));
  await page.getByRole('button',{name:'Сменить экосистему'}).click();
  await field.fill(name);
  await choice.click();
  await picker.waitFor({state:'detached'});
  await page.waitForFunction(()=>!document.querySelector('#gpdetail-body button[onclick="gpRepairDestination(this)"]'));
  assert.equal(writes.length,2);
  assert.equal(writes[0][1].ecosystem_id,id);
  assert.deepEqual(writes[1],['/api/miniapp/global_presence/45/ecosystem',{ecosystem_id:id}]);
  assert.equal(queries.every(q=>q[0]==='1'),true);
  assert.equal(err,undefined);
  console.log(width,theme,'created and repaired with exact ID; no launch, stale result fenced');
  await page.close();
 }
} finally {
 await browser.close();
 fs.rmSync(output,{recursive:true,force:true});
}
