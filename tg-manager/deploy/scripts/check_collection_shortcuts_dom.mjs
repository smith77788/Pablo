// Offline Chromium checks of the production-lazy build using synthetic owner timing.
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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'collection-shortcuts-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.COLLECTION_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
const literalName = 'Студия <i>Север</i> &amp; Ко';
const namedAccount = {id:811,first_name:literalName,is_active:true,acc_status:'active'};
const namedBot = {id:812,bot_id:812,first_name:literalName,is_active:true,is_owned:true};
const relayName = 'Клиент <i>Восток</i> &amp; Партнёры';
const namedChannel = {channel_id:-100813,title:literalName,type:'channel',role:'owner'};
async function fixture(t,width,names=false) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[];
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-owner'}});
    if(names) {
      if(route==='/api/miniapp/accounts') return r.fulfill({json:{accounts:[namedAccount],page:{offset:0,limit:100,filtered_total:1,has_more:false}}});
      if(route==='/api/miniapp/bots') return r.fulfill({json:{bots:[namedBot],total:1}});
      if(route==='/api/miniapp/channels') return r.fulfill({json:{channels:[namedChannel],total:1}});
      if(route==='/api/miniapp/account/811') return r.fulfill({json:{account:namedAccount}});
      if(route==='/api/miniapp/bot/812') return r.fulfill({json:{bot:namedBot}});
      if(route==='/api/miniapp/bot/812/relay/sessions') return r.fulfill({json:{
        sessions:[{id:814,name:relayName,messages_count:0}],total:1,
      }});
      if(route==='/api/miniapp/relay/session/814/messages') return r.fulfill({json:{messages:[],total:0}});
      if(route==='/api/miniapp/channel/-100813') return r.fulfill({json:{channel:namedChannel}});
    }
    const detail = /^\/api\/miniapp\/bot\/(711|712|713)$/.exec(route);
    if (detail) {
      const id = Number(detail[1]);
      return r.fulfill({json:{ok:true,bot:{id,bot_id:id,username:'fixture_bot',is_active:id!==713,is_owned:id!==712},
        active_subscribers:0,total_subscribers:0,active_funnels:0,auto_replies:0}});
    }
    if(route.startsWith('/api/')) {
      if(req.method()!=='GET') writes.push(route);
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
  return {p,writes};
}

for (const width of [320,390]) test(`${width}px: safe catalog and profile paths stay visible`,async t=>{
  const {p,writes}=await fixture(t,width);
  const shown = id=>p.waitForFunction(id=>document.querySelector('.screen.show')?.id===id,id,{timeout:5000});
  await p.evaluate(()=>openChannels());
  await shown('s-channels');
  // Rare catalogue actions moved to the existing «Ещё» menu.
  const more=()=>p.getByRole('button',{name:'Ещё действия с каналами'}).click();
  const channels=p.getByRole('dialog',{name:'Ещё по каналам'});
  await more();
  await channels.getByRole('button',{name:/Импорт каталога/}).click();
  const picker=p.getByRole('dialog',{name:'Импорт в каталог'});
  await picker.getByRole('button',{name:/Каналы/}).waitFor();
  await picker.getByRole('button',{name:/Группы/}).waitFor();
  await picker.getByRole('button',{name:'Отмена'}).click();
  await more();
  await channels.getByRole('button',{name:/Обновить данные/}).waitFor();
  await channels.getByRole('button',{name:/Удалённые и недоступные/}).click();
  await p.locator('#mo-removed-channels.show').waitFor();
  await p.evaluate(()=>closeModal('mo-removed-channels'));
  await p.evaluate(()=>goTab('accounts'));
  await shown('s-accounts');
  const accounts=p.getByRole('group',{name:'Переходы по аккаунтам'});
  assert.ok((await accounts.getByRole('button',{name:'Диагностика флота'}).boundingBox()).height>=44);
  await accounts.getByRole('button',{name:'Оформление профилей'}).click();
  await shown('s-profilesetter');
  await p.evaluate(()=>goTab('bots'));
  await shown('s-bots');
  await p.waitForFunction(()=>document.getElementById('botTools').style.display==='none');
  const bots=p.getByRole('group',{name:'Переходы по ботам'});
  await bots.getByRole('button',{name:'Найденные боты'}).click();
  await shown('s-foundbots');
  await p.evaluate(()=>back());
  await shown('s-bots');
  await bots.getByRole('button',{name:'Сеть ботов'}).click();
  await shown('s-network');
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.equal(writes.some(s=>/reclassify|import|cleanup/.test(s)),false,'Navigation must not auto-submit a catalog mutation');
});

