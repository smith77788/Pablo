import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const temp=fs.mkdtempSync(path.join(os.tmpdir(),'reg-history-'));
const widthOnly=Number(process.argv[2]);
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',temp]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    if(widthOnly&&widthOnly!==width)continue;
    const page=await browser.newPage({viewport:{width,height:750},serviceWorkers:'block'});
    page.setDefaultTimeout(4000);
    const calls=[], writes=[], errors=[];
    const packet=(name,id,total=2)=>({total,checks:[{entity_id:id,entity_name:name,entity_type:'channel',
      reg_date:'2024-09-27',lower_bound_only:true,method_label:'Не точная дата'}]});
    let firstMore, delivered, firstMoreStarted, releaseAway, startedAway;
    const gate=new Promise(resolve=>firstMore=resolve);
    const done=new Promise(resolve=>delivered=resolve);
    const started=new Promise(resolve=>firstMoreStarted=resolve);
    const awayGate=new Promise(resolve=>releaseAway=resolve);
    const awayStarted=new Promise(resolve=>startedAway=resolve);
    let first=0, more=0, renew=false, authCalls=0;
    page.on('pageerror',e=>{
      if(!e.message.startsWith("Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed"))errors.push(e.message);
    });
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url()),p=u.pathname;
      if(u.hostname!=='history.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'text/javascript',body:''});
      if(p==='/api/miniapp/auth'){
        authCalls++;
        return route.fulfill({json:{token:renew?'renewed':'synthetic',user_id:1}});
      }
      if(p==='/api/miniapp/reg_check/history'){
        const off=Number(u.searchParams.get('offset'));
        calls.push(off);
        if(off===0){
          first++;
          if(first===1)return route.fulfill({json:packet('Старая страница',1)});
          if(first===2)return route.fulfill({json:packet('Новая страница',2)});
          if(first===3) {
            startedAway();await awayGate;
            return route.fulfill({status:401,json:{error:'Сеанс истёк'}});
          }
          return route.fulfill({json:{total:0,checks:[]}});
        }
        assert.equal(off,1);
        more++;
        if(more===1){
          firstMoreStarted();
          await gate;
          await route.fulfill({json:packet('Просроченная страница',3)});
          delivered();
          return;
        }
        if(more===2)return route.fulfill({status:500,json:{error:'Новый запрос недоступен'}});
        if(more===3)return route.fulfill({json:{total:5,checks:'not-an-array'}});
        if(more===4)return route.fulfill({json:{total:3,checks:[]}});
        if(more===5){renew=true;return route.fulfill({status:401,json:{error:'Сеанс истёк'}});}
        assert.equal(req.headers().authorization,'Bearer renewed');
        return route.fulfill({json:packet('Точная вторая страница',4)});
      }
      if(p==='/api/miniapp/reg_check'&&req.method()!=='GET')writes.push(p);
      if(p.startsWith('/api/'))return route.fulfill({json:{ok:true}});
      const rel=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(temp,rel);
      if(!file.startsWith(temp+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.html':'text/html','.js':'text/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(()=>{
      if(window!==top)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'synthetic',initDataUnsafe:{user:{id:1}},version:'8.0',platform:'android',colorScheme:'dark',themeParams:{},
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
        BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','synthetic');
    });
    await page.goto('https://history.test/miniapp/');
    const screen=page.locator('#s-regcheck');
    const history=screen.locator('#regCheckList');
    await page.evaluate(()=>{ void openRegCheck(); });
    await history.getByText('Старая страница',{exact:false}).waitFor();
    await screen.getByRole('button',{name:/Показать ещё/}).click();
    await started;
    await page.evaluate(()=>{ back(); void openRegCheck(); });
    await history.getByText('Новая страница',{exact:false}).waitFor();
    firstMore();await done;
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.match(await history.innerText(),/Новая страница/,'obsolete page overwrote reopened history');
    assert.doesNotMatch(await history.innerText(),/Просроченная|Старая страница/);
    await screen.getByRole('button',{name:/Показать ещё/}).evaluate(btn=>{btn.click();btn.click();});
    await screen.getByRole('button',{name:/Повторить/}).waitFor();
    await history.getByText('Новая страница',{exact:false}).waitFor();
    assert.deepEqual(calls,[0,1,0,1],'one request on double tap');
    await screen.getByRole('button',{name:/Повторить/}).click();
    await screen.getByRole('button',{name:/Повторить/}).waitFor();
    await history.getByText('Новая страница',{exact:false}).waitFor();
    await screen.getByRole('button',{name:/Повторить/}).click();
    await screen.getByRole('button',{name:/Повторить/}).waitFor();
    await screen.getByRole('button',{name:/Повторить/}).click();
    await history.getByText('Точная вторая страница',{exact:false}).waitFor();
    assert.equal(await history.locator('.card').count(),2);
    assert.match(await history.innerText(),/не раньше/);
    assert.equal(await screen.getByRole('button',{name:/Показать ещё/}).count(),0);
    assert.deepEqual(calls,[0,1,0,1,1,1,1,1]);
    const authBeforeBack=authCalls;
    await page.evaluate(()=>{ back(); window.pendingHistoryTest=openRegCheck(); });
    await awayStarted;
    await page.evaluate(()=>back());
    releaseAway();
    await page.evaluate(()=>window.pendingHistoryTest);
    assert.equal(authCalls,authBeforeBack,'abandoned view cannot renew expired session');
    assert.deepEqual(calls,[0,1,0,1,1,1,1,1,0],'abandoned view cannot make a retry');
    await page.evaluate(()=>{ void openRegCheck(); });
    await history.getByText('История пуста',{exact:true}).waitFor();
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,calls,synthetic:true}));
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(temp,{recursive:true,force:true});
}
