import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const baseline = process.argv.includes('--baseline');
const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-cs-panel-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, color] of [[320,'dark'], [390,'light']]) {
    const page = await browser.newPage({viewport:{width,height:640},serviceWorkers:'block'});
    page.setDefaultTimeout(8000);
    const errors = [], posts = [];
    page.on('pageerror', error => errors.push(error.message));
    let staleBegin, staleRelease, postBegin, postRelease;
    const staleStarted = new Promise(resolve=>{ staleBegin=resolve; });
    const staleGate = new Promise(resolve=>{ staleRelease=resolve; });
    const postStarted = new Promise(resolve=>{ postBegin=resolve; });
    const postGate = new Promise(resolve=>{ postRelease=resolve; });
    let reopenBegin, reopenRelease, channelReads = 0, authToken = "stub";
    let revokedBegin, revokedRelease;
    const revokedStarted = new Promise(resolve=>{ revokedBegin=resolve; });
    const revokedGate = new Promise(resolve=>{ revokedRelease=resolve; });
    const renewalReads = [];
    const reopenStarted = new Promise(resolve=>{ reopenBegin=resolve; });
    const reopenGate = new Promise(resolve=>{ reopenRelease=resolve; });
    const labels = Object.fromEntries(Array.from({length:12},(_,i)=>['fixture_right_'+i,'Разрешение '+i]));
    const getData = id => ({
      settings: {title:id === '21' ? 'Старый канал' : 'Новая группа', is_group:id === '22',
        username:id === '21' ? 'first_channel' : 'fresh_group',
        noforwards:false, join_request:false, reactions:'some', ttl:172800,
        linked_chat_id:0, members:104, admins:1, banned:0, requests_pending:0,
        permissions:Object.fromEntries(Object.keys(labels).map(k=>[k,true]))},
      perm_labels:labels,groups:[],
    });
    const data = {'21':getData('21'),'22':getData('22'),'24':getData('21'),'25':getData('21')};
    await page.route('**/*', async route => {
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if (url.hostname !== 'channelsettings.test') return route.abort();
      if (p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (p === '/api/miniapp/auth') return route.fulfill({json:{token:authToken,user_id:1}});
      const m=p.match(/^\/api\/miniapp\/channel\/(21|22|23|24|25)\/settings$/);
      if (m) {
        const id=m[1];
        if (req.method()==='POST') {
          const body=req.postDataJSON();
          posts.push([id,body]);
          if (baseline) return route.fulfill({json:{settings:data[id].settings}});
          if (body.key === 'noforwards') {
            postBegin();
            await postGate;
          }
          if (body.key === 'join_request') {
            reopenBegin();
            await reopenGate;
          }
          if (body.key==='slowmode') return route.fulfill({status:400,json:{error:'Недостаточно прав'}});
          data[id].settings = {...data[id].settings,[body.key]:body.value};
          return route.fulfill({json:{settings:data[id].settings}});
        }
        if (id==='24') {
          const auth=req.headers().authorization;
          renewalReads.push(auth);
          if (auth==='Bearer renewed-during-write') return route.fulfill({status:401,json:{error:'expired'}});
        }
        if (id==='25') { revokedBegin(); await revokedGate; }
        if (id==='21') channelReads++;
        if (id==='21' && staleBegin) {
          staleBegin();
          staleBegin=null;
          await staleGate;
        }
        if (id==='23') return route.fulfill({status:404,json:{error:'Нет ресурса'}});
        return route.fulfill({json:data[id]});
      }
      if (p.startsWith('/api/')) return route.fulfill({json:{ok:true,items:[],total:0}});
      const asset=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if (!asset.startsWith(output+path.sep)||!fs.existsSync(asset)) return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:asset,contentType:types[path.extname(asset)]});
    });
    await page.addInitScript(colorScheme=>{
      if (window.top!==window.self) return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme,
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        showConfirm:(msg,callback)=>{ window.fixtureCsConfirm=callback; },
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },color);
    await page.goto('http://channelsettings.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(()=>window.__appBooted===true);
    const modal=page.locator('#csMbg');
    await page.evaluate(()=>{ window.oldCs=openChSettings(21); });
    await staleStarted;
    await page.evaluate(()=>openChSettings(22));
    await modal.getByText('Новая группа',{exact:true}).waitFor();
    const controls = await modal.locator('input:visible, select:visible').count();
    staleRelease();
    await page.evaluate(()=>window.oldCs);
    const staleTitle = await modal.getByText('Старый канал',{exact:true}).isVisible();
    console.log(JSON.stringify({width,color,controls,staleTitle}));
    if (!baseline) {
      assert.equal(staleTitle,false);
      assert.ok(controls<=5);
      const unknownTtl = modal.getByRole('combobox',{name:'Автоудаление сообщений'});
      assert.equal(await unknownTtl.locator('option:checked').textContent(),'Текущее: 172800 сек.');
      assert.equal(await unknownTtl.locator('option:checked').evaluate(option => option.disabled),true);
      assert.equal(await modal.getByRole('button',{name:'t.me/fresh_group ↗'}).isVisible(),true);
      const save = modal.getByRole('button',{name:'Сохранить адрес'});
      await modal.getByRole('textbox',{name:'Публичный адрес'}).fill('https://example.com/invalid');
      await save.click();
      await modal.getByText('Адрес начинается с латинской буквы',{exact:false}).waitFor();
      assert.equal(posts.length,0);
      await modal.getByRole('textbox',{name:'Публичный адрес'}).fill('');
      await save.click();
      await page.waitForFunction(()=>!!window.fixtureCsConfirm);
      await page.evaluate(()=>openChSettings(21));
      await page.evaluate(()=>{ window.fixtureCsConfirm(true);window.fixtureCsConfirm=null; });
      await modal.getByText('Старый канал',{exact:true}).waitFor();
      assert.equal(posts.length,0);
      // While one mutation is pending, controls are disabled. The draft survives a successful save.
      await modal.getByRole('textbox',{name:'Публичный адрес'}).fill('https://t.me/changed_name');
      await modal.getByRole('checkbox',{name:'Запретить копирование',exact:false}).check();
      await postStarted;
      assert.equal(await save.isDisabled(),true);
      postRelease();
      await modal.getByText('Изменение применено',{exact:true}).waitFor();
      assert.equal(await modal.getByRole('textbox',{name:'Публичный адрес'}).inputValue(),'https://t.me/changed_name');
      await save.click();
      await modal.getByText('Изменение применено',{exact:true}).waitFor();
      assert.deepEqual(posts.map(([id,body])=>[id,body.key,body.value]),
        [['21','noforwards',true],['21','username','changed_name']]);
      await modal.getByRole('checkbox',{name:'Вступление по заявке',exact:false}).check();
      await reopenStarted;
      authToken='renewed-during-write';
      const sameProof=await page.evaluate(async()=>{
        const scope=_editorAuth();
        await _reAuth();
        return TK==='renewed-during-write' && scope===_editorAuth();
      });
      assert.equal(sameProof,true);
      const readCount = channelReads;
      await page.evaluate(()=>{window.csReopened=openChSettings(21);});
      await modal.getByText('Загружаем настройки…',{exact:true}).waitFor();
      // Let a prematurely issued read finish, then check while the write is still held.
      const readBeforeWrite=await page.evaluate(async()=>Promise.race([
        window.csReopened.then(()=>true),
        new Promise(resolve=>setTimeout(()=>resolve(false),250)),
      ]));
      assert.equal(readBeforeWrite,false,'same-proof renewal must not read before the pending write');
      assert.equal(channelReads,readCount);
      reopenRelease();
      await page.evaluate(()=>window.csReopened);
      assert.equal(channelReads,readCount+1);
      assert.equal(await modal.getByRole('checkbox',{name:'Вступление по заявке',exact:false}).isChecked(),true);
      await page.evaluate(()=>openChSettings(22));
      await modal.getByRole('button',{name:'Группа',exact:true}).click();
      await modal.getByRole('combobox',{name:'Медленный режим',exact:false}).selectOption('30');
      await modal.getByText('Недостаточно прав',{exact:false}).waitFor();
      assert.equal(await modal.getByRole('combobox',{name:'Медленный режим',exact:false}).inputValue(),'0');
      await modal.getByRole('button',{name:'Разрешения',exact:true}).click();
      assert.equal(await modal.getByRole('checkbox',{name:'Разрешение 0',exact:true}).isVisible(),true);
      assert.equal(await modal.getByRole('textbox',{name:'Публичный адрес'}).count(),0);
      await page.evaluate(()=>openChSettings(23));
      await modal.getByRole('button',{name:'Повторить',exact:true}).waitFor();
      authToken='renewed';
      await page.evaluate(()=>openChSettings(24));
      assert.deepEqual(renewalReads,['Bearer renewed-during-write','Bearer renewed']);
      assert.equal(await modal.getByText('Старый канал',{exact:true}).isVisible(),true,
        'same-proof 401 renewal must replace loading with the settings snapshot');
      await page.evaluate(()=>{window.csRevoked=openChSettings(25);});
      await revokedStarted;
      await page.evaluate(()=>{ tg.initData='another-synthetic-proof'; });
      revokedRelease();
      await page.evaluate(()=>window.csRevoked);
      await modal.getByText('Откройте настройки заново',{exact:false}).waitFor();
      assert.equal(await modal.locator('.cs-fields').count(),0);
      const readsWithOldBearer = channelReads;
      const writesWithOldBearer = posts.length;
      await page.evaluate(()=>openChSettings(21));
      assert.equal(channelReads,readsWithOldBearer,'changed proof must not admit an old-bearer GET');
      assert.equal(await modal.locator('.cs-fields').count(),0);
      assert.equal(posts.length,writesWithOldBearer);
      authToken='attested-new-proof';
      await page.evaluate(()=>_reAuth());
      await page.evaluate(()=>openChSettings(21));
      assert.equal(channelReads,readsWithOldBearer+1,'new proof after exchange can read settings');
      assert.equal(await modal.locator('.cs-fields').count(),1);
      assert.deepEqual(errors,[]);
    }
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
