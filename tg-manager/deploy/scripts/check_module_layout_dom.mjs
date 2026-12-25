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
    if (process.env.LAYOUT_WIDTH && Number(process.env.LAYOUT_WIDTH) !== width) continue;
    for (const mode of ['save','conflict','conflict-focus-moved','refused','wrong-receipt','wrong-reset','audience-wrong-reset','audience-reset','retired','audience','audience-focus-keep','audience-focus-moved','audience-focus-block','audience-focus-reorder','audience-focus-hidden','audience-recover-back','audience-recover-proof','focus-save','focus-moved','focus-refused','focus-reset','audience-stale-write','focus-stale-write','body-read-timeout','body-write-timeout','body-write-repeat','unverified-proof','audience-unverified-proof','malformed-analytics']) {
      const staleWrite = mode.endsWith('-stale-write');
      const unverified = mode.endsWith('unverified-proof');
      if (process.env.LAYOUT_MODE && process.env.LAYOUT_MODE !== mode) continue;
      const wrongReset = mode.endsWith('wrong-reset');
      const recovering = mode.startsWith('audience-recover-');
      const audience = mode.startsWith('audience');
      const retainedFocus = /^audience-focus-(block|reorder|hidden)$/.test(mode);
      const audFocus = mode.startsWith('audience-focus-') || (audience && staleWrite);
      const focusWrite = mode.startsWith('focus-');
      const activeRoute = audience ? '/api/miniapp/module-layout/audience_segments' : routePath;
      const defaultBlocks = audience ? ['aud_overview','aud_segments','aud_insights'] : defs;
      let saved = {revision:0,blocks:[...defaultBlocks]}, reads = 0, writes = [], otherWrites = [];
      if (unverified) saved = {revision:1,blocks:[defaultBlocks.at(-1)]};
      const focusOrder = mode === 'audience-focus-reorder' ? ['aud_segments','aud_overview','aud_insights'] :
        mode === 'audience-focus-hidden' ? ['aud_overview','aud_insights'] : defaultBlocks;

      let releaseRead;
      const gate = new Promise(resolve => { releaseRead = resolve; });
      const page = await browser.newPage({viewport:{width,height:750},isMobile:true,hasTouch:true,serviceWorkers:'block'});
      page.setDefaultTimeout(6500);
      const errors = [];
      page.on('pageerror', e => errors.push(e.message));
      await page.addInitScript(() => {
        if (window !== window.top) return;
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
      if (mode.startsWith('body-')) await page.addInitScript(method => {
        if (window !== window.top) return;
        const oldFetch = window.fetch.bind(window), timer = window.setTimeout.bind(window);
        let held = false;
        window.setTimeout = (fn, ms, ...args) => {
          if (ms !== 20000) return timer(fn, ms, ...args);
          window.fireLayoutDeadline = () => fn(...args);
          return timer(() => {}, 60000);
        };
        window.fetch = async (url, opts) => {
          const response = await oldFetch(url, opts);
          if (held || !String(url).endsWith('/module-layout/dashboard_analytics') ||
              String(opts?.method || 'GET').toUpperCase() !== method) return response;
          held = true;
          const json = response.json.bind(response);
          response.json = async () => {
            const data = await json();
            await new Promise(resolve => { window.releaseLayoutBody = resolve; });
            window.layoutBodyConsumed = true;
            return data;
          };
          return response;
        };
      }, mode === 'body-read-timeout' ? 'GET' : 'PUT');
      await page.route('**/*',async r => {
        const req = r.request(), u = new URL(req.url()), p = u.pathname;
        if (u.hostname !== 'layout.invalid') return r.abort();
        if (p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
        if (p === activeRoute) {
          if (req.method() === 'GET') {
            reads++;
            if (unverified && reads > 1) {
              assert.equal(req.headers().authorization,'Bearer fixture-next-token');
              return r.fulfill({json:{revision:2,blocks:[defaultBlocks[0]]}});
            }
            if (retainedFocus) {
              await gate;
              return r.fulfill({json:{revision:1,blocks:focusOrder}});
            }
            if (recovering && reads === 1) {
              await gate;
              return r.fulfill({json:{revision:1,blocks:['aud_guide']}});
            }
            if (recovering && reads === 2) {
              const token = mode === 'audience-recover-proof' ? 'fixture-next-token' : 'fixture-token';
              assert.equal(req.headers().authorization, 'Bearer ' + token);
              return r.fulfill({json:{revision:2,blocks:['aud_insights','aud_overview']}});
            }
            if (staleWrite && reads > 1) {
              assert.equal(req.headers().authorization,'Bearer fixture-next-token');
              return r.fulfill({json:{revision:2,blocks:[defaultBlocks.at(-1)]}});
            }
            if (mode === 'conflict-focus-moved' && reads > 1) await gate;
            return r.fulfill({json:saved});
          }
          assert.equal(req.method(),'PUT');
          const body = req.postDataJSON();
          writes.push(body);
          if (mode === 'body-write-repeat' && writes.length === 1)
            return r.fulfill({status:409,json:{error:'Сохранение не принято'}});
          if (audFocus) await gate;
          if (mode.startsWith('conflict')) return r.fulfill({status:409,json:{error:'Раскладка изменилась'}});
          if (focusWrite) await gate;
          if (mode === 'refused' || mode === 'focus-refused') return r.fulfill({status:403,json:{error:'Доступ закрыт',need_pin:true}});
          if (wrongReset) {
            assert.equal(body.blocks, null);
            return r.fulfill({json:{revision:1,blocks:[defaultBlocks.at(-1)]}});
          }
          if (mode === 'wrong-receipt') return r.fulfill({json:{revision:1,blocks:['top']}});
          assert.equal(body.revision,saved.revision);
          saved = {revision:saved.revision+1,blocks:body.blocks ?? [...defaultBlocks]};
          return r.fulfill({json:saved});
        }
        if (p === '/api/miniapp/auth') return r.fulfill({json:{token:'fixture-token',user_id:1}});
        if (p === '/api/miniapp/audience_analytics') return r.fulfill({json:{
          total_users:18,active_users:7,avg_engagement:3.0,segments:retainedFocus ? [{name:'Тестовый сегмент',count:4,percentage:20}] : [],insights:[],heatmap:[]}});
        if (p === '/api/miniapp/dashboard_realtime') {
          const range = u.searchParams.get('range');
          const history = Array.from({length:parseInt(range,10)}, (_,i) => ({value:i}));
          return r.fulfill({json:{range,total_channels:14,total_subscribers:9,total_posts:6,
            total_accounts:4,growth_7d:3,subs_history:history,views_history:history,
            engagement_history:mode === 'malformed-analytics' ? [] : history,
            top_channels:[{name:'Синтетический канал',subscribers:5}],seo:{tracked_keywords:3},
            geo:{plans:1},account_health:{healthy:1},recent_activity:[{text:'Синтетическое событие'}]}});
        }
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
      // The fixture invokes screen entry functions directly, unlike a boot-gated
      // entry. Wait for the mocked session before capturing the editor scope.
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

      if (mode === 'malformed-analytics') {
        await page.evaluate(() => { void window.openUnifiedDashboard(); });
        await analytics.click();
        await page.getByText('Данные аналитики не подтверждены', {exact:false}).waitFor();
        assert.equal(await edit.count(),0);
        assert.equal(await page.locator('#udLayoutBlocks').count(),0);
        assert.equal(reads,0);
        assert.deepEqual(writes,[]);
        assert.deepEqual(otherWrites,[]);
        assert.deepEqual(errors,[]);
        console.log('OK ' + width + ' ' + mode);
        await page.close();
        continue;
      }

      if (unverified) {
        const root = audience ? page.locator('[data-audience-layout-editor]') : editor;
        const visible = audience
          ? () => page.locator('[data-audience-layout-blocks]>[data-layout-block]:not([hidden])').evaluateAll(els=>els.map(x=>x.dataset.layoutBlock))
          : shown;
        if (audience) await page.evaluate(() => { void window.openAudienceAnalytics(); });
        else {
          await page.evaluate(() => { void window.openUnifiedDashboard(); });
          await analytics.click();
        }
        await root.getByRole('button',{name:'Настроить страницу'}).and(page.locator('button:enabled')).waitFor();
        assert.deepEqual(await visible(),[defaultBlocks.at(-1)]);
        const resetCalls = await page.evaluate(() => {
          const observed = [];
          for (const name of ['_resetLoginBadge','_resetAccSurvival','_resetAccChPreview','_resetModuleLayouts']) {
            const original = globalThis[name];
            globalThis[name] = function(...args) {
              observed.push([name,this===globalThis,args.length,args[0]===_editorScope]);
              return original?.apply(this,args);
            };
          }
          tg.initData = 'fixture-unverified-next';
          _editorAuth();
          return observed;
        });
        assert.deepEqual(resetCalls,[
          ['_resetLoginBadge',true,0,false],['_resetAccSurvival',true,0,false],
          ['_resetAccChPreview',true,0,false],['_resetModuleLayouts',true,1,true],
        ]);
        const retiredOrder = await visible();
        await page.evaluate(isAudience => {
          if (isAudience) mountAudienceModuleLayout();
          else _udReload();
        },audience);
        await page.waitForTimeout(700);
        assert.deepEqual(retiredOrder,defaultBlocks,'old owner preference must retire immediately');
        // Dashboard already refuses its whole data receipt on an unverified
        // proof; do not restore old-owner content merely to show the editor.
        assert.deepEqual(await visible(),audience ? defaultBlocks : []);
        if (!audience) {
          assert.equal(await root.count(),0);
          assert.equal(await page.getByText('Скопировать сводку').count(),0);
        }
        assert.equal(reads,1,'no layout request before matching proof is verified');
        const retry = audience ? root.getByRole('button',{name:'Проверить сохранённое'})
          : page.locator('#udBody .err-retry');
        await retry.click();
        await page.waitForTimeout(150);
        assert.equal(reads,1,'explicit retry cannot use an unverified proof');
        await page.evaluate(() => {
          // This is a synthetic completed authorization, not a real account exchange.
          TK = 'fixture-next-token';
          _deviceProof = _editorProof();
          _editorAuth();
        });
        await retry.click();
        await root.getByRole('button',{name:'Настроить страницу'}).and(page.locator('button:enabled')).waitFor();
        assert.deepEqual(await visible(),[defaultBlocks[0]]);
        assert.equal(reads,2);
        assert.deepEqual(writes,[]);
        assert.deepEqual(otherWrites,[]);
        await page.close();
        console.log('OK',width,mode);
        continue;
      }
      async function recoverStaleWrite(root, status, visible, editButton) {
        await page.evaluate(() => {
          Telegram.WebApp.initData = 'fixture-next-proof';
          TK = 'fixture-next-token';
          _deviceProof = _editorProof();
          _editorAuth();
        });
        releaseRead();
        const recover = root.getByRole('button',{name:'Проверить сохранённое',exact:true});
        await recover.waitFor({timeout:2600});
        assert.equal(await root.getByRole('button',{name:'Сохранить',exact:true}).count(),0);
        assert.doesNotMatch(await status.textContent(),/Раскладка сохранена/);
        assert.deepEqual(await visible(),defaultBlocks,'old draft must not remain displayed');
        assert.equal(reads,1,'no implicit readback');
        assert.equal(writes.length,1,'admitted write must not be replayed');
        const retired = await recover.elementHandle();
        await recover.click();
        await editButton.and(page.locator("button:enabled")).waitFor();
        assert.deepEqual(await visible(),[defaultBlocks.at(-1)]);
        assert.equal(await status.count(),1);
        assert.equal(await retired.evaluate(button => button.isConnected),false);
        await retired.evaluate(button => button.click());
        assert.equal(reads,2);
        assert.equal(writes.length,1);
        assert.deepEqual(otherWrites,[]);
        assert.deepEqual(errors,[]);
        await page.close();
        console.log('OK',width,mode);
      }
      async function resetReceipt(root, visible, editButton, preview) {
        const reset = root.getByRole('button',{name:'Сбросить',exact:true});
        const status = root.getByRole('status');
        await reset.focus();
        await reset.press('Enter');
        const result = status.getByText(/Сохранение не подтверждено|Исходная раскладка восстановлена/);
        await result.waitFor();
        if (wrongReset) {
          assert.match(await result.textContent(),/Сохранение не подтверждено/);
          assert.deepEqual(await visible(),preview);
          const retry = root.getByRole('button',{name:'Проверить сохранённое'});
          assert.equal(await retry.evaluate(el => document.activeElement === el),true);
          assert.equal(await reset.isEnabled(),false);
          assert.equal(reads,1);
          await retry.press('Enter');
          await editButton.waitFor();
          assert.equal(reads,2);
        } else {
          assert.match(await result.textContent(),/Исходная раскладка восстановлена/);
          assert.equal(reads,1);
        }
        assert.deepEqual(await visible(),defaultBlocks);
        assert.deepEqual(writes,[{revision:0,blocks:null}],'no automatic replay');
        assert.deepEqual(otherWrites,[]);
        assert.deepEqual(errors,[]);
        await page.close();
        console.log('OK',width,mode);
      }
      if (audience) {
        const shell = page.locator('#s-audience-analytics');
        const editAudience = shell.getByRole('button',{name:'Настроить страницу',exact:true});
        const blockList = shell.locator('[data-audience-layout-blocks]');
        const visible = () => blockList.locator('[data-layout-block]:not([hidden])')
          .evaluateAll(els => els.map(x => x.dataset.layoutBlock));
        await page.evaluate(() => { void window.openAudienceAnalytics(); });
        if (retainedFocus) {
          const status = shell.getByRole('status');
          await status.getByText('Читаем сохранённую раскладку…',{exact:true}).waitFor();
          const chip = shell.locator('#audSegmentChips').getByRole('button',{name:'Тестовый сегмент'});
          await chip.focus();
          const before = await chip.elementHandle();
          assert.equal(await before.evaluate(el => document.activeElement === el),true);
          releaseRead();
          await editAudience.and(page.locator('button:enabled')).waitFor();
          assert.deepEqual(await visible(),focusOrder);
          assert.equal(await before.evaluate(el => el.isConnected),true);
          assert.equal(await before.evaluate(el => document.activeElement === el),
            mode !== 'audience-focus-hidden','applying a receipt must keep focus in a visible block');
          assert.deepEqual(writes,[]);
          assert.deepEqual(otherWrites,[]);
          assert.deepEqual(errors,[]);
          await page.close();
          console.log('OK',width,mode);
          continue;
        }
        if (recovering) {
          const status = shell.getByRole('status');
          await status.getByText('Читаем сохранённую раскладку…',{exact:true}).waitFor();
          await page.waitForFunction(() => document.querySelector('#aa-total')?.textContent === '18');
          await page.evaluate(change => {
            if (change === 'audience-recover-back') {
              push('s-dna');
              back();
            } else {
              Telegram.WebApp.initData = 'fixture-next-proof';
              TK = 'fixture-next-token';
              _deviceProof = _editorProof();
              _editorAuth();
            }
          }, mode);
          releaseRead();
          const recover = shell.getByRole('button',{name:'Проверить сохранённое',exact:true});
          await recover.waitFor({timeout:2600});
          assert.deepEqual(await visible(),defaultBlocks,'old layout must not be applied');
          assert.equal(reads,1,'never re-read without owner action');
          assert.equal(writes.length,0);
          const retired = await recover.elementHandle();
          await recover.click();
          await editAudience.click();
          await retired.evaluate(button => button.click());
          assert.ok(await shell.getByRole('button',{name:'Сохранить',exact:true}).isVisible());
          assert.deepEqual(await visible(),['aud_insights','aud_overview']);
          assert.equal(reads,2);
          assert.deepEqual(writes,[]);
          assert.deepEqual(otherWrites,[]);
          assert.deepEqual(errors,[]);
          await page.close();
          console.log('OK',width,mode);
          continue;
        }
        await editAudience.click();
        await page.waitForFunction(() => document.querySelector('#aa-total').textContent === '18');
        assert.equal(await blockList.locator('#audHeatmap').count(),0);
        assert.equal(await shell.locator('#audHeatmap').count(),1);
        assert.deepEqual(await visible(),defaultBlocks);
        await shell.getByRole('button',{name:'Убрать: Сегменты аудитории',exact:true}).click();
        await shell.getByRole('button',{name:'Добавить: О сегментах',exact:true}).click();
        await shell.getByRole('button',{name:'Выше: О сегментах',exact:true}).click();
        const chosen = ['aud_overview','aud_guide','aud_insights'];
        assert.deepEqual(await visible(),chosen);
        assert.equal(writes.length,0);
        if (wrongReset || mode === 'audience-reset') {
          await resetReceipt(shell,visible,editAudience,chosen);
          continue;
        }
        const save = shell.getByRole('button',{name:'Сохранить',exact:true});
        const status = shell.getByRole('status');
        if (audFocus) {
          await save.focus();
          await save.press('Enter');
          await status.getByText('Сохраняем раскладку…',{exact:true}).waitFor();
          if (staleWrite) {
            await recoverStaleWrite(shell,status,visible,editAudience);
            continue;
          }
          const wasAnchored = await status.evaluate(el => document.activeElement === el);
          const other = shell.getByRole("tab").first();
          if (mode === 'audience-focus-moved') await other.focus();
          releaseRead();
          await status.getByText('Раскладка сохранена',{exact:true}).waitFor();
          const focus = mode === 'audience-focus-moved' ? other : editAudience;
          assert.equal(await focus.evaluate(el => document.activeElement === el),true,'audience save stole focus');
          assert.ok(wasAnchored,'audience save lost focus while pending');
        } else {
          await save.click();
          await status.getByText('Раскладка сохранена',{exact:true}).waitFor();
        }
        await page.reload();
        await page.waitForFunction(() => window.__appBooted === true);
        await page.evaluate(() => { void window.openAudienceAnalytics(); });
        await editAudience.click();
        assert.deepEqual(await visible(),chosen);
        assert.deepEqual(writes,[{revision:0,blocks:chosen}]);
        assert.equal(reads,2);
        assert.deepEqual(otherWrites,[]);
        assert.deepEqual(errors,[]);
        await page.close();
        console.log('OK',width,mode);
        continue;
      }
      if (mode === 'body-read-timeout') {
        await page.evaluate(() => { void window.openUnifiedDashboard(); });
        await analytics.click();
        const retry = editor.getByRole('button',{name:'Проверить сохранённое'});
        await page.waitForFunction(() => typeof window.releaseLayoutBody === 'function');
        await page.evaluate(() => window.fireLayoutDeadline?.());
        await retry.waitFor({timeout:2200});
        assert.equal(await edit.isEnabled(),false);
        assert.equal(reads,1,'no automatic readback after the deadline');
        saved = {revision:2,blocks:['trends','geo']};
        await retry.click();
        await edit.and(page.locator('button:enabled')).waitFor();
        await page.evaluate(() => window.releaseLayoutBody());
        await page.waitForFunction(() => window.layoutBodyConsumed === true);
        assert.deepEqual(await shown(),saved.blocks);
        assert.equal(reads,2);
        assert.deepEqual(writes,[]);
        assert.deepEqual(otherWrites,[]);
        assert.deepEqual(errors,[]);
        await page.close();
        console.log('OK',width,mode);
        continue;
      }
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
      if (wrongReset) {
        await resetReceipt(editor,shown,edit,layout);
        continue;
      }
      if (focusWrite) {
        const reset = mode === 'focus-reset';
        const button = editor.getByRole('button',{name:reset ? 'Сбросить' : 'Сохранить',exact:true});
        const status = editor.getByRole('status');
        await button.focus();
        await button.press('Enter');
        await status.getByText('Сохраняем раскладку…',{exact:true}).waitFor();
        if (staleWrite) {
          await recoverStaleWrite(editor,status,shown,edit);
          continue;
        }
        const wasAnchored = await status.evaluate(el => document.activeElement === el);
        if (mode === 'focus-moved') await analytics.focus();
        releaseRead();
        const refused = mode === 'focus-refused';
        await status.getByText(refused ? /Сохранение не подтверждено/ :
          reset ? 'Исходная раскладка восстановлена' : 'Раскладка сохранена').waitFor();
        const end = mode === 'focus-moved' ? analytics :
          refused ? editor.getByRole('button',{name:'Проверить сохранённое'}) : edit;
        assert.equal(await end.evaluate(el => document.activeElement === el),true,'write receipt focus target');
        assert.ok(wasAnchored,'pending write must keep its keyboard focus in the editor');
        assert.deepEqual(writes,[{revision:0,blocks:reset ? null : layout}]);
        assert.deepEqual(await shown(),reset ? defs : layout);
      } else if (mode.startsWith('body-write-')) {
        await editor.getByRole('button',{name:'Сохранить',exact:true}).click();
        await page.waitForFunction(() => typeof window.releaseLayoutBody === 'function');
        await page.evaluate(() => window.fireLayoutDeadline?.());
        await editor.getByRole('status').getByText(/Сохранение не подтверждено/).waitFor({timeout:2200});
        assert.equal(await editor.getByRole('button',{name:'Сохранить',exact:true}).isEnabled(),false);
        assert.equal(reads,1,'no automatic readback after an unsettled save');
        assert.deepEqual(writes,[{revision:0,blocks:layout}]);
        const repeat = mode === 'body-write-repeat';
        if (!repeat) saved = {revision:2,blocks:['trends','geo']};
        await editor.getByRole('button',{name:'Проверить сохранённое'}).click();
        await edit.waitFor();
        if (repeat) {
          assert.deepEqual(await shown(),defs,'readback did not find a saved change');
          await edit.click();
          await removeOverview();
          await editor.getByRole('button',{name:'Добавить: Как читать показатели',exact:true}).click();
          await editor.getByRole('button',{name:'Выше: Как читать показатели',exact:true}).press('Enter');
          assert.deepEqual(await shown(),layout);
          await editor.getByRole('button',{name:'Сохранить',exact:true}).click();
          await editor.getByRole('status').getByText('Раскладка сохранена',{exact:true}).waitFor({timeout:2500});
          assert.deepEqual(writes,[{revision:0,blocks:layout},{revision:0,blocks:layout}]);
        }
        await page.evaluate(() => window.releaseLayoutBody());
        await page.waitForFunction(() => window.layoutBodyConsumed === true);
        assert.deepEqual(await shown(),saved.blocks);
        assert.equal(reads,2);
        assert.equal(writes.length,repeat ? 2 : 1);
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
            assert.equal(await retry.getAttribute('aria-disabled'), 'true');
            await analytics.focus();
            releaseRead();
          }
          await edit.waitFor();
          const expectedFocus = mode === 'conflict-focus-moved' ? analytics : edit;
          assert.equal(await expectedFocus.evaluate(el => document.activeElement === el), true,
            'explicit readback restores focus only while the retry retains it');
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
          await page.waitForFunction(() => window.__appBooted === true);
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
