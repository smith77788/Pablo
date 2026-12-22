// Exercise the actual lazy bot card in Chromium with only synthetic replies.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const out = fs.mkdtempSync(path.join(os.tmpdir(), 'bot-layout-'));
const defs = ['bot_active_subscribers', 'bot_total_subscribers', 'bot_active_funnels', 'bot_auto_replies'];
const layoutPath = '/api/miniapp/module-layout/bot_detail_kpis';
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', out]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320, 390]) {
    const page = await browser.newPage({viewport:{width,height:780}, isMobile:true, hasTouch:true, serviceWorkers:'block'});
    page.setDefaultTimeout(5500);
    const errors=[], writes=[], unexpectedWrites=[];
    page.on('pageerror', err=>errors.push(err.message));
    let saved={revision:0,blocks:defs}, reads=0, cards=0, auths=0, holdRead=false, heldStatus=401, unavailable=false, release, settled;
    const usernameWrites=[];
    let releaseUsername, usernameSettled;
    await page.addInitScript(() => {
      if(window!==window.top) return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      window.fixtureWA={initData:'fixture-layout-bot',initDataUnsafe:{user:{id:1}},colorScheme:'dark',
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:window.fixtureWA}),set:noop});
    });
    await page.route('**/*', async route=>{
      const req=route.request(), u=new URL(req.url()), p=u.pathname;
      if(p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if(u.hostname!=='bot-layout.invalid') return route.abort();
      if(p==='/api/miniapp/auth') {
        auths++;
        return route.fulfill({json:{token:'fixture-token',user_id:1}});
      }
      if(p===layoutPath) {
        assert.equal(req.headers().authorization, 'Bearer fixture-token');
        if(req.method()==='GET') {
          reads++;
          if(holdRead) {
            holdRead=false;
            await new Promise(resolve=>{release=resolve;});
            try {return await route.fulfill({status:heldStatus,json:{error:'held fixture'}});}
            finally {settled?.();}
          }
          if (unavailable) return route.fulfill({status:503,json:{error:'connection unavailable'}});
          return route.fulfill({json:saved});
        }
        assert.equal(req.method(),'PUT');
        const body=req.postDataJSON();
        writes.push(body);
        assert.equal(body.revision,saved.revision);
        saved={revision:saved.revision+1,blocks:body.blocks??defs};
        return route.fulfill({json:saved});
      }
      if(p==='/api/miniapp/bot/45/extra_username') {
        assert.equal(req.method(),'PUT');
        const {username}=req.postDataJSON();
        usernameWrites.push({username});
        if (username==='retiredapp'||username==='previousapp') {
          await new Promise(resolve=>{releaseUsername=resolve;});
          try {return await route.fulfill({json:{extra_username:username,verified:true}});}
          finally {usernameSettled?.();}
        }
        return route.fulfill({json:{extra_username:username,verified:true}});
      }
      if(/^\/api\/miniapp\/bot\/45$/.test(p)) {
        cards++;
        return route.fulfill({json:{bot:{bot_id:45,bot_id_text:'45',username:'fixturebot',first_name:'Fixture',
          is_active:false,is_owned:true},active_subscribers:23,total_subscribers:47,active_funnels:2,auto_replies:1}});
      }
      if(p.startsWith('/api/')) {
        if(req.method()!=='GET' && !['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(p))
          unexpectedWrites.push([p,req.method()]);
        return route.fulfill({json:{ok:true,rows:[],items:[],total:0}});
      }
      const file=path.resolve(out,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:({'.html':'text/html','.js':'application/javascript','.css':'text/css'})[path.extname(file)]});
    });
    await page.goto('https://bot-layout.invalid/miniapp/');
    await page.waitForFunction(()=>window.__appBooted===true);
    const screen=page.locator('#s-botdetail'), editor=screen.locator('[data-bot-kpi-editor]');
    const launch=editor.getByRole('button',{name:'Настроить показатели',exact:true});
    const pane=screen.locator('[data-bot-kpi-blocks]');
    const visible=()=>pane.locator('[data-layout-block]:not([hidden])').evaluateAll(ns=>ns.map(n=>n.dataset.layoutBlock));
    const click=name=>editor.getByRole('button',{name,exact:true}).tap();
    const open=()=>page.evaluate(()=>openBot(45));
    const ready=()=>launch.and(page.locator('button:enabled')).waitFor();
    const actions=screen.getByRole('group',{name:'Основные действия бота'}).getByRole('button');
    await open();
    await ready();
    assert.deepEqual(await visible(),defs);
    const fixed=await actions.allTextContents();
    assert.ok(fixed.length>=2);
    await pane.evaluate(el=>{window.oldKpiNodes=[...el.children];});
    await launch.tap();
    await click('Убрать: Активные подписчики');
    assert.deepEqual(await visible(),defs.slice(1));
    // Navigate as a child view, then real Back: same card, unsaved preview retired.
    await page.evaluate(()=>{push('s-botnote');});
    await page.evaluate(()=>back());
    await ready();
    assert.deepEqual(await visible(),defs);
    assert.deepEqual(writes,[]);
    assert.equal(cards,1);
    assert.equal(await pane.evaluate(el=>[...el.children].every(n=>window.oldKpiNodes.includes(n))),true);
    await launch.tap();
    await click('Выше: Все подписчики');
    await click('Убрать: Автоответы');
    await click('Сохранить');
    await ready();
    assert.deepEqual(await visible(),[defs[1],defs[0],defs[2]]);
    assert.equal(writes.length,1);
    // Existing settings success redraws this card and reloads only preferences;
    // the username receipt below is strictly an intercepted local fixture.
    const beforeRedraw=reads;
    await page.evaluate(()=>openBotExtraUsername(45));
    await page.locator('#beuInput').fill('fixtureapp');
    await page.locator('#beuBtn').tap();
    await screen.getByText('также @fixtureapp ✓',{exact:true}).waitFor();
    await ready();
    assert.equal(reads,beforeRedraw+1);
    assert.equal(cards,1);
    assert.deepEqual(usernameWrites,[{username:'fixtureapp'}]);
    assert.deepEqual(await visible(),[defs[1],defs[0],defs[2]]);
    await page.evaluate(()=>openBotExtraUsername(45));
    await page.locator('#beuInput').fill('previousapp');
    await page.locator('#beuBtn').tap();
    for(let i=0; !releaseUsername && i<80;i++) await new Promise(w=>setTimeout(w,25));
    assert.ok(releaseUsername,'old modal response was not held');
    await page.evaluate(()=>{closeModal('mo-bot-extra-un');openBotExtraUsername(45);});
    await page.locator('#beuInput').fill('newdraftapp');
    await page.locator('#beuBtn').tap();
    assert.match(await page.locator('#beuErr').innerText(),/ещё не подтверждено/);
    assert.equal(usernameWrites.length,2);
    const oldModalComplete=new Promise(resolve=>{usernameSettled=resolve;});
    releaseUsername();
    releaseUsername=null;
    await oldModalComplete;
    await page.waitForTimeout(100);
    assert.equal(await page.locator('#beuInput').inputValue(),'newdraftapp');
    assert.equal(await page.locator('#beuInput').isVisible(),true);
    assert.equal(reads,beforeRedraw+1,'closed username modal remounted the KPI list');
    await page.evaluate(()=>closeModal('mo-bot-extra-un'));
    // The same ID can replace its singleton DOM without incrementing STACK_REV.
    holdRead=true;
    await open();
    for(let i=0; !release && i<80;i++) await new Promise(w=>setTimeout(w,25));
    assert.ok(release,'baseline read was not held');
    const authsBefore=auths, readsBefore=reads;
    await open();
    await ready();
    const oldComplete=new Promise(resolve=>{settled=resolve;});
    release();
    await oldComplete;
    await page.waitForTimeout(100);
    assert.equal(auths,authsBefore,'retired 401 started auth');
    assert.equal(reads,readsBefore+1,'retired read was replayed');
    assert.deepEqual(await visible(),[defs[1],defs[0],defs[2]]);
    assert.deepEqual(await actions.allTextContents(),fixed);
    await page.evaluate(()=>openBotExtraUsername(45));
    await page.locator('#beuInput').fill('retiredapp');
    await page.locator('#beuBtn').tap();
    for(let i=0; !releaseUsername && i<80;i++) await new Promise(w=>setTimeout(w,25));
    assert.ok(releaseUsername,'username response was not held');
    await open();
    await ready();
    const beforeOldUsername=reads;
    const usernameComplete=new Promise(resolve=>{usernameSettled=resolve;});
    releaseUsername();
    await usernameComplete;
    await page.waitForTimeout(100);
    assert.equal(reads,beforeOldUsername,'old username receipt remounted the new bot card');
    assert.equal(await screen.getByText('также @retiredapp ✓',{exact:true}).count(),0);
    await launch.tap();
    await click('Сбросить');
    await ready();
    assert.deepEqual(await visible(),defs);
    assert.deepEqual(writes.at(-1),{revision:1,blocks:null});
    // Hiding all metrics is supported and does not hide other card actions.
    await launch.tap();
    for (const name of ['Активные подписчики','Все подписчики','Активные воронки','Автоответы'])
      await click('Убрать: '+name);
    await click('Сохранить');
    await ready();
    assert.equal(await pane.isVisible(),false);
    assert.deepEqual(await actions.allTextContents(),fixed);
    assert.equal(await actions.first().isVisible(),true);
    // A return to the same card must not replace a confirmed empty layout with defaults.
    // Re-enable editing only once the new read confirms the latest revision.
    const writesBeforeRetry=writes.length;
    await pane.evaluate(el=>{window.emptyKpiNodes=[...el.children];});
    holdRead=true; heldStatus=503; unavailable=true; release=null;
    await page.evaluate(()=>{push('s-botnote');});
    await page.evaluate(()=>back());
    for(let i=0; !release && i<80;i++) await new Promise(w=>setTimeout(w,25));
    assert.ok(release,'return read was not held');
    assert.deepEqual(await visible(),[],'confirmed empty layout lost while returning');
    assert.equal(await launch.isDisabled(),true);
    const offlineSettled=new Promise(resolve=>{settled=resolve;});
    release();
    await offlineSettled;
    const retry=editor.getByRole('button',{name:'Проверить сохранённое',exact:true});
    await retry.waitFor();
    assert.deepEqual(await visible(),[],'failed read restored the default KPI blocks');
    assert.equal(await launch.isDisabled(),true);
    assert.equal(await pane.evaluate(el=>[...el.children].every(n=>window.emptyKpiNodes.includes(n))),true);
    assert.deepEqual(await actions.allTextContents(),fixed);
    assert.equal(writes.length,writesBeforeRetry);
    unavailable=false;
    await retry.tap();
    await ready();
    assert.deepEqual(await visible(),[]);
    await launch.tap();
    await click('Сбросить');
    await ready();
    // XHR-free dirty preview of the old card is retired on changed proof.
    await launch.tap();
    await click('Убрать: Активные подписчики');
    const before=reads;
    await page.evaluate(()=>{window.fixtureWA.initData='fixture-other-proof'; window.dispatchEvent(new Event('focus'));});
    assert.equal(await editor.isVisible(),false);
    assert.equal(await pane.isVisible(),false);
    assert.equal(reads,before);
    assert.equal(writes.length,4);
    assert.deepEqual(unexpectedWrites,[]);
    assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled because the context is sandboxed')),[]);
    console.log('OK bot KPIs',width);
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(out,{recursive:true,force:true});
}
