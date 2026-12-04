// Isolated browser check for pagination of the existing VA editor inbox.
import assert from 'node:assert/strict';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const chromium = await chromiumOf();
const browser = await chromium.launch(LAUNCH);
try {
  for (const [width, colorScheme] of [[320,'dark'], [390,'light'], [1280,'dark']]) {
  const page = await browser.newPage({viewport:{width,height:844}, colorScheme});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.setContent('<main id="drafts"></main>');
  await page.addScriptTag({path:'mini_app/screens/va_workspace.js'});
  await page.addScriptTag({path:'mini_app/screens/va_admin.js'});
  await page.evaluate(() => {
    window.calls = [];
    window.notices = [];
    window.esc = value => String(value).replaceAll('&','&amp;').replaceAll('<','&lt;');
    window.toast = message => notices.push(message);
    window.errRu = e => e.message;
    window.makeDraft = id => ({id, cursor_id: String(id), body: 'post ' + id, created_at: '2026-04-05T12:00:00Z'});
    window.api = path => {
      calls.push(path);
      if (calls.length === 1) return Promise.reject(new Error('Сеть'));
      if (calls.length === 2) return Promise.resolve({drafts:[makeDraft(2)], next_cursor:'2'});
      if (calls.length === 3) return Promise.resolve({drafts:[makeDraft(1)], next_cursor:null});
      return new Promise(resolve => { window.finishRequest = resolve; });
    };
    const items = Array.from({length:50}, (_,n) => makeDraft(52-n));
    document.getElementById('drafts').innerHTML = _vaDraftsHtml(items,'list');
  });
  await page.locator('#vaActslist-52').getByRole('button', {name:/Поправить/}).click();
  const editor = page.locator('#vaEdlist-52');
  await editor.fill('Несохранённый текст');
  const more = page.getByRole('button', {name:'Показать более ранние черновики'});
  await more.click();
  assert.deepEqual(await page.evaluate(() => notices), ['⚠️ Сеть']);
  assert.equal(await more.isEnabled(), true);
  await more.click();
  await page.locator('#vaBodylist-2').waitFor();
  assert.equal(await editor.inputValue(), 'Несохранённый текст');
  assert.equal(await more.evaluate(btn => btn === document.activeElement), true);
  await more.click();
  await page.locator('#vaBodylist-1').waitFor();
  assert.equal(await more.count(), 0);
  assert.equal(await page.getByRole('status').evaluate(node => node === document.activeElement), true);
  assert.equal(await page.locator('[id^="vaBodylist-"]').count(), 52);
  assert.deepEqual(await page.evaluate(() => calls), [
    '/api/miniapp/va/channels?drafts_before=3',
    '/api/miniapp/va/channels?drafts_before=3',
    '/api/miniapp/va/channels?drafts_before=2',
  ]);
  await page.evaluate(() => {
    _vaCid = '-1000000000007';
    document.getElementById('drafts').innerHTML = _vaDraftMoreHtml('ch','500');
  });
  await more.click();
  assert.equal(await more.isDisabled(), true);
  await page.evaluate(() => {
    _vaCid = '-1000000000008';
    document.getElementById('drafts').textContent = 'Other channel';
    finishRequest({drafts:[makeDraft(499)], next_cursor:null});
  });
  assert.equal(await page.locator('#drafts').textContent(), 'Other channel');
  assert.equal(await page.evaluate(() => calls.at(-1)), '/api/miniapp/va/channel/-1000000000007?drafts_before=500');
  assert.deepEqual(errors, []);
  console.log(`OK ${width} ${colorScheme}: draft append, real edit, retry, focus, end and stale response isolation`);
  await page.close();
  }
} finally {
  await browser.close();
}
