// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-al-'));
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

    const baseline=!!process.env.AL_BASELINE, calls=[];
    let release, teamReads=0;
    const all=Array.from({length:602},(_,i)=>({
      entry_id:i+1,op_id:11,created_at:'2026-12-04T12:00:00Z',
      target:'Ресурс '+(i+1),status:i===600?'error':i===601?'failed':'done',
      message:i>=600?'Причина %_':'',
    }));
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='audit.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if(url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(url.pathname==='/api/miniapp/audit') {
          assert.equal(req.method(),'GET');
          const q=url.searchParams.get('q')||'',v=url.searchParams.get('verdict')||'',offset=+(url.searchParams.get('offset')||0);
          calls.push({q,v,offset});
          if(q==='старый') await new Promise(r=>release=r);
          const data=q==='старый'?[{...all[0],target:'Старая строка'}]:all.filter(r=>
            (!q||(r.target+' '+r.message).includes(q)) && (!v||(v==='failed'&&['failed','error'].includes(r.status))));
          const entries=data.slice(offset,offset+50);
          return route.fulfill({json:{entries,page:{offset,limit:50,total:data.length,shown:entries.length,has_more:offset+entries.length<data.length}}});
        }
        if(url.pathname==='/api/miniapp/team/members') {
          if(++teamReads===1) return route.fulfill({status:500,json:{error:'Недоступно'}});
          return route.fulfill({json:{total:1,members:[{display_name:'Оператор теста',role:'owner'}]}});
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
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://audit.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>{openActionLog();});
    const view=page.locator('#s-actionlog'),list=view.locator('#alList'),q=view.getByRole('searchbox');
    await list.getByText('Ресурс 1',{exact:true}).waitFor();
    const failFilter=view.getByRole('button',{name:/Не удалось/});
    const shot=()=>process.env.AL_SHOTS && page.screenshot({path:path.join(process.env.AL_SHOTS,(baseline?"before-":"after-")+width+".png")});
    if(baseline) {
      await failFilter.click();
      await list.getByText('Ничего не найдено',{exact:true}).waitFor();
      await shot();
      console.log(width,theme,{findings:0}); await page.close(); continue;
    }
    const team=view.locator('#alTeam');
    await team.getByRole('button',{name:/Повторить/}).click();
    await team.getByText('Оператор теста',{exact:true}).waitFor();
    await list.getByText('Ресурс 1',{exact:true}).waitFor();
    await failFilter.focus();
    await failFilter.press('Enter');
    await list.getByText('Ресурс 601',{exact:true}).waitFor();
    await list.getByText('Ресурс 602',{exact:true}).waitFor();
    assert.equal(await failFilter.getAttribute('aria-pressed'),'true');
    await shot();
    await q.fill('старый');
    for(let i=0;!release&&i<100;i++) await page.waitForTimeout(15);
    assert.ok(release);
    await q.fill('%_');
    await list.getByText('Ресурс 601',{exact:true}).waitFor();
    release();
    await page.waitForTimeout(100);
    assert.equal(await list.getByText('Старая строка',{exact:true}).count(),0);
    assert.equal(await list.getByText('Причина %_',{exact:true}).count(),2);
    assert.deepEqual(calls.at(-1),{q:'%_',v:'failed',offset:0});
    assert.equal(await view.evaluate(el=>el.scrollWidth>el.clientWidth+1),false);
    assert.deepEqual(errors,[]);
    console.log(width,theme,{findings:2,stale:false,teamReads});
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
