// Production lazy build with intercepted, synthetic requests only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const out = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-account-editor-'));
const mode = process.env.EDITOR_REFRESH_TEST || '';
const paired = mode.startsWith('paired-');
const replaced = mode.endsWith('replacement');
const duringRenewal = mode.endsWith('renewal-replacement');
const denied = mode === 'denied';
const failedOldPair = mode === 'paired-failed-renewal-replacement';
const expiredDevice = mode === 'paired-expired';
const replacePrompt = mode === 'paired-prompt-replacement';
const replaceSubmission = mode === 'paired-submit-replacement';
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])', process.env.MINIAPP_SOURCE || 'mini_app', out]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, colorScheme] of [[320, 'dark'], [390, 'light']]) {
    const page = await browser.newPage({ viewport: { width, height: 844 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(5000);
    const errors = [], posts = [], reads = [], auth = [], pairRequests = [];
    let finishRenewal, finishPair;
    page.on('pageerror', error => errors.push(error.message));
    const account = id => ({ id, first_name: 'Account ' + id, account_notes: 'Note ' + id, cluster: 'original', stage: 'ready' });
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), name = url.pathname;
      if (url.hostname !== 'account-editor.test') return route.abort();
      if (name.endsWith('/telegram-web-app.js')) return route.fulfill({ contentType: 'application/javascript', body: '' });
      const match = name.match(/^\/api\/miniapp\/account\/(11|22)(?:\/(note|meta))?$/);
      if (match) {
        const [, id, action] = match;
        if (action && req.method() === 'POST') {
          const request = { action, id, body: req.postDataJSON(), method: req.method() };
          const authorization = req.headers().authorization;
          const status = await new Promise(resolve => {
            posts.push({ request, resolve, authorization });
            if (posts.length === 2 && denied) resolve(401);
            if (posts.length === 2 && expiredDevice && request.body.note !== 'new draft after reopening') resolve(403);
            if (posts.length === 2 && replaced && request.body.note !== 'new draft after reopening') resolve(403);
          });
          return route.fulfill({ status, json: status === 200 ? { ok: true } : { error: 'Synthetic forbidden' } });
        }
        reads.push(id);
        return route.fulfill({ json: { account: account(+id) } });
      }
      if (name === '/api/miniapp/pair') {
        pairRequests.push(req.postDataJSON());
        if (replaceSubmission) await new Promise(resolve => { finishPair = resolve; });
        return route.fulfill({ json: { device_token: 'fixture-new-device' } });
      }
      if (name === '/api/miniapp/auth' || name === '/api/miniapp/pair/exchange') {
        // The sign-in also reports the device time zone (owner zone default).
        const { tz, ...payload } = req.postDataJSON();
        if (name === '/api/miniapp/auth') assert.equal(typeof tz, 'string');
        auth.push({ name, payload });
        const renewal = auth.length > 1;
        if (renewal && denied) return route.fulfill({ status: 401, json: { error: 'Synthetic renewal denied' } });
        if (renewal && duringRenewal) await new Promise(resolve => { finishRenewal = resolve; });
        if (renewal && (failedOldPair || ((expiredDevice || replacePrompt || replaceSubmission) && payload.device_token === 'fixture-device'))) {
          return route.fulfill({ status: 401, json: { error: 'Synthetic paired credential expired' } });
        }
        const token = renewal ? 'fixture-refreshed' : 'fixture-token';
        return route.fulfill({ json: { token, user: { user_id: 1 }, user_id: 1 } });
      }
      if (name.startsWith('/api/')) return route.fulfill({ json: { ok: true } });
      const file = path.resolve(out, name.replace(/^\/miniapp\//, '') || 'index.html');
      if (!file.startsWith(out + path.sep) || !fs.existsSync(file)) return route.fulfill({ status: 404 });
      return route.fulfill({ path: file, contentType: { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css' }[path.extname(file)] });
    });
    await page.addInitScript(({ colorScheme, paired }) => {
      const noop = () => {};
      window.__lzNoIdle = true;
      const wa = { initData: paired ? '' : 'fixture-data', initDataUnsafe: { user: { id: 1, first_name: 'Test' } },
        colorScheme, version: '8.0', platform: 'android', themeParams: {},
        ready: noop, expand: noop, onEvent: noop, offEvent: noop,
        setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        HapticFeedback: { impactOccurred: noop, notificationOccurred: noop },
        BackButton: { show: noop, hide: noop, onClick: noop } };
      Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
      if (paired) localStorage.setItem('ig_device_token', 'fixture-device');
    }, { colorScheme, paired });
    await page.goto('http://account-editor.test/miniapp/');
    await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
    await page.waitForFunction(() => TK === 'fixture-token');
    await page.evaluate(() => {
      window.fixtureSaves = [];
      window.fixtureSettled = [];
      for (const name of ['submitAccNote', 'submitAccMeta']) {
        const submit = window[name];
        window[name] = () => {
          const index = window.fixtureSaves.length;
          const save = submit();
          window.fixtureSaves.push(save);
          Promise.resolve(save).then(() => { window.fixtureSettled[index] = true; }, () => { window.fixtureSettled[index] = true; });
        };
      }
    });
    const card = async id => {
      await page.evaluate(id => openAccount(id), id);
      await page.waitForFunction(id => window._accDetail?.id === id, id);
    };
    const note = page.locator('#mo-acc-note'), meta = page.locator('#mo-acc-meta');
    const draft = note.locator('#antText'), label = meta.locator('#amLabel');
    const noteBtn = note.locator('#antBtn'), metaBtn = meta.locator('#amBtn');
    const open = async (kind, id) => {
      const summary = page.locator('#acd-body summary').filter({ hasText: 'Настройки аккаунта' });
      if (!(await summary.evaluate(el => el.parentElement.open))) await summary.click();
      await page.waitForFunction(id => Number(window._accDetail?.id) === id, id);
      await page.locator('#acd-body').getByRole('button',{name:kind==='Note' ? /Заметка$/ : /Кластер\/метка$/}).click();
    };
    const close = modal => modal.getByRole('button', { name: 'Закрыть' }).click();
    const waitFor = async (condition, description) => {
      for (let n = 0; !condition() && n < 200; n++) await new Promise(r => setTimeout(r, 10));
      assert.ok(condition(), description);
    };
    const sent = i => waitFor(() => posts[i], 'expected POST #' + i);
    const deliver = async (i, status, saveIndex=i) => {
      posts[i].resolve(status);
      await page.evaluate(i => window.fixtureSaves[i], saveIndex);
    };

    if (mode) {
      assert.deepEqual(auth[0], paired
        ? { name: '/api/miniapp/pair/exchange', payload: { device_token: 'fixture-device' } }
        : { name: '/api/miniapp/auth', payload: { initData: 'fixture-data' } });
      await card(11);
      await open('Note', 11);
      const text = 'save across ordinary renewal';
      await draft.fill(text);
      await noteBtn.click(); await sent(0);
      assert.equal(posts[0].authorization, 'Bearer fixture-token');
      if (replaced) {
        if (duringRenewal) {
          posts[0].resolve(401);
          await waitFor(() => finishRenewal, 'expected pending authentication renewal');
        }
        const pairing = page.locator('#pairOverlay');
        if (replacePrompt || replaceSubmission) {
          posts[0].resolve(401);
          await pairing.waitFor({ state: 'visible' });
          if (replaceSubmission) {
            await pairing.locator('#pairInput').fill('TST1-TST2');
            await pairing.locator('#pairBtn').click();
            await waitFor(() => finishPair, 'expected pending device pairing submission');
          }
        }
        await page.evaluate(paired => {
          TK = 'fixture-replacement';
          if (paired) localStorage.setItem('ig_device_token', 'replacement-device');
          else tg.initData = 'fixture-replacement-data';
        }, paired);
        if (duringRenewal) {
          finishRenewal();
          await page.waitForFunction(() => window.fixtureSettled[0] ||
            document.querySelector('#pairOverlay')?.style.display === 'flex');
          assert.equal(await page.locator('#pairOverlay').isVisible(), false,
            'a rejected exchange for the old paired credential cannot open a pairing prompt in the replacement session');
          await page.evaluate(() => window.fixtureSaves[0]);
        } else if (replacePrompt || replaceSubmission) {
          try {
            await pairing.waitFor({ state: 'hidden', timeout: 3000 });
          } catch (error) {
            assert.fail('an existing pairing prompt must dismiss automatically when its session changes: ' + error.name);
          } finally {
            if (replaceSubmission) finishPair();
          }
          await page.waitForFunction(() => window.fixtureSettled[0]);
          await page.evaluate(() => window.fixtureSaves[0]);
        } else {
          await deliver(0, 401);
        }
        assert.equal(posts.length, 1, 'the old draft must not be sent under the replacement session');
        assert.equal(auth.length, duringRenewal || replacePrompt || replaceSubmission ? 2 : 1,
          'no extra authentication is triggered for a replacement session');
        assert.equal(await page.evaluate(() => TK), 'fixture-replacement');
        if (paired) {
          assert.equal(await page.evaluate(() => localStorage.getItem('ig_device_token')), 'replacement-device');
          assert.equal(pairRequests.length, replaceSubmission ? 1 : 0);
        }
      } else if (expiredDevice) {
        posts[0].resolve(401);
        const pairing = page.locator('#pairOverlay');
        await pairing.waitFor({ state: 'visible' });
        await pairing.locator('#pairInput').fill('TST1-TST2');
        await pairing.locator('#pairBtn').click();
        await page.waitForFunction(() => window.fixtureSettled[0]);
        await page.evaluate(() => window.fixtureSaves[0]);
        assert.equal(pairRequests.length, 1, 'an unchanged expired credential may use normal device pairing');
        assert.equal(pairRequests[0].code, 'TST1-TST2');
        assert.deepEqual(auth.map(a => a.payload.device_token),
          ['fixture-device', 'fixture-device', 'fixture-new-device']);
        assert.equal(await pairing.isVisible(), false);
        assert.equal(await page.evaluate(() => TK), 'fixture-refreshed');
        assert.equal(await page.evaluate(() => localStorage.getItem('ig_device_token')), 'fixture-new-device');
        assert.equal(posts.length, 1, 'normal pairing starts a new session; the old draft does not replay');
      } else if (denied) {
        await deliver(0, 401);
        assert.equal(auth.length, 2, 'the expired session attempts authorization once');
        assert.equal(await page.evaluate(() => TK), 'fixture-token');
        assert.ok(posts.length <= 2, 'denied renewal must not loop');
        assert.ok(posts.every(post => post.authorization === 'Bearer fixture-token'));
      } else {
        posts[0].resolve(401);
        await sent(1);
        await deliver(1, 200, 0);
        assert.equal(posts.length, 2);
        assert.deepEqual(auth, [auth[0], auth[0]]);
        assert.equal(posts[1].authorization, 'Bearer fixture-refreshed');
        assert.deepEqual(posts[0].request, posts[1].request);
        assert.equal(await page.evaluate(() => TK), 'fixture-refreshed');
        assert.equal(await note.isVisible(), false, 'a successful same-user authentication renewal must not freeze the editor');
        assert.equal(await page.evaluate(() => window._accDetail.account_notes), text);
      }
      if (denied || replaced || expiredDevice) {
        assert.equal(await note.isVisible(), true, 'failed or stale save must not report success');
        assert.equal(await draft.inputValue(), text, 'the failed or stale draft remains visible');
        const notice = note.locator('#antErr');
        assert.equal(await notice.isVisible(), true);
        assert.match(await notice.textContent(), /сеанс|сесси|войд|вход|открой|ист[её]к|доступ/i);
        assert.equal(await noteBtn.isEnabled(), denied, 'only an unchanged session enables retry in the same editor');
        assert.equal(await page.evaluate(() => window._accDetail.account_notes), 'Note 11');
        await close(note);
        await open('Note', 11);
        assert.equal(await noteBtn.isEnabled(), true, 'closing and reopening gives an actionable editor');
        assert.equal(await note.locator('#antErr').textContent(), '');
        if (replaced || expiredDevice) {
          await draft.fill('new draft after reopening');
          await noteBtn.click(); await sent(1);
          assert.equal(posts[1].authorization, expiredDevice ? 'Bearer fixture-refreshed' : 'Bearer fixture-replacement');
          assert.equal(posts[1].request.body.note, 'new draft after reopening');
          await deliver(1, 200);
          assert.equal(await note.isVisible(), false);
        }
      }
      assert.deepEqual(errors, []);
      console.log(width, colorScheme, 'note authentication:', mode);
      await page.close();
      continue;
    }

    await card(11);
    await open('Note', 11); await draft.fill('  A note  '); await noteBtn.click(); await sent(0);
    await close(note);
    await card(22);
    await open('Note', 22); await draft.fill('B note'); await noteBtn.click(); await sent(1);
    await deliver(0, 200);
    assert.equal(await note.isVisible(), true, 'late A success must not close B');
    assert.equal(await draft.inputValue(), 'B note');
    assert.equal(await noteBtn.isDisabled(), true, 'late A finally must not enable B');
    assert.equal(await page.evaluate(() => window._accDetail.account_notes), 'Note 22');
    await deliver(1, 200);
    assert.equal(await note.isVisible(), false);
    assert.equal(await page.evaluate(() => window._accDetail.account_notes), 'B note');

    await open('Note', 22); await draft.fill('older 22'); await noteBtn.click(); await sent(2);
    await close(note); await open('Note', 22); await draft.fill('same account new draft');
    await deliver(2, 403);
    assert.equal(await note.locator('#antErr').textContent(), '');
    assert.equal(await draft.inputValue(), 'same account new draft');
    await close(note);
    assert.equal(await page.evaluate(() => window._accDetail.account_notes), 'B note');

    await card(11);
    await open('Meta', 11); await label.fill('  A label  ');
    await meta.locator('#amCluster').fill('  A cluster '); await meta.locator('#amStage').selectOption('resting');
    await metaBtn.click(); await sent(3);
    await close(meta); await card(22);
    await open('Note', 22); await draft.fill('different editor');
    const before = [...reads];
    await deliver(3, 200);
    assert.deepEqual(reads, before, 'closed meta must not refresh a card behind another editor');
    assert.equal(await note.isVisible(), true);
    assert.equal(await draft.inputValue(), 'different editor');
    assert.equal(await page.evaluate(() => window._accDetail.first_name), 'Account 22');
    await close(note);

    await open('Meta', 22); await label.fill('Original 22'); await metaBtn.click(); await sent(4);
    await close(meta); await open('Meta', 22); await label.fill('New 22'); await metaBtn.click(); await sent(5);
    await deliver(4, 403);
    assert.equal(await label.inputValue(), 'New 22');
    assert.equal(await meta.locator('#amErr').textContent(), '');
    assert.equal(await metaBtn.isDisabled(), true);
    const refresh = page.waitForResponse(r => r.url().endsWith('/account/22') && r.request().method() === 'GET');
    await deliver(5, 200); await refresh;
    assert.equal(await meta.isVisible(), false);
    assert.deepEqual(reads, [...before, '22']);

    await open('Note', 22); await draft.fill('regular rejection'); await noteBtn.click(); await sent(6);
    await deliver(6, 403);
    assert.equal(await note.isVisible(), true);
    assert.equal(await draft.inputValue(), 'regular rejection');
    assert.notEqual(await note.locator('#antErr').textContent(), '');
    assert.equal(await noteBtn.isEnabled(), true);
    await close(note);

    await open('Meta', 22); await label.fill('Cache mismatch'); await metaBtn.click(); await sent(7);
    await page.evaluate(() => { window._accDetail = { id: 11, first_name: 'Unrelated cache' }; });
    const readsBeforeMismatch = [...reads];
    await deliver(7, 200);
    assert.deepEqual(reads, readsBeforeMismatch);
    assert.equal(await page.evaluate(() => window._accDetail.first_name), 'Unrelated cache');
    await card(22);

    await open('Note', 22); await draft.fill('Previous session'); await noteBtn.click(); await sent(8);
    await page.evaluate(() => { TK = 'changed-session'; });
    await deliver(8, 200);
    assert.equal(await note.isVisible(), true, 'old session must not publish success');
    assert.equal(await page.evaluate(() => window._accDetail.account_notes), 'Note 22');
    await close(note);

    await page.evaluate(() => {
      push('s-work-center');
      openAccMeta(22, { id: 22, first_name: 'Account 22', cluster: 'original', stage: 'ready' });
    });
    await label.fill('Edited from catalogue'); await metaBtn.click(); await sent(9);
    const readsInCatalogue = [...reads];
    await deliver(9, 200);
    assert.equal(await meta.isVisible(), false);
    assert.equal(await page.evaluate(() => STACK.at(-1)), 's-work-center', 'saving from a resource menu must stay on its current screen');
    assert.deepEqual(reads, readsInCatalogue);

    const spec = [
      ['11','note',{note:'A note'}], ['22','note',{note:'B note'}], ['22','note',{note:'older 22'}],
      ['11','meta',{label:'A label',cluster:'A cluster',stage:'resting'}],
      ['22','meta',{label:'Original 22',cluster:'original',stage:'ready'}],
      ['22','meta',{label:'New 22',cluster:'original',stage:'ready'}],
      ['22','note',{note:'regular rejection'}],
      ['22','meta',{label:'Cache mismatch',cluster:'original',stage:'ready'}],
      ['22','note',{note:'Previous session'}],
      ['22','meta',{label:'Edited from catalogue',cluster:'original',stage:'ready'}],
    ];
    assert.deepEqual(posts.map(x => x.request), spec.map(([id, action, body]) => ({ id, action, body, method: 'POST' })));
    assert.equal(await page.locator('body').evaluate(el => el.scrollWidth <= document.documentElement.clientWidth), true);
    assert.deepEqual(errors, []);
    console.log(width, colorScheme, 'note/meta isolation passed: 10 exact synthetic writes');
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(out, { recursive: true, force: true });
}
