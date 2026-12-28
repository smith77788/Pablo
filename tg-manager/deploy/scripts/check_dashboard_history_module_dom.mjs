import assert from 'node:assert/strict';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';
const folder=mkdtempSync(join(tmpdir(),'infr-dashboard-history-'));
let browser;
try {
  for (const mode of ['lazy','full']) execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1],lazy=sys.argv[2]=="lazy")',join(folder,mode),mode]);
  browser=await(await chromiumOf()).launch(LAUNCH);
  for (const mode of ['lazy','full']) for (const width of [320,390]) {
    const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true});
    const errors=[],writes=[],queries=[];let fail=false,empty=false;
    const base=await serveSyntheticMiniApp(page,join(folder,mode),(u,r)=>{
      if(u.pathname.endsWith('/auth'))return {ok:true,token:'synthetic-history-read',user_id:1};
      if(r.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(u.pathname))writes.push(u.pathname);
      if(u.pathname==='/api/miniapp/analytics/dashboard') return {ok:true,accounts:{active:2,total:3},operations_24h:{total:7},audience:{total_users:5},health:{avg_trust:70}};
      if(u.pathname==='/api/miniapp/analytics/historical'){
        queries.push([u.searchParams.get('metric'),u.searchParams.get('days')]);
        return {ok:true,data:empty?[]:[{date:'2026-12-01',total:3,new_users:2,avg_health:70},{date:'2026-12-02',total:4,new_users:3,avg_health:90}]};
      }
      return {ok:true,items:[],accounts:[],bots:[],channels:[],stats:{}};
    });
    await page.route('**/api/miniapp/analytics/historical?*',async r=>fail?r.fulfill({status:503,json:{error:'synthetic unavailable'}}):r.fallback());
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(()=>{
      const noop=()=>{};window.__lzNoIdle=true;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{initData:'synthetic-history-init',initDataUnsafe:{user:{id:1}},version:'8.0',platform:'android',colorScheme:'dark',themeParams:{},ready:noop,expand:noop,onEvent:noop,offEvent:noop,BackButton:{show:noop,hide:noop,onClick:fn=>{window.__nativeBack=fn}},HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}}}),set:noop});
    });
    await page.goto(base);await page.waitForFunction(()=>window.__appBooted&&TK==='synthetic-history-read');
    await page.evaluate(()=>goTab('more'));
    await page.locator('#moreSearch').fill('Дашборд');
    const tile=page.locator('.mgmt-tile[onclick="openUnifiedDashboard()"]').first();
    await tile.click();
    const byDay=page.locator('#s-uni-dash.show .mod-tabs').getByText('По дням',{exact:false});
    await byDay.click();
    const screen=page.locator('#s-dashboard.show');await screen.waitFor();
    await screen.locator('#dashSeriesSum').getByText('Всего за период: 7',{exact:false}).waitFor();
    await screen.locator('#dashMetricChips .chip').getByText('Здоровье').click();
    await screen.locator('#dashSeriesSum').getByText('Последний замер: 90',{exact:false}).waitFor();
    await screen.locator('#dashDayChips .chip').getByText('7 дней',{exact:true}).click();
    await page.waitForFunction(()=>Array.from(document.querySelectorAll('#dashDayChips .on')).some(c=>c.textContent==='7 дней'));
    await screen.locator('#dashSeriesSum').getByText('Последний замер: 90',{exact:false}).waitFor();
    assert.ok(queries.some(q=>q[0]==='health'&&q[1]==='7'));
    // Return to the actual catalog and open the same dashboard again; preferences survive.
    await page.evaluate(()=>window.__nativeBack());
    await page.locator('#s-more.show').waitFor();
    await page.locator('#moreSearch').fill('Дашборд');
    await tile.click();await byDay.click();
    await screen.locator('#dashSeriesSum').getByText('Последний замер: 90',{exact:false}).waitFor();
    assert.equal(await screen.locator('#dashMetricChips .on').innerText(),'Здоровье');
    assert.equal(await screen.locator('#dashDayChips .on').innerText(),'7 дней');
    fail=true; await screen.getByText('Обновить',{exact:false}).first().click();
    await screen.locator('#dashSeriesEmpty .err-retry').waitFor();
    assert.equal(await screen.locator('#dashChart').count(),1);
    fail=false;empty=true;await screen.locator('#dashSeriesEmpty .err-retry').click();
    await screen.locator('#dashSeriesEmpty').getByText('За выбранный период записей нет.',{exact:false}).waitFor();
    assert.equal(await screen.locator('#dashChart').count(),1);
    assert.equal(await screen.locator('#dashSeriesSum').innerText(),'');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
    assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);
    console.log('OK',mode,width);await page.close();
  }
}finally{await browser?.close();rmSync(folder,{recursive:true,force:true});}
