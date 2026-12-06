// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-deals-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    const A='00000000-0000-0000-0000-000000000001', B='00000000-0000-0000-0000-000000000002';
    const AName='Альфа'+ 'длинноеназвание'.repeat(12);
    const card=(id,name,deal_value,currency)=>({contact_id:id,name,stage:'lead',deal_value,currency});
    const model={total:2, deals_total:1, columns:[
      {stage:'lead',label:'Новый',cards:[card(A,AName,12.25,'USD'),card(B,'Бета',19,'EUR')],count:2,deal_count:1,
       deals:[{deal_id:7,stage:'lead',title:'Тестовая сделка',value:18,currency:'EUR'}],by_currency:{USD:12.25,EUR:37}},
      {stage:'contact',label:'Связались',cards:[],count:0},
    ]};
    let writes=[], moves=[], pending;
    await page.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='deals.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname==='/api/miniapp/crm/board') return route.fulfill({json:model});
        if (url.pathname.endsWith('/crm') && req.method()==='POST') {
          const body=req.postDataJSON();
          writes.push([url.pathname.split('/').at(-2), body]);
          if (body.deal_value===55.75) {
            const status=await new Promise(resolve=>{pending=resolve;});
            if (status===400) return route.fulfill({status,json:{error:'На стенде сохранение не принято'}});
          }
          return route.fulfill({json:{ok:true,crm:body}});
        }
        if (url.pathname.endsWith('/7/stage') && req.method()==='PUT') moves.push(req.postDataJSON());
        return route.fulfill({json:{ok:true}});
      }
      const name=url.pathname.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file)) return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://deals.test/miniapp/');
    await page.evaluate(()=>{openDeals();});
    const row=id=>page.locator('#dk-'+id), modal=page.locator('#mo-dk-card');
    const close=modal.getByRole('button',{name:'Закрыть'}), amount=modal.locator('#dk-card-value');
    const save=modal.getByRole('button',{name:'Сохранить сумму'});
    const base=!!process.env.DK_BASELINE;
    const open=id=>base ? row(id).locator('.dk-name').click() : row(id).locator('.dk-open').click();
    await row(A).waitFor();
    const button=base?row(A):row(A).locator('.dk-open');
    await button.focus();
    await page.keyboard.press('Enter');
    await modal.waitFor();
    await amount.waitFor();
    const shot=process.env.DK_SHOTS;
    if (shot) await modal.locator('.modal').screenshot({path:path.join(shot,(base?'before-':'after-')+width+'.png')});
    assert.match(await row(A).locator('.dk-val').innerText(),base?/^12 USD$/:/^12,25 USD$/);
    if (base) assert.equal(await row(A).locator('.dk-next').evaluate(e=>e.offsetWidth),32);
    await amount.fill('');
    await save.click();
    if (base) {
      await modal.waitFor({state:'hidden'});
      assert.deepEqual(writes,[[A,{deal_value:0,currency:'USD'}]]);
      console.log(`Before ${width} ${theme}: keyboard relies on simulated button; blank saves 0; 12.25 displayed as 12`);
      await page.close();
      continue;
    }
    assert.equal(writes.length,0);
    assert.equal(await amount.evaluate(el=>el.validity.valueMissing),true);
    await amount.fill('-1');
    await amount.press('Enter');
    assert.equal(await amount.evaluate(el=>el.validity.rangeUnderflow),true);
    assert.equal(writes.length,0);
    await amount.fill('2.001');
    await save.click();
    assert.equal(await amount.evaluate(el=>el.validity.stepMismatch),true);
    assert.equal(writes.length,0);
    await amount.fill('55.75');
    await modal.getByLabel('Валюта').selectOption('GBP');
    await amount.press('Enter');
    const waitPending=async()=>{
      for(let i=0;!pending&&i<200;i++) await new Promise(r=>setTimeout(r,20));
      assert.ok(pending);
      const p=pending; pending=null;
      return p;
    };
    const failure=await waitPending();
    assert.equal(await save.isDisabled(),true);
    await save.evaluate(el=>el.click());
    assert.equal(writes.length,1);
    failure(400);
    await modal.getByRole('status').getByText('На стенде сохранение не принято').waitFor();
    assert.equal(await amount.inputValue(),'55.75');
    assert.equal(await modal.getByLabel('Валюта').inputValue(),'GBP');

    await save.click();
    const success=await waitPending();
    await close.click();
    await open(B);
    await amount.fill('44.25');
    success(200);
    await row(A).locator('.dk-val').getByText('55,75 GBP').waitFor();
    assert.equal(await modal.locator('#dkCardTitle').innerText(),'Бета');
    assert.equal(await amount.inputValue(),'44.25');
    assert.equal(await modal.getByRole('status').innerText(),'');
    assert.equal(await page.locator('.dk-sum').first().innerText(),'37 EUR · 55,75 GBP');
    assert.deepEqual(writes,[[A,{deal_value:55.75,currency:'GBP'}],[A,{deal_value:55.75,currency:'GBP'}]]);
    await close.click();

    await open(B);
    await amount.fill('22.25');
    await amount.press('Enter');
    await modal.getByRole('status').getByText('Сумма сохранена').waitFor();
    assert.equal(await row(B).locator('.dk-val').innerText(),'22,25 EUR');
    assert.ok(await modal.locator('.modal').evaluate(e=>e.scrollWidth<=e.clientWidth+1));
    assert.ok(await save.evaluate(e=>e.offsetHeight>=44));
    await close.click();
    assert.equal(await row(A).locator('.dk-next').evaluate(e=>e.offsetWidth),44);
    const ordinary=page.locator('#dkd-7 .dk-open');
    await ordinary.focus();
    await page.keyboard.press('Space');
    await modal.getByText('💼 Тестовая сделка').waitFor();
    assert.equal(await close.evaluate(e=>e===document.activeElement),true);
    assert.deepEqual(moves,[]);
    const moved = page.waitForResponse(r=>r.url().endsWith('/7/stage'));
    await modal.getByRole('button',{name:/Связались/}).click();
    await moved;
    assert.deepEqual(moves,[{stage:'contact'}]);

    await open(B);
    await amount.fill('0');
    await save.click();
    await modal.getByRole('status').getByText('Сумма сохранена').waitFor();
    assert.deepEqual(writes.at(-1),[B,{deal_value:0,currency:'EUR'}]);
    assert.equal(await row(B).locator('.dk-val').isVisible(),false);
    assert.deepEqual(errors,[]);
    console.log(`After ${width} ${theme}: keyboard opens both card kinds; no write for blank/negative; 1 save per valid submit; failure preserves draft; late success does not close next card; cents and currencies visible`);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
