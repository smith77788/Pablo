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
  const requests=[], writes=[], received=[], writeErrors=new Map();
  let accountServiceDown=false, authCalls=0, destinations;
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
    if(route==='/api/miniapp/bots'&&destinations&&req.method()==='GET')return r.fulfill({json:{bots:destinations}});
    if(/^\/api\/miniapp\/funnel\/(?:[^/]+\/(?:copy|step|toggle)|step\/[^/]+)$/.test(route)&&req.method()!=='GET'){
      writes.push(route);
      await new Promise(resolve=>requests.push({path:route,method:req.method(),body:req.postData()?req.postDataJSON():null,reply:async (body,status=200)=>{
        await r.fulfill({status,json:body});resolve();
      }}));
      return;
    }
    const account=route.match(/^\/api\/miniapp\/account\/(11|22)$/);
    if(account&&req.method()==='GET')return r.fulfill({json:{account:{id:Number(account[1]),first_name:'Аккаунт '+account[1],acc_status:'active'}}});
    const accountBots=/^\/api\/miniapp\/account\/[^/]+\/bots$/.test(route);
    if(accountBots&&accountServiceDown)return r.fulfill({status:503,json:{error:'Список ботов недоступен. Попробуйте ещё раз.'}});
    if((/^\/api\/miniapp\/bot\/[^/]+$/.test(route) || accountBots || /^\/api\/miniapp\/bot\/[^/]+\/funnels$/.test(route) || /^\/api\/miniapp\/funnel\/[^/]+\/steps$/.test(route))&&req.method()==='GET'){
      await new Promise(resolve=>requests.push({path:route,auth:req.headers().authorization,reply:async (body,status=200)=>{
        await r.fulfill({status,json:body});resolve();
      }}));
      return;
    }
    if(/^\/api\/miniapp\/bot\/[^/]+\/funnel$/.test(route)&&req.method()==='POST'){
      writes.push(route);
      await new Promise(resolve=>requests.push({path:route,body:req.postData()?req.postDataJSON():null,reply:async (body,status=200)=>{
        await r.fulfill({status,json:body});resolve();
      }}));
      return;
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route)){
        writes.push(route);
        received.push([req.method(),route,req.postData()]);
        const error=writeErrors.get(route);
        if(error){ writeErrors.delete(route); return r.fulfill(error); }
      }
      return r.fulfill({json:{ok:true,items:[],rows:[],stats:{},bots:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    window.botConfirmations=[];
    const noop=()=>{};
    const wa={initData:'test',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',showConfirm:(message,answer)=>botConfirmations.push({message,answer}),ready:noop,expand:noop,onEvent:noop,offEvent:noop,HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://identity.test/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,next,requests,writes,received,writeErrors,authCalls:()=>authCalls,setDestinations:value=>{destinations=value;},setAccountServiceDown:value=>{accountServiceDown=value;}};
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
  for(const destination of ['back','replacement','older-stack-entry']){
    test(`${width}px: a closed or replaced bot card cannot reauthenticate on late 401 (${destination})`,async t=>{
      const {p,next,requests,writes,authCalls}=await fixture(t,width);
      if(destination==='older-stack-entry'){
        await p.evaluate(()=>{window.firstCard=openBot('44');});
        const first=await next();
        await first.reply(details(44,'Предыдущий бот'));
        await p.evaluate(()=>window.firstCard);
        await p.evaluate(()=>push('s-botsubs'));
      }
      await p.evaluate(()=>{window.staleCard=openBot('45');});
      const old=await next(), initial=authCalls();
      assert.equal(old.path,'/api/miniapp/bot/45');
      if(destination==='back'){
        await p.locator('#s-botdetail.show').waitFor();
        await p.evaluate(()=>back());
        await p.locator('#s-botdetail.show').waitFor({state:'hidden'});
      } else if(destination==='older-stack-entry'){
        await p.evaluate(()=>{back(); back();});
        await p.locator('#s-botdetail.show').waitFor();
      } else {
        await p.evaluate(()=>{window.currentCard=openBot('46');});
        const current=await next();
        assert.equal(current.path,'/api/miniapp/bot/46');
        await current.reply(details(46,'Текущий бот'));
        await p.evaluate(()=>window.currentCard);
        await body(p).getByText('Текущий бот',{exact:true}).first().waitFor();
      }
      const renew=p.waitForRequest(r=>new URL(r.url()).pathname==='/api/miniapp/auth').then(()=>false,()=>null);
      const retired=p.evaluate(()=>window.staleCard).then(()=>true);
      await old.reply({error:'Unauthorized'},401);
      assert.equal(await Promise.race([renew,retired]),true,'retired card must settle without authentication');
      assert.equal(authCalls(),initial);
      assert.deepEqual(requests,[]);
      assert.deepEqual(writes,[]);
      if(destination==='replacement')await body(p).getByText('Текущий бот',{exact:true}).first().waitFor();
    });
  }
  test(`${width}px: the visible bot card can renew under the same proof`,async t=>{
    const {p,next,requests,writes,authCalls}=await fixture(t,width);
    await p.evaluate(()=>{window.currentCard=openBot('45');});
    const prior=await next(), initial=authCalls();
    assert.equal(prior.auth,'Bearer synthetic-owner');
    await prior.reply({error:'Unauthorized'},401);
    const renewed=await next();
    assert.equal(renewed.path,prior.path);
    assert.equal(renewed.auth,'Bearer synthetic-renewed');
    await renewed.reply(details(45,'Бот после обновления'));
    await p.evaluate(()=>window.currentCard);
    await body(p).getByText('Бот после обновления',{exact:true}).first().waitFor();
    assert.equal(authCalls(),initial+1);
    assert.deepEqual(requests,[]);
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
      // A lazy stub calls window[name] after loading its chunk; wrapping the stub
      // itself would recurse into the wrapper. Load the real code first.
      if(window.__lazyLoadAll)window.__lazyLoadAll();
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
  test(`${width}px: native bot confirmation cannot outlive its origin`,async t=>{
    const {p,next,writes,received}=await fixture(t,width);
    const open=async(id,name)=>{
      await p.evaluate(id=>{window.botPending=openBot(id);},id);
      const request=await next();
      assert.equal(request.path,'/api/miniapp/bot/'+id);
      const d=details(id,name,String(id));
      d.bot.is_owned=true;
      await request.reply(d);
      await p.evaluate(()=>window.botPending);
      await body(p).getByText(name,{exact:true}).first().waitFor();
    };
    const waitConfirm=()=>p.waitForFunction(()=>botConfirmations.length>0);
    const accept=()=>p.evaluate(async()=>{botConfirmations.shift().answer(true); await new Promise(r=>setTimeout(r,30));});
    await open(45,'Первый бот');
    await body(p).locator('summary').filter({hasText:'Управление ботом'}).tap();
    await body(p).getByRole('button',{name:'Удалить бота'}).tap();
    await waitConfirm();
    assert.match(await p.evaluate(()=>botConfirmations[0].message),/Первый бот/);
    await open(46,'Второй бот');
    await accept();
    assert.deepEqual(writes,[]);
    await body(p).getByText('Второй бот',{exact:true}).first().waitFor();

    await body(p).locator('summary').filter({hasText:'Управление ботом'}).tap();
    const secondRemove=body(p).getByRole('button',{name:'Удалить бота'});
    await secondRemove.tap();
    await waitConfirm();
    // Redraw the same card without switching objects. The original trigger
    // is gone even though text, role, and ID at its position remain the same.
    await secondRemove.evaluate(btn=>btn.replaceWith(btn.cloneNode(true)));
    await accept();
    assert.deepEqual(writes,[]);

    await secondRemove.tap();
    await waitConfirm();
    // Simulate visibility loss and restoration in the same observer tick,
    // preserving the original element and exact loaded identity.
    await secondRemove.evaluate(btn=>{
      const screen=btn.closest('.screen');
      screen.classList.remove('show');
      screen.classList.add('show');
    });
    await accept();
    assert.deepEqual(writes,[]);

    await menu(p).tap();
    await p.locator('#resourceActionsSearch').fill('Поставить на паузу');
    await p.getByRole('button',{name:'Поставить на паузу',exact:true}).tap();
    await waitConfirm();
    await p.evaluate(()=>{TK='different-owner';});
    await accept();
    assert.deepEqual(writes,[]);

    await open(47,'Третий бот');
    await menu(p).tap();
    await p.locator('#resourceActionsSearch').fill('Поставить на паузу');
    await p.getByRole('button',{name:'Поставить на паузу',exact:true}).tap();
    await waitConfirm();
    await p.evaluate(()=>botConfirmations.shift().answer(false));
    assert.deepEqual(writes,[]);
    await menu(p).tap();
    await p.locator('#resourceActionsSearch').fill('Поставить на паузу');
    await p.getByRole('button',{name:'Поставить на паузу',exact:true}).tap();
    await waitConfirm();
    await accept();
    const refresh=await next();
    assert.equal(refresh.path,'/api/miniapp/bot/47');
    assert.deepEqual(received,[['PUT','/api/miniapp/bot/47/toggle',JSON.stringify({active:false})]]);
    const paused=details(47,'Третий бот','47');
    paused.bot.is_active=false;
    paused.bot.is_owned=true;
    await refresh.reply(paused);
    await body(p).getByRole('button',{name:/Вернуть в работу/}).first().waitFor();

    await body(p).locator('summary').filter({hasText:'Управление ботом'}).tap();
    const remove=body(p).getByRole('button',{name:'Удалить бота'});
    await remove.evaluate(btn=>{btn.click(); btn.click();});
    await waitConfirm();
    assert.equal(await p.evaluate(()=>botConfirmations.length),1);
    await accept();
    await p.waitForFunction(()=>!document.getElementById('s-botdetail').classList.contains('show'));
    assert.deepEqual(received,[['PUT','/api/miniapp/bot/47/toggle',JSON.stringify({active:false})],
      ['DELETE','/api/miniapp/bot/47',null]]);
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

for(const width of [320,390]){
  test(`${width}px: a settled funnel create does not close or reload the newly opened bot editor`,async t=>{
    const {p,next,writes,requests}=await fixture(t,width);
    const screen=p.locator('#s-botfunnels'),modal=p.locator('#funnelMbg');
    async function open(id,name,cardId=id){
      await p.evaluate(({id,name,cardId})=>{
        CUR_BOT={id:cardId,name:'Карточка под экраном'};
        window.funnelOpen=openBotFunnels(id,name);
      },{id,name,cardId});
      const get=await next();
      assert.equal(get.path,'/api/miniapp/bot/'+id+'/funnels');
      await get.reply({funnels:[]});await p.evaluate(()=>window.funnelOpen);
      await screen.getByRole('button',{name:'+ Создать',exact:true}).click();
      await modal.locator('#fnName').fill('Форма '+name);
      await modal.locator('#fnMsg').fill('Тестовый черновик '+name);
    }
    await open(45,'Alpha');
    await p.evaluate(()=>{window.savingAlpha=saveFunnel().finally(()=>{window.alphaSettled=true;});});
    const post=await next();
    assert.equal(post.path,'/api/miniapp/bot/45/funnel');
    assert.equal(post.body.name,'Форма Alpha');
    await open(46,'Beta');
    await post.reply({ok:true,funnel_id:101});
    await p.waitForFunction(()=>window.alphaSettled||!document.querySelector('#funnelMbg').classList.contains('show'));
    assert.ok(await modal.isVisible(),'save for Alpha closed Betas form');
    assert.equal(await modal.locator('#fnName').inputValue(),'Форма Beta');
    await p.evaluate(()=>window.savingAlpha);
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[post.path]);
  });

  test(`${width}px: funnel create uses the list owner, not the old bot card, and refreshes only once`,async t=>{
    const {p,next,writes,requests}=await fixture(t,width);
    await p.evaluate(()=>{
      CUR_BOT={id:45,name:'Предыдущая карточка'};
      window.funnelOpen=openBotFunnels(46,'Beta');
    });
    await (await next()).reply({funnels:[]});
    await p.evaluate(()=>window.funnelOpen);
    await p.locator('#bfList').getByRole('button',{name:/Создать воронку/}).click();
    const modal=p.locator('#funnelMbg');
    await modal.locator('#fnName').fill('Проверяемая воронка');
    await modal.locator('#fnMsg').fill('Первое тестовое сообщение');
    await p.evaluate(()=>{window.pendingSave=saveFunnel();void saveFunnel();});
    const post=await next();
    const actual=post.path;
    await post.reply({ok:true,funnel_id:201});
    const refresh=await next();
    await refresh.reply({funnels:[{id:201,name:'Проверяемая воронка'}]});
    await p.evaluate(()=>window.pendingSave);
    assert.equal(actual,'/api/miniapp/bot/46/funnel');
    assert.equal(refresh.path,'/api/miniapp/bot/46/funnels');
    await p.locator('#bfList').getByText('Проверяемая воронка',{exact:true}).waitFor();
    assert.ok(await modal.isHidden());
    assert.deepEqual(writes,[actual]);assert.deepEqual(requests,[]);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  });
}

for(const width of [320,390]){
  test(`${width}px: changed authorization does not renew or retry a submitted funnel form`,async t=>{
    const {p,next,writes,requests}=await fixture(t,width);
    const modal=p.locator('#funnelMbg');
    await p.evaluate(()=>{
      CUR_BOT={id:45,name:'Alpha'};window.funnelOpen=openBotFunnels(45,'Alpha');
    });
    await (await next()).reply({funnels:[]});await p.evaluate(()=>window.funnelOpen);
    await p.locator('#bfCreate').click();
    await modal.locator('#fnName').fill('Старый черновик');
    await modal.locator('#fnMsg').fill('Старый текст');
    await p.evaluate(()=>{window.pendingSave=saveFunnel();});
    const post=await next();
    assert.equal(post.path,'/api/miniapp/bot/45/funnel');
    await p.evaluate(()=>{tg.initData='changed-proof';});
    await post.reply({error:'Unauthorized'},401);
    await p.evaluate(()=>window.pendingSave);
    assert.equal(await p.evaluate(()=>TK),'synthetic-owner');
    assert.ok(await modal.isHidden());
    assert.equal(await modal.locator('#fnMsg').inputValue(),'');
    assert.deepEqual(writes,[post.path]);assert.deepEqual(requests,[]);
  });
}

test('an unconfirmed funnel creation does not claim success or reload',async t=>{
  const {p,next,writes,requests}=await fixture(t,390);
  const modal=p.locator('#funnelMbg');
  await p.evaluate(()=>{window.funnelOpen=openBotFunnels(45,'Alpha');});
  await (await next()).reply({funnels:[]});await p.evaluate(()=>window.funnelOpen);
  await p.locator('#bfCreate').click();
  await modal.locator('#fnName').fill('Воронка без подтверждения');
  await modal.locator('#fnMsg').fill('Синтетическое сообщение');
  await p.evaluate(()=>{window.pendingSave=saveFunnel();});
  const post=await next();
  await post.reply({ok:true});
  await p.evaluate(()=>window.pendingSave);
  await modal.getByText(/Создание не подтверждено/).waitFor();
  assert.equal(await modal.locator('#fnName').inputValue(),'Воронка без подтверждения');
  assert.deepEqual(writes,[post.path]);assert.deepEqual(requests,[]);
});

test('an identical funnel draft in a new proof never reuses the old proof result',async t=>{
  const {p,next,writes,requests}=await fixture(t,320);
  const modal=p.locator('#funnelMbg');
  async function start(pending){
    await p.evaluate(()=>{window.funnelOpen=openBotFunnels(45,'Alpha');});
    await (await next()).reply({funnels:[]});await p.evaluate(()=>window.funnelOpen);
    await p.locator('#bfCreate').click();
    await modal.locator('#fnName').fill('Одинаковое название');
    await modal.locator('#fnMsg').fill('Одинаковое сообщение');
    await p.evaluate(key=>{window[key]=saveFunnel();},pending);
    return next();
  }
  const old=await start('oldSave');
  await p.evaluate(()=>{tg.initData='other-fixture-proof';TK='other-fixture-token';});
  const current=await start('newSave');
  assert.equal(current.path,old.path);
  assert.deepEqual(current.body,old.body);
  await old.reply({error:'Ошибка старой формы'},403);
  await p.evaluate(()=>window.oldSave);
  assert.ok(await modal.isVisible());
  assert.equal(await modal.locator('#fnErr').textContent(),'');
  await current.reply({ok:true,funnel_id:202});
  const reload=await next();
  assert.equal(reload.path,'/api/miniapp/bot/45/funnels');
  assert.equal(reload.auth,'Bearer other-fixture-token');
  await reload.reply({funnels:[{id:202,name:'Сохранено новым сеансом'}]});
  await p.evaluate(()=>window.newSave);
  await p.locator('#bfList').getByText('Сохранено новым сеансом',{exact:true}).waitFor();
  assert.deepEqual(writes,[old.path,current.path]);assert.deepEqual(requests,[]);
});

const funnelDetail=(id,name,text)=>({
  funnel:{id,name,trigger_type:'start',is_active:false},steps:text?[{id:id+100,step_order:1,message_text:text,delay_minutes:0}]:[],
});
for(const width of [320,390]){
  test(`${width}px funnel-detail: older funnel step responses never overwrite the selected card or editor state`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    const body=p.locator('#fd-body');
    for(const error of [false,true]){
      await p.evaluate(()=>{window.alphaDetail=openFunnelDetail(201,'Первая');});
      const alpha=await next();
      await p.evaluate(()=>{window.betaDetail=openFunnelDetail(202,'Вторая');});
      const beta=await next();
      assert.equal(alpha.path,'/api/miniapp/funnel/201/steps');
      assert.equal(beta.path,'/api/miniapp/funnel/202/steps');
      await beta.reply(funnelDetail(202,'Вторая','Шаг второй воронки'));await p.evaluate(()=>window.betaDetail);
      if(error)await alpha.reply({error:'Отказ первой воронки'},403);
      else await alpha.reply(funnelDetail(201,'Первая','Шаг первой воронки'));
      await p.evaluate(()=>window.alphaDetail);
      assert.equal(await body.getByText('Шаг второй воронки',{exact:true}).count(),1);
      assert.doesNotMatch(await body.textContent(),/Шаг первой|Отказ первой/);
      assert.deepEqual(await p.evaluate(()=>[CUR_FUNNEL_ID,CUR_FUNNEL_STEPS[0]?.id]),[202,302]);
    }
    assert.deepEqual(writes,[]);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  });

  test(`${width}px funnel-detail: funnel detail rejects a mismatched response before revealing steps or actions`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    const body=p.locator('#fd-body');
    await p.evaluate(()=>{window.activeDetail=openFunnelDetail('203','Честное имя & детали');});
    const first=await next();
    await first.reply(funnelDetail(204,'Не тот результат','Неверный шаг'));
    await p.evaluate(()=>window.activeDetail);
    assert.equal(await body.getByText('Неверный шаг',{exact:true}).count(),0);
    assert.deepEqual(await p.evaluate(()=>[CUR_FUNNEL_ID,CUR_FUNNEL_STEPS.length]),[null,0]);
    await body.getByText('Ответ не совпал с выбранной воронкой.',{exact:true}).waitFor();
    await body.getByRole('button',{name:/Повторить/}).press('Enter');
    const denied=await next();assert.equal(denied.path,first.path);
    await denied.reply({error:'Доступ запрещён'},403);
    await body.getByText('Доступ запрещён',{exact:true}).waitFor();
    assert.equal(await p.locator('#fsBtn').count(),0);
    await body.getByRole('button',{name:/Повторить/}).click();
    const exact=await next();assert.equal(exact.path,first.path);
    await exact.reply(funnelDetail(203,'Честное имя & детали',null));
    await p.locator('#fsBtn').waitFor();
    assert.equal(await p.locator('#fd-name').innerText(),'Честное имя & детали');
    assert.deepEqual(writes,[]);
  });

  test(`${width}px funnel-detail: an in-flight funnel detail does not survive a different Telegram proof`,async t=>{
    const {p,next,writes,requests,authCalls}=await fixture(t,width);
    await p.evaluate(()=>{window.oldDetail=openFunnelDetail(203,'Имя предыдущего сеанса');});
    const pending=await next(),initial=authCalls();
    await p.evaluate(()=>{tg.initData='a different synthetic proof';});
    await pending.reply(funnelDetail(203,'Имя предыдущего сеанса','Текст предыдущего сеанса'));
    await p.evaluate(()=>window.oldDetail);
    const body=p.locator('#fd-body');
    assert.doesNotMatch(await body.textContent(),/Текст предыдущего сеанса/);
    assert.equal(await p.locator('#fd-name').innerText(),'Воронка');
    await body.getByText(/Сеанс изменился/).waitFor();
    assert.equal(await body.getByRole('button',{name:/Повторить/}).count(),0);
    assert.deepEqual(await p.evaluate(()=>[CUR_FUNNEL_ID,CUR_FUNNEL_STEPS.length]),[null,0]);
    assert.equal(authCalls(),initial);
    assert.deepEqual(requests,[]);assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px funnel-detail: leaving funnel detail prevents late rendering and authentication retry`,async t=>{
    const {p,next,writes,requests,authCalls}=await fixture(t,width);
    const initial=authCalls();
    for(const useTab of [false,true]){
      await p.evaluate(()=>{window.pendingDetail=openFunnelDetail(203,'Моя воронка');});
      const late=await next();
      await p.evaluate(tab=>tab?goTab('home'):back(),useTab);
      if(useTab)await late.reply({error:'Unauthorized'},401);
      else await late.reply(funnelDetail(203,'Моя воронка','Запоздалый шаг'));
      await p.evaluate(()=>window.pendingDetail);
      assert.equal(await p.locator('#s-funneldetail').isVisible(),false);
      assert.doesNotMatch(await p.locator('#fd-body').textContent(),/Запоздалый шаг/);
      assert.deepEqual(await p.evaluate(()=>[CUR_FUNNEL_ID,CUR_FUNNEL_STEPS.length]),[null,0]);
      assert.equal(authCalls(),initial);
      assert.deepEqual(requests,[]);
    }
    assert.deepEqual(writes,[]);
  });

  test(`${width}px funnel-detail: the same proof can renew and fill a covered funnel detail on Back`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.pendingDetail=openFunnelDetail(203,'Моя воронка');});
    const original=await next();
    assert.equal(original.auth,'Bearer synthetic-owner');
    await p.evaluate(()=>push('s-botdetail'));
    await original.reply({error:'Unauthorized'},401);
    const retry=await next();
    assert.equal(retry.path,original.path);
    assert.equal(retry.auth,'Bearer synthetic-renewed');
    await retry.reply(funnelDetail(203,'Подтверждённая воронка','Сохранённый шаг'));
    await p.evaluate(()=>window.pendingDetail);
    assert.equal(await p.locator('#s-funneldetail').isVisible(),false);
    await p.evaluate(()=>back());
    await p.locator('#fd-body').getByText('Сохранённый шаг',{exact:true}).waitFor();
    assert.equal(await p.locator('#fd-name').innerText(),'Подтверждённая воронка');
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px funnel-detail: popping a nested detail cannot reuse an older stack entry`,async t=>{
    const {p,next,writes,requests,authCalls}=await fixture(t,width);
    await p.evaluate(()=>{window.older=openFunnelDetail(201,'Первая воронка');});
    await (await next()).reply(funnelDetail(201,'Первая воронка','Первый шаг'));
    await p.evaluate(()=>window.older);
    await p.evaluate(()=>{push('s-botdetail');window.newer=openFunnelDetail(202,'Вторая воронка').finally(()=>{window.nestedSettled=true;});});
    const late=await next(),initial=authCalls();
    await p.evaluate(()=>back());
    await late.reply({error:'Unauthorized'},401);
    await p.waitForFunction(()=>window.nestedSettled||(document.querySelector('#fd-name')?.textContent==='Воронка'));
    await p.evaluate(()=>window.newer);
    assert.equal(authCalls(),initial);
    await p.evaluate(()=>back());
    await p.locator('#fd-body').getByText(/Откройте воронку заново из списка/).waitFor();
    assert.doesNotMatch(await p.locator('#fd-body').textContent(),/Первый шаг|Вторая воронка/);
    assert.deepEqual(await p.evaluate(()=>[CUR_FUNNEL_ID,CUR_FUNNEL_STEPS.length]),[null,0]);
    assert.deepEqual(requests,[]);assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px funnel-copy: a choice from an old detail cannot write against the newly selected funnel`,async t=>{
    const {p,next,requests,writes,setDestinations}=await fixture(t,width);
    setDestinations([{bot_id:46,bot_id_text:'46',is_owned:true,first_name:'Приёмник'}]);
    async function detail(id){
      await p.evaluate(id=>{window.detail=openFunnelDetail(id,'Воронка '+id);},id);
      await(await next()).reply(funnelDetail(id,'Воронка '+id,'Тестовый шаг'));
      await p.evaluate(()=>window.detail);
    }
    await detail(201);
    await p.evaluate(()=>{window.copyPending=copyFunnelToBot();});
    const choice=p.getByRole('dialog').getByRole('button',{name:'@Приёмник',exact:true});
    await choice.waitFor();
    const stale=await choice.elementHandle();
    await detail(202);
    await stale.evaluate(el=>el.click());
    await p.waitForTimeout(100);
    assert.deepEqual(writes,[]);
    await p.evaluate(()=>window.copyPending);
    assert.equal(await p.getByRole('dialog',{name:'В какого бота скопировать воронку?'}).count(),0);
    assert.equal(await p.locator('#fd-name').innerText(),'Воронка 202');
    assert.deepEqual(requests,[]);
  });

  test(`${width}px funnel-copy: a wide destination is copied as its exact decimal identifier once`,async t=>{
    const {p,next,writes,setDestinations}=await fixture(t,width);
    setDestinations([{bot_id:Number(wide),bot_id_text:wide,is_owned:true,first_name:'Точный бот'},{bot_id:47,bot_id_text:'47',is_owned:false,first_name:'Только просмотр'}]);
    await p.evaluate(()=>{window.detail=openFunnelDetail(203,'Моя воронка');});
    await(await next()).reply(funnelDetail(203,'Моя воронка','Тестовый шаг'));
    await p.evaluate(()=>window.detail);
    await p.evaluate(()=>{window.copyPending=copyFunnelToBot();void copyFunnelToBot();});
    const chooser=p.getByRole('dialog',{name:'В какого бота скопировать воронку?'});
    const exact=chooser.getByRole('button',{name:'@Точный бот',exact:true});
    await exact.first().waitFor();
    assert.equal(await chooser.getByRole('button',{name:'@Только просмотр',exact:true}).count(),0);
    assert.equal(await exact.count(),1);
    await exact.click();
    const copy=await next();
    assert.equal(copy.path,'/api/miniapp/funnel/203/copy');
    assert.equal(String(copy.body.bot_id),wide);
    await copy.reply({ok:true,funnel_id:299,steps:1});
    const fresh=await next();
    assert.equal(fresh.path,'/api/miniapp/funnel/299/steps');
    await fresh.reply(funnelDetail(299,'Копия воронки','Сохранённый тестовый шаг'));
    await p.locator('#fd-body').getByText('Сохранённый тестовый шаг',{exact:true}).waitFor();
    assert.deepEqual(writes,[copy.path]);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  });
}

for(const width of [320,390]){
  test(`${width}px: an obsolete bot action cannot retry after PIN or reauth`,async t=>{
    const {p,next,received,writeErrors}=await fixture(t,width);
    const open=async id=>{
      await p.evaluate(id=>{window.botPending=openBot(id);},id);
      const request=await next();
      assert.equal(request.path,'/api/miniapp/bot/'+id);
      const item=details(id,'Бот '+id,String(id));
      item.bot.is_owned=true;
      await request.reply(item);
      await p.evaluate(()=>window.botPending);
      await body(p).getByText('Бот '+id,{exact:true}).first().waitFor();
    };
    for(const [id,status,mechanism] of [[91,403,'pin'],[92,401,'reauth']]){
      await open(id);
      await body(p).locator('summary').filter({hasText:'Управление ботом'}).tap();
      await p.evaluate(mechanism=>{
        window.botOwnerGate=null;
        const wait=()=>new Promise(resolve=>{window.botOwnerGate=resolve;});
        if(mechanism==='pin') askOwnerPin=wait;
        else _reAuth=wait;
      },mechanism);
      const path='/api/miniapp/bot/'+id;
      writeErrors.set(path,{status,json:status===403?{need_pin:true}:{error:'expired'}});
      await body(p).getByRole('button',{name:'Удалить бота'}).tap();
      await p.waitForFunction(()=>botConfirmations.length===1);
      await p.evaluate(()=>botConfirmations.shift().answer(true));
      await p.waitForFunction(()=>typeof window.botOwnerGate==='function');
      await open(id+10);
      await p.evaluate(async()=>{botOwnerGate(true); await new Promise(r=>setTimeout(r,40));});
      assert.deepEqual(received.filter(r=>r[1]===path),[['DELETE',path,null]]);
      await body(p).getByText('Бот '+(id+10),{exact:true}).first().waitFor();
    }
  });
}

for(const width of [320,390]){
  test(`${width}px funnel-copy: old credential rejects before the list and a settled receipt cannot reopen after departure`,async t=>{
    const {p,next,requests,writes,setDestinations}=await fixture(t,width);
    setDestinations([{bot_id:46,bot_id_text:'46',is_owned:true,first_name:'Приёмник'}]);
    async function detail(id){
      await p.evaluate(id=>{window.detail=openFunnelDetail(id,'Воронка '+id);},id);
      await(await next()).reply(funnelDetail(id,'Воронка '+id,'Тестовый шаг'));
      await p.evaluate(()=>window.detail);
    }
    await detail(201);
    const reads=[],track=r=>{if(new URL(r.url()).pathname==='/api/miniapp/bots')reads.push(r.url());};
    p.on('request',track);
    await p.evaluate(async()=>{tg.initData='другая тестовая авторизация';await copyFunnelToBot();});
    assert.deepEqual(reads,[]);
    assert.equal(await p.getByRole('dialog',{name:'В какого бота скопировать воронку?'}).count(),0);
    await detail(201);
    await p.evaluate(()=>{window.pendingCopy=copyFunnelToBot();});
    await p.getByRole('dialog',{name:'В какого бота скопировать воронку?'}).getByRole('button',{name:'@Приёмник'}).click();
    const post=await next();
    assert.equal(post.path,'/api/miniapp/funnel/201/copy');
    await detail(202);
    await post.reply({ok:true,funnel_id:999,steps:1});
    await p.evaluate(()=>window.pendingCopy);
    assert.equal(await p.locator('#fd-name').innerText(),'Воронка 202');
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[post.path]);
  });
}

for(const width of [320,390]){
  async function stepDetail(p,next,id,name){
    await p.evaluate(([i,n])=>{window.detail=openFunnelDetail(i,n);},[id,name]);
    const d=funnelDetail(id,name,'Первый тестовый шаг');
    d.steps.push({id:id+200,step_order:2,message_text:'Второй тестовый шаг',delay_minutes:17});
    await(await next()).reply(d);
    await p.evaluate(()=>window.detail);
  }
  test(`${width}px funnel-steps: a late mutation cannot replace another funnel's draft`,async t=>{
    const {p,next,writes,requests}=await fixture(t,width);
    await stepDetail(p,next,201,'Первая воронка');
    await p.evaluate(()=>editFunnelStep(401));
    await p.locator('#fsText').fill('Исправление первой воронки');
    await p.evaluate(()=>{window.mutate=saveFunnelStep();});
    const save=await next();
    assert.equal(save.path,'/api/miniapp/funnel/step/401');
    assert.equal(save.body.delay_minutes,17);
    await stepDetail(p,next,202,'Вторая воронка');
    await p.evaluate(()=>editFunnelStep(402));
    await p.locator('#fsText').fill('Мой новый черновик');
    await save.reply({ok:true});
    await p.waitForTimeout(150);
    assert.deepEqual(requests.map(x=>x.path),[]);
    await p.evaluate(()=>window.mutate);
    assert.equal(await p.locator('#fsText').inputValue(),'Мой новый черновик');
    assert.equal(await p.evaluate(()=>FS_EDIT_ID),402);
    assert.deepEqual(writes,[save.path]);
  });

  test(`${width}px funnel-steps: confirmation from a retired view cannot delete its step`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await stepDetail(p,next,201,'Первая воронка');
    await p.evaluate(()=>{window.answerDelete=null;window.askConfirm=()=>new Promise(r=>{window.answerDelete=r;});});
    await p.getByText('🗑 удалить',{exact:true}).click();
    await p.waitForFunction(()=>!!window.answerDelete);
    await stepDetail(p,next,202,'Вторая воронка');
    await p.evaluate(()=>window.answerDelete(true));
    await p.waitForTimeout(150);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px funnel-steps: add single-flight and a rejected receipt keeps the draft`,async t=>{
    const {p,next,writes,requests}=await fixture(t,width);
    await stepDetail(p,next,203,'Моя воронка');
    await p.locator('#fsText').fill('Сохранить этот черновик');
    await p.evaluate(()=>{window.mutate=addFunnelStep();document.getElementById('fsText').value='Сохранить этот черновик ещё раз';void addFunnelStep();});
    const add=await next();
    await p.waitForTimeout(100);
    assert.deepEqual(writes,[add.path]);
    assert.equal(add.path,'/api/miniapp/funnel/203/step');
    await add.reply({ok:false});
    await p.waitForTimeout(100);
    assert.deepEqual(requests,[]);
    await p.evaluate(()=>window.mutate);
    assert.equal(await p.locator('#fsText').inputValue(),'Сохранить этот черновик ещё раз');
    await p.evaluate(()=>{window.mutate=addFunnelStep();});
    const retry=await next();
    assert.equal(retry.body.message_text,'Сохранить этот черновик ещё раз');
    await retry.reply({ok:true,step_id:555,step_order:3});
    const reload=await next();
    assert.equal(reload.path,'/api/miniapp/funnel/203/steps');
    await reload.reply(funnelDetail(203,'Моя воронка','Сохранённый шаг'));
    await p.locator('#fd-body').getByText('Сохранённый шаг',{exact:true}).waitFor();
  });
}

for(const width of [320,390]){
  test(`${width}px funnel-steps: a retired proof refuses writes, a current receipt reloads only its funnel`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    async function show(){
      await p.evaluate(()=>{window.detail=openFunnelDetail(207,'Открытая воронка');});
      const d=funnelDetail(207,'Открытая воронка','Первый тестовый шаг');
      d.steps.push({id:407,step_order:2,message_text:'Второй тестовый шаг',delay_minutes:0});
      await(await next()).reply(d);
      await p.evaluate(()=>window.detail);
    }
    await show();
    await p.locator('#fsText').fill('Не записывать со старым сеансом');
    await p.evaluate(async()=>{tg.initData='Тестовый новый сеанс';await addFunnelStep();});
    assert.deepEqual(writes,[]);
    await show();
    await p.evaluate(()=>{window.askConfirm=async()=>true;});
    await p.getByText('🗑 удалить',{exact:true}).click();
    const req=await next();
    assert.equal(req.path,'/api/miniapp/funnel/step/407');
    await req.reply({ok:true});
    const loaded=await next();
    assert.equal(loaded.path,'/api/miniapp/funnel/207/steps');
    await loaded.reply(funnelDetail(207,'Открытая воронка','Первый тестовый шаг'));
    await p.locator('#fd-body').getByText('Первый тестовый шаг',{exact:true}).waitFor();
    assert.equal(await p.getByText('🗑 удалить',{exact:true}).count(),0);
    assert.deepEqual(writes,[req.path]);
  });
}

test('390px funnel-steps: copy cannot compete with an unsettled step write',async t=>{
  const {p,next,requests,writes,setDestinations}=await fixture(t,390);
  setDestinations([{bot_id:46,bot_id_text:'46',is_owned:true,first_name:'Приёмник'}]);
  await p.evaluate(()=>{window.detail=openFunnelDetail(208,'Общая воронка');});
  await(await next()).reply(funnelDetail(208,'Общая воронка','Первый шаг'));
  await p.evaluate(()=>window.detail);
  await p.locator('#fsText').fill('Мой новый шаг');
  await p.evaluate(()=>{window.saved=addFunnelStep();void copyFunnelToBot();});
  const add=await next();
  assert.equal(add.path,'/api/miniapp/funnel/208/step');
  await p.waitForTimeout(150);
  assert.equal(await p.getByRole('dialog',{name:'В какого бота скопировать воронку?'}).count(),0);
  assert.deepEqual(requests,[]);
  await add.reply({ok:true,step_id:556,step_order:2});
  await(await next()).reply(funnelDetail(208,'Общая воронка','Сохранённый шаг'));
  await p.locator('#fd-body').getByText('Сохранённый шаг').waitFor();
  await p.evaluate(()=>{window.copied=copyFunnelToBot();});
  await p.getByRole('dialog',{name:'В какого бота скопировать воронку?'}).waitFor();
  assert.deepEqual(writes,[add.path]);
});

async function openToggleFixture(p,next,id=209){
  await p.evaluate(i=>{window.detail=openFunnelDetail(i,'Тестовое состояние');},id);
  const load=await next();
  assert.equal(load.path,'/api/miniapp/funnel/'+id+'/steps');
  const d=funnelDetail(id,'Тестовое состояние','Первый шаг');
  d.funnel.is_active=false;
  await load.reply(d);
  await p.evaluate(()=>window.detail);
}

for(const width of [320,390]){
  test(`${width}px funnel-toggle: detail awaits the confirmed Boolean and accepts one tap`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await openToggleFixture(p,next);
    const btn=p.locator('#fd-body .toggle');
    await p.locator('#fsText').fill('Черновик остаётся');
    await btn.click();
    const write=await next();
    assert.deepEqual([write.method,write.path],['PUT','/api/miniapp/funnel/209/toggle']);
    const guessed=await btn.evaluate(el=>el.classList.contains('on'));
    await btn.evaluate(el=>el.click());
    await write.reply({ok:true,is_active:false});
    await p.waitForFunction(()=>!document.querySelector('#fd-body .toggle').disabled);
    assert.equal(guessed,false,'the UI must not claim on before the receipt');
    assert.ok(await btn.evaluate(el=>el.classList.contains('off')));
    assert.equal(await p.locator('#fsText').inputValue(),'Черновик остаётся');
    assert.deepEqual(writes,[write.path]);
  });

  test(`${width}px funnel-toggle: a control from a retired proof submits nothing`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await openToggleFixture(p,next);
    await p.evaluate(()=>{tg.initData='Новая синтетическая авторизация';});
    await p.locator('#fd-body .toggle').click();
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px funnel-toggle: ambiguous receipt requires scoped read and preserves the form`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await openToggleFixture(p,next);
    await p.locator('#fsText').fill('Черновик для проверки');
    await p.locator('#fd-toggle-head').click();
    const put=await next();
    await put.reply({ok:true});
    const status=p.locator('#fd-toggle-state');
    await status.getByText('Статус не подтверждён',{exact:true}).waitFor();
    await p.locator('#fd-toggle-head').click();
    const recheck=await next();
    assert.equal(recheck.path,'/api/miniapp/funnel/209/steps');
    const wrong=funnelDetail(210,'Не та воронка','Не тот шаг');
    await recheck.reply(wrong);
    await p.waitForFunction(()=>!document.getElementById('fd-toggle-head').disabled);
    assert.equal(await status.textContent(),'Статус не подтверждён');
    await p.getByRole('button',{name:'Проверить статус',exact:true}).last().click();
    const same=await next();
    assert.equal(same.path,recheck.path);
    const confirmed=funnelDetail(209,'Тот же ID','Первый шаг');
    confirmed.funnel.is_active=true;
    await same.reply(confirmed);
    await status.getByText('Воронка включена',{exact:true}).waitFor();
    assert.equal(await p.locator('#fsText').inputValue(),'Черновик для проверки');
    assert.deepEqual(writes,[put.path]);
  });

  test(`${width}px funnel-toggle: late unauthorized reply cannot renew or replay an old mutation`,async t=>{
    const {p,next,writes,authCalls}=await fixture(t,width);
    await openToggleFixture(p,next);
    await p.locator('#fd-body .toggle').click();
    const put=await next(), auth=authCalls();
    await p.evaluate(()=>{tg.initData='Вторая тестовая авторизация';});
    await openToggleFixture(p,next,210);
    await p.locator('#fsText').fill('Другой черновик');
    await put.reply({error:'fixture old scope'},401);
    await p.waitForTimeout(120);
    assert.equal(authCalls(),auth);
    assert.deepEqual(writes,[put.path]);
    assert.equal(await p.locator('#fd-toggle-state').textContent(),'Воронка выключена');
    assert.equal(await p.locator('#fsText').inputValue(),'Другой черновик');
  });
}

test('390px funnel-toggle: reopened editor cannot send twice and can check by keyboard',async t=>{
  const {p,next,writes}=await fixture(t,390);
  await openToggleFixture(p,next);
  await p.getByRole('switch',{name:'Статус воронки'}).press('Space');
  const put=await next();
  await openToggleFixture(p,next);
  const recheck=p.locator('#fd-toggle');
  assert.equal(await p.locator('#fd-toggle-state').textContent(),'Статус не подтверждён');
  await recheck.press('Space');
  await put.reply({ok:true,is_active:true});
  await p.waitForFunction(()=>!_editorAuth().pending.has('funnel-step:209'));
  assert.deepEqual(writes,[put.path]);
  await recheck.press('Space');
  const read=await next();
  assert.equal(read.path,'/api/miniapp/funnel/209/steps');
  const confirmed=funnelDetail(209,'Тот же ID','Первый шаг');
  confirmed.funnel.is_active=true;
  await read.reply(confirmed);
  await p.getByRole('switch',{name:'Статус воронки',checked:true}).waitFor();
  assert.deepEqual(writes,[put.path]);
});

for(const width of [320,390]) test(`${width}px funnel-toggle: returning to the same card restores scoped recovery`,async t=>{
  const {p,next,writes}=await fixture(t,width);
  await openToggleFixture(p,next);
  await p.locator('#fsText').fill('Черновик под другим экраном');
  await p.locator('#fd-toggle-head').click();
  const put=await next();
  await p.evaluate(()=>push('s-opdetail'));
  await put.reply({ok:true,is_active:true});
  await p.waitForFunction(()=>!_editorAuth().pending.has('funnel-step:209'));
  await p.evaluate(()=>back());
  assert.equal(await p.locator('#fd-toggle-head').isEnabled(),true);
  assert.equal(await p.locator('#fd-toggle-state').textContent(),'Статус не подтверждён');
  await p.locator('#fd-toggle-head').click();
  const check=await next();
  assert.equal(check.path,'/api/miniapp/funnel/209/steps');
  const d=funnelDetail(209,'Тот же ID','Первый шаг');
  d.funnel.is_active=true;
  await check.reply(d);
  await p.getByRole('switch',{name:'Статус воронки',checked:true}).waitFor();
  assert.equal(await p.locator('#fsText').inputValue(),'Черновик под другим экраном');
  assert.deepEqual(writes,[put.path]);
});

async function openBotFunnelList(p,next,id=201) {
  await p.evaluate(()=>{window.listBot=openBot(45);});
  await(await next()).reply(details(45,'Alpha'));
  await p.evaluate(()=>window.listBot);
  const tile=body(p).locator('button[onclick^="openBotFunnels"]');
  await tile.locator('xpath=ancestor::details').locator('summary').click();
  await tile.click();
  const load=await next();
  assert.equal(load.path,'/api/miniapp/bot/45/funnels');
  await load.reply({funnels:[{id,name:'Тестовый список',is_active:false}]});
  await p.locator('#bfList .toggle').waitFor();
}
for(const width of [320,390])test(`${width}px funnel-list-toggle: no optimistic switch or double submit`,async t=>{
  const {p,next,writes}=await fixture(t,width);
  await openBotFunnelList(p,next);
  const btn=p.locator('#bfList .toggle');
  await btn.click();
  const req=await next();
  const before=await btn.evaluate(el=>el.classList.contains('on'));
  await btn.evaluate(el=>el.click());
  await req.reply({ok:true,is_active:true});
  await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert.equal(before,false,'do not guess confirmation');
  await p.waitForFunction(()=>document.querySelector('#bfList .toggle').classList.contains('on'));
  assert.deepEqual(writes,['/api/miniapp/funnel/201/toggle']);
});
for(const width of [320,390]){
  test(`${width}px funnel-list-toggle: unknown results check exact status without another mutation`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await openBotFunnelList(p,next);
    const btn=p.locator('#bfList [data-funnel-switch]');
    await btn.press('Space');
    const put=await next();
    await put.reply({ok:true});
    await btn.getByText('Проверить статус',{exact:true}).waitFor();
    await btn.click();
    const wrong=await next();
    assert.equal(wrong.path,'/api/miniapp/funnel/201/steps');
    await wrong.reply({funnel:{id:202,is_active:true}});
    await p.waitForFunction(()=>!document.querySelector("#bfList [data-funnel-switch]").disabled);
    await btn.press('Space');
    const right=await next();
    assert.equal(right.path,wrong.path);
    await right.reply({funnel:{id:201,is_active:true}});
    await p.waitForFunction(()=>document.querySelector('#bfList [data-funnel-switch]').getAttribute('aria-checked')==='true');
    assert.deepEqual(writes,[put.path]);
  });

  test(`${width}px funnel-list-toggle: a change in detail invalidates the covered list reading`,async t=>{
    const {p,next,writes}=await fixture(t,width);
    await openBotFunnelList(p,next);
    await p.locator('#bfList').getByText('Тестовый список',{exact:true}).click();
    const get=await next();
    const d=funnelDetail(201,'Тестовый список','Первый шаг');
    d.funnel.is_active=false;
    await get.reply(d);
    await p.locator('#fd-body .toggle').click();
    const put=await next();
    await put.reply({ok:true,is_active:true});
    await p.waitForFunction(()=>document.querySelector('#fd-body .toggle').getAttribute('aria-checked')==='true');
    await p.evaluate(()=>back());
    const btn=p.locator('#bfList [data-funnel-switch]');
    await btn.getByText('Проверить статус',{exact:true}).waitFor();
    await btn.click();
    const fresh=await next();
    assert.equal(fresh.path,get.path);
    await fresh.reply({funnel:{id:201,is_active:true}});
    await p.waitForFunction(()=>document.querySelector('#bfList [data-funnel-switch]').classList.contains('on'));
    assert.deepEqual(writes,[put.path]);
  });

  test(`${width}px funnel-list-toggle: stale proof neither mutates nor replays after 401`,async t=>{
    const {p,next,writes,requests,authCalls}=await fixture(t,width);
    await openBotFunnelList(p,next);
    const btn=p.locator('#bfList [data-funnel-switch]');
    const initial=authCalls();
    await btn.click();
    const req=await next();
    await p.evaluate(()=>{tg.initData='another-proof';});
    await req.reply({error:'Unauthorized'},401);
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    await btn.evaluate(el=>el.click());
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(authCalls(),initial);
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[req.path]);
  });
}
