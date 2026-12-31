import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const baseline=process.argv.includes('--baseline');
const output=fs.mkdtempSync(path.join(os.tmpdir(),'infragram-accounts-list-'));
const account=(id, first_name)=>({id,first_name,is_active:true,acc_status:'active',trust_score:85});
const list=(accounts,total=accounts.length,has_more=false,offset=0)=>({accounts,stats:{total:100,by_stage:{}},page:{offset,limit:100,filtered_total:total,has_more}});
const hold=()=>{let ready,release;const requested=new Promise(r=>{ready=r;});const gate=new Promise(r=>{release=r;});return {ready,release,requested,gate};};
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const [width,color] of [[320,'dark'],[390,'light']]){
    const page=await browser.newPage({viewport:{width,height:720},serviceWorkers:'block'});
    page.setDefaultTimeout(9000);
    const errors=[], reads=[], writes=[];
    const old=hold(), olderPage=hold(), pageFail=hold(), endPage=hold();
    let slowFirst=true, midCalls=0, refreshFails=false, receiptFirst=0, receiptNext=0;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const request=route.request(), url=new URL(request.url()), p=url.pathname;
      if(url.hostname!=='acc-list.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
      if(p==='/api/miniapp/accounts'){
        if(request.method()!=='GET')writes.push(p);
        const q=url.searchParams.get('q')||'', n=Number(url.searchParams.get('offset'));
        reads.push([q,n]);
        if(q==='старый'&&slowFirst){slowFirst=false;old.ready();await old.gate;
          return route.fulfill({json:list([account(49,'Устаревшая строка')])});}
        if(q==='новый') {
          if(refreshFails)return route.fulfill({status:500,json:{error:'offline'}});
          return route.fulfill({json:list([account(20,'Актуальный аккаунт')],2,true)});
        }
        if(q==='средний'&&n===2 && midCalls++===0){
          pageFail.ready();await pageFail.gate;
          return route.fulfill({status:500,json:{error:'offline'}});
        }
        if(q==='конец'&&n===1){endPage.ready();await endPage.gate;
          return route.fulfill({json:list([account(73,'Последний аккаунт')],2,false,1)});}
        if(q==='конец')return route.fulfill({json:list([account(72,'Первый из двух')],2,true)});
        if(q==='средний'&&n===2)return route.fulfill({json:list([account(32,'Вторая строка'),account(33,'Третья строка')],6,true,2)});
        if(q==='средний'&&n===4){olderPage.ready();await olderPage.gate;
          return route.fulfill({json:list([account(34,'Устаревшая страница')],6,true,4)});}
        if(q==='средний')return route.fulfill({json:list([account(31,'Первая строка'),account(32,'Вторая строка')],6,true)});
        if(q==='без метаданных')return route.fulfill({json:{accounts:[]}});
        if(q==='ложная пустота')return route.fulfill({json:list([],10,false)});
        if(q==='квитанция'){
          if(n===0 && receiptFirst++===0)return route.fulfill({json:{accounts:[account(81,'Непроверенная строка')]}});
          if(n===0)return route.fulfill({json:list([account(82,'Подтверждённая строка')],2,true)});
          if(receiptNext++===0)return route.fulfill({json:list([account(83,'Неверное смещение')],2,false,0)});
          if(receiptNext===2)return route.fulfill({json:{...list([account(84,'Неизвестный остаток')],2,false,n),page:{offset:n,limit:100,filtered_total:2,has_more:'false'}}});
          if(receiptNext===3)return route.fulfill({json:list([account(86,'Ложное завершение')],3,false,n)});
          return route.fulfill({json:list([account(85,'Подтверждённая вторая')],2,false,n)});
        }
        if(q==='пусто')return route.fulfill({json:list([])});
        if(q==='сбой')return route.fulfill({status:500,json:{error:'offline'}});
        return route.fulfill({json:list([account(1,'Начальный аккаунт'),
          {...account(2,'Не оценён'),trust_score:null}, {...account(3,'Нулевой траст'),trust_score:0}],4,true)});
      }
      if(p==='/api/miniapp/account/2'){
        return route.fulfill({json:{account:{...account(2,'Не оценён'),trust_score:null},recent_ops:[]}});
      }
      if(p.startsWith('/api/'))return route.fulfill({json:{ok:true,items:[],total:0}});
      const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(colorScheme=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme,
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },color);
    await page.goto('http://acc-list.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>goTab('accounts'));
    const rows=page.locator('#accList');
    const pager=page.locator('#accLoadMore');
    const input=page.locator('#accSearch');
    await rows.getByText('Начальный аккаунт',{exact:true}).waitFor();
    if(!baseline){
      const unknown=rows.locator('[data-acc-id="2"]');
      await unknown.getByText('Нет оценки доверия',{exact:true}).waitFor();
      assert.equal(await unknown.locator('.acc-trust-fill').count(),0);
      const zero=rows.locator('[data-acc-id="3"]');
      await zero.getByText('0%',{exact:true}).waitFor();
      assert.equal(await zero.locator('.acc-trust-fill').evaluate(el=>el.style.width),'0%');
      await unknown.getByText('Не оценён',{exact:true}).click();
      const details=page.locator('#s-accdetail summary').filter({hasText:'Данные и возможности'});
      await details.click();
      await page.locator('#s-accdetail').getByText('Нет оценки',{exact:true}).waitFor();
      await page.evaluate(()=>{back();});
    }
    await input.fill('старый');
    if(!baseline)assert.equal(await rows.getByText('Начальный аккаунт',{exact:true}).count(),0);
    await old.requested;
    await input.fill('новый');
    await rows.getByText('Актуальный аккаунт',{exact:true}).waitFor();
    const loaded = page.waitForResponse(r=>decodeURIComponent(r.url()).includes('q=старый'));
    old.release();
    await loaded;
    await page.waitForFunction(()=>document.getElementById('accList').getAttribute('aria-busy')!=='true');
    if(baseline) {
      await rows.getByText('Устаревшая строка',{exact:true}).waitFor();
      console.log(JSON.stringify({width, staleApplied:true, base:'3d1d463'}));
      await page.close();
      continue;
    }
    assert.equal(await rows.getByText('Актуальный аккаунт',{exact:true}).count(),1);
    assert.equal(await rows.getByText('Устаревшая строка',{exact:true}).count(),0);
    refreshFails=true;
    await page.evaluate(()=>reloadAccounts());
    await page.getByText(/Не удалось обновить список. Показаны предыдущие данные/).waitFor();
    assert.equal(await rows.getByText('Актуальный аккаунт',{exact:true}).count(),1);
    assert.equal(await pager.getByRole('button').count(),0);
    refreshFails=false;
    await page.getByRole('button',{name:'Повторить обновление'}).click();
    await pager.getByRole('button',{name:/Загрузить ещё/}).waitFor();

    await input.fill('средний');
    await rows.getByText('Первая строка',{exact:true}).waitFor();
    let next=pager.getByRole('button',{name:/Загрузить ещё/});
    assert.ok((await next.boundingBox()).height>=44);
    await next.focus();
    await next.press('Enter');
    await pageFail.requested;
    const loading=pager.getByRole('status');
    await loading.getByText('Загружаем следующую страницу…',{exact:true}).waitFor();
    assert.equal(await loading.evaluate(e=>e===document.activeElement),true,'loading owns keyboard focus');
    pageFail.release();
    const retry=pager.getByRole('button',{name:'Повторить загрузку страницы'});
    await retry.waitFor();
    assert.equal(await retry.evaluate(e=>e===document.activeElement),true,'retry has keyboard focus');
    await retry.press('Enter');
    await rows.getByText('Третья строка',{exact:true}).waitFor();
    assert.equal(await rows.getByText('Вторая строка',{exact:true}).count(),1);
    const more=pager.getByRole('button',{name:/показано 3 из 6/});
    await more.waitFor();
    assert.equal(await more.evaluate(e=>e===document.activeElement),true);
    await more.press('Enter');
    await olderPage.requested;
    await input.fill('пусто');
    await rows.getByText('Ничего не найдено',{exact:true}).waitFor();
    const oldPageRead=page.waitForResponse(r=>decodeURIComponent(r.url()).includes('q=средний') && r.url().includes('offset=4'));
    olderPage.release();
    await oldPageRead;
    await rows.getByText('Ничего не найдено',{exact:true}).waitFor();
    assert.equal(await rows.getByText('Устаревшая страница',{exact:true}).count(),0);
    assert.equal(await input.isVisible(),true);
    assert.equal(await pager.getByRole('button').count(),0);
    await input.fill('конец');
    await rows.getByText('Первый из двух',{exact:true}).waitFor();
    const ending=pager.getByRole('button',{name:/Загрузить ещё/});
    await ending.focus();await ending.press('Enter');
    await endPage.requested;await input.focus();endPage.release();
    await rows.getByText('Последний аккаунт',{exact:true}).waitFor();
    assert.equal(await input.evaluate(e=>e===document.activeElement),true,'completion does not steal focus');
    await page.evaluate(()=>reloadAccounts());
    const finalPager=pager.getByRole('button',{name:/Загрузить ещё/});
    await finalPager.focus();await finalPager.press('Enter');
    const complete=pager.getByRole('status').getByText('Все аккаунты по фильтру загружены.',{exact:true});
    await complete.waitFor();
    assert.equal(await complete.evaluate(e=>e===document.activeElement),true,'last page announces completion');
    await input.fill('без метаданных');
    await page.getByText(/^Список недоступен:/).waitFor();
    assert.equal(await rows.getByText('Ничего не найдено',{exact:true}).count(),0);
    await input.fill('ложная пустота');
    await page.getByText(/^Список недоступен:/).waitFor();
    assert.equal(await rows.getByText('Ничего не найдено',{exact:true}).count(),0);
    await input.fill('квитанция');
    await page.getByText(/^Список недоступен:/).waitFor();
    assert.equal(await rows.getByText('Непроверенная строка',{exact:true}).count(),0);
    await page.getByRole('button',{name:'Повторить обновление'}).click();
    await rows.getByText('Подтверждённая строка',{exact:true}).waitFor();
    await pager.getByRole('button',{name:/Загрузить ещё/}).click();
    await retry.waitFor();
    assert.equal(await rows.getByText('Неверное смещение',{exact:true}).count(),0);
    assert.equal(await rows.getByText('Подтверждённая строка',{exact:true}).count(),1);
    await retry.click();
    await retry.waitFor();
    assert.equal(await rows.getByText('Неизвестный остаток',{exact:true}).count(),0);
    await retry.click();
    await retry.waitFor();
    assert.equal(await rows.getByText('Ложное завершение',{exact:true}).count(),0);
    await retry.click();
    await rows.getByText('Подтверждённая вторая',{exact:true}).waitFor();
    assert.deepEqual(reads.filter(([q])=>q==='квитанция').map(([,off])=>off),[0,0,1,1,1,1]);
    await input.fill('сбой');
    await page.getByText(/^Список недоступен:/).waitFor();
    assert.equal(await rows.locator('.acc-row').count(),0);
    assert.equal(await input.isVisible(),true);
    assert.deepEqual(reads.filter(([q])=>q==='средний').map(([,offset])=>offset),[0,2,2,4]);
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width, staleApplied:false, replayOffsets:[0,2,2,4], minPagerHeight:44}));
    await page.close();
  }
}finally{
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
