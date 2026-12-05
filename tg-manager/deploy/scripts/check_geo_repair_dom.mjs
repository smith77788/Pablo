import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fs.mkdtempSync(path.join(os.tmpdir(),'geo-repair-'));
let browser;
try{
  execFileSync(process.env.PYTHON||'python3',['-c',
   'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',root]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
    const page=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    page.setDefaultTimeout(8000);
    const errors=[], writes=[];
    const exact='9007199254741013', plan=93, nextPlan=94;
    let failed=true, destination=null, receipt=null, delayed, releaseLate;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url());
      if(u.hostname!=='fixture.test')return route.abort();
      const p=u.pathname;
      if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
        if(p==='/api/miniapp/ecosystems'){
          if(delayed)await new Promise(r=>{releaseLate=r;});
          if(failed)return route.fulfill({status:503,json:{error:'Список недоступен'}});
          const offset=Number(u.searchParams.get('offset'));
          const ecosystems=offset?[{id:Number(exact),id_text:exact,status:'active',name:'Новая сеть '+ 'длинноеполноеимя'.repeat(8)}]:
            [{id:9,status:'archived',name:'Архив'}, {id:11,status:'active',name:'Другая сеть'}];
          return route.fulfill({json:{ecosystems,page:{has_more:!offset}}});
        }
        if(p.endsWith('/'+plan+'/ecosystem')){
          writes.push(['repair',req.postDataJSON()]);
          destination=req.postDataJSON().ecosystem_id;
          return route.fulfill({json:{ok:true,plan_id:plan}});
        }
        if(p.endsWith('/'+plan+'/launch')){
          writes.push(['launch',req.postDataJSON()]);
          if(!destination)return route.fulfill({status:409,json:{error:'Назначение недоступно'}});
          receipt='9007199254741902';
          return route.fulfill({json:{operation_id:receipt}});
        }
        if(p.endsWith('/'+plan)||p.endsWith('/'+nextPlan)){
          return route.fulfill({json:{
            plan:{id:p.endsWith('/'+plan)?plan:nextPlan,status:'pending',asset_type:'channel',name_pattern:'Фикстура',geo_selection:{channel_source:'mixed',new_count:460}},
            ecosystem_unavailable:!destination,ecosystem_destination:destination,ecosystem_name:destination?'Новая сеть':null,
            creation_operation:receipt?{id:receipt,status:'pending'}:null,targets_total:500,
            targets:[{city:'Прага',status:'done',planned_name:'Свой канал',source:'existing'},
                     {city:'Брно',status:'pending',planned_name:'Новый канал'}],
          }});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const candidate=[path.resolve(root,name),path.resolve('mini_app',name)].find(f=>fs.existsSync(f));
      if(!candidate)return route.fulfill({status:404});
      return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
    });
    await page.addInitScript(theme=>{
      if(window.top!==window.self)return;
      const noop=()=>{};
      window.__lzNoIdle=true;
      const wa={initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8.0',
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        showConfirm:(_msg,cb)=>{cb(true);},BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },theme);
    const shots=process.env.GEO_REPAIR_SHOTS;
    const take=async(tag)=>{if(shots)await page.screenshot({path:path.join(shots,tag+'-'+width+'.png')});};
    await page.goto('http://fixture.test/miniapp/');
    await page.evaluate(()=>openGpDetail(93,'Гео-план'));
    await page.getByText('Цели (показаны 2 из 500)').waitFor();
    const start=page.getByRole('button',{name:/Запустить только новые/});
    const repair=page.getByRole('button',{name:'Сменить экосистему'});
    if(process.env.GEO_REPAIR_BASELINE){
      assert.equal(await start.count(),1);
      assert.equal(await repair.count(),0);
      await take('before');
      console.log(`BEFORE ${width} ${theme}: start on unavailable destination, no repair`);
      await page.close();continue;
    }
    assert.equal(await start.count(),0);
    assert.ok(await repair.evaluate(el=>el.offsetHeight>=44));
    await take('after');
    await repair.click();
    await page.waitForFunction(()=>document.querySelector('#gpdetail-body [role=alert]')?.textContent);
    failed=false;
    await repair.focus();await page.keyboard.press('Enter');
    const dialog=page.getByRole('dialog',{name:'Сохранить назначение'});
    await dialog.waitFor();
    assert.equal(await dialog.getByText('Архив').count(),0);
    await page.keyboard.press('Escape');
    await dialog.waitFor({state:'hidden'});
    assert.deepEqual(writes,[]);
    await repair.click();
    await dialog.getByRole('button',{name:'Следующая страница'}).click();
    const choose=dialog.getByRole('button',{name:/Новая сеть/});
    await choose.waitFor();
    assert.ok(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'long name must wrap');
    await page.waitForTimeout(280);
    await take('choice');
    await choose.focus();await page.keyboard.press('Enter');
    await page.locator('#gpdetail-body').getByText('Новая сеть',{exact:true}).waitFor();
    assert.deepEqual(writes,[['repair',{ecosystem_id:exact}]]);
    assert.equal(await page.getByText('Прага',{exact:false}).count()>0,true);
    assert.equal(await repair.count(),0);
    await start.click();
    await page.waitForFunction(()=>STACK.at(-1)==='s-opdetail');
    assert.deepEqual(writes.at(-1),['launch',{confirmed_destination:exact}]);

    destination=null;receipt=null;delayed=true;
    await page.evaluate(()=>openGpDetail(93,'Гео-план'));
    await repair.click();
    const until=Date.now()+4000;
    while(!releaseLate&&Date.now()<until)await new Promise(r=>setTimeout(r,20));
    assert.ok(releaseLate);
    await page.evaluate(()=>openGpDetail(94,'Другой план'));
    await page.getByText('Другой план',{exact:true}).waitFor();
    releaseLate();
    await page.waitForTimeout(120);
    assert.equal(await dialog.count(),0);
    assert.equal(writes.length,2);
    assert.deepEqual(errors,[]);
    console.log(`AFTER ${width} ${theme}: kept draft, exact destination, one separate launch, late catalogue fenced`);
    await page.close();
  }
}finally{
  if(browser)await browser.close();
  fs.rmSync(root,{recursive:true,force:true});
}
