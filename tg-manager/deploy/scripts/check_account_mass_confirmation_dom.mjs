import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const widthOnly=Number(process.argv[2]);
const full=process.env.INFRAGRAM_TEST_FULL_HTML==='1';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'infragram-accounts-list-'));
const account=(id, first_name)=>({id,first_name,is_active:true,acc_status:'active',trust_score:85});
const list=(accounts,total=accounts.length,has_more=false)=>({accounts,stats:{total:100,by_stage:{}},page:{offset:0,limit:100,filtered_total:total,has_more}});
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const [width,color] of [[320,'dark'],[390,'light']]){
    if(widthOnly&&width!==widthOnly)continue;
    const page=await browser.newPage({viewport:{width,height:720},serviceWorkers:'block'});
    page.setDefaultTimeout(9000);
    const errors=[], reads=[], writes=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const request=route.request(), url=new URL(request.url()), p=url.pathname;
      if(url.hostname!=='acc-list.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p==='/api/miniapp/organism/pulse')return route.fulfill({json:{suggestions:[
        {id:'review-dead',severity:'opportunity',title:'Проверка статуса',why:'Синтетический сценарий',action:{kind:'purge_dead'}},
        {id:'retention',severity:'info',title:'Проверка удержания',why:'Контрольный сценарий',action:{kind:'retention'}},
      ]}});
      if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
      if(p==='/api/miniapp/accounts/mass'&&request.method()==='POST'){
        writes.push(request.postDataJSON());
        return route.fulfill({json:{ok:true,count:1}});
      }
      if(p==='/api/miniapp/accounts'){
        reads.push(url.search);
        return route.fulfill({json:{...list([account(1,'Первый аккаунт'),account(2,'Второй аккаунт')]),resource_menu:true}});
      }
      if(p.startsWith('/api/'))return route.fulfill({json:{ok:true,items:[],total:0}});
      const root=full?path.resolve('mini_app'):output;
      const file=path.resolve(root,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(root+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(colorScheme=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      window.confirmations=[];
      const wa={showConfirm:(message,respond)=>window.confirmations.push({message,respond}),initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme,
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },color);
    await page.goto('http://acc-list.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>loadOrganismPulse());
    const pulse=page.locator('#organismPulse');
    await pulse.locator('button').filter({hasText:/Проверить проблемные аккаунты/}).waitFor({state:'attached'});
    await pulse.locator('button').filter({hasText:/Удержание приглашённых/}).waitFor({state:'attached'});
    assert.equal(writes.length,0,'rendering guidance mutated accounts');
    await page.evaluate(()=>goTab('accounts'));
    const rows=page.locator('#accList');
    const openActions=page.getByRole('button',{name:'Действия с выбранными',exact:true});
    const checkAction=page.getByRole('button',{name:'Проверить аккаунты',exact:true});
    const begin=async id=>{
      await rows.getByText('Первый аккаунт',{exact:true}).waitFor();
      await page.evaluate(()=>{if(!ACC_SEL_MODE)toggleAccSelMode();});
      await page.locator('#accList [data-acc-id="'+id+'"]').click();
      await openActions.click();
      await checkAction.click();
      await page.waitForFunction(()=>window.confirmations.length===1);
    };
    const answer=ok=>page.evaluate(ok=>window.confirmations.shift().respond(ok),ok);
    const stable=()=>page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    await begin(1);
    // An application update or keyboard selection can change exact targets
    // while Telegram owns the confirmation UI. The result is synthetic only.
    await page.evaluate(()=>{accSelClear();toggleAccSel(2);});
    await answer(true);
    await stable();
    assert.equal(writes.length,0,'stale confirmation sent its previous selection');
    await page.evaluate(()=>accSelClear());
    await begin(1);
    await page.evaluate(()=>goTab('more'));
    await answer(true);
    await stable();
    assert.equal(writes.length,0,'confirmation survived leaving its screen');
    await page.evaluate(()=>goTab('accounts'));
    await rows.getByText('Первый аккаунт',{exact:true}).waitFor();
    await page.waitForFunction(()=>_accListState?.ready&&!_accListState?.pending);
    await page.evaluate(()=>{
      accSelClear();
      if(!ACC_SEL_MODE)toggleAccSelMode();
      ACC_FILTERED_TOTAL=FLEET_MASS_CAP+3;
    });
    await page.locator('#accSelWholeLink').click();
    await openActions.click();
    assert.equal(await page.getByText('Удалить аккаунты из Infragram',{exact:true}).count(),0);
    assert.equal(await page.locator('#purgeDeadBtn').count(),0);
    await page.evaluate(()=>runAccMass('delete'));
    assert.equal(await page.evaluate(()=>window.confirmations.length),0);
    assert.equal(writes.length,0,'whole-filter delete sent a mutation');
    await checkAction.click();
    await page.waitForFunction(()=>window.confirmations.length===1);
    await page.evaluate(()=>{ACC_FILTERED_TOTAL=FLEET_MASS_CAP+4;});
    await answer(true);
    await stable();
    assert.equal(await page.evaluate(()=>window.confirmations.length),0,'changed uncapped total reached the second confirmation');
    assert.equal(writes.length,0);
    await page.evaluate(()=>{accSelClear();toggleAccSel(1);tg.initData='new-stub-proof';});
    await openActions.click();
    await checkAction.click();
    assert.equal(await page.evaluate(()=>window.confirmations.length),0,'old list was accepted under a different proof');
    assert.equal(writes.length,0);
    await page.evaluate(()=>reloadAccounts());
    await rows.getByText('Первый аккаунт',{exact:true}).waitFor();
    await page.waitForFunction(()=>_accListState?.ready&&!_accListState?.pending);
    await page.evaluate(()=>accSelClear());
    await begin(2);
    await page.evaluate(()=>{void runAccMass('check');});
    assert.equal(await page.evaluate(()=>window.confirmations.length),1);
    const requested=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/miniapp/accounts/mass');
    await answer(true);await requested;
    await stable();
    assert.deepEqual(writes,[{op:'check',account_ids:[2]}]);
    assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled because the context is sandboxed')),[]);
    console.log(JSON.stringify({width,scenario:'confirmed-account-selection'}));
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
