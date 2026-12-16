import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

// Production-lazy DOM. Every request is synthetic or blocked, including all writes.
const output=fs.mkdtempSync(path.join(os.tmpdir(),'infr-bulk-receipt-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    const page=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    const writes=[], errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    let p=0;
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='bulk-receipt.test')return route.abort();
      if(url.pathname.startsWith('/api/')){
        if(url.pathname==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
        if(url.pathname==='/api/miniapp/operations/pause'){
          writes.push(req.method()+':pause');
          return route.fulfill({json:++p===1?{paused:1,pause_requested:3,running_pause_requested:1}
            :{paused:0,pause_requested:2}});
        }
        if(url.pathname==='/api/miniapp/operations/resume'){
          writes.push(req.method()+':resume');
          return route.fulfill({json:{resumed:0,unmarked:1,running_unmarked:0}});
        }
        if(url.pathname==='/api/miniapp/operations')return route.fulfill({json:{operations:[],total:0}});
        return route.fulfill({json:{ok:true}});
      }
      if(url.pathname.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      const file=path.resolve(output,url.pathname.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{}, wa={initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:'dark',
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    });
    await page.goto('http://bulk-receipt.test/miniapp/');
    await page.evaluate(()=>{openOps()});
    const pause=page.locator('#s-ops button[onclick="pauseAllOps()"]');
    const resume=page.locator('#s-ops button[onclick="resumeAllOps()"]');
    const toast=page.locator('#toast');
    await pause.click();
    await toast.getByText(/в очереди: 1.*для идущих запрошена пауза: 1/i).waitFor();
    await resume.click();
    await toast.getByText('Сняты отметки паузы').waitFor();
    await pause.click();
    await toast.getByText('Сохранены отметки паузы').waitFor();
    assert.deepEqual(writes,['POST:pause','POST:resume','POST:pause']);
    assert.deepEqual(errors,[]);
    console.log(width,'bulk receipts matched');
    await page.close();
  }
}finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
