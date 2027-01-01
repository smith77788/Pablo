// Synthetic-only full/lazy Mini App: no actual message or external network.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const out=fs.mkdtempSync(path.join(os.tmpdir(),'vault-receipt-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys,os; build_dir(os.environ.get("VAULT_REPLY_SOURCE_DIR","mini_app"),sys.argv[1],lazy=os.environ.get("VAULT_REPLY_FULL")!="1")',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  const failures=[];
  for(const width of [320,390]){
    const page=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    page.setDefaultTimeout(7000);
    const writes=[],errors=[];
    let mode='',release,entered,auth=0;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url()),p=u.pathname;
      if(u.hostname!=='vault.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/auth')){auth++;return route.fulfill({json:{token:'fixture-token-'+auth,user_id:1}});}
        if(p.endsWith('/vault/status'))return route.fulfill({json:{connected:true,can_reply:true,owner_id:1,viewer_id:1}});
        if(p.endsWith('/vault/dialogs'))return route.fulfill({json:{chats:[{chat_id:11,peer_name:'Алиса'},{chat_id:22,peer_name:'Борис'}],counts:{all:2}}});
        if(p.endsWith('/messages'))return route.fulfill({json:{messages:[{msg_id:1,text:'История '+p.split('/').at(-2),direction:'in'}]}});
        if(p.endsWith('/state'))return route.fulfill({json:{ok:true,state:{pinned:false,archived:false,muted:false,read_at:'2026-12-30T07:45:00+00:00',handled_at:null,purchased_at:null,note:''}}});
        if(p.endsWith('/reply')){
          writes.push({path:p,owner:u.searchParams.get('owner_id'),auth:req.headers().authorization,text:req.postDataJSON().text});
          if(entered){entered();entered=null;await new Promise(r=>release=r);}
          if(mode==='unknown')return route.fulfill({status:409,json:{code:'reply_unknown',error:'Отправка не подтверждена.'}});
          if(mode==='malformed')return route.fulfill({json:{ok:true}});
          if(mode==='transport')return route.abort('failed');
          if(mode==='expired')return route.fulfill({status:401,json:{error:'Expired'}});
          if(mode==='boot')return route.fulfill({status:503,json:{starting:true}});
          if(mode==='pin')return route.fulfill({status:403,json:{need_pin:true}});
          if(mode==='rejected')return route.fulfill({status:400,json:{code:'reply_rejected',error:'Telegram отклонил ответ.'}});
          return route.fulfill({json:{ok:true,message_id:7,...(mode==='partial'?{archive_recorded:false}:{})}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const file=path.resolve(out,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;window.__confirm=[];window.__permit=false;
      const noop=()=>{};
      const wa={initData:'fixture-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop},
        showConfirm:(msg,cb)=>{window.__confirm.push(msg);if(window.__holdConfirm)window.__heldConfirm=cb;else cb(window.__permit);}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    });
    await page.goto('http://vault.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(()=>TK&&_deviceProof===_editorProof());
    await page.evaluate(async()=>{await openVault();});
    await page.locator('#vaultList .vrow[data-cid="11"]').click();
    const inp=page.locator('#vchatInput'),btn=page.locator('#vchatComposer [aria-label="Отправить"]'),toast=page.locator('#toast');
    await page.locator('#vchatBody').getByText('История 11').waitFor();
    const settle=async()=>{await page.waitForFunction(()=>!document.getElementById('vchatInput').disabled);await page.waitForTimeout(100);};
    const sent=async(m,text)=>{mode=m;await inp.fill(text);await btn.click();await settle();};
    const check=async(name,fn)=>{try{await fn();}catch(e){failures.push(width+' '+name+': '+e.message);}};
    // Baseline RED must observe false clearing for malformed success and absence of partial receipt.
    await sent('partial','Подтверждённая отправка');
    await check('partial',async()=>{assert.equal(await inp.inputValue(),'');assert.match(await toast.innerText(),/подтвердил.*хранилищ/i);});
    await sent('malformed','Неполный ответ');
    await check('malformed',async()=>{assert.equal(await inp.inputValue(),'Неполный ответ');assert.match(await toast.innerText(),/не подтвержд/i);});
    const before=writes.length;
    await btn.click();await settle();
    await check('no blind repeat',async()=>{assert.equal(writes.length,before);assert.match((await page.evaluate(()=>window.__confirm)).at(-1)||'',/проверьте/i);});
    if(process.env.VAULT_REPLY_INITIAL_ONLY){await page.close();continue;}
    // Explicit, checked resubmission is allowed; definite service rejection keeps draft and does not arm repeat warning.
    await page.evaluate(()=>window.__permit=true);
    await sent('rejected','После проверки');
    await check('definite reject',async()=>{assert.equal(await inp.inputValue(),'После проверки');assert.match(await toast.innerText(),/отклонил/i);});
    await page.evaluate(()=>window.__permit=false);
    await sent('success','Новый ответ');
    await check('legitimate next',async()=>assert.equal(await inp.inputValue(),''));
    for(const m of ['unknown','transport','expired','pin','boot']){
      // Clear prior uncertainty only by explicitly acknowledging check.
      await page.evaluate(()=>window.__permit=true);
      const n=writes.length,authBefore=auth;
      await sent(m,'Черновик '+m);
      await check(m,async()=>{
        assert.equal(await inp.inputValue(),'Черновик '+m);
        assert.equal(writes.length,n+1);
        assert.equal(auth,authBefore);
        assert.match(await toast.innerText(),/не подтвержд/i);
      });
    }
    // Delayed verification prompt cannot authorise a retired click, even if the same view returns.
    mode='success';await page.evaluate(()=>window.__holdConfirm=true);
    const beforeConfirm=writes.length;
    await btn.click();await page.waitForFunction(()=>typeof window.__heldConfirm==='function');
    await page.evaluate(()=>{const prior=STACK_REV;push('s-more');back();if(prior===STACK_REV)throw Error('navigation did not advance');window.__heldConfirm(true);window.__holdConfirm=false;});
    await settle();
    await check('stale confirmation',async()=>{assert.equal(writes.length,beforeConfirm);assert.equal(await inp.inputValue(),'Черновик boot');});
    // Old confirmed reply may settle its own draft after switching chat in same auth context.
    await page.evaluate(()=>window.__permit=true);
    mode='success';await inp.fill('Отложенный ответ');
    const arrived=new Promise(r=>entered=r);await btn.click();await arrived;
    await page.evaluate(()=>openVaultChat(22));await page.locator('#vchatBody').getByText('История 22').waitFor();
    await inp.fill('Другой черновик');release();await page.waitForTimeout(150);
    await check('other draft preserved',async()=>assert.equal(await inp.inputValue(),'Другой черновик'));
    await page.evaluate(()=>openVaultChat(11));await page.locator('#vchatBody').getByText('История 11').waitFor();
    await check('old confirmed draft settles',async()=>assert.equal(await inp.inputValue(),''));
    mode='expired';await inp.fill('Старая авторизация');const seen=new Promise(r=>entered=r);const n=writes.length,u=auth;
    await btn.click();await seen;await page.evaluate(()=>{Telegram.WebApp.initData='fixture-b';TK='new-fixture';_deviceProof=_editorProof();});release();await page.waitForTimeout(150);
    await check('old auth no replay',async()=>{assert.equal(writes.length,n+1);assert.equal(auth,u);});
    await page.evaluate(async()=>{await openVault(true);await openVaultChat(11);});
    await check('old auth draft isolated',async()=>assert.equal(await inp.inputValue(),''));
    await check('screen and errors',async()=>{assert.equal(await page.locator('#s-vaultchat').evaluate(el=>el.scrollWidth<=el.clientWidth),true);assert.deepEqual(errors,[]);});
    console.log(width,'synthetic reply requests',writes.length);
    await page.close();
  }
  assert.deepEqual(failures,[]);
}finally{if(browser)await browser.close();fs.rmSync(out,{recursive:true,force:true});}
