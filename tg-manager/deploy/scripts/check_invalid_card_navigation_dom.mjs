// Offline mobile checks of recovery from unverifiable resource links and ordinary read failures.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const name='Fixture resource 45';
const fixtures={
  channel:{open:'openChannel',body:'chd-body',card:'s-chdetail',menu:'chd-resource-menu',
    invalid:[9007199254740992,'-9223372036854775809','45/users'],result:{channel:{channel_id:45,channel_id_text:'45',title:name,type:'channel',role:'owner'}}},
  account:{open:'openAccount',body:'acd-body',card:'s-accdetail',menu:'acd-resource-menu',
    invalid:[2147483648,'00045','45/users'],result:{account:{id:45,first_name:name,is_active:true,acc_status:'ok'}}},
  bot:{open:'openBot',body:'bd-body',card:'s-botdetail',menu:'bd-resource-menu',
    invalid:[9007199254740992,'9223372036854775808','45/users'],result:{bot:{bot_id:45,bot_id_text:'45',first_name:name,is_active:true},
      total_subscribers:1,active_subscribers:1,recent_users:[]}},
};
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'invalid-card-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.INVALID_CARD_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});

async function pageFor(t,width,kind,{failOnce=false}={}) {
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block',
    colorScheme:width===320?'dark':'light'});
  t.after(()=>p.close());
  p.setDefaultTimeout(2600);
  const requests=[], cardRequests=[];
  const endpoint='/api/miniapp/'+kind+'/45';
  await p.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),url=u.pathname,method=req.method();
    if(url.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid')return route.abort();
    if(url==='/api/miniapp/auth')return route.fulfill({json:{token:'synthetic-owner'}});
    if(url.startsWith('/api/')) {
      requests.push({url,method});
      if(url===endpoint) {
        cardRequests.push(req.headers().authorization);
        if(failOnce && cardRequests.length===1)return route.fulfill({status:500,json:{error:'Temporary fixture failure'}});
        return route.fulfill({json:fixtures[kind].result});
      }
      return route.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]}});
    }
    const f=path.resolve(temp,url.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return route.fulfill({status:404});
    return route.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,
      setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,endpoint,requests,cardRequests};
}

const unexpected = (requests,{allowDetails=false}={})=>requests.filter(({url,method})=>{
  if(!allowDetails && /^\/api\/miniapp\/(?:channel|account|bot)\//.test(url))return true;
  return method!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(url);
});
for(const width of [320,390]){
  for(const [kind,f] of Object.entries(fixtures)){
    test(width+' '+kind+' rejects unverifiable ID and returns to the previous screen without a detail request',{timeout:14000},async t=>{
      const {p,requests,cardRequests}=await pageFor(t,width,kind);
      for(const id of f.invalid){
        // Return to exactly the preceding screen; never replay an invalid detail request.
        await p.evaluate(async ({fn,id})=>{goTab('home');await window[fn](id);},{fn:f.open,id});
        const body=p.locator('#'+f.body);
        assert.equal(await p.locator('#'+f.card+'.show').count(),1);
        assert.equal(await body.getByRole('button',{name:/Повторить/}).count(),0,'Unverifiable ID cannot be retried');
        assert.equal(await p.locator('#'+f.menu+':visible').count(),0,'No resource actions before identity can be verified');
        assert.deepEqual(cardRequests,[]);
        assert.deepEqual(unexpected(requests),[]);
        const back=body.getByRole('button',{name:'← Назад',exact:true});
        assert.equal(await back.count(),1,'Expected a way out without replaying the ID');
        assert.ok(await back.evaluate(button=>button.hasAttribute('data-resource-back')));
        await back.click();
        await p.locator('#s-home.show').waitFor({state:'visible'});
        assert.deepEqual(await p.locator('.screen.show').evaluateAll(xs=>xs.map(x=>x.id)),['s-home']);
        assert.deepEqual(cardRequests,[]);
        assert.deepEqual(unexpected(requests),[]);
      }
    });
    test(width+' '+kind+' retries the same verified ID after temporary read failure',{timeout:14000},async t=>{
      const {p,endpoint,requests,cardRequests}=await pageFor(t,width,kind,{failOnce:true});
      await p.evaluate(fn=>window[fn]('45'),f.open);
      const body=p.locator('#'+f.body);
      assert.equal(await body.locator('[data-resource-back]').count(),0);
      await body.getByRole('button',{name:/Повторить/}).click();
      await body.getByText(name,{exact:true}).first().waitFor({state:'visible'});
      assert.equal(await body.getByRole('button',{name:/Повторить/}).count(),0);
      assert.deepEqual(cardRequests,['Bearer synthetic-owner','Bearer synthetic-owner']);
      assert.deepEqual(requests.filter(x=>x.url===endpoint),[{url:endpoint,method:'GET'},{url:endpoint,method:'GET'}]);
      assert.deepEqual(unexpected(requests,{allowDetails:true}),[]);
    });
  }
}
