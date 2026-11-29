// Настоящий DOM и настоящий чистый Python-сервис, без аккаунтов и внешней сети.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {chromiumOf, LAUNCH} from './_chrome.mjs';

const root=process.cwd();
const html=fs.readFileSync(path.join(root,'mini_app/index.html'),'utf8');
const start=html.indexOf('<div class="screen" id="s-instagram-tools">');
const end=html.indexOf('<!-- ══════════════════════ SCREEN: AI MEMORY',start);
assert(start>=0&&end>start);
const css=html.match(/<style>([\s\S]*?)<\/style>/)[1]+fs.readFileSync(path.join(root,'mini_app/ui_kit.css'),'utf8');
const chromium=await chromiumOf();
const browser=await chromium.launch({...LAUNCH,args:[...(LAUNCH.args||[]),'--no-sandbox']});
try{
  const page=await browser.newPage({viewport:{width:320,height:844}});
  await page.route(/^https?:\/\//,route=>route.abort());
  await page.exposeFunction('__instagramAnalyze',payload=>{
    const run=spawnSync('python',['-c','import json,sys; from services.instagram_tools import run_tool; print(json.dumps(run_tool(json.load(sys.stdin)), ensure_ascii=False))'],
      {cwd:root,input:JSON.stringify(payload),encoding:'utf8',timeout:10000});
    assert.equal(run.status,0,run.stderr);
    return JSON.parse(run.stdout);
  });
  await page.setContent('<style>'+css+'</style>'+html.slice(start,end).replace('class="screen"','class="screen show"'));
  await page.addScriptTag({content:`
    window.push=()=>{};window.toast=()=>{};window.errRu=e=>e.message;
    window.copyToClipboard=value=>{window.copied=value};
    window.esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
    window.api=async (url,options)=>{if(url!=='/api/miniapp/instagram/tools')throw Error('Unexpected API');return __instagramAnalyze(JSON.parse(options.body))};
  `});
  await page.addScriptTag({content:fs.readFileSync(path.join(root,'mini_app/screens/ui_kit.js'),'utf8')});
  const escapeStart=html.indexOf('function escJs(s) {');
  await page.addScriptTag({content:html.slice(escapeStart,html.indexOf('// Копирование в буфер',escapeStart))});
  await page.addScriptTag({content:fs.readFileSync(path.join(root,'mini_app/screens/instagram_tools.js'),'utf8')});
  await page.evaluate(()=>openInstagramTools());
  const analyze=async()=>{
    await page.locator('#instagramToolsRun').click();
    await page.waitForFunction(()=>document.getElementById('instagramToolsStatus').textContent==='Проверка завершена');
  };
  const result=()=>page.locator('#instagramToolsResult').innerText();
  const caption='Привет 👨‍👩‍👧‍👦 #семья #Москва <img src=x onerror=alert(1)>';
  await page.locator('#it-text').fill(caption);await analyze();
  assert((await result()).includes('👨‍👩‍👧‍👦'));
  assert.equal(await page.locator('#it-text').inputValue(),caption);
  assert.equal(await page.locator('#instagramToolsResult img').count(),0);
  await page.locator('#instagramToolsCopy').click();
  assert((await page.evaluate(()=>window.copied)).includes('Хештегов: 2'));

  await page.locator('#it-tab-reel').click();
  await page.locator('#it-text').fill('Сегодня покажу три полезных приёма.\nСначала выберите понятную задачу.');await analyze();
  assert(!((await result()).includes('нет данных')));
  await page.locator('#it-tab-reply').click();
  await page.locator('#it-text').fill('Сколько стоит доставка?');await analyze();
  assert((await result()).includes('Интерес к покупке'));
  assert((await result()).includes('выберите его вручную'));

  await page.locator('#it-tab-metrics').click();
  for(const [name,value] of Object.entries({views:'100',median:'20',reach:'50',shares:'0',follows:'5'}))await page.locator('#it-'+name+'-0').fill(value);
  await analyze();
  const metrics=await result();assert(metrics.includes('5×'));assert(metrics.includes('0%'));assert(metrics.includes('10%'));
  await page.locator('#it-tab-profiles').click();
  await page.locator('#it-username').fill('brand_name');await analyze();
  assert((await result()).includes('не подтверждены'));
  assert.equal(await page.locator('#instagramToolsResult a').count(),12);
  assert(await page.locator('#instagramToolsResult a').evaluateAll(links=>links.every(a=>a.href.startsWith('https://')&&a.rel.includes('noopener'))));
  await page.evaluate(()=>{window.openOsint=async()=>{const input=document.createElement('input');input.id='osintInput';document.body.appendChild(input)};});
  await page.getByRole('button',{name:'Перейти к поиску открытых профилей'}).click();
  assert.equal(await page.locator('#osintInput').inputValue(),'brand_name');

  await page.locator('#it-tab-profiles').press('Home');
  assert.equal(await page.locator('#it-tab-caption').getAttribute('aria-selected'),'true');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'it-tab-caption');
  await page.locator('#it-text').fill('Первый текст');
  await page.evaluate(()=>{
    window.pendingCalls=0;
    window.api=()=>new Promise(resolve=>{window.pendingCalls++;window.oldResult=resolve});
    instagramToolsAnalyze();instagramToolsAnalyze();instagramToolsMode('reply');
    window.oldResult({action:'caption',result:{characters:42}});
  });
  assert.equal(await page.evaluate(()=>window.pendingCalls),1);
  assert.equal(await page.locator('#instagramToolsResult').innerText(),'');
  const overflow=await page.locator('#s-instagram-tools').evaluate(screen=>[...screen.querySelectorAll('input,button,textarea,select')].filter(node=>{
    const r=node.getBoundingClientRect();return r.width>0&&(r.left<0||r.right>innerWidth+1);
  }).map(node=>node.id));
  assert.deepEqual(overflow,[],'Форма обрезается на узком телефоне');
  await page.screenshot({path:'/tmp/instagram-tools-dom.png'});
  console.log('Проверено: 5 инструментов, настоящий сервис, Unicode, нулевые показатели, ссылки, клавиатура, single-flight и stale-response на 320px.');
}finally{await browser.close();}
