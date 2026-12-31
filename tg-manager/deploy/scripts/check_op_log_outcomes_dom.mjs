// Итоги операции по кодам на вкладке «Цели» (R4) в настоящем браузере:
// строка на каждый код со счётом, «↺ Повторить N» у повторяемых кодов,
// «▶ Пустить остаток N» у «без итога», и запрос повтора только этого кода.
// Кнопок нет, когда журнал сужен срезом, поиском или аккаунтом, и когда
// операция не допускает точечный повтор.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {chromiumOf,LAUNCH} from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'infr-op-outcomes-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    const p=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    p.setDefaultTimeout(6000);
    const errors=[],retries=[];
    p.on('pageerror',e=>errors.push(e.message));
    await p.route('**/*',async route=>{
      const r=route.request(),u=new URL(r.url()),key=u.pathname;
      if(u.hostname!=='owned-outcomes.test')return route.abort();
      if(key.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(key==='/api/miniapp/auth')return route.fulfill({json:{token:'synthetic-A',user_id:1}});
      if(r.method()==='POST'&&key==='/api/miniapp/operation/55/retry_targets'){
        retries.push(r.postDataJSON());
        return route.fulfill({json:{ok:true,op_id:77,count:r.postDataJSON().outcomes[0]==='untouched'?40:12,outcomes:r.postDataJSON().outcomes}});
      }
      if(key.startsWith('/api/'))return route.fulfill({json:{ok:true}});
      const file=path.resolve(out,key.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.js':'application/javascript','.html':'text/html','.css':'text/css'}[path.extname(file)]});
    });
    await p.addInitScript(()=>{
      if(window.origin!=='http://owned-outcomes.test')return;
      const noop=()=>{};window.__lzNoIdle=true;
      const wa={initData:'test-id',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',version:'8.0',
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop},showConfirm:(m,cb)=>{window.__asked=(window.__asked||[]).concat(m);cb(true);}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    });
    await p.goto('http://owned-outcomes.test/miniapp/');
    await p.waitForFunction(()=>!!TK);
    const OUT=[{code:'flood_wait',label:'Лимит Telegram',n:12,retryable:true},
               {code:'privacy',label:'Закрыто настройками приватности',n:30,retryable:false},
               {code:'untouched',label:'Без итога: до цели не дошли',n:40,retryable:true}];
    const draw=(extra)=>p.evaluate(([o,extra])=>{
      document.getElementById('oplogHost')?.remove();
      document.body.insertAdjacentHTML('beforeend','<div id="oplogHost"><div id="oplogChips" class="lf-chips"></div></div>');
      OPLOG_ID=55; OPLOG_OP=Object.assign({id:55,status:'done',done_items:120,total_items:200,err_cnt:12,retry_targets_ok:true},extra.op||{});
      OPLOG_OUT=o; OPLOG_COUNTS={ok:108,failed:12}; OPLOG_TOTAL=120;
      OPLOG_FILTER=extra.filter||''; OPLOG_Q=''; OPLOG_ACC=0; OPLOG_OUTC='';
      renderOpLogChips();
      return document.getElementById('oplogOutcomes')?.innerText||'';
    },[OUT,extra||{}]);

    let text=await draw();
    assert.match(text,/Итог по целям/);
    assert.match(text,/Лимит Telegram\s*12\s*↺ Повторить 12/);
    assert.match(text,/Закрыто настройками приватности\s*30(?!\s*↺)/,'a non-retryable code has no button');
    assert.match(text,/Без итога: до цели не дошли\s*40\s*▶ Пустить остаток 40/);
    const wide=await p.evaluate(w=>[...document.querySelectorAll('#oplogOutcomes *')].filter(e=>e.getBoundingClientRect().right>w+1).length,width);
    assert.equal(wide,0,'outcome rows fit '+width+'px');

    await p.locator('#oplogOutcomes button',{hasText:'Пустить остаток'}).dispatchEvent('click');
    await p.waitForFunction(()=>true);
    await p.waitForTimeout(200);
    assert.deepEqual(retries,[{outcomes:['untouched']}],'only the untouched targets are sent');
    const asked=await p.evaluate(()=>window.__asked||[]);
    assert.match(asked.join('\n'),/Пустить остаток: 40 целей/);

    await p.locator('#oplogOutcomes button',{hasText:'Повторить 12'}).dispatchEvent('click');
    await p.waitForTimeout(200);
    assert.deepEqual(retries.at(-1),{outcomes:['flood_wait']});

    // Отбор целей по коду: нажатие на код — запрос журнала с outcome; «Без
    // итога» строк журнала не имеет и не отбирается; второе нажатие снимает.
    const calls=await p.evaluate(()=>{window.__filterCalls=[];window.filterOpLog=s=>{window.__filterCalls.push([s,_opLogQuery(0)]);};return true;});
    assert.ok(calls);
    await p.locator('#oplogOutcomes [role=button]',{hasText:'Лимит Telegram'}).dispatchEvent('click');
    let fc=await p.evaluate(()=>window.__filterCalls);
    assert.equal(fc.length,1);
    assert.match(fc[0][1],/[?&]outcome=flood_wait(&|$)/,'the list is asked for one outcome code');
    assert.equal(await p.locator('#oplogOutcomes [role=button]',{hasText:'Без итога'}).count(),0,'untouched is not a filter');
    text=await p.evaluate(()=>{renderOpLogChips();return document.getElementById('oplogOutcomes').innerText;});
    assert.match(text,/Все коды/);
    assert.doesNotMatch(text,/Повторить|Пустить остаток/,'no retry buttons while the list is narrowed to a code');
    assert.equal(await p.locator('#oplogOutcomes [aria-pressed=true]').innerText(),'Лимит Telegram');
    await p.locator('#oplogOutcomes [role=button]',{hasText:'Все коды'}).dispatchEvent('click');
    fc=await p.evaluate(()=>window.__filterCalls);
    assert.doesNotMatch(fc.at(-1)[1],/outcome=/,'«Все коды» clears the code filter');

    text=await draw({filter:'failed'});
    assert.doesNotMatch(text,/Повторить|Пустить остаток/,'no retry buttons on a narrowed journal');
    text=await draw({op:{retry_targets_ok:false}});
    assert.doesNotMatch(text,/Повторить|Пустить остаток/,'no retry buttons when the type cannot retry targets');
    text=await draw({op:{status:'running'}});
    assert.doesNotMatch(text,/Повторить|Пустить остаток/,'no retry buttons while the operation runs');
    assert.match(text,/Лимит Telegram\s*12/,'counts stay visible without buttons');
    assert.deepEqual(errors,[],errors.join('\n'));
    console.log(width+'px: operation outcomes PASS');
    await p.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(out,{recursive:true,force:true});
}
