import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-cloud-catalog-'));
const root = process.env.CLOUD_SOURCE || 'mini_app';
const baseline = Boolean(process.env.CLOUD_SOURCE);
const shots = process.env.CLOUD_SHOTS;
if (shots) fs.mkdirSync(shots,{recursive:true});
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])', root, output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [320,390,1280].flatMap(w=>['dark','light'].map(t=>[w,t]))) {
    const page = await browser.newPage({viewport:{width,height:846},serviceWorkers:'block'});
    const pageErrors=[];
    page.on('pageerror',e=>pageErrors.push(e.message));
    page.setDefaultTimeout(9000);
    const latest = Array.from({length:240},(_,i)=>({id:300-i,name:i===0?'Первый отчёт.pdf':`Отчёт ${i}.pdf`,
      size_bytes:8000000,min_replicas:i===1?0:i===2?null:3}));
    const old = {id:45,name:'<img onerror=fixture> '+ 'Название'.repeat(14) + ' Моя-смета.pdf',size_bytes:8000000,min_replicas:3};
    const queries=[];
    let failSearch = true, fileReads=0, deleteCalls=0, releaseLate;
    await page.route('**/*', async r=>{
      const req=r.request(), u=new URL(req.url()), p=u.pathname;
      if (u.hostname !== 'cloud-catalog.test') return r.abort();
      if (p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
      if (p==='/api/miniapp/auth') return r.fulfill({json:{token:'synthetic-cloud',user_id:1}});
      if (p.endsWith('/cloud/status')) return r.fulfill({json:{access:true,used_bytes:8000000,limit_bytes:950000000,max_upload_bytes:80000000}});
      if (p.endsWith('/cloud/files')) {
        const limit=Number(u.searchParams.get('limit')), offset=Number(u.searchParams.get('offset'));
        let files=[...latest,old];
        if (req.method()==='POST') {
          const body=req.postDataJSON();
          assert.equal(u.searchParams.has('name'),false);
          queries.push(body.name);
          if (body.name==='старый-запрос') await new Promise(resolve=>{ releaseLate=resolve; });
          if (body.name==='Моя-смета' && failSearch) {
            failSearch=false; return r.fulfill({status:503,json:{error:'fixture'}});
          }
          files=files.filter(f=>f.name.toLowerCase().includes(body.name.toLowerCase()));
        }
        return r.fulfill({json:{files:files.slice(offset,offset+limit),total:files.length,target_replicas:3,
          page:{has_more:offset+limit<files.length}}});
      }
      if (p.endsWith('/cloud/file/300/download') || p.endsWith('/cloud/file/45/download')) {
        fileReads++; return r.fulfill({body:'synthetic',contentType:'application/pdf'});
      }
      if (p.endsWith('/delete')) deleteCalls++;
      if (p.startsWith('/api/')) return r.fulfill({json:{ok:true}});
      const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if (!file.startsWith(output+path.sep)||!fs.existsSync(file)) return r.fulfill({status:404});
      return r.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(color=>{
      if (window.top !== window.self) return;
      const noop=()=>{};
      const wa={initData:'fixture',initDataUnsafe:{user:{id:1,first_name:'Local'}},platform:'android',version:'8.0',
        colorScheme:color,themeParams:{},ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,
        setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop},showConfirm:(msg,callback)=>window.fixtureConfirm={msg,callback}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      window.__lzNoIdle=true;
      localStorage.setItem('infragram_session_token','synthetic-cloud');
    }, theme);
    await page.goto('http://cloud-catalog.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>openCloud());
    const box=page.locator('#cloudFiles');
    await box.getByText('Первый отчёт.pdf',{exact:false}).first().waitFor();
    if (shots) await page.screenshot({path:path.join(shots,`${baseline?'before':'after'}-${width}-${theme}.png`)});
    if (baseline) {
      assert.equal(await box.locator('[onclick^="cloudOpenFile"]').count(),200);
      await box.getByText('Первый отчёт.pdf',{exact:true}).click();
      await page.locator('#vmediaOverlay').getByText('Первый отчёт.pdf',{exact:true}).waitFor();
      assert.equal(fileReads,1);
      assert.equal(await box.getByRole('search').count(),0);
    } else {
      assert.equal(await box.locator('[data-files] > button').count(),20);
      await box.getByText('Часть файла недоступна',{exact:false}).waitFor();
      await box.getByText('Копии не проверены',{exact:false}).waitFor();
      await box.getByRole('button',{name:'Следующая'}).click();
      await box.getByText('21–40 из 241',{exact:true}).waitFor();
      assert.match(await page.locator(':focus').innerText(),/Отчёт 20/);
      await box.getByRole('button',{name:'Предыдущая'}).click();
      await box.getByText('1–20 из 241',{exact:true}).waitFor();
      const field=box.getByRole('searchbox',{name:'Имя файла'});
      await field.fill('Моя-смета');
      assert.deepEqual(queries,[]);
      await field.press('Enter');
      await box.getByText('Не удалось загрузить список.',{exact:true}).waitFor();
      assert.equal(await field.inputValue(),'Моя-смета');
      await box.getByRole('button',{name:'Повторить'}).click();
      await box.getByText('1–1 из 1',{exact:true}).waitFor();
      const target=box.getByRole('button',{name:/Моя-смета.pdf/});
      await target.focus();
      await target.press('Enter');
      const card=box.getByRole('region',{name:'Карточка файла'});
      await card.getByRole('heading',{name:/Моя-смета.pdf/}).waitFor();
      assert.equal(await card.locator('img').count(),0);
      assert.equal(await page.locator(':focus').evaluate(x=>x.tagName),'H3');
      assert.equal(fileReads,0);
      const overflow=await card.evaluate(x=>x.scrollWidth>x.clientWidth+1);
      assert.equal(overflow,false);
      if (shots) await page.screenshot({path:path.join(shots,`card-${width}-${theme}.png`)});
      await card.getByRole('button',{name:'Удалить…'}).click();
      await page.waitForFunction(()=>Boolean(window.fixtureConfirm));
      assert.match(await page.evaluate(()=>window.fixtureConfirm.msg),/Удалить безвозвратно/);
      await page.evaluate(()=>window.fixtureConfirm.callback(false));
      assert.equal(deleteCalls,0);
      await card.getByRole('button',{name:'К списку'}).click();
      assert.match(await page.locator(':focus').innerText(),/Моя-смета.pdf/);
      await field.fill('нет-совпадений');
      await field.press('Enter');
      await box.getByText('По этому имени ничего не найдено.',{exact:true}).waitFor();
      await box.getByRole('button',{name:'Сбросить поиск'}).click();
      await box.getByText('1–20 из 241',{exact:true}).waitFor();
      assert.deepEqual(queries,['Моя-смета','Моя-смета','нет-совпадений']);
      await field.fill('старый-запрос');
      await field.press('Enter');
      await box.getByText('Загружаю список…',{exact:true}).waitFor();
      while (!releaseLate) await new Promise(resolve=>setTimeout(resolve,10));
      await field.fill('Моя-смета');
      await box.getByRole('button',{name:'Найти',exact:true}).click();
      await box.getByText('1–1 из 1',{exact:true}).waitFor();
      const oldResponse=page.waitForResponse(r=>r.request().method()==='POST' &&
        r.request().postDataJSON()?.name==='старый-запрос');
      releaseLate();
      await oldResponse;
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      assert.equal(await box.getByText('1–1 из 1',{exact:true}).count(),1);
    }
    assert.deepEqual(pageErrors,[]);
    console.log(width,theme,`rows=${baseline?200:20} bodyReads=${fileReads} verified`);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
