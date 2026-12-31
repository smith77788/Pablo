// Account avatars on the production lazy bundle, using only local synthetic data.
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
    const errors = [], photoReads = [], cardReads = [];
    const jpeg = '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkLEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBD/wAARCAAEAAQDAREAAhEBAxEB/8QAFAABAAAAAAAAAAAAAAAAAAAABP/EABQQAQAAAAAAAAAAAAAAAAAAAAD/xAAVAQEBAAAAAAAAAAAAAAAAAAAECP/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/ACGpcf/Z';
    page.on('pageerror', e=>errors.push(e.message));
    let held, release, freshProof = false;
    const makeGate = () => new Promise(resolve=>{release=resolve;});
    let gate = makeGate();
    const a={id:32,first_name:'Тест A',is_active:false,acc_status:'active',avatar_eligible:true};
    const b={id:33,first_name:'Тест B',is_active:true,acc_status:'active',avatar_eligible:true};
    await page.route('**/*', async r=>{
      const u = new URL(r.request().url()), p = u.pathname;
      if (u.hostname !== 'owner.test') return r.abort();
      if (p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
      if (p === '/api/miniapp/auth') {
        freshProof = r.request().postDataJSON()?.initData === 'new-unverified-proof';
        return r.fulfill({json:{token:freshProof?'stub3':'stub',user_id:1}});
      }
      if (p === '/api/miniapp/accounts') return r.fulfill({json:{accounts:[a,b],page:{offset:0,limit:100,filtered_total:2,has_more:false}}});
      if (p === '/api/miniapp/account/32') {
        cardReads.push([p,r.request().headers().authorization]);
        return r.fulfill({json:{account:freshProof ? {...a,first_name:'Тест A после входа'} : a,avatar_eligible:true}});
      }
      if (p === '/api/miniapp/account/33') {
        cardReads.push([p,r.request().headers().authorization]);
        return r.fulfill({json:{account:b,avatar_eligible:true}});
      }
      if (p.endsWith('/avatar')) {
        assert.equal(r.request().method(),'GET');
        assert.ok(['Bearer stub','Bearer stub2','Bearer stub3'].includes(r.request().headers().authorization));
        photoReads.push(p);
        if (p.includes('/32/')) return r.fulfill({json:{avatar:jpeg}});
        if (held) { held(); await gate; }
        return r.fulfill({json:{avatar:'invalid-not-base64'}});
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
      window.avatarFixture = wa;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },colorScheme);
    await page.goto('http://owner.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const list=page.locator('#accList'), card=page.locator('#acd-body');
    await page.evaluate(()=>{push('s-accounts');return loadAccounts();});
    const row=list.locator('[data-acc-id="32"]');
    await row.scrollIntoViewIfNeeded();
    const img=row.locator('.ava img');
    await img.waitFor();
    assert.ok(await img.evaluate(el=>el.complete && el.naturalWidth===4));
    await page.evaluate(()=>openAccount(32));
    const profile=card.locator('.profile-ava');
    await profile.locator('img').waitFor();
    assert.ok(await profile.locator('img').evaluate(el=>el.naturalWidth===4));

    const requested=new Promise(resolve=>{held=resolve;});
    await page.evaluate(()=>openAccount(33));
    await requested;
    await page.getByText('Тест B',{exact:true}).last().waitFor();
    const delivered=page.waitForResponse(r=>r.url().endsWith('/33/avatar'));
    release();
    await delivered;
    assert.match(await profile.textContent(),/ТЕ/);
    assert.equal(await profile.locator('img').count(),0);
    assert.ok(photoReads.some(p=>p.endsWith('/32/avatar')) && photoReads.some(p=>p.endsWith('/33/avatar')));
    await page.evaluate(()=>openAccount(32));
    await profile.locator('img').waitFor();
    await page.evaluate(()=>{
      // Simulate the outcome of a normal same-proof bearer exchange.
      _editorAuth().token = 'stub2'; TK = 'stub2';
      window.dispatchEvent(new Event('focus'));
    });
    assert.equal(await profile.locator('img').count(),1);
    const before = photoReads.length, beforeCard = cardReads.length;
    await page.evaluate(()=>{
      window.avatarFixture.initData='new-unverified-proof';
      window.dispatchEvent(new Event('focus'));
    });
    assert.equal(await profile.count(),0);
    assert.equal(await card.getByText('Тест A',{exact:true}).count(),0);
    await card.getByText('Сеанс изменился',{exact:false}).waitFor();
    await page.evaluate(()=>openAccount(32));
    assert.equal(await profile.count(),0);
    assert.equal(cardReads.length,beforeCard);
    assert.equal(photoReads.length,before);

    await page.evaluate(async()=>{await _reAuth();await openAccount(32);});
    await card.getByText('Тест A после входа',{exact:true}).waitFor();
    await profile.locator('img').waitFor();
    assert.ok(await profile.locator('img').evaluate(el=>el.naturalWidth===4));
    assert.deepEqual(cardReads.slice(beforeCard),[['/api/miniapp/account/32','Bearer stub3']]);
    assert.deepEqual(photoReads.slice(before),['/api/miniapp/account/32/avatar']);

    assert.deepEqual(errors,[]);
    console.log('OK:',width,colorScheme);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(out,{recursive:true,force:true});
}
