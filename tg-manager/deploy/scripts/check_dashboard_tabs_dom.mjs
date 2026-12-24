// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-dashboard-'));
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

    let liveGate, analyticsGate, liveCalls=0, analyticsCalls=0;
    let deny = false, failAttention = false, attentionCalls=0, visualCalls=0, attentionPayload;
    const posts=[];
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='dashboard.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (route.request().method() === 'POST' && /\/(dashboard|operations)/.test(url.pathname)) posts.push(url.pathname);
        if (url.pathname === '/api/miniapp/dashboard/live') {
          if (++liveCalls === 1) {
            await new Promise(resolve=>{liveGate=resolve;});
            return route.fulfill({status:500,json:{error:'fixture'}});
          }
          if (deny) return route.fulfill({status:403,json:{error:'Нет доступа'}});
          return route.fulfill({json:{fleet:{total:9,online:8},pulse:{score:91},
                                     attention:{total:0},ops:{running:0}}});
        }
        if (url.pathname === '/api/miniapp/dashboard_realtime') {
          const n = ++analyticsCalls;
          if (n === 2) await new Promise(resolve=>{analyticsGate=resolve;});
          const range = url.searchParams.get('range') || '7d';
          const days = { '7d': 7, '30d': 30, '90d': 90 }[range];
          const history = Array.from({length:days}, (_,i)=>({day:String(i+1),value:0}));
          return route.fulfill({json:{range,total_subscribers:11,total_channels:1,total_posts:0,total_accounts:0,growth_7d:0,
            subs_history:history,views_history:history,engagement_history:history,
            top_channels:[{name:n===2 ? 'Устаревшая аналитика' : 'Тестовый канал',subscribers:11}],recent_activity:[]}});
        }
        if (url.pathname === '/api/miniapp/dashboard/visual') {
          if (++visualCalls === 1) return route.fulfill({status:500,json:{error:'fixture'}});
          return route.fulfill({json:{accounts:[{status:'active', count:3}]}});
        }
        if (url.pathname === '/api/miniapp/dashboard/attention') {
          attentionCalls++;
          return failAttention
            ? route.fulfill({status:500,json:{error:'fixture'}})
            : route.fulfill({json:attentionPayload??{total:1,high:1,items:[
                {title:'Нужна проверка подключения',detail:'Синтетическое исключение',severity:'high'}
              ]}});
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

    await page.goto('http://dashboard.test/miniapp/');
    await page.evaluate(()=>{openUnifiedDashboard();});
    const body = page.locator('#udBody'), tabs = page.locator('#udTabs');
    const analytics = tabs.getByText('Аналитика');
    const attention = tabs.getByText('Требует внимания');
    const fleet = tabs.getByText('Флот сейчас');
    const navigate = async tab => {
      if (process.env.DASH_BASELINE) return tab.click();
      await tab.focus();
      await page.keyboard.press('Enter');
      assert.ok(await tab.evaluate(el => el === document.activeElement && el.offsetHeight >= 44));
      assert.equal(await tab.getAttribute('aria-pressed'), 'true');
      assert.equal(await tabs.locator('[aria-pressed=true]').count(), 1);
    };
    const until=async check=>{
      const end=Date.now()+5000;
      while(!check()&&Date.now()<end) await new Promise(r=>setTimeout(r,20));
      assert.ok(check());
    };
    const shots = process.env.DASH_SHOTS;
    await until(()=>liveGate);
    await navigate(analytics);
    await body.getByText('Тестовый канал').waitFor();
    const late = page.waitForResponse(r=>r.url().endsWith('/dashboard/live'));
    liveGate();
    await (await late).finished();
    if (process.env.DASH_BASELINE) {
      await body.locator('.fl-center').getByText('Повторить').waitFor();
      if(shots) await page.locator('#s-uni-dash').screenshot({path:path.join(shots,'before-'+width+'.png')});
    } else {
      await page.waitForTimeout(130);
      assert.equal(await body.getByText('Тестовый канал').count(),1);
      assert.equal(await body.locator('.err-msg').count(),0);
      if(shots) await page.locator('#s-uni-dash').screenshot({path:path.join(shots,'after-'+width+'.png')});
    }
    // A successful stale read also must not replace the newer tab.
    await navigate(analytics);
    await until(()=>analyticsGate);
    await navigate(attention);
    await body.getByText('Нужна проверка подключения').waitFor();
    const lateAnalytics = page.waitForResponse(r=>r.url().includes('/dashboard_realtime?'));
    analyticsGate();
    await (await lateAnalytics).finished();
    if (process.env.DASH_BASELINE) {
      await body.getByText('Устаревшая аналитика').waitFor();
      console.log(`BEFORE ${width} ${theme}: both delayed responses overwrite the selected tab`);
      await page.close();
      continue;
    }
    await page.waitForTimeout(130);
    assert.equal(await body.getByText('Устаревшая аналитика').count(),0);
    assert.equal(await body.getByText('Нужна проверка подключения').count(),1);
    failAttention = true;
    await navigate(attention);
    const retry=body.getByRole('button',{name:/Повторить/});
    await retry.waitFor();
    failAttention = false;
    await retry.focus();
    await page.keyboard.press('Enter');
    await body.getByText('Нужна проверка подключения').waitFor();
    assert.equal(await attention.getAttribute('aria-pressed'),'true');
    attentionPayload={total:0,high:0,items:[]};
    await navigate(attention);
    await body.getByText('Подтверждённых предупреждений нет',{exact:true}).waitFor();
    attentionPayload={total:1,high:0,items:[{kind:'bots_unavailable',title:'Проверка ботов недоступна',severity:'info'}]};
    await navigate(attention);
    await body.getByText('Проверка неполная',{exact:true}).waitFor();
    assert.equal(await body.getByText('Подтверждённых предупреждений нет',{exact:true}).count(),0);
    assert.equal(await body.locator('button[id^=udBtn]').count(),0);
    for(const malformed of [{total:0,high:0,items:[null]},
        {total:1,high:0,items:[{kind:'bots_unavailable',title:'Недоступно',severity:'info',action:{label:'fixture',screen:'bots'}}]}]){
      attentionPayload=malformed;
      await navigate(attention);
      await retry.waitFor();
      assert.equal(await page.evaluate(()=>_UD_ITEMS.length),0);
      await page.evaluate(()=>_udAct(0));
      assert.deepEqual(posts,[]);
    }
    attentionPayload=undefined;
    await retry.click();
    await body.getByText('Нужна проверка подключения').waitFor();


    await navigate(fleet);
    await body.getByText('Здоровье флота').waitFor();
    deny = true;
    await page.evaluate(()=>_flLoad(true));
    await body.getByText(/Нет доступа/).waitFor();
    assert.equal(await body.getByText('Здоровье флота').count(),0);
    assert.equal(await body.getByRole('button',{name:/Повторить/}).count(),1);
    assert.ok(await page.locator('#s-uni-dash').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await navigate(tabs.getByText('Все разделы'));
    const tile=body.getByRole('button',{name:'Командный центр',exact:true});
    assert.equal(await tile.count(),1,'Command Center tile has keyboard semantics');
    await tile.focus();
    await page.keyboard.press('Enter');
    const cc=page.locator('#s-cmdcenter');
    await cc.getByRole('button',{name:/Повторить/}).waitFor();
    assert.equal(visualCalls,1);
    if (width<800) {
      const ccHeader=cc.locator('.hdr');
      const refresh=ccHeader.getByRole('button',{name:'Обновить',exact:true});
      await refresh.focus();
      await page.keyboard.press('Space');
      await cc.getByText('Активные',{exact:true}).waitFor();
      assert.equal(visualCalls,2);
      const ccBack=ccHeader.getByRole('button',{name:'Назад',exact:true});
      await refresh.focus();
      await page.keyboard.press('Shift+Tab');
      assert.ok(await ccBack.evaluate(el=>el===document.activeElement));
      await page.keyboard.press('Enter');
      await cc.waitFor({state:'hidden'});
      await tile.waitFor();
      deny=false;
      await navigate(attention);
      await body.getByText('Нужна проверка подключения').waitFor();
      const header=page.locator('#s-uni-dash .hdr');
      const refreshDash=header.getByRole('button',{name:'Обновить',exact:true});
      const oldCount=attentionCalls;
      await refreshDash.focus();
      await page.keyboard.press('Enter');
      await until(()=>attentionCalls===oldCount+1);
      await body.getByText('Нужна проверка подключения').waitFor();
      await refreshDash.focus();
      await page.keyboard.press('Shift+Tab');
      const backDash=header.getByRole('button',{name:'Назад',exact:true});
      assert.ok(await backDash.evaluate(el=>el===document.activeElement));
      await page.keyboard.press('Space');
      await page.locator('#s-uni-dash').waitFor({state:'hidden'});
    }
    assert.deepEqual(errors,[]);
    assert.deepEqual(posts,[]);
    console.log(`AFTER ${width} ${theme}: 2/2 stale responses rejected; 44px keyboard tabs, retry, 403 clear`);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
