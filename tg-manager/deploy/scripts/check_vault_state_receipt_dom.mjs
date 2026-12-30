// Actual full/lazy mobile state receipts; synthetic-only, no external requests.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const out=fs.mkdtempSync(path.join(os.tmpdir(),'vault-state-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys,os; build_dir(os.environ.get("VAULT_STATE_SOURCE_DIR","mini_app"),sys.argv[1],lazy=os.environ.get("VAULT_STATE_FULL")!="1")',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  const failures=[];
  for (const width of [320,390]) {
    const page=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    page.setDefaultTimeout(7000);
    let mode='',auth=0,entered,release,holdChat=null,viewer=1,owner=1,readOnly=false;
    const writes=[],errors=[];
    const stamp='2026-12-30T07:45:00+00:00';
    const state=()=>({pinned:false,archived:false,muted:false,read_at:null,handled_at:null,purchased_at:null,note:''});
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url()),p=u.pathname;
      if(u.hostname!=='vault.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/auth')){auth++;return route.fulfill({json:{token:'fixture-token-'+auth,user_id:viewer}});}
        if(p.endsWith('/vault/status'))return route.fulfill({json:{connected:true,can_reply:false,owner_id:owner,viewer_id:viewer,read_only:readOnly}});
        if(p.endsWith('/vault/dialogs'))return route.fulfill({json:{chats:[{chat_id:11,peer_name:'Алиса',unread:4,awaiting_reply:true},{chat_id:22,peer_name:'Борис',unread:2,awaiting_reply:true}],counts:{all:2,unread:2,waiting:2}}});
        if(p.endsWith('/messages'))return route.fulfill({json:{messages:[{msg_id:1,text:'История '+p.split('/').at(-2),direction:'in'}]}});
        if(p.endsWith('/info'))return route.fulfill({json:{chat_id:11,peer_name:'Алиса',note:'',media_by_type:[]}});
        if(p.endsWith('/state')){
          const change=req.postDataJSON();writes.push({path:p,owner:u.searchParams.get('owner_id'),auth:req.headers().authorization,change});
          if(entered && (!holdChat || p.includes('/'+holdChat+'/'))){entered();entered=null;await new Promise(r=>release=r);}
          if(mode==='malformed')return route.fulfill({json:{ok:true}});
          if(mode==='mismatch')return route.fulfill({json:{ok:true,state:state()}});
          if(mode==='unknown')return route.fulfill({status:409,json:{code:'dialog_state_unknown',error:'private fixture marker'}});
          if(mode==='expired')return route.fulfill({status:401,json:{error:'Expired'}});
          if(mode==='boot')return route.fulfill({status:503,json:{starting:true}});
          if(mode==='pin')return route.fulfill({status:403,json:{need_pin:true}});
          if(mode==='transport')return route.abort('failed');
          const s=state();
          for(const [k,v] of Object.entries(change)){
            if(['read','handled','purchased'].includes(k))s[k+'_at']=v?stamp:null;
            else s[k]=v;
          }
          return route.fulfill({json:{ok:true,state:s}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const file=path.resolve(out,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;window.__permit=false;
      const noop=()=>{};
      const wa={initData:'fixture-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop},
        showConfirm:(msg,cb)=>{window.__confirmCount=(window.__confirmCount||0)+1;if(window.__holdConfirm)window.__heldConfirm=cb;else cb(window.__permit);}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    });
    await page.goto('http://vault.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(()=>TK&&_deviceProof===_editorProof());
    const toast=page.locator('#toast'), row=page.locator('#vaultList .vrow[data-cid="11"]');
    const check=async(name,fn)=>{try{await fn();}catch(e){failures.push(width+' '+name+': '+e.message);}};
    const list=async(folder='all')=>{
      await page.evaluate(async f=>{while(STACK.at(-1)==='s-vaultchat')back();await openVault(STACK.at(-1)==='s-vault',f);},folder);
      await row.waitFor();
    };
    const settle=()=>page.waitForTimeout(180);
    const menu=async()=>{await row.click({button:'right'});await page.locator('#mo-vault-menu.show').waitFor();};
    const pin=()=>page.locator('#vaultMenuBody').getByText('Закрепить',{exact:false}).click();
    // No success from incomplete or mismatched receipts.
    for(const m of ['malformed','mismatch','unknown','transport','expired','pin','boot']){
      await list();mode=m;const n=writes.length,a=auth;await menu();await pin();await settle();
      await check(m,async()=>{assert.equal(writes.length,n+1);assert.equal(auth,a);assert.match(await toast.innerText(),/не подтверждено/i);assert.doesNotMatch(await toast.innerText(),/private fixture marker|Закреплён/i);});
    }
    await list();mode='';await menu();await pin();await settle();
    await check('legitimate pin without reply entitlement',async()=>assert.match(await toast.innerText(),/Закреплён/));
    // Stale menu held through credential rotation cannot mutate.
    await list();await menu();const n= writes.length;
    await page.evaluate(()=>{Telegram.WebApp.initData='fixture-b';TK='new-fixture';_deviceProof=_editorProof();});
    await pin();await settle();
    await check('stale menu',async()=>assert.equal(writes.length,n));
    // Renew status/list in current context; auto-read normal list requires matching timestamp.
    await list();mode='malformed';const n2=writes.length;await row.click();await page.locator('#vchatBody').getByText('История 11').waitFor();await settle();
    await check('malformed auto read',async()=>{assert.equal(writes.length,n2+1);assert.equal(await page.evaluate(()=>_VAULT_CHATS.find(c=>c.chat_id===11).unread),4);});
    await page.evaluate(()=>back());await row.waitFor();mode='';
    await row.click();await page.locator('#vchatBody').getByText('История 11').waitFor();await settle();
    await check('uncertain read not repeated on stale list',async()=>assert.equal(writes.length,n2+1));
    await list();mode='';await row.click();await page.locator('#vchatBody').getByText('История 11').waitFor();await settle();
    await check('confirmed auto read',async()=>assert.equal(await page.evaluate(()=>_VAULT_CHATS.find(c=>c.chat_id===11).unread),0));
    await page.locator('#vchat-head').click();const note=page.locator('#vaultNote');await note.waitFor();
    mode='malformed';await note.fill('fixture note');await page.getByText('Сохранить заметку',{exact:true}).click();await settle();
    await check('note receipt',async()=>{assert.equal(await note.inputValue(),'fixture note');assert.match(await toast.innerText(),/не подтверждено/i);});
    await page.evaluate(()=>{closeModal('mo-vault-info');});await page.locator('#vchat-head').click();await note.waitFor();
    mode='';await note.fill('note A');const seenNote=new Promise(r=>entered=r),bn=writes.length;
    await page.getByText('Сохранить заметку',{exact:true}).click();await seenNote;
    await note.fill('note B');await page.getByText('Сохранить заметку',{exact:true}).click();await settle();
    await check('different notes do not compete',async()=>{assert.equal(writes.length,bn+1);assert.equal(await note.inputValue(),'note B');});
    release();await settle();
    await check('older receipt does not clear B',async()=>assert.equal(await note.inputValue(),'note B'));
    mode='unknown';await note.fill('uncertain A');const oldNote=new Promise(r=>entered=r),un=writes.length;
    await page.getByText('Сохранить заметку',{exact:true}).click();await oldNote;
    await page.evaluate(()=>closeModal('mo-vault-info'));await page.locator('#vchat-head').click();await note.waitFor();
    await note.fill('unsaved B');release();await settle();
    mode='';await page.getByText('Сохранить заметку',{exact:true}).click();await settle();
    await check('unknown retires modal opened while pending',async()=>{assert.equal(writes.length,un+1);assert.equal(await note.inputValue(),'unsaved B');});
    await page.evaluate(()=>closeModal('mo-vault-info'));await page.locator('#vchat-head').click();await note.waitFor();
    mode='';await note.fill('confirmed note');await page.getByText('Сохранить заметку',{exact:true}).click();await settle();
    await check('valid note',async()=>assert.match(await toast.innerText(),/Заметка сохранена/));
    await page.evaluate(()=>{closeModal('mo-vault-info');});
    // Auxiliary navigation without a list receipt opens history, does not implicitly modify state.
    const n3=writes.length;await page.evaluate(()=>openVaultChat(22));await page.locator('#vchatBody').getByText('История 22').waitFor();await settle();
    await check('auxiliary opening',async()=>assert.equal(writes.length,n3));
    // Bulk stops on first unknown, no stale IDs after auth change during first request.
    await list('unread');mode='';holdChat=22;const row2=new Promise(r=>entered=r),db=writes.length;
    await page.getByText('Прочитать все (2)',{exact:false}).click();await row2;
    await page.getByText('Прочитать все (2)',{exact:false}).click();await settle();
    await check('second bulk click blocked during row2',async()=>assert.equal(writes.length,db+2));
    release();holdChat=null;await settle();
    await check('completed one batch',async()=>assert.equal(writes.length,db+2));
    await list('unread');mode='unknown';const before=writes.length;await page.getByText('Прочитать все (2)',{exact:false}).click();await settle();
    await check('bulk unknown',async()=>{assert.equal(writes.length,before+1);assert.match(await toast.innerText(),/Подтверждено: 0 из 2/);});
    await list('unread');mode='expired';const started=new Promise(r=>entered=r),a=auth,b=writes.length;
    await page.getByText('Прочитать все (2)',{exact:false}).click();await started;
    await page.evaluate(()=>{Telegram.WebApp.initData='fixture-c';TK='newer-fixture';_deviceProof=_editorProof();});release();await settle();
    await check('bulk retired',async()=>{assert.equal(writes.length,b+1);assert.equal(auth,a);});
    await list('waiting');mode='';await page.evaluate(()=>window.__holdConfirm=true);const beforeConfirm=writes.length;
    await page.getByText('Отметить все отвеченными (2)',{exact:false}).click();
    await page.waitForFunction(()=>typeof window.__heldConfirm==='function');
    const confirmationCount=await page.evaluate(()=>window.__confirmCount);
    await page.getByText('Отметить все отвеченными (2)',{exact:false}).click();await settle();
    await check('duplicate confirmation blocked',async()=>{assert.equal(await page.evaluate(()=>window.__confirmCount),confirmationCount);assert.equal(writes.length,beforeConfirm);});
    await page.evaluate(()=>{push('s-more');back();window.__heldConfirm(true);window.__holdConfirm=false;});await settle();
    await check('delayed confirmation retired',async()=>assert.equal(writes.length,beforeConfirm));
    await list('waiting');await page.evaluate(()=>window.__permit=true);const beforeValid=writes.length;
    await page.getByText('Отметить все отвеченными (2)',{exact:false}).click();await settle();
    await check('valid existing bulk',async()=>{assert.equal(writes.length,beforeValid+2);assert.match(await toast.innerText(),/Отмечено отвеченными: 2/);});
    readOnly=true;owner=2;await page.evaluate(()=>{VAULT_OWNER_ID=2;_vaultOwnerRevision++;});await list();
    const ro=writes.length;await row.click();await page.locator('#vchatBody').getByText('История 11').waitFor();await settle();
    await check('foreign read-only',async()=>{assert.equal(writes.length,ro);assert.deepEqual(errors,[]);assert.equal(await page.locator('#s-vaultchat').evaluate(el=>el.scrollWidth<=el.clientWidth),true);});
    console.log(width,'synthetic state requests',writes.length);await page.close();
  }
  assert.deepEqual(failures,[]);
}finally{if(browser)await browser.close();fs.rmSync(out,{recursive:true,force:true});}
