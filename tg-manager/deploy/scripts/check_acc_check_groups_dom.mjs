// Итог массовой проверки по группам (R8) в настоящем браузере.
//
// Выбрали аккаунты → «Проверить аккаунты» → над списком плашка «Идёт
// проверка», затем группы со счётом и «Выбрать»: режим выбора ровно с
// аккаунтами группы. Сервер подменён: ответы ручек ниже, запрос проверки и
// опрос итога сверяются.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const output=fs.mkdtempSync(path.join(os.tmpdir(),'infragram-check-groups-'));
const account=(id,first_name)=>({id,first_name,is_active:true,acc_status:'active',trust_score:85});
const accounts=[account(1,'Первый'),account(2,'Второй'),account(3,'Третий'),account(4,'Четвёртый')];
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    const page=await browser.newPage({viewport:{width,height:760},serviceWorkers:'block'});
    page.setDefaultTimeout(9000);
    const errors=[],mass=[],polls=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const request=route.request(),url=new URL(request.url()),p=url.pathname;
      if(url.hostname!=='check-groups.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
      if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts,stats:{total:4,by_stage:{}},
        page:{offset:0,limit:100,filtered_total:4,has_more:false},resource_menu:true}});
      if(p==='/api/miniapp/accounts/mass'&&request.method()==='POST'){
        mass.push(request.postDataJSON());
        return route.fulfill({json:{ok:true,op_id:777,count:4,capped:0}});
      }
      if(p==='/api/miniapp/operation/777/check_groups'){
        polls.push(1);
        if(polls.length===1)return route.fulfill({json:{ok:true,op_id:777,status:'running',done:false,
          total:4,checked:1,accounts:4,groups:[]}});
        return route.fulfill({json:{ok:true,op_id:777,status:'done',done:true,total:4,checked:4,accounts:4,groups:[
          {code:'live',label:'✅ Живые',n:2,ids:[1,3]},
          {code:'spamblock',label:'🚫 Спам-блок',n:1,ids:[2]},
          {code:'lost',label:'💀 Потеряны',n:1,ids:[4]}]}});
      }
      if(p.startsWith('/api/'))return route.fulfill({json:{ok:true,items:[],total:0}});
      const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={showConfirm:(m,respond)=>respond(true),initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},
        colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
      // Опрос итога раз в 4 с — в проверке ждать нечего.
      const st=window.setTimeout;
      window.setTimeout=(fn,ms,...a)=>st(fn,ms===4000?40:ms,...a);
    });
    await page.goto('http://check-groups.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>goTab('accounts'));
    await page.locator('#accList').getByText('Первый',{exact:true}).waitFor();
    await page.waitForFunction(()=>_accListState?.ready&&!_accListState?.pending);
    await page.evaluate(()=>{if(!ACC_SEL_MODE)toggleAccSelMode();accSelAll();});
    await page.getByRole('button',{name:'Действия с выбранными',exact:true}).click();
    await page.getByRole('button',{name:'Проверить аккаунты',exact:true}).click();

    const box=page.locator('#accCheckBox');
    await page.waitForFunction(()=>/Итог проверки: 4/.test(document.getElementById('accCheckBox')?.textContent||''));
    assert.deepEqual(mass,[{op:'check',account_ids:[1,2,3,4]}],'one check for the selected accounts');
    assert.ok(polls.length>=2,'the summary is polled until the check is done');
    const text=await box.innerText();
    assert.match(text,/Живые\s*2/);
    assert.match(text,/Спам-блок\s*1/);
    assert.match(text,/Потеряны\s*1/);
    assert.equal(await page.evaluate(()=>ACC_SEL_MODE),false,'the check leaves selection mode as before');

    // Плашка — над списком и не шире экрана.
    const order=await page.evaluate(()=>{
      const b=document.getElementById('accCheckBox'),l=document.getElementById('accList');
      return !!(b.compareDocumentPosition(l)&Node.DOCUMENT_POSITION_FOLLOWING);
    });
    assert.ok(order,'the summary sits above the list');
    const overflow=await page.evaluate(w=>[...document.querySelectorAll('#accCheckBox, #accCheckBox *')]
      .filter(e=>e.getBoundingClientRect().right>w+1).map(e=>e.tagName+':'+e.textContent.slice(0,20)),width);
    assert.deepEqual(overflow,[],'summary fits '+width+'px');

    // «Выбрать» у спам-блока — режим выбора ровно с аккаунтом 2.
    await box.locator('button',{hasText:'Выбрать'}).nth(1).dispatchEvent('click');
    assert.equal(await page.evaluate(()=>ACC_SEL_MODE),true);
    assert.deepEqual(await page.evaluate(()=>[...ACC_SEL]),[2]);
    assert.equal(await page.evaluate(()=>ACC_SEL_ALL_FILTERED),false);
    assert.match(await page.locator('#accSelCount').innerText(),/Выбрано: 1/);
    // «Живые» — 1 и 3, прежний выбор сброшен.
    await box.locator('button',{hasText:'Выбрать'}).nth(0).dispatchEvent('click');
    assert.deepEqual(await page.evaluate(()=>[...ACC_SEL].sort()),[1,3]);

    // ✕ убирает плашку.
    await box.getByRole('button',{name:'Скрыть итог проверки'}).dispatchEvent('click');
    assert.equal(await box.isHidden(),true);
    assert.deepEqual(errors,[],errors.join('\n'));
    console.log(width+'px: check summary groups PASS');
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
