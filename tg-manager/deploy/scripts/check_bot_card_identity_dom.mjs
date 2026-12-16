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
  const requests=[], writes=[];
  let accountServiceDown=false;
  const next=async()=>{
    for(let i=0;i<150&&!requests.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected a bot detail GET');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='identity.test')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'synthetic-owner'}});
    const account=route.match(/^\/api\/miniapp\/account\/(11|22)$/);
    if(account&&req.method()==='GET')return r.fulfill({json:{account:{id:Number(account[1]),first_name:'Аккаунт '+account[1],acc_status:'active'}}});
    const accountBots=/^\/api\/miniapp\/account\/[^/]+\/bots$/.test(route);
    if(accountBots&&accountServiceDown)return r.fulfill({status:503,json:{error:'Список ботов недоступен. Попробуйте ещё раз.'}});
    if((/^\/api\/miniapp\/bot\/[^/]+$/.test(route) || accountBots)&&req.method()==='GET'){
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
  return {p,next,requests,writes,setAccountServiceDown:value=>{accountServiceDown=value;}};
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
  test(`${width}px: account bots stay with their account and preserve exact bot identity`,async t=>{
    const {p,next,writes,setAccountServiceDown}=await fixture(t,width);
    const list=p.locator('#accbotList');
    const openList=async id=>{
      await p.evaluate(id=>openAccount(id),id);
      const resources=p.locator('#acd-body summary').filter({hasText:'Ресурсы аккаунта'});
      if(!(await resources.evaluate(e=>e.parentElement.open)))await resources.click();
      await p.locator('#acd-body button[onclick="openAccountBots('+id+')"]').click();
      return next();
    };
    await p.evaluate(()=>{
      const original=openAccountBots;
      window.openAccountBots=function (...args) {
        const result=original(...args);
        if(!window.fixtureFirstAccountBotRead)window.fixtureFirstAccountBotRead=result;
        return result;
      };
    });
    const a=await openList(11);
    assert.equal(a.path,'/api/miniapp/account/11/bots');
    await p.evaluate(()=>back());
    const b=await openList(22);
    assert.equal(b.path,'/api/miniapp/account/22/bots');
    await b.reply({account_id:22,bots:[{bot_id:Number(wide),bot_id_text:wide,first_name:'Бот второго аккаунта'}],total:4});
    await list.getByText('Бот второго аккаунта',{exact:true}).waitFor();
    await a.reply({account_id:11,bots:[{bot_id:45,bot_id_text:'45',first_name:'Запоздавший первый бот'}],total:1});
    await p.evaluate(()=>window.fixtureFirstAccountBotRead);
    assert.equal(await list.getByText('Запоздавший первый бот',{exact:true}).count(),0);
    assert.equal(await list.getByText('Бот второго аккаунта',{exact:true}).count(),1);
    await list.getByRole('button',{name:'Бот второго аккаунта'}).press('Enter');
    const bot=await next();
    assert.equal(bot.path,'/api/miniapp/bot/'+wide);
    await bot.reply(details(Number(wide),'Бот с длинным ID',wide));
    await body(p).getByText(/Доступен только просмотр/).waitFor();

    await p.evaluate(()=>back());
    await p.evaluate(()=>{window.accountBotsPending=openAccountBots(22);});
    const mismatch=await next();
    await mismatch.reply({account_id:11,bots:[],total:0});
    await p.evaluate(()=>window.accountBotsPending);
    await list.getByText('Ответ не совпал с выбранным аккаунтом.',{exact:true}).waitFor();
    assert.equal(await list.getByText('У аккаунта нет ботов',{exact:true}).count(),0);
    await list.getByRole('button',{name:/Повторить/}).click();
    const failed=await next();
    setAccountServiceDown(true);
    await failed.reply({error:'Список ботов недоступен. Попробуйте ещё раз.'},503);
    await list.getByRole('button',{name:/Повторить/}).waitFor();
    assert.equal(await list.getByText('У аккаунта нет ботов',{exact:true}).count(),0);
    setAccountServiceDown(false);
    await list.getByRole('button',{name:/Повторить/}).click();
    const empty=await next();
    await empty.reply({account_id:22,bots:[],total:0});
    await list.getByText('У аккаунта нет ботов',{exact:true}).waitFor();

    await p.evaluate(()=>{window.accountBotsPending=openAccountBots(22);});
    const inFlight=await next();
    await p.evaluate(()=>{TK='rotated-fixture-token';});
    await inFlight.reply({account_id:22,bots:[{bot_id:45,bot_id_text:'45',first_name:'Старый сеанс'}],total:1});
    await p.evaluate(()=>window.accountBotsPending);
    assert.equal(await list.getByText('Старый сеанс',{exact:true}).count(),0);
    await list.getByText(/Сеанс изменился/).waitFor();
    assert.deepEqual(writes,[]);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  });
}

for(const width of [320,390])for(const surface of ['subscribers','feed']){
  test(`${width}px: only the current subscriber tap opens a CRM contact (${surface})`,{timeout:16000},async t=>{
    const {p,writes}=await fixture(t,width);
    const held=[], opens=[], pageErrors=[];
    p.on('pageerror',e=>pageErrors.push(e.message));
    const users=[{user_id:101,bot_id:45,first_name:'Первый читатель',is_active:true},
      {user_id:102,bot_id:45,first_name:'Второй читатель',is_active:true}];
    const first='225c8204-b5a8-41cc-8417-a3d725b527a1', second='225c8204-b5a8-41cc-8417-a3d725b527a2';
    await p.route('**/api/miniapp/bot/45/subscribers?**',r=>r.fulfill({json:{subscribers:users,total:2}}));
    await p.route('**/api/miniapp/new_users?**',r=>r.fulfill({json:{users,total:2}}));
    await p.route('**/api/miniapp/bot_user/contact',async r=>{
      const req=r.request();
      assert.equal(req.method(),'POST');
      await new Promise(resolve=>held.push({payload:req.postDataJSON(),reply:async(status,json)=>{
        await r.fulfill({status,json});resolve();
      }}));
    });
    await p.route('**/api/miniapp/uch/contacts/*',r=>{
      const id=new URL(r.request().url()).pathname.split('/').at(-1);
      opens.push(id);
      return r.fulfill({json:{contact:{id,first_name:id===second?'Второй читатель':'Первый читатель',tags:[]},sources:[],groups:[]}});
    });
    const start=()=>surface==='feed'?p.evaluate(()=>openNewUsers()):p.evaluate(()=>openBotSubs(45,'Тестовый бот'));
    const screen=surface==='feed'?'s-newusers':'s-botsubs';
    const firstRow=p.locator('#'+screen).getByRole('button',{name:/Первый читатель/});
    const secondRow=p.locator('#'+screen).getByRole('button',{name:/Второй читатель/});
    const next=async()=>{
      for(let i=0;i<150&&!held.length;i++)await new Promise(r=>setTimeout(r,10));
      assert.ok(held.length,'expected synthetic contact request: '+JSON.stringify(pageErrors));
      return held.shift();
    };
    const flush=()=>p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    await start();
    await firstRow.click();const a=await next();
    await secondRow.click();const b=await next();
    assert.deepEqual([a.payload,b.payload],[{bot_id:45,user_id:101},{bot_id:45,user_id:102}]);
    await b.reply(200,{ok:true,contact_id:second});
    await p.waitForFunction(()=>document.getElementById('s-contactdetail').classList.contains('show')&&CURRENT_CONTACT_ID==='225c8204-b5a8-41cc-8417-a3d725b527a2');
    for(let i=0;i<80&&!opens.length;i++)await new Promise(r=>setTimeout(r,10));
    await a.reply(200,{ok:true,contact_id:first});
    await flush();
    assert.deepEqual(opens,[second]);
    assert.equal(await p.evaluate(()=>CURRENT_CONTACT_ID),second);

    await p.evaluate(()=>back());
    await firstRow.click();const late=await next();
    if(surface==='feed')await p.evaluate(()=>{nuSwitch('platform');nuSwitch('bots');});
    else{await p.evaluate(()=>back());await start();}
    await late.reply(200,{ok:true,contact_id:first});
    await flush();
    assert.deepEqual(opens,[second]);
    assert.ok(await p.locator('#'+screen).isVisible());

    await firstRow.click();const previousProof=await next();
    const proof=await p.evaluate(()=>{const old=tg.initData;tg.initData='synthetic-renewed-proof';return old;});
    await previousProof.reply(200,{ok:true,contact_id:first});
    await flush();
    assert.deepEqual(opens,[second]);
    await p.evaluate(proof=>{tg.initData=proof;},proof);
    await firstRow.click();const denied=await next();
    await denied.reply(403,{error:'Тестовый отказ контакта'});
    await p.getByText(/Тестовый отказ контакта/).waitFor();
    await firstRow.click();const retry=await next();
    await retry.reply(200,{ok:true,contact_id:first});
    await p.waitForFunction(()=>document.getElementById('s-contactdetail').classList.contains('show')&&CURRENT_CONTACT_ID==='225c8204-b5a8-41cc-8417-a3d725b527a1');
    for(let i=0;i<80&&opens.length<2;i++)await new Promise(r=>setTimeout(r,10));
    assert.deepEqual(opens,[second,first]);
    assert.deepEqual(writes,[]);
  });
}
