// Production lazy browser; session rows and all routes are synthetic.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {after,before,test} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
let output,browser;
before(async()=>{
  output=fs.mkdtempSync(path.join(os.tmpdir(),'account-session-read-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(output)fs.rmSync(output,{recursive:true,force:true});});
const flush=p=>p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
const body={ok:true,can_close:false,sessions:[{hash:'-9223372036854770001',device:'Тестовый телефон'}]};
for(const width of [320,390]) {
  test(width+'px renders exact owner sessions after same-proof renewal and fences stale reads',async t=>{
    const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block'});
    t.after(()=>p.close());
    const pending=[],writes=[],errors=[];
    let auth=0;
    p.on('pageerror',e=>{
      // Chromium forbids ServiceWorker in the app's sandboxed helper frame.
      // Keep every other error (including main-frame and lazy module errors).
      if(!e.message.includes("Service worker is disabled because the context is sandboxed and lacks the 'allow-same-origin' flag"))errors.push(e.message);
    });
    p.setDefaultTimeout(3100);
    await p.route('**/*',async r=>{
      const u=new URL(r.request().url()), url=u.pathname;
      if(url.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
      if(u.hostname!=='fixture.invalid'||r.request().resourceType()==='document'&&r.request().frame().parentFrame())return r.abort();
      if(url==='/api/miniapp/auth')return r.fulfill({json:{token:'test-owner-'+(++auth)}});
      if(/^\/api\/miniapp\/account\/\d+\/sessions$/.test(url)){
        const res=await new Promise(reply=>pending.push({reply,url,token:r.request().headers().authorization}));
        return r.fulfill(res);
      }
      if(url.includes('/session/')||url.endsWith('/security/close_foreign')){
        writes.push(url);return r.abort();
      }
      if(url==='/api/miniapp/account/19')return r.fulfill({json:{account:{id:19,first_name:'Тестовый аккаунт'}}});
      if(url.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
      const file=path.resolve(output,url.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())return r.fulfill({status:404});
      return r.fulfill({path:file});
    });
    await p.addInitScript(()=>{
      if(window.top!==window.self) return;
      const noop=()=>{};
      window.__lzNoIdle=true;
      const wa=window.fixtureWa={initData:'proof-a',initDataUnsafe:{user:{id:1}},colorScheme:'dark',
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    });
    await p.goto('https://fixture.invalid/miniapp/');
    await p.waitForFunction(()=>typeof TK==='string' && !!_deviceProof);
    const open=()=>p.evaluate(()=>{openAccountSessions('19');});
    const list=p.locator('#accsess-body'), target='/api/miniapp/account/19/sessions';
    const request=async (i,expected=target)=>{
      const end=Date.now()+2300;
      while(pending.length<=i&&Date.now()<end)await new Promise(r=>setTimeout(r,12));
      assert.equal(pending.length,i+1);
      assert.equal(pending[i].url,expected);
      return pending[i];
    };
    const complete=async(q,status,json)=>{
      const response=p.waitForResponse(r=>new URL(r.url()).pathname===q.url&&r.status()===status);
      q.reply({status,json});await (await response).finished();await flush(p);
    };
    await p.evaluate(()=>{openAccount(19);});
    await p.locator('#acd-body').getByRole('button',{name:/Сеансы/}).tap();
    const q=await request(0);assert.equal(q.token,'Bearer test-owner-1');
    await complete(q,401,{error:'expired'});
    const next=await request(1);assert.equal(next.token,'Bearer test-owner-2');
    await complete(next,200,body);
    await list.getByText('Тестовый телефон').waitFor();
    assert.equal(auth,2);

    await p.getByRole('button',{name:'Обновить',exact:true}).filter({visible:true}).tap();
    const stale=await request(2);
    await p.evaluate(()=>{fixtureWa.initData='proof-b';});
    await complete(stale,401,{error:'expired'});
    await list.getByText('Сеанс изменился',{exact:false}).waitFor();
    assert.equal(auth,2,'a stale 401 may not renew');
    assert.equal(await list.getByText('Тестовый телефон').count(),0);
    assert.equal(await list.getByText('Повторить').count(),0);
    await p.getByRole('button',{name:'Обновить',exact:true}).filter({visible:true}).tap();
    await flush(p);
    assert.equal(pending.length,3,'old header address must not become a fresh session request');

    // Test an independent new screen entry with the original verified proof.
    await p.evaluate(()=>{fixtureWa.initData='proof-a';back();});
    await open();
    const hidden=await request(3);
    await p.evaluate(()=>push('s-notifications'));
    await complete(hidden,401,{error:'expired'});
    await p.evaluate(()=>back());
    await list.getByText('Загрузка остановлена',{exact:false}).waitFor();
    assert.equal(auth,2);

    // Reopening the singleton over a nested screen cannot rebind the old Back slot.
    await p.evaluate(()=>{push('s-notifications');openAccountSessions('27');});
    const replaced=await request(4,'/api/miniapp/account/27/sessions');
    await p.evaluate(()=>{back();back();});
    await complete(replaced,200,body);
    await list.getByText('Откройте сеансы заново',{exact:false}).waitFor();
    await p.getByRole('button',{name:'Обновить',exact:true}).filter({visible:true}).tap();
    await flush(p);
    assert.equal(pending.length,5);

    await open();
    const denied=await request(5);
    await complete(denied,403,{error:'Недоступно для владельца'});
    await list.getByText('Недоступно для владельца').waitFor();
    assert.equal(await list.getByText('Чужих сеансов нет').count(),0);
    await list.getByRole('button',{name:/Повторить/}).tap();
    const malformed=await request(6);
    await complete(malformed,200,{ok:true,sessions:[{hash:9223372036854770001,device:'Неточный токен'}]});
    await list.getByText('Список сеансов не подтверждён').waitFor();
    assert.equal(await list.getByText('Неточный токен').count(),0);
    await list.getByRole('button',{name:/Повторить/}).tap();
    const empty=await request(7);
    await complete(empty,200,{ok:true,sessions:[]});
    await list.getByText('Чужих сеансов нет').waitFor();
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
  });
}
