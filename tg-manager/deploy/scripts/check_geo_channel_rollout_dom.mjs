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
    let writes=[],errors=[],seriesWrites=[],seriesState='',phase='spacing',opened=[];
    const opId='9007199254742347';
    let cancelState='running', cancelCalls=0, listReads=0;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='fixture.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(req.method()==='POST'&&p.includes('global_presence')&&!p.endsWith('/series'))writes.push([p,req.postDataJSON()]);
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
        if(p==='/api/miniapp/geo_presets'){
          const take=Number(url.searchParams.get('take'));
          const cities=Array.from({length:take||50},(_,i)=>({city_id:'gn:'+i,city:'Town '+i}));
          if(take)return route.fulfill({json:{cities,total:1000}});
          if(url.searchParams.get('cities'))return route.fulfill({json:{cities,filtered_total:1000,
            source_total:1000,max_selection:500,next_offset:50}});
          return route.fulfill({json:{presets:[{key:'country_ua',label:'Украина',count:1000}]}});
        }
        if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts:[{id:9,first_name:'Fixture owner',is_active:true}],page:{offset:0,limit:100,filtered_total:1,has_more:false}}});
        if(p==='/api/miniapp/global_presence' && req.method()==='POST')return route.fulfill({json:{plan_id:'9007199254741011',targets:1000}});
        if(p==='/api/miniapp/global_presence' && req.method()==='GET') {
          listReads++;
          return route.fulfill({json:{plans:[{id:94,asset_type:'channel',name_pattern:'Стенд отмены',
            status:cancelState,done_targets:1,total_targets:250}],total:1}});
        }
        if(p==='/api/miniapp/global_presence/94') return route.fulfill({json:{
          plan:{id:94,status:cancelState,asset_type:'channel',geo_selection:{}},
          targets:[],targets_total:250,creation_operation:{id:'190',status:cancelState}}});
        if(p==='/api/miniapp/operation/190/cancel'){
          assert.equal(req.method(),'POST'); cancelCalls++; cancelState='cancelled'; return route.fulfill({json:{ok:true}});
        }
        if(p==='/api/miniapp/operation/190') return route.fulfill({json:{
          operation_id:'190',label:'Создание на стенде',status:cancelState,total_items:250,done_items:1}});
        if(p==='/api/miniapp/operation/'+opId){
          opened.push(p);
          return route.fulfill({json:{operation_id:opId,label:'Партия из серии',status:'done',total_items:50,done_items:50}});
        }
        if(p.endsWith('/series')){
          if(req.method()==='POST'){
            const data=req.postDataJSON();
            seriesWrites.push(data);
            seriesState=data.action==='start'?'active':'stopped';
            return route.fulfill({json:{series:{waves:20,queued_waves:0,status:seriesState}}});
          }
          return route.fulfill({json:seriesState?
            {series:{waves:20,queued_waves:1,status:seriesState,operation_id:opId},
             progress:{phase:seriesState==='stopped'?'stopped':phase,target_total:1000,
                       confirmed:phase==='review'?47:50,current_wave:1,current_total:50,
                       current_confirmed:phase==='review'?47:50,not_before:'2026-12-05T12:45:00Z'}}:
            {review:{channels:1000,waves:20,revision:'a'.repeat(64),destination:'Собственный проект',minimum_gap_seconds:1140}}});
        }
        if(/^\/api\/miniapp\/global_presence\/90071992547410[0-9]{2}$/.test(p)) {
          const rollout=Array.from({length:20},(_,i)=>({id:'90071992547410'+(i+11),wave:i+1,targets:50,status:'pending'}));
          return route.fulfill({json:{plan:{id:p.split('/').at(-1),status:'pending',asset_type:'channel',geo_selection:{}},
            targets:[{city:'Town 1',source:'new',status:'pending',planned_name:'Planned channel'}],
            targets_total:50, rollout}});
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
    await page.locator('#gpGeoPreset').selectOption('country_ua');
    await page.getByRole('spinbutton',{name:'Сколько городов выбрать'}).fill('1000');
    await page.getByRole('button',{name:'Заменить выбор по фильтрам'}).click();
    await page.waitForFunction(()=>document.getElementById('gpCitiesCount').textContent==='1000');
    assert.equal(await page.locator('#gpGeoSelected button').count(),100);
    await page.locator('#gpNamePattern').fill('New {{CITY_NAME}}');
    await page.getByText('Fixture owner',{exact:true}).click();
    await page.evaluate(()=>{window.allowConfirm=false});
    await page.getByRole('button',{name:'🌍 Создать',exact:true}).click();
    assert.deepEqual(writes,[]);
    await page.evaluate(()=>{window.allowConfirm=true});
    await page.getByRole('button',{name:'🌍 Создать',exact:true}).click();
    const detail=page.locator('#gpdetail-body');
    await detail.getByText(/Задание: 1.000 каналов · 20 партий/).waitFor().catch(async e=>{ console.error({body:await detail.innerText(),error:await page.locator('#gpCreateErr').textContent(),writes:writes.length,errors}); throw e; });
    assert.equal(writes.length,1);
    assert.equal(writes[0][1].staged_channels,true);
    assert.equal(writes[0][1].preset_cities.length,1000);
    assert.match(await page.evaluate(()=>window.lastConfirm),/Целей: 1000.*Сохранение ничего не запускает/);
    await detail.getByRole('combobox',{name:'Партия задания'}).selectOption('9007199254741030');
    await page.locator('#gpdetail-name').getByText('Партия 20',{exact:false}).waitFor();
    await detail.getByRole('button',{name:'Запустить план'}).waitFor();
    await detail.getByRole('button',{name:'Управлять серией'}).click();
    await detail.getByText(/Серия приватных каналов: 1\s000/).waitFor();
    await detail.getByText(/Между партиями суммарно не менее 19 мин/).waitFor();
    await page.evaluate(()=>{window.allowConfirm=false});
    await detail.getByRole('button',{name:'Подтвердить всю серию'}).click();
    assert.deepEqual(seriesWrites,[]);
    await page.evaluate(()=>{window.allowConfirm=true});
    await detail.getByRole('button',{name:'Подтвердить всю серию'}).click();
    await detail.getByText('Серия подтверждена',{exact:false}).waitFor();
    assert.deepEqual(seriesWrites,[{action:'start',revision:'a'.repeat(64)}]);
    assert.match(await page.evaluate(()=>window.lastConfirm), /1\s000 приватных каналов.*20 партиях/s);
    await detail.getByText(/Подтверждено: 50 из 1\s000/).waitFor();
    await detail.getByText(/Штатная пауза. Следующая партия не раньше/).waitFor();
    phase='review';
    await detail.getByRole('button',{name:'Обновить статус серии'}).click();
    await detail.getByText(/Подтверждено: 47 из 1\s000/).waitFor();
    await detail.getByText(/Автоматического повтора не будет/).waitFor();
    await detail.getByRole('button',{name:'Открыть операцию'}).click();
    await page.locator('#opdetTitle').getByText('Партия из серии · #'+opId,{exact:true}).waitFor();
    assert.deepEqual(opened,['/api/miniapp/operation/'+opId]);
    await page.evaluate(()=>back());
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    const confirmStop=detail.getByRole('button',{name:'Не запускать следующие'});
    await confirmStop.click();
    await detail.getByText('Серия остановлена',{exact:false}).waitFor();
    assert.deepEqual(seriesWrites,[{action:'start',revision:'a'.repeat(64)},{action:'stop'}]);
    assert.equal(writes.length,1);
    await page.evaluate(()=>openGlobalPresence());
    const geoList=page.locator('#gpList');
    await geoList.getByText('Работает',{exact:false}).waitFor();
    await geoList.getByText('Стенд отмены',{exact:true}).click();
    await detail.getByRole('button',{name:/Открыть запуск.*Работает/}).click();
    await page.locator('#opdetTitle').getByText('Создание на стенде · #190',{exact:true}).waitFor();
    await page.evaluate(()=>cancelOp('190',false));
    await page.evaluate(()=>back());
    await detail.getByRole('button',{name:/Открыть запуск.*Отменено/}).waitFor();
    await page.evaluate(()=>back());
    await geoList.getByText('Отменено',{exact:false}).waitFor();
    assert.equal(await geoList.getByText('Работает',{exact:false}).count(),0);
    assert.equal(cancelCalls,1);
    assert.equal(listReads,2);

    assert.deepEqual(errors,[]);
    console.log(width,'preset → 1000 explicit selections → one save → choose wave 20, zero launches');
    await page.close();
  }
}finally{if(browser)await browser.close();fs.rmSync(output,{recursive:true,force:true});}
