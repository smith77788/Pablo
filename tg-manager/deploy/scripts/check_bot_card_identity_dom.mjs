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
  let accountServiceDown=false, authCalls=0;
  const next=async()=>{
    for(let i=0;i<150&&!requests.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected a bot detail GET');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='identity.test')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:++authCalls===1?'synthetic-owner':'synthetic-renewed'}});
    const account=route.match(/^\/api\/miniapp\/account\/(11|22)$/);
    if(account&&req.method()==='GET')return r.fulfill({json:{account:{id:Number(account[1]),first_name:'Аккаунт '+account[1],acc_status:'active'}}});
    const accountBots=/^\/api\/miniapp\/account\/[^/]+\/bots$/.test(route);
    if(accountBots&&accountServiceDown)return r.fulfill({status:503,json:{error:'Список ботов недоступен. Попробуйте ещё раз.'}});
    if((/^\/api\/miniapp\/bot\/[^/]+$/.test(route) || accountBots || /^\/api\/miniapp\/bot\/[^/]+\/funnels$/.test(route))&&req.method()==='GET'){
      await new Promise(resolve=>requests.push({path:route,auth:req.headers().authorization,reply:async (body,status=200)=>{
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

for(const width of [320,390]){
  test(`${width}px: late bot funnel results and errors cannot replace the current bot's list`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    const list=p.locator('#bfList');
    for (const error of [false,true]){
      await p.evaluate(()=>{window.alphaFunnel=openBotFunnels(45,'Alpha');});
      const a=await next();
      assert.equal(a.path,'/api/miniapp/bot/45/funnels');
      await p.evaluate(()=>{window.betaFunnel=openBotFunnels(46,'Beta');});
      const b=await next();
      assert.equal(b.path,'/api/miniapp/bot/46/funnels');
      await b.reply({funnels:[{id:201,name:'Текущая воронка',is_active:false}]});
      await p.evaluate(()=>window.betaFunnel);
      if(error)await a.reply({error:'Старая ошибка'},403);
      else await a.reply({funnels:[{id:301,name:'Старая воронка',is_active:true}]});
      await p.evaluate(()=>window.alphaFunnel);
      assert.match(await p.locator('#bf-name').textContent(),/Beta/);
      assert.match(await list.textContent(),/Текущая воронка/);
      assert.doesNotMatch(await list.textContent(),/Старая/);
    }
    assert.deepEqual(writes,[]);
  });
  test(`${width}px: bot funnel results are not rendered after authorization changes`,async t=>{
    const {p,next,writes,requests}=await fixture(t,width);
    await p.evaluate(()=>{window.pendingFunnel=openBotFunnels(45,'Alpha');});
    const request=await next();
    await p.evaluate(()=>{TK='different-synthetic-session';});
    await request.reply({funnels:[{id:301,name:'Воронка прошлого сеанса'}]});
    await p.evaluate(()=>window.pendingFunnel);
    const list=p.locator('#bfList');
    assert.doesNotMatch(await list.textContent(),/Воронка прошлого сеанса/);
    assert.match(await list.textContent(),/Сеанс изменился/);
    assert.equal(await list.getByRole('button',{name:/Повторить/}).count(),0);
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
  });
  test(`${width}px: same-proof funnel reauthentication still refreshes the current list`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.pendingFunnel=openBotFunnels(45,'Alpha');});
    const prior=await next();
    assert.equal(prior.auth,'Bearer synthetic-owner');
    await prior.reply({error:'Unauthorized'},401);
    const renewed=await next();
    assert.equal(renewed.path,prior.path);
    assert.equal(renewed.auth,'Bearer synthetic-renewed');
    await renewed.reply({funnels:[{id:301,name:'Доступ после обновления'}]});
    await p.evaluate(()=>window.pendingFunnel);
    await p.locator('#bfList').getByText('Доступ после обновления',{exact:true}).waitFor();
    assert.deepEqual(writes,[]);
  });
  test(`${width}px: changed Telegram proof with unchanged token blocks a stale funnel load`,async t=>{
    const {p,next,requests,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.pendingFunnel=openBotFunnels(45,'Alpha');});
    const prior=await next();
    await p.evaluate(()=>{tg.initData='different-synthetic-proof';});
    await prior.reply({error:'Unauthorized'},401);
    await p.evaluate(()=>window.pendingFunnel);
    await p.locator('#bfList').getByText(/Сеанс изменился/).waitFor();
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
    assert.equal(await p.evaluate(()=>TK),'synthetic-owner');
  });
  test(`${width}px: a current funnel load error can retry only the selected bot`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.pendingFunnel=openBotFunnels(45,'Alpha');});
    const request=await next();
    await request.reply({error:'Воронки недоступны'},403);
    await p.evaluate(()=>window.pendingFunnel);
    const list=p.locator('#bfList');
    await list.getByText('Воронки недоступны',{exact:true}).waitFor();
    await list.getByRole('button',{name:/Повторить/}).press('Enter');
    const retry=await next();
    assert.equal(retry.path,request.path);
    await retry.reply({funnels:[]});
    await list.getByText('Нет воронок',{exact:true}).waitFor();
    assert.deepEqual(writes,[]);
  });
}
