// Production lazy-build fixture. All HTTP responses are synthetic.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const baseline = process.argv.includes('--baseline');
const frequent = process.argv.includes('--frequent');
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
    for (const scenario of baseline || frequent ? ['main'] : ['main', 'empty', 'error']) {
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
        if (p === '/api/miniapp/vault/status') return route.fulfill({json:{connected:scenario!=='empty'}});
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
      if (frequent) {
        const cold = await page.evaluate(() => window.__lzQuiet(() => ({
          chunks: (window.__lzTrace || []).filter(value => value.startsWith('@')),
          dormant: ['s-accdetail','s-contactedit','s-stars','mo-starsexp'].map(
            id => !!document.querySelector('#' + id + '[data-lz]')),
        })));
        console.log(JSON.stringify({width, coldMarkup: cold.chunks.length, dormant: cold.dormant}));
        assert.ok(!cold.chunks.some(value => value.includes('home-primary')),
          'deduplicating Home shortcuts must not hydrate other screens');
        assert.deepEqual(cold.dormant, [true,true,true,true]);
      }
      const home = page.locator('#s-home');
      const quick = home.locator('.qa-grid').first();
      const initial = await quick.boundingBox();
      const initialCount = requests.filter(p => detailRoutes.includes(p)).length;
      console.log(JSON.stringify({width, color, scenario, quickBottom:Math.round(initial.y + initial.height),detailRequests:initialCount}));
      if (!baseline && !frequent) {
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
        assert.equal(requests.filter(p=>p==='/api/miniapp/vault/status').length,1);
        const vault=home.locator('#vaultPromo');
        if(scenario==='empty')await vault.getByRole('button',{name:'🔌 Подключить'}).waitFor();
        else assert.equal(await vault.isVisible(),false);
        await home.locator('#homeHealthFold summary').click();
        await home.getByText('Синтетический пульс',{exact:true}).waitFor();
        assert.equal(requests.filter(p => detailRoutes.includes(p)).length,metricsCalls + 3);
        await quick.getByRole('button',{name:'Боты'}).click();
        await page.locator('#s-bots.show').waitFor();
        assert.deepEqual(errors,[]);
      }
      if (frequent) {
          await page.evaluate(()=>{
            const usage=Object.fromEntries([
              ["openOps();", "Дубликат операций"],["openAnalytics();", "Дубликат продолжения"],
              ["openCompetitors()", "Конкуренты"],["openContacts()", "Контакты"],
              ["openContacts();", "Дубликат контактов"],["openSettings()", "Настройки"],
              ["openTemplates()", "Шаблоны"],["openFindAll('')", "Поиск"]
            ].map(([key,label],i)=>[key,{label,icon:'🗂',count:20-i}]));
            localStorage.setItem('infragram_usage',JSON.stringify(usage));
            uxRememberScreen('Аналитика', 'openAnalytics()');
            uxResumeHome();
            renderFrequent();
          });
          const usage=home.locator('#freqList');
          assert.equal(await home.locator('#homeResume').getByText('Аналитика',{exact:true}).count(),1);
          assert.equal(await usage.getByText(/Дубликат/).count(),0,'already-visible destination must not be repeated');
          const normal=usage.getByRole('button',{name:'Конкуренты'});
          assert.equal(await normal.count(),1);
          assert.equal(await usage.getByRole('button').count(),4);
          const sample=await usage.getByRole('button').evaluateAll(es=>es.map(el=>Math.round(el.getBoundingClientRect().top)));
          assert.equal(new Set(sample).size,1,'four shortcuts must fit one row');
          // Auth schedules one recovery probe independently of shortcut changes.
          const recovery = '/api/miniapp/organism/pending_open';
          if (!requests.includes(recovery)) {
            await page.waitForResponse(r => new URL(r.url()).pathname === recovery);
          }
          const apiBefore=requests.length;
          await page.evaluate(()=>uxNavPin('Конкуренты','🗂','openCompetitors();'));
          assert.equal(await normal.count(),0);
          assert.equal(await home.locator('#homePinned').getByText('Конкуренты',{exact:true}).count(),1);
          assert.equal(await usage.getByRole('button',{name:'Поиск'}).count(),1);
          await page.evaluate(()=>uxNavPin('Конкуренты','🗂','openCompetitors();'));
          assert.equal(await normal.count(),1);
          assert.equal(await usage.getByRole('button',{name:'Поиск'}).count(),0);
          assert.equal(requests.length,apiBefore,'pin/repaint should not start a network request: ' + requests.slice(apiBefore).join(', '));
          await normal.focus();
          await normal.press('Enter');
          await page.locator('#s-competitors.show').waitFor();
          assert.deepEqual(errors,[]);
        }
      await page.close();
    }
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
