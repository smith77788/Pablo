// Synthetic mobile browser check for an already-added private reference.
import assert from 'node:assert/strict';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  for (const width of [320, 390]) {
    const p = await browser.newPage({viewport: {width, height: 800}, isMobile: true, hasTouch: true});
    const errors = [];
    p.on('pageerror', error => errors.push(error.message));
    await p.setContent('<meta name="viewport" content="width=device-width,initial-scale=1"><main id="s-va-ch-body"></main>');
    await p.addScriptTag({path:'mini_app/screens/va_workspace.js'});
    await p.addScriptTag({path:'mini_app/screens/va_admin.js'});
    await p.evaluate(() => {
      window.esc = v => String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
      window.errRu = e => e.message;
      window.notices = [];
      window.calls = [];
      window.toast = msg => notices.push(msg);
      window.fixture = {id:9, private:true, username:'+SyntheticInvite', kind_label:'Мой канал',
        status:'error', membership_unconfirmed:true, error:'Telegram не подтвердил вступление'};
      _vaCid = '501';
      _vaChannelHtml = payload => _vaRefsHtml(payload.references);
      window.api = (path, opts) => {
        calls.push([path, opts.method, JSON.parse(opts.body)]);
        return new Promise(resolve => { window.reply = resolve; });
      };
      _vaRenderForm(document.getElementById('s-va-ch-body'), 'channel:501', _vaRefsHtml([fixture]));
    });
    const button = p.getByRole('button', {name:'Проверить вступление'});
    await button.click();
    assert.equal(await p.locator('#vaRefAction9').isDisabled(), true);
    assert.deepEqual(await p.evaluate(() => calls), [
      ['/api/miniapp/va/references/9/refresh', 'POST', {membership_only:true}],
    ]);
    await p.evaluate(() => reply({references:[fixture]}));
    await button.waitFor();
    assert.ok(await button.isEnabled());
    assert.ok(await p.getByText(/Telegram не подтвердил вступление/).isVisible());
    await button.click();
    await p.evaluate(() => reply({references:[{...fixture, status:'ready', membership_unconfirmed:false, error:'', stats:{}}]}));
    await p.getByRole('button', {name:/Изучить заново/}).waitFor();
    assert.equal(await p.getByRole('button', {name:'Проверить вступление'}).count(), 0);
    assert.equal(await p.getByRole('button', {name:'Убрать образец'}).count(), 1);
    assert.doesNotMatch(await p.locator('#s-va-ch-body').innerText(), /SyntheticInvite|не подтвердил вступление/);
    assert.deepEqual(errors, []);
    assert.equal(await p.evaluate(() => calls.length), 2);
    console.log('OK', width);
    await p.close();
  }
} finally {
  await browser.close();
}
