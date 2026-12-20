// Production lazy Mini App against synthetic routes; no real operations or Telegram.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const temp=fs.mkdtempSync(path.join(os.tmpdir(),'stop-accounts-ui-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(*sys.argv[1:])',
    'mini_app',temp]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const width of (process.env.WIDTHS||'320,390').split(',').map(Number)) {
    for (const scenario of (process.env.CASES||'normal,proof,old-card,back,reopen,selection,tab,duplicate,denied,boot,boot-current,late,late-error,malformed,pin,pin-retired').split(',')) {
      const page=await browser.newPage({viewport:{width,height:820},isMobile:width<400,hasTouch:width<400,serviceWorkers:'block'});
      page.setDefaultTimeout(6000);
      const writes=[], errors=[];
      let auth=0, reads=0, release;
      const barrier=new Promise(r=>{release=r;});
      try {
        page.on('pageerror',e=>{
          // Chromium's opaque, sandboxed Home iframe cannot read the blocked
          // service-worker capability after Back. Do not ignore app errors.
          if(e.message!=="Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed and lacks the 'allow-same-origin' flag.") errors.push(e.message);
        });
        await page.route('**/*',async route=>{
          const req=route.request(),u=new URL(req.url()),p=u.pathname;
          if(u.hostname!=='fixture.invalid'||req.frame().parentFrame()) return route.abort();
          if(p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
          if(p==='/api/miniapp/auth') return route.fulfill({json:{token:'test-'+(++auth),user_id:1}});
          if(p==='/api/miniapp/operation/22/stop_accounts'){
            writes.push([req.method(),req.headers().authorization,req.postDataJSON()]);
            if(scenario==='denied'&&writes.length===1) return route.fulfill({status:401,json:{error:'Истёк вход'}});
            if(scenario.startsWith('boot')&&writes.length===1) return route.fulfill({status:503,json:{starting:true}});
            if(scenario==='malformed') return route.fulfill({json:{ok:false,message:'Нельзя назвать успехом'}});
            if(scenario.startsWith('pin')&&writes.length===1)return route.fulfill({status:403,json:{need_pin:true}});
            if(scenario==='late') await barrier;
            if(scenario==='late-error')return route.fulfill({status:403,json:{paywall:true,error:'Проверочный отказ'}});
            return route.fulfill({json:{ok:true,message:'Проверочное снятие подтверждено'}});
          }
          if(p==='/api/miniapp/operation/22') {
            reads++;
            return route.fulfill({json:{operation_id:22,id:22,label:'Проверка',op_type:'test',status:'running',lifecycle:'running',
              done_items:0,total_items:3,executors:[{id:10,name:'Первый',chosen:true},{id:11,name:'Второй',chosen:true}]}});
          }
          if(p.startsWith('/api/'))return route.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
          const f=path.resolve(temp,p.replace(/^\/miniapp\//,'')||'index.html');
          return f.startsWith(temp+path.sep)&&fs.existsSync(f)?route.fulfill({path:f}):route.fulfill({status:404});
        });
        await page.addInitScript(kind=>{
          // Service workers are blocked in this synthetic routed context.
          Object.defineProperty(Navigator.prototype,'serviceWorker',{configurable:true,value:undefined});
          if(window!==window.top)return;
          window.__lzNoIdle=true;
          const noop=()=>{},wa={initData:'proof-a',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},
            platform:'android',version:'8.0',isVersionAtLeast:()=>true,ready:noop,expand:noop,onEvent:noop,offEvent:noop,
            setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop},
            BackButton:{show:noop,hide:noop,onClick:noop},showConfirm:(_msg,cb)=>window.confirmStops.push(cb)};
          window.confirmStops=[];
          Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
          if(kind==='late-error'){
            const fetchReal=window.fetch.bind(window);
            window.fetch=async (...args)=>{
              const response=await fetchReal(...args);
              if(response.status===403&&String(args[0]).endsWith('/22/stop_accounts')){
                const read=response.json.bind(response);
                response.json=async ()=>{
                  const data=await read();
                  await new Promise(r=>{window.resumeDeniedBody=r;});
                  return data;
                };
              }
              return response;
            };
          }
          const set=window.setTimeout.bind(window);
          window.setTimeout=(fn,ms,...a)=>{
            if(ms===8000)return 0;
            if(ms===4000){window.resumeBoot=()=>fn(...a);return 0;}
            return set(fn,ms,...a);
          };
        },scenario);
        await page.goto('https://fixture.invalid/miniapp/');
        await page.evaluate(async kind=>{
          window.stopNotices=[];
          window.pinPrompts=0;
          if(kind.startsWith('pin'))window.askOwnerPin=async(_locked,inactive)=>{
            window.pinPrompts++;
            if(kind==='pin-retired')return new Promise(r=>{window.acceptPin=()=>r(true);});
            return !inactive();
          };
          await openOpDetail(22);
          opDetTab('executors');
          await opDetStopAccounts(22); // Load its lazy chunk with no selection.
          const notify=window.toast,stop=window.opDetStopAccounts;
          window.toast=(s,...rest)=>{stopNotices.push(s);return notify(s,...rest);};
          window.opDetStopAccounts=(...args)=>{
            const result=stop(...args); window.stopActions.push(Promise.resolve(result)); return result;
          };
          window.stopActions=[];
        },scenario);
        await page.getByRole('tab',{name:'Исполнители'}).click();
        await page.getByRole('checkbox',{name:'Выбрать Первый'}).check();
        const auth0=auth;
        if(scenario==='old-card')await page.evaluate(()=>{
          Telegram.WebApp.initData='proof-b';TK='test-b';_deviceProof=_editorProof();_editorAuth();
        });
        await page.getByRole('button',{name:'Снять отмеченные с операции'}).click();
        if(scenario==='old-card'){
          if(await page.evaluate(()=>confirmStops.length))await page.evaluate(()=>confirmStops[0](true));
          await page.evaluate(()=>Promise.all(stopActions));
          assert.equal(writes.length,0,'stale rendered card must never send under a new proof');
          assert.equal(await page.evaluate(()=>confirmStops.length),0,'stale card must not ask for consent');
          console.log('OK',width,scenario);
          continue;
        }
        await page.waitForFunction(()=>confirmStops.length===1);
        if(scenario==='proof')await page.evaluate(()=>{Telegram.WebApp.initData='proof-b';TK='test-b';_editorAuth();});
        if(scenario==='back')await page.evaluate(()=>back());
        if(scenario==='reopen')await page.evaluate(async()=>{back();await openOpDetail(22);});
        if(scenario==='selection')await page.evaluate(()=>{document.querySelectorAll('#opdetExec input')[1].checked=true;});
        if(scenario==='tab')await page.evaluate(()=>opDetTab('targets'));
        if(scenario==='duplicate')await page.evaluate(()=>{opDetStopAccounts(22);});
        const latePost=scenario==='late'?page.waitForRequest(r=>r.url().endsWith('/22/stop_accounts')):null;
        await page.evaluate(()=>{for(const cb of confirmStops)cb(true);});
        if(scenario.startsWith('boot')){
          await page.waitForFunction(()=>typeof resumeBoot==='function');
          await page.evaluate(retire=>{if(retire)back();resumeBoot();},scenario==='boot');
        }
        if(scenario==='late'){
          await latePost;
          await page.evaluate(()=>back());
          release();
        }
        if(scenario==='late-error'){
          await page.waitForFunction(()=>typeof resumeDeniedBody==='function');
          await page.evaluate(()=>{back();resumeDeniedBody();});
        }
        if(scenario==='pin-retired'){
          await page.waitForFunction(()=>typeof acceptPin==='function');
          await page.evaluate(()=>{back();acceptPin();});
        }
        await page.evaluate(()=>Promise.all(stopActions));
        const allow=['normal','duplicate','denied','boot','boot-current','late','late-error','malformed','pin','pin-retired'].includes(scenario);
        assert.equal(writes.length,['pin','boot-current'].includes(scenario)?2:allow?1:0,scenario+' POST count');
        if(allow) {
          assert.equal(writes[0][0],'POST');
          for(const [,proof,body] of writes){ assert.equal(proof,writes[0][1]); assert.deepEqual(body,{account_ids:[10]}); }
        }
        if(scenario==='duplicate') assert.equal(await page.evaluate(()=>confirmStops.length),1);
        if(scenario==='denied')assert.equal(auth,auth0,'no new auth before refresh');
        const notices=await page.evaluate(()=>stopNotices);
        assert.equal(notices.includes('Проверочное снятие подтверждено'),['normal','duplicate','pin','boot-current'].includes(scenario));
        if(scenario==='malformed') assert.ok(notices.some(x=>x.includes('не подтверждено')));
        if(scenario==='normal')assert.ok(reads>=2);
        if(scenario.startsWith('pin'))assert.equal(await page.evaluate(()=>pinPrompts),1);
        if(scenario==='late-error')assert.equal(await page.locator('#paywallSheet').count(),0);
        assert.deepEqual(errors,[]);
        console.log('OK',width,scenario);
      } finally {release(); await page.close();}
    }
  }
} finally {await browser?.close();fs.rmSync(temp,{recursive:true,force:true});}
