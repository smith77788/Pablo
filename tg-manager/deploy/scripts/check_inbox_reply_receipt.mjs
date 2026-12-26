// Actual production-lazy Inbox, mobile tap path, synthetic same-origin receipts only.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'inbox-receipt-'));
const thread={name:'Проверочный клиент',peer_user_id:123,waiting:true,channels:[{source:'relay',bot_id:7,label:'Тест'}]};
let phase='unknown', sent=0, reads=0;
const server=http.createServer(async(req,res)=>{
  const u=new URL(req.url,'http://local');
  if(u.pathname.startsWith('/api/')){
    let status=200, data={ok:true,items:[],rows:[],stats:{}};
    if(u.pathname==='/api/miniapp/auth')data={token:'stub-a'};
    if(u.pathname==='/api/miniapp/inbox')data={threads:[thread],total:1,waiting:1,unread:0};
    if(u.pathname==='/api/miniapp/inbox/123'){
      assert.equal(req.method,'GET');reads++;
      data={messages:[{direction:'in',text:'Проверочное сообщение'}]};
    }
    if(u.pathname==='/api/miniapp/inbox/123/reply'){
      assert.equal(req.method,'POST');
      let raw=''; for await(const chunk of req)raw+=chunk;
      const body=JSON.parse(raw);
      assert.equal(body.bot_id,7);assert.ok(['Синтетический черновик','Новый синтетический черновик'].includes(body.text));
      sent++;
      if(phase==='unknown')data={};
      else if(phase==='partial'||phase==='forged'){
        status=503;data={ok:false,code:'delivery_record_unavailable',delivery:'confirmed',journal:phase==='partial'?'unconfirmed':'confirmed',error:'Проверочный текст сервера'};
      }else if(phase==='http-unknown'){
        status=503;data={ok:false,code:'delivery_unknown',delivery:'unknown',error:'Проверочный текст сервера'};
      }else data={ok:true};
    }
    if(u.pathname==='/api/miniapp/templates')data={templates:[],total:0};
    res.writeHead(status,{'Content-Type':'application/json'});return res.end(JSON.stringify(data));
  }
  const file=path.resolve(dir,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
  if(!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()){res.writeHead(404);return res.end();}
  res.writeHead(200,{'Content-Type':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html'});
  res.end(fs.readFileSync(file));
});
let browser;
try{
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(*sys.argv[1:])',path.join(root,'mini_app'),dir],{cwd:root});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    phase='unknown';sent=reads=0;
    const page=await browser.newPage({viewport:{width,height:850},isMobile:true,hasTouch:true});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(7000);
    await page.route('**/*',r=>{
      const u=new URL(r.request().url());
      if(u.hostname!=='127.0.0.1')return r.abort();
      if(u.pathname.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
      return r.continue();
    });
    await page.addInitScript(()=>{
      if(window!==window.top)return;
      window.__lzNoIdle=true;const noop=()=>{};
      const wa={initData:'stub-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
    await page.evaluate(()=>openInbox(false));
    await page.getByRole('button',{name:/Проверочный клиент/}).tap();
    const editor=page.locator('#s-inboxthread-body #ibReplyText');
    const send=page.getByRole('button',{name:'Отправить через бота',exact:true});
    await editor.fill('Синтетический черновик');
    await send.tap();
    if(process.env.INBOX_RECEIPT_BASELINE){
      await page.getByText('Отправлено',{exact:true}).waitFor();
      await page.waitForFunction(()=>document.querySelector('#s-inboxthread-body #ibReplyText')?.value==='');
      assert.equal(await editor.inputValue(),'');
      assert.equal(sent,1);
      console.log(width,'RED malformed receipt acknowledged, draft cleared');
    }else{
      await page.getByText(/Проверьте переписку перед повтором/).waitFor();
      assert.equal(await editor.inputValue(),'Синтетический черновик');
      assert.equal(await page.evaluate(()=>loadDraft('inbox_123')),'Синтетический черновик');
      assert.equal(sent,1);assert.equal(reads,1);
      assert.equal(await page.getByText('Отправлено',{exact:true}).count(),0);
      phase='ok';
      await send.tap();
      await page.getByText('Отправлено',{exact:true}).waitFor();
      await page.waitForFunction(()=>document.querySelector('#s-inboxthread-body #ibReplyText')?.value==='');
      assert.equal(sent,2);assert.equal(await page.evaluate(()=>loadDraft('inbox_123')),'');
      await editor.fill('Синтетический черновик');
      for(const ambiguous of ['http-unknown','forged']){
        phase=ambiguous;await send.tap();
        await page.waitForFunction(()=>!_ibSending.size);
        await page.getByText(/Проверьте переписку перед повтором/).waitFor();
        assert.equal(await editor.inputValue(),'Синтетический черновик');
        assert.equal(await page.locator('#ibReplyReceipt:visible').count(),0);
      }
      assert.equal(sent,4);
      phase='partial';await send.tap();
      await page.waitForFunction(()=>!_ibSending.size);
      if(process.env.INBOX_PARTIAL_BASELINE){
        await page.getByText(/Проверьте переписку перед повтором/).waitFor();
        await send.tap();
        await page.waitForFunction(()=>!_ibSending.size);
        assert.equal(sent,6);
        console.log(width,'RED confirmed delivery reported uncertain and identical reply resent');
        await page.close();continue;
      }
      const warning=page.locator('#s-inboxthread-body #ibReplyReceipt');
      await warning.waitFor({state:'visible'});
      assert.match(await warning.textContent(),/Не отправляйте его повторно/);
      assert.equal(await editor.inputValue(),'Синтетический черновик');
      assert.equal(await page.evaluate(()=>loadDraft('inbox_123')),'Синтетический черновик');
      assert.equal(sent,5);
      await send.tap();
      await page.waitForFunction(()=>!_ibSending.size);
      assert.equal(sent,5,'confirmed delivery must not send identical draft again');
      await page.evaluate(()=>refreshInboxThread());
      await warning.waitFor({state:'visible'});
      assert.equal(await editor.inputValue(),'Синтетический черновик');
      await send.tap();await page.waitForFunction(()=>!_ibSending.size);
      assert.equal(sent,5,'reopened thread must retain receipt');
      phase='ok';await editor.fill('Новый синтетический черновик');
      await send.tap();
      await page.waitForFunction(()=>document.querySelector('#s-inboxthread-body #ibReplyText')?.value==='');
      assert.equal(sent,6,'different draft is still usable');
      await editor.fill('Синтетический черновик');
      await page.evaluate(()=>{_deviceProof='retired-fixture-proof'});
      await send.tap();
      await page.getByText(/Сеанс изменился/).waitFor();
      assert.equal(sent,6);assert.equal(await editor.inputValue(),'Синтетический черновик');
      console.log(width,'GREEN unknown receipt preserves draft, confirmed missing journal blocks same draft, positive clears, stale proof blocks write');
    }
    assert.deepEqual(errors,[]);
    await page.close();
  }
}finally{
  if(browser)await browser.close();
  server.close();fs.rmSync(dir,{recursive:true,force:true});
}
