// Production-lazy settings view; synthetic owner receipt, no writes or external traffic.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-digest-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390]) {
    const page = await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    const errors=[],writes=[];
    let receipt=2, hold=false, release, rejectOnce=false, holdStatus=200, authCalls=0;
    page.on('pageerror', error=>errors.push(error.message));
    page.setDefaultTimeout(7000);
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if(url.hostname!=='digest.test') return route.abort();
      if(url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if(url.pathname.startsWith('/api/')){
        if(url.pathname==='/api/miniapp/auth') {authCalls++;return route.fulfill({json:{token:'fixture-'+authCalls,user_id:1}});}
        if(url.pathname==='/api/miniapp/notify_topics'){
          if(req.method()!=='GET'){writes.push(req.method());return route.abort();}
          const snapshot=receipt;
          if(rejectOnce){rejectOnce=false;return route.fulfill({status:401,json:{ok:false}});}
          if(hold){hold=false;const status=holdStatus;await new Promise(resolve=>{release=resolve;});if(status===401)return route.fulfill({status,json:{ok:false}});}
          return route.fulfill({json:{ok:true,mode:'off',group_chat_id:null,group_title:'',per_project:true,
            categories:[],topics:[],topic_modes:[],groups:[],projects:[],projects_total:0,
            dm_available:true,digest_unconfirmed:snapshot}});
        }
        // Shell bootstrap requests are intercepted too; only the fixture responds.
        if(req.method()!=='GET' && !['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(url.pathname))writes.push(url.pathname);
        return route.fulfill({json:{ok:true}});
      }
      const name=url.pathname.replace(/^\/miniapp\//,'')||'index.html',file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme:'dark',
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    });
    await page.goto('http://digest.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(()=>!!TK&&_deviceProof===_editorProof());
    const open=()=>page.evaluate(()=>{openNotifyTopics();});
    const modal=page.locator('#ntMbg');
    await open();
    await modal.getByText('Неподтверждённых уведомлений сводки: 2.',{exact:false}).waitFor();
    assert.match(await modal.innerText(),/без автоматического повтора/);
    assert.ok((await modal.locator('.modal').boundingBox()).width<=width);
    await modal.getByRole('button',{name:'Закрыть'}).click();
    receipt=0;
    const beforeRenew=authCalls;rejectOnce=true;
    await open();
    await modal.locator('#ntFields').waitFor();
    assert.equal(await modal.getByText(/Неподтверждённых уведомлений сводки/).count(),0);
    assert.equal(await modal.getByText(/Итог доставки сводок не удалось проверить/).count(),0);
    assert.equal(authCalls,beforeRenew+1);
    await modal.getByRole('button',{name:'Закрыть'}).click();
    receipt=null;
    await open();
    await modal.getByText('Итог доставки сводок не удалось проверить.').waitFor();
    assert.equal(await modal.getByText(/Неподтверждённых уведомлений сводки/).count(),0);
    // Retire a delayed response and visible count on a verified proof transition.
    await modal.getByRole('button',{name:'Закрыть'}).click();
    receipt=99;hold=true;await open();
    for(let i=0;i<140&&!release;i++)await page.waitForTimeout(25);
    assert.ok(release);
    await page.evaluate(()=>{tg.initData='fixture-new';TK='fixture-new-token';_deviceProof=_editorProof();window.dispatchEvent(new Event('focus'));});
    release();
    await page.waitForTimeout(100);
    assert.equal(await modal.locator('.modal').count(),0);
    receipt=1;await open();
    await modal.getByText('Неподтверждённых уведомлений сводки: 1.',{exact:false}).waitFor();
    assert.equal(await modal.getByText(/99/).count(),0);
    await page.evaluate(()=>{tg.initData='fixture-third';TK='fixture-third-token';_deviceProof=_editorProof();window.dispatchEvent(new Event('focus'));});
    assert.equal(await modal.locator('.modal').count(),0);
    // A retired 401 must not start re-auth or replay in a new credential scope.
    hold=true;holdStatus=401;release=null;await open();
    for(let i=0;i<140&&!release;i++)await page.waitForTimeout(25);
    assert.ok(release); const beforeStale=authCalls;
    await page.evaluate(()=>{tg.initData='fixture-fourth';TK='fixture-fourth-token';_deviceProof=_editorProof();window.dispatchEvent(new Event('focus'));});
    release();await page.waitForTimeout(100);
    assert.equal(authCalls,beforeStale);
    assert.equal(await modal.locator('.modal').count(),0);
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log('OK',width,'unconfirmed / zero / unavailable / proof retired');
    await page.close();
  }
}finally{
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
