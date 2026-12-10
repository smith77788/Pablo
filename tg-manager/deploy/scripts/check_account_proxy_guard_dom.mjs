import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {chromiumOf,LAUNCH} from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'infr-proxy-guard-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    const p=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    p.setDefaultTimeout(5000);
    const writes=[],errors=[];
    const gate=()=>{let release,entered;const promise=new Promise(r=>release=r),seen=new Promise(r=>entered=r);return {promise,seen,release,entered};};
    let queue=[], writeGate=null, malformedAck=false;
    p.on('pageerror',e=>errors.push(e.message));
    await p.route('**/*',async route=>{
      const r=route.request(),u=new URL(r.url()),key=u.pathname;
      if(u.hostname!=='owned-proxy.test')return route.abort();
      if(key.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(key==='/api/miniapp/auth')return route.fulfill({json:{token:'synthetic-A',user_id:1}});
      if(key==='/api/miniapp/proxies'){
        const next=queue.shift()??{list:[]};
        next.g?.entered(); if(next.g)await next.g.promise;
        return route.fulfill(next.error?{status:422,json:{error:'Сбой списка'}}:{json:{proxies:next.list,total:next.total??next.list.length}});
      }
      if(r.method()==='POST'&&/^\/api\/miniapp\/account\/\d+\/proxy$/.test(key)){
        writes.push([key,r.postDataJSON(),r.headers().authorization]);
        const hold=writeGate;
        if(hold){hold.entered();await hold.promise;}
        return route.fulfill({json:malformedAck?{ok:true}:{ok:true,proxy_id:r.postDataJSON().proxy_id===null?null:Number(r.postDataJSON().proxy_id)}});
      }
      if(key.startsWith('/api/'))return route.fulfill({json:{ok:true}});
      const file=path.resolve(out,key.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.js':'application/javascript','.html':'text/html','.css':'text/css'}[path.extname(file)]});
    });
    await p.addInitScript(()=>{
      if(window.origin!=='http://owned-proxy.test')return;
      const noop=()=>{};window.__lzNoIdle=true;
      const wa={initData:'test-id',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',version:'8.0',
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    });
    await p.goto('http://owned-proxy.test/miniapp/');
    await p.waitForFunction(()=>!!TK);
    const sel=p.locator('#apxSel'), save=p.locator('#apxBtn'), modal=p.locator('#mo-acc-proxy');
    const g=gate();
    queue=[{g,list:[{id:11,label:'Тестовый'}]}];
    await p.evaluate(()=>{void openAccProxy(7,11);});
    await g.seen;
    assert.equal(await save.isDisabled(),true,'no save while the list is loading');
    g.release();
    await sel.locator('option[value="11"]').waitFor({state:'attached'});
    assert.equal(await sel.inputValue(),'11');
    assert.equal(await save.isDisabled(),true,'unchanged selection is not a write');
    queue=[{error:true}];
    await p.evaluate(()=>openAccProxy(7,11));
    assert.equal(await save.isDisabled(),true,'list failure cannot authorize removal');
    assert.match(await modal.innerText(),/Не удалось загрузить|Сбой списка/);
    assert.deepEqual(writes,[]);
    const stale=gate();
    queue=[{g:stale,list:[{id:33,label:'Старое значение'}]},{list:[{id:22,label:'Текущий выбор'}]}];
    await p.evaluate(()=>{void openAccProxy(7,33);});
    await stale.seen;
    await p.evaluate(()=>openAccProxy(8,99));
    assert.match(await modal.innerText(),/Текущий прокси остаётся/);
    assert.equal(await save.isDisabled(),true);
    stale.release();
    await p.waitForTimeout(80);
    assert.equal(await sel.locator('option[value="33"]').count(),0);
    assert.equal(await sel.locator('option[value="22"]').count(),1);
    await sel.selectOption('22');
    assert.equal(await save.isEnabled(),true);
    await p.evaluate(()=>{TK='synthetic-B';window.dispatchEvent(new Event('focus'));});
    assert.equal(await modal.isVisible(),false);
    assert.equal(await sel.locator('option[value="22"]').count(),0);
    assert.deepEqual(writes,[]);
    queue=[{list:[{id:22,label:'Новый выбор'}]}];
    await p.evaluate(()=>openAccProxy(8,99));
    await sel.selectOption('22');
    const ack=p.waitForResponse(r=>r.url().endsWith('/account/8/proxy')&&r.request().method()==='POST');
    await save.click();
    await ack;
    assert.deepEqual(writes,[['/api/miniapp/account/8/proxy',{proxy_id:'22'},'Bearer synthetic-B']]);
    await modal.waitFor({state:'hidden'});
    const savedBeforeLeave=gate();
    writeGate=savedBeforeLeave;
    queue=[{list:[{id:44,label:'Прежний редактор'}]},{list:[{id:55,label:'Новый редактор'}]}];
    await p.evaluate(()=>openAccProxy(9,12));
    await sel.selectOption('44');
    await save.click();
    await savedBeforeLeave.seen;
    await p.evaluate(()=>openAccProxy(10,55));
    const oldAck=p.waitForResponse(r=>r.url().endsWith('/account/9/proxy')&&r.request().method()==='POST');
    savedBeforeLeave.release();
    await oldAck;
    await p.waitForTimeout(80);
    assert.equal(await modal.isVisible(),true,'older accepted write cannot close the new editor');
    assert.equal(await sel.inputValue(),'55');
    assert.equal(await save.isDisabled(),true);
    assert.deepEqual(writes[1],['/api/miniapp/account/9/proxy',{proxy_id:'44'},'Bearer synthetic-B']);
    assert.equal(writes.length,2);
    writeGate=null;
    queue=[{list:[{id:22,label:'Один'},{id:22,label:'Повтор'}]}];
    await p.evaluate(()=>openAccProxy(10,55));
    assert.equal(await save.isDisabled(),true);
    assert.match(await modal.innerText(),/Ошибка загрузки/);
    queue=[{list:[{id:55,label:'Первоначальный'},{id:66,label:'Другой'}]}];
    await p.evaluate(()=>openAccProxy(10,55));
    await sel.selectOption('66');
    malformedAck=true;
    await save.click();
    await modal.getByText(/Не удалось подтвердить изменение/).waitFor();
    assert.equal(await modal.isVisible(),true,'an incomplete acknowledgement is not success');
    assert.equal(await save.isDisabled(),true,'require a read before retrying an unconfirmed change');
    assert.equal(writes.length,3);
    assert.deepEqual(errors,[]);
    assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
    await p.close();
    console.log(width+'px: account route selection guards PASS');
  }
} finally {await browser?.close();fs.rmSync(out,{recursive:true,force:true});}
