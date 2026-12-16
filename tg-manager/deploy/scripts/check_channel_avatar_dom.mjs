// Channel catalogue avatars with a synthetic provider in the production lazy bundle.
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
    const errors = [], photoReads = [];
    const jpeg = '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkLEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBD/wAARCAAEAAQDAREAAhEBAxEB/8QAFAABAAAAAAAAAAAAAAAAAAAABP/EABQQAQAAAAAAAAAAAAAAAAAAAAD/xAAVAQEBAAAAAAAAAAAAAAAAAAAECP/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/ACGpcf/Z';
    page.on('pageerror', e=>errors.push(e.message));
    let replace = false, began, release;
    const started = new Promise(resolve=>{began=resolve;});
    const gate = new Promise(resolve=>{release=resolve;});
    const row = (id,title,role,type) => ({channel_id:id,channel_id_text:String(id),title,role,type});
    const managed = row(-1000000000042,'Тест Канал','owner','channel');
    const waiting = row(-52,'Тест Чат','admin','group');
    const member = row(-61,'Только участник','member','group');
    await page.route('**/*', async r=>{
      const u = new URL(r.request().url()), p = u.pathname;
      if (u.hostname !== 'owner.test') return r.abort();
      if (p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
      if (p === '/api/miniapp/auth') return r.fulfill({json:{token:'stub',user_id:1}});
      if (p === '/api/miniapp/channels') return r.fulfill({json:{resource_menu:false,
        channels:replace?[member]:[managed,waiting,member],total:replace?1:3}});
      if (p.endsWith('/avatar')) {
        assert.equal(r.request().method(),'GET');
        assert.equal(r.request().headers().authorization,'Bearer stub');
        photoReads.push(p);
        if (p.includes('/-1000000000042/')) return r.fulfill({json:{avatar:jpeg}});
        if (p.includes('/-52/')) { began(); await gate; return r.fulfill({json:{avatar:jpeg}}); }
        return r.fulfill({status:404});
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
      window.avatarFixture=wa;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },colorScheme);
    await page.goto('http://owner.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const list=page.locator('#chList');
    await page.evaluate(()=>openChannels());
    const channel=list.locator('.li').filter({hasText:'Тест Канал'});
    await channel.scrollIntoViewIfNeeded();
    const img=channel.locator('.ava img');
    await img.waitFor();
    assert.ok(await img.evaluate(el=>el.complete && el.naturalWidth===4));
    await list.getByText('Тест Чат',{exact:true}).scrollIntoViewIfNeeded();
    await started;
    await page.evaluate(()=>{
      window.avatarFixture.initData='new-unverified-proof';
      window.dispatchEvent(new Event('focus'));
    });
    assert.equal(await channel.locator('img').count(),0);
    assert.match(await channel.locator('.ava').textContent(),/📡/);
    replace=true;
    await page.evaluate(()=>reloadChannels());
    const memberRow=list.locator('.li').filter({hasText:'Только участник'});
    await memberRow.waitFor();
    const finished=page.waitForResponse(r=>r.url().endsWith('/-52/avatar'));
    release();
    await finished;
    assert.match(await memberRow.locator('.ava').textContent(),/💬/);
    assert.equal(await memberRow.locator('img').count(),0);
    assert.deepEqual(photoReads,['/api/miniapp/channel/-1000000000042/avatar','/api/miniapp/channel/-52/avatar']);
    assert.deepEqual(errors,[]);
    console.log('OK:',width,colorScheme);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(out,{recursive:true,force:true});
}
