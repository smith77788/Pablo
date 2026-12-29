// Мастер «Файлами пачкой» в настоящем браузере (R12): файлы → разбор → метка →
// «Добавить и проверить» → итог по каждому аккаунту.
//
// Узловой тест (tests/test_account_batch_wizard.py) исполняет экран с поддельным
// DOM. Здесь — настоящий Chromium: настоящий <input type=file>, настоящий
// FormData и разбор ZIP в браузере, вёрстка модалки. Сервер подменён: ответы
// ручек записаны ниже, а каждая запись (загрузка, метка, проверка) сверяется.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {chromiumOf,LAUNCH} from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'infr-batch-wizard-'));
const files=fs.mkdtempSync(path.join(os.tmpdir(),'infr-batch-files-'));
const py=process.env.PYTHON||'python3';
let browser;
try {
  execFileSync(py,['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',out]);
  // Файлы пачки: пара .session+.json, .session без .json, ZIP с двумя tdata,
  // файл не того формата и .json без пары.
  execFileSync(py,['-c',`
import sys, zipfile, pathlib
d = pathlib.Path(sys.argv[1])
(d/'alpha.session').write_bytes(b'SQLite format 3\\0' + b'a'*64)
(d/'alpha.json').write_text('{"app_id": 1, "device": "Pixel"}')
(d/'beta.session').write_bytes(b'SQLite format 3\\0' + b'b'*64)
with zipfile.ZipFile(d/'farm.zip', 'w') as z:
    for n in ('one', 'two'):
        z.writestr(n + '/tdata/key_datas', b'k')
        z.writestr(n + '/tdata/D877F783D5D3EF8C/maps', b'm')
(d/'notes.txt').write_text('not an account')
(d/'orphan.json').write_text('{}')
`,files]);

  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    const p=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    p.setDefaultTimeout(8000);
    const errors=[],uploads=[],mass=[],opPolls=[];
    p.on('pageerror',e=>errors.push(e.message));
    await p.route('**/*',async route=>{
      const r=route.request(),u=new URL(r.url()),key=u.pathname;
      if(u.hostname!=='owned-batch.test')return route.abort();
      if(key.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(key==='/api/miniapp/auth')return route.fulfill({json:{token:'synthetic-A',user_id:1}});
      if(key==='/api/miniapp/proxies')return route.fulfill({json:{proxies:[{id:11,label:'DE',proxy_url:'socks5://u:p@10.0.0.1:1080'}],total:1}});
      if(key==='/api/miniapp/accounts/tags')return route.fulfill({json:{tags:[{tag:'инвайт'}]}});
      if(r.method()==='POST'&&(key==='/api/miniapp/account/add/session_file'||key==='/api/miniapp/account/add/tdata')){
        const body=(r.postDataBuffer()||Buffer.alloc(0)).toString('latin1');
        const fname=/name="file"; filename="([^"]+)"/.exec(body)?.[1];
        uploads.push({key,fname,json:/name="json"; filename="([^"]+)"/.exec(body)?.[1]||null,
          proxy:/name="proxy_id"\r\n\r\n([^\r]*)/.exec(body)?.[1]||null});
        if(fname==='alpha.session')return route.fulfill({json:{ok:true,account_id:101,username:'alpha_acc'}});
        if(fname==='beta.session')return route.fulfill({json:{ok:true,account_id:102}});
        if(fname==='farm.zip')return route.fulfill({json:{ok:true,added:2,found:3,account_ids:[103,104],errors:['three: нет ключа']}});
        return route.fulfill({status:400,json:{error:'неожиданный файл'}});
      }
      if(r.method()==='POST'&&key==='/api/miniapp/accounts/mass'){
        const b=r.postDataJSON(); mass.push(b);
        if(b.op==='add_tag')return route.fulfill({json:{ok:true,tag:b.value,count:b.account_ids.length}});
        if(b.op==='check')return route.fulfill({json:{ok:true,op_id:900}});
        return route.fulfill({status:400,json:{error:'нет такой операции'}});
      }
      if(key==='/api/miniapp/operation/900'){
        opPolls.push(1);
        const done=opPolls.length>1;
        return route.fulfill({json:{operation_id:'900',lifecycle:done?'done':'running',
          lifecycle_label:done?'Готово':'Работает',status:done?'done':'running',
          total_items:4,done_items:done?4:1,summary:done?'проверено 4':''}});
      }
      const acc=/^\/api\/miniapp\/account\/(\d+)$/.exec(key);
      if(acc){
        const id=+acc[1];
        if(id===104)return route.fulfill({status:500,json:{error:'сбой чтения'}});
        const v=id===102?{level:'action',label:'Спам-блок',reason:'Telegram ограничил личные сообщения'}
          :{level:'ok',label:'Работает',reason:'готов к действиям'};
        return route.fulfill({json:{id,username:id===101?'alpha_acc':null,first_name:'Аккаунт '+id,is_active:true,verdict:v}});
      }
      if(key.startsWith('/api/'))return route.fulfill({json:{ok:true}});
      const file=path.resolve(out,key.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.js':'application/javascript','.html':'text/html','.css':'text/css'}[path.extname(file)]});
    });
    await p.addInitScript(()=>{
      if(window.origin!=='http://owned-batch.test')return;
      const noop=()=>{};window.__lzNoIdle=true;
      const wa={initData:'test-id',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',version:'8.0',
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      // Опрос операции раз в 3 с — в проверке ждать нечего: сокращаем паузы.
      const st=window.setTimeout;
      window.setTimeout=(fn,ms,...a)=>st(fn,ms===3000?30:ms,...a);
    });
    await p.goto('http://owned-batch.test/miniapp/');
    await p.waitForFunction(()=>!!TK);
    await p.evaluate(async()=>{await openAccImportModal();accSetLoginMethod('batch');await abOpen();});
    const modal=p.locator('#accImportMbg');
    await modal.locator('#abFiles').waitFor({state:'visible'});

    // 1. Разбор до загрузки: пары, ZIP по оглавлению, непригодные — с причиной.
    await p.setInputFiles('#abFiles',['alpha.session','alpha.json','beta.session','farm.zip','notes.txt','orphan.json']
      .map(n=>path.join(files,n)));
    const start=p.locator('#abStartBtn');
    await p.waitForFunction(()=>/аккаунтов: 4/.test(document.getElementById('abStartBtn').textContent));
    const list=await p.locator('#abList').innerText();
    assert.match(list,/Файлов: 5 · к загрузке: 3 · не подходят: 2/);
    assert.match(list,/сессия \+ данные устройства \(alpha\.json\)/);
    assert.match(list,/сессия без \.json/);
    assert.match(list,/farm\.zip[\s\S]*tdata/i,'ZIP read by its table of contents');
    assert.match(list,/notes\.txt[\s\S]*не тот формат/);
    assert.match(list,/orphan\.json[\s\S]*нет \.session с тем же именем/);
    assert.equal(await start.isEnabled(),true);
    assert.deepEqual(uploads,[],'nothing is uploaded before the start button');

    // Вёрстка: строки пачки и кнопка не шире экрана.
    const overflow=await p.evaluate(w=>[...document.querySelectorAll('#accMethod-batch *')]
      .filter(e=>e.getBoundingClientRect().right>w+1).map(e=>e.id||e.tagName),width);
    assert.deepEqual(overflow,[],'batch tab fits '+width+'px');

    // 2. Метка и прокси всей пачке, затем один проход.
    await p.fill('#abTag','#инвайт');
    await p.selectOption('#accImportProxy','11');
    await start.click();
    await p.waitForFunction(()=>/С проблемой: 2 из 4/.test(document.getElementById('abRun').textContent),null,{timeout:15000});

    assert.deepEqual(uploads.map(u=>u.fname),['alpha.session','beta.session','farm.zip'],'one upload per usable file, in order');
    assert.equal(uploads[0].json,'alpha.json','the .json goes with its .session');
    assert.equal(uploads[1].json,null);
    assert.equal(uploads[2].key,'/api/miniapp/account/add/tdata','tdata ZIP goes to the tdata door');
    assert.ok(uploads.every(u=>u.proxy==='11'),'the chosen proxy goes with every file');
    assert.deepEqual(mass,[{op:'add_tag',account_ids:[101,102,103,104],value:'инвайт'},
      {op:'check',account_ids:[101,102,103,104]}],'one tag call and one check operation for the whole batch');

    const run=await p.locator('#abRun').innerText();
    assert.match(run,/Добавлено аккаунтов: 4/);
    assert.match(run,/Метка «инвайт»: 4/);
    assert.match(run,/Проверка: Готово — проверено 4/);
    // Проблемные — первыми и с переходом в карточку.
    const rows=await p.locator('#abRun [onclick^="abOpenAccount"]').evaluateAll(b=>b.map(x=>x.getAttribute('onclick')));
    assert.deepEqual(rows.sort(),['abOpenAccount(102)','abOpenAccount(104)']);
    const order=run.indexOf('Спам-блок')<run.indexOf('alpha_acc');
    assert.ok(order,'a problem account is listed before a working one');
    assert.match(run,/#104[\s\S]*Не прочитался: /,'an unreadable account is named, not dropped');
    const fileList=await p.locator('#abList').innerText();
    assert.match(fileList,/farm\.zip[\s\S]*добавлено 2 из 3 · не прошли: three: нет ключа/);
    assert.deepEqual(errors,[],errors.join('\n'));
    console.log(width+'px: batch account wizard PASS');
    await p.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(out,{recursive:true,force:true});
  fs.rmSync(files,{recursive:true,force:true});
}
