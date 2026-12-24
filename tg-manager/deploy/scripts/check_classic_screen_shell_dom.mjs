// Compare the existing user paths on both the prior and compact production-lazy build.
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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'classic-shell-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});

for(const width of [320,390])test(width+'px: screens retain loading, refresh, error, retry and Back',async t=>{
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());p.setDefaultTimeout(7000);
  const entries=[
    ['s-retention','openRetention',90,'/api/miniapp/invite/retention?days=90',/Удержание приглашённых/],
    ['s-ecooverlaps','openEcoOverlaps',43,'/api/miniapp/ecosystem/43/overlaps',/Пересечения аудитории/],
    ['s-inbox','openInbox',true,'/api/miniapp/inbox?waiting=1',/Входящие/],
    ['s-moneyfunnel','openMoneyFunnel',90,'/api/miniapp/money_funnel?days=90',/CRM/],
    ['s-integrations','openIntegrations',null,'/api/miniapp/integrations',/Интеграции/],
    ['s-sales','openSalesManager',null,'/api/miniapp/sales/home',/Продажи/],
    ['s-floodguard','openFloodGuard',770,'/api/miniapp/flood/770',/Защита от накрутки/],
  ].filter(e=> !process.env.INBOX_ONLY || e[0]==='s-inbox');
  const pending=[],writes=[],readMarkers=[],errs=[];
  p.on('pageerror',error=>{
    // The synthetic context denies service workers, including the sandboxed
    // frame's probe. Keep every other page error as a hard failure.
    if(error.message!=="Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed and lacks the 'allow-same-origin' flag.")errs.push(error.message);
  });
  const next=async()=>{
    for(let i=0;i<500&&!pending.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(pending.length,'expected a screen request');return pending.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'fixture-owner'}});
    if(route==='/api/miniapp/inbox/770/read'){
      assert.equal(req.method(),'POST');readMarkers.push(route);
      return r.fulfill({json:{ok:true}});
    }
    if(entries.some(e=>e[3].split('?')[0]===route)||route==='/api/miniapp/inbox/770'){
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>pending.push({route:route+u.search,reply:async (status,payload)=>{
        await r.fulfill({status,json:payload??(status===200?{ok:true,rows:[],items:[],channels:2,pairs:[],campaigns:[],personas:[],threads:route==='/api/miniapp/inbox'?[{peer_user_id:770,name:'Тестовый клиент',waiting:true,channels:[]}]:[],messages:[],total:1,waiting:1,unread:0}:{detail:'Ошибка чтения для теста'})});
        resolve();
      }}));return;
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))writes.push(route);
      return r.fulfill({json:{ok:true,items:[],rows:[],stats:{},accounts:[],bots:[],channels:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(()=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:fn=>{window.fixtureBack=fn;}}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  for(const [id,fn,arg,expected,title] of entries){
    await p.evaluate(([fn,arg])=>{void window[fn](arg);},[fn,arg]);
    const first=await next();assert.equal(first.route,expected);
    const screen=p.locator('#'+id), body=screen.locator('#'+id+'-body');
    await body.locator('.spin').waitFor();
    assert.match(await screen.locator('.hdr-title').textContent(),title);
    if(id==='s-inbox')assert.equal(await screen.locator('#s-inbox-title').count(),1);
    if(id==='s-integrations'){
      const bar=screen.getByRole('tablist',{name:'Вкладки модуля «Интеграции»'});
      assert.ok(await bar.getByRole('tab',{selected:true}).count());
    }
    if(id==='s-moneyfunnel'){
      const tablist=screen.getByRole('tablist',{name:'Вкладки модуля «CRM»'});
      assert.ok(await tablist.getByRole('tab',{selected:true}).count());
    }
    if(id==='s-inbox'){
      await first.reply(200,{threads:[],total:0,waiting:0,unread:0});
      await body.getByText('Все ответили',{exact:true}).waitFor();
      for(const [status,payload] of [[503,{error:'Недоступно'}],[200,{threads:[]}],[200,{threads:[],total:5,waiting:2,unread:1}],[200,{threads:[null],total:1,waiting:1,unread:1}],[200,{threads:[{peer_user_id:770,channels:[null]}],total:1,waiting:1,unread:1}]]){
        await screen.getByRole('button',{name:'Обновить',exact:true}).first().click();
        const failed=await next();assert.equal(failed.route,expected);await failed.reply(status,payload);
        if(status===503) for(let k=0;k<2;k++){const retry=await next();assert.equal(retry.route,expected);await retry.reply(status,payload);}
        await body.locator('.err-retry').waitFor();
        assert.equal(await body.getByText('Все ответили',{exact:true}).count(),0);
        assert.equal(await body.getByText('Ждут ответа · 0',{exact:false}).count(),0);
        assert.equal(await p.locator('#m-inbox-cnt').textContent(),'Недоступно');
        assert.equal(await p.evaluate(()=>_ibRows.length),0);
        const before=readMarkers.length;
        await p.evaluate(async()=>{await inboxReadAll();await openInboxThread(0)});
        assert.equal(readMarkers.length,before);
      }
      await screen.getByRole('button',{name:'Обновить',exact:true}).first().click();
      const recovered=await next();assert.equal(recovered.route,expected);await recovered.reply(200);
    }else await first.reply(200);
    await body.locator('.spin').waitFor({state:'detached'});
    if(id==='s-sales'){
      await body.getByText('ИИ-менеджер продаж',{exact:true}).waitFor();
      await body.getByText('Доступность ИИ не подтверждена',{exact:true}).waitFor();
      assert.equal(await body.getByRole('button',{name:'Настроить менеджера'}).count(),1);
      for(const payload of [{inference_available:false,personas:[]},
        {inference_available:false,personas:[{id:7,name:'Сохранённый менеджер',is_active:true,bot_id:9}],
         now:{new:2},week:{dialogs:4},demand:[{phrase:'fixture',people:1}],steps:['Недостоверная подсказка']}]){
        await screen.getByRole('button',{name:'Обновить',exact:true}).first().click();
        const read=await next();assert.equal(read.route,expected);await read.reply(200,payload);
        await body.getByText('ИИ недоступен',{exact:true}).waitFor();
        assert.equal(await body.getByText('Всё под контролем',{exact:false}).count(),0);
        assert.equal(await body.getByText('менеджер напишет сам',{exact:false}).count(),0);
        assert.equal(await body.getByText('Недостоверная подсказка',{exact:true}).count(),0);
        if(payload.personas.length){
          await body.getByText('Сохранённый менеджер',{exact:true}).waitFor();
          assert.match(await body.innerText(),/включён в настройках/);
          assert.match(await body.innerText(),/Заказы сейчас/);
        }else{
          assert.equal(await body.getByRole('button',{name:'Настроить менеджера'}).count(),1);
        }
      }
    }
    const refresh=screen.getByRole('button',{name:'Обновить',exact:true}).first();
    await refresh.focus();await p.keyboard.press('Enter');
    const update=await next();assert.equal(update.route,expected);await update.reply(400);
    await body.locator('.err-retry').waitFor();
    await body.locator('.spin').waitFor({state:'detached'});
    const again=screen.getByRole('button',{name:'Обновить',exact:true}).first();
    await again.focus();await p.keyboard.press('Space');
    const retry=await next();assert.equal(retry.route,expected);await retry.reply(200);
    await body.locator('.spin').waitFor({state:'detached'});
    assert.equal(await screen.count(),1);
    if(id==='s-sales')await body.getByText('ИИ-менеджер продаж',{exact:true}).waitFor();
    if(id==='s-inbox'){
      await screen.getByText('Тестовый клиент',{exact:false}).first().tap();
      const thread=await next();assert.equal(thread.route,'/api/miniapp/inbox/770');
      const view=p.locator('#s-inboxthread');
      await view.locator('.spin').waitFor();
      assert.match(await view.locator('#s-inboxthread-title').textContent(),/Тестовый клиент/);
      await thread.reply(200);await view.getByText('Сообщений нет',{exact:true}).waitFor();
      await view.getByRole('button',{name:'Обновить',exact:true}).focus();await p.keyboard.press('Enter');
      const same=await next();assert.equal(same.route,thread.route);await same.reply(200);
      await view.getByText('Сообщений нет',{exact:true}).waitFor();
      assert.equal(await view.locator('.hdr > .back').getAttribute('aria-label'),'Назад');
      await p.evaluate(()=>window.fixtureBack());
      await view.waitFor({state:'hidden'});await screen.waitFor();
    }
    assert.equal(await screen.locator('.hdr > :is(.back,.hdr-burger)').first().getAttribute('onclick'),'back()');
    if (await screen.locator('.hdr > .hdr-burger').first().count()) {
      const back=screen.getByRole('button',{name:'Назад',exact:true}).first();
      await screen.getByRole('button',{name:'Обновить',exact:true}).first().focus();
      await p.keyboard.press('Shift+Tab');
      assert.equal(await back.count(),1,'the visible Back control has an accessible name');
      assert.ok(await back.evaluate(el=>el===document.activeElement));
      await p.keyboard.press(width===320?'Enter':'Space');
    } else {
      await p.evaluate(()=>window.fixtureBack());
    }
    await screen.waitFor({state:'hidden'});
  }
  assert.equal(readMarkers.length,2);
  assert.deepEqual(writes,[]);
  assert.deepEqual(errs,[]);
});
