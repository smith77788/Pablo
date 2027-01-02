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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'channel-card-identity-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.CHANNEL_CARD_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[];
  const requests=[], secondary=[];
  let authCalls=0;
  const next = async () => {
    for(let i=0; i<200 && !requests.length; i++) await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected a catalogue request');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') {
      authCalls++;
      return r.fulfill({json:{token:p._historyHandoff && authCalls>1?'offline-renewed':'offline-owner'}});
    }
    if(route.endsWith('/identity_history') && p._historyHandoff) {
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>requests.push({u,auth:req.headers().authorization,reply:async (json,status=200)=>{
        await r.fulfill({status,json}); resolve();
      }}));
      return;
    }
    if(route==='/api/miniapp/channels') {
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>requests.push({u,reply:async (channels,total=channels.length,status=200)=>{
        await r.fulfill({status,json:{channels,total,detail:'Тестовый сбой',counts:{all:8,channel:4,group:4}}});
        resolve();
      }}));
      return;
    }
    if(/^\/api\/miniapp\/channel\/-?[0-9]+$/.test(route)) {
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>requests.push({u,reply:async (json,status=200)=>{
        await r.fulfill({status,json});
        resolve();
      }}));
      return;
    }
    if(route==='/api/miniapp/channels/autoposts' && p._autopostHandoff) {
      secondary.push(u.href);
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>requests.push({u,reply:async (json,status=200)=>{
        await r.fulfill({status,json}); resolve();
      }}));
      return;
    }
    if(route.startsWith('/api/')) {
      if(route==='/api/miniapp/channels/autoposts' || route.endsWith('/identity_history')) secondary.push(u.href);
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
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,writes,next,requests,secondary,authCalls:()=>authCalls};
}

const row=(id,title,type='channel',exact=String(id))=>({channel_id:id,channel_id_text:exact,title,type,role:'owner'});
const detail=p=>p.locator('#s-chdetail');
const menu=p=>p.locator('#chd-resource-menu');
const body=p=>p.locator('#chd-body');
const errorText='Ответ не совпал с выбранным каналом или чатом.';
async function flush(p) {
  await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
}

