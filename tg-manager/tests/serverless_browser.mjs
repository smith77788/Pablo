// Реальные DOM, HTTP и скачивание файла; Telegram и внешний деплой не вызываются.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
const chromium = await chromiumOf();
const browser = await chromium.launch({...LAUNCH, args:['--no-sandbox']});
try {
  const page = await browser.newPage({viewport:{width:360,height:800},acceptDownloads:true});
  const errors = [], requests = [];
  page.on('pageerror', error=>errors.push(error.message));
  let mode = 'ready';
  const preview = {can_export:true,revision:'a'.repeat(64),bot:{username:'<img src=x onerror=window.pwned=1>'},
    supported:{rules:3,start:1,menus:1},scope:'Активные автоответы',limitations:['<script>window.pwned=1</script>'],blockers:[]};
  await page.route('https://serverless.test/**', async route=>{
    const request = route.request();
    if (request.url().includes('/api/')) {
      requests.push({url:request.url(),method:request.method(),headers:request.headers(),body:request.postData()});
      if (request.method()==='POST') {
        if (mode==='stale') return route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:'Настройки изменились. Обновите проверку совместимости.'})});
        return route.fulfill({contentType:'application/zip',body:Buffer.from('PK-test-archive')});
      }
      const data = mode==='blocked' ? {...preview,can_export:false,blockers:[{detail:'Рой <script>window.pwned=1</script>'}]} : preview;
      return route.fulfill({contentType:'application/json',body:JSON.stringify(data)});
    }
    return route.fulfill({contentType:'text/html',body:'<!doctype html><html><head></head><body></body></html>'});
  });
  await page.goto('https://serverless.test/');
  await page.addStyleTag({content:fs.readFileSync('mini_app/ui_kit.css','utf8')});
  await page.evaluate(()=>{
    window.TK='signed-test-session'; window.push=id=>document.getElementById(id).classList.add('show');
    window.toast=()=>{};window.back=()=>{};window.errRu=e=>e.message;
    window._reAuth=async()=>{window.TK='renewed-session'};
    window.fetchT=(path,options)=>fetch(path,options);
    window._errText=(response,data,fallback)=>data?.error||fallback;
    window.api=async path=>{const r=await fetch(path,{headers:{Authorization:'Bearer '+window.TK}});if(!r.ok)throw new Error('Ошибка проверки');return r.json()};
  });
  for (const file of ['ui_kit','bot_serverless']) await page.addScriptTag({content:fs.readFileSync('mini_app/screens/'+file+'.js','utf8')});
  await page.evaluate(()=>openBotServerless(12345));
  assert.equal(await page.locator('#bot-serverless-download').count(),1);
  assert.equal(await page.evaluate(()=>window.pwned),undefined);
  const download = page.waitForEvent('download');
  await page.locator('#bot-serverless-download').click();
  assert.equal((await download).suggestedFilename(),'infragram-serverless-12345.zip');
  const post = requests.find(request=>request.method==='POST');
  assert.equal(post.headers.authorization,'Bearer signed-test-session');
  assert.deepEqual(JSON.parse(post.body),{revision:preview.revision});
  assert.ok(!post.url.includes('token')&&!post.url.includes('session'));
  mode='stale';
  await page.locator('#bot-serverless-download').click();
  await page.waitForFunction(()=>document.getElementById('bot-serverless-result').textContent.includes('Настройки изменились'));
  mode='blocked';
  await page.evaluate(()=>openBotServerless(12345));
  assert.equal(await page.locator('#bot-serverless-download').count(),0);
  assert.ok((await page.locator('#bot-serverless-body').innerText()).includes('Рой <script>'));
  assert.equal(await page.evaluate(()=>window.pwned),undefined);
  assert.deepEqual(errors,[]);
  console.log('Serverless: DOM, authenticated ZIP download, stale revision, blocker and XSS checks passed');
} finally { await browser.close(); }
