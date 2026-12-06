// Exercise the real production lazy build and boot router. All responses are local fixtures.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test,before,after} from 'node:test';
import {fileURLToPath} from 'node:url';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
let dir,browser;
const A='12345678-1234-4234-8234-123456789abc';
const B='12345678-1234-4234-8234-123456789abd';
const owner=10000001;
before(async()=>{
  dir=fs.mkdtempSync(path.join(os.tmpdir(),'crm-notify-link-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),dir],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{
  await browser?.close();
  if(dir) fs.rmSync(dir,{recursive:true,force:true});
});
async function open(t,{width=320,address='',viewer=owner,startParam}={}) {
  const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>page.close());
  page.setDefaultTimeout(7000);
  const contacts=[],auth=[];
  await page.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if (u.pathname.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if (u.hostname!=='fixture.invalid') return r.abort();
    if (u.pathname==='/api/miniapp/auth') {
      auth.push(r.request().postDataJSON());
      return r.fulfill({json:{token:'test-owner-'+viewer}});
    }
    if (u.pathname.startsWith('/api/miniapp/uch/contacts/')) {
      const authorization=r.request().headers().authorization;
      contacts.push([r.request().method(),u.pathname,u.search,authorization]);
      if (viewer!==owner || authorization!=='Bearer test-owner-'+owner ||
          u.pathname!=='/api/miniapp/uch/contacts/'+A || u.search!=='?view=crm-card') {
        return r.fulfill({status:404,json:{error:'Не найдено'}});
      }
      return r.fulfill({json:{contact:{id:A,first_name:'Точный клиент',last_name:'Проверочный'}}});
    }
    if (u.pathname.startsWith('/api/')) return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    const file=path.resolve(dir,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
    if (!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:file});
  });
  await page.addInitScript(({viewer,startParam})=>{
    if (window.top!==window.self) return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'signed-fixture-'+viewer,initDataUnsafe:{user:{id:viewer,first_name:'Тест'},start_param:startParam},
      colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',
      isVersionAtLeast:()=>true,ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,
      HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },{viewer,startParam});
  await page.goto('https://fixture.invalid/miniapp/'+address);
  return {page,contacts,auth};
}

for (const [width,address] of [
  [320,'?crm_contact='+A+'#crm_contact:'+A+'&tgWebAppVersion=8.0'],
  [390,'?crm_contact='+A+'#tgWebAppVersion=8.0'],
]) {
  test(width+'px: the Telegram button opens the exact owner-scoped CRM card from hash or query',async t=>{
    const {page,contacts,auth}=await open(t,{width,address});
    const card=page.locator('#crmClientBody');
    await card.getByRole('heading',{name:'Точный клиент Проверочный'}).waitFor({state:'visible'});
    assert.deepEqual(auth,[{initData:'signed-fixture-'+owner}]);
    assert.deepEqual(contacts,[['GET','/api/miniapp/uch/contacts/'+A,'?view=crm-card','Bearer test-owner-'+owner]]);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  });
}
test('copied link opened as another owner cannot render the card',async t=>{
  const viewer=10000002;
  const {page,contacts}=await open(t,{address:'?crm_contact='+A,viewer});
  await page.locator('#crmClientBody').getByText('Не найдено').waitFor({state:'visible'});
  assert.deepEqual(contacts,[['GET','/api/miniapp/uch/contacts/'+A,'?view=crm-card','Bearer test-owner-'+viewer]]);
  assert.equal(await page.getByRole('heading',{name:'Точный клиент Проверочный'}).count(),0);
});
for (const address of [
  '?crm_contact='+A+'#crm_contact:'+B,
  '?crm_contact='+A+'&crm_contact='+B,
  '?crm_contact='+A+'%0A',
  '#crm_contact:'+A+':extra',
]) {
  test('reject invalid or inconsistent CRM notification: '+address,async t=>{
    const {page,contacts}=await open(t,{address});
    await page.locator('#toast .toast-msg').getByText('Ссылка на CRM-карточку повреждена').waitFor({state:'visible'});
    assert.deepEqual(contacts,[]);
  });
}
test('signed Telegram start param still handles an existing unrelated route',async t=>{
  const {page,contacts}=await open(t,{address:'?crm_contact='+A,startParam:'workcenter'});
  await page.locator('#s-work-center.show').waitFor({state:'visible'});
  assert.deepEqual(contacts,[]);
});
