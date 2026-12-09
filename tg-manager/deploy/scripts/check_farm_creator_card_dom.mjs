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
async function fixture(t,width,{hold=false,statuses=false,drift=false}={}) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[], gets=[], pending=new Map(),pins=new Set(),puts=[];
  let pages=0;
  const next=async key=>{
    for(let i=0;i<200&&!pending.has(key);i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(pending.has(key),'request not held: '+key);
    return pending.get(key);
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-owner'}});
    if(route.startsWith('/api/miniapp/farm/'))gets.push(route);
    if(hold && ['/api/miniapp/farm/summary','/api/miniapp/farm/jobs'].includes(route)){
      const key=route.split('/').at(-1);
      if(!pending.has(key))return new Promise(resolve=>pending.set(key,{reply:async status=>{
        await r.fulfill({status,json:{ok:status===200,items:[],totals:{},detail:'Ошибка теста'}});
        resolve();
      }}));
    }
    if(route==='/api/miniapp/farm/catalogue'){
      if(req.method()==='PUT'){
        const data=req.postDataJSON();puts.push(data);
        for(const id of data.ids)data.pinned?pins.add(id):pins.delete(id);
        return r.fulfill({json:{ok:true,changed:data.ids.length}});
      }
      const items=[...pins].map(id=>({id,kind:'channel',title:'Новый канал из Фермы',username:'allowed_fixture'}));
      return r.fulfill({json:{ok:true,items}});
    }
    if(statuses && route==='/api/miniapp/farm/summary')
      return r.fulfill({json:{totals:{reserved:1,transferring:2,transferred:3,confirmed:4}}});
    if(statuses && route==='/api/miniapp/farm/resources'){
      const items=Object.entries({reserved:1,transferring:2,transferred:3,confirmed:4}).flatMap(([status,n],index)=>
        Array.from({length:n},(_,i)=>({id:1+index*10+i,kind:'channel',status,title:status+' '+i})));
      const filtered=items.filter(x=>!u.searchParams.get('status')||x.status===u.searchParams.get('status'));
      return r.fulfill({json:{items:filtered,total:filtered.length,limit:100,offset:0}});
    }
    if(route==='/api/miniapp/farm/resources'){
      assert.equal(req.method(),'GET');
      const items=[
        {id:9007199254740992,resource_id_text:'9007199254740993',kind:'channel',status:'warming',title:'Новый канал',created_at:'2026-12-09',
         username:'allowed_fixture',creator_username:'fixture',creator_phone:'fixture-only',posts_total:0,readiness:0,
         last_error:'Ранее публикацию отложили. Точная причина не записана. Сейчас аккаунт отмечен активным в Infragram. Допуск к публикации не проверялся.'},
        {id:2,resource_id_text:'2',kind:'channel',status:'warming',title:'Другой канал',created_at:'2026-12-09',invite_link:'https://t.me/+privateFixture',
         posts_total:0,readiness:0,last_error:'Ранее публикацию отложили. Точная причина не записана. Сейчас для аккаунта действует пауза в Infragram.'},
      ];
      if(drift){
        const offset=Number(u.searchParams.get('offset'));
        const variants=[[],[items[0]],[{...items[0],resource_id_text:'9007199254740992',title:'Соседний ID'}]];
        return r.fulfill({json:{items:offset?variants[pages++]:items,total:3,limit:100,offset}});
      }
      return r.fulfill({json:{items,total:items.length,limit:100,offset:0}});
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
  return {p,writes,next,gets,puts};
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


for(const width of [320,390]) test(width+'px: Farm state counts match the rows opened from summary',async t=>{
  const {p,writes}=await fixture(t,width,{statuses:true});
  await p.evaluate(()=>openResourceFarm('res'));
  const screen=p.locator('#s-farm'), summary=screen.locator('#farm-summary');
  for(const [status,label,n] of [['reserved','В заказах',1],['transferring','Передаётся',2],
                                 ['transferred','Передано',3],['confirmed','Подтверждено',4]]){
    const tile=summary.locator('[onclick*="farmSetStatus"]').filter({hasText:label});
    await tile.waitFor();
    assert.equal((await tile.innerText()).trim(),label+'\n'+n);
    await tile.tap();
    await screen.getByText(status+' 0',{exact:true}).waitFor();
    assert.equal(await screen.locator('details').count(),n);
    assert.equal(await screen.locator('#farm-f-status').inputValue(),status);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  }
  assert.deepEqual(writes,[]);
});
for (const width of [320,390]) test(width+'px: Farm retains opened rows when its next page drifts',async t=>{
  const {p,writes,puts,gets}=await fixture(t,width,{drift:true});
  await p.evaluate(()=>openResourceFarm('res'));
  const screen=p.locator('#s-farm'), first=screen.locator('details').first();
  await first.locator('summary').tap();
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
  assert.equal(await added.evaluate(el=>el===document.activeElement),true);
  assert.equal(await more.count(),0);
  assert.equal(gets.filter(x=>x==='/api/miniapp/farm/resources').length,4);
  assert.deepEqual(writes,[]);
  assert.deepEqual(puts,[]);
});
