// CRM Today loaded through a real deep-link entry into the production-lazy build.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
let dir,browser,server;
before(async()=>{
  dir=fs.mkdtempSync(path.join(os.tmpdir(),'crm-today-order-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(*sys.argv[1:])',
    path.join(root,'mini_app'),dir],{cwd:root});
  server=http.createServer((req,res)=>{
    const u=new URL(req.url,'http://local');
    if(u.pathname.startsWith('/api/')){
      const body=u.pathname==='/api/miniapp/auth'?{token:'fixture-bearer'}:
        u.pathname==='/api/miniapp/url_ticket'?{ticket:'fixture-ticket'}:{ok:true,items:[],rows:[],stats:{}};
      res.writeHead(200,{'Content-Type':'application/json'}); return res.end(JSON.stringify(body));
    }
    const file=path.resolve(dir,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
    if(!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()){
      res.writeHead(404); return res.end();
    }
    res.writeHead(200,{'Content-Type':file.endsWith('.js')?'application/javascript':
      file.endsWith('.css')?'text/css':'text/html'}); res.end(fs.readFileSync(file));
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{
  await browser?.close();
  server?.closeAllConnections();
  if(server) await new Promise(resolve=>server.close(resolve));
  if(dir) fs.rmSync(dir,{recursive:true,force:true});
});
const endpoint='/api/miniapp/sales/autopilot';
const admin={agent_hosts:{free:false,admin:true,candidates:[{bot_id:11,username:'old_fixture_host'}]}};
const ordinary={agent_hosts:{free:false,admin:false,candidates:[]}};
async function setup(t,width,resolveRead){
  const page=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true});
  t.after(()=>page.close());
  page.setDefaultTimeout(5000);
  const writes=[],errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url());
    if(u.pathname.endsWith('/telegram-web-app.js'))
      return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='127.0.0.1') return r.abort();
    if(req.method()!=='GET'&&!['/api/miniapp/auth','/api/miniapp/url_ticket'].includes(u.pathname)){
      writes.push(u.pathname);
      return r.abort();
    }
    if(u.pathname===endpoint) return resolveRead(r);
    return r.continue();
  });
  await page.addInitScript(()=>{
    if(window!==window.top) return;
    const noop=()=>{};
    window.__lzNoIdle=true;
    const wa={initData:'fixture-proof',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},
      colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',
      isVersionAtLeast:()=>true,ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
      HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:f=>{window.fixtureBack=f;}}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    localStorage.setItem('infragram_session_token','fixture-bearer');
  });
  await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/#obj:crm.today`);
  const screen=page.locator('#s-autopilot');
  await screen.waitFor();
  return {page,screen,writes,errors};
}
for(const width of [320,390]){
  for(const outcome of ['role','error']) test(`${width}px: CRM deep link retains the newest role result after late ${outcome}`,{timeout:15000},async t=>{
    let calls=0, saved, ready;
    const initial=new Promise(r=>{ready=r;});
    const {page,screen,writes,errors}=await setup(t,width,r=>{
      calls++;
      if(calls===1){saved=r; ready(); return;}
      return r.fulfill({json:ordinary});
    });
    await initial;
    assert.ok(saved,'expected initial CRM GET');
    await screen.getByRole('button',{name:'Обновить'}).tap();
    const unavailable=screen.getByText(/Адреса сейчас недоступны/);
    await unavailable.waitFor();
    const late=page.waitForResponse(r=>r.url().endsWith(endpoint));
    await saved.fulfill(outcome==='role'?{json:admin}:{status:403,json:{error:'fixture-denied'}});
    await (await late).finished();
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await unavailable.isVisible(),true,'older response replaced the newer role result');
    assert.equal(await screen.getByRole('button',{name:'Сделать хозяином адресов'}).count(),0);
    await page.evaluate(()=>window.fixtureBack());
    await screen.waitFor({state:'hidden'});
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
  });
  test(`${width}px: a current authorized result shows the host control without writing`,{timeout:15000},async t=>{
    const {screen,writes,errors}=await setup(t,width,r=>r.fulfill({json:admin}));
    await screen.getByRole('button',{name:'Сделать хозяином адресов'}).waitFor();
    assert.equal(await screen.locator('#apHostBot').inputValue(),'11');
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
  });
  test(`${width}px: a retired proof cannot render a pending role result`,{timeout:15000},async t=>{
    let saved, ready, calls=0;
    const initial=new Promise(resolve=>{ready=resolve;});
    const {page,screen,writes,errors}=await setup(t,width,r=>{
      if(++calls===1){saved=r; ready(); return;}
      return r.fulfill({json:ordinary});
    });
    await initial;
    await page.evaluate(()=>{window.Telegram.WebApp.initData='replacement-proof';});
    const late=page.waitForResponse(r=>r.url().endsWith(endpoint));
    await saved.fulfill({json:admin});
    await (await late).finished();
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await screen.getByRole('button',{name:'Сделать хозяином адресов'}).count(),0);
    await screen.getByRole('button',{name:'Обновить'}).tap();
    await screen.getByText(/Адреса сейчас недоступны/).waitFor();
    assert.equal(calls,2);
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
  });
  test(`${width}px: current error permits an explicit read retry`,{timeout:15000},async t=>{
    let calls=0;
    const {screen,writes,errors}=await setup(t,width,r=>
      r.fulfill(++calls===1?{status:403,json:{error:'fixture-denied'}}:{json:ordinary}));
    await screen.getByText('Не удалось загрузить',{exact:true}).waitFor();
    await screen.getByRole('button',{name:'Повторить'}).tap();
    await screen.getByText(/Адреса сейчас недоступны/).waitFor();
    assert.equal(calls,2);
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
  });
}
