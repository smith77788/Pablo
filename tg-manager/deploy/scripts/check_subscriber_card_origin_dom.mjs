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
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'subscriber-card-origin-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.SUBSCRIBER_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width,variant) {
  const paired=variant==='paired-renewal';
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const writes=[],opened=[],pages=[];
  const requests=[], authPaths=[]; let authCount=0, renewReply, preferenceBlocked=false;
  const pendingAuth=()=>renewReply;
  const next = async () => {
    for(let i=0; i<200 && !requests.length; i++) await new Promise(r=>setTimeout(r,10));
    assert.ok(requests.length,'Expected a catalogue request');
    return requests.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(['/api/miniapp/auth','/api/miniapp/pair/exchange'].includes(route)) {
      authPaths.push(route);
      const token=++authCount===1?'offline-owner':'offline-renewed';
      if(authCount===2 && variant==='during-renewal-replacement'){
        await new Promise(resolve=>{renewReply=async ()=>{
          await r.fulfill({json:{token}});
          resolve();
        };});
      } else await r.fulfill({json:{token}});
      return;
    }
    if(route === '/api/miniapp/bot_user/contact') {
      assert.equal(req.method(),'POST');
      await new Promise(resolve=>requests.push({body:req.postDataJSON(),auth:req.headers().authorization,
        reply:async (json,status=200)=>{await r.fulfill({status,json});resolve();}}));
      return;
    }
    if(route.startsWith('/api/miniapp/bot/101/subscribers') || route==='/api/miniapp/new_users'){
      if(route==='/api/miniapp/new_users'&&variant==='more-error'&&u.searchParams.get('offset')==='2'){
        pages.push(2);
        if(pages.length===1)return r.fulfill({status:400,json:{error:'Fixture page refused'}});
        return r.fulfill({json:{users:[{user_id:33,first_name:'Fixture Gamma',bot_id:101}],total:3}});
      }
      const users=[{user_id:11,first_name:'Fixture Alpha',bot_id:101,is_active:true},
                   {user_id:22,first_name:'Fixture Beta',bot_id:101,is_active:true}];
      if(route==='/api/miniapp/new_users'&&variant==='held-feed'){
        await new Promise(resolve=>requests.push({reply:async ()=>{
          await r.fulfill({json:{users,total:users.length}});resolve();
        }}));
        return;
      }
      return r.fulfill({json:{subscribers:users,users,total:variant==='more-error'?3:users.length}});
    }
    if(['invite-preference','invalid-invite-preference'].includes(variant)&&route.endsWith('/invite_history')){
      pages.push(route.split('/').at(-2));
      return r.fulfill({json:{history:[],opted_out:variant==='invalid-invite-preference'?'false':preferenceBlocked}});
    }
    if(variant==='invite-preference'&&/\/(?:opt_out|allow_invite)$/.test(route)){
      writes.push(route);
      await new Promise(resolve=>requests.push({auth:req.headers().authorization,reply:async (json,status=200)=>{
        if(status===200 && json.ok===true) preferenceBlocked=route.endsWith('/opt_out');
        await r.fulfill({status,json});resolve();
      }}));
      return;
    }
    if(variant==='invite-history'&&route.endsWith('/invite_history')){
      await new Promise(resolve=>requests.push({id:route.split('/').at(-2),auth:req.headers().authorization,
        reply:async (json,status=200)=>{await r.fulfill({status,json});resolve();}}));
      return;
    }
    if(variant==='held-detail'&&route==='/api/miniapp/uch/bulk/exclude'){
      writes.push(req.postDataJSON());
      await new Promise(resolve=>requests.push({reply:async ()=>{
        await r.fulfill({json:{ok:true}});resolve();
      }}));
      return;
    }
    if(variant==='held-detail'&&route.endsWith('/versions')) return r.fulfill({json:{versions:[]}});
    if(route.startsWith('/api/miniapp/uch/contacts/')){
      opened.push(route.split('/').at(-1));
      if(variant==='held-detail'){
        await new Promise(resolve=>requests.push({id:route.split('/').at(-1),auth:req.headers().authorization,
          reply:async (json,status=200)=>{await r.fulfill({status,json});resolve();}}));
        return;
      }
      return r.fulfill({json:{contact:{first_name:'Selected Fixture',
        ...(['invite-history','invite-preference','invalid-invite-preference'].includes(variant)?{username:'synthetic_own_contact'}:{})}}});
    }
    if(route.startsWith('/api/')) {
      if(req.method()!=='GET' && !['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route)) writes.push(route);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(({width,paired})=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    if(paired) localStorage.setItem('ig_device_token','fixture-paired-device');
    const wa={initData:paired?'':'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },{width,paired});
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,writes,next,requests,authPaths,pendingAuth,opened,pages};
}


const UUID_A='11111111-1111-4111-8111-111111111111', UUID_B='22222222-2222-4222-8222-222222222222';
for(const width of [320,390]){
  test(width+' stale contact preference sends no write after proof changes',async t=>{
    const {p,writes,requests}=await fixture(t,width,'invite-preference');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const button=p.locator('#cilBox').getByRole('button',{name:/Не приглашать/});
    await button.waitFor();
    await p.evaluate(()=>{
      const b=document.querySelector('#cilBox button');
      tg.initData='replacement-preference-proof';
      b.click();
    });
    await p.waitForTimeout(150);
    assert.deepEqual(writes,[]);
    assert.deepEqual(requests,[]);
  });

  test(width+' contact preference single write and no refresh after Back',async t=>{
    const {p,next,writes,pages}=await fixture(t,width,'invite-preference');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const button=p.locator('#cilBox').getByRole('button',{name:/Не приглашать/});
    await button.waitFor();
    await p.evaluate(()=>{
      const b=document.querySelector('#cilBox button');
      b.click(); b.click();
    });
    const held=await next();
    assert.deepEqual(writes,['/api/miniapp/uch/contacts/'+UUID_A+'/opt_out']);
    await p.evaluate(()=>back());
    await held.reply({ok:true});
    await p.waitForTimeout(150);
    assert.deepEqual(pages,[UUID_A]);
    assert.equal(await p.locator('#s-contactdetail.show').count(),0);
  });

  test(width+' contact preference does not retry a 401 response',async t=>{
    const {p,next,writes,pages,authPaths}=await fixture(t,width,'invite-preference');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const button=p.locator('#cilBox').getByRole('button',{name:/Не приглашать/});
    await button.click();
    const held=await next();
    const resolved=Promise.race([
      p.waitForRequest(req=>req.method()==='POST' && req.url().endsWith('/opt_out')).then(()=> 'replayed'),
      p.getByText(/Не удалось подтвердить изменение: Вход истёк/).waitFor().then(()=> 'unconfirmed'),
    ]);
    await held.reply({error:'synthetic expiration'},401);
    assert.equal(await resolved,'unconfirmed');
    assert.equal(writes.length,1);
    assert.equal(authPaths.length,1);
    assert.deepEqual(pages,[UUID_A]);
    assert.equal(await button.isEnabled(),true);
  });

  test(width+' contact preference with invalid status renders no action',async t=>{
    const {p,writes}=await fixture(t,width,'invalid-invite-preference');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const box=p.locator('#cilBox');
    await box.locator('.badge').waitFor();
    assert.match(await box.locator('.badge').textContent(),/Статус ограничения не подтверждён/);
    assert.equal(await box.getByRole('button').count(),0);
    assert.deepEqual(writes,[]);
  });

  test(width+' contact preference same-proof renewal and confirmed result only',async t=>{
    const {p,next,writes,pages}=await fixture(t,width,'invite-preference');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const block=p.locator('#cilBox').getByRole('button',{name:/Не приглашать/});
    await block.waitFor();
    await p.evaluate(()=>_reAuth());
    await block.click();
    const rejected=await next();
    assert.equal(rejected.auth,'Bearer offline-renewed');
    await rejected.reply({ok:false});
    await p.getByText('Изменение не подтверждено. Проверьте статус.',{exact:true}).waitFor();
    assert.deepEqual(pages,[UUID_A]);
    await block.click();
    await (await next()).reply({ok:true});
    await p.locator('#cilBox').getByRole('button',{name:/Разрешить приглашать/}).waitFor();
    assert.deepEqual(pages,[UUID_A,UUID_A]);
    assert.deepEqual(writes, Array(2).fill('/api/miniapp/uch/contacts/'+UUID_A+'/opt_out'));
  });
}

for(const width of [320,390]){
  test(width+' invite history retry preserves the exact UUID after a read failure',async t=>{
    const {p,next,writes}=await fixture(t,width,'invite-history');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const a=await next();assert.equal(a.id,UUID_A);
    await a.reply({error:'Fixture history refusal'},400);
    await p.locator('#cilBox').getByRole('button',{name:/Повторить/}).click();
    const b=await next();assert.equal(b.id,UUID_A);
    await b.reply({history:[{group_key:'Fixture Retried History'}]});
    await p.locator('#cilBox').getByText('Fixture Retried History').waitFor();
    assert.deepEqual(writes,[]);
  });
  test(width+' invite history paints only the newest read on the same card',async t=>{
    const {p,next,writes}=await fixture(t,width,'invite-history');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const a=await next();
    await p.evaluate(id=>{window.historyReload=renderContactInviteLink(id);},UUID_A);
    const b=await next();assert.equal(b.id,UUID_A);
    await b.reply({history:[{group_key:'Fixture Current History'}]});
    await p.evaluate(()=>window.historyReload);
    await a.reply({history:[{group_key:'Fixture Outdated History'}]});
    await p.waitForTimeout(150);
    await p.locator('#cilBox').getByText('Fixture Current History').waitFor({timeout:1000});
    assert.deepEqual(writes,[]);
  });
  test(width+' invite history never paints an outstanding read after proof changes',async t=>{
    const {p,next,writes}=await fixture(t,width,'invite-history');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const a=await next();
    await p.evaluate(()=>{tg.initData='replacement-proof';});
    await a.reply({history:[{group_key:'Fixture Old Scope History'}]});
    await p.waitForTimeout(150);
    assert.equal(await p.locator('#cilBox').getByText('Fixture Old Scope History').count(),0);
    assert.deepEqual(writes,[]);
  });

  test(width+' invite history continues on the same proof when the card is covered',async t=>{
    const {p,next,writes,authPaths}=await fixture(t,width,'invite-history');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const a=await next();
    await p.evaluate(()=>push('s-contactstats'));
    await a.reply({error:'Expired'},401);
    const b=await next();assert.equal(b.id,UUID_A);assert.equal(b.auth,'Bearer offline-renewed');
    assert.equal(authPaths.length,2);
    await b.reply({history:[{group_key:'Fixture Covered History'}]});
    await p.waitForFunction(()=>document.getElementById('cilBox')?.textContent.includes('Fixture Covered History'));
    await p.evaluate(()=>back());
    await p.locator('#cilBox').getByText('Fixture Covered History').waitFor();
    assert.deepEqual(writes,[]);
  });
  test(width+' invite history does not populate a card that was closed with Back',async t=>{
    const {p,next,writes}=await fixture(t,width,'invite-history');
    await p.evaluate(id=>openContactDetail(id),UUID_A);
    const a=await next();
    await p.evaluate(()=>back());
    await a.reply({history:[{group_key:'Fixture Closed Card History'}]});
    await p.waitForTimeout(150);
    assert.equal(await p.locator('#cilBox').getByText('Fixture Closed Card History').count(),0);
    assert.deepEqual(writes,[]);
  });
  test(width+' contact detail latest response owns both body and action context',async t=>{
    const {p,next,writes}=await fixture(t,width,'held-detail');
    await p.evaluate(id=>{window.detailA=openContactDetail(id);},UUID_A);
    const a=await next();
    await p.evaluate(id=>{window.detailB=openContactDetail(id);},UUID_B);
    const b=await next();
    assert.deepEqual([a.id,b.id],[UUID_A,UUID_B]);
    await b.reply({contact:{first_name:'Fixture Unmistakable B'}});
    await p.evaluate(()=>window.detailB);
    await a.reply({contact:{first_name:'Fixture Unmistakable A'}});
    await p.evaluate(()=>window.detailA);
    await p.locator('#cdBody').getByText('Fixture Unmistakable B').waitFor({timeout:1000});
    assert.deepEqual(await p.evaluate(()=>[CURRENT_CONTACT_ID,window._cdContact?.first_name]),[UUID_B,'Fixture Unmistakable B']);
    assert.deepEqual(writes,[]);
  });
  test(width+' contact detail cannot populate action context after Back or proof replacement',async t=>{
    const {p,next,writes}=await fixture(t,width,'held-detail');
    await p.evaluate(id=>{window.detailA=openContactDetail(id);},UUID_A);
    const a=await next();
    await p.evaluate(()=>back());
    await a.reply({contact:{first_name:'Fixture Private After Back'}});
    await p.evaluate(()=>window.detailA);
    assert.ok(!await p.evaluate(()=>window._cdContact));
    assert.equal(await p.locator('#cdBody').getByText('Fixture Private After Back').count(),0);
    await p.evaluate(id=>{window.detailB=openContactDetail(id);},UUID_B);
    const b=await next();
    await p.evaluate(()=>{tg.initData='other-proof';});
    await b.reply({contact:{first_name:'Fixture Private After Replacement'}});
    await p.evaluate(()=>window.detailB);
    assert.ok(!await p.evaluate(()=>window._cdContact));
    assert.equal(await p.locator('#cdBody').getByText('Fixture Private After Replacement').count(),0);
    assert.deepEqual(writes,[]);
  });
  test(width+' current contact loading cannot overwrite the shared versions screen',async t=>{
    const {p,next}=await fixture(t,width,'held-detail');
    await p.evaluate(id=>{window.detailA=openContactDetail(id);},UUID_A);
    const a=await next();
    await p.evaluate(id=>openContactVersions(id),UUID_B);
    await p.locator('#cdBody').getByText('Нет версий').waitFor();
    await a.reply({contact:{first_name:'Fixture Late Detail'}});
    await p.evaluate(()=>window.detailA);
    await p.locator('#cdBody').getByText('Нет версий').waitFor({timeout:1000});
    assert.ok(!await p.evaluate(()=>window._cdContact));
  });
  test(width+' contact detail failure keeps actions hidden and retry uses the current id',async t=>{
    const {p,next}=await fixture(t,width,'held-detail');
    await p.evaluate(id=>{window.detailA=openContactDetail(id);},UUID_A);
    const a=await next();
    assert.equal(await p.locator('#cdActions').isVisible(),false);
    await a.reply({error:'Fixture refusal'},400);
    await p.evaluate(()=>window.detailA);
    assert.ok(!await p.evaluate(()=>CURRENT_CONTACT_ID));
    assert.equal(await p.locator('#cdActions').isVisible(),false);
    await p.locator('#cdBody').getByRole('button',{name:/Повторить/}).click();
    const b=await next();assert.equal(b.id,UUID_A);
    await b.reply({contact:{first_name:'Fixture Retried'}});
    await p.locator('#cdBody').getByText('Fixture Retried').waitFor({timeout:1000});
    assert.equal(await p.locator('#cdActions').isVisible(),true);
  });
  test(width+' returning to a covered pending contact offers a retry for that contact',async t=>{
    const {p,next}=await fixture(t,width,'held-detail');
    await p.evaluate(id=>{window.detailA=openContactDetail(id);},UUID_A);
    const a=await next();
    await p.evaluate(()=>{push('s-contactstats');back();});
    await a.reply({contact:{first_name:'Fixture Superseded Read'}});
    await p.evaluate(()=>window.detailA);
    await p.locator('#cdBody').getByRole('button',{name:/Повторить/}).click();
    const b=await next();assert.equal(b.id,UUID_A);
    await b.reply({contact:{first_name:'Fixture Resumed Read'}});
    await p.locator('#cdBody').getByText('Fixture Resumed Read').waitFor({timeout:1000});
  });
  test(width+' accepted exclude reply after Back does not launch a new detail read',async t=>{
    const {p,next,requests,writes,opened}=await fixture(t,width,'held-detail');
    await p.evaluate(id=>{window.detailA=openContactDetail(id);},UUID_A);
    const a=await next();await a.reply({contact:{first_name:'Fixture Exclude'}});
    await p.evaluate(()=>window.detailA);
    await p.evaluate(()=>{window.excluding=cdToggleExclude(true);});
    const mutation=await next();
    await p.evaluate(()=>back());
    await mutation.reply();
    await p.evaluate(()=>window.excluding);
    assert.equal(await p.locator('#s-contactdetail.show').count(),0);
    assert.deepEqual(requests,[]);
    assert.deepEqual(opened,[UUID_A]);
    assert.deepEqual(writes,[{contact_ids:[UUID_A],excluded:true}]);
  });
  test(width+' contact detail same-proof renewal keeps correct current contact',async t=>{
    const {p,next,authPaths}=await fixture(t,width,'held-detail');
    await p.evaluate(id=>{window.detailA=openContactDetail(id);},UUID_A);
    const a=await next();await a.reply({error:'Expired'},401);
    const b=await next();assert.equal(b.id,UUID_A);assert.equal(b.auth,'Bearer offline-renewed');
    assert.equal(authPaths.length,2);
    await b.reply({contact:{first_name:'Fixture Renewed'}});
    await p.evaluate(()=>window.detailA);
    await p.locator('#cdBody').getByText('Fixture Renewed').waitFor({timeout:1000});
  });

  test(width+' subscriber latest tap wins on the bot list',async t=>{
    const {p,next,writes,opened}=await fixture(t,width,'normal');
    await p.evaluate(()=>openBotSubs(101,'Fixture'));
    const list=p.locator('#bsList');
    await list.getByText('Fixture Alpha').click();const a=await next();
    await list.getByText('Fixture Beta').click();const b=await next();
    assert.deepEqual([a.body,b.body],[{bot_id:101,user_id:11},{bot_id:101,user_id:22}]);
    await b.reply({ok:true,contact_id:UUID_B});await a.reply({ok:true,contact_id:UUID_A});
    // Карточка открывается, когда дойдёт ответ, а не через 100 мс: на занятой машине это дольше.
    for(let i=0;i<50&&!opened.length;i++) await p.waitForTimeout(100);
    await p.waitForTimeout(100);
    assert.deepEqual(opened,[UUID_B]);
    assert.deepEqual(writes,[]);
  });
  test(width+' subscriber can reselect an in-flight row without a duplicate POST',async t=>{
    const {p,next,writes,opened,requests}=await fixture(t,width,'normal');
    await p.evaluate(()=>openBotSubs(101,'Fixture'));
    const list=p.locator('#bsList'),alpha=list.getByText('Fixture Alpha');
    await alpha.click();const a=await next();
    await list.getByText('Fixture Beta').click();const b=await next();
    await alpha.click();
    await b.reply({ok:true,contact_id:UUID_B});await a.reply({ok:true,contact_id:UUID_A});
    await p.waitForTimeout(150);
    assert.deepEqual(opened,[UUID_A]);
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
  });
  test(width+' subscriber request renews the same proof and keeps its destination',async t=>{
    const {p,next,opened,authPaths}=await fixture(t,width,'renewal');
    await p.evaluate(()=>openBotSubs(101,'Fixture'));
    await p.locator('#bsList').getByText('Fixture Alpha').click();
    const request=await next();await request.reply({error:'Expired'},401);
    const again=await next();
    assert.deepEqual(again.body,request.body);
    assert.equal(again.auth,'Bearer offline-renewed');
    assert.deepEqual(authPaths,['/api/miniapp/auth','/api/miniapp/auth']);
    await again.reply({ok:true,contact_id:UUID_A});
    await p.locator('#s-contactdetail.show').waitFor();
    assert.deepEqual(opened,[UUID_A]);
  });
  test(width+' subscriber feed keeps its rows and allows retry after a failed page',async t=>{
    const {p,pages}=await fixture(t,width,'more-error');
    await p.evaluate(()=>openNewUsers(false));
    const list=p.locator('#newUsersList');
    await list.getByText('Fixture Alpha').waitFor();
    await p.evaluate(()=>openNewUsersMore());
    await list.getByText('Fixture Alpha').waitFor();
    await p.evaluate(()=>openNewUsersMore());
    await list.getByText('Fixture Gamma').waitFor();
    assert.deepEqual(pages,[2,2]);
    assert.equal(await list.getByText('Fixture Alpha').count(),1);
  });
  test(width+' subscriber cannot navigate on an invalid contact response',async t=>{
    const {p,next,opened}=await fixture(t,width,'normal');
    await p.evaluate(()=>openBotSubs(101,'Fixture'));
    await p.locator('#bsList').getByText('Fixture Alpha').click();const r=await next();
    await r.reply({ok:false,contact_id:UUID_A});
    await p.getByText('Не удалось подтвердить карточку',{exact:false}).waitFor();
    assert.deepEqual(opened,[]);
  });
  test(width+' subscriber feed can finish its current read after switching tabs',async t=>{
    const {p,next}=await fixture(t,width,'held-feed');
    await p.evaluate(()=>{window.read=openNewUsers(false);});
    const held=await next();
    await p.evaluate(()=>{nuSwitch('plat');nuSwitch('bots');});
    await held.reply();
    await p.evaluate(()=>window.read);
    await p.locator('#newUsersList').getByText('Fixture Alpha').waitFor();
  });
  test(width+' subscriber reply cannot navigate after Back, feed tab switch, or proof change',async t=>{
    const {p,next,writes,opened}=await fixture(t,width,'normal');
    await p.evaluate(()=>openBotSubs(101,'Fixture'));
    await p.locator('#bsList').getByText('Fixture Alpha').click();const a=await next();
    await p.evaluate(()=>back());await a.reply({ok:true,contact_id:UUID_A});
    await p.waitForTimeout(180);
    assert.deepEqual(opened,[],'Back must not reopen a contact');
    await p.evaluate(()=>openNewUsers(false));
    await p.locator('#newUsersList').getByText('Fixture Beta').click();const b=await next();
    await p.evaluate(()=>{nuSwitch('plat');nuSwitch('bots');});
    await b.reply({ok:true,contact_id:UUID_B});
    await p.locator('#newUsersList').getByText('Fixture Alpha').click();const c=await next();
    await p.evaluate(()=>{tg.initData='other-proof';});
    await c.reply({ok:true,contact_id:UUID_A});
    await p.waitForTimeout(100);
    assert.deepEqual(opened,[]);
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  for(const variant of ['focus','back','same-proof']) test(width+' settled subscriber proof '+variant, async t=>{
    const {p,requests,writes}=await fixture(t,width,'more-error');
    assert.equal(await p.evaluate(()=>typeof globalThis.checkBotSubscriberProof),'undefined');
    await p.evaluate(()=>openBotSubs(101,'Fixture Private Bot'));
    await p.evaluate(()=>{window.firstSubscriberWatcher=globalThis.checkBotSubscriberProof;});
    const scr=p.locator('#s-botsubs');
    assert.equal(await scr.getByText('Fixture Alpha',{exact:true}).count(),1);
    const old=await scr.getByText('Fixture Alpha',{exact:true}).elementHandle();
    if(variant==='back') await p.evaluate(()=>push('s-settings'));
    await p.evaluate(async variant=>{
      if(variant==='same-proof') await _reAuth(); else tg.initData='fixture-replacement';
      if(variant==='back') back(); else window.dispatchEvent(new Event('focus'));
    },variant);
    assert.equal(await p.locator('#s-botsubs.show').count(),1);
    if(variant==='same-proof') {
      assert.equal(await scr.getByText('Fixture Alpha',{exact:true}).count(),1);
      assert.match(await p.locator('#bs-name').textContent(),/Fixture Private Bot/);
      return;
    }
    assert.equal(await scr.getByText('Fixture Alpha',{exact:true}).count(),0,'settled subscriber names must be removed');
    assert.equal(await p.locator('#bs-name').textContent(),'Подписчики');
    assert.equal(await p.locator('#bs-cnt').textContent(),'');
    assert.equal(await p.locator('#bs-more').isHidden(),true);
    assert.match(await p.locator('#bsList').textContent(),/Сеанс изменился/);
    await old.evaluate(el=>el.click());
    assert.deepEqual(requests,[]);
    assert.deepEqual(writes,[]);
    await p.evaluate(async()=>{await _reAuth();back();await openBotSubs(101,'Fresh fixture bot');});
    assert.equal(await p.evaluate(()=>window.firstSubscriberWatcher===globalThis.checkBotSubscriberProof),true);
    assert.equal(await scr.getByText('Fixture Alpha',{exact:true}).count(),1);
    assert.match(await p.locator('#bs-name').textContent(),/Fresh fixture bot/);
  });
}
