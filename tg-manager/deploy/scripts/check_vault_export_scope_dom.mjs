// Actual Mini App UI with synthetic HTTP and intercepted (never saved) downloads.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output=fs.mkdtempSync(path.join(os.tmpdir(),'vault-export-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import os,sys; build_dir(os.environ.get("VAULT_EXPORT_SOURCE_DIR","mini_app"),sys.argv[1],lazy=os.environ.get("VAULT_EXPORT_FULL")!="1")',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390]) {
    const page=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    page.setDefaultTimeout(7000);
    const requests=[], errs=[];
    let scenario='', release, arrived, authRelease, authArrived, readRelease, readArrived, owner=1, auth=0;
    const readRequests=[];
    page.on('pageerror',e=>errs.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url()), p=u.pathname;
      if(u.hostname!=='vault.test') return route.abort();
      if(p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/pair/exchange')) return route.fulfill({json:{token:'pwa-renewed'}});
        if(p.endsWith('/auth')){
          auth++;
          if(scenario==='auth-switch'&&authArrived){authArrived();await new Promise(r=>authRelease=r);}
          return route.fulfill({json:{token:'stub-'+auth,user_id:1}});
        }
        if((scenario==='status-stale'&&p.endsWith('/vault/status'))||(scenario==='info-stale'&&p.endsWith('/chat/11/info'))){
          readRequests.push(req.headers().authorization);
          if(readArrived){readArrived();readArrived=null;await new Promise(r=>readRelease=r);}
          return route.fulfill({status:401,json:{error:'Expired'}});
        }
        if(p.endsWith('/vault/status')) return route.fulfill({json:{connected:true,can_reply:owner===1,read_only:owner!==1,owner_id:owner,viewer_id:1}});
        if(p.endsWith('/vault/dialogs')) return route.fulfill({json:{chats:[{chat_id:11,peer_name:'Fixture',total:1}],counts:{all:1}}});
        if(p.endsWith('/chat/11/info')) return route.fulfill({json:{chat_id:11,peer_name:'Fixture',total:1}});
        if(p.endsWith('/vault/export')){
          requests.push({owner:u.searchParams.get('owner_id'),chat:u.searchParams.get('chat_id'),token:req.headers().authorization});
          if(arrived){arrived();arrived=null;await new Promise(r=>release=r);}
          const expired=['expired','auth-switch','expired-switch'].includes(scenario)&&requests.length===1;
          return route.fulfill(expired?{status:401,json:{error:'Expired'}}:scenario==='denied'?{status:403,json:{error:'Denied'}}:{contentType:'text/html',body:'<p>fixture only</p>'});
        }
        return route.fulfill({json:{ok:true}});
      }
      const f=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!f.startsWith(output+path.sep)||!fs.existsSync(f))return route.fulfill({status:404});
      return route.fulfill({path:f,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(f)]});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;window.__downloads=[];window.__urls=[];window.__revoked=[];window.__exportModes=[];
      const noop=()=>{};
      const wa={initData:'fixture-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
      const click=HTMLAnchorElement.prototype.click;
      HTMLAnchorElement.prototype.click=function(){if(this.download?.startsWith('vault_export.')){window.__downloads.push(this.href);return;}return click.call(this);};
      const create=URL.createObjectURL, revoke=URL.revokeObjectURL;
      URL.createObjectURL=function(b){const u=create.call(this,b);window.__urls.push(u);return u;};
      URL.revokeObjectURL=function(u){window.__revoked.push(u);return revoke.call(this,u);};
      const fetcher=window.fetch;
      window.fetch=async function(input,opts){
        const r=await fetcher.call(this,input,opts);
        if(String(input).includes('/vault/export')){
          window.__exportModes.push(opts?.cache);
          if(window.__blockBlob&&r.ok){
            const blob=r.blob.bind(r);r.blob=async()=>{window.__blobEntered=true;await new Promise(resolve=>window.__releaseBlob=resolve);return blob();};
          }
        }
        return r;
      };
    });
    await page.goto('http://vault.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(()=>TK&&_deviceProof===_editorProof());
    await page.evaluate(async()=>{await openVault();});
    const archive=page.locator('#s-vault').getByRole('button',{name:/Экспорт всего архива/});
    const dialog=page.locator('#mo-vault-info').getByRole('button',{name:/Экспорт/});
    const settle=async()=>{await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));await page.waitForTimeout(120);};
    const reset=async()=>{
      scenario='';requests.length=0;readRequests.length=0;release=arrived=authRelease=authArrived=readRelease=readArrived=null;owner=1;
      await page.evaluate(async()=>{
        Telegram.WebApp.initData='fixture-a'; TK='stub-reset'; _deviceProof=_editorProof(); VAULT_OWNER_ID=1; VAULT_VIEWER_ID=1;
        closeModal('mo-vault-info');window.__downloads=[];window.__urls=[];window.__exportModes=[];window.__blockBlob=false;window.__blobEntered=false;
        if(STACK.at(-1)!=='s-vault') await openVault();else await openVault(true);
      });
    };
    const count=()=>page.evaluate(()=>window.__downloads.length);
    const block=async button=>{const seen=new Promise(r=>arrived=r);await button.click();await seen;};
    const stale=async (name,change,button=archive)=>{
      await reset();scenario=name;
      if(button===dialog) {await page.evaluate(()=>openVaultDialogInfo(11));await dialog.waitFor();}
      await block(button);await change();release();await settle();
      assert.equal(await count(),0,name);
      assert.equal(await page.evaluate(()=>window.__urls.length),0,name+' created object URL');
      assert.equal(requests.length,1,name+' unexpected retry');
    };
    await reset();await archive.click();await page.waitForFunction(()=>window.__downloads.length===1);
    assert.equal(requests[0].owner,'1');assert.equal(requests[0].chat,null);
    await reset();await page.evaluate(()=>openVaultDialogInfo(11));await dialog.click();
    await page.waitForFunction(()=>window.__downloads.length===1);assert.equal(requests[0].chat,'11');
    await reset();owner=2;await page.evaluate(()=>changeVaultOwner({value:'2'}));await archive.click();
    await page.waitForFunction(()=>window.__downloads.length===1);assert.equal(requests[0].owner,'2','authorized admin archive');
    await reset();await page.evaluate(()=>{Telegram.WebApp.initData='fixture-b';});await archive.click();await settle();
    assert.equal(requests.length,0,'unbound proof must not fetch');
    await reset();await page.evaluate(()=>{Telegram.WebApp.initData='fixture-b';TK='stub-b';_deviceProof=_editorProof();});await archive.click();await settle();
    assert.equal(requests.length,0,'new proof must load fresh owner receipt');
    await page.evaluate(()=>openVault(true));await archive.click();await page.waitForFunction(()=>window.__downloads.length===1);
    assert.equal(requests.length,1,'fresh receipt restores export');
    await stale('owner-switch',async()=>{owner=2;await page.evaluate(()=>changeVaultOwner({value:'2'}));});
    await stale('owner-return',async()=>{owner=2;await page.evaluate(()=>changeVaultOwner({value:'2'}));owner=1;await page.evaluate(()=>changeVaultOwner({value:'1'}));});
    await stale('proof-switch',()=>page.evaluate(()=>{Telegram.WebApp.initData='fixture-b';TK='stub-b';}));
    await stale('viewer-switch',()=>page.evaluate(()=>{VAULT_VIEWER_ID=2;}));
    await stale('back',()=>page.evaluate(()=>back()));
    await stale('nav-return',()=>page.evaluate(async()=>{back();await openVault();}));
    await stale('dialog-close',()=>page.evaluate(()=>closeModal('mo-vault-info')),dialog);
    await stale('dialog-reopen',()=>page.evaluate(()=>openVaultDialogInfo(11)),dialog);
    await stale('expired-switch',()=>page.evaluate(()=>{Telegram.WebApp.initData='fixture-b';TK='stub-b';}));
    await reset();scenario='blob-switch';await page.evaluate(()=>window.__blockBlob=true);await archive.click();
    await page.waitForFunction(()=>window.__blobEntered);
    await page.evaluate(()=>{VAULT_OWNER_ID=2;window.__releaseBlob();});await settle();
    assert.equal(await count(),0,'late blob');assert.equal(await page.evaluate(()=>window.__urls.length),0);
    await reset();scenario='expired';await archive.click();await page.waitForFunction(()=>window.__downloads.length===1);
    assert.equal(requests.length,2);assert.equal(requests[0].owner,requests[1].owner);
    assert.notEqual(requests[0].token,requests[1].token);
    assert.deepEqual(await page.evaluate(()=>window.__exportModes),['no-store','no-store']);
    await reset();scenario='auth-switch';const seen=new Promise(r=>authArrived=r);
    await archive.click();await seen;await page.evaluate(()=>{Telegram.WebApp.initData='fixture-b';TK='stub-b';});authRelease();await settle();
    assert.equal(requests.length,1,'stale auth retry');assert.equal(await count(),0);
    await reset();await page.evaluate(async()=>{Telegram.WebApp.initData='';localStorage.setItem('ig_device_token','fixture-device');TK='pwa-old';_deviceProof=_editorProof();await openVault(true);await openVaultDialogInfo(11);});
    scenario='expired';await dialog.click();await page.waitForFunction(()=>window.__downloads.length===1);
    assert.equal(requests.length,2,'PWA same-proof renewal');assert.equal(requests[1].token,'Bearer pwa-renewed');
    await reset();await page.evaluate(async()=>{Telegram.WebApp.initData='';localStorage.setItem('ig_device_token','fixture-device');TK='pwa-old';_deviceProof=_editorProof();await openVault(true);await openVaultDialogInfo(11);await _reAuth();});
    await dialog.click();await page.waitForFunction(()=>window.__downloads.length===1);
    assert.equal(requests.length,1,'PWA already renewed before click');assert.equal(requests[0].token,'Bearer pwa-renewed');
    for(const kind of ['status-stale','info-stale']){
      await reset();scenario=kind;const seen=new Promise(r=>readArrived=r);
      const authBefore=auth;
      await page.evaluate(kind=>{if(kind==='status-stale')openVault(true);else openVaultDialogInfo(11);},kind);await seen;
      await page.evaluate(()=>{Telegram.WebApp.initData='fixture-b';TK='stub-b';_deviceProof=_editorProof();});
      readRelease();await settle();
      assert.equal(readRequests.length,1,kind+' must not replay under new auth');assert.equal(auth,authBefore,kind+' must not re-authenticate stale request');
      await page.evaluate(()=>closeModal('mo-vault-info'));await archive.click();await settle();
      assert.equal(requests.length,0,kind+' stale receipt');
    }
    await reset();scenario='denied';await archive.click();await settle();assert.equal(await count(),0);
    assert.equal(requests.length,1);assert.deepEqual(errs,[]);
    console.log(width,'23 scenarios: owner/admin archive, dialog, stale context, proof/receipt, Telegram and PWA renewal, denial');
    await page.close();
  }
}finally {if(browser)await browser.close();fs.rmSync(output,{recursive:true,force:true});}
