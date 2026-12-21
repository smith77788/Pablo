// Production-lazy build; captured calls never leave the synthetic route fixture.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'run-now-review-'));
let browser;
try{
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir;import sys;build_dir(*sys.argv[1:])','mini_app',temp]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]) for(const mode of (process.env.CASES||'normal,cancel,old-card,reopen,changed,unknown,denied,duplicate,late').split(',')){
    const p=await browser.newPage({viewport:{width,height:810},isMobile:true,hasTouch:true,serviceWorkers:'block'});
    const schedule=new Date(Date.now()+3600000).toISOString();
    const row={operation_id:'22',id:'22',label:'Проверка расписания',op_type:'check_accounts_health',
      status:'pending',lifecycle:'waiting',scheduled_for:schedule,total_items:1,done_items:0};
    let confirmed=false, release, auth=0;
    const writes=[], live=[], errors=[], hold=new Promise(r=>{release=r;});
    try{
      p.setDefaultTimeout(5000);
      p.on('pageerror',e=>{
        // Chromium's intentionally sandboxed Home iframe in this offline fixture.
        if(e.message!=="Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed and lacks the 'allow-same-origin' flag.") errors.push(e.message);
      });
      await p.route('**/*',async r=>{
        const req=r.request(),u=new URL(req.url());
        if(u.hostname!=='fixture.invalid'||req.frame().parentFrame())return r.abort();
        if(u.pathname.endsWith('/telegram-web-app.js'))return r.fulfill({body:'',contentType:'application/javascript'});
        if(u.pathname==='/api/miniapp/auth')return r.fulfill({json:{token:'fixture-'+(++auth),user_id:1}});
        if(u.pathname==='/api/miniapp/operation/22/run_now'){
          writes.push({method:req.method(),auth:req.headers().authorization,confirmed});
          if(mode==='late') {await hold;return r.fulfill({status:403,json:{paywall:true,error:'Проверочный отказ'}});}
          if(mode==='denied')return r.fulfill({status:401,json:{error:'Сеанс истёк'}});
          if(mode==='unknown')return r.fulfill({json:{ok:false,status:'pending'}});
          return r.fulfill({json:{ok:true,status:'pending'}});
        }
        if(u.pathname==='/api/miniapp/operation/22'){
          if(u.searchParams.get('view')==='live'){
            live.push(req.headers().authorization);
            if(mode==='changed') return r.fulfill({json:{...row,scheduled_for:new Date(Date.now()+7200000).toISOString()}});
          }
          return r.fulfill({json:row});
        }
        if(u.pathname.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
        const f=path.resolve(temp,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
        return f.startsWith(temp+path.sep)&&fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404});
      });
      await p.addInitScript(()=>{
        Object.defineProperty(Navigator.prototype,'serviceWorker',{configurable:true,value:undefined});
        if(window!==window.top)return;
        window.__lzNoIdle=true;window.reviewChecks=[];
        const noop=()=>{}, wa={initData:'proof-a',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},
          platform:'android',version:'8.0',isVersionAtLeast:()=>true,ready:noop,expand:noop,onEvent:noop,offEvent:noop,
          setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop},
          BackButton:{show:noop,hide:noop,onClick:noop},showConfirm:(text,cb)=>reviewChecks.push({text,cb})};
        Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
        const timer=window.setTimeout.bind(window);
        window.setTimeout=(fn,ms,...args)=>ms===8000?0:timer(fn,ms,...args);
      });
      await p.goto('https://fixture.invalid/miniapp/');
      await p.evaluate(async()=>{
        await openOpDetail(22);
        window.reviewNotices=[];window.reviewDone=[];
        const notify=window.toast,original=window.opDetAct;
        window.toast=(s,...rest)=>{reviewNotices.push(s);return notify(s,...rest);};
        window.opDetAct=(...args)=>{const r=original(...args);reviewDone.push(Promise.resolve(r));return r;};
      });
      const button=p.getByRole('button',{name:/Запустить сейчас/});
      if(mode==='old-card')await p.evaluate(()=>{
        Telegram.WebApp.initData='proof-b';TK='fixture-b';_deviceProof=_editorProof();_editorAuth();
      });
      await button.click();
      if(mode==='old-card'){
        await p.evaluate(()=>Promise.all(reviewDone));
        assert.equal(writes.length,0);
        assert.equal(await p.evaluate(()=>reviewChecks.length),0);
        console.log('OK',width,mode);continue;
      }
      await p.waitForFunction(()=>reviewChecks.length || reviewNotices.some(s=>s.includes('ближайшие секунды')));
      assert.equal(writes.length,0,'run before confirmation');
      await p.waitForFunction(()=>reviewChecks.length===1);
      assert.match(await p.evaluate(()=>reviewChecks[0].text),/#22/);
      if(mode==='duplicate')await button.click();
      if(mode==='reopen')await button.evaluate(async old=>{back();await openOpDetail(22);old.click();});
      const sent=mode==='late'?p.waitForRequest(q=>q.url().endsWith('/22/run_now')):null;
      confirmed=mode!=='cancel';
      await p.evaluate(ok=>reviewChecks[0].cb(ok),confirmed);
      if(sent){
        await sent;
        await p.evaluate(()=>{back();Telegram.WebApp.initData='proof-b';TK='fixture-b';_deviceProof=_editorProof();_editorAuth();});
        release();
      }
      await p.evaluate(()=>Promise.all(reviewDone));
      const delivered=['normal','unknown','denied','duplicate','late'].includes(mode);
      assert.equal(writes.length,delivered?1:0,mode+' POST count');
      if(delivered)assert.deepEqual(writes[0],{method:'POST',auth:'Bearer fixture-1',confirmed:true});
      const notes=await p.evaluate(()=>reviewNotices);
      assert.equal(notes.some(x=>x.includes('Расписание снято')),['normal','duplicate'].includes(mode));
      assert.ok(!notes.some(x=>x.includes('ближайшие секунды')));
      if(mode==='unknown'){
        assert.ok(notes.some(x=>x.includes('не подтверждено')));
        await button.click();
        await p.evaluate(()=>Promise.all(reviewDone));
        assert.equal(writes.length,1,'an unknown outcome must not be replayed from the same card');
      }
      if(mode==='changed')assert.ok(notes.some(x=>x.includes('изменились')));
      if(mode==='late')assert.equal(await p.locator('#paywallSheet').count(),0);
      if(mode==='denied')assert.equal(auth,1);
      if(['duplicate','reopen','unknown'].includes(mode))assert.equal(await p.evaluate(()=>reviewChecks.length),1);
      assert.deepEqual(errors,[]);
      console.log('OK',width,mode);
    }finally{release();await p.close();}
  }
}finally{await browser?.close();fs.rmSync(temp,{recursive:true,force:true});}
