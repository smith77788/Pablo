// Production lazy Mini App. Requests are isolated to in-memory routes.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const temp=fs.mkdtempSync(path.join(os.tmpdir(),'op-detail-review-'));
const modes=process.env.CASES?.split(',') || ['rules','none','keyboard','back','backdrop','confirm'];
let browser;
let failed=0;
try {
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir;import sys;build_dir(*sys.argv[1:])',
    'mini_app',temp]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390]) for (const mode of modes) {
    const p=await browser.newPage({viewport:{width,height:810},isMobile:true,hasTouch:true,serviceWorkers:'block'});
    const writes=[],errors=[];
    let reads=0;
    try {
      p.setDefaultTimeout(12000);
      p.on('pageerror',e=>{
        // Only the opaque Home iframe lacks serviceWorker in this isolated fixture.
        if(e.message!=="Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed and lacks the 'allow-same-origin' flag.")errors.push(e.message);
      });
      await p.route('**/*',r=>{
        const req=r.request(),u=new URL(req.url()),{pathname}=u;
        if(u.hostname!=='fixture.invalid'||req.frame().parentFrame())return r.abort();
        if(pathname.endsWith('/telegram-web-app.js'))return r.fulfill({body:'',contentType:'application/javascript'});
        if(pathname==='/api/miniapp/auth')return r.fulfill({json:{token:'fixture-token',user_id:1}});
        if(pathname==='/api/miniapp/operation/22/cancel'){
          writes.push([req.method(),req.headers().authorization]);
          return r.fulfill({json:{ok:true}});
        }
        if(pathname==='/api/miniapp/operation/22'){
          reads++;
          return r.fulfill({json:{operation_id:'22',id:'22',label:'Проверка',op_type:'check_accounts_health',
            status:'running',lifecycle:'running',total_items:3,done_items:0,
            screen:{guard:{advice_source:'rules',facts:[{text:'Не все цели проверены'}],
              advice:mode==='none'?null:{text:'Проверьте результат',basis:'Нет ответа',consequences:'Без повторного запуска',
                action:'check',label:'Открыть цели'}},
              stop_confirm:{title:'Остановить операцию?',targets:'Цель №1',consequences:'Текущее действие завершится.',
                button:'Подтвердить остановку'}}}});
        }
        if(pathname.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
        const f=path.resolve(temp,pathname.replace(/^\/miniapp\//,'')||'index.html');
        return f.startsWith(temp+path.sep)&&fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404});
      });
      await p.addInitScript(()=>{
        Object.defineProperty(Navigator.prototype,'serviceWorker',{configurable:true,value:undefined});
        if(window!==window.top)return;
        window.__lzNoIdle=true;
        const noop=()=>{},wa={initData:'fixture-proof',initDataUnsafe:{user:{id:1}},colorScheme:'dark',
          themeParams:{},platform:'android',version:'8.0',isVersionAtLeast:()=>true,ready:noop,expand:noop,
          onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
          HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
        Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
        const timer=window.setTimeout.bind(window);
        window.setTimeout=(fn,ms,...args)=>ms===8000?0:timer(fn,ms,...args);
      });
      await p.goto('https://fixture.invalid/miniapp/',{waitUntil:'domcontentloaded'});
      await p.evaluate(async()=>{
        await openOpDetail(22);
        window.reviewDone=[];
        const original=window.opDetAct;
        window.opDetAct=(...args)=>{const work=original(...args);reviewDone.push(Promise.resolve(work));return work;};
      });
      if(mode==='rules'||mode==='none'){
        const facts=p.locator('.odk-guard .odk-card').first(), advice=p.locator('.odk-adv');
        assert.match(await facts.innerText(),/Не все цели проверены/);
        assert.doesNotMatch(await advice.innerText(),/Рекомендация ИИ|Признаков риска нет/);
        if(mode==='rules'){
          assert.match(await advice.innerText(),/по правилам/);
          assert.match(await advice.innerText(),/Основание: Нет ответа/);
          assert.match(await advice.innerText(),/Последствия: Без повторного запуска/);
          assert.equal(await advice.getByRole('button',{name:'Открыть цели'}).count(),1);
        }else{
          assert.match(await advice.innerText(),/Нет рекомендации/);
          assert.equal(await advice.getByRole('button').count(),0);
        }
      } else {
        const stop=p.getByRole('button',{name:/Остановить/});
        await stop.focus();
        await p.keyboard.press('Enter');
        const dialog=p.getByRole('dialog',{name:'Остановить операцию?'});
        await dialog.waitFor({state:'visible'});
        assert.match(await dialog.innerText(),/Цели\s+Цель №1/iu);
        assert.match(await dialog.innerText(),/Последствия\s+Текущее действие завершится/iu);
        const now=p.locator(':focus');
        assert.equal(await now.innerText(),'Не сейчас','focus begins on safe action');
        assert.deepEqual(writes,[],'opening must not send cancel');
        const count=reads;
        if(mode==='back'){
          await p.evaluate(()=>back());
        }else if(mode==='backdrop'){
          await p.touchscreen.tap(4,4);
        }else if(mode==='confirm'){
          await p.keyboard.press('Tab');
          assert.equal(await now.innerText(),'Подтвердить остановку');
          assert.deepEqual(writes,[]);
          await p.keyboard.press('Enter');
        }else{
          for(const [key,text] of [['Shift+Tab','Подтвердить остановку'],['Tab','Не сейчас'],
            ['Tab','Подтвердить остановку'],['Tab','Не сейчас']]){
            await p.keyboard.press(key);
            assert.equal(await now.innerText(),text,'focus is confined in both directions');
          }
          await p.keyboard.press('Escape');
        }
        await dialog.waitFor({state:'detached'});
        await p.evaluate(()=>Promise.all(reviewDone));
        if(mode==='confirm')assert.deepEqual(writes,[['POST','Bearer fixture-token']]);
        else{
          assert.deepEqual(writes,[],'dismissal must never send cancel');
          assert.equal(reads,count,'dismissing must not replace the operation screen');
          assert.equal(await stop.evaluate(el=>document.activeElement===el),true,'focus returns to the initiating button');
        }
      }
      assert.deepEqual(errors,[]);
      console.log('OK',width,mode);
    } catch(e) {
      failed++;
      console.error('FAIL',width,mode,e.message);
    } finally { await p.close(); }
  }
} finally { await browser?.close();fs.rmSync(temp,{force:true,recursive:true}); }
if(failed) process.exitCode=1;
