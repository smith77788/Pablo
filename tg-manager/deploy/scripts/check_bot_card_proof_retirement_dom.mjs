// Existing lazy bot card, with intentionally synthetic identities and replies.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'bot-card-proof-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    const page=await browser.newPage({viewport:{width,height:780},isMobile:true,hasTouch:true,serviceWorkers:'block'});
    page.setDefaultTimeout(6500);
    let cards=0, auths=0, hold=false, release, finished, exactId='45';
    const errors=[], otherWrites=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.addInitScript(()=>{
      if(window!==window.top) return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      window.fixtureCardWA={initData:'proof-a',initDataUnsafe:{user:{id:1}},colorScheme:'dark',
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:window.fixtureCardWA}),set:noop});
    });
    await page.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url()), p=u.pathname;
      if(p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if(u.hostname!=='bot-card-proof.invalid') return route.abort();
      if(p==='/api/miniapp/auth'){
        auths++;
        return route.fulfill({json:{token:'fake-signed-'+auths,user_id:1}});
      }
      if(p==='/api/miniapp/bot/'+exactId){
        cards++;
        if(hold){
          hold=false;
          await new Promise(resolve=>{release=resolve;});
          try{return await route.fulfill({status:401,json:{error:'retired fixture card'}});}
          finally{finished?.();}
        }
        return route.fulfill({json:{bot:{bot_id:Number(exactId),bot_id_text:exactId,
          first_name:'SyntheticOldBot',username:'syntheticOldFixtureBot',is_active:false,is_owned:true},
          active_subscribers:1,total_subscribers:7,active_funnels:2,auto_replies:1,
          recent_users:[{first_name:'SYNTHETIC_OLD_CONTACT',user_id:331,is_active:false}]}});
      }
      if(p.startsWith('/api/')){
        if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(p))
          otherWrites.push([p,req.method()]);
        return route.fulfill({json:{ok:true,rows:[],items:[],total:0}});
      }
      const file=path.resolve(out,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:({'.html':'text/html','.js':'application/javascript','.css':'text/css'})[path.extname(file)]});
    });
    await page.goto('https://bot-card-proof.invalid/miniapp/');
    await page.waitForFunction(()=>window.__appBooted===true);
    const screen=page.locator('#s-botdetail');
    const body=screen.locator('#bd-body'), header=screen.locator('#bd-name'), menu=screen.locator('#bd-resource-menu');
    const open=id=>page.evaluate(id=>openBot(id),id);
    const rotate=proof=>page.evaluate(p=>{window.fixtureCardWA.initData=p;window.dispatchEvent(new Event('focus'));},proof);
    const retired=async()=>{
      assert.equal(await header.innerText(),'Бот');
      assert.doesNotMatch(await body.textContent(),/SyntheticOldBot|syntheticOldFixtureBot|SYNTHETIC_OLD_CONTACT/);
      assert.match(await body.textContent(),/Сеанс изменился/);
      assert.equal(await menu.isVisible(),false);
    };
    await open('45');
    await body.getByText('Последняя активность',{exact:true}).tap();
    await body.getByText('SYNTHETIC_OLD_CONTACT',{exact:true}).waitFor();
    assert.equal(await menu.isVisible(),true);
    // The ordinary token refresh with exactly the same Telegram proof keeps the current card.
    const oldAuths=auths;
    await page.evaluate(()=>_reAuth());
    assert.equal(auths,oldAuths+1);
    assert.match(await body.textContent(),/SYNTHETIC_OLD_CONTACT/);
    await menu.tap();
    const actions=page.locator('#resourceActions');
    await actions.waitFor({state:'visible'});
    await rotate('proof-b');
    await retired();
    assert.equal(await actions.isVisible(),false);
    assert.equal(await page.locator('#resourceActionsTitle').textContent(),'');
    assert.equal(cards,1,'changed proof retried the prior resource');
    assert.equal(auths,oldAuths+1);
    await open('45');
    await retired();
    assert.equal(cards,1,'old bearer fetched another resource under the changed proof');
    await page.evaluate(()=>_reAuth());
    // Read-only bigints and pending reads get the same retirement.
    exactId='9007199254741001';
    await open(exactId);
    await body.getByText('SyntheticOldBot',{exact:true}).waitFor();
    assert.equal(await menu.isVisible(),false);
    await page.evaluate(()=>push('s-botnote'));
    await rotate('proof-c');
    await page.evaluate(()=>back());
    await retired();
    await page.evaluate(()=>_reAuth());
    exactId='45';
    hold=true;
    const pending=page.evaluate(()=>openBot('45'));
    for(let i=0;!release&&i<100;i++) await new Promise(w=>setTimeout(w,25));
    assert.ok(release);
    const before=auths;
    await rotate('proof-d');
    const done=new Promise(resolve=>{finished=resolve;});
    release();
    await done;await pending;
    await retired();
    assert.equal(cards,3);
    assert.equal(auths,before,'retired 401 attempted an automatic auth exchange');
    await page.evaluate(()=>_reAuth());
    await open('45');
    await menu.waitFor();
    await page.evaluate(()=>showResourceActions('Другое меню', {primary:[['Ничего',()=>{}]],secondary:[]}));
    await actions.waitFor({state:'visible'});
    await rotate('proof-e');
    await retired();
    assert.equal(await actions.isVisible(),true,'retiring a bot card closed an unrelated dialog');
    assert.equal(await page.locator('#resourceActionsTitle').textContent(),'Другое меню');
    assert.deepEqual(otherWrites,[]);
    assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled because the context is sandboxed')),[]);
    console.log('OK bot card proof',width);
    await page.close();
  }
}finally{
  if(browser) await browser.close();
  fs.rmSync(out,{recursive:true,force:true});
}
