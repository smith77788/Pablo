import assert from 'node:assert/strict';
import fs from 'node:fs';
import { LAUNCH, chromiumOf } from './_chrome.mjs';
import { serveSyntheticMiniApp } from './_synthetic_miniapp.mjs';
const receipts=JSON.parse(fs.readFileSync(process.argv[3],'utf8'));
const browser=await (await chromiumOf()).launch(LAUNCH);
const failures=[];
try{
  for(const width of [320,390]){
    // serveSyntheticMiniApp stubs registration and aborts foreign requests.
    // Playwright's extra serviceWorkers:block injects an unguarded getter into
    // sandboxed widget iframes; keep the sandbox and the strict pageerror check.
    const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true});
    try {
    let state='empty';
    const errors=[],writes=[],promiseReads=[];
    page.on('pageerror',e=>errors.push(e.message));
    const url=await serveSyntheticMiniApp(page,process.argv[2],(u,req)=>{
      if(req.method()!=='GET'&&!u.pathname.endsWith('/auth'))writes.push(u.pathname);
      if(u.pathname.endsWith('/auth'))return {token:'synthetic',user_id:1};
      if(u.pathname.endsWith('/dashboard/attention'))return receipts[state];
      if(u.pathname==='/api/miniapp/promises'){promiseReads.push(u.searchParams.get('who'));return receipts.promises_list;}
      if(u.pathname.endsWith('/dashboard/live'))return receipts.live_failed;
      if(u.pathname.endsWith('/summary'))return receipts.summary_failed;
      return {ok:true,items:[],total:0};
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      const noop=()=>{}, button=new Proxy({}, {get:()=>noop});
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},themeParams:{},colorScheme:'dark',platform:'android',version:'8.0',MainButton:button,BackButton:button,HapticFeedback:button};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:new Proxy(wa,{get:(t,k)=>k in t?t[k]:noop})})});
      localStorage.setItem('infragram_session_token','synthetic');
    });
    await page.goto(url);
    await page.waitForFunction(()=>window.__appBooted===true);
    await page.evaluate(()=>openUnifiedDashboard());
    await page.locator('#udTabs button').filter({hasText:'Требует внимания'}).tap();
    const body=page.locator('#udBody');
    await page.waitForFunction(()=>document.getElementById('udBody').innerText.includes('Всё в порядке'));
    const read=async(next)=>{
      state=next;await page.evaluate(()=>_udReload());
      await page.waitForFunction(()=>document.getElementById('udBody').innerText.trim().length>0);
    };
    await read('failed');
    let text=await body.innerText();
    assert.match(text,/Не удалось проверить обещания/);
    assert.doesNotMatch(text,/Всё в порядке|срочного нет|Наши обещания просрочены: 0/i);
    assert.equal(await body.locator('button[id^=udBtn]').count(),0);
    await read('success');
    text=await body.innerText();
    assert.match(text,/Наши обещания просрочены: 3/);
    assert.match(text,/Клиенты обещали и не сделали: 1/);
    assert.equal(await body.locator('button[id^=udBtn]').count(),2);
    await body.locator('button[id^=udBtn]').first().tap();
    await page.waitForFunction(()=>STACK[STACK.length-1]==='s-promises');
    await page.locator('#prBody').getByText('Synthetic promise',{exact:true}).first().waitFor();
    assert.match(await page.locator('#prBody').innerText(),/Просрочено: 4/);
    assert.deepEqual(promiseReads,['']);
    await page.evaluate(()=>back());
    await page.waitForFunction(()=>STACK[STACK.length-1]==='s-uni-dash');
    await read('partial');
    text=await body.innerText();
    assert.match(text,/Не удалось проверить обещания/);
    assert.match(text,/Операций упало за неделю: 1/);
    assert.doesNotMatch(text,/Всё в порядке|срочного нет|Наши обещания просрочены/i);
    assert.equal(await body.locator('button[id^=udBtn]').count(),1);
    await read('today_failed');
    text=await body.innerText();
    assert.match(text,/Не удалось проверить обещания/);
    assert.match(text,/Наши обещания просрочены: 3/);
    assert.match(text,/Клиенты обещали и не сделали: 1/);
    assert.match(text,/Часть данных не подтверждена/);
    assert.equal(await body.locator('button[id^=udBtn]').count(),2);
    await read('recovered');
    text=await body.innerText();
    assert.match(text,/Наши обещания просрочены: 3/);
    assert.doesNotMatch(text,/Не удалось проверить/);
    await page.locator('#udTabs button').filter({hasText:'Флот сейчас'}).tap();
    await page.waitForFunction(()=>document.getElementById('udBody').innerText.includes('Не удалось проверить обещания'));
    assert.doesNotMatch(await body.innerText(),/Срочного нет: упавших операций/);
    await page.evaluate(()=>back());
    await page.waitForFunction(()=>document.getElementById('summaryWrap')?.innerText.includes('Не удалось проверить обещания'));
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    assert.deepEqual(errors,[]);
    // Actual empty-app boot issues two pre-existing synthetic POSTs (ticket / pending-open); all requests are intercepted. No other writes or receipt-triggered action.
    assert.deepEqual(writes.filter(p=>!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(p)),[]);
    } catch (e) { failures.push(width+'px '+e.message); }
    finally { await page.close(); }
  }
  assert.deepEqual(failures,[]);
  console.log('Dashboard promises receipts 320/390 OK');
}finally{await browser.close();}
