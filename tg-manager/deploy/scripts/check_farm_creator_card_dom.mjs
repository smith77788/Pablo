// Offline Chromium checks of the production-lazy build using controlled synthetic catalogue responses.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'farm-creator-status-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.FARM_CARD_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,{hold=false,statuses=false,renew=false,paged=false,drift=false,holdExport=false,readPins=false,holdMore=false,holdFirst=false,catalogueDrift=null,jobReview=false,jobResult=null,jobReceipt=null,profileScope=false,jobState=false}={}) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const receipts=[], writes=[], gets=[], pending=new Map(),pins=new Set(),puts=[],resourceQueries=[];
  let denied=false,pages=0,authCalls=0;
  const pinReads=[];
  let first=0,summaries=0,profiles=0;
  const next=async key=>{
    for(let i=0;i<400&&!pending.has(key);i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(pending.has(key),'request not held: '+key);
    return pending.get(key);
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') { authCalls++; return r.fulfill({json:{token:'offline-owner'}}); }
    if(route.startsWith('/api/miniapp/farm/'))gets.push(route);
    if(['write','delete'].includes(profileScope) && /^\/api\/miniapp\/farm\/profiles(?:\/\d+)?$/.test(route) && req.method()!=='GET'){
      writes.push({method:req.method(),path:route,body:req.method()==='POST'?req.postDataJSON():null});
      if(req.method()==='DELETE'&&profileScope!=='delete') return r.fulfill({json:{ok:true}});
      return new Promise(resolve=>pending.set('write-'+writes.length,{reply:async(status,json)=>{
        await r.fulfill({status,json}); resolve();
      }}));
    }
    if(profileScope && route==='/api/miniapp/farm/profiles'){
      const items=[{id:91,name:'Профиль А'},{id:92,name:'Профиль Б'}];
      if(profileScope==='list'){
        return new Promise(resolve=>pending.set('profile-'+(++profiles),{reply:async(status,data)=>{
          await r.fulfill({status,json:data||{items}});resolve();
        }}));
      }
      return r.fulfill({json:{items}});
    }
    if(profileScope && /\/api\/miniapp\/farm\/profiles\/\d+$/.test(route)){
      assert.equal(req.method(),'GET');
      return new Promise(resolve=>pending.set('profile-'+(++profiles),{reply:async(status,data)=>{
        await r.fulfill({status,json:status===200?{profile:data}:{detail:'fixture old profile error'}});resolve();
      }}));
    }
    if(jobState&&req.method()==='GET'&&route==='/api/miniapp/farm/jobs')
      return r.fulfill({json:{items:[{id:48,kind:'channel',made:2,requested:6,daily_cap:10,concurrency:2,status:'active'}]}});
    if(jobState&&route==='/api/miniapp/farm/jobs/48/status'){
      writes.push(req.postDataJSON());
      if(!pending.has('job-state'))return new Promise(resolve=>pending.set('job-state',{reply:async(status,json)=>{
        await r.fulfill({status,json});resolve();
      }}));
      return r.fulfill({json:{ok:true}});
    }
    if(jobReview&&route==='/api/miniapp/farm/meta'){
      return r.fulfill({json:{accounts:[{id:27,username:'review_fixture'}]}});
    }
    if(jobReview&&route==='/api/miniapp/farm/profiles')
      return r.fulfill({json:{items:[{id:92,name:'Проверочный профиль'}]}});
    if(jobReview&&req.method()==='POST'&&route==='/api/miniapp/farm/jobs/preview'){
      const plan=req.postDataJSON(), useProfile=plan.profile_id===92;
      const publication=plan.kind==='bot'?null:{preset:'slow',ai_share:30,schedule_days:9,has_templates:true};
      const lines=[(plan.count===1?'Точное имя':'Пример названия')+' · '+plan.title_base+'. Точный @username не задаётся.'];
      if(plan.resource_description) lines.push('Описание: '+plan.resource_description);
      if(plan.resource_short_info) lines.push('Краткая информация: '+plan.resource_short_info);
      lines.push(plan.kind==='bot'?'Формат: usernamebot. Посты и ИИ-профиль для ботов не применяются.':
        'Посты: на 9 дн. вперёд · ИИ: 30%');
      return r.fulfill({json:{ok:true,review_lines:lines,plan:{...plan,profile_name:useProfile?'Проверочный профиль':null,publication,
        title_source:plan.count===1?'exact':'example',title_topic:plan.title_base,
        accounts:[{id:'27',name:'@review_fixture'}]},confirmation:'fixture-proof'}});
    }
    if(jobReceipt&&req.method()==='POST'&&route==='/api/miniapp/farm/jobs/receipt'){
      assert.equal(u.search,'');
      receipts.push(req.postDataJSON());
      return new Promise(resolve=>pending.set('job-receipt',{reply:async(status,json)=>{
        await r.fulfill({status,json});resolve();
      }}));
    }
    if(jobReview&&req.method()==='POST'&&route==='/api/miniapp/farm/jobs'){
      writes.push(req.postDataJSON());
      if(jobResult==='lost') return r.abort();
      if(jobResult==='expired') return r.fulfill({status:401,json:{detail:'fixture expired'}});
      if(jobResult==='changed') return r.fulfill({status:409,json:{detail:'Параметры изменились. Нужен новый предпросмотр.'}});
      return r.fulfill({json:jobResult||{ok:true,job:{id:27},op_id:76}});
    }

    if(hold && ['/api/miniapp/farm/summary','/api/miniapp/farm/jobs'].includes(route)){
      const key=route.split('/').at(-1);
      if(!pending.has(key))return new Promise(resolve=>pending.set(key,{reply:async status=>{
        await r.fulfill({status,json:{ok:status===200,items:[],totals:{},detail:'Ошибка теста'}});
        resolve();
      }}));
    }
    if(holdExport&&route==='/api/miniapp/farm/export')
      return new Promise(resolve=>pending.set('export',{reply:async(context)=>{
        pending.delete('export');
        const status=context==='error'?401:200;
        await r.fulfill({status,json:{csv:context==='malformed'?null:'SYNTHETIC EXPORT',detail:'fixture expired'}});
        resolve();
      }}));
    if(route==='/api/miniapp/farm/catalogue'){
      if(req.method()==='PUT'){
        if(renew&&!denied){denied=true;return r.fulfill({status:401,json:{detail:'reissue fixture'}});}
        const data=req.postDataJSON();puts.push(data);
        for(const id of data.ids)data.pinned?pins.add(id):pins.delete(id);
        return r.fulfill({json:{ok:true,changed:data.ids.length}});
      }
      if(readPins){
        pinReads.push(u.search);
        const key='pins-'+pinReads.length;
        return new Promise(resolve=>pending.set(key,{reply:async(status,items)=>{
          await r.fulfill({status,json:status===200?{ok:true,items}:{detail:'internal fixture secret'}});
          resolve();
        }}));
      }
      const items=[...pins].map(id=>({id,kind:'channel',title:'Новый канал из Фермы',username:'allowed_fixture'}));
      return r.fulfill({json:{ok:true,items}});
    }
    if(holdFirst&&route==='/api/miniapp/farm/summary'){
      const key='summary-'+(++summaries);
      return new Promise(resolve=>pending.set(key,{reply:async(status,count)=>{await r.fulfill({status,json:{totals:{warming:count}}});resolve();}}));
    }
    if(statuses && route==='/api/miniapp/farm/summary')
      return r.fulfill({json:{totals:{reserved:1,transferring:2,transferred:3,confirmed:4,failed:5}}});
    if(statuses && route==='/api/miniapp/farm/resources'){
      const items=Object.entries({reserved:1,transferring:2,transferred:3,confirmed:4,failed:5}).flatMap(([status,n],index)=>
        Array.from({length:n},(_,i)=>({id:1+index*10+i,kind:'channel',status,title:status+' '+i})));
      const filtered=items.filter(x=>!u.searchParams.get('status')||x.status===u.searchParams.get('status'));
      return r.fulfill({json:{items:filtered,total:filtered.length,limit:100,offset:0}});
    }
    if(route==='/api/miniapp/farm/resources'){
      assert.equal(req.method(),'GET');
      resourceQueries.push(Object.fromEntries(u.searchParams));
      const items=[
        {id:9007199254740992,resource_id_text:'9007199254740993',kind:'channel',status:'warming',title:'Новый канал',created_at:'2026-12-09',
         username:'allowed_fixture',creator_username:'fixture',creator_phone:'fixture-only',posts_total:0,readiness:0,
         last_error:'Ранее публикацию отложили. Точная причина не записана. Сейчас аккаунт отмечен активным в Infragram. Допуск к публикации не проверялся.'},
        {id:2,resource_id_text:'2',kind:'channel',status:'warming',title:'Другой канал',created_at:'2026-12-09',invite_link:'https://t.me/+privateFixture',
         posts_total:0,readiness:0,last_error:'Ранее публикацию отложили. Точная причина не записана. Сейчас для аккаунта действует пауза в Infragram.'},
      ];
      if(holdFirst && !Number(u.searchParams.get('offset'))){
        const key='first-'+(++first);
        return new Promise(resolve=>pending.set(key,{reply:async(status,title)=>{
          await r.fulfill({status,json:{items:[{...items[0],title,username:''}],total:1,limit:100,offset:0}});
          resolve();
        }}));
      }
      if(holdMore && Number(u.searchParams.get('offset'))){
        const key='more-'+(++pages), offset=Number(u.searchParams.get('offset'));
        return new Promise(resolve=>pending.set(key,{reply:async(status,title)=>{
          await r.fulfill({status,json:{items:[{...items[1],id:3,resource_id_text:'3',title}],total:3,limit:100,offset}});
          resolve();
        }}));
      }
      if(holdMore) return r.fulfill({json:{items,total:3,limit:100,offset:0}});
      if(drift){
        const offset=Number(u.searchParams.get('offset'));
        const variants=[[],[items[0]],[{...items[0],resource_id_text:'9007199254740992',title:'Соседний ID'}]];
        return r.fulfill({json:{items:offset?variants[pages++]:items,total:3,limit:100,offset}});
      }
      if(paged){
        const offset=Number(u.searchParams.get('offset'));
        if(offset && ++pages===1) return r.fulfill({status:400,json:{detail:'Страница недоступна'}});
        if(offset) return r.fulfill({json:{items:[{...items[1],id:3,resource_id_text:'3',title:'Канал со второй страницы'}],total:3,limit:100,offset}});
        return r.fulfill({json:{items,total:3,limit:100,offset:0}});
      }
      return r.fulfill({json:{items,total:items.length,limit:100,offset:0}});
    }
    if(route==='/api/miniapp/channels'&&catalogueDrift){
      if(req.method()!=='GET') writes.push(route);
      const row=id=>({channel_id:id,title:'Канал '+id,role:'creator'});
      if(!Number(u.searchParams.get('offset'))){
        catalogueDrift.first=(catalogueDrift.first||0)+1;
        if(catalogueDrift.first>1)return r.fulfill({json:{channels:[2,3,4].map(row),total:3}});
        return r.fulfill({json:{channels:[1,2].map(row),total:4}});
      }
      catalogueDrift.offsets.push(Number(u.searchParams.get('offset')));
      const ids=catalogueDrift.unique?[3,4]:catalogueDrift.inner?[3,3]:[2,3];
      return r.fulfill({json:{channels:ids.map(row),total:3}});
    }
    if(route.startsWith('/api/')) {
      if(req.method()!=='GET' && !['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route)) writes.push(route);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      showConfirm:(_message,cb)=>{window.fixtureFarmConfirm=cb;},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,receipts,writes,next,gets,puts,resourceQueries,pinReads,authCalls:()=>authCalls};
}


for(const width of [320,390]){
  test(width+'px: Farm card separates last deferred publication and current account status',async t=>{
    const {p,writes}=await fixture(t,width);
    await p.evaluate(()=>openResourceFarm('res'));
    const card=p.locator('#s-farm');
    await card.getByText(/Новый канал/).first().waitFor();
    await card.getByText(/аккаунт отмечен активным/).waitFor();
    await card.getByText(/действует пауза/).waitFor();
    assert.equal(await card.getByText(/Ранее публикацию отложили/).count(),2);
    assert.doesNotMatch(await card.innerText(),/Аккаунт-создатель недоступен/);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]) test(width+'px: saved Farm rows open without waiting for summary or switching tabs',async t=>{
  const {p,writes,next,gets}=await fixture(t,width,{hold:true});
  await p.evaluate(()=>{void openResourceFarm();});
  const summary=await next('summary');
  const screen=p.locator('#s-farm');
  const first=screen.getByText(/Новый канал/).first();
  await first.waitFor({timeout:1500});
  assert.ok(!gets.includes('/api/miniapp/farm/meta'));
  await summary.reply(400);
  await screen.getByText(/Сводка недоступна/).waitFor();
  await first.tap();
  const link=screen.getByRole('link',{name:'Открыть в Telegram',exact:true});
  assert.equal(await link.getAttribute('href'),'https://t.me/allowed_fixture');
  await screen.getByText('Другой канал',{exact:true}).tap();
  await screen.getByText('Публичный адрес не записан.',{exact:true}).waitFor();
  assert.equal(await screen.locator('a[href*="privateFixture"]').count(),0);
  await p.evaluate(()=>{void farmTab('create');});
  const create=await next('jobs');
  await p.evaluate(()=>{void farmTab('res');});
  await first.waitFor();
  await create.reply(200);
  await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert.equal(await first.isVisible(),true);
  assert.equal(await screen.getByText('Новое задание',{exact:true}).count(),0);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: add only selected Farm references to the channels catalogue',async t=>{
  const {p,writes,puts}=await fixture(t,width);
  await p.evaluate(()=>openResourceFarm('res'));
  const farm=p.locator('#s-farm');
  await farm.getByText(/Новый канал/).first().tap();
  const choice=farm.getByRole('checkbox',{name:'Выбрать для каталога',exact:true});
  await choice.check();
  const add=farm.getByRole('button',{name:/Сохранить в «Каналы и чаты»/});
  await add.tap();
  await p.waitForFunction(()=>typeof window.fixtureFarmConfirm==='function');
  await p.evaluate(()=>{const cb=window.fixtureFarmConfirm; delete window.fixtureFarmConfirm; cb(false);});
  assert.deepEqual(puts,[]);
  await add.tap();
  await p.waitForFunction(()=>typeof window.fixtureFarmConfirm==='function');
  await p.evaluate(()=>{const cb=window.fixtureFarmConfirm; delete window.fixtureFarmConfirm; cb(true);});
  for(let i=0;i<100&&!puts.length;i++)await new Promise(r=>setTimeout(r,10));
  assert.deepEqual(puts,[{ids:['9007199254740993'],pinned:true}]);
  await p.evaluate(()=>openChannels());
  const pin=p.locator('#chFarmPins');
  await pin.getByText(/Новый канал из Фермы/).first().waitFor();
  assert.match(await pin.textContent(),/не участвуют в массовых действиях|без массовых действий|Только ссылки/);
  assert.deepEqual(await pin.getByRole('button').allTextContents(),['Убрать']);
  assert.equal(await pin.getByRole('checkbox').count(),0);
  assert.equal(await p.locator('#chList').getByText(/Новый канал из Фермы/).count(),0);
  await pin.getByRole('button',{name:'Убрать',exact:true}).tap();
  await p.waitForFunction(()=>typeof window.fixtureFarmConfirm==='function');
  await p.evaluate(()=>{const cb=window.fixtureFarmConfirm; delete window.fixtureFarmConfirm; cb(true);});
  await pin.waitFor({state:'hidden'});
  assert.deepEqual(puts,[{ids:['9007199254740993'],pinned:true},{ids:['9007199254740993'],pinned:false}]);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: retire painted Farm bookmarks after a proof change',async t=>{
  const {p,writes,puts}=await fixture(t,width,{renew:true});
  await p.evaluate(()=>openResourceFarm('res'));
  const farm=p.locator('#s-farm');
  await farm.getByText(/Новый канал/).first().tap();
  await farm.getByRole('checkbox',{name:'Выбрать для каталога'}).check();
  await farm.getByRole('button',{name:/Сохранить в «Каналы и чаты»/}).tap();
  await p.waitForFunction(()=>typeof window.fixtureFarmConfirm==='function');
  await p.evaluate(()=>{const cb=window.fixtureFarmConfirm; delete window.fixtureFarmConfirm; cb(true);});
  for(let i=0;i<100&&!puts.length;i++)await new Promise(r=>setTimeout(r,10));
  assert.deepEqual(puts,[{ids:['9007199254740993'],pinned:true}]);
  await p.evaluate(()=>openChannels());
  const block=p.locator('#chFarmPins'), title=block.getByText('Новый канал из Фермы',{exact:false}).first();
  await title.waitFor();
  const detached=await block.getByRole('button',{name:'Убрать',exact:true}).elementHandle();
  await p.evaluate(()=>{Telegram.WebApp.initData='other-fixture-proof'; window.dispatchEvent(new Event('focus'));});
  // The bearer in this fixture did not change. Only a new proof was seen.
  await title.waitFor({state:'detached',timeout:1500});
  assert.equal(await block.getByRole('link').count(),0);
  await detached.evaluate(e=>e.click());
  assert.deepEqual(puts,[{ids:['9007199254740993'],pinned:true}]);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: Farm state counts match the rows opened from summary',async t=>{
  const {p,writes}=await fixture(t,width,{statuses:true});
  await p.evaluate(()=>openResourceFarm('res'));
  const screen=p.locator('#s-farm'), summary=screen.locator('#farm-summary');
  for(const [status,label,n] of [['reserved','В заказах',1],['transferring','Передаётся',2],
                                 ['transferred','Передано',3],['confirmed','Подтверждено',4],['failed','Ошибка',5]]){
    const tile=summary.locator('[onclick*="farmSetStatus"]').filter({hasText:label});
    await tile.waitFor();
    const text=await tile.locator('.ui-stat-lbl').evaluate(el=>
      Array.from(el.childNodes).filter(n=>n.nodeType===Node.TEXT_NODE).map(n=>n.textContent).join('').trim());
    assert.equal(text,label);
    assert.equal((await tile.locator('.ui-stat-val').innerText()).trim(),String(n));
    await tile.tap();
    await screen.getByText(status+' 0',{exact:true}).waitFor();
    assert.equal(await screen.locator('details').count(),n);
    assert.equal(await screen.locator('#farm-f-status').inputValue(),status);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  }
  assert.deepEqual(writes,[]);
});


for (const width of [320,390]) test(width+'px: Farm next page preserves opened cards and selection',async t=>{
  const {p,writes,puts,gets}=await fixture(t,width,{paged:true});
  await p.evaluate(()=>openResourceFarm('res'));
  const screen=p.locator('#s-farm'), first=screen.locator('details').first();
  await first.locator('summary').tap();
  await first.getByRole('checkbox').check();
  await first.evaluate(el=>{window.originalFarmCard=el;});
  const more=screen.getByRole('button',{name:'Загрузить ещё'});
  await more.focus();
  await more.press('Enter');
  await p.waitForFunction(()=>document.body.innerText.includes('Страница недоступна'));
  assert.equal(await more.evaluate(el=>document.activeElement===el),true);
  assert.equal(await first.getByRole('checkbox').isChecked(),true);
  await more.press('Enter');
  const added=screen.locator('summary').filter({hasText:'Канал со второй страницы'});
  await added.waitFor();
  assert.equal(await first.evaluate(el=>el===window.originalFarmCard && el.open),true);
  assert.equal(await first.getByRole('checkbox').isChecked(),true);
  assert.equal(await added.evaluate(el=>el===document.activeElement),true);
  assert.equal(await more.count(),0);
  assert.equal(gets.filter(x=>x==='/api/miniapp/farm/resources').length,3);
  assert.deepEqual(writes,[]);
  assert.deepEqual(puts,[]);
});


for (const width of [320,390]) test(width+'px: Farm retains opened rows when its next page drifts',async t=>{
  const {p,writes,puts,gets}=await fixture(t,width,{drift:true});
  await p.evaluate(()=>openResourceFarm('res'));
  const screen=p.locator('#s-farm'), first=screen.locator('details').first();
  await first.locator('summary').tap();
  await first.getByRole('checkbox').check();
  await first.evaluate(el=>{window.driftOriginal=el;});
  const more=screen.getByRole('button',{name:'Загрузить ещё'});
  await more.focus();
  for(let turn=0;turn<2;turn++){
    await more.press('Enter');
    await p.waitForFunction(()=>document.body.innerText.includes('Обновите Ферму.'));
    assert.equal(await screen.locator('details').count(),2);
    assert.equal(await more.evaluate(el=>el===document.activeElement),true);
    await p.evaluate(()=>{document.getElementById('toast').textContent='';});
  }
  await more.press('Enter');
  const added=screen.locator('summary').filter({hasText:'Соседний ID'});
  await added.waitFor();
  assert.equal(await first.evaluate(el=>el===window.driftOriginal && el.open),true);
  assert.equal(await first.getByRole('checkbox').isChecked(),true);
  assert.equal(await added.evaluate(el=>el===document.activeElement),true);
  assert.equal(await more.count(),0);
  assert.equal(gets.filter(x=>x==='/api/miniapp/farm/resources').length,4);
  assert.deepEqual(writes,[]);
  assert.deepEqual(puts,[]);
});


for (const width of [320,390]) test(width+'px: Farm filters keep their signed READ parameters across pages',async t=>{
  const {p,writes,puts,resourceQueries}=await fixture(t,width,{drift:true});
  await p.evaluate(()=>openResourceFarm('res'));
  const screen=p.locator('#s-farm');
  await screen.locator('#farm-f-q').waitFor();
  assert.deepEqual(resourceQueries[0],{sort:'created_desc',limit:'100',offset:'0'});
  await screen.locator('#farm-f-q').evaluate(input=>{
    const controls={kind:'channel',status:'warming',sort:'created_asc',age:'12'};
    for(const [key,value] of Object.entries(controls)) document.getElementById('farm-f-'+key).value=value;
    input.value='  Тест & @abc  ';
    input.dispatchEvent(new Event('change',{bubbles:true}));
  });
  const more=screen.getByRole('button',{name:'Загрузить ещё'});
  await more.focus();
  const wanted={kind:'channel',status:'warming',sort:'created_asc',min_age:'12',q:'Тест & @abc',limit:'100'};
  assert.deepEqual(resourceQueries[1],{...wanted,offset:'0'});
  await more.press('Enter');
  await p.waitForFunction(()=>document.body.innerText.includes('Обновите Ферму.'));
  assert.deepEqual(resourceQueries[2],{...wanted,offset:'2'});
  assert.deepEqual(writes,[]);
  assert.deepEqual(puts,[]);
});

for(const width of [320,390])for(const mode of ['same','proof','navigation','return','filter','late-401','same-401','malformed'])test(
  width+'px: Farm export respects current view and session ('+mode+')',async t=>{
    const {p,next,gets,writes,puts,resourceQueries,authCalls}=await fixture(t,width,{holdExport:true});
    await p.evaluate(()=>openResourceFarm('res'));
    const button=p.getByRole('button',{name:/Выгрузить CSV/});
    await button.waitFor();
    await p.evaluate(()=>{
      const real=farmExport;
      farmExport=(...args)=>(window.exportPromise=real(...args));
      const create=URL.createObjectURL.bind(URL);
      window.fixtureExportBlobs=[];
      URL.createObjectURL=blob=>{window.fixtureExportBlobs.push(blob);return create(blob);};
    });
    await button.tap();
    const response=await next('export');
    if(mode==='proof'||mode==='late-401')
      await p.evaluate(()=>{Telegram.WebApp.initData='different-fixture-proof';});
    if(mode==='navigation'||mode==='return')await p.evaluate(()=>openChannels());
    if(mode==='return'){
      await p.evaluate(()=>back());
      await button.waitFor();
    }
    if(mode==='filter'){
      await p.locator('#farm-f-q').evaluate(el=>{el.value='новый';el.dispatchEvent(new Event('change'));});
      await button.waitFor();
      assert.equal(resourceQueries.at(-1).q,'новый');
    }
    const refreshing=mode.endsWith('401');
    const initialAuth=authCalls();
    await response.reply(refreshing?'error':mode==='malformed'?'malformed':'ok');
    // Detect attempts to refresh/reissue under the new proof without leaving
    // the recorded first request indefinitely blocked.
    if(refreshing){
      let settled=false;
      const done=p.evaluate(()=>window.exportPromise).finally(()=>{settled=true;});
      while(!settled&&gets.filter(route=>route==='/api/miniapp/farm/export').length===1)
        await new Promise(resolve=>setTimeout(resolve,20));
      if(!settled){const again=await next('export');await again.reply('ok');}
      await done;
    }else await p.evaluate(()=>window.exportPromise);
    const allow=['same','same-401'].includes(mode);
    const blobs=await p.evaluate(()=>Promise.all(window.fixtureExportBlobs.map(b=>b.text())));
    assert.deepEqual(blobs,allow?['SYNTHETIC EXPORT']:[]);
    assert.equal(gets.filter(route=>route==='/api/miniapp/farm/export').length,mode==='same-401'?2:1);
    assert.equal(authCalls(),initialAuth+(mode==='same-401'?1:0));
    assert.deepEqual(writes,[]);
    assert.deepEqual(puts,[]);
  });

for(const width of [320,390]) test(width+'px: Farm references distinguish failed reads and retry the same search',async t=>{
  const {p,writes,next,puts,pinReads}=await fixture(t,width,{readPins:true});
  await p.evaluate(async()=>{await openResourceFarm('res');await openChannels();});
  await (await next('pins-1')).reply(200,[]);
  const block=p.locator('#chFarmPins');
  await block.waitFor({state:'hidden'});
  await p.locator('#chSearch').fill('example');
  for(const i of [2,3,4]) await (await next('pins-'+i)).reply(503);
  const retry=block.getByRole('button',{name:/Повторить/});
  await retry.waitFor({timeout:1800});
  assert.doesNotMatch(await block.innerText(),/fixture secret/);
  await retry.focus();
  await retry.press('Enter');
  const request=await next('pins-5');
  assert.equal(pinReads[1],pinReads[4]);
  assert.equal(await retry.getAttribute('aria-disabled'),'true');
  await request.reply(200,[{id:'22',title:'Saved example',username:'fixture_owner'}]);
  await block.getByText('Saved example',{exact:false}).first().waitFor();
  assert.equal(await retry.count(),0);
  assert.equal(await block.getByRole('link').count(),1);
  assert.equal(await block.getByRole('link').evaluate(el=>el===document.activeElement),true);
  assert.deepEqual(puts,[]);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: hidden Farm errors stay hidden only for stale or truly empty reads',async t=>{
  const {p,writes,next,pinReads}=await fixture(t,width,{readPins:true});
  await p.evaluate(async()=>{await openResourceFarm('res');await openChannels();});
  const block=p.locator('#chFarmPins'), search=p.locator('#chSearch');
  const late=await next('pins-1');
  await search.fill('other');
  const current=await next('pins-2');
  await late.reply(400);
  await current.reply(200,[]);
  await block.waitFor({state:'hidden'});
  await search.fill('badpayload');
  await (await next('pins-3')).reply(200,[{id:12,title:'do not paint'}]);
  const retry=block.getByRole('button',{name:'Повторить'});
  await retry.waitFor({timeout:1800});
  assert.doesNotMatch(await block.innerText(),/do not paint/);
  const old=await retry.elementHandle();
  await p.evaluate(()=>{Telegram.WebApp.initData='next-proof';window.dispatchEvent(new Event('focus'));});
  await block.waitFor({state:'hidden'});
  await old.evaluate(el=>el.click());
  assert.equal(pinReads.length,3);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: fresh Farm references wait for proof-backed session renewal',async t=>{
  const {p,writes,gets,next,pinReads,authCalls}=await fixture(t,width,{readPins:true});
  await p.evaluate(async()=>{await openResourceFarm('res');await openChannels();});
  await (await next('pins-1')).reply(200,[{id:'91',title:'Previous-owner fixture',username:'fixture_owner'}]);
  const box=p.locator('#chFarmPins');
  await box.getByText('Previous-owner fixture',{exact:false}).first().waitFor();
  await p.evaluate(async()=>{
    Telegram.WebApp.initData='replacement-proof';
    window.dispatchEvent(new Event('focus'));
    await reloadChannels();
    await openResourceFarm('res');
  });
  assert.equal(pinReads.length,1,'do not send a fresh Farm reference read using the previous bearer');
  assert.equal(gets.filter(x=>x==='/api/miniapp/farm/resources').length,1);
  const before=authCalls();
  await p.evaluate(async()=>{await _reAuth();await openChannels();});
  assert.equal(authCalls(),before+1);
  await (await next('pins-2')).reply(200,[{id:'92',title:'New proof fixture',username:'fixture_new'}]);
  await box.getByText('New proof fixture',{exact:false}).first().waitFor();
  assert.equal(await box.getByText('Previous-owner fixture',{exact:false}).count(),0);
  assert.deepEqual(writes,[]);
});


for(const width of [320,390])for(const stale of [200,401])test(
  width+'px: Farm can replace an abandoned next page after Back (late '+stale+')',async t=>{
    const {p,next,writes,authCalls,resourceQueries}=await fixture(t,width,{holdMore:true});
    await p.evaluate(()=>openResourceFarm('res'));
    const button=p.locator('#farm-body>.ui-more button');
    await button.click();
    const original=await next('more-1');
    await p.evaluate(()=>openChannels());
    await p.evaluate(()=>back());
    await button.click();
    const successor=await next('more-2');
    const authBefore=authCalls();
    await original.reply(stale,'Устаревшая страница');
    await p.waitForTimeout(80);
    assert.equal(await p.getByText('Устаревшая страница',{exact:true}).count(),0);
    assert.equal(authCalls(),authBefore);
    await button.click();
    await p.waitForTimeout(80);
    assert.equal(resourceQueries.filter(query=>query.offset==='2').length,2,'stale completion must not release successor');
    await successor.reply(200,'Актуальная вторая страница');
    await p.getByText('Актуальная вторая страница',{exact:true}).waitFor();
    assert.equal(await button.count(),0);
    assert.match(await p.locator('#farm-body>.ui-more').innerText(),/Показано всё: 3/);
    assert.deepEqual(writes,[]);
  });

for(const width of [320,390])for(const stale of [200,401])test(
  width+'px: Farm Back replaces its uncompleted initial list ('+stale+')',async t=>{
    const {p,next,writes,authCalls,resourceQueries}=await fixture(t,width,{holdFirst:true});
    await p.evaluate(()=>{void openResourceFarm('res');});
    const [first,summary]=await Promise.all([next('first-1'),next('summary-1')]);
    await p.evaluate(()=>openChannels());
    await p.evaluate(()=>back());
    const [fresh,sums]=await Promise.all([next('first-2'),next('summary-2')]);
    const authBefore=authCalls();
    await first.reply(stale,'Просроченный список');
    await summary.reply(stale,99);
    await fresh.reply(200,'Видимый новый ресурс');
    await sums.reply(200,7);
    const farm=p.locator('#s-farm');
    await farm.getByText('Видимый новый ресурс',{exact:true}).waitFor();
    await farm.locator('#farm-summary').getByText('7',{exact:true}).waitFor();
    assert.equal(await farm.getByText('Просроченный список',{exact:true}).count(),0);
    assert.equal(await farm.locator('#farm-summary').getByText('99',{exact:true}).count(),0);
    assert.equal(authCalls(),authBefore);
    assert.equal(resourceQueries.length,2);
    assert.deepEqual(writes,[]);
  });

for(const width of [320,390])test(width+'px: Farm Back repairs only the uncompleted summary',async t=>{
  const {p,next,writes,resourceQueries}=await fixture(t,width,{holdFirst:true});
  await p.evaluate(()=>{void openResourceFarm('res');});
  const [first,summary]=await Promise.all([next('first-1'),next('summary-1')]);
  await first.reply(200,'Оставить открытую карточку');
  const farm=p.locator('#s-farm');
  await farm.getByText('Оставить открытую карточку',{exact:true}).tap();
  const row=farm.locator('details').filter({hasText:'Оставить открытую карточку'}).first();
  assert.equal(await row.evaluate(e=>e.open),true);
  await p.evaluate(()=>openChannels());
  await p.evaluate(()=>back());
  const sums=await next('summary-2');
  await summary.reply(200,99);
  await sums.reply(200,7);
  await farm.locator('#farm-summary').getByText('7',{exact:true}).waitFor();
  assert.equal(await row.evaluate(e=>e.open),true);
  assert.equal(resourceQueries.length,1);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390])test(width+'px: Farm Back hides previously painted rows when proof changed',async t=>{
  const {p,next,writes,resourceQueries,authCalls}=await fixture(t,width,{holdFirst:true});
  await p.evaluate(()=>{void openResourceFarm('res');});
  const [first,summary]=await Promise.all([next('first-1'),next('summary-1')]);
  await first.reply(200,'Строго прежняя сессия');
  const farm=p.locator('#s-farm');
  await farm.getByText('Строго прежняя сессия',{exact:true}).waitFor();
  await p.evaluate(()=>openChannels());
  const authBefore=authCalls();
  await p.evaluate(()=>{tg.initData='replaced-proof';back();});
  await summary.reply(401);
  await farm.getByText('Заново откройте Mini App.',{exact:true}).waitFor({timeout:1800});
  assert.equal(await farm.getByText('Строго прежняя сессия',{exact:true}).count(),0);
  assert.equal(resourceQueries.length,1);
  assert.equal(authCalls(),authBefore);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390])test(width+'px: settled Farm screen does not fetch again after Back',async t=>{
  const {p,next,writes,resourceQueries,gets}=await fixture(t,width,{holdFirst:true});
  await p.evaluate(()=>{void openResourceFarm('res');});
  const [first,summary]=await Promise.all([next('first-1'),next('summary-1')]);
  await first.reply(200,'Открытая карточка остаётся');
  await summary.reply(200,7);
  const farm=p.locator('#s-farm');
  await farm.getByText('Открытая карточка остаётся',{exact:true}).tap();
  await farm.locator('#farm-summary').getByText('7',{exact:true}).waitFor();
  const row=farm.locator('details').filter({hasText:'Открытая карточка остаётся'}).first();
  await p.evaluate(()=>openChannels());
  await p.evaluate(()=>back());
  assert.equal(await row.evaluate(e=>e.open),true);
  assert.equal(resourceQueries.length,1);
  assert.equal(gets.filter(route=>route==='/api/miniapp/farm/summary').length,1);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390])test(width+'px: Farm Back does not renew when proof rotates during initial load',async t=>{
  const {p,next,writes,resourceQueries,authCalls,gets}=await fixture(t,width,{holdFirst:true});
  await p.evaluate(()=>{void openResourceFarm('res');});
  const [first,summary]=await Promise.all([next('first-1'),next('summary-1')]);
  await p.evaluate(()=>openChannels());
  const authBefore=authCalls();
  await p.evaluate(()=>{tg.initData='replaced-proof';back();});
  await first.reply(200,'Предыдущий черновик');
  await summary.reply(401);
  const farm=p.locator('#s-farm');
  await farm.getByText('Заново откройте Mini App.',{exact:true}).waitFor();
  assert.equal(await farm.getByText('Предыдущий черновик',{exact:true}).count(),0);
  assert.equal(resourceQueries.length,1);
  assert.equal(gets.filter(route=>route==='/api/miniapp/farm/summary').length,1);
  assert.equal(authCalls(),authBefore);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390])test(width+'px: current Farm initial list can renew with the same proof',async t=>{
  const {p,next,writes,resourceQueries,authCalls}=await fixture(t,width,{holdFirst:true});
  await p.evaluate(()=>{void openResourceFarm('res');});
  const [first,summary]=await Promise.all([next('first-1'),next('summary-1')]);
  const authBefore=authCalls();
  await first.reply(401);
  const renewed=await next('first-2');
  await renewed.reply(200,'Ресурс после обновления сеанса');
  await summary.reply(200,7);
  const farm=p.locator('#s-farm');
  await farm.getByText('Ресурс после обновления сеанса',{exact:true}).waitFor();
  await farm.locator('#farm-summary').getByText('7',{exact:true}).waitFor();
  assert.equal(authCalls(),authBefore+1);
  assert.equal(resourceQueries.length,2);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390])for(const scenario of ['same','tab','back'])test(
  width+'px: Farm Create keeps late 401 inside its own view ('+scenario+')',async t=>{
    const {p,next,writes,gets,authCalls}=await fixture(t,width,{hold:true});
    const farm=p.locator('#s-farm');
    await p.evaluate(()=>{void openResourceFarm('create');});
    const job=await next('jobs'), authBefore=authCalls();
    if(scenario==='tab'){
      await p.evaluate(()=>farmTab('res'));
      await farm.getByText(/Новый канал/).first().waitFor();
    }
    if(scenario==='back'){
      await p.evaluate(()=>openChannels());
      await p.evaluate(()=>back());
      await farm.getByText('Новое задание',{exact:true}).waitFor({timeout:2200});
    }
    await job.reply(401);
    const observedNewJobs=()=>gets.filter(route=>route==='/api/miniapp/farm/jobs').length;
    if(scenario==='same'){
      await farm.getByText('Новое задание',{exact:true}).waitFor({timeout:2200});
      assert.equal(authCalls(),authBefore+1);
      assert.equal(observedNewJobs(),2);
    }else{
      await p.waitForTimeout(180);
      assert.equal(authCalls(),authBefore);
      assert.equal(observedNewJobs(),scenario==='back'?2:1);
      if(scenario==='tab')assert.equal(await farm.getByText('Новое задание',{exact:true}).count(),0);
    }
    assert.deepEqual(writes,[]);
  });

for(const width of [320,390]) test(width+'px: channel catalogue page drift never certifies the whole slice',async t=>{
  for(const inner of [false,true]){
    const catalogueDrift={inner,offsets:[]};
    const {p,writes}=await fixture(t,width,{catalogueDrift});
    await p.evaluate(()=>openChannels());
    const scope=p.locator('#s-channels'), list=scope.locator('#chList');
    await list.getByText('Канал 1',{exact:true}).waitFor();
    await scope.locator('#chSelToggle').click();
    await scope.getByText('Весь срез',{exact:true}).click();
    await p.waitForFunction(()=>!CH_LOADING&&CH_OFFSET>2);
    assert.deepEqual(catalogueDrift.offsets,[2]);
    assert.equal(await p.evaluate(()=>CH_SEL.size),0,'displaced rows must never be selected as a complete slice');
    assert.equal(await list.getByText('Канал 3',{exact:true}).count(),1);
    assert.equal(await list.getByText('Канал 2',{exact:true}).count(),1);
    const reload=scope.locator('#chLoadMore').getByRole('button',{name:/Список изменился/});
    await reload.click();
    await list.getByText('Канал 4',{exact:true}).waitFor();
    assert.equal(await list.getByText('Канал 1',{exact:true}).count(),0);
    assert.equal(await reload.count(),0);
    if(!await p.evaluate(()=>CH_SEL_MODE))await scope.locator('#chSelToggle').click();
    await scope.getByText('Весь срез',{exact:true}).click();
    await p.waitForFunction(()=>CH_SEL.size===3);
    assert.deepEqual(await p.evaluate(()=>Array.from(CH_SEL).map(Number).sort()),[2,3,4]);
    assert.deepEqual(writes,[]);
  }
});

for(const width of [320,390]) test(width+'px: a changed catalogue total invalidates a non-overlapping channel page',async t=>{
  const catalogueDrift={unique:true,offsets:[]};
  const {p,writes}=await fixture(t,width,{catalogueDrift});
  await p.evaluate(()=>openChannels());
  const scope=p.locator('#s-channels'), list=scope.locator('#chList');
  await list.getByText('Канал 1',{exact:true}).waitFor();
  await scope.locator('#chSelToggle').click();
  await scope.getByText('Весь срез',{exact:true}).click();
  await p.waitForFunction(()=>!CH_LOADING&&CH_OFFSET>2);
  assert.deepEqual(catalogueDrift.offsets,[2]);
  assert.equal(await p.evaluate(()=>CH_SEL.size),0,'a changed total cannot certify a clean-looking page');
  const reload=scope.locator('#chLoadMore').getByRole('button',{name:/Список изменился/});
  await reload.click();
  await list.getByText('Канал 4',{exact:true}).waitFor();
  assert.equal(await list.getByText('Канал 1',{exact:true}).count(),0);
  if(!await p.evaluate(()=>CH_SEL_MODE))await scope.locator('#chSelToggle').click();
  await scope.getByText('Весь срез',{exact:true}).click();
  await p.waitForFunction(()=>CH_SEL.size===3);
  assert.deepEqual(await p.evaluate(()=>Array.from(CH_SEL).map(Number).sort()),[2,3,4]);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: Farm creation submits only an explicitly reviewed plan',async t=>{
  const {p,writes}=await fixture(t,width,{jobReview:true});
  await p.evaluate(()=>openResourceFarm('create'));
  await p.locator('#farm-c-count').fill('2');
  await p.getByRole('textbox',{name:'Пример названия'}).fill('Мой пример');
  await p.locator('#farm-c-prof').selectOption('92');
  await p.getByRole('textbox',{name:'Описание ресурсов'}).fill('Проверка <img src=x>');
  assert.equal(await p.locator('#farm-c-info').isVisible(),false);
  const open=p.getByRole('button',{name:'Посмотреть план',exact:true});
  const confirm=p.getByRole('button',{name:'Подтвердить и запустить',exact:true});
  await open.tap();
  await confirm.waitFor();
  const review=p.locator('#farm-job-review');
  assert.match(await review.innerText(),/к созданию: 2[\s\S]*@review_fixture/);
  assert.match(await review.innerText(),/Проверка <img src=x>/);
  assert.equal(await review.locator('img').count(),0);
  assert.match(await review.innerText(),/Пример названия · Мой пример[\s\S]*на 9 дн\. вперёд[\s\S]*ИИ: 30%/);
  assert.deepEqual(writes,[]);
  await p.getByRole('button',{name:'Отмена',exact:true}).tap();
  assert.equal(await confirm.count(),0);
  assert.deepEqual(writes,[]);
  await p.locator('#farm-c-kind').selectOption('bot');
  await p.getByRole('textbox',{name:'Краткая информация о боте'}).fill('Краткие сведения');
  await p.locator('#farm-c-count').fill('1');
  await open.tap();
  await confirm.waitFor();
  assert.match(await review.innerText(),/Точное имя · Мой пример/);
  assert.match(await review.innerText(),/Краткая информация: Краткие сведения/);
  assert.match(await review.innerText(),/Точный @username не задаётся/);
  assert.match(await review.innerText(),/Посты и ИИ-профиль для ботов не применяются/);
  assert.doesNotMatch(await review.innerText(),/на 9 дн\. вперёд/);
  await p.getByRole('button',{name:'Отмена',exact:true}).tap();
  await p.locator('#farm-c-kind').selectOption('channel');
  await p.locator('#farm-c-count').fill('2');
  await open.tap();
  await confirm.waitFor();
  await p.getByRole('textbox',{name:'Описание ресурсов'}).fill('Новый текст');
  await confirm.tap();
  assert.deepEqual(writes,[]);
  await open.tap();
  await confirm.tap();
  await p.waitForFunction(()=>!document.querySelector('#farm-job-review button'));
  assert.equal(writes.length,1);
  assert.equal(writes[0].plan.count,2);
  assert.equal(writes[0].plan.resource_description,'Новый текст');
  assert.equal(writes[0].plan.resource_short_info,'');
  assert.equal(writes[0].confirmation,'fixture-proof');
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
});

for(const width of [320,390])for(const mode of ['newer','proof','back','renew','list'])test(
  width+'px: Farm Content fences profile reads ('+mode+')',async t=>{
    const {p,next,authCalls,writes,puts}=await fixture(t,width,{profileScope:mode});
    await p.evaluate(()=>{void openResourceFarm('content')});
    const farm=p.locator('#s-farm'), name=farm.locator('#farm-p-name');
    const selectA=farm.getByText('Профиль А',{exact:true});
    const selectB=farm.getByText('Профиль Б',{exact:true});
    const owned=(id,title)=>({id,name:title,templates:['Заготовка '+title],ai_share:25});
    if(mode==='list'){
      const old=await next('profile-1'), before=authCalls();
      await p.evaluate(()=>openChannels());
      await p.evaluate(()=>{back()});
      const fresh=await next('profile-2');
      await fresh.reply(200,{items:[{id:92,name:'Новая выборка'}]});
      await farm.getByText('Новая выборка',{exact:true}).waitFor();
      await old.reply(401);
      await p.waitForTimeout(160);
      assert.equal(authCalls(),before);
      assert.deepEqual(writes,[]);
      return;
    }
    await selectA.tap();
    const old=await next('profile-1'), before=authCalls();
    if(mode==='newer'){
      await selectB.tap();
      await (await next('profile-2')).reply(200,owned(92,'Новый выбор'));
      await p.waitForFunction(()=>document.getElementById('farm-p-name')?.value==='Новый выбор');
      await old.reply(200,owned(91,'Просроченный профиль'));
      await p.waitForTimeout(160);
      assert.equal(await name.inputValue(),'Новый выбор');
    }else if(mode==='renew'){
      await old.reply(401);
      await (await next('profile-2')).reply(200,owned(91,'Доступ после продления'));
      await p.waitForFunction(()=>document.getElementById('farm-p-name')?.value==='Доступ после продления');
      assert.equal(authCalls(),before+1);
      await selectB.tap();
      await (await next('profile-3')).reply(200,owned(999,'Некорректное совпадение'));
      await p.waitForTimeout(160);
      assert.equal(await name.inputValue(),'Доступ после продления');
    }else if(mode==='proof'){
      await old.reply(200,owned(91,'Профиль прежнего сеанса'));
      await p.waitForFunction(()=>document.getElementById('farm-p-name')?.value==='Профиль прежнего сеанса');
      await selectB.tap();
      const late=await next('profile-2');
      await p.evaluate(()=>{tg.initData='replaced-fixture-proof';window.dispatchEvent(new Event('focus'));});
      await late.reply(401);
      await p.waitForTimeout(160);
      assert.equal(authCalls(),before);
      assert.equal(await name.count(),0);
      assert.equal(await p.evaluate(()=>FARM_PROFILE_EDIT===null),true);
    }else{
      await p.evaluate(()=>openChannels());
      await p.evaluate(()=>{back()});
      await old.reply(200,owned(91,'Просроченный профиль'));
      await p.waitForTimeout(160);
      assert.equal(await name.inputValue(),'');
    }
    assert.deepEqual(writes,[]);
    assert.deepEqual(puts,[]);
  });


for(const width of [320,390]){
  test(width+'px: late profile save does not discard a successor editor',async t=>{
    const {p,next,writes,authCalls}=await fixture(t,width,{profileScope:'write'});
    await p.evaluate(()=>openResourceFarm('content'));
    const name=p.locator('#farm-p-name'), save=p.getByRole('button',{name:/Сохранить профиль/});
    await name.fill('Отправленная правка');
    await save.click();
    const old=await next('write-1'), auth=authCalls();
    await p.evaluate(()=>farmTab('res'));
    await p.evaluate(()=>farmTab('content'));
    await name.fill('Новый текст');
    await old.reply(200,{ok:true,profile:{id:97}});
    await p.waitForTimeout(150);
    assert.equal(await name.inputValue(),'Новый текст');
    assert.equal(writes.length,1);
    assert.equal(authCalls(),auth);
  });

  test(width+'px: stale confirmation cannot delete a profile after switching tabs',async t=>{
    const {p,writes}=await fixture(t,width,{profileScope:'write'});
    await p.evaluate(()=>openResourceFarm('content'));
    await p.locator('#farm-p-name').waitFor();
    await p.evaluate(()=>{
      window.askConfirm=()=>new Promise(resolve=>window.allowFarmDelete=resolve);
      const run=farmDeleteProfile;
      // Подгрузчик зовёт функцию по имени: без возврата имени обёртка вызвала бы сама себя.
      window.farmDeleteProfile=id=>{window.farmDeleteProfile=run;return window.delayedFarmDelete=run(id);};
    });
    await p.locator('#farm-body .row').filter({hasText:'Профиль А'}).getByRole('button',{name:'🗑'}).click();
    await p.waitForFunction(()=>typeof window.allowFarmDelete==='function');
    await p.evaluate(()=>farmTab('res'));
    await p.evaluate(()=>farmTab('content'));
    await p.evaluate(async()=>{window.allowFarmDelete(true); await window.delayedFarmDelete;});
    assert.deepEqual(writes,[]);
  });

  test(width+'px: same-form edits are kept and the next save updates the confirmed profile',async t=>{
    const {p,next,writes}=await fixture(t,width,{profileScope:'write'});
    await p.evaluate(()=>openResourceFarm('content'));
    const name=p.locator('#farm-p-name'),save=p.getByRole('button',{name:/Сохранить профиль/});
    await name.fill('Первый текст');
    await save.click();
    const first=await next('write-1');
    await name.fill('Текст после отправки');
    await save.click();
    await first.reply(200,{ok:true,profile:{id:97}});
    await p.waitForFunction(()=>!document.querySelector('#farm-p-name')?.dataset.writing);
    assert.equal(await name.inputValue(),'Текст после отправки');
    assert.equal(writes.length,1);
    await save.click();
    const second=await next('write-2');
    assert.deepEqual(writes.map(r=>[r.method,r.body.id,r.body.name]), [
      ['POST',null,'Первый текст'],['POST',97,'Текст после отправки']
    ]);
    await second.reply(200,{ok:true,profile:{id:97}});
  });
}


for(const width of [320,390]){
  test(width+'px: a confirmed delete removes only its row and keeps the editor draft',async t=>{
    const {p,next,writes}=await fixture(t,width,{profileScope:'delete'});
    await p.evaluate(()=>openResourceFarm('content'));
    const name=p.locator('#farm-p-name');
    await name.fill('Новый черновик');
    await p.evaluate(()=>{ window.askConfirm=async()=>true; });
    await p.locator('#farm-body .row').filter({hasText:'Профиль А'}).getByRole('button',{name:'🗑'}).click();
    const pending=await next('write-1');
    if(width===390) await name.fill('Изменено после подтверждения');
    await pending.reply(200,{ok:true});
    await p.getByText('Профиль А',{exact:true}).waitFor({state:'hidden'});
    assert.equal(await name.inputValue(),width===390?'Изменено после подтверждения':'Новый черновик');
    assert.equal(await p.getByText('Профиль Б',{exact:true}).count(),1);
    assert.deepEqual(writes,[{method:'DELETE',path:'/api/miniapp/farm/profiles/91',body:null}]);
  });

  test(width+'px: profile writes are not replayed on 401 or trusted without a receipt',async t=>{
    const {p,next,writes,authCalls}=await fixture(t,width,{profileScope:'write'});
    await p.evaluate(()=>openResourceFarm('content'));
    const name=p.locator('#farm-p-name'), save=p.getByRole('button',{name:/Сохранить профиль/});
    await name.fill('Проверка отказа');
    const auth=authCalls();
    await save.click();
    await (await next('write-1')).reply(401,{detail:'fixture auth expired'});
    await p.waitForFunction(()=>!document.querySelector('#farm-p-name')?.dataset.writing);
    assert.equal(writes.length,1);
    assert.equal(authCalls(),auth);
    assert.equal(await name.inputValue(),'Проверка отказа');

    await save.click();
    await (await next('write-2')).reply(200,{ok:true,profile:{id:0}});
    await p.waitForFunction(()=>!document.querySelector('#farm-p-name')?.dataset.writing);
    assert.equal(await name.inputValue(),'Проверка отказа');
    assert.equal(writes.length,2);
  });
}

for(const width of [320,390]) for(const [caseName,jobResult,expected] of [
  ['queued',{ok:true,job:{id:27},op_id:76},/поставлена в очередь/i],
  ['stored',{ok:true,job:{id:27},op_id:null},/Очередь не подтверждена/],
  ['replay',{ok:true,job:{id:27},already_confirmed:true},/уже сохранено/i],
  ['invalid',{ok:true,op_id:76},/Сохранение не подтверждено/],
  ['lost','lost',/Сохранение не подтверждено/],
  ['expired','expired',/Вход истёк/],
  ['changed','changed',/новый предпросмотр/],
]) test(width+'px: Farm creation receipt '+caseName,async t=>{
  const {p,writes,gets,authCalls}=await fixture(t,width,{jobReview:true,jobResult});
  await p.evaluate(()=>{
    window.farmReceiptToasts=[];
    const original=toast;
    toast=msg=>{window.farmReceiptToasts.push(msg); return original(msg);};
    openResourceFarm('create');
  });
  await p.locator('#farm-c-count').fill('2');
  await p.getByRole('button',{name:'Посмотреть план',exact:true}).tap();
  const confirm=p.getByRole('button',{name:'Подтвердить и запустить',exact:true});
  const initialAuth=authCalls();
  await confirm.tap();
  await p.waitForFunction(()=>window.farmReceiptToasts.length>0);
  const message=await p.evaluate(()=>window.farmReceiptToasts.at(-1));
  assert.match(message,expected);
  assert.doesNotMatch(message,/Задание запущено/);
  assert.equal(writes.length,1);
  if(['invalid','lost','expired'].includes(caseName)){
    assert.equal(await confirm.count(),0);
    assert.equal(await p.locator('#farm-c-count').inputValue(),'2');
    await p.evaluate(()=>farmCreateJob());
    assert.equal(await confirm.count(),0);
    assert.equal(authCalls(),initialAuth);
    const previousRequests=gets.filter(x=>x==='/api/miniapp/farm/jobs').length;
    await p.getByRole('button',{name:'Проверить список заданий',exact:true}).tap();
    await p.locator('#farm-c-count').waitFor();
    assert.equal(gets.filter(x=>x==='/api/miniapp/farm/jobs').length,previousRequests+1);
    assert.equal(writes.length,1);
  } else if(caseName==='changed') {
    assert.equal(await confirm.count(),0);
    assert.equal(await p.locator('#farm-c-count').inputValue(),'2');
    await p.getByRole('button',{name:'Посмотреть план',exact:true}).tap();
    await confirm.waitFor();
    assert.equal(writes.length,1);
  }
});

for(const width of [320,390]) test(width+'px: Farm description limits preserve text and block invalid previews',async t=>{
  const {p,writes,gets}=await fixture(t,width,{jobReview:true});
  await p.evaluate(()=>openResourceFarm('create'));
  await p.locator('#farm-c-count').fill('1');
  const kind=p.locator('#farm-c-kind'), long=p.locator('#farm-c-desc'), short=p.locator('#farm-c-info');
  const open=p.getByRole('button',{name:'Посмотреть план',exact:true});
  const previews=()=>gets.filter(x=>x==='/api/miniapp/farm/jobs/preview').length;
  await kind.selectOption('bot');
  const text='А'.repeat(256);
  await long.fill(text);
  await kind.selectOption('group');
  await open.tap();
  assert.equal(await long.inputValue(),text);
  assert.equal(previews(),0,'overlong group description must not be sent to preview');
  await p.getByText('Не более 255 символов.',{exact:true}).waitFor();
  assert.equal(await long.evaluate(el=>document.activeElement===el),true);
  await kind.selectOption('bot');
  await short.fill('💚'.repeat(121));
  await open.tap();
  await p.getByText('Не более 120 символов.',{exact:true}).waitFor();
  assert.equal(previews(),0,'invalid bot profile must not reach preview');
  assert.equal(await short.evaluate(el=>document.activeElement===el),true);
  const bio='💚'.repeat(120);
  await short.fill(bio);
  await open.tap();
  await p.getByText('Краткая информация: '+bio,{exact:true}).waitFor();
  const review=p.locator('#farm-job-review');
  assert.match(await review.innerText(),new RegExp(text));
  assert.equal(previews(),1);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390]) test(width+'px: Farm review spells out public-address intent',async t=>{
  const {p,writes}=await fixture(t,width,{jobReview:true});
  await p.evaluate(()=>openResourceFarm('create'));
  await p.locator('#farm-c-count').fill('1');
  const kind=p.locator('#farm-c-kind'), flag=p.locator('#farm-c-pub'), review=p.locator('#farm-job-review');
  const open=p.getByRole('button',{name:'Посмотреть план',exact:true});
  await kind.selectOption('group');
  await open.tap();
  await review.getByRole('button',{name:'Подтвердить и запустить'}).waitFor();
  assert.match(await review.innerText(),/Публичный адрес: нет/);
  await flag.check();
  await review.getByRole('button',{name:'Подтвердить и запустить'}).tap();
  assert.deepEqual(writes,[]);
  await open.tap();
  await review.getByRole('button',{name:'Подтвердить и запустить'}).waitFor();
  assert.match(await review.innerText(),/Публичный адрес: запросить/);
  await kind.selectOption('bot');
  await open.tap();
  await review.getByRole('button',{name:'Подтвердить и запустить'}).waitFor();
  assert.doesNotMatch(await review.innerText(),/Публичный адрес:/);
  assert.deepEqual(writes,[]);
});

for(const width of [320,390])for(const mode of ['late-consent','signed-owner-changed','late-reply','accepted','401','bad-receipt'])test(
  width+'px: scoped Farm job controls '+mode,async t=>{
    const {p,next,writes,authCalls}=await fixture(t,width,{jobState:true});
    await p.evaluate(()=>openResourceFarm('create'));
    const form=p.locator('#farm-c-base'), row=p.locator('#farm-body .row').filter({hasText:'#48'});
    await form.fill('Не стирать мой черновик');
    if(mode==='late-consent'||mode==='signed-owner-changed'){
      await row.getByRole('button',{name:/^(✖️|Отменить задание)$/}).tap();
      await p.waitForFunction(()=>typeof window.fixtureFarmConfirm==='function');
      if (mode==='late-consent') await p.evaluate(()=>farmTab('res'));
      else await p.evaluate(()=>{Telegram.WebApp.initData='new-farm-status-owner';});
      await p.evaluate(()=>window.fixtureFarmConfirm(true));
      await p.waitForTimeout(160);
      assert.deepEqual(writes,[]);
      return;
    }
    await row.getByRole('button',{name:/^(⏸|Поставить на паузу)$/}).tap();
    const request=await next('job-state'), auth=authCalls();
    await p.evaluate(()=>farmJobStatus(48,'cancelled'));
    assert.equal(await row.getByRole('button',{name:/^(⏸|Поставить на паузу)$/}).isDisabled(),true);
    if(mode==='late-reply'){
      await p.evaluate(()=>farmTab('res'));
      await p.evaluate(()=>farmTab('create'));
      await form.fill('Новый экран');
      const returned=p.waitForResponse(r=>r.url().endsWith('/jobs/48/status'));
      await request.reply(200,{ok:true});
      await returned;
      await p.waitForTimeout(120);
      assert.equal(await form.inputValue(),'Новый экран');
      assert.match(await row.innerText(),/Идёт/);
      return;
    }
    await form.fill('Введено пока менялся статус');
    await request.reply(mode==='401'?401:200,{ok:mode==='accepted'});
    if(mode==='accepted'){
      await row.getByText(/На паузе/).waitFor();
      assert.equal(await form.inputValue(),'Введено пока менялся статус');
    }else{
      await p.waitForTimeout(190);
      assert.equal(authCalls(),auth);
      assert.equal(await form.inputValue(),'Введено пока менялся статус');
      assert.match(await row.innerText(),/Идёт[\s\S]*не подтверждено/);
      assert.equal(await row.getByRole('button',{name:/^(⏸|Поставить на паузу)$/}).isDisabled(),true);
      await row.getByRole('button',{name:'Проверить статус',exact:true}).tap();
      await p.waitForFunction(()=>!document.querySelector('button[aria-label="Поставить на паузу"]')?.disabled);
      assert.equal(await form.inputValue(),'Введено пока менялся статус');
      assert.doesNotMatch(await row.innerText(),/не подтверждено/);
    }
    assert.deepEqual(writes,[{status:'paused'}]);
  });

for (const width of [320,390]) for (const mode of ['terminal','failed','checked-terminal','kept-input'])
test(width+'px: Farm job status keeps focus '+mode, async t=>{
  const {p,next,writes}=await fixture(t,width,{jobState:true});
  await p.evaluate(()=>openResourceFarm('create'));
  const row=p.locator('#farm-j-48'), label=row.locator('.row-val span'), form=p.locator('#farm-c-base');
  const cancel=row.getByRole('button',{name:'Отменить задание'});
  const focusIs=el=>el.evaluate(e=>e.ownerDocument.activeElement===e);
  await form.fill('Мой незаконченный черновик');
  if (mode==='terminal'){
    await cancel.press('Enter');
    await p.waitForFunction(()=>typeof window.fixtureFarmConfirm==='function');
    await p.evaluate(()=>window.fixtureFarmConfirm(true));
  } else {
    await row.getByRole('button',{name:'Поставить на паузу'}).press('Enter');
  }
  const request=await next('job-state');
  await request.reply(200,{ok:mode==='terminal'});
  if(mode==='terminal'){
    await row.getByText('Отменено',{exact:true}).waitFor();
    assert.equal(await focusIs(label),true,'terminal result needs a focusable status');
  }else{
    const retry=row.getByRole('button',{name:'Проверить статус',exact:true});
    await retry.waitFor();
    if(mode==='failed'){
      assert.equal(await focusIs(retry),true,'unknown response should focus recovery');
    }else{
      let send;
      const received=new Promise(resolve=>{send=resolve;});
      let release;
      const hold=new Promise(resolve=>{release=resolve;});
      await p.route('**/api/miniapp/farm/jobs',async route=>{
        assert.equal(route.request().method(),'GET');
        send();
        await hold;
        await route.fulfill({json:{items:[{id:48,status:mode==='kept-input'?'paused':'done'}]}});
      });
      await retry.press('Enter');
      await received;
      if (mode==='kept-input') await form.focus();
      release();
      await row.getByText(mode==='kept-input'?'На паузе':'Выполнено',{exact:true}).waitFor();
      assert.equal(await focusIs(mode==='kept-input'?form:label),true,'a late read must preserve the current editing focus');
    }
  }
  assert.equal(await form.inputValue(),'Мой незаконченный черновик');
  assert.deepEqual(writes,[{status:mode==='terminal'?'cancelled':'paused'}]);
});

for(const width of [320,390])for(const mode of ['saved','unknown','malformed','old-api','old-view','old-proof','expired'])
test(width+'px: exact Farm receipt lookup '+mode,async t=>{
  const {p,next,writes,receipts,authCalls}=await fixture(t,width,{jobReview:true,jobResult:'lost',jobReceipt:true});
  await p.evaluate(()=>openResourceFarm('create'));
  await p.locator('#farm-c-count').fill('2');
  await p.getByRole('button',{name:'Посмотреть план',exact:true}).tap();
  const review=p.locator('#farm-job-review');
  await review.getByRole('button',{name:'Подтвердить и запустить',exact:true}).tap();
  const check=review.getByRole('button',{name:'Проверить это задание',exact:true}),auth=authCalls();
  await check.press('Enter',{timeout:1400});
  const held=await next('job-receipt');
  assert.deepEqual(receipts,[{confirmation:'fixture-proof'}]);
  assert.equal(await check.isDisabled(),true);
  await p.evaluate(()=>farmCreateJob());
  assert.equal(await review.getByRole('button',{name:'Подтвердить и запустить',exact:true}).count(),0);
  if(mode==='old-view'){
    await p.evaluate(()=>farmTab('res'));
    await p.evaluate(()=>farmTab('create'));
    await p.locator('#farm-c-base').fill('Новый экран');
  }
  if(mode==='old-proof')await p.evaluate(()=>{
    Telegram.WebApp.initData='new-proof-for-receipt';
    window.dispatchEvent(new Event('focus'));
  });
  const payload={
    saved:[200,{ok:true,state:'saved',job_id:'9007199254741011'}],
    unknown:[200,{ok:true,state:'unknown'}],
    malformed:[200,{ok:true,state:'saved',job_id:0}],
    'old-api':[404,{detail:'fixture API not installed'}],
    'old-view':[200,{ok:true,state:'saved',job_id:'9007199254741011'}],
    'old-proof':[200,{ok:true,state:'saved',job_id:'9007199254741011'}],
    expired:[401,{detail:'fixture auth expired'}],
  }[mode];
  await held.reply(...payload);
  if(mode==='saved'){
    await review.getByText(/Задание #9007199254741011 сохранено. Запуск не подтверждён/).waitFor();
    assert.equal(await check.count(),0);
  } else if(mode==='old-view' || mode==='old-proof'){
    await p.waitForTimeout(180);
    assert.equal(await p.getByText(/9007199254741011/).count(),0);
    if(mode==='old-view')assert.equal(await p.locator('#farm-c-base').inputValue(),'Новый экран');
  }else{
    await review.getByText(/не подтверждено|не удалось проверить/i).waitFor();
    await p.waitForFunction(()=>!document.querySelector('#farm-receipt-check')?.disabled);
    assert.equal(await check.evaluate(el=>document.activeElement===el),true);
    assert.equal(await review.getByRole('button',{name:'Подтвердить и запустить',exact:true}).count(),0);
    assert.equal(await review.getByRole('button',{name:'Проверить список заданий',exact:true}).count(),1);
  }
  assert.equal(authCalls(),auth);
  assert.equal(writes.length,1);
});
