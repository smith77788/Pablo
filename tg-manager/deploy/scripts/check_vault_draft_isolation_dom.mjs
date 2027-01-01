// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-vault-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import os,sys; build_dir(os.environ.get("VAULT_DRAFT_SOURCE_DIR","mini_app"),sys.argv[1],lazy=os.environ.get("VAULT_DRAFT_FULL")!="1")', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));


    const releases = new Map(), entered = new Set(), writes = [];
    let phase = '', older = 0, exports = 0;
    const wait = async key => {
      entered.add(key);
      await new Promise(resolve => releases.set(key, resolve));
      entered.delete(key);
    };
    const enteredReq = key => new Promise((resolve,reject)=>{
      const t=Date.now();
      const id=setInterval(()=>{
        if (entered.has(key)) {clearInterval(id);resolve();}
        else if(Date.now()-t>4000) {clearInterval(id);reject(new Error('Missing request '+key));}
      },10);
    });
    const chat = cid=>({chat_id:cid,peer_name:cid===11?'Алиса':'Борис',total:3});
    const msg = (value,has_more=false)=>({messages:[{msg_id:1,text:value,direction:'in',media_label:'Файл',media_name:'fixture.txt',media_size:5,has_media:true}],has_more});
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url()), pathname=url.pathname;
      if (url.hostname!=='vault.test') return route.abort();
      if (pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (pathname.startsWith('/api/')){
        if (pathname.endsWith('/auth')) return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (pathname.endsWith('/vault/status')) return route.fulfill({json:{connected:true,can_reply:true,owner_id:1,viewer_id:1}});
        if (pathname.endsWith('/vault/dialogs')) return route.fulfill({json:{chats:[chat(11),chat(22)],counts:{all:2}}});
        if (pathname.includes('/vault/media/')) return route.fulfill({contentType:'application/octet-stream',body:'fixture-media'});
        if (pathname.endsWith('/vault/export')) return ++exports===1 ? route.fulfill({status:401,json:{error:'Expired'}}) : route.fulfill({contentType:'text/html',body:'<p>Synthetic report</p>'});
        if (pathname.endsWith('/templates')) return route.fulfill({json:{templates:[{id:7,name:'Персональный',template:{text:'Для {username}'}}]}});
        const match=pathname.match(/chat\/(11|22)\/(messages|info|reply)$/);
        if(match){
          const [,id,action]=match;
          if(action==='reply'){
            writes.push({id,text:req.postDataJSON().text});
            await wait('reply');
            return route.fulfill(phase==='fail' ? {status:400,json:{error:'Тестовый отказ',code:'reply_rejected'}} : {json:{ok:true,message_id:7}});
          }
          if(action==='info') {
            if(phase==='template') await wait('template');
            return route.fulfill({json:{...chat(+id),peer_username:id==='11'?'alice':'boris'}});
          }
          if (url.searchParams.has('offset')) {
            older++;
            await wait('older');
            return route.fulfill({json:msg('СТАРАЯ '+id)});
          }
          if(id==='11'&&phase==='late') await wait('late');
          return route.fulfill({json:msg(id==='11'?'ИСТОРИЯ АЛИСЫ':'ИСТОРИЯ БОРИСА',id==='11')});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=pathname.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file)) return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      window.__vaultCacheModes=[];
      const rawFetch=window.fetch;
      window.fetch=function(input,options){
        const url=String(input?.url||input);
        if(url.includes('/vault/media/')||url.includes('/vault/export')) window.__vaultCacheModes.push(options?.cache||'default');
        return rawFetch.call(this,input,options);
      };
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);


    await page.goto('http://vault.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const input=page.locator('#vchatInput'), body=page.locator('#vchatBody');
    const show=async (id)=>page.evaluate(cid=>{ openVaultChat(cid); },id);
    const history=async name=>body.getByText('ИСТОРИЯ '+name,{exact:true}).waitFor();
    await page.waitForFunction(()=>TK&&_deviceProof===_editorProof());
    await page.evaluate(async()=>{await openVault();});
    phase='late';
    await show(11); await enteredReq('late');
    await input.fill('Незаконченный ответ Алисе');
    await show(22); await history('БОРИСА');
    const transfer=await input.inputValue();
    await input.fill('Отдельный черновик Борису');
    const late=page.waitForResponse(r=>r.url().includes('/chat/11/messages'));
    releases.get('late')(); await late;
    await page.evaluate(()=>new Promise(requestAnimationFrame));
    const crossed=(await body.textContent()).includes('ИСТОРИЯ АЛИСЫ');
    if(process.env.VAULT_BASELINE){
      assert.equal(transfer,'Незаконченный ответ Алисе');
      assert.equal(crossed,true);
      console.log(width,theme,{draftTransferred:true,staleHistoryReplacedCurrent:true});
      await page.close();continue;
    }
    assert.equal(transfer,'');
    assert.equal(crossed,false);
    phase='';
    await show(11); await history('АЛИСЫ');
    assert.equal(await input.inputValue(),'Незаконченный ответ Алисе');
    await page.evaluate(()=>{loadOlderVaultMessages();loadOlderVaultMessages();});
    await enteredReq('older');
    await show(22);await history('БОРИСА');
    const prev=page.waitForResponse(r=>r.url().includes('offset='));
    releases.get('older')();await prev;
    await page.evaluate(()=>new Promise(requestAnimationFrame));
    assert.equal(older,1);
    assert.equal((await body.textContent()).includes('СТАРАЯ'),false);
    assert.equal(await input.inputValue(),'Отдельный черновик Борису');
    await show(11); await history('АЛИСЫ');
    phase='template';
    await page.locator('#vchatQuick').getByText('Персональный').click();
    await enteredReq('template');
    await show(22); await history('БОРИСА');
    const info=page.waitForResponse(r=>r.url().includes('/chat/11/info'));
    releases.get('template')();await info;
    await page.evaluate(()=>new Promise(requestAnimationFrame));
    assert.equal(await input.inputValue(),'Отдельный черновик Борису');
    phase='pending';
    await show(11); await history('АЛИСЫ');
    await page.evaluate(()=>{sendVaultReply();sendVaultReply();});
    await enteredReq('reply');
    await show(22); await history('БОРИСА');
    await input.fill('Пока идёт предыдущий запрос');
    const reply=page.waitForResponse(r=>r.url().endsWith('/reply?owner_id=1'));
    releases.get('reply')();await reply;
    await page.evaluate(()=>new Promise(requestAnimationFrame));
    assert.equal(await input.inputValue(),'Пока идёт предыдущий запрос');
    assert.deepEqual(writes,[{id:'11',text:'Незаконченный ответ Алисе'}]);
    await show(11); await history('АЛИСЫ');
    assert.equal(await input.inputValue(),'');
    phase='fail';
    await show(22); await history('БОРИСА');
    await page.evaluate(()=>{sendVaultReply();}); await enteredReq('reply');
    const fail=page.waitForResponse(r=>r.status()===400&&r.url().includes('/reply'));
    releases.get('reply')(); await fail;
    await page.waitForFunction(()=>!document.getElementById('vchatInput').disabled);
    assert.equal(await input.inputValue(),'Пока идёт предыдущий запрос');
    await page.evaluate(()=>{VAULT_OWNER_ID=2; VAULT_READ_ONLY=true; VAULT_CAN_REPLY=false;});
    await show(22); await history('БОРИСА');
    assert.equal(await input.inputValue(),'');
    assert.equal(await input.isVisible(),false);
    await page.evaluate(()=>{sendVaultReply();});
    assert.equal(writes.length,2);
    await page.evaluate(()=>{VAULT_OWNER_ID=1; VAULT_READ_ONLY=false; VAULT_CAN_REPLY=true;});
    await show(22); await history('БОРИСА');
    assert.equal(await input.inputValue(),'Пока идёт предыдущий запрос');
    const visible=await page.locator('#s-vaultchat').evaluate(el=>el.scrollWidth <= el.clientWidth);
    assert.equal(visible,true);
    await body.locator('.link-tap').first().click();
    const overlay=page.locator('#vmediaOverlay');
    await overlay.getByText('Файл готов к сохранению').waitFor();
    await overlay.getByRole('button',{name:'Закрыть'}).click();
    await page.locator('#vchat-head').click();
    const exportButton=page.locator('#mo-vault-info').getByRole('button',{name:/Экспорт/});
    const download=page.waitForEvent('download');await exportButton.click();
    await (await download).delete();
    assert.deepEqual(await page.evaluate(()=>window.__vaultCacheModes),['no-store','no-store','no-store']);
    assert.equal(exports,2);
    assert.deepEqual(errors,[]);
    console.log(width,theme,{draftsSeparated:true,lateHistoryRejected:true,pagingRequests:older,lateTemplateRejected:true,lateReplySafe:true,failedReplyPreserved:true});
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
