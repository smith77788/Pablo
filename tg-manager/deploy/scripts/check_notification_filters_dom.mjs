// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-notices-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.message));

    const kinds=[{key:'ops',label:'Операции',icon:'⚙️'},{key:'state',label:'Состояние',icon:'🟢'}];
    const item=(id,title,unread=true)=>({id,title,kind:'Операции',icon:'🔔',unread,created_at:'2026-12-02T00:00:00Z'});
    const initial=item(9,'Операция завершилась');
    const pending=item(5,'Операция ожидает');
    const old=item(4,'Устаревшая страница',false);
    let gate, olderGate, consumed=false, failure=false, reads=[];
    const posts=[];
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='notices.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname==='/api/miniapp/notifications') {
          const pref=url.searchParams.get('pref'), unread=url.searchParams.has('unread'), offset=Number(url.searchParams.get('offset'));
          reads.push({pref,unread,offset});
          if (pref==='ops' && !unread && !gate) await new Promise(resolve=>{gate=resolve;});
          if (offset) await new Promise(resolve=>{olderGate=resolve;});
          if (failure) return route.fulfill({status:500,json:{error:'fixture'}});
          const items=offset?[old]:pref==='state'?[]:unread?(consumed?[]:[pending]):pref==='ops'?[old]:[initial,pending];
          return route.fulfill({json:{items,unread:consumed?0:1,kinds,page:{has_more:!offset&&!consumed&&pref!=='state'}}});
        }
        if (url.pathname==='/api/miniapp/notifications/read') {
          posts.push(route.request().postDataJSON());
          consumed=true;
          return route.fulfill({json:{unread:0}});
        }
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
        showConfirm:(text,done)=>{(window.settingConfirms ||= []).push({text,done});},
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);





    await page.goto('http://notices.test/miniapp/');
    await page.evaluate(()=>{openNotificationsFeed();});
    const list=page.locator('#nfList'), chips=page.locator('#nfChips');
    await list.getByText(initial.title).waitFor();
    await chips.getByRole('button',{name:/Операции/}).click();
    const until=async check=>{
      const end=Date.now()+5000;
      while(!check()&&Date.now()<end) await new Promise(r=>setTimeout(r,20));
      assert.ok(check());
    };
    await until(()=>gate);
    await chips.getByRole('button',{name:/Непрочитанные/}).click();
    if(process.env.NOTICE_BASELINE){
      assert.equal(reads.filter(x=>x.unread).length,0);
      gate();
      await list.getByText(old.title,{exact:true}).waitFor();
      const shots=process.env.NOTICE_SHOTS;
      if(shots) await page.locator('#s-notifications').screenshot({path:path.join(shots,'before-'+width+'.png')});
      console.log(`BEFORE ${width} ${theme}: unread selection ignored during slow query; a read notice shown`);
      await page.close();
      continue;
    }
    await list.getByText(pending.title).waitFor();
    const firstLate=page.waitForResponse(r=>r.url().includes('pref=ops')&&!r.url().includes('unread=1'));
    gate();
    await (await firstLate).finished();
    await page.waitForFunction(()=>document.querySelector('#nf-chip-unread[aria-pressed=true]'));
    const unread=chips.getByRole('button',{name:/Непрочитанные/});
    assert.ok(await unread.evaluate(el=>el===document.activeElement && el.offsetHeight>=44));
    assert.equal(reads.filter(x=>x.unread).length,1);
    const shots=process.env.NOTICE_SHOTS;
    if(shots) await page.locator('#s-notifications').screenshot({path:path.join(shots,'after-'+width+'.png')});
    assert.equal(await list.getByText(old.title,{exact:true}).count(),0);
    await page.getByRole('button',{name:'Загрузить ещё'}).click();
    await until(()=>olderGate);
    const state=chips.getByRole('button',{name:/Состояние/});
    await state.focus();
    await page.keyboard.press('Enter');
    await list.getByText('Ничего не найдено',{exact:true}).waitFor();
    const pageLate=page.waitForResponse(r=>r.url().includes('offset=1'));
    olderGate();
    await (await pageLate).finished();
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    await page.waitForFunction(()=>document.querySelector('#nf-chip-1[aria-pressed=true]'));
    assert.equal(await list.getByText(old.title,{exact:true}).count(),0);
    await chips.getByRole('button',{name:/Операции/}).click();
    await list.getByText(pending.title).click();
    await list.getByText('Ничего не найдено',{exact:true}).waitFor();
    assert.deepEqual(posts,[{ids:[5]}]);
    failure=true;
    await unread.click();
    await list.getByRole('button',{name:/Повторить/}).waitFor();
    failure=false;
    await list.getByRole('button',{name:/Повторить/}).click();
    await list.getByText(old.title,{exact:true}).waitFor();
    assert.equal(await unread.getAttribute('aria-pressed'),'false');
    assert.ok(await list.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert.deepEqual(errors,[]);
    console.log(`AFTER ${width} ${theme}: latest filter wins, obsolete page dropped, keyboard works, read row removed, reload restores correct filter`);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