test('bot profile and Telegram settings only on a currently owned, active bot',async t=>{
  const {p}=await fixture(t,320);
  const actions=p.getByRole('group',{name:'Основные действия бота'});
  for (const id of [711,712,713]) {
    await p.evaluate(id=>openBot(id),id);
    await actions.waitFor({timeout:7000});
    assert.equal(await actions.getByRole('button',{name:/Профиль бота/}).count(),id===711?1:0);
    assert.equal(await actions.getByRole('button',{name:/Настройки Telegram/}).count(),id===711?1:0);
    await p.evaluate(()=>back());
  }
});

// Ordinary formatting characters only, to show how legitimate names render.
for(const width of [320,390]) for(const kind of ['accounts','bots','channels']) {
  test(`${width}px: ${kind} detail title preserves the literal display name`,async t=>{
    const {p,writes}=await fixture(t,width,true);
    const headerId={accounts:'acd-name',bots:'bd-name',channels:'chd-name'}[kind];
    await p.evaluate(async kind=>{
      if(kind==='accounts') {goTab('accounts'); await reloadAccounts();}
      if(kind==='bots') {goTab('bots'); await loadBots();}
      if(kind==='channels') await openChannels();
    },kind);
    const list=p.locator({accounts:'#accList',bots:'#botList',channels:'#chList'}[kind]);
    await list.getByText(literalName,{exact:true}).first().waitFor();
    const resource=list.getByText(literalName,{exact:true}).first();
    await resource.click();
    const title=p.locator('.screen.show #'+headerId);
    await title.waitFor();
    assert.equal(await title.textContent(),literalName);
    assert.equal(await title.locator('i').count(),0);
    assert.equal(writes.some(s=>/\/account\/811|\/bot\/812|\/channel\/-100813/.test(s)),false);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await p.evaluate(()=>back());
    await list.waitFor();
  });
}

test('bot subpage titles keep literal bot and subscriber tag names',async t=>{
  const {p}=await fixture(t,390,true);
  await p.evaluate(async()=>{goTab('bots'); await loadBots();});
  await p.locator('#botList').getByText(literalName,{exact:true}).first().click();
  await p.locator('#bd-body button[onclick^="openBotStats("]').waitFor();
  for(const [id,open,expected] of [
    ['bstats-title',()=>p.locator('#bd-body button[onclick^="openBotStats("]').click(),'📊 '+literalName],
    ['bf-name',()=>p.evaluate(()=>openBotFunnels(CUR_BOT.id,CUR_BOT.name)),'Воронки · '+literalName],
    ['bs-name',()=>p.evaluate(()=>openBotSubs(CUR_BOT.id,CUR_BOT.name,'Редакция <i>А</i>')),'#Редакция <i>А</i> · '+literalName],
  ]) {
    await open();
    const title=p.locator('.screen.show #'+id);
    await title.waitFor();
    // The stats shortcut may replace its decorative emoji with an icon.
    assert.equal((await title.textContent()).trim().replace(/^📊\s*/,''),expected.trim().replace(/^📊\s*/,''));
    assert.equal(await title.locator('i').count(),0);
    await p.evaluate(()=>back());
    await p.locator('#s-botdetail.show').waitFor();
  }
});

for(const width of [320,390]) for(const [id, handler, prefix] of [
  ['ar-name','openArScreen','Авто-ответы · '],
  ['aud-name','openAudience','Аудитория · '],
  ['sch-name','openSchedule','Расписание · '],
  ['relay-title','openRelay','Входящие · '],
  ['relaymsgs-title','openRelay',''],
]) {
  test(`${width}px: ${id} displays the original name as text`,async t=>{
    const {p,writes}=await fixture(t,width,true);
    await p.evaluate(async()=>{goTab('bots'); await loadBots();});
    await p.locator('#botList').getByText(literalName,{exact:true}).first().click();
    const button=p.locator('#bd-body button[onclick^="'+handler+'("]');
    await button.waitFor({state:'attached'});
    await button.evaluate(el=>{ const details=el.closest('details'); if(details) details.open=true; });
    await button.click();
    const thread=id==='relaymsgs-title';
    if(thread) await p.locator('#relayList').getByText(relayName,{exact:true}).click();
    const title=p.locator('.screen.show #'+id);
    await title.waitFor();
    assert.equal((await title.textContent()).trim().replace(/^💬\s*/,''),prefix+(thread?relayName:literalName));
    assert.equal(await title.locator('i').count(),0);
    assert.equal(writes.some(s=>/\/api\/miniapp\/(bot\/812|relay\/session\/814)/.test(s)),false);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await p.evaluate(()=>back());
    await p.locator(thread?'#s-relay.show':'#s-botdetail.show').waitFor();
  });
}
