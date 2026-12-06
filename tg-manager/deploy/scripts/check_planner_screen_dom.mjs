// Actual Planner screen in Chromium, with deferred responses and no real network.
import assert from 'node:assert/strict';
import { test, before, after } from 'node:test';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

let browser;
before(async () => { browser = await (await chromiumOf()).launch(LAUNCH); });
after(async () => { await browser?.close(); });

const planner = fileURLToPath(new URL('../../mini_app/screens/planner.js', import.meta.url));
async function fixture(t, timezoneId = 'UTC') {
  const page = await browser.newPage({timezoneId, serviceWorkers:'block'});
  t.after(() => page.close());
  await page.route('**/*', route => route.abort());
  await page.setContent('<style>.mbg:not(.show),.screen:not(.show){display:none}</style><div id="s-planner" class="screen show"><div id="plBody"></div></div>');
  await page.evaluate(() => {
    window.TK = 'first';
    window.esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
    window.num = String;
    window.opRu = s => s;
    window.errHtml = s => s;
    window.errRu = (e, s) => s;
    window.retryCall = () => '';
    window.toast = () => {};
    window.UI = {more: () => ''};
    window.toLocalInput = d => new Date(d.getTime() - d.getTimezoneOffset()*60000).toISOString().slice(0,16);
    window.requests = [];
    window.api = (path, options) => new Promise((resolve, reject) => window.requests.push({path,options,resolve,reject}));
  });
  await page.addScriptTag({path:planner});
  return page;
}

test('a slow bot list cannot replace a newer repeat-operation picker', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { plPickBot(); plPickOp(); });
  await p.evaluate(async () => { requests[1].resolve({items:[{id:1,title:'Operation row',text:'description'}]}); });
  await p.getByText('Operation row').waitFor({timeout:1500});
  await p.evaluate(async () => { requests[0].resolve({bots:[{bot_id:3,username:'stale_bot',is_active:true}]}); });
  assert.equal(await p.locator('#plPick').textContent().then(x => x.includes('Operation row')),true);
  assert.equal(await p.getByText('@stale_bot').count(),0);
});

test('a superseded picker error cannot overwrite an open editor’s later picker', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { plPickOp(); plClose(); plPickBot(); });
  await p.evaluate(async () => { requests[1].resolve({bots:[{bot_id:3,username:'current_bot',is_active:true}]}); });
  await p.getByText('@current_bot').waitFor({timeout:1500});
  await p.evaluate(async () => { requests[0].reject(Error('old failure')); });
  assert.equal(await p.getByText('@current_bot').count(),1);
  assert.equal(await p.getByText('Не удалось загрузить операции').count(),0);
});

test('an old account’s picker response cannot render after a token change', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { plPickBot(); TK='switched'; });
  await p.evaluate(async () => { requests[0].resolve({bots:[{bot_id:3,username:'old_account_bot',is_active:true}]}); });
  assert.equal(await p.getByText('@old_account_bot').count(),0);
});

test('manually entered nonexistent spring-forward time cannot silently move an hour', async t => {
  const p = await fixture(t, 'Europe/Kyiv');
  await p.clock.install({time:new Date('2027-03-26T10:00:00Z')});
  await p.evaluate(() => plNewOp(8));
  await p.locator('#plWhen').fill('2027-03-28T03:30');
  await p.locator('#plBtn').click();
  assert.equal(await p.evaluate(() => requests.length), 0);
  assert.match(await p.locator('#plErr').textContent(), /перевода часов/);
});

test('manually entered doubled local time requires a different choice', async t => {
  const p = await fixture(t, 'America/New_York');
  await p.clock.install({time:new Date('2027-11-06T12:00:00Z')});
  await p.evaluate(() => plNewOp(8));
  await p.locator('#plWhen').fill('2027-11-07T01:30');
  await p.locator('#plBtn').click();
  assert.equal(await p.evaluate(() => requests.length), 0);
  assert.match(await p.locator('#plErr').textContent(), /дважды/);
});

test('editing repeat without touching a doubled date preserves the later existing instant', async t => {
  const p = await fixture(t, 'America/New_York');
  await p.clock.install({time:new Date('2027-11-06T12:00:00Z')});
  await p.evaluate(() => {
    _PL_DATA = {upcoming:[{id:8,kind:'operation',when:'2027-11-07T06:30:00Z',repeat_min:1440,edit_revision:'r'}]};
    plEdit('o', 8);
  });
  await p.locator('#plRepeat').selectOption('60');
  await p.locator('#plBtn').click();
  assert.equal(await p.evaluate(() => JSON.parse(requests[0].options.body).run_at), '2027-11-07T06:30:00.000Z');
});

test('one-hour preset means an elapsed hour across the fall clock rollback', async t => {
  const p = await fixture(t, 'America/New_York');
  await p.clock.install({time:new Date('2027-11-07T05:24:30Z')});
  await p.evaluate(() => plNewOp(8));
  await p.getByRole('button',{name:'Через час'}).click();
  assert.equal(await p.locator('#plWhen').inputValue(),'2027-11-07T01:25');
  await p.locator('#plBtn').click();
  assert.equal(await p.evaluate(() => JSON.parse(requests[0].options.body).run_at), '2027-11-07T06:25:00.000Z');
});

test('detects a half-hour rollover without assuming every offset shift is 60 minutes', async t => {
  const p = await fixture(t, 'Australia/Lord_Howe');
  await p.clock.install({time:new Date('2027-04-02T09:00:00Z')});
  await p.evaluate(() => plNewOp(8));
  await p.locator('#plWhen').fill('2027-04-04T01:45');
  await p.locator('#plBtn').click();
  assert.equal(await p.evaluate(() => requests.length), 0);
  assert.match(await p.locator('#plErr').textContent(), /дважды/);
});

test('a form opened under a previous session cannot write using the new session', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { plNewOp(8); TK = 'switched'; });
  await p.locator('#plBtn').click();
  assert.equal(await p.evaluate(() => requests.length),0);
  assert.match(await p.locator('#plErr').textContent(), /Сессия изменилась/);
});

test('saving does not submit twice or refresh a new session after a late result', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { plNewOp(8); plSave(); plSave(); });
  assert.equal(await p.evaluate(() => requests.length),1);
  const wait = p.locator('#plBtn');
  assert.equal(await wait.isDisabled(),true);
  await p.evaluate(async () => { TK='other'; requests[0].resolve({}); });
  assert.equal(await p.evaluate(() => requests.length),1);
});

test('same-session save error restores the form and entered time so it can be retried', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { plNewOp(8); plSave(); });
  const when = await p.locator('#plWhen').inputValue();
  await p.evaluate(async () => { requests[0].reject(Error('planned failure')); });
  assert.match(await p.locator('#plErr').textContent(), /Не удалось сохранить/);
  assert.equal(await p.locator('#plBtn').isEnabled(),true);
  assert.equal(await p.locator('#plWhen').inputValue(),when);
});
