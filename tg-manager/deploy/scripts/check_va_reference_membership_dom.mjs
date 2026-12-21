// Synthetic mobile browser check for an already-added private reference.
import assert from 'node:assert/strict';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  for (const width of [320, 390]) {
    const p = await browser.newPage({viewport: {width, height: 800}, isMobile: true, hasTouch: true});
    const errors = [];
    p.on('pageerror', error => errors.push(error.message));
    await p.setContent('<meta name="viewport" content="width=device-width,initial-scale=1"><section id="s-va-ch" class="screen show"><main id="s-va-ch-body"></main></section>');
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
    for (const mode of ['new-visit','new-proof','new-render','detached','hidden-tab','cancel','current']) {
      const result = await p.evaluate(async mode => {
        const screen = document.getElementById('s-va-ch');
        const root = document.getElementById('s-va-ch-body');
        screen.classList.add('show');
        _vaTab = 'knowledge';
        const render = data => '<div id="vaPanel-knowledge">' + _vaRefsHtml(data.references) + '</div>';
        _vaChannelHtml = render;
        _vaRenderForm(root, 'channel:501', render({references:[fixture]}));
        window.fixtureScope = {};
        window._editorAuth = () => window.fixtureScope;
        window.STACK_REV = 1;
        const oldScope = window.fixtureScope;
        const dispatched = [];
        window.api = async (path, opts) => {
          dispatched.push([path, opts.method, opts.noAuthReplay === true,
            opts.editorScope === oldScope, opts.editorActive?.() === true]);
          return {references:[fixture]};
        };
        let confirm;
        window.askConfirm = () => new Promise(resolve=>{confirm=resolve;});
        root.querySelector('[aria-label="Убрать образец"]').click();
        if (typeof confirm !== 'function') throw Error('no confirmation');
        if (mode === 'new-visit') window.STACK_REV++;
        if (mode === 'new-proof') window.fixtureScope = {};
        if (mode === 'new-render') _vaRenderForm(root,'channel:501',render({references:[fixture]}));
        if (mode === 'detached') screen.remove();
        if (mode === 'hidden-tab') vaSelectTab('overview');
        confirm(mode !== 'cancel');
        await new Promise(resolve=>requestAnimationFrame(resolve));
        if (mode === 'detached') document.body.append(screen);
        return dispatched;
      }, mode);
      assert.deepEqual(result, mode === 'current'
        ? [['/api/miniapp/va/references/9','DELETE',true,true,true]] : []);
    }
    console.log('OK', width);
    await p.close();
  }
} finally {
  await browser.close();
}
