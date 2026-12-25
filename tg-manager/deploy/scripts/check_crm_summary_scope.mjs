// Actual lazy CRM summary, current owner proof, no external traffic.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'crm-summary-scope-'));
let phase='wish', oldForecast;
const stages=['lead','contact','proposal','negotiation','won','lost'];
const controls={overdue_now:0,cold_now:0,promises_broken:0,wishes_waiting:0,won_by_bot_30d:{bot:0}};
const server=http.createServer(async(req,res)=>{
  const u=new URL(req.url,'http://local');
  if(u.pathname.startsWith('/api/')){
    let data={ok:true,items:[],rows:[],stats:{}};
    if(u.pathname==='/api/miniapp/auth')data={token:'stub-a'};
    if(u.pathname==='/api/miniapp/crm/contacts')data={contacts:[],total:0,all_tags:[]};
    if(u.pathname==='/api/miniapp/uch/crm/pipeline'){
      if(phase==='empty')await new Promise(r=>setTimeout(r,150));
      data={...controls,stages:stages.map(stage=>({stage,count:0,by_currency:{}})),total:0};
      if(phase==='wish')data.wishes_waiting=3;
      if(phase==='lost')data.stages[5].count=2;
      if(phase==='a')Object.assign(data.stages[0],{count:17,by_currency:{USD:111111}});
      if(phase==='b')Object.assign(data.stages[0],{count:2,by_currency:{USD:222}});
      if(phase==='unconfirmed'){data.stages[0].count=1;data.won_by_bot_30d=null;}
      if(phase==='badbot')data.won_by_bot_30d={bot:'0'};
      if(phase==='legacy')data.stages.push({stage:'legacy',count:1,by_currency:{USD:500}});
      data.total=data.stages.reduce((acc,x)=>acc+x.count,0);
      if(phase==='truncated')data.stages=[];
      if(phase==='missing')delete data.overdue_now;
      if(phase==='duplicate')data.stages.push(data.stages[0]);
      if(phase==='mismatch')data.total=5;
      if(phase==='currency')data.stages[0].by_currency={USD:'500'};
      if(phase==='invalidcount')data.stages[0].count='0';
    }
    if(u.pathname==='/api/miniapp/crm/funnel_analytics'){
      const snap=phase;
      if(snap==='a')await new Promise(r=>oldForecast=r);
      data={forecast_by_currency:snap==='a'?{USD:987654}:snap==='b'?{USD:123}:null,cold_at_risk_by_currency:null};
    }
    res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify(data));
  }
  const file=path.resolve(dir,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
  if(!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()){res.writeHead(404);return res.end();}
  res.writeHead(200,{'Content-Type':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html'});
  res.end(fs.readFileSync(file));
});
let browser;
try{
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(*sys.argv[1:])',path.join(root,'mini_app'),dir],{cwd:root});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    phase='wish';oldForecast=null;
    const page=await browser.newPage({viewport:{width,height:850},isMobile:true,hasTouch:true});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(7000);
    await page.route('**/*',r=>{
      const u=new URL(r.request().url());
      if(u.hostname!=='127.0.0.1')return r.abort();
      if(u.pathname.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
      return r.continue();
    });
    await page.addInitScript(()=>{
      if(window!==window.top)return;
      window.__lzNoIdle=true;const noop=()=>{};
      const wa={initData:'stub-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
    await page.evaluate(()=>openCRM());
    const summary=page.locator('#crmSummary'),bar=page.locator('#crmStageBar');
    await bar.getByRole('button',{name:/Ждут товар 3/}).waitFor();
    if(process.env.CRM_SUMMARY_BASELINE)assert.equal(await summary.locator('.crm-t-wish').count(),0);
    else await summary.locator('.crm-t-wish').waitFor();
    phase='lost';await page.evaluate(()=>crmAct('tools'));
    await bar.getByRole('button',{name:/Проиграно 2/}).waitFor();
    if(process.env.CRM_SUMMARY_BASELINE)assert.equal(await summary.locator('.crm-funnel').count(),0);
    else await summary.locator('.crm-funnel').getByRole('button',{name:'Проиграно: 2',exact:true}).waitFor();
    phase='a';await page.evaluate(()=>crmAct('tools'));
    await summary.locator('.crm-hero-val').getByText(/111\s*111/).waitFor();
    for(let i=0;i<100&&!oldForecast;i++)await new Promise(r=>setTimeout(r,20));
    assert.ok(oldForecast);
    await page.evaluate(()=>{tg.initData='stub-b';TK='stub-b';_deviceProof=_editorProof();window.dispatchEvent(new Event('focus'));});
    if(process.env.CRM_SUMMARY_BASELINE){
      assert.match(await summary.textContent(),/111\s*111/);
      oldForecast();await page.waitForTimeout(100);
      console.log(width,'RED wish-only lost-only dashboard hidden; old proof summary remains');
    }else{
      assert.doesNotMatch(await summary.textContent(),/111\s*111/);
      assert.equal(await bar.getByRole('button',{name:/Лид 17/}).count(),0);
      phase='b';await page.evaluate(()=>crmAct('tools'));
      await summary.locator('.crm-hero-val').getByText(/222 USD/).waitFor();
      await summary.locator('#crmForecast').getByText(/123 USD/).waitFor();
      oldForecast();await page.waitForTimeout(150);
      assert.doesNotMatch(await summary.textContent(),/987\s*654|111\s*111/);
      await page.evaluate(()=>{tg.initData='stub-c';TK='stub-c';_deviceProof=_editorProof();document.dispatchEvent(new Event('visibilitychange'));});
      assert.doesNotMatch(await summary.textContent(),/222 USD|123 USD/);
      console.log(width,'GREEN wish/lost-only visible, passive owner retirement and late forecast isolation');
    }
    if(!process.env.CRM_SUMMARY_BASELINE){
      const refresh = async nextPhase => {
        phase=nextPhase;
        await Promise.all([
          page.waitForResponse(r=>new URL(r.url()).pathname==='/api/miniapp/uch/crm/pipeline' && r.ok()),
          page.evaluate(()=>crmAct('tools')),
        ]);
      };
      for(const bad of ['truncated','missing','duplicate','mismatch','currency','invalidcount','badbot']){
        // Each invalid receipt must replace a confirmed nonempty view,
        // rather than satisfy the assertion with the preceding warning.
        await refresh('legacy');
        await summary.locator('.crm-hero-val').getByText(/500 USD/).waitFor();
        await refresh(bad);
        await summary.getByText('Сводка недоступна. Обновите.',{exact:true}).waitFor({timeout:1500});
        assert.equal(await summary.locator('.crm-hero').count(),0);
        assert.equal(await bar.getByRole('button',{name:/Лид 0/}).count(),0);
      }
      phase='unconfirmed';await page.evaluate(()=>crmAct('tools'));
      await summary.getByText('бот: не подтверждено',{exact:true}).waitFor();
      phase='legacy';await page.evaluate(()=>crmAct('tools'));
      await summary.locator('.crm-hero-val').getByText(/500 USD/).waitFor();
      // The legacy fixture already has a zero lead chip. Wait for the
      // new receipt and the actual empty summary, not that old chip.
      await refresh('empty');
      await page.waitForFunction(()=>document.getElementById('crmSummary')?.textContent==='');
      await bar.getByRole('button',{name:'Лид 0',exact:true}).waitFor();
      assert.equal(await summary.textContent(),'');
      console.log(width,'GREEN malformed pipeline receipts rejected; valid legacy and zero receipts retained');
    }
    assert.deepEqual(errors,[]);
    await page.close();
  }
}finally{
  if(oldForecast)oldForecast();
  if(browser)await browser.close();
  server.close();fs.rmSync(dir,{recursive:true,force:true});
}
