// Real lazy Mini App, synthetic CRM writes; no Telegram or model calls.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'crm-apply-evidence-'));
const contact={id:'12345678-1234-4234-8234-123456789abc',first_name:'Синтетическая карточка',username:'fixture_owner'};
const crm='/api/miniapp/uch/contacts/'+contact.id;
const suggestion={stage:'lost',stage_label:'Проиграно',reason:'Не подошло',deal_value:25,currency:'USD',remind_days:3};
let caseName, writes, unblock, barrier, postEnded, refreshRecovered, reads;
function currentAdvice(){
  if(caseName==='native-lost') return {stage:'lost',stage_label:'Проиграно',reason:'Не подошло',remind_days:3};
  if(['proposal','fraction-excess','scale-overflow'].includes(caseName)){
    const value=caseName==='proposal'?25.5:caseName==='fraction-excess'?25.001:1000000000000;
    return {stage:'proposal',stage_label:'Предложение',deal_value:value,currency:'USD'};
  }
  return suggestion;
}
const server=http.createServer(async (req,res)=>{
  const u=new URL(req.url,'http://local');
  if(u.pathname.startsWith('/api/')) {
    let body={ok:true,items:[],rows:[],stats:{}}, status=200;
    if(u.pathname==='/api/miniapp/auth') body={token:'stub-a'};
    if(u.pathname==='/api/miniapp/crm/contacts') body={contacts:[contact],total:1};
    if(u.pathname===crm&&req.method==='GET') body={contact};
    if(u.pathname===crm+'/crm'&&req.method==='GET') {
      reads++;
      if(writes.length&&caseName.includes('refresh-failed')&&!refreshRecovered) {
        status=409; body={error:'Проверочный отказ обновления'};
      } else {
        const saved=writes.length>0&&(['healthy','dupe','numeric-string','native-lost','proposal'].includes(caseName)||refreshRecovered);
        const advice=currentAdvice();
        body={crm:{stage:saved?advice.stage:'lost',deal_value:saved&&advice.deal_value?advice.deal_value:1,currency:'USD'},activity:[],
          from_chat:{suggestion:saved?null:advice,facts:[{who:'client',at:'2026-12-01T12:00:00Z',label:'Проверочный факт',quote:'Текст для теста'}]}};
      }
    }
    if(req.method==='POST'&&u.pathname.startsWith(crm+'/crm')) {
      let raw=''; for await(const chunk of req) raw+=chunk;
      const route=u.pathname.slice(crm.length); writes.push([route,JSON.parse(raw),req.headers.authorization]);
      if(route==='/crm') {
        if(caseName==='proof'||caseName==='back'||caseName==='dupe') {postEnded(); await barrier;}
        if(caseName==='rejected') {status=409;body={error:'Проверочный отказ сохранения'};}
        else if(caseName==='missing') body={};
        else body={ok:caseName!=='denied',crm:{
          contact_id:caseName==='contact'?'00000000-0000-4000-8000-000000000000':contact.id,
          stage:caseName==='mismatch'?'won':currentAdvice().stage,
          deal_value:caseName==='amount'?26:caseName==='array-amount'?[25]:caseName==='spaced-amount'?' 25 ':caseName==='numeric-string'?'25.00':currentAdvice().deal_value ?? 1,
          currency:caseName==='currency'?'EUR':'USD'}};
      }
      if(['note-failed','partial-refresh-failed'].includes(caseName)&&route==='/crm/activity') {status=409;body={error:'Проверочный отказ заметки'};}
      if(caseName==='reminder-failed'&&route==='/crm/reminder') body={ok:false};
    }
    res.writeHead(status,{'Content-Type':'application/json'}); return res.end(JSON.stringify(body));
  }
  const file=path.resolve(dir,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
  if(!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()) {res.writeHead(404);return res.end();}
  res.writeHead(200,{'Content-Type':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html'});
  res.end(fs.readFileSync(file));
});
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(*sys.argv[1:])',
    path.join(root,'mini_app'),dir],{cwd:root});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of (process.env.WIDTHS||'320,390,1280').split(',').map(Number)) {
    for(caseName of (process.env.CASES||'rejected,missing,mismatch,contact,amount,array-amount,spaced-amount,currency,denied,numeric-string,note-failed,reminder-failed,proof,back,dupe,healthy,refresh-failed,refresh-failed-proof,partial-refresh-failed,native-lost,proposal,fraction-excess,scale-overflow').split(',')) {
      writes=[];reads=0;refreshRecovered=false;barrier=new Promise(r=>{unblock=r;});const sent=new Promise(r=>{postEnded=r;});
      const page=await browser.newPage({viewport:{width,height:850},isMobile:width<600});
      page.setDefaultTimeout(6000);
      try {
        const errors=[];page.on('pageerror',e=>errors.push(e.message));
        await page.route('**/*',r=>{
          const u=new URL(r.request().url());
          if(u.hostname!=='127.0.0.1') return r.abort();
          if(u.pathname.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
          return r.continue();
        });
        await page.addInitScript(()=>{
          if(window!==window.top)return;
          window.__lzNoIdle=true;
          const noop=()=>{};
          const wa={initData:'stub-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},
            colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',isVersionAtLeast:()=>true,
            ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
            setBottomBarColor:noop,openTelegramLink:()=>{throw Error('unexpected Telegram link');},
            HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
          Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
        });
        await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
        await page.evaluate(()=>openCRM());
        await page.getByRole('button',{name:/Синтетическая карточка/}).click();
        const go=page.locator('#crmClientDeal').getByRole('button',{name:/Применить/});
        await go.waitFor();
        await page.evaluate(()=>{
          const entry=window.crmAct, realToast=window.toast;
          window.notices=[];
          window.toast=(...args)=>{notices.push(args[0]);return realToast(...args);};
          window.crmAct=(op,...args)=>{
            const p=entry(op,...args);
            if(op==='applyChat') window.applyDone=Promise.resolve(p);
            return p;
          };
        });
        await go.click();
        if(caseName==='proof'||caseName==='back'||caseName==='dupe') {
          await sent;
          if(caseName==='proof')
            await page.evaluate(()=>{Telegram.WebApp.initData='stub-b';TK='stub-b';_deviceProof=_editorProof();_editorAuth();});
          if(caseName==='back') await page.evaluate(()=>back());
          if(caseName==='dupe') {
            await go.evaluate(btn=>{window.primary=window.applyDone;crmAct('applyChat',btn);window.applyDone=window.primary;});
          }
          unblock();
        }
        await page.evaluate(()=>applyDone);
        if(['fraction-excess','scale-overflow'].includes(caseName)){
          assert.deepEqual(writes,[]);
          assert.ok((await page.evaluate(()=>window.notices)).some(x=>x.includes('сумму вручную')));
          assert.deepEqual(errors,[]);
          console.log('OK',width,caseName);
          continue;
        }
        const healthy=['healthy','dupe','numeric-string','refresh-failed','refresh-failed-proof','native-lost'].includes(caseName);
        const expected=['/crm'];
        if(healthy||caseName==='note-failed'||caseName==='reminder-failed'||caseName==='partial-refresh-failed')expected.push('/crm/activity');
        if(healthy||caseName==='reminder-failed')expected.push('/crm/reminder');
        assert.deepEqual(writes.map(([route])=>route),expected,caseName+' '+width+' writes before acknowledgement');
        assert.ok(writes.every(([, , proof])=>proof==='Bearer stub-a'));
        const advice=currentAdvice(), write={stage:advice.stage};
        if(advice.deal_value) Object.assign(write,{deal_value:advice.deal_value,currency:advice.currency});
        assert.deepEqual(writes[0][1],write);
        const notices=await page.evaluate(()=>window.notices);
        assert.equal(notices.some(x=>x==='Этап: '+advice.stage_label),healthy||caseName==='proposal',caseName+' '+width+' success');
        if(['note-failed','reminder-failed','partial-refresh-failed'].includes(caseName))
          assert.ok(notices.some(x=>x.includes('Этап сохранён')));
        if(caseName.includes('refresh-failed')) {
          assert.equal(await go.count(),0,'обновление сделки не подтверждено, старый совет всё ещё доступен');
          assert.ok(await page.getByText('Проверочный факт',{exact:true}).isVisible());
          assert.ok(await page.locator('#crmClientDeal').getByRole('button',{name:/Повторить$/}).isVisible(),'failed refresh hides its retry');
          assert.ok(await page.locator('#crmClientDeal').getByText('Проверочный отказ обновления',{exact:false}).isVisible(),'failed refresh hides its error');
          assert.equal(await page.locator('#crmCardValue').count(),0,'failed refresh still shows the stale amount');
          refreshRecovered=true;
          if(caseName==='refresh-failed-proof'){
            const before=reads;
            await page.evaluate(()=>{
              Telegram.WebApp.initData='stub-b';TK='stub-b';_deviceProof=_editorProof();_editorAuth();
              const original=window.crmAct;
              window.crmAct=(op,...args)=>{const p=original(op,...args);window.retryDone=Promise.resolve(p);return p;};
            });
            await page.locator('#crmClientDeal').getByRole('button',{name:/Повторить$/}).click();
            await page.evaluate(()=>retryDone);
            assert.equal(reads,before,'expired card retry must not issue a read under the new proof');
            assert.deepEqual(writes.map(([route])=>route),expected);
            assert.deepEqual(errors,[]);
            console.log('OK',width,caseName);
            continue;
          }
          await page.locator('#crmClientDeal').getByRole('button',{name:/Повторить$/}).click();
          await page.locator('#crmCardValue').waitFor();
          assert.equal(await page.locator('#crmCardValue').inputValue(),'25');
          assert.equal(await go.count(),0);
          assert.deepEqual(writes.map(([route])=>route),expected,'refresh must only read');
        }
        if(['healthy','dupe','numeric-string','native-lost','proposal'].includes(caseName)){
          assert.equal(await go.count(),0,'a fresh confirmed read must not offer the old recommendation');
          assert.equal(await page.locator('#crmCardValue').inputValue(),String(advice.deal_value||1));
        }
        assert.deepEqual(errors,[]);
        console.log('OK',width,caseName);
      } finally {unblock();await page.close();}
    }
  }
} finally {await browser?.close();await new Promise(r=>server.close(r));fs.rmSync(dir,{recursive:true,force:true});}
