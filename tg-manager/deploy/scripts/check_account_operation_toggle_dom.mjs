// Owner card rendered from the production lazy bundle. All writes intercepted.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const out = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-account-toggle-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', out]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, colorScheme] of [[320, 'dark'], [390, 'light']]) {
    const page = await browser.newPage({viewport:{width,height:820},serviceWorkers:'block'});
    page.setDefaultTimeout(3500);
    const errors = [], posts = [];
    let cardReads = 0, authReads = 0;
    page.on('pageerror', e=>errors.push(e.message));
    const defer = () => { let resolve; const wait = new Promise(done=>{resolve=done;}); return {wait,resolve}; };
    const entry = '/api/miniapp/account/32';
    let active = false, deny = false, pending = defer(), started = defer();
    await page.route('**/*', async r=>{
      const u = new URL(r.request().url()), p = u.pathname;
      if (u.hostname !== 'owner.test') return r.abort();
      if (p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
      if (p === '/api/miniapp/auth') { authReads++; return r.fulfill({json:{token:'stub',user_id:1}}); }
      if (p === "/api/miniapp/url_ticket") return r.fulfill({json:{ok:true}});
      if (p === entry) {
        cardReads++;
        return r.fulfill({json:{account:{id:32,first_name:'Тест A',is_active:active,acc_status:'active'}}});
      }
      if (p === '/api/miniapp/account/33') return r.fulfill({json:{account:{id:33,first_name:'Тест B',is_active:false,acc_status:'active'}}});
      if (p === '/api/miniapp/account/34') return r.fulfill({status:403,json:{error:'Доступ закрыт'}});
      if (r.request().method() === 'POST' && p.startsWith('/api/miniapp/account/')) {
        posts.push(p);
        assert.equal(p,entry+'/toggle');
        started.resolve();
        await pending.wait;
        if (deny) return r.fulfill({status:deny,json:{error:'Недоступно'}});
        active = !active;
        return r.fulfill({json:{ok:true,is_active:active}});
      }
      if (p.startsWith('/api/')) return r.fulfill({json:{ok:true,items:[],total:0,risk_score:8}});
      const name = p.replace(/^\/miniapp\//,'') || 'index.html';
      const file = path.resolve(out,name);
      if (!file.startsWith(out+path.sep) || !fs.existsSync(file)) return r.fulfill({status:404});
      return r.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(colorScheme=>{
      if (window.top !== window.self) return;
      const noop=()=>{};
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},
        colorScheme,themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,
        onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      window.__lzNoIdle=true;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },colorScheme);
    await page.goto('http://owner.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const card=page.locator('#acd-body'), profile=card.locator('.profile-hdr');
    await page.evaluate(()=>openAccount(32));
    const button=profile.getByRole('button',{name:'Включить для операций',exact:true});
    await button.waitFor();
    assert.ok(await button.isVisible());
    const box=await button.boundingBox();
    assert.ok(box && box.y>=0 && box.y+box.height<820 && box.height>=32);
    assert.equal(await card.locator('[data-account-operation-toggle]').count(),1);
    assert.deepEqual(posts,[]);
    await button.evaluate(el=>{el.click();el.click();});
    await started.wait;
    assert.ok(await button.isDisabled());
    pending.resolve();
    const stop=profile.getByRole('button',{name:'Выключить для операций',exact:true});
    await stop.waitFor();
    assert.deepEqual(posts,[entry+'/toggle']);

    pending=defer(); started=defer();
    await stop.click();
    await started.wait;
    await page.evaluate(()=>openAccount(33));
    await profile.getByText('Тест B',{exact:true}).waitFor();
    const finished=page.waitForResponse(r=>r.url().endsWith(entry+'/toggle'));
    pending.resolve();
    await finished;
    assert.ok(await profile.getByText('Тест B',{exact:true}).isVisible());
    await page.evaluate(()=>openAccount(34));
    await card.getByText('Доступ закрыт',{exact:true}).waitFor();
    assert.equal(await card.locator('[data-account-operation-toggle]').count(),0);
    assert.deepEqual(posts,[entry+'/toggle',entry+'/toggle']);
    // Failed mutation does not flip optimistically or get replayed. Its recovery is a GET.
    await page.evaluate(()=>openAccount(32));
    await button.waitFor();
    pending=defer(); started=defer(); deny=503;
    await button.click();
    await started.wait;
    const restored=page.waitForResponse(r=>r.request().method()==='GET' && new URL(r.url()).pathname===entry);
    pending.resolve();
    await restored;
    await button.waitFor();
    assert.deepEqual(posts,[entry+'/toggle',entry+'/toggle',entry+'/toggle']);

    // Visiting a child and returning to the same DOM cannot revive a write.
    // The server may have applied it, so the only next action is a fresh GET.
    await page.evaluate(()=>{
      const real=toggleAccount;
      window.toggleAccount=(...args)=>{window.toggleFixtureResult=real(...args);return window.toggleFixtureResult;};
    });
    pending=defer(); started=defer(); deny=false;
    await button.click();
    await started.wait;
    const beforeReturn=cardReads;
    await page.evaluate(()=>{push('s-accsessions');back();});
    pending.resolve();
    await page.evaluate(()=>window.toggleFixtureResult);
    const recheck=profile.getByRole('button',{name:'Обновить статус',exact:true});
    await recheck.waitFor();
    assert.equal(cardReads,beforeReturn);
    assert.equal(posts.length,4);
    await recheck.click();
    await stop.waitFor();
    assert.equal(cardReads,beforeReturn+1);
    assert.equal(posts.length,4);

    pending=defer(); started=defer(); deny=401;
    const authBefore=authReads;
    await stop.click();
    await started.wait;
    await page.evaluate(()=>{push('s-accsessions');back();});
    pending.resolve();
    await page.evaluate(()=>window.toggleFixtureResult);
    await recheck.waitFor();
    assert.equal(posts.length,5);
    assert.equal(authReads,authBefore,'the retired action must not initiate reauthorization or replay');
    assert.deepEqual(errors,[]);
    console.log('OK:',width,colorScheme);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(out,{recursive:true,force:true});
}
