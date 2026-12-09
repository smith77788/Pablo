// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-projects-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));

    const label='Внутренний проект '+ 'длинное-название-'.repeat(8);
    const primary={enabled:true,total:1,issue_days:7,projects:[
      {id:42,name:label,node_count:5,unavailable:1,in_flight:0,failed:1,issue_id:'901'}]};
    let next=500, gate, delay=false, requests=0;
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='projects.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname==='/api/miniapp/networks/project_overview') {
          requests++;
          if (delay) { delay=false; await new Promise(resolve=>{gate=resolve;}); return route.fulfill({json:primary}); }
          if (next!==200) return route.fulfill({status:next,json:{error:'fixture'}});
          return route.fulfill({json:primary});
        }
        if (url.pathname==='/api/miniapp/networks')
          return route.fulfill({json:{networks:[primary.projects[0]]}});
        if (url.pathname==='/api/miniapp/networks/42')
          return route.fulfill({json:{id:42,nodes:[],edges:[],topology_history:[]}});
        if (url.pathname==='/api/miniapp/operations') return route.fulfill({json:{operations:[],total:0}});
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


    await page.goto('http://projects.test/miniapp/');
    const home=page.locator('#homeProjects');
    const card=home.getByRole('button',{name:label,exact:true});
    const retry=home.getByRole('button',{name:'Повторить',exact:true});
    await home.getByText(/Проекты не загрузились|Не удалось загрузить проекты/).waitFor({state:'attached'});
    const before=!!process.env.PROJECT_COLD_BASELINE;
    assert.equal(await retry.isVisible(), !before);
    if (before) {
      if (process.env.PROJECT_SHOTS) await page.screenshot({path:path.join(process.env.PROJECT_SHOTS,'cold-before-'+width+'.png')});
      console.log(`BEFORE ${width} ${theme}: first failed response has no visible retry or project list link`);
      await page.close();
      continue;
    }
    assert.equal(await card.count(),0);
    const all=home.getByRole('button',{name:'Все проекты',exact:true});
    await all.focus();
    const listRequest=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/miniapp/networks');
    await page.keyboard.press('Enter');
    await listRequest;
    await page.locator('#s-network-builder.show').waitFor();
    const project=page.locator('#netBuilderList').getByText(label,{exact:true});
    await project.waitFor();
    const detail=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/miniapp/networks/42');
    await project.click();
    await detail;
    await page.locator('#netTopologyHistory:not([hidden])').waitFor();
    await page.evaluate(()=>back());
    if (process.env.PROJECT_SHOTS) await home.screenshot({path:path.join(process.env.PROJECT_SHOTS,'cold-after-'+width+'.png')});
    assert.ok(await home.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    next=200;
    await retry.focus();
    await page.keyboard.press('Enter');
    await card.waitFor();
    if (process.env.PROJECT_SHOTS) await home.screenshot({path:path.join(process.env.PROJECT_SHOTS,'loaded-'+width+'.png')});
    assert.ok(await home.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    next=500;
    await page.evaluate(()=>loadHomeProjects());
    await retry.waitFor();
    assert.equal(await card.count(),1);
    if (process.env.PROJECT_SHOTS) await home.screenshot({path:path.join(process.env.PROJECT_SHOTS,'warm-after-'+width+'.png')});
    await home.getByRole('status').getByText(/не обновились/).waitFor();
    const old=await card.elementHandle();
    next=200;
    await retry.focus();
    await page.keyboard.press('Enter');
    await retry.waitFor({state:'hidden'});
    await home.getByRole('status').waitFor({state:'detached'});
    assert.ok(await card.isVisible());
    assert.equal(await old.evaluate(el=>el.isConnected),false);
    next=500;
    await page.evaluate(()=>loadHomeProjects());
    const destination=page.waitForRequest(r=>r.url().includes('/operations?') && new URL(r.url()).searchParams.get('project_id')==='42');
    await home.getByRole('button',{name:'Журнал',exact:true}).focus();
    await page.keyboard.press('Enter');
    await destination;
    await page.locator('#s-ops.show').waitFor();
    assert.ok((await page.locator('#opsTitle').innerText()).startsWith('Журнал: '));
    await page.evaluate(()=>back());
    for (const code of [403,404]) {
      next=code;
      await page.evaluate(()=>loadHomeProjects());
      assert.equal(await home.locator('button').count(),0);
      assert.equal(await home.isVisible(),false);
      next=200;
      await page.evaluate(()=>loadHomeProjects());
      await card.waitFor();
    }
    delay=true;
    const prior=requests;
    await page.evaluate(()=>{window.oldProjectLoad=loadHomeProjects();});
    const end=Date.now()+5000;
    while (!gate && Date.now()<end) await new Promise(resolve=>setTimeout(resolve,20));
    assert.equal(requests,prior+1);
    assert.ok(gate);
    next=403;
    await page.evaluate(()=>loadHomeProjects());
    gate();
    await page.evaluate(()=>window.oldProjectLoad);
    assert.equal(await home.locator('button').count(),0);
    assert.equal(await home.isVisible(),false);
    assert.deepEqual(errors,[]);
    console.log(`AFTER ${width} ${theme}: first failure → exact project via backup list or retry; stale cards, journal and access checks`);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
