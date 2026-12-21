// Production-lazy Chromium, with all traffic synthetic and intercepted.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-module-layout-'));
const defs = ['overview','pulse','trends','top','seo','geo','activity'];
const routePath = '/api/miniapp/module-layout/dashboard_analytics';
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390]) {
    for (const mode of ['save','conflict','conflict-focus-moved','refused','wrong-receipt','retired','stale-write']) {
      let saved = {revision:0,blocks:[...defs]}, reads = 0, writes = [], otherWrites = [];
      let releaseRead;
      const gate = new Promise(resolve => { releaseRead = resolve; });
      const page = await browser.newPage({viewport:{width,height:750},isMobile:true,hasTouch:true,serviceWorkers:'block'});
      page.setDefaultTimeout(6500);
      const errors = [];
      page.on('pageerror', e => errors.push(e.message));
      await page.addInitScript(() => {
        const noop = () => {};
        window.__lzNoIdle = true;
        const wa = {initData:'fixture-layout',initDataUnsafe:{user:{id:1}},colorScheme:'dark',
          themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
          setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
          HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
          BackButton:{show:noop,hide:noop,onClick:noop}};
        Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
        localStorage.setItem('infragram_session_token','fixture-token');
      });
      await page.route('**/*',async r => {
        const req = r.request(), u = new URL(req.url()), p = u.pathname;
        if (u.hostname !== 'layout.invalid') return r.abort();
        if (p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
        if (p === routePath) {
          if (req.method() === 'GET') {
            reads++;
            if (mode === 'stale-write' && reads > 1) {
              assert.equal(req.headers().authorization,'Bearer fixture-next-token');
              return r.fulfill({json:{revision:2,blocks:['top']}});
            }
            if (mode === 'conflict-focus-moved' && reads > 1) await gate;
            return r.fulfill({json:saved});
          }
          assert.equal(req.method(),'PUT');
          const body = req.postDataJSON();
          writes.push(body);
          if (mode === 'stale-write') await gate;
          if (mode.startsWith('conflict')) return r.fulfill({status:409,json:{error:'Раскладка изменилась'}});
          if (mode === 'refused') return r.fulfill({status:403,json:{error:'Доступ закрыт',need_pin:true}});
          if (mode === 'wrong-receipt') return r.fulfill({json:{revision:1,blocks:['top']}});
          assert.equal(body.revision,saved.revision);
          saved = {revision:saved.revision+1,blocks:body.blocks ?? [...defs]};
          return r.fulfill({json:saved});
        }
        if (p === '/api/miniapp/auth') return r.fulfill({json:{token:'fixture-token',user_id:1}});
        if (p === '/api/miniapp/dashboard_realtime') return r.fulfill({json:{total_channels:14,
          top_channels:[{name:'Синтетический канал',subscribers:5}],seo:{tracked_keywords:3},
          geo:{plans:1},account_health:{healthy:1},recent_activity:[{text:'Синтетическое событие'}]}});
        if (p.startsWith('/api/')) {
          if (req.method() !== 'GET' && !['/api/miniapp/url_ticket', '/api/miniapp/organism/pending_open'].includes(p))
            otherWrites.push([p,req.method()]);
          return r.fulfill({json:{ok:true,accounts:[],items:[],total:0}});
        }
        const asset = path.resolve(output,p.replace(/^\/miniapp\//,'') || 'index.html');
        if (!asset.startsWith(output + path.sep) || !fs.existsSync(asset)) return r.fulfill({status:404});
        return r.fulfill({path:asset,contentType:({'.html':'text/html','.js':'application/javascript','.css':'text/css'})[path.extname(asset)]});
      });
      await page.goto('http://layout.invalid/miniapp/');
      await page.waitForFunction(() => window.__appBooted === true);
      const edit = page.getByRole('button',{name:'Настроить страницу',exact:true});
      const editor = page.locator('#udLayoutEditor');
      const analytics = page.locator('#udTabs').getByRole('button',{name:/Аналитика/});
      const open = async () => {
        await page.evaluate(() => { void window.openUnifiedDashboard(); });
        await analytics.click();
        await edit.waitFor();
        await edit.click();
        await editor.getByRole('button',{name:'Сохранить',exact:true}).waitFor();
      };
      const shown = () => page.locator('#udLayoutBlocks>[data-layout-block]:not([hidden])')
        .evaluateAll(els => els.map(x => x.dataset.layoutBlock));
      const removeOverview = () => editor.getByRole('button',{name:'Убрать: Сводка',exact:true}).click();
      await open();
      assert.equal(writes.length,0);
      assert.equal(await edit.isVisible(),false,'closed editor trigger must not remain visible over an open editor');
      assert.equal(await editor.getByRole('button',{name:'Проверить сохранённое'}).isVisible(),false);
      assert.deepEqual(await shown(),defs);
      const fits = await editor.evaluate(el => el.scrollWidth <= el.clientWidth + 1);
      assert.ok(fits, 'layout controls must stay within the mobile column');
      if (mode === 'save') {
        await removeOverview();
        await editor.getByRole('button',{name:'Отмена',exact:true}).click();
        assert.deepEqual(await shown(),defs);
        assert.equal(writes.length,0);
        await edit.click();
      }
      await removeOverview();
      await editor.getByRole('button',{name:'Добавить: Как читать показатели',exact:true}).click();
      await editor.getByRole('button',{name:'Выше: Как читать показатели',exact:true}).press('Enter');
      const layout = ['pulse','trends','top','seo','geo','coverage','activity'];
      assert.deepEqual(await shown(),layout);
      assert.equal(writes.length,0,'preview cannot write');
      if (mode === 'stale-write') {
        const status = editor.getByRole('status');
        await editor.getByRole('button',{name:'Сохранить',exact:true}).click();
        await status.getByText('Сохраняем раскладку…',{exact:true}).waitFor();
        await page.evaluate(() => {
          Telegram.WebApp.initData = 'fixture-next-proof';
          TK = 'fixture-next-token';
          _editorAuth();
        });
        releaseRead();
        const recover = editor.getByRole('button',{name:'Проверить сохранённое',exact:true});
        await recover.waitFor({timeout:2600});
        assert.equal(await editor.getByRole('button',{name:'Сохранить',exact:true}).count(),0);
        assert.doesNotMatch(await status.textContent(),/Раскладка сохранена/);
        assert.deepEqual(await shown(),defs);
        assert.equal(reads,1);
        assert.equal(writes.length,1);
        const retired = await recover.elementHandle();
        await recover.click();
        await edit.and(page.locator('button:enabled')).waitFor();
        assert.deepEqual(await shown(),['top']);
        assert.equal(await editor.getByRole('status').count(),1,'recovery must replace its controls');
        assert.equal(await retired.evaluate(button => button.isConnected),false);
        await retired.evaluate(button => button.click());
        assert.equal(reads,2,'a retired recovery control must not initiate another GET');
        assert.equal(writes.length,1);
      } else if (mode === 'retired') {
        const old = await editor.getByRole('button',{name:'Сохранить',exact:true}).elementHandle();
        await page.locator('#udTabs').getByRole('button',{name:/Инфраструктура/}).click();
        await old.evaluate(b => b.click());
        assert.equal(writes.length,0,'retired editor cannot write');
      } else {
        await editor.getByRole('button',{name:'Сохранить',exact:true}).click();
        if (mode.startsWith('conflict')) {
          await editor.getByRole('status').getByText(/другом окне/).waitFor();
          assert.equal(writes.length,1);
          const retry = editor.getByRole('button',{name:'Проверить сохранённое'});
          await retry.focus();
          await retry.press('Enter');
          if (mode === 'conflict-focus-moved') {
            await retry.getAttribute('aria-disabled').then(x => assert.equal(x, 'true'));
            await analytics.focus();
            releaseRead();
          }
          await edit.waitFor();
          const expectedFocus = mode === 'conflict-focus-moved' ? analytics : edit;
          assert.equal(await expectedFocus.evaluate(el => document.activeElement === el), true,
            'explicit readback must return keyboard focus to the editor trigger');
          assert.deepEqual(await shown(),defs);
        } else if (mode === 'refused' || mode === 'wrong-receipt') {
          await editor.getByRole('status').getByText(/Сохранение не подтверждено/).waitFor();
          assert.equal(writes.length,1,'no automatic replay');
          assert.equal(await editor.getByRole('button',{name:'Сохранить',exact:true}).isEnabled(),false);
          assert.equal(saved.revision,0);
        } else {
          await editor.getByRole('status').getByText('Раскладка сохранена',{exact:true}).waitFor();
          assert.deepEqual(writes,[{revision:0,blocks:layout}]);
          await page.reload();
          await open();
          assert.deepEqual(await shown(),layout);
          await editor.getByRole('button',{name:'Сбросить',exact:true}).click();
          await editor.getByRole('status').getByText('Исходная раскладка восстановлена',{exact:true}).waitFor();
          assert.deepEqual(writes[1],{revision:1,blocks:null});
          assert.deepEqual(await shown(),defs);
        }
      }
      assert.ok(reads >= 1);
      assert.deepEqual(otherWrites,[]);
      assert.deepEqual(errors,[]);
      await page.close();
      console.log('OK',width,mode);
    }
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
