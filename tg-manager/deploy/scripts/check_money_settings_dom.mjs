// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-money-'));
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

    const baseline=!!process.env.MS_BASELINE;
    let settings={currency:'USD',manual_rates:{EUR:0.95,CAD:1.22},
      choices:['USD','EUR','UAH'],effective_rates:{EUR:0.9112}};
    let release, monthRelease, hold=false, fail=false, gets=0;
    const posts=[];
    const cohort=label=>({totals:{people:1},money:{symbol:'$',currency:'USD'},
      periods:2,cohorts:[{label,size:1,ltv:[4,5]}]});
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='money.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if(url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname==='/api/miniapp/money_settings') {
          if (req.method()==='GET') {
            gets++;
            return route.fulfill({json:settings});
          }
          assert.equal(req.method(),'POST');
          const body=req.postDataJSON();
          posts.push(body);
          if (hold) await new Promise(r=>{release=r;});
          if (fail) {
            fail=false;
            return route.fulfill({status:400,json:{error:'Временно не сохранено'}});
          }
          settings={...settings,...body};
          return route.fulfill({json:{ok:true,...body}});
        }
        if(url.pathname==='/api/miniapp/cohorts') {
          const monthly=url.searchParams.get('grain')==='month';
          if(monthly) await new Promise(r=>{monthRelease=r;});
          return route.fulfill({json:cohort(monthly?'Месячная строка':'Недельная строка')});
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

    await page.goto('http://money.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const open=()=>page.evaluate(()=>{openMoneySettings();});
    const screen=page.locator('#s-moneyset'), select=screen.locator('#ms-cur');
    const eur=screen.locator('[data-cur=EUR]'), usd=screen.locator('[data-cur=USD]');
    const save=screen.getByRole('button',{name:/Сохранить/});
    const until=async f=>{for(let i=0;!f()&&i<150;i++) await page.waitForTimeout(20); assert.ok(f());};
    await open(); await eur.waitFor();
    const shots=process.env.MS_SHOTS;
    if(shots) await page.screenshot({path:path.join(shots,(baseline?'before-':'after-')+width+'.png')});
    await eur.fill('0,97');
    await select.selectOption('EUR');
    await usd.fill('1,04');
    await select.selectOption('USD');
    const preserved=await eur.inputValue();
    assert.equal(preserved,baseline?'':'0,97');
    const cad=screen.locator('[data-cur=CAD]');
    assert.equal(await cad.count(),baseline?0:1);
    if (!baseline) {
      assert.equal(await cad.inputValue(),'1.22');
      assert.ok(await screen.getByRole('textbox',{name:'Курс EUR в USD'}).evaluate(e=>e.offsetHeight>=44));
      assert.ok(await screen.locator('form').evaluate(e=>e.scrollWidth<=e.clientWidth+1));
      await select.selectOption('EUR');
      assert.equal(await usd.inputValue(),'1,04');
      await select.selectOption('USD');
      await eur.fill('1000000000');
      await save.click();
      await screen.getByText('Неверный курс EUR.').waitFor();
      assert.equal(posts.length,0);
      assert.equal(await eur.evaluate(e=>document.activeElement===e),true);
      await eur.fill('0,97'); fail=true;
      await save.press('Enter');
      await screen.getByText('Временно не сохранено',{exact:true}).waitFor();
      assert.equal(await eur.inputValue(),'0,97');
      assert.deepEqual(posts[0],{currency:'USD',manual_rates:{EUR:.97,CAD:1.22}});
      hold=true;
      await save.evaluate(e=>{e.click();e.click();});
      await until(()=>release);
      assert.equal(posts.length,2);
      assert.ok(await select.isDisabled());
      await page.evaluate(()=>{back();});
      const before=gets;
      await open();
      assert.equal(gets,before);
      release();
      await eur.waitFor();
      assert.equal(await eur.inputValue(),'0.97');
      assert.equal(gets,before+1);
      assert.equal(await screen.evaluate(e=>e.classList.contains('show')),true);
      assert.deepEqual(posts[0],posts[1]);
    }
    const co=page.locator('#s-cohorts');
    await page.evaluate(()=>{openCohorts('month');});
    await until(()=>monthRelease);
    await page.evaluate(()=>{openCohorts('week');});
    await co.getByText('Недельная строка',{exact:true}).waitFor();
    const older=page.waitForResponse(r=>r.url().includes('cohorts?grain=month'));
    monthRelease();
    await (await older).finished();
    await page.waitForTimeout(120);
    assert.equal(await co.getByText('Месячная строка',{exact:true}).count(),baseline?1:0);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,theme,preserved,hiddenRate:!baseline,
      staleCohortRows:baseline?1:0,posts:posts.length}));
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
