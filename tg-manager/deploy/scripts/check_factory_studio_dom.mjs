import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const studio = readFileSync(new URL('../../mini_app/factory_studio.js', import.meta.url), 'utf8');
const styles = readFileSync(new URL('../../mini_app/ui_kit.css', import.meta.url), 'utf8');
const browser = await (await chromiumOf()).launch(LAUNCH);

try {
  for (const [width, colorScheme] of [[320, 'dark'], [390, 'light'], [1280, 'dark']]) {
    const page = await browser.newPage({ viewport: { width, height: 760 }, colorScheme });
    page.setDefaultTimeout(7000);
    const errors = [];
    const writes = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const { pathname, hostname } = new URL(route.request().url());
      if (route.request().method() !== 'GET') {
        writes.push(route.request().url());
        return route.abort();
      }
      if (hostname !== 'studio.test') return route.abort();
      if (pathname === '/factory_studio.js') {
        return route.fulfill({ body: studio, contentType: 'text/javascript' });
      }
      if (pathname === '/ui_kit.css') {
        return route.fulfill({ body: styles, contentType: 'text/css' });
      }
      return route.fulfill({ contentType: 'text/html', body: `<!DOCTYPE html>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <link rel="stylesheet" href="/ui_kit.css">
        <button id="launcher">Фабрика</button>
        <section id="host" role="dialog" aria-modal="true" style="box-sizing:border-box;padding:8px"></section>
        <section id="forms"></section>
        <script type="module">
        import {mountFactoryStudio} from '/factory_studio.js';
        window.calls = [];
        window.closeCount = 0;
        const host = document.getElementById('host');
        const forms = document.getElementById('forms');
        const resourceTypes = ['channel','group','bot'];
        const operationModes = ['ordinary','geo'];
        const completeForms = {};
        for (const mode of operationModes) for (const kind of resourceTypes) {
          const form = document.createElement('form');
          form.id = mode + '-' + kind;
          form.innerHTML = '<input name="template"><input name="accounts"><input name="quantity">' +
            (kind === 'bot' ? '<select name="bot_username_suffix"><option>bot</option><option>_bot</option></select>' : '<textarea name="description"></textarea>') +
            (mode === 'geo' ? '<input name="cities">' : '');
          form.elements.template.value='Сохранённый шаблон';
          completeForms[form.id] = form;
        }
        window.openStudio = (initial) => {
          const opts = {initial, trigger:document.getElementById('launcher'), onClose() { window.closeCount++; }};
          for (const mode of operationModes) {
            opts[mode] = Object.fromEntries(resourceTypes.map(kind => [kind, async ({current, signal}) => {
              window.calls.push([mode, kind]);
              if (window.fail) throw new Error('Внутренняя диагностика');
              if (window.hold) await new Promise(resolve => { window.release = resolve; });
              if (!current() || signal.aborted) return;
              forms.replaceChildren(completeForms[mode+'-'+kind]);
            }]));
          }
          window.disposeStudio = mountFactoryStudio(host, opts);
        };
        window.completeForms = completeForms;
        window.openStudio();
        </script>` });
    });
    await page.goto('https://studio.test/');
    await page.waitForFunction(() => !!window.openStudio);

    await page.keyboard.press('Shift+Tab');
    assert.equal(await page.evaluate(() => document.activeElement.hasAttribute('data-studio-cancel')), true);
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement.name), 'resource');

    // Native radio keyboard navigation and initial focus on type, no automatic action.
    await page.keyboard.press('ArrowRight');
    await page.waitForFunction(() => document.querySelector('input[name=resource]:checked')?.value === 'group');
    assert.deepEqual(await page.evaluate(() => window.calls), []);

    for (const mode of ['ordinary', 'geo']) for (const kind of ['channel', 'group', 'bot']) {
      await page.locator(`input[name=resource][value=${kind}]`).check();
      await page.locator(`input[name=mode][value=${mode}]`).check();
      await page.locator('[data-studio-continue]').click();
      const id = mode + '-' + kind;
      await page.locator('#forms #' + id).waitFor();
      assert.equal(await page.evaluate(id => document.getElementById(id) === window.completeForms[id], id), true);
      assert.equal(await page.locator('#forms input[name=template]').inputValue(), 'Сохранённый шаблон');
      assert.equal(await page.locator('#forms input[name=accounts]').count(), 1);
      assert.equal(await page.locator('#forms input[name=quantity]').count(), 1);
      assert.equal(await page.locator('#forms input[name=cities]').count(), mode === 'geo' ? 1 : 0);
      assert.equal(await page.locator('#forms select[name=bot_username_suffix]').count(), kind === 'bot' ? 1 : 0);
    }
    assert.deepEqual(await page.evaluate(() => window.calls), [
      ['ordinary','channel'], ['ordinary','group'], ['ordinary','bot'],
      ['geo','channel'], ['geo','group'], ['geo','bot'],
    ]);

    await page.evaluate(() => { window.fail = true; });
    await page.locator('[data-studio-continue]').click();
    await page.getByRole('alert').waitFor();
    assert.match(await page.getByRole('alert').textContent(), /Ваш выбор сохранён/);
    assert.equal(await page.locator('input[name=resource][value=bot]').isChecked(), true);
    assert.equal(await page.locator('input[name=mode][value=geo]').isChecked(), true);
    assert.equal(await page.evaluate(() => document.activeElement.hasAttribute('data-studio-continue')), true);

    await page.evaluate(() => { window.fail = false; window.hold = true; });
    await page.locator('[data-studio-continue]').click();
    await page.waitForFunction(() => !!window.release);
    // Even a scripted second submit during a slow handoff is ignored.
    await page.evaluate(() => document.querySelector('#host form').dispatchEvent(new Event('submit', {cancelable:true})));
    assert.equal(await page.evaluate(() => window.calls.length), 8);
    await page.evaluate(() => {
      window.disposeStudio();
      document.querySelector('#forms').replaceChildren();
      window.hold = false;
      window.openStudio();
      window.release();
    });
    assert.equal(await page.locator('#forms > form').count(), 0);
    assert.equal(await page.locator('input[name=resource][value=bot]').isChecked(), true);
    assert.equal(await page.locator('input[name=mode][value=geo]').isChecked(), true);
    await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(() => window.closeCount), 1);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'launcher');
    await page.evaluate(() => window.openStudio({resource:'channel', mode:'ordinary'}));
    await page.locator('[data-studio-cancel]').click();
    assert.equal(await page.evaluate(() => window.closeCount), 2);
    assert.equal(await page.evaluate(() => window.calls.length), 8);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    assert.deepEqual(errors, []);
    assert.deepEqual(writes, []);
    console.log(`${width} ${colorScheme}: 6 веток, исходные формы, отмена, ошибка, устаревший ответ, 0 записей`);
    await page.close();
  }
} finally {
  await browser.close();
}
