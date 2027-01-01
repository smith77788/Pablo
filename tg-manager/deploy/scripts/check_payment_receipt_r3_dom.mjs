import assert from 'node:assert/strict';
import {join} from 'node:path';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';
const root=process.cwd(), fixtureDir=mkdtempSync(join(tmpdir(),'payment-receipt-r3-')); let browser;
try{
for(const mode of ['lazy','full']){
  const out=join(fixtureDir,mode);
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2],lazy=sys.argv[3]=="lazy")',join(root,'mini_app'),out,mode]);
  for(const width of [320,390]){
    browser=await(await chromiumOf()).launch({...LAUNCH,args:['--no-sandbox','--disable-dev-shm-usage']});const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true});
    page.setDefaultTimeout(14000);const errors=[],requests=[];
    let readState='unknown', singleUnknown=false, delayedReceipt=false, releaseReceipt; let preview={ok:true,will_send:2,protected_today:1,reminded_today:1,left:1},result={ok:true,sent:1,failed:1,left:1},fail=false,previewFail=false;
    const base=await serveSyntheticMiniApp(page,out,(u,r)=>{
      const p=u.pathname,m=r.method();
      if(p.endsWith('/auth'))return {ok:true,token:'synthetic-receipt',user_id:1};
      if(p==='/api/miniapp/sales/home')return {ok:true,personas:[{id:1,is_active:true,name:'Synthetic'}],now:{new:1},revenue:{},week:{}};
      if(p==='/api/miniapp/sales/orders')return {ok:true,orders:[{id:1,customer_name:'Synthetic account',status:'new',invoice_sent_at:'2026-12-01',currency:'USD',total_cents:500}],total:1,statuses:{new:'Новый'},status_counts:{new:1}};
      if(p==='/api/miniapp/inbox')return {ok:true,threads:[{peer_user_id:11,name:'Синтетический клиент',channels:[],unread:0}],total:1,waiting:0};
      if(p==='/api/miniapp/inbox/11')return {ok:true,messages:[],orders:{note:'Синтетический счёт',waiting_order_id:1,...(readState==='unknown'?{remind_unknown:true}:readState==='protected'?{reminded_at:'2026-12-30T03:00:00Z'}:{})}};
      if(p==='/api/miniapp/sales/orders/payment_reminders'||p==='/api/miniapp/sales/order/1/payment_reminder'){
        requests.push([p,m]);return m==='GET'?preview:p.includes('/order/1/')?{ok:true,sent:true}:result;
      }
      return {ok:true,items:[],accounts:[],bots:[],channels:[],stats:{}};
    });
    await page.route('**/api/miniapp/sales/orders/payment_reminders',async r=>{
      if(previewFail&&r.request().method()==='GET'){requests.push(['/api/miniapp/sales/orders/payment_reminders','GET']);return r.fulfill({status:503,json:{ok:false,error:'Синтетический предварительный отказ'}})}
      if(fail&&r.request().method()==='POST'){requests.push(['/api/miniapp/sales/orders/payment_reminders','POST']);return r.fulfill({status:503,json:{ok:false,error:'Синтетический отказ: результат не подтверждён'}})}
      return r.fallback();
    });
    await page.route('**/api/miniapp/sales/order/1/payment_reminder',async r=>{
      if(singleUnknown){requests.push(['/api/miniapp/sales/order/1/payment_reminder','POST']);if(delayedReceipt){await new Promise(resolve=>{releaseReceipt=resolve})}return r.fulfill({status:502,json:{error:'Синтетическая квитанция не подтверждена'}})}
      return r.fallback();
    });
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(()=>{
      const noop=()=>{};window.__lzNoIdle=true;window.__confirms=[];
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{initData:'synthetic-receipt-init',initDataUnsafe:{user:{id:1}},version:'8.0',platform:'android',colorScheme:'dark',themeParams:{},ready:noop,expand:noop,onEvent:noop,offEvent:noop,showConfirm:(m,cb)=>{window.__confirms.push(m);window.__reply=cb},BackButton:{show:noop,hide:noop,onClick:fn=>{window.__nativeBack=fn}},HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}}}),set:noop});
    });
    await page.goto(base);await page.waitForFunction(()=>window.__appBooted&&TK==='synthetic-receipt');
    await page.evaluate(()=>goTab('more'));await page.locator('#moreSearch').fill('Менеджер продаж');
    await page.locator('.mgmt-tile[onclick="openSalesManager()"]').first().click();
    await page.locator('#s-sales.show .ui-stat').first().click();
    const screen=page.locator('#s-salesorders.show');await screen.waitFor();
    const bulk=screen.getByText('Напомнить об оплате по забытым счетам',{exact:false});
    await bulk.click();await page.waitForFunction(()=>window.__confirms.length===1);
    const msg=await page.evaluate(()=>window.__confirms[0]);
    assert.match(msg,/по 2 счетам/);assert.match(msg,/Защита от повтора: 1/);assert.doesNotMatch(msg,/уже напоминали/);
    await page.evaluate(()=>window.__reply(false));assert.equal(requests.filter(x=>x[1]==='POST').length,0);
    await bulk.click();await page.waitForFunction(()=>window.__confirms.length===2);
    assert.equal(requests.filter(x=>x[1]==='POST').length,0);
    await page.evaluate(()=>window.__reply(true));
    const toast=page.locator('#toast.show .toast-msg');
    await toast.getByText('Отправка подтверждена: 1',{exact:false}).waitFor();
    assert.equal(requests.filter(x=>x[1]==='POST').length,1);
    await screen.getByText('Напомнить об оплате по забытым счетам',{exact:false}).waitFor();
    preview={ok:true,will_send:0,protected_today:2,reminded_today:2};
    await bulk.click();await toast.getByText('Защита от повтора',{exact:false}).waitFor();
    assert.equal(requests.filter(x=>x[1]==='POST').length,1);assert.equal(await page.evaluate(()=>window.__confirms.length),2);
    await page.evaluate(()=>window.__nativeBack());await page.locator('#s-sales.show').waitFor();
    await page.locator('#s-sales.show .ui-stat').first().click();await bulk.waitFor();
    preview={ok:true,will_send:1,protected_today:1,reminded_today:1};fail=true;
    await bulk.click();await page.waitForFunction(()=>window.__confirms.length===3);await page.evaluate(()=>window.__reply(true));await toast.waitFor();
    await page.waitForFunction(()=>document.querySelector('#toast .toast-msg')?.textContent.includes('Синтетический отказ')||document.querySelector('#toast .toast-msg')?.textContent.includes('Результат не подтверждён')||document.querySelector('#toast .toast-msg')?.textContent.includes('Напоминания не ушли'));
    assert.equal(requests.filter(x=>x[1]==='POST').length,2);
    fail=false;previewFail=true;await bulk.click();
    await page.waitForFunction(()=>document.querySelector('#toast .toast-msg')?.textContent.includes('Синтетический предварительный отказ')||document.querySelector('#toast .toast-msg')?.textContent.includes('Не удалось посчитать счета'));
    assert.equal(await page.evaluate(()=>window.__confirms.length),3);
    assert.equal(requests.filter(x=>x[1]==='POST').length,2);
    previewFail=false;preview={ok:true,will_send:0,protected_today:0,reminded_today:0};
    await page.locator('#toast .toast-x').click();
    await bulk.click();await toast.getByText('Напоминать не о чем',{exact:false}).waitFor();
    assert.equal(await page.evaluate(()=>window.__confirms.length),3);
    const single=screen.locator('button[data-oid="1"][onclick="spOrdRemindPayment(1,this)"]');
    await single.click();await page.waitForFunction(()=>window.__confirms.length===4);assert.equal(await single.isDisabled(),true);await page.evaluate(()=>spOrdRemindPayment(1,document.querySelector('button[data-oid="1"][onclick="spOrdRemindPayment(1,this)"]')));assert.equal(await page.evaluate(()=>window.__confirms.length),4);
    await page.evaluate(()=>window.__reply(false));assert.equal(requests.filter(x=>x[1]==='POST').length,2);
    await single.click();await page.waitForFunction(()=>window.__confirms.length===5);
    await page.evaluate(()=>{window.__oldReminderNode=document.querySelector('#s-salesorders.show button[data-oid="1"]');push('s-sales');back()});
    assert.equal(await page.evaluate(()=>window.__oldReminderNode===document.querySelector('#s-salesorders.show button[data-oid="1"]')),true);
    await page.evaluate(()=>window.__reply(true));
    await page.waitForFunction(()=>!document.querySelector('#s-salesorders.show button[data-oid="1"]')?.disabled);
    assert.equal(requests.filter(x=>x[1]==='POST').length,2);
    await single.click();await page.waitForFunction(()=>window.__confirms.length===6);
    await page.evaluate(()=>window.__reply(true));await toast.getByText('Отправка подтверждена',{exact:true}).waitFor();
    assert.equal(requests.filter(x=>x[0].includes('/order/1/')&&x[1]==='POST').length,1);assert.equal(await single.isDisabled(),true);
    // Real inbox tile, explicit synthetic read-state and confirmation. The normal
    // mark-read POST is intercepted as well and never reaches Telegram.
    await page.evaluate(()=>goTab('more'));await page.locator('#moreSearch').fill('Входящие');
    await page.locator('.mgmt-tile[onclick="openInbox(_ibWaitingCount > 0)"]').first().click();
    await page.locator('#s-inbox.show .ib-row').first().click();
    const thread=page.locator('#s-inboxthread.show');await thread.getByText('Защита не проверена',{exact:false}).waitFor();
    assert.equal(await thread.locator('#ibPayRemind').count(),0);
    readState='protected';await page.evaluate(()=>refreshInboxThread());await thread.getByText('Защита от повтора',{exact:false}).waitFor();
    assert.equal(await thread.locator('#ibPayRemind').count(),0);
    readState='clear';await page.evaluate(()=>refreshInboxThread());const pay=thread.locator('#ibPayRemind');await pay.waitFor();
    const beforePosts=requests.filter(x=>x[1]==='POST').length;
    await pay.click();await page.waitForFunction(()=>window.__confirms.length===7);assert.equal(await pay.isDisabled(),true);await page.waitForTimeout(1400);assert.equal(await pay.isDisabled(),true);assert.equal(await pay.getAttribute('data-waiting'),null);
    await page.evaluate(()=>inboxRemindPayment(1));assert.equal(await page.evaluate(()=>window.__confirms.length),7);
    await page.evaluate(()=>window.__reply(false));await page.waitForFunction(()=>{const el=document.querySelector('#s-inboxthread.show #ibPayRemind');return el&&!el.disabled&&!el.closest('[aria-disabled=true]')});assert.equal(await pay.evaluate(el=>el.disabled),false);
    assert.equal(requests.filter(x=>x[1]==='POST').length,beforePosts);
    await pay.click();await page.waitForFunction(()=>window.__confirms.length===8);
    await page.evaluate(()=>{window.__oldReminderNode=document.querySelector('#s-inboxthread.show #ibPayRemind');push('s-inbox');back()});
    assert.equal(await page.evaluate(()=>window.__oldReminderNode===document.querySelector('#s-inboxthread.show #ibPayRemind')),true);
    await page.evaluate(()=>window.__reply(true));await page.waitForFunction(()=>document.querySelector('#s-inboxthread.show #ibPayRemind')?.disabled===false);
    assert.equal(requests.filter(x=>x[1]==='POST').length,beforePosts);
    await pay.click();await page.waitForFunction(()=>window.__confirms.length===9);
    await page.evaluate(()=>window.__nativeBack());await page.locator('#s-inbox.show').waitFor();await page.evaluate(()=>window.__reply(true));
    assert.equal(requests.filter(x=>x[1]==='POST').length,beforePosts);
    await page.locator('#s-inbox.show .ib-row').first().click();await pay.waitFor();
    singleUnknown=true;delayedReceipt=true;await pay.click();await page.waitForFunction(()=>window.__confirms.length===10);
    await page.evaluate(()=>window.__reply(true));
    for(let i=0;i<100&&!releaseReceipt;i++)await new Promise(r=>setTimeout(r,20));
    assert.ok(releaseReceipt);assert.equal(requests.filter(x=>x[1]==='POST').length,beforePosts+1);
    await page.evaluate(()=>{window.__oldReminderNode=document.querySelector('#s-inboxthread.show #ibPayRemind');push('s-inbox');back()});
    assert.equal(await page.evaluate(()=>window.__oldReminderNode===document.querySelector('#s-inboxthread.show #ibPayRemind')),true);
    releaseReceipt();await page.waitForFunction(()=>document.getElementById('ibPayRemind')?.textContent==='Обновите данные');
    assert.equal(await pay.innerText(),'Обновите данные');assert.equal(await pay.isDisabled(),true);await page.waitForTimeout(1400);assert.equal(await pay.innerText(),'Обновите данные');assert.equal(await pay.isDisabled(),true);
    await page.evaluate(()=>inboxRemindPayment(1));assert.equal(requests.filter(x=>x[1]==='POST').length,beforePosts+1);
    // A lost receipt leaves a server guard; refreshing a protected invoice
    // must not present another send button.
    singleUnknown=false;readState='protected';await page.evaluate(()=>refreshInboxThread());
    await thread.getByText('Защита от повтора',{exact:false}).waitFor();
    assert.equal(await pay.count(),0);assert.equal(requests.filter(x=>x[1]==='POST').length,beforePosts+1);
    // Receipt settles before user returns: retained hidden node must not show a stale spinner.
    readState='clear';await page.evaluate(()=>refreshInboxThread());await pay.waitFor();
    singleUnknown=true;delayedReceipt=true;releaseReceipt=null;await pay.click();
    await page.waitForFunction(()=>window.__confirms.length===11);await page.evaluate(()=>window.__reply(true));
    for(let i=0;i<100&&!releaseReceipt;i++)await new Promise(r=>setTimeout(r,20));
    assert.ok(releaseReceipt);assert.equal(requests.filter(x=>x[1]==='POST').length,beforePosts+2);
    await page.evaluate(()=>{window.__oldReminderNode=document.querySelector('#s-inboxthread.show #ibPayRemind');push('s-inbox')});
    releaseReceipt();await page.waitForFunction(()=>window.__oldReminderNode.textContent==='Обновите данные');
    await page.evaluate(()=>back());await pay.waitFor();
    assert.equal(await page.evaluate(()=>window.__oldReminderNode===document.querySelector('#s-inboxthread.show #ibPayRemind')),true);
    assert.equal(await pay.innerText(),'Обновите данные');assert.equal(await pay.isDisabled(),true);
    await page.evaluate(()=>inboxRemindPayment(1));assert.equal(requests.filter(x=>x[1]==='POST').length,beforePosts+2);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
    assert.deepEqual(errors,[]);
    console.log('PASS receipt',mode,width);await browser.close();browser=null;
  }
}
}finally{await browser?.close();rmSync(fixtureDir,{recursive:true,force:true});}
