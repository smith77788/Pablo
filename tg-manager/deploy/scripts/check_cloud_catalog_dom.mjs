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
// Минута тишины 8 кГц: настоящий файл, который Chromium проигрывает и перематывает.
const wav=Buffer.alloc(44+480000,128);
wav.write('RIFF',0); wav.writeUInt32LE(36+480000,4); wav.write('WAVEfmt ',8); wav.writeUInt32LE(16,16);
wav.writeUInt16LE(1,20); wav.writeUInt16LE(1,22); wav.writeUInt32LE(8000,24); wav.writeUInt32LE(8000,28);
wav.writeUInt16LE(1,32); wav.writeUInt16LE(8,34); wav.write('data',36); wav.writeUInt32LE(480000,40);
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])', root, output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of (process.env.CLOUD_WIDTHS||'320,390,1280').split(',').map(Number).flatMap(w=>['dark','light'].map(t=>[w,t]))) {
    const page = await browser.newPage({viewport:{width,height:846},deviceScaleFactor:shots?2:1,serviceWorkers:'block'});
    const pageErrors=[];
    page.on('pageerror',e=>pageErrors.push(e.message));
    page.setDefaultTimeout(9000);
    const latest = Array.from({length:240},(_,i)=>({id:300-i,name:i===0?'Первый отчёт.pdf':`Отчёт ${i}.pdf`,
      size_bytes:8000000,min_replicas:i===1?0:i===2?null:3}));
    const old = {id:45,name:'<img onerror=fixture> '+ 'Название'.repeat(14) + ' Моя-смета.pdf',size_bytes:8000000,min_replicas:3};
    const queries=[];
    const actions=[], uploads=[], parts=[], finishes=[], ranges=[];
    let partFails=1, unfinished=[], tickets=0, goodTicket='';
    let folders=[{id:7,name:'Договоры и очень длинное имя папки для узкого экрана',files:2}];
    let failSearch = true, fileReads=0, deleteCalls=0, releaseLate;
    await page.route('**/*', async r=>{
      const req=r.request(), u=new URL(req.url()), p=u.pathname;
      if (u.hostname !== 'cloud-catalog.test') return r.abort();
      if (p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
      if (p==='/api/miniapp/auth') return r.fulfill({json:{token:'synthetic-cloud',user_id:1}});
      if (p.endsWith('/cloud/status')) return r.fulfill({json:{access:true,used_bytes:8000000,limit_bytes:950000000,max_upload_bytes:80000000,part_bytes:1000,max_parted_bytes:3000}});
      if (p.endsWith('/cloud/folders')) {
        if (req.method()==='POST') { const made={id:8,name:req.postDataJSON().name,files:0}; folders=[...folders,made]; return r.fulfill({json:{folder:made}}); }
        return r.fulfill({json:{folders,files:241,favorites:1,trash:1,trash_bytes:5000000,trash_days:30,uploads:unfinished}});
      }
      if (p.endsWith('/cloud/files/action')) {
        const body=req.postDataJSON(); actions.push(body);
        return r.fulfill({json:body.action==='empty_trash'?{deleted:1,left:0}:{changed:body.ids.length}});
      }
      if (p.endsWith('/cloud/uploads')) {
        const b=req.postDataJSON(); assert.equal(b.size,2500); assert.match(b.key,/^big\.bin\|2500\|/);
        return r.fulfill({json:{id:77,part_size:1000,parts:3,received:[0]}});
      }
      if (/uploads\/77\/parts\//.test(p)) {
        parts.push(p.split('/').at(-1));
        if (partFails-->0) return r.fulfill({status:503,json:{error:'сбой'}});
        return r.fulfill({json:{received:1}});
      }
      if (p.endsWith('/uploads/77/finish')) { finishes.push(req.postDataJSON()); return r.fulfill({json:{file:{id:77}}}); }
      if (p.endsWith('/uploads/78/cancel')) { unfinished=[]; return r.fulfill({json:{cancelled:true}}); }
      if (p.endsWith('/url_ticket')) { goodTicket='t'+(++tickets); return r.fulfill({json:{ticket:goodTicket}}); }
      if (p.endsWith('/cloud/file/600/download')) {
        if (u.searchParams.get('ticket')!==goodTicket) return r.fulfill({status:401,json:{}});
        const range=req.headers()['range']||'bytes=0-', from=Number(/bytes=(\d+)/.exec(range)[1]);
        ranges.push(from);
        // Сервер отдаёт не больше куска: перемотка обязана прийти новым запросом.
        const body=wav.subarray(from,from+120000);
        return r.fulfill({status:206,body,headers:{'Content-Type':'audio/wav','Accept-Ranges':'bytes',
          'Content-Range':`bytes ${from}-${from+body.length-1}/${wav.length}`}});
      }
      if (p.endsWith('/cloud/upload')) {
        uploads.push(req.postData()||'');
        return r.fulfill({json:uploads.length===2?{duplicate:true,file:{id:1,name:'Старый.txt',folder_name:'Договоры',restored:true}}:{file:{id:2}}});
      }
      if (p.endsWith('/cloud/files') && (u.searchParams.has('view')||u.searchParams.has('folder'))) {
        const files=u.searchParams.get('view')==='favorites'
          ? [{id:600,name:'Запись.wav',size_bytes:480044,min_replicas:3,is_favorite:true}] : u.searchParams.get('view')==='trash'
          ? [{id:500,name:'Выброшенный.pdf',size_bytes:5000000,min_replicas:3,trashed_at:new Date(Date.now()-864e5*3).toISOString()}] : [];
        return r.fulfill({json:{files,total:files.length,target_replicas:3,page:{has_more:false}}});
      }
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
      assert.equal(await box.locator('[data-file]').count(),20);
      await box.getByText('Часть файла недоступна',{exact:false}).waitFor();
      await box.getByText('Копии не проверены',{exact:false}).waitFor();
      await box.getByRole('button',{name:'Следующая'}).click();
      await box.getByText('21–40 из 241',{exact:true}).waitFor();
      assert.match(await page.locator(':focus').innerText(),/Отчёт 20|Отчёт 19/);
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
      // Навсегда стирает только корзина.
      assert.equal(await card.getByRole('button',{name:/Удалить/}).count(),0);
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
    if (!baseline) {
      const noOverflow=async()=>assert.equal(await box.evaluate(x=>x.scrollWidth>x.clientWidth+1),false);
      const snap=async n=>{ if (shots) await page.screenshot({path:path.join(shots,`${n}-${width}-${theme}.png`)}); };
      await box.getByRole('button',{name:'Сбросить поиск'}).click();
      await box.getByText('1–20 из 241',{exact:true}).waitFor();
      await box.getByRole('button',{name:/Договоры и очень/}).waitFor();
      await noOverflow();
      await box.getByRole('button',{name:'Выбрать несколько'}).click();
      assert.equal(await box.getByRole('button',{name:'В корзину'}).isDisabled(),true);
      await box.locator('[data-file]').nth(0).click();
      await box.locator('[data-file]').nth(1).click();
      await box.getByText('Выбрано: 2',{exact:true}).waitFor();
      await noOverflow(); await snap('select');
      await box.getByRole('button',{name:'В корзину'}).click();
      await box.getByRole('button',{name:'Выбрать несколько'}).waitFor();
      assert.deepEqual(actions.at(-1),{action:'trash',ids:[300,299]});
      await box.locator('[data-file]').nth(0).click();
      await card0().getByRole('button',{name:'В папку'}).click();
      await noOverflow();
      await card0().getByRole('button',{name:/Договоры и очень/}).click();
      await box.getByRole('button',{name:'Выбрать несколько'}).waitFor();
      assert.deepEqual(actions.at(-1),{action:'move',ids:[300],folder_id:7});
      await box.getByRole('button',{name:/Корзина/}).click();
      await box.getByText('сотрётся через 27 дн.',{exact:false}).waitFor();
      await noOverflow(); await snap('trash');
      await box.locator('[data-file]').click();
      await card0().getByRole('button',{name:'Удалить навсегда…'}).click();
      await page.waitForFunction(()=>Boolean(window.fixtureConfirm));
      assert.match(await page.evaluate(()=>window.fixtureConfirm.msg),/Удалить безвозвратно/);
      await page.evaluate(()=>window.fixtureConfirm.callback(false));
      assert.equal(deleteCalls,0);
      await card0().getByRole('button',{name:'Восстановить'}).click();
      await box.getByRole('button',{name:'Очистить корзину…'}).waitFor();
      assert.deepEqual(actions.at(-1),{action:'restore',ids:[500]});
      await box.getByRole('button',{name:'Очистить корзину…'}).click();
      await page.evaluate(()=>window.fixtureConfirm.callback(true));
      await page.getByText('Корзина пуста, стёрто: 1').waitFor();
      assert.deepEqual(actions.at(-1),{action:'empty_trash'});
      await box.getByRole('button',{name:/Договоры и очень/}).click();
      await box.getByText('В этой папке пока нет файлов.',{exact:true}).waitFor();
      await noOverflow(); await snap('folder');
      const file=n=>({name:n,mimeType:'text/plain',buffer:Buffer.from(n)});
      await page.locator('#cloudFileInput').setInputFiles([file('one.txt'),file('two.txt'),{...file('zero.txt'),buffer:Buffer.alloc(0)}]);
      await page.getByText('Такой файл уже есть: «Старый.txt», папка «Договоры» — вернул из корзины',{exact:false}).waitFor();
      await page.getByText('«zero.txt» — файл пустой',{exact:false}).waitFor();
      assert.equal(uploads.length,2);
      assert.match(uploads[0],/name="folder_id"\r\n\r\n7/);
      // Большой файл: уже принятая часть не шлётся, сбой сервера повторяется сам.
      await page.locator('#cloudFileInput').setInputFiles([{name:'big.bin',mimeType:'x/y',buffer:Buffer.alloc(2500,1)},
        {name:'huge.bin',mimeType:'x/y',buffer:Buffer.alloc(3001,1)}]);
      await page.getByText('«huge.bin» — 2,9 КБ, больше предела 2,9 КБ',{exact:false}).waitFor();
      assert.deepEqual(parts,['1','1','2']);
      assert.deepEqual(finishes,[{folder_id:7}]);
      assert.equal(uploads.length,2);
      unfinished=[{id:78,name:'Очень длинное имя недогруженного фильма.mp4',size_bytes:1000,received_bytes:405}];
      await box.getByRole('button',{name:/Избранное/}).click();
      await box.getByText('· 40% из',{exact:false}).waitFor();
      await noOverflow(); await snap('unfinished');
      await box.getByRole('button',{name:'Отменить загрузку'}).click();
      await page.evaluate(()=>window.fixtureConfirm.callback(true));
      await page.getByText('Загрузка отменена',{exact:true}).waitFor();
      assert.equal(await box.getByText('· 40% из',{exact:false}).count(),0);
      // Проигрыватель: перемотка без скачивания целиком и после истёкшего пропуска.
      await box.locator('[data-file="600"]').click();
      await card0().getByRole('button',{name:'Предпросмотр'}).click();
      const audio=page.locator('#vmediaOverlay audio');
      await page.waitForFunction(()=>document.querySelector('#vmediaOverlay audio')?.duration>59);
      goodTicket='expired';
      await audio.evaluate(a=>{ a.pause(); a.currentTime=50; });
      await page.waitForFunction(()=>{ const a=document.querySelector('#vmediaOverlay audio');
        return a.readyState>=2 && !a.seeking && !a.error && a.currentTime>=49.5; });
      assert.ok(tickets>=2,'пропуск не обновлён'); assert.ok(ranges.some(x=>x>300000),'перемотка не пришла отрезком');
      await snap('player');
      await page.locator('#vmediaOverlay').getByRole('button',{name:'Закрыть'}).click();
      assert.equal(await audio.count(),0);
      function card0(){ return box.getByRole('region',{name:'Карточка файла'}); }
    }
    assert.deepEqual(pageErrors,[]);
    console.log(width,theme,`rows=${baseline?200:20} bodyReads=${fileReads} verified`);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
