// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-vault-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block',isMobile:true,hasTouch:true});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));



    const calls=[], writes=[], entered=new Set(), releases=new Map();
    let pendingOwner=0, failedOwner=0, analyticsDenied=0;
    let authCalls=0, expiredOnce=0;
    const wait = owner => new Promise(resolve=>{entered.add(owner);releases.set(owner,resolve)});
    await page.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url()), p=url.pathname;
      if(url.hostname!=='vault.test') return route.abort();
      if(p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if(p==='/api/miniapp/auth'){authCalls++;return route.fulfill({json:{token:'stub-a-'+authCalls,user_id:1}});}
      if(p.startsWith('/api/miniapp/vault/')){
        const owner=Number(url.searchParams.get('owner_id')||1);
        if(req.method()!=='GET'){writes.push(p);return route.abort();}
        if(p.endsWith('/status')) return route.fulfill(owner===failedOwner?{status:403,json:{error:'Тестовый отказ'}}:{json:{connected:true,owner_id:owner,viewer_id:1,read_only:owner!==1,can_reply:owner===1,is_admin:true,diagnostics:{health:'healthy'}}});
        if(p.endsWith('/owners')) return route.fulfill({json:{viewer_id:1,owners:[1,2,3].map(owner_id=>({owner_id,first_name:'Test '+owner_id}))}});
        if(p.endsWith('/dialogs')) return route.fulfill({json:{chats:[],counts:{all:0}}});
        if(p.endsWith('/analytics')){
          calls.push(owner);
          if(owner===expiredOnce){expiredOnce=0;return route.fulfill({status:401,json:{error:'Test expired'}});}
          if(owner===analyticsDenied) return route.fulfill({status:401,json:{error:'Test expired'}});
          if(owner===pendingOwner) await wait(owner);
          return route.fulfill({json:{total:2,dialogs:1,top_peers:[{chat_id:100+owner,name:'SYNTHETIC OWNER '+owner,count:2}]}});
        }
        return route.fulfill({json:{}});
      }
      if(p.startsWith('/api/')) return route.fulfill({json:{ok:true,items:[],total:0}});
      const asset=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!asset.startsWith(output+path.sep)||!fs.existsSync(asset)) return route.fulfill({status:404});
      return route.fulfill({path:asset,contentType:({'.html':'text/html','.js':'application/javascript','.css':'text/css'})[path.extname(asset)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);


    await page.goto('http://vault.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});

    const box=page.locator('#vaultAnalytics');
    await page.locator('#s-home.show').waitFor();
    await page.evaluate(()=>openVault());
    await box.getByText('SYNTHETIC OWNER 1',{exact:true}).waitFor();
    const selector=page.locator('#vaultOwnerSelect');
    await selector.waitFor({state:'visible'});
    pendingOwner=2;
    await selector.selectOption('2');
    for(let i=0;i<80&&!entered.has(2);i++)await new Promise(r=>setTimeout(r,50));
    assert.ok(entered.has(2),'owner 2 analytics did not start');
    const oldDuringLoad=(await box.textContent()).includes('SYNTHETIC OWNER 1');
    await selector.selectOption('3');
    await box.getByText('SYNTHETIC OWNER 3',{exact:true}).waitFor();
    const late=page.waitForResponse(r=>r.url().includes('/vault/analytics')&&r.url().includes('owner_id=2'));
    releases.get(2)();await late;
    await page.waitForTimeout(150);
    const staleAfterSwitch=(await box.textContent()).includes('SYNTHETIC OWNER 2');
    pendingOwner=0;failedOwner=2;
    const before=calls.length;
    await selector.selectOption('2');
    await page.locator('#vaultList .err-msg').waitFor();
    await page.waitForTimeout(150);
    const deniedFetch=calls.length!==before;
    const residual=(await box.textContent()).includes('SYNTHETIC OWNER');
    if(process.env.VAULT_BASELINE){
      assert.deepEqual([oldDuringLoad,staleAfterSwitch,deniedFetch,residual],[true,true,true,true]);
      console.log(width,theme,'RED stale during switch, late cross-owner, denied read, residual');
    }else{
      assert.deepEqual([oldDuringLoad,staleAfterSwitch,deniedFetch,residual],[false,false,false,false]);
      failedOwner=0;
      await selector.selectOption('1');
      await box.getByText('SYNTHETIC OWNER 1',{exact:true}).waitFor();
      // Same-proof renewal preserves valid reads, but a persistent refusal
      // never becomes an empty report or permits stale rows.
      expiredOnce=3;
      const authBefore=authCalls, denialCalls=calls.length;
      await selector.selectOption('3');
      await box.getByText('SYNTHETIC OWNER 3',{exact:true}).waitFor();
      assert.equal(authCalls,authBefore+1);
      assert.equal(calls.length,denialCalls+2);
      analyticsDenied=3;
      await page.evaluate(()=>loadVaultAnalytics());
      await box.locator('.err-msg').waitFor();
      assert.equal((await box.textContent()).includes('SYNTHETIC OWNER'),false);
      analyticsDenied=0;
      await page.evaluate(()=>loadVaultAnalytics());
      await box.getByText('SYNTHETIC OWNER 3',{exact:true}).waitFor();
      // Going back with a changed proof retires already-painted rows before display.
      await page.evaluate(()=>{push('s-vaultchat');tg.initData='stub-other';back()});
      assert.equal(await box.textContent(),'');
      // A new owner-scope transition also retires the existing analytics view.
      await page.evaluate(()=>{tg.initData='stub';_editorAuth()});
      await selector.selectOption('1');
      await box.getByText('SYNTHETIC OWNER 1',{exact:true}).waitFor();
      await page.evaluate(()=>{tg.initData='stub-other';_editorAuth()});
      assert.equal(await box.textContent(),'');
      // No navigation or API call is needed to retire painted data on an
      // active-window credential transition (e.g. storage update).
      for(const event of ['storage','focus','pageshow']){
        await page.evaluate(()=>{tg.initData='stub';_editorAuth()});
        await page.evaluate(()=>openVault(true));
        await box.getByText('SYNTHETIC OWNER 1',{exact:true}).waitFor();
        await page.evaluate(event=>{tg.initData='stub-other';window.dispatchEvent(new Event(event));},event);
        assert.equal(await box.textContent(),'');
      }
      console.log(width,theme,'GREEN scope, denied, recovery, same-proof renewal, proof retirement');
    }
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
