// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-cr-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    let calls=[], release, fail=false;
    const pickerRequests=[];
    let holdPicker=false;
    const when='2026-12-03T10:00:00Z';
    const all=Array.from({length:720},(_,i)=>({
      id:i+1,title:'Канал '+(i+1),keyword:i===719?'Точная фраза %_':'ключ '+(i+1),
      observation:i===0?'never_measured':i===1?'unpositioned':'position_recorded',
      position:i<2?null:12,checked_at:i===0?null:when
    }));
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='positions.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if(url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(url.pathname==='/api/miniapp/channel_rankings') {
          assert.equal(req.method(),'GET');
          const q=url.searchParams.get('q')||'', offset=+(url.searchParams.get('offset')||0), limit=+(url.searchParams.get('limit')||500);
          calls.push([q,offset,limit]);
          if(q==='старый') await new Promise(r=>release=r);
          if(fail) return route.fulfill({status:500,json:{error:'Сведения временно недоступны'}});
          const result=q==='старый'?[{...all[0],title:'Устаревшая строка'}]:all.filter(x=>(x.keyword+' '+x.title).toLowerCase().includes(q.toLowerCase()));
          const keywords=result.slice(offset,offset+limit);
          return route.fulfill({json:{keywords,page:{offset,limit,total:result.length,shown:keywords.length,has_more:offset+keywords.length<result.length}}});
        }
        if(url.pathname==='/api/miniapp/channels') {
          assert.equal(req.method(),'GET');
          if(holdPicker) {
            const response=await new Promise(resolve=>pickerRequests.push(resolve));
            return route.fulfill(response);
          }
          return route.fulfill({json:{channels:[]}});
        }
        assert.ok(!url.pathname.startsWith('/api/miniapp/channel_rankings/'),'the picker test must not perform an operation');
        return route.fulfill({json:{ok:true}});
      }
      const name=url.pathname.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file)) return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://positions.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>{openChannelRanks();});
    const view=page.locator('#s-chranks'), list=view.locator('#crList'), pageInfo=view.locator('#crPage');
    const q=view.getByRole('searchbox');
    await list.getByText('Канал 1',{exact:true}).waitFor();
    const base=!!process.env.CR_BASELINE;
    assert.equal(await list.locator('.row').count(),base?500:60);
    const dir=process.env.CR_SHOTS;
    if(dir) await page.screenshot({path:path.join(dir,(base?'before-':'after-')+width+'.png')});
    if(base) {
      assert.equal(await q.count(),0);
      assert.equal(await view.getByRole('button',{name:'Дальше'}).count(),0);
      console.log(width,theme,{rows:500,reachable:500}); await page.close(); continue;
    }
    await list.getByText('Нет замера',{exact:true}).waitFor();
    await list.getByText(/Позиция не записана.*03.12.2026/).waitFor();
    await list.getByText(/#12.*03.12.2026/).first().waitFor();
    for(let pageNo=1;pageNo<=11;pageNo++) {
      await view.getByRole('button',{name:'Дальше'}).click();
      await list.getByText('Канал '+(60*pageNo+1),{exact:true}).waitFor();
      assert.equal(await list.locator('.row').count(),60);
    }
    assert.match(await pageInfo.innerText(),/661–720 из 720/);
    await list.getByText('Канал 720',{exact:true}).waitFor();
    assert.equal(await view.getByRole('button',{name:'Дальше'}).count(),0);
    await q.fill('старый');
    for(let i=0;!release&&i<100;i++) await page.waitForTimeout(15);
    assert.ok(release);
    await q.fill('%_');
    await list.getByText('Канал 720',{exact:true}).waitFor();
    release();
    await page.waitForTimeout(80);
    assert.equal(await list.getByText('Устаревшая строка').count(),0);
    assert.equal(await list.locator('.row').count(),1);
    fail=true;
    await q.fill('ключ');
    await list.getByRole('button',{name:/Повторить/}).waitFor();
    fail=false;
    await list.getByRole('button',{name:/Повторить/}).click();
    await list.getByText('Канал 1',{exact:true}).waitFor();
    assert.equal(await q.inputValue(),'ключ');
    assert.equal(await view.evaluate(el=>el.scrollWidth>el.clientWidth+1),false);
    assert.deepEqual(errors,[]);
    holdPicker=true;
    const sel=view.locator('#crChannel');
    const current=async n=>{
      await page.waitForFunction(n=>window.lastPickerRequest===n,n);
      for(let i=0;pickerRequests.length<=n&&i<100;i++) await page.waitForTimeout(15);
      assert.ok(pickerRequests[n], 'picker request '+n+' did not start');
    };
    const open=async n=>{
      await page.evaluate(n=>{
        if(document.getElementById('s-chranks').classList.contains('show')) back();
        window.lastPickerRequest=n;
        window.lastPickerDone=false;
        openChannelRanks().finally(()=>{
          if(window.lastPickerRequest===n)window.lastPickerDone=true;
          window['pickerDone'+n]=true;
        });
      }, n);
      await current(n);
    };
    const deliver=(n,id)=>pickerRequests[n]({json:{channels:[{channel_id_text:String(id),title:'Цель '+id}]}});
    const done=n=>page.waitForFunction(n=>window['pickerDone'+n]===true,n);
    const exact=async id=>assert.deepEqual(await sel.locator('option').allTextContents(),['Цель '+id]);
    await open(0); await open(1);
    deliver(1,12); await done(1); await exact(12);
    deliver(0,11); await done(0); await exact(12);
    await open(2); await open(3);
    deliver(3,13); await done(3); await exact(13);
    pickerRequests[2]({status:500,json:{error:'Сбой'}}); await done(2); await exact(13);
    await open(4);
    pickerRequests[4]({status:500,json:{error:'Сбой'}}); await done(4);
    assert.deepEqual(await sel.locator('option').allTextContents(),['Ошибка загрузки каналов']);
    await open(5);
    await page.evaluate(()=>{ TK='changed-synthetic-session'; });
    deliver(5,14); await done(5);
    assert.deepEqual(await sel.locator('option').allTextContents(),['Сеанс изменился. Откройте экран заново.']);
    assert.deepEqual(errors,[]);
    console.log(width,theme,{maxRows:60,reachable:720,stale:false});
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
