// Owner card and status badge using production-lazy assets and synthetic data only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const temp=fs.mkdtempSync(path.join(os.tmpdir(),'account-cooldown-'));
let browser;
try {
  const code=`from services.miniapp_lazy import build_dir
from services.account_clearance import conditions_of, describe
import json, sys
build_dir("mini_app",sys.argv[1])
print(json.dumps([describe(conditions_of("active", cooldown=True)),
                  describe(conditions_of("frozen")), describe(conditions_of("active"))]))`;
  const verdicts=JSON.parse(execFileSync(process.env.PYTHON||'python3',['-c',code,temp],{encoding:'utf8'}));
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block'});
    const reads=[],writes=[];
    try {
      const accounts=[{id:32,first_name:'Проверочная пауза',is_active:true,acc_status:'active',
        cooldown_until:new Date(Date.now()+3600000).toISOString()},
      {id:33,first_name:'Проверочная заморозка',is_active:true,acc_status:'frozen'},
      {id:34,first_name:'Проверочная активность',is_active:true,acc_status:'active',
        cooldown_until:new Date(Date.now()-3600000).toISOString()}];
      await p.route('**/*',async r=>{
        const u=new URL(r.request().url()),q=u.pathname;
        if(u.hostname!=='owner.test'||r.request().frame().parentFrame())return r.abort();
        if(q.endsWith('/telegram-web-app.js'))return r.fulfill({body:'',contentType:'application/javascript'});
        if(q==='/api/miniapp/auth')return r.fulfill({json:{token:'fixture',user_id:1}});
        if(r.request().method()!=='GET'){
          // Known startup-only handshakes; fixture never forwards them.
          if(['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(q))
            return r.fulfill({json:{ok:false}});
          writes.push(q);return r.abort();
        }
        if(q==='/api/miniapp/accounts')return r.fulfill({json:{accounts,page:{offset:0,limit:100,filtered_total:3,has_more:false}}});
        const id=q.match(/^\/api\/miniapp\/account\/(32|33|34)$/)?.[1];
        if(id){
          reads.push([id,r.request().headers().authorization]);
          return r.fulfill({json:{account:accounts[+id-32],clearance:verdicts[+id-32],avatar_eligible:false}});
        }
        if(q.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],rows:[]}});
        const f=path.resolve(temp,q.replace(/^\/miniapp\//,'')||'index.html');
        return f.startsWith(temp+path.sep)&&fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404});
      });
      await p.addInitScript(()=>{
        Object.defineProperty(Navigator.prototype,'serviceWorker',{configurable:true,value:undefined});
        if(window.top!==window.self)return;
        const noop=()=>{};
        const wa={initData:'fixture-proof',initDataUnsafe:{user:{id:1}},ready:noop,expand:noop,
          colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',onEvent:noop,offEvent:noop,
          setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop},
          BackButton:{show:noop,hide:noop,onClick:noop}};
        window.__lzNoIdle=true;
        Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      });
      await p.goto('https://owner.test/miniapp/');
      await p.evaluate(()=>{push('s-accounts');return loadAccounts();});
      const card=p.locator('#acd-body'), restrictions=card.locator('.acc-clearance');
      await p.evaluate(()=>openAccount(32));
      const pause=await restrictions.textContent({timeout:5000});
      assert.match(pause,/источник не подтверждён/);
      assert.doesNotMatch(pause,/Telegram назначил|✅ Можно:/);
      assert.match(pause,/⛔ Нельзя:/);
      const compact=await p.evaluate(()=>accRu('cooldown'));
      assert.match(compact,/На паузе/);
      assert.doesNotMatch(compact,/лимит|Telegram/);
      await p.evaluate(()=>openAccount(33));
      const freeze=await restrictions.textContent({timeout:5000});
      assert.match(freeze,/заморожен Telegram/);
      assert.match(freeze,/✅ Можно:/);
      await p.evaluate(()=>openAccount(34));
      assert.equal(await restrictions.count(),0);
      assert.deepEqual(reads,[['32','Bearer fixture'],['33','Bearer fixture'],['34','Bearer fixture']]);
      assert.deepEqual(writes,[]);
      console.log(`OK ${width} pause/frozen/expired`);
    } finally {await p.close();}
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(temp,{recursive:true,force:true});
}
