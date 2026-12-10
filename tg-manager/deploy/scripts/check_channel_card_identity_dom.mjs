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
  const writes=[], auth=[];
  const requests=[], secondary=[];
  const next = async () => {
    for(let i=0; i<200 && !requests.length; i++) await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected a catalogue request');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth'){auth.push(req.method());return r.fulfill({json:{token:'offline-owner'}}); }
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
  return {p,writes,next,requests,secondary,auth};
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
  test(`${width}px: replaced channel read never renews or replays its late 401`, async t => {
    const {p,next,auth,requests,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.previousChannel=openChannel('44');});
    const old=await next();
    await p.evaluate(()=>{window.currentChannel=openChannel('45');});
    const fresh=await next();
    await fresh.reply({channel:row(45,'Текущий канал')});
    await p.evaluate(()=>window.currentChannel);
    const starting=auth.length;
    await old.reply({},401);
    await p.evaluate(()=>Promise.race([window.previousChannel,new Promise(r=>setTimeout(r,1200))]));
    try {
      assert.equal(auth.length,starting,'replaced card must not start reauthentication');
      assert.deepEqual(requests,[]);
      assert.ok(await body(p).getByText('Текущий канал',{exact:true}).isVisible());
      assert.deepEqual(writes,[]);
    } finally {
      await Promise.all(requests.splice(0).map(r=>r.reply({channel:row(44,'Старый канал')})));
    }
  });

  test(`${width}px: current visible channel keeps recovery after its 401`, async t => {
    const {p,next,auth,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.currentChannel=openChannel('45');});
    const fresh=await next(), starting=auth.length;
    await fresh.reply({},401);
    const retry=await next();
    assert.equal(retry.u.pathname,'/api/miniapp/channel/45');
    await retry.reply({channel:row(45,'Восстановленный канал')});
    await p.evaluate(()=>window.currentChannel);
    assert.equal(auth.length,starting+1);
    assert.ok(await body(p).getByText('Восстановленный канал',{exact:true}).isVisible());
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  test(`${width}px: leaving channel detail stops renewal even without opening another channel`, async t => {
    const {p,next,auth,requests,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.leftChannel=openChannel('44');});
    const old=await next(), starting=auth.length;
    await p.evaluate(()=>back());
    assert.ok(await detail(p).isHidden());
    await old.reply({},401);
    await p.evaluate(()=>Promise.race([window.leftChannel,new Promise(r=>setTimeout(r,1200))]));
    try {
      assert.equal(auth.length,starting,'hidden card must not renew authentication');
      assert.deepEqual(requests,[]);
      assert.ok(await detail(p).isHidden());
      assert.deepEqual(writes,[]);
    } finally {
      await Promise.all(requests.splice(0).map(r=>r.reply({channel:row(44,'Скрытый канал')})));
    }
    // An explicit return to the same ID is a new read.
    await p.evaluate(()=>{window.reopenedChannel=openChannel('44');});
    const current=await next();
    assert.equal(current.u.pathname,'/api/miniapp/channel/44');
    await current.reply({channel:row(44,'Снова открытый канал')});
    await p.evaluate(()=>window.reopenedChannel);
    assert.ok(await body(p).getByText('Снова открытый канал',{exact:true}).isVisible());
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  test(`${width}px: covered channel settles offline then Back reloads exact card`, async t => {
    const {p,next,auth,writes,requests}=await fixture(t,width);
    await p.evaluate(()=>{window.coveredChannel=openChannel('44');});
    const first=await next(), starting=auth.length;
    await p.evaluate(()=>push('s-bots'));
    assert.ok(await detail(p).isHidden());
    await first.reply({},401);
    await p.evaluate(()=>window.coveredChannel);
    assert.equal(auth.length,starting);
    assert.deepEqual(requests,[]);
    await p.evaluate(()=>back());
    const resume=await next();
    assert.equal(resume.u.pathname,'/api/miniapp/channel/44');
    await resume.reply({channel:row(44,'Карточка после возврата')});
    await body(p).getByText('Карточка после возврата',{exact:true}).waitFor();
    assert.equal(auth.length,starting);
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  test(`${width}px: covered channel is not replayed after owner scope changes`, async t => {
    const {p,next,auth,writes,requests}=await fixture(t,width);
    await p.evaluate(()=>{window.coveredChannel=openChannel('44');});
    const first=await next(), starting=auth.length;
    await p.evaluate(()=>{ push('s-bots'); TK='new-synthetic-owner'; });
    await first.reply({channel:row(44,'Ответ старого сеанса')});
    await p.evaluate(()=>window.coveredChannel);
    await p.evaluate(()=>back());
    await body(p).getByText(/Сеанс изменился/).waitFor();
    assert.equal(await body(p).getByText('Ответ старого сеанса',{exact:true}).count(),0);
    assert.deepEqual(requests,[]);
    assert.equal(auth.length,starting);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: Back before the covered read settles keeps that pending read only`, async t => {
    const {p,next,auth,writes,requests}=await fixture(t,width);
    await p.evaluate(()=>{window.coveredChannel=openChannel('44');});
    const first=await next(), starting=auth.length;
    await p.evaluate(()=>{ push('s-bots'); back(); });
    await first.reply({channel:row(44,'Первоначальный запрос')});
    await p.evaluate(()=>window.coveredChannel);
    await body(p).getByText('Первоначальный запрос',{exact:true}).waitFor();
    assert.deepEqual(requests,[]);
    assert.equal(auth.length,starting);
    assert.deepEqual(writes,[]);
  });
}

for (const width of [320,390]) {
  test(`${width}px: already-rendered channel survives same-session Back but not a scope change`, async t => {
    const {p,next,auth,writes,requests}=await fixture(t,width);
    await p.evaluate(()=>{window.renderedChannel=openChannel('44');});
    await (await next()).reply({channel:row(44,'Частная тестовая карточка')});
    await p.evaluate(()=>window.renderedChannel);
    await body(p).getByText('Частная тестовая карточка',{exact:true}).waitFor();
    assert.ok(await menu(p).isVisible());
    const actions=p.locator('#resourceActions');
    await menu(p).click();
    assert.match(await actions.locator('h2').textContent(),/Частная тестовая карточка/);
    const oldButton=await actions.locator('#resourceActionsPrimary button, #resourceActionsSecondary button').first().elementHandle();
    await p.evaluate(()=>back()); // close the dialog, not the card
    const before=auth.length;
    await p.evaluate(()=>{push('s-bots');back();});
    assert.ok(await body(p).getByText('Частная тестовая карточка',{exact:true}).isVisible());
    assert.ok(await menu(p).isVisible());
    await p.evaluate(()=>{push('s-accdialogs');TK='new-synthetic-owner';back();});
    await flush(p);
    assert.doesNotMatch(await detail(p).textContent(),/Частная тестовая карточка/);
    assert.match(await body(p).textContent(),/Сеанс изменился/);
    assert.ok(await menu(p).isHidden());
    await menu(p).evaluate(el=>el.click());
    assert.equal(await p.locator('#resourceActions[open]').count(),0);
    assert.doesNotMatch(await actions.textContent(),/Частная тестовая карточка/);
    assert.equal(await oldButton.evaluate(button=>button.isConnected),false);
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
    assert.equal(auth.length,before);
  });
}
