// Настоящий Chromium DOM; HTTP фикстуры содержат намеренно враждебный текст.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
const browser=await (await chromiumOf()).launch({...LAUNCH,args:['--no-sandbox']});
try {
  const page=await browser.newPage({viewport:{width:320,height:740}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  let translations=0;
  const attack='<img src=x onerror="window.compromised=true"><script>window.compromised=true</script>';
  await page.route('http://feed.test/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/')return route.fulfill({contentType:'text/html',body:fs.readFileSync('mini_app/index.html','utf8').replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi,'')});
    if(path==='/ui_kit.css')return route.fulfill({contentType:'text/css',body:fs.readFileSync('mini_app/ui_kit.css','utf8')});
    if(!path.startsWith('/api/miniapp/resource_feed'))return route.abort();
    if(path.endsWith('/translate')){translations++;return route.fulfill({json:{translation:attack,truncated:true}})}
    return route.fulfill({json:{items:[{key:'n1',source:attack,text:attack+'\n'+('Длинный материал для проверки прокрутки.\n'.repeat(150)),reason:attack,url:'javascript:window.compromised=true',published_at:'2026-12-01T12:00:00Z'}],sources:[attack],topics:[attack],page:{total:1,has_more:false}}});
  });
  await page.goto('http://feed.test/');
  await page.evaluate(()=>{
    window.esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    window.txt=(id,s)=>{document.getElementById(id).innerHTML=s};window.num=String;
    window.push=id=>{document.querySelectorAll('.screen').forEach(s=>s.classList.remove('show'));document.getElementById(id).classList.add('show')};window.back=()=>{};window.toast=()=>{};window.errRu=String;window.errHtml=String;
    window.api=async(path,opts)=>{const r=await fetch(path,opts);if(!r.ok)throw new Error('HTTP '+r.status);return r.json()};
  });
  await page.addScriptTag({content:fs.readFileSync('mini_app/screens/resource_feed.js','utf8')});
  await page.evaluate(()=>openResourceFeed());
  assert.equal(translations,0);
  const scrolling=await page.locator('#s-resourcefeed').evaluate(el=>{el.scrollTop=400;return {height:el.clientHeight,content:el.scrollHeight,top:el.scrollTop,width:el.clientWidth,scrollWidth:el.scrollWidth}});
  assert.ok(scrolling.height>0 && scrolling.content>scrolling.height && scrolling.top>0,JSON.stringify(scrolling));
  assert.ok(scrolling.scrollWidth<=scrolling.width,JSON.stringify(scrolling));
  assert.equal(await page.locator('#s-resourcefeed>.sub-sb #rfBody').count(),1);
  assert.equal(await page.locator('#rfBody article').count(),1);
  assert.equal(await page.locator('#rfBody article img,#rfBody article script,#rfBody article a').count(),0);
  assert.ok((await page.locator('#rfBody').innerText()).includes(attack));
  await page.getByRole('button',{name:'Перевести на русский',exact:true}).click();
  await page.getByRole('button',{name:'Показать оригинал',exact:true}).waitFor();
  assert.equal(translations,1);
  assert.equal(await page.locator('#rfBody article img,#rfBody article script').count(),0);
  await page.getByRole('button',{name:'Показать оригинал',exact:true}).click();
  await page.getByRole('button',{name:'Показать перевод',exact:true}).click();
  assert.equal(translations,1);
  assert.equal(await page.evaluate(()=>!!window.compromised),false);
  assert.deepEqual(errors,[]);
  console.log('OK: full app CSS + long-post scroll, feed DOM, external text/translation escaped, unsafe URL absent, provider only on click, cached toggle');
} finally {await browser.close()}
