// Production lazy-build fixture. All HTTP responses are synthetic.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const baseline = process.argv.includes('--baseline');
const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-home-workbench-'));
const widths = [[320, 'dark'], [390, 'light']];
const detailRoutes = [
  '/api/miniapp/dashboard',
  '/api/miniapp/networks/project_overview',
  '/api/miniapp/organism/pulse',
  '/api/miniapp/vault/status',
];
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, color] of widths) {
    for (const scenario of baseline ? ['main'] : ['main', 'empty', 'error']) {
      const page = await browser.newPage({viewport:{width,height:640}, serviceWorkers:'block'});
      page.setDefaultTimeout(7000);
      const errors = [], requests = [];
      let metricsCalls = 0;
      page.on('pageerror', error => errors.push(error.message));
      await page.route('**/*', async route => {
        const url = new URL(route.request().url()), p = url.pathname;
        if (url.hostname !== 'homeworkbench.test') return route.abort();
        if (p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
        if (p.startsWith('/api/')) requests.push(p);
        if (p === '/api/miniapp/auth') return route.fulfill({json:{token:'stub',user_id:1}});
        if (p === '/api/miniapp/dashboard') {
          if (++metricsCalls === 1 && scenario === 'error') {
            return route.fulfill({status:500,json:{error:'Тестовый сбой'}});
          }
          return route.fulfill({json:{bots:scenario === 'empty' ? 0 : 123, accounts:4,
            recent_activity: scenario === 'empty' ? [] : [
              {action:'bot_added',created_at:new Date(Date.now()-60_000).toISOString()},
              {action:'broadcast_sent',created_at:'2024-01-01T10:00:00Z'},
            ]}});
        }
        if (p === '/api/miniapp/summary') {
          if (scenario === 'error') return route.fulfill({status:500,json:{error:'Тестовый сбой'}});
          return route.fulfill({json:{days:7,has_resources:scenario !== 'empty',
            attention:scenario === 'empty' ? [] : [{severity:'warning',title:'Проверьте очередь',
              detail:'Есть операция, которая требует внимания.'}],
            money:{by_currency:{},orders:0}, leads:{value:8}, replies:{value:31}, reach:{value:56}}});
        }
        if (p === '/api/miniapp/networks/project_overview') {
          return route.fulfill({json:{enabled:true,projects:[],total:0}});
        }
        if (p === '/api/miniapp/organism/pulse') {
          return route.fulfill({json:{narrative:'Синтетический пульс',suggestions:[]}});
        }
        if (p === '/api/miniapp/vault/status') return route.fulfill({json:{connected:true}});
        if (p.startsWith('/api/')) return route.fulfill({json:{ok:true,items:[],total:0}});
        const asset = path.resolve(output,p.replace(/^\/miniapp\//,'') || 'index.html');
        if (!asset.startsWith(output + path.sep) || !fs.existsSync(asset)) return route.fulfill({status:404});
        const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
        return route.fulfill({path:asset,contentType:types[path.extname(asset)]});
      });
      await page.addInitScript(colorScheme => {
        if (window.top !== window.self) return;
        window.__lzNoIdle = true;
        const noop = () => {};
        const wa = {initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme,
          themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
          setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
          HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
          BackButton:{show:noop,hide:noop,onClick:noop}};
        Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
        localStorage.setItem('infragram_session_token','stub');
      },color);
      await page.goto('http://homeworkbench.test/miniapp/');
      await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
      const summary = page.locator('#summaryWrap');
      await summary.getByText(scenario === 'error' ? 'Не удалось загрузить итоги'
        : scenario === 'empty' ? 'Пока нечего проверять' : 'Проверьте очередь',{exact:true}).waitFor();
      const home = page.locator('#s-home');
      const quick = home.locator('.qa-grid').first();
      const initial = await quick.boundingBox();
      const initialCount = requests.filter(p => detailRoutes.includes(p)).length;
      console.log(JSON.stringify({width, color, scenario, quickBottom:Math.round(initial.y + initial.height),detailRequests:initialCount}));
      if (!baseline) {
        assert.ok(initial.y >= 0 && initial.y + initial.height <= 280,'Primary controls should fit at the top of a short phone');
        assert.equal(initialCount,0);
        assert.equal(await quick.getByRole('button').count(),4);
        assert.equal(await page.locator('#kpiScroll').isVisible(),false);
        await home.locator('#homeMetricsFold summary').click();
        if (scenario === 'error') {
          const retry = home.locator('#homeDataStatus button');
          await retry.waitFor();
          assert.match(await home.locator('#homeDataStatus').textContent(), /Показатели недоступны. Это не нулевые значения/);
          await retry.click();
        }
        await home.locator('#actList').getByText(scenario === 'empty' ? 'Нет активности' : 'Бот добавлен',{exact:true}).waitFor();
        await home.locator('#miniChart').getByText(scenario === 'empty' ? 'Нет недавних операций' : '1 в срезе',
          {exact:true}).waitFor();
        if (scenario !== 'empty') await home.locator('#miniChart').getByText(
          'Из последних 10 операций, не полная статистика',{exact:true}).waitFor();
        assert.equal(metricsCalls,scenario === 'error' ? 2 : 1);
        await home.locator('#homeMetricsFold summary').click();
        await home.locator('#homeMetricsFold summary').click();
        assert.equal(requests.filter(p => p === detailRoutes[0]).length,metricsCalls);
        await home.locator('#homeProjectsFold summary').click();
        await home.getByText('Проектов пока нет.',{exact:false}).waitFor();
        await home.locator('#homeHealthFold summary').click();
        await home.getByText('Синтетический пульс',{exact:true}).waitFor();
        assert.equal(requests.filter(p => detailRoutes.includes(p)).length,metricsCalls + 3);
        await quick.getByRole('button',{name:'Боты'}).click();
        await page.locator('#s-bots.show').waitFor();
        assert.deepEqual(errors,[]);
      }
      await page.close();
    }
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