for (const width of [320,390]) {
  test(`${width}px: PostgreSQL bigint endpoints retain exact identity`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    for (const exact of ['9223372036854775807','-9223372036854775808']) {
      await p.evaluate(id=>{window.boundaryOpen=openChannel(id);},exact);
      const request=await next();
      assert.equal(request.u.pathname,'/api/miniapp/channel/'+exact);
      await request.reply({channel:row(Number(exact),'Граница '+exact,'channel',exact)});
      await p.evaluate(()=>window.boundaryOpen);
      assert.ok(await body(p).getByText('Граница '+exact,{exact:true}).isVisible());
      assert.ok(await menu(p).isVisible());
      assert.equal(await body(p).locator('.ui-resource-actions').count(),0);
    }
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: out-of-range decimal IDs never issue a detail request`,async t=>{
    const {p,requests,writes,secondary}=await fixture(t,width);
    for (const id of ['9223372036854775808','-9223372036854775809','9'.repeat(42),'01','+1','0','-0']) {
      await p.evaluate(id=>{window.badChannel=openChannel(id);},id);
      await flush(p);
      assert.ok(await body(p).getByText(/Не удалось определить точный ID/).isVisible());
      assert.ok(await menu(p).isHidden());
      assert.deepEqual(requests,[]);
    }
    assert.deepEqual(secondary,[]);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: main catalogue tap carries exact signed wide resource ID`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    const exact='-9007199254741011';
    await p.evaluate(()=>{window.catalogOpening=openChannels();});
    const catalogue=await next();
    assert.equal(catalogue.u.pathname,'/api/miniapp/channels');
    await catalogue.reply([row(Number(exact),'Большой канал','channel',exact)]);
    await p.evaluate(()=>window.catalogOpening);
    await p.locator('#chList').getByText('Большой канал',{exact:true}).click();
    const request=await next();
    assert.equal(request.u.pathname,'/api/miniapp/channel/'+exact);
    await request.reply({channel:row(Number(exact),'Большой канал','channel',exact)});
    await body(p).getByText('Большой канал',{exact:true}).waitFor();
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: /find bot deep link preserves exact signed wide channel ID`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    const exact='-9007199254741013';
    await p.evaluate(ref=>{window.deepOpen=openFoundObject(ref);},'channels.'+exact);
    const request=await next();
    assert.equal(request.u.pathname,'/api/miniapp/channel/'+exact);
    await request.reply({channel:row(Number(exact),'Группа из бота','supergroup',exact)});
    await p.evaluate(()=>window.deepOpen);
    assert.ok(await body(p).getByText('Группа из бота',{exact:true}).isVisible());
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: normal legacy catalogue ID works and malformed link cannot query a resource`,async t=>{
    const {p,next,requests,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.catalogOpening=openChannels();});
    const old=row(-100152,'Обычный канал');
    delete old.channel_id_text;
    await (await next()).reply([old]);
    await p.evaluate(()=>window.catalogOpening);
    await p.locator('#chList').getByText('Обычный канал',{exact:true}).click();
    const request=await next();
    assert.equal(request.u.pathname,'/api/miniapp/channel/-100152');
    await request.reply({channel:old});
    await body(p).getByText('Обычный канал',{exact:true}).waitFor();
    await p.evaluate(()=>openFoundObject('channels.-100152?foreign=1'));
    assert.ok(await body(p).getByText(/Не удалось определить точный ID/).isVisible());
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: publication count distinguishes unavailable from confirmed zero`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.catalogOpening=openChannels();});
    await (await next()).reply([row(-101,'Канал статистики')]);
    await p.evaluate(()=>window.catalogOpening);
    for (const [value,expected] of [[null,'Недоступно'],[0,'0'],[12,'12'],[false,'Недоступно'],['0','Недоступно'],[-1,'Недоступно'],[undefined,'Недоступно']]) {
      await p.locator('#chList').getByText('Канал статистики',{exact:true}).click();
      const req=await next();
      await req.reply({channel:row(-101,'Канал статистики'),posts_published:value});
      await body(p).getByText('Канал статистики',{exact:true}).waitFor();
      await body(p).getByText('Сведения',{exact:true}).click();
      const publication=body(p).locator('.row').filter({hasText:/Публикаций через нас|Успешных записей о публикациях/});
      const result=publication.locator('.row-val');
      await result.waitFor();
      assert.equal(await result.innerText(),expected);
      assert.equal(await publication.locator('.row-name').innerText(),'Успешных записей о публикациях');
      assert.ok(await menu(p).isVisible());
      await p.evaluate(()=>back());
      await p.locator('#chList').getByText('Канал статистики',{exact:true}).waitFor();
    }
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: resource journal changes with card and reports read failure with retry`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.detailAttempt=openChannel('-101');});
    await (await next()).reply({channel:row(-101,'Канал А'),recent_ops:[
      {id:11,label:'Проверка канала А',status:'done',done_items:1,total_items:1},
    ]});
    await p.evaluate(()=>window.detailAttempt);
    await body(p).getByText('Журнал ресурса',{exact:true}).click();
    assert.ok(await body(p).getByText('Проверка канала А',{exact:true}).isVisible());
    assert.ok(await body(p).getByRole('button',{name:'Открыть операцию'}).isVisible());

    await p.evaluate(()=>{window.detailAttempt=openChannel('-202');});
    const failure=await next();
    await failure.reply({channel:row(-202,'Чат Б','supergroup'),recent_ops:null});
    await p.evaluate(()=>window.detailAttempt);
    assert.ok(await body(p).getByText('Чат Б',{exact:true}).isVisible());
    assert.ok(await body(p).getByText('Журнал недоступен',{exact:true}).isVisible());
    assert.ok(await menu(p).isVisible(),'journal failure must not disable the resource menu');
    assert.equal(await body(p).getByText('Проверка канала А',{exact:true}).count(),0);
    await body(p).getByRole('button',{name:/Повторить/}).click();
    const retry=await next();
    assert.equal(retry.u.pathname,failure.u.pathname);
    await retry.reply({channel:row(-202,'Чат Б','supergroup'),recent_ops:[]});
    await body(p).getByText('Чат Б',{exact:true}).waitFor();
    assert.equal(await body(p).getByText('Журнал ресурса',{exact:true}).count(),0);
    assert.equal(await body(p).getByText('Журнал недоступен',{exact:true}).count(),0);
    assert.equal(await body(p).getByText('Проверка канала А',{exact:true}).count(),0);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: refuse inconsistent detail before displaying controls; retry same resource`,async t=>{
    const {p,next,writes,secondary}=await fixture(t,width);
    await p.evaluate(()=>{window.detailAttempt=openChannel('-101');});
    const first=await next();
    assert.equal(first.u.pathname,'/api/miniapp/channel/-101');
    assert.ok(await menu(p).isHidden());
    await first.reply({channel:row(-202,'Другая карточка','supergroup')});
    await p.evaluate(()=>window.detailAttempt);
    assert.ok(await menu(p).isHidden(),'the mismatched response must not enable the resource menu');
    assert.equal(await body(p).locator('.ui-resource-actions').count(),0);
    assert.equal(await detail(p).getByText('Другая карточка',{exact:true}).count(),0);
    assert.equal(await body(p).getByText(errorText,{exact:true}).count(),1);
    assert.deepEqual(secondary,[]);

    await body(p).getByRole('button',{name:/Повторить/}).click();
    const retry=await next();
    assert.equal(retry.u.pathname,first.u.pathname);
    const same=row(-101,'Нужная карточка');
    delete same.channel_id_text;
    await retry.reply({channel:same});
    await detail(p).locator('.profile-name').getByText('Нужная карточка',{exact:true}).waitFor();
    assert.ok(await menu(p).isVisible());
    assert.ok(await body(p).getByRole('button',{name:/Опубликовать/}).isVisible());
    assert.ok(await body(p).getByRole('button',{name:/Настройки/}).isVisible());
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: missing detail and identity are explicit errors, not empty or stale cards`,async t=>{
    const {p,next,writes,secondary}=await fixture(t,width);
    for (const payload of [{},{channel:{title:'Без идентификатора'}},{channel:row(-101,'Противоречивый ID','channel','-102')}]) {
      await p.evaluate(()=>{window.detailAttempt=openChannel(-101);});
      await (await next()).reply(payload);
      await p.evaluate(()=>window.detailAttempt);
      assert.equal(await body(p).getByText(errorText,{exact:true}).count(),1);
      assert.ok(await menu(p).isHidden());
      assert.equal(await body(p).locator('.ui-resource-actions').count(),0);
    }
    assert.deepEqual(secondary,[]);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: wide exact ID shows its card but never offers rounded-ID actions`,async t=>{
    const {p,next,writes,secondary}=await fixture(t,width);
    const id='-9007199254741011', rounded=Number(id);
    assert.notEqual(String(rounded),id);
    await p.evaluate(id=>{window.wideDetail=openChannel(id);},id);
    await (await next()).reply({channel:row(rounded,'Точный ID','supergroup',id)});
    await p.evaluate(()=>window.wideDetail);
    assert.equal(await detail(p).locator('.profile-name').textContent(),'Точный ID');
    assert.ok(await menu(p).isVisible(),'exact-ID menu must remain available');
    assert.equal(await body(p).locator('.row-val').filter({hasText:id}).count(),1);
    assert.equal(await body(p).locator('[onclick*="'+String(rounded)+'"]').count(),0);
    assert.equal(await body(p).locator('.ui-resource-actions').count(),0);
    assert.deepEqual(secondary,[]);
    await menu(p).click();
    assert.ok(await p.getByText('Копировать ID',{exact:true}).isVisible());
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: already rounded input cannot request another resource`,async t=>{
    const {p,writes}=await fixture(t,width);
    let detailReads=0;
    await p.route('**/api/miniapp/channel/-9007199254741012',async route=>{
      detailReads++;
      return route.fulfill({json:{channel:row(-9007199254741012,'Округлённый источник')}});
    });
    await p.evaluate(()=>openChannel(Number('-9007199254741011')));
    assert.equal(detailReads,0);
    assert.equal(await body(p).getByText(/Не удалось определить точный ID/).count(),1);
    assert.ok(await menu(p).isHidden());
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: denied and late invalid responses never replace the current owned card`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.deniedDetail=openChannel('-103');});
    await (await next()).reply({detail:'Нет доступа к этому ресурсу'},403);
    await p.evaluate(()=>window.deniedDetail);
    assert.ok(await menu(p).isHidden());
    assert.equal(await body(p).locator('.ui-resource-actions').count(),0);
    assert.equal(await body(p).getByRole('button',{name:/Повторить/}).count(),1);

    await p.evaluate(()=>{window.oldDetail=openChannel('-101');});
    const old=await next();
    await p.evaluate(()=>{window.currentDetail=openChannel('-102');});
    const current=await next();
    await current.reply({channel:row(-102,'Текущая группа','supergroup')});
    await p.evaluate(()=>window.currentDetail);
    await old.reply({channel:row(-303,'Опоздавшая карточка')});
    await p.evaluate(()=>window.oldDetail);
    await flush(p);
    assert.ok(await menu(p).isVisible());
    assert.equal(await detail(p).locator('.profile-name').textContent(),'Текущая группа');
    assert.equal(await body(p).getByText(errorText,{exact:true}).count(),0);
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  for (const mode of ['back','replacement','proof','current']) test(`${width}px: primary channel read renews only for its retained opening (${mode})`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.primaryOpening=openChannel('-101');});
    const delayed=await next();
    assert.equal(delayed.u.pathname,'/api/miniapp/channel/-101');
    const renewals=[], replays=[];
    p.on('request',r=>{if(new URL(r.url()).pathname==='/api/miniapp/auth') renewals.push(r.method());});
    await p.route('**/api/miniapp/channel/-101',r=>{
      replays.push(r.request().method());
      return r.fulfill({json:{channel:row(-101,'Подтверждённый канал А')}});
    });
    if(mode==='back') await p.evaluate(()=>back());
    if(mode==='replacement'){
      await p.evaluate(()=>{window.replacementOpening=openChannel('-102');});
      await (await next()).reply({channel:row(-102,'Подтверждённый канал Б')});
      await p.evaluate(()=>window.replacementOpening);
    }
    if(mode==='proof') await p.evaluate(()=>{tg.initData='replaced-primary-proof';});
    await delayed.reply({},401);
    await p.evaluate(()=>window.primaryOpening);
    await flush(p);
    assert.deepEqual(renewals,mode==='current'?['POST']:[]);
    assert.deepEqual(replays,mode==='current'?['GET']:[]);
    assert.deepEqual(writes,[]);
    if(mode==='current') assert.ok(await body(p).getByText('Подтверждённый канал А',{exact:true}).isVisible());
    if(mode==='replacement') assert.ok(await body(p).getByText('Подтверждённый канал Б',{exact:true}).isVisible());
    if(mode==='back') assert.ok(await detail(p).isHidden());
    if(mode==='proof') assert.equal(await body(p).getByText('Подтверждённый канал А',{exact:true}).count(),0);
  });

  test(`${width}px: channel autopost never applies results or retries from another proof`,async t=>{
    const {p,next,writes,secondary}=await fixture(t,width);
    p._autopostHandoff=true;
    const open=async()=>{
      await p.evaluate(()=>{window.cardLoad=openChannel('-10012');});
      const card=await next();
      assert.equal(card.u.pathname,'/api/miniapp/channel/-10012');
      await card.reply({channel:row(-10012,'Тестовый канал')});
      await p.evaluate(()=>window.cardLoad);
      const load=await next();
      assert.equal(load.u.searchParams.get('channel_id'),'-10012');
      await p.getByText('Публикации и оформление',{exact:true}).click();
      return load;
    };
    const first=await open();
    await p.evaluate(()=>{tg.initData='another-synthetic-proof';});
    await first.reply({autoposts:[{id:7,text:'Старая цепочка',repeat_interval_min:60,status:'paused'}]});
    await flush(p);
    const oldReceipt=await p.locator('#chdAutoposts').getByText('Старая цепочка',{exact:true}).count();
    const fresh=await open();
    await fresh.reply({error:'Синтетическая ошибка загрузки'},409);
    const retry=p.locator('#chdAutoposts').getByRole('button',{name:/Повторить/});
    await retry.waitFor({state:'visible'});
    const sent=secondary.length;
    await p.evaluate(()=>{tg.initData='yet-another-synthetic-proof';});
    await retry.click();
    await flush(p);
    assert.deepEqual([oldReceipt,secondary.length-sent,writes],[0,0,[]]);
    const retryable=await open();
    await retryable.reply({error:'Временная ошибка'},409);
    await retry.click();
    const live=await next();
    assert.equal(live.u.searchParams.get('channel_id'),'-10012');
    await live.reply({autoposts:[{id:8,text:'Текущая цепочка',repeat_interval_min:60,status:'paused'}]});
    await p.locator('#chdAutoposts').getByText('Текущая цепочка',{exact:true}).waitFor();
    const covered=await open();
    await p.evaluate(()=>push('s-opdetail'));
    await covered.reply({autoposts:[{id:9,text:'Цепочка под соседним экраном',repeat_interval_min:60,status:'paused'}]});
    await flush(p);
    await p.evaluate(()=>back());
    await p.locator('#chdAutoposts').getByText('Цепочка под соседним экраном',{exact:true}).waitFor();
    const unauthorized=await open(), auth=[];
    p.on('request', r=>{if (new URL(r.url()).pathname==='/api/miniapp/auth') auth.push(r.method());});
    await p.evaluate(()=>{tg.initData='fourth-synthetic-proof';});
    await unauthorized.reply({},401);
    await flush(p);
    assert.deepEqual(auth,[]);
    assert.deepEqual(writes,[]);
  });
}
for (const width of [320,390]) for (const scenario of ['rival after queued result','rival before queued result','same card reopened','new catalogue selection','same catalogue','same origin','another dialog','new session']) {
  test(`${width}px: deferred channel reply only refreshes its own view (${scenario})`,async t=>{
    const {p,next,writes,requests}=await fixture(t,width);
    async function openList(){
      await p.evaluate(()=>{window.testList=openChannels();});
      await (await next()).reply([row(-7,'Первый ресурс'),row(-8,'Второй ресурс')]);
      await p.evaluate(()=>window.testList);
    }
    async function card(id,title){
      await p.evaluate(id=>{window.testCard=openChannel(id);},id);
      await (await next()).reply({channel:row(Number(id),title)});
      await p.evaluate(()=>window.testCard);
      assert.equal(await detail(p).locator('#chd-name').textContent(),title);
    }
    await openList();
    const isList=['new catalogue selection','same catalogue'].includes(scenario);
    if(!isList)await card('-7','Первый ресурс');
    await p.evaluate(()=>{
      // Сначала подтягиваем куски, в которых живут эти функции: иначе
      // объявление из куска затрёт подмену при первом же вызове, и проверка
      // будет зависеть от того, как сложились куски, а не от поведения.
      ['askConfirm','_cmSubmit','pollOpResult','runChLeave'].forEach(n=>window.__lzWarm(n));
      askConfirm=async()=>true;
      _cmSubmit=()=>new Promise(resolve=>{window.resolveTestReceipt=resolve;});
      pollOpResult=(id,label,done)=>{window.testDone=done;};
      window.testLeave=runChLeave([-7]);
    });
    await p.waitForFunction(()=>typeof window.resolveTestReceipt==='function');
    const resolve=()=>p.evaluate(()=>{window.resolveTestReceipt({op_id:31});return window.testLeave;});
    if(scenario!=='rival before queued result')await resolve();
    if(scenario.startsWith('rival')){
      await p.evaluate(()=>back());
      await card('-8','Второй ресурс');
    }else if(scenario==='same card reopened'){
      await p.evaluate(()=>back());
      await card('-7','Первый ресурс');
    }else if(scenario==='new catalogue selection'){
      await p.evaluate(()=>{toggleChSelMode();toggleChSel(-8,{stopPropagation(){}});});
      assert.ok(await p.evaluate(()=>CH_SEL.has(-8)));
    }else if(scenario==='another dialog'){
      await p.evaluate(()=>{
        const d=document.createElement('dialog');d.id='testLaterDialog';document.body.append(d);d.showModal();
      });
    }
    if(scenario==='new session')await p.evaluate(()=>{TK='different-offline-session';});
    if(scenario==='rival before queued result')await resolve();
    await p.evaluate(()=>window.testDone());
    if(scenario==='same origin'||scenario==='same catalogue'){
      await (await next()).reply([row(-8,'Второй ресурс')]);
      assert.ok(await p.locator('#s-channels').isVisible());
      assert.equal(await detail(p).isVisible(),false);
    }else{
      await flush(p);
      if(isList)assert.ok(await p.evaluate(()=>CH_SEL.has(-8)));
      else assert.ok(await detail(p).isVisible());
      if(scenario.startsWith('rival'))assert.equal(await detail(p).locator('#chd-name').textContent(),'Второй ресурс');
      if(scenario==='another dialog')assert.ok(await p.locator('#testLaterDialog').isVisible());
      assert.deepEqual(requests,[]);
    }
    assert.deepEqual(writes,[]);
  });
}
for(const width of [320,390])test(`${width}px: recovery catalogue retries the failed page without losing loaded rows`,async t=>{
  const {p,writes}=await fixture(t,width);
  const held=[];
  await p.route('**/api/miniapp/channels/removed?**',async r=>{
    assert.equal(r.request().method(),'GET');
    const q=new URL(r.request().url()).searchParams;
    await new Promise(resolve=>held.push({q,reply:async (status,json)=>{
      await r.fulfill({status,json});resolve();
    }}));
  });
  const next=async()=>{
    for(let i=0;i<150&&!held.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(held.length);
    return held.shift();
  };
  async function open(scope=''){
    await p.evaluate(id=>{window.removedFinish=openRemovedChannels(id);},scope);
    return next();
  }
  const dialog=p.locator('#mo-removed-channels'), list=dialog.locator('#rmChList');
  const alpha=list.getByText('Сохранённый канал',{exact:true});
  const more=list.getByRole('button',{name:/Показать ещё/});
  const first=await open();
  assert.equal(first.q.get('offset'),'0');
  await first.reply(500,{error:'Временный отказ'});
  const retry=list.getByRole('button',{name:/Повторить/});
  await retry.click();
  const again=await next();
  assert.equal(again.q.get('offset'),'0');
  await again.reply(200,{channels:[{channel_id_text:'-10000000000001',title:'Сохранённый канал'}],total:3});
  await alpha.waitFor();
  const restore=list.locator('[data-restore-channel="-10000000000001"]');
  const original=await restore.elementHandle();
  await more.focus();
  await more.press('Enter');
  const failedNext=await next();
  assert.equal(failedNext.q.get('offset'),'1');
  // Pending request keeps keyboard focus without allowing repeat activation.
  const busy = list.locator('[data-rmch-footer] button');
  assert.equal(await busy.getAttribute('aria-disabled'),'true');
  assert.equal(await busy.evaluate(e=>e===document.activeElement),true);
  await busy.press('Enter');
  await busy.evaluate(e=>e.click());
  await flush(p);
  assert.deepEqual(held,[]);
  await failedNext.reply(500,{error:'Следующая страница недоступна'});
  await retry.waitFor();
  assert.ok(await alpha.isVisible());
  assert.equal(await original.evaluate(e=>e.isConnected),true);
  assert.equal(await retry.evaluate(e=>e===document.activeElement),true);
  const previousRetry=await retry.elementHandle();
  await retry.press('Enter');
  const malformed=await next();
  assert.equal(malformed.q.get('offset'),'1');
  await restore.focus();
  await malformed.reply(200,{ok:true});
  await p.waitForFunction(e=>!e.isConnected,previousRetry);
  assert.ok(await alpha.isVisible());
  assert.equal(await restore.evaluate(e=>e===document.activeElement),true);
  await retry.focus();
  await retry.press('Enter');
  const retried=await next();
  assert.equal(retried.q.get('offset'),'1');
  await retried.reply(200,{channels:[{channel_id_text:'-2',title:'Следующий канал'}],total:3});
  await list.getByText('Следующий канал',{exact:true}).waitFor();
  assert.ok(await alpha.isVisible());
  assert.equal(await original.evaluate(e=>e.isConnected),true);
  assert.equal(await more.evaluate(e=>e===document.activeElement),true);

  await more.click();const old=await next();
  assert.equal(old.q.get('offset'),'2');
  await dialog.getByRole('button',{name:'Закрыть',exact:true}).click();
  const scope='9007199254740993';
  const current=await open(scope);
  assert.equal(current.q.get('channel_id'),scope);
  assert.equal(current.q.get('offset'),'0');
  await current.reply(200,{channels:[{channel_id_text:scope,title:'Карточка восстановления'}],total:1});
  await list.getByText('Карточка восстановления',{exact:true}).waitFor();
  await old.reply(500,{error:'Запоздалый сбой'});
  await flush(p);
  assert.equal(await list.getByText(/Запоздалый сбой/).count(),0);
  assert.ok(await list.locator('[data-restore-channel="'+scope+'"]').isVisible());
  assert.equal(await alpha.count(),0);
  const staleAuth=await open();
  await p.evaluate(()=>{tg.initData='fixture-rotated-owner-proof';});
  await staleAuth.reply(200,{channels:[{channel_id_text:'-99',title:'Запоздалый старый сеанс'}],total:1});
  await list.getByText(/Сеанс изменился/).waitFor();
  assert.equal(await list.getByText(/Запоздалый старый сеанс/).count(),0);
  assert.deepEqual(writes,[]);
});

async function showHistoryCard(context,id,title,track=false) {
  const {p,next}=context;
  await p.evaluate(id=>{window.historyCardPending=openChannel(id);},id);
  const card=await next();
  assert.equal(card.u.pathname,'/api/miniapp/channel/'+id);
  await card.reply({channel:row(Number(id),title)});
  await p.evaluate(()=>window.historyCardPending);
  if(track)await p.evaluate(()=>{
    const load=loadChNames;
    window.loadChNames=function(state){
      const pending=load(state);
      window.historyReadPending=pending;
      return pending;
    };
  });
}
const openNames=p=>p.locator('#chd-body summary').filter({hasText:'История названий'}).click();
const nameEntry=(id,title)=>({id,old_title:title,new_title:'Новое название',source:'manual',
  created_at:'2026-12-20T00:00:00Z',reverted_at:'2026-12-20T00:01:00Z'});

for(const width of [320,390]){
  for(const exit of ['back','replacement','changed-proof']){
    test(`${width}px history: late 401 does not renew a retired channel read (${exit})`,async t=>{
      const context=await fixture(t,width), {p,next,requests,writes,authCalls}=context;
      p._historyHandoff=true;
      await showHistoryCard(context,'-101','Канал A',true);
      await openNames(p);
      const old=await next(), before=authCalls();
      await p.evaluate(()=>{window.oldHistoryRead=window.historyReadPending;});
      assert.equal(old.u.pathname,'/api/miniapp/channel/-101/identity_history');
      assert.equal(old.u.searchParams.get('offset'),'0');
      if(exit==='back') {
        await p.evaluate(()=>back());
        await detail(p).waitFor({state:'hidden'});
      } else if(exit==='replacement') {
        await showHistoryCard(context,'-102','Канал B');
        await openNames(p);
        const current=await next();
        await current.reply({items:[nameEntry(22,'История B')],total:1});
        await p.evaluate(()=>window.historyReadPending);
        await p.locator('#chdNames').getByText(/История B/).waitFor();
      } else {
        await p.evaluate(()=>{tg.initData='different-owner-proof';});
      }
      const auth=p.waitForRequest(r=>new URL(r.url()).pathname==='/api/miniapp/auth').then(()=>false,()=>null);
      const finished=p.evaluate(()=>window.oldHistoryRead).then(()=>true);
      await old.reply({error:'Unauthorized'},401);
      assert.equal(await Promise.race([auth,finished]),true,'retired read must settle without auth');
      assert.equal(authCalls(),before);
      assert.deepEqual(requests,[]);
      assert.deepEqual(writes,[]);
      if(exit==='replacement')await p.locator('#chdNames').getByText(/История B/).waitFor();
    });
  }

  test(`${width}px history: current proof renews the exact next page and a covered card retains it`,async t=>{
    const context=await fixture(t,width), {p,next,requests,writes,authCalls}=context;
    p._historyHandoff=true;
    await showHistoryCard(context,'-101','Канал A',true);
    await openNames(p);
    const first=await next();
    await first.reply({items:[nameEntry(21,'Первая запись')],total:2});
    await p.evaluate(()=>window.historyReadPending);
    const box=p.locator('#chdNames');
    await box.locator('button[data-history-action="page"]').click();
    const failed=await next();
    assert.equal(failed.u.searchParams.get('offset'),'1');
    await failed.reply({error:'История временно недоступна'},403);
    await p.evaluate(()=>window.historyReadPending);
    await box.getByText(/Первая запись/).waitFor();
    await box.getByRole('button',{name:'Повторить'}).click();
    const old=await next(), before=authCalls();
    assert.equal(old.u.href,failed.u.href);
    assert.equal(old.auth,'Bearer offline-owner');
    await p.evaluate(()=>push('s-channels'));
    await old.reply({error:'Unauthorized'},401);
    const renewed=await next();
    assert.equal(renewed.u.href,old.u.href);
    assert.equal(renewed.auth,'Bearer offline-renewed');
    await renewed.reply({items:[nameEntry(22,'Вторая запись')],total:2});
    await p.evaluate(()=>window.historyReadPending);
    await p.evaluate(()=>back());
    await box.getByText(/Первая запись/).waitFor();
    await box.getByText(/Вторая запись/).waitFor();
    assert.equal(authCalls(),before+1);
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
  });
}
