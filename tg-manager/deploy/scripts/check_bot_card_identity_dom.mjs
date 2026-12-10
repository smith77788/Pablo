// Verify fetched bot identity before showing controls. The fixture has no live credentials.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const wide='9007199254741001', rounded='9007199254741000';
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'bot-card-identity-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});

const details=(bot_id,first_name,exact)=>({
  bot:{bot_id, first_name, is_active:true, ...(exact===undefined?{}:{bot_id_text:exact})},
  total_subscribers:3, active_subscribers:2, recent_users:[],
});
const body=p=>p.locator('#bd-body');
const menu=p=>p.locator('#bd-resource-menu');
const mismatch='Ответ не совпал с выбранным ботом.';

async function fixture(t,width) {
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(5500);
  const requests=[], writes=[], auth=[];
  const next=async()=>{
    for(let i=0;i<150&&!requests.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected a bot detail GET');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='identity.test')return r.abort();
    if(route==='/api/miniapp/auth'){
      auth.push(req.method());
      return r.fulfill({json:{token:auth.length>1?'synthetic-renewed':'synthetic-owner'}});
    }
    if(/^\/api\/miniapp\/bot\/[^/]+$/.test(route)&&req.method()==='GET'){
      await new Promise(resolve=>requests.push({path:route,reply:async (body,status=200)=>{
        await r.fulfill({status,json:body});resolve();
      }}));
      return;
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))writes.push(route);
      return r.fulfill({json:{ok:true,items:[],rows:[],stats:{},bots:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'test',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://identity.test/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,next,requests,writes,auth};
}

for(const width of [320,390]){
  test(`${width}px: bot card rejects a mismatched payload before enabling actions; retries exact ID`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.botPending=openBot('45');});
    const req=await next();
    assert.equal(req.path,'/api/miniapp/bot/45');
    await req.reply(details(46,'Чужая карточка','46'));
    await p.evaluate(()=>window.botPending);
    assert.equal(await body(p).getByText('Чужая карточка',{exact:true}).count(),0);
    assert.ok(await menu(p).isHidden());
    assert.equal(await p.evaluate(()=>Boolean(CUR_BOT?.d)),false);
    await body(p).getByText(mismatch,{exact:true}).waitFor();

    await body(p).getByRole('button',{name:/Повторить/}).click();
    const denied=await next();
    assert.equal(denied.path,req.path);
    await denied.reply({error:'Доступ закрыт'},403);
    await body(p).getByText('Доступ закрыт',{exact:true}).waitFor();
    assert.ok(await menu(p).isHidden());

    await body(p).getByRole('button',{name:/Повторить/}).click();
    const good=await next();
    assert.equal(good.path,req.path);
    await good.reply(details(45,'Подтверждённый бот'));
    await body(p).getByText('Подтверждённый бот',{exact:true}).first().waitFor();
    assert.ok(await menu(p).isVisible());
    assert.ok(await body(p).getByRole('button').count()>0);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: /find preserves a wide bot ID and exposes read-only verified details`,async t=>{
    const {p,next,requests,writes}=await fixture(t,width);
    await p.evaluate(id=>{window.botWide=openFoundObject('bots.'+id);},wide);
    const req=await next();
    assert.equal(req.path,'/api/miniapp/bot/'+wide);
    await req.reply(details(Number(wide),'Бот с длинным ID',wide));
    await p.evaluate(()=>window.botWide);
    assert.ok(await body(p).getByText('Бот с длинным ID',{exact:true}).isVisible());
    assert.ok(await body(p).getByText(/Доступен только просмотр/).isVisible());
    assert.ok(await menu(p).isHidden());
    assert.equal(await body(p).getByRole('button').count(),0);

    for(const textID of [rounded,undefined]){
      await p.evaluate(id=>{window.botWide=openBot(id);},wide);
      const aliased=await next();
      assert.equal(aliased.path,req.path);
      await aliased.reply(details(Number(wide),'Округлённый сосед',textID));
      await p.evaluate(()=>window.botWide);
      assert.ok(await body(p).getByText(mismatch,{exact:true}).isVisible());
      assert.equal(await body(p).getByText('Округлённый сосед',{exact:true}).count(),0);
    }

    for(const value of [Number(wide),'9223372036854775808','045','0','-3','45?fixture=1']){
      await p.evaluate(id=>{window.badBot=openBot(id);},value);
      await p.waitForTimeout(30);
      assert.ok(await body(p).getByText(/Не удалось определить точный ID бота/).isVisible());
      assert.deepEqual(requests,[]);
    }
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px: back cannot reveal the previous session's settled bot card or menu`,async t=>{
    const {p,next,requests,writes,auth}=await fixture(t,width);
    await p.evaluate(()=>{window.botPrivate=openFoundObject('bots.45');});
    await (await next()).reply(details(45,'Приватная тестовая карточка'));
    await p.evaluate(()=>window.botPrivate);
    await body(p).getByText('Приватная тестовая карточка',{exact:true}).first().waitFor();
    await menu(p).click();
    const dialog=p.locator('#resourceActions');
    assert.equal(await dialog.locator('h2').textContent(),'Приватная тестовая карточка');
    await p.evaluate(()=>back()); // Close the menu, keep the owning screen.
    await p.evaluate(()=>{push('s-notifications');back();});
    assert.ok(await body(p).getByText('Приватная тестовая карточка',{exact:true}).first().isVisible());
    const count=auth.length;
    await p.evaluate(()=>{push('s-notifications');TK='synthetic-next-owner';back();});
    assert.equal(await body(p).getByText('Приватная тестовая карточка',{exact:true}).count(),0);
    assert.equal(await p.evaluate(()=>CUR_BOT),null);
    assert.ok(await body(p).getByText(/Сеанс изменился/).isVisible());
    assert.ok(await menu(p).isHidden());
    assert.equal(await dialog.locator('h2').textContent(),'');
    assert.equal(await auth.length,count);
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: covered bot read waits until back and retries its exact ID once`,async t=>{
    const {p,next,requests,writes,auth}=await fixture(t,width);
    await p.evaluate(()=>{window.botCovered=openFoundObject('bots.45');});
    const first=await next();
    const count=auth.length;
    await p.evaluate(()=>push('s-notifications'));
    await first.reply({error:'Expired'},401);
    const expiredWhileCovered=await p.evaluate(()=>Promise.race([
      window.botCovered.then(()=>true), new Promise(resolve=>setTimeout(()=>resolve(false),4800))
    ]));
    const hiddenRequests=requests.splice(0);
    for(const r of hiddenRequests) await r.reply(details(45,'Чтение не должно возобновляться под другим экраном'));
    assert.equal(auth.length,count);
    assert.equal(hiddenRequests.length,0);
    assert.equal(expiredWhileCovered,true);
    await p.evaluate(()=>back());
    const again=await next();
    assert.equal(again.path,first.path);
    await again.reply(details(45,'Точная карточка после возврата'));
    await body(p).getByText('Точная карточка после возврата',{exact:true}).first().waitFor();
    assert.ok(await menu(p).isVisible());
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px: visible bot read can renew the same session and retry the exact ID`,async t=>{
    const {p,next,writes,auth}=await fixture(t,width);
    await p.evaluate(()=>{window.botVisible=openFoundObject('bots.45');});
    const first=await next();
    const count=auth.length;
    await first.reply({error:'Expired'},401);
    const renewed=await next();
    assert.equal(renewed.path,first.path);
    assert.equal(auth.length,count+1);
    await renewed.reply(details(45,'Прежний сеанс обновлён'));
    await p.evaluate(()=>window.botVisible);
    assert.ok(await body(p).getByText('Прежний сеанс обновлён',{exact:true}).first().isVisible());
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px a nested bot card returns to the exact prior bot, not the replaced singleton`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.firstBot=openFoundObject('bots.45');});
    await (await next()).reply(details(45,'Первый бот'));
    await p.evaluate(()=>window.firstBot);
    await p.evaluate(()=>{push('s-notifications');window.secondBot=openFoundObject('bots.46');});
    await (await next()).reply(details(46,'Второй бот'));
    await p.evaluate(()=>window.secondBot);
    await p.evaluate(()=>{back();back();});
    const reopened=await next();
    assert.equal(reopened.path,'/api/miniapp/bot/45');
    await reopened.reply(details(45,'Первый бот после возврата'));
    await body(p).getByText('Первый бот после возврата',{exact:true}).first().waitFor();
    assert.equal(await body(p).getByText('Второй бот',{exact:true}).count(),0);
    assert.deepEqual(writes,[]);
  });
}
