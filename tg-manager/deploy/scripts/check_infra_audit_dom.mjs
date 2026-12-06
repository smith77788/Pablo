// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-audit-'));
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

    const baseline=!!process.env.IA_BASELINE, requests=[];
    const long='СинтетическийОбъект'.repeat(14);
    const row=(id,label)=>({id,action:'publish',action_ru:label,result:'fail',tone:'fail',
      target:long,error_ru:'Подтверждение не получено',error_raw:'synthetic-diagnostic'});
    const summary={total:120,ok:75,warn:15,fail:30,top_errors:Array.from({length:6},(_,i)=>({
      reason:'Причина '+i,action_ru:'Публикация',count:5})),
      actions:[{action:'publish',action_ru:'Публикация',count:30,fail:3}]};
    let release, slow=false, pageHits=0;
    await page.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='audit.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname!=='/api/miniapp/infra/audit') return route.fulfill({json:{ok:true}});
        assert.equal(req.method(),'GET');
        const p=url.searchParams, result=p.get('result'), q=p.get('q'), offset=Number(p.get('offset'));
        requests.push({result,q,offset});
        if (offset) {
          pageHits++;
          await new Promise(r=>setTimeout(r,180));
          if (pageHits===1) return route.fulfill({status:400,json:{error:'Временно недоступно'}});
          return route.fulfill({json:{total:3,rows:[row(10,'Первый объект'),row(12,'Следующая запись')]}});
        }
        if (result==='fail' && slow) {
          await new Promise(r=>{release=r;});
          return route.fulfill({json:{total:1,rows:[row(13,'Устаревший ответ')],summary}});
        }
        const rows=q==='missing'?[]:[row(10,'Первый объект'),row(11,'Вторая запись')];
        return route.fulfill({json:{total:rows.length?3:0,rows,summary}});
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
    const screen=page.locator('#s-infraaudit');
    const view=async result=>page.evaluate(result=>{openInfraAudit(result);},result);
    await view('all');
    await screen.getByText('Первый объект',{exact:true}).waitFor();
    const first=screen.getByText('Первый объект',{exact:true});
    const top=await first.evaluate(e=>Math.round(e.getBoundingClientRect().top));
    const shots=process.env.IA_SHOTS;
    if (shots) await page.screenshot({path:path.join(shots,(baseline?'before-':'after-')+width+'.png')});
    if (!baseline) {
      assert.equal(await screen.getByRole('textbox',{name:'Поиск по журналу'}).count(),1);
      const button=screen.getByRole('button',{name:'Сбои',exact:true});
      assert.ok((await button.evaluate(el=>el.offsetHeight))>=44);
      await button.focus();
      await page.keyboard.press('Space');
      await first.waitFor();
      assert.equal(await button.getAttribute('aria-pressed'),'true');
      assert.equal(await button.evaluate(el=>el===document.activeElement),true);
      const disclosure=screen.locator('#iaList summary').first();
      assert.ok(await disclosure.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
      await disclosure.focus();
      await page.keyboard.press('Enter');
      await screen.locator('details[open]').getByText('synthetic-diagnostic',{exact:true}).waitFor();
      assert.equal(await screen.locator('#iaList details[open]').count(),1);
      const more=screen.getByRole('button',{name:/Показать ещё/});
      await more.evaluate(e=>{e.click();e.click();});
      await screen.getByRole('button',{name:/Повторить/}).waitFor();
      assert.equal(pageHits,1);
      assert.equal(await screen.locator('#iaList details[open]').count(),1);
      await screen.getByRole('button',{name:/Повторить/}).click();
      await screen.getByText('Следующая запись',{exact:true}).waitFor();
      assert.equal(await screen.locator('#iaList details[open]').count(),1);
      assert.equal(await first.count(),1);
      assert.deepEqual(requests.filter(r=>r.offset).map(r=>r.offset),[2,2]);
    }
    slow=true;
    await view('fail');
    for(let i=0;!release&&i<100;i++) await page.waitForTimeout(20);
    assert.ok(release);
    await view('ok');
    await first.waitFor();
    const old=page.waitForResponse(r=>r.url().includes('result=fail'));
    release();
    await (await old).finished();
    await page.waitForTimeout(100);
    assert.equal(await screen.getByText('Устаревший ответ',{exact:true}).count(),baseline?1:0);
    if (!baseline) {
      const search=screen.getByRole('textbox',{name:'Поиск по журналу'});
      await search.fill('missing');
      assert.equal(await screen.getByRole('button',{name:/CSV/}).count(),0);
      await screen.getByText('Записей по этим фильтрам нет').waitFor();
      await screen.getByRole('button',{name:'Сбросить фильтры'}).click();
      await first.waitFor();
      assert.equal(await search.inputValue(),'');
      const summaries=screen.locator('#iaSummary details');
      assert.equal(await summaries.getAttribute('open'),null);
      await summaries.locator('summary').click();
      await summaries.getByRole('button',{name:'Публикация · 30'}).click();
      await first.waitFor();
      assert.match(await screen.locator('#iaFilters').innerText(),/Действие:/);
      assert.deepEqual(errors,[]);
    }
    console.log(JSON.stringify({width,theme,firstRowY:top,staleRows:baseline?1:0,
      paginationRequests:pageHits,keyboard:!baseline}));
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
