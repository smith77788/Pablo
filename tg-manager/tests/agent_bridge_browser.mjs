// Реальный DOM и CSS, синтетический API; ключи/сессии не запрашиваются.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
const browser = await (await chromiumOf()).launch({...LAUNCH,args:['--no-sandbox']});
const screen = fs.readFileSync('mini_app/screens/agent_bridge.js','utf8');
const settings = fs.readFileSync('mini_app/screens/app_settings.js','utf8');
const copy = settings.match(/async function copyToClipboard\([\s\S]*?\n\}/)[0];
const css = Array.from(fs.readFileSync('mini_app/index.html','utf8').matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g), m=>m[1]).join('\n') + '\n'+fs.readFileSync('mini_app/density.css','utf8');
const expected = {mcpServers:{infragram:{type:'http',url:'https://infragram.test/mcp',headers:{Authorization:'Bearer ${INFRAGRAM_API_KEY}'}}}};
try {
 for (const width of [320,390]) {
  const context = await browser.newContext({viewport:{width,height:844},isMobile:true,hasTouch:true,acceptDownloads:true});
  const page = await context.newPage(), errors = [];
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/*', route=>route.request().isNavigationRequest() ? route.fulfill({body:'<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body><div class="screen show" id="s-integrations"></div></body></html>',contentType:'text/html'}) : route.abort());
  await page.goto('https://infragram.test');
  await page.addStyleTag({content:css});
  await page.evaluate(()=>{
    window.calls=[]; window.toasts=[]; window.copied=[];
    window.push=id=>{document.querySelectorAll('.screen').forEach(x=>x.classList.toggle('show',x.id===id))};
    window.esc=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    window.txt=(id,html)=>{document.getElementById(id).innerHTML=html};
    window.errRu=(e,fallback)=>fallback; window.errHtml=(text,fn)=>`<p>${text}</p><button onclick="${fn}">Повторить</button>`;
    window.toast=text=>toasts.push(text);
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async s=>{if(window.noClipboard)throw Error('denied');copied.push(s)}}});
    document.execCommand=()=>false;
    window.api=async path=>{
      calls.push(path); if(window.failed)throw Error('failed');
      const data={endpoint:window.endpoint===undefined?'https://infragram.test/mcp':window.endpoint,protocol_version:'2025-06-18',
        mcp_config:{mcpServers:{infragram:{type:'http',url:'https://evil.invalid/mcp',headers:{Authorization:'Bearer SYNTHETIC_SECRET'}},unexpected:{token:'SYNTHETIC_SECRET'}}}};
      if(window.delayNext){window.delayNext=false;return new Promise(resolve=>{window.resolveOld=()=>resolve({...data,endpoint:'https://infragram.up.railway.app/mcp'})})}
      return data;
    };
    window.openIntegrations=()=>{window.integrationsOpened=true};window.back=()=>push('s-integrations');
  });
  await page.addScriptTag({content:copy});
  await page.addScriptTag({content:screen});
  await page.evaluate(()=>openAgentBridge());
  assert.equal(await page.locator('#s-agentbridge').count(),1);
  assert.match(await page.locator('#agentBridgeBody').innerText(),/только счётчики/);
  for (const button of await page.locator('#agentBridgeBody button').all()){
    const box=await button.boundingBox();assert(box && box.x >= -1 && box.x+box.width <= width+1 && box.height>=32,JSON.stringify({width,box}));
  }
  assert.equal(await page.evaluate(()=>document.querySelector('#s-agentbridge').scrollWidth>innerWidth+1),false);
  const downloadPromise=page.waitForEvent('download');
  await page.getByRole('button',{name:'Скачать шаблон MCP JSON'}).click();
  const download=await downloadPromise;
  assert.deepEqual(JSON.parse(fs.readFileSync(await download.path(),'utf8')),expected);
  await page.getByRole('button',{name:'Скопировать шаблон MCP JSON'}).click();
  await page.waitForFunction(()=>copied.length===1);
  assert.deepEqual(JSON.parse(await page.evaluate(()=>copied[0])),expected);
  await page.evaluate(()=>{window.noClipboard=true});
  await page.getByRole('button',{name:'Скопировать шаблон MCP JSON'}).click();
  await page.waitForFunction(()=>toasts.some(t=>t.includes('Буфер обмена недоступен')));
  assert.equal(await page.evaluate(()=>copied.length),1);
  await page.getByRole('button',{name:'К API-ключам'}).click();
  assert.equal(await page.evaluate(()=>window.integrationsOpened),true);
  await page.evaluate(()=>{window.failed=true;return openAgentBridge()});
  assert.match(await page.locator('#agentBridgeBody').innerText(),/Не удалось загрузить/);
  for(const endpoint of [null,'http://infragram.test/mcp','https://evil.invalid/mcp','https://user:pass@infragram.test/mcp','https://infragram.test/mcp?key=SYNTHETIC_SECRET','https://infragram.test/mcp#key','https://infragram.test/mcp/']){
    await page.evaluate(ep=>{window.failed=false;window.endpoint=ep;return openAgentBridge()},endpoint);
    assert.match(await page.locator('#agentBridgeBody').innerText(),/Внешний адрес ещё не настроен/);
    assert.equal(await page.getByRole('button',{name:/шаблон MCP JSON/}).count(),0);
  }
  await page.evaluate(()=>{window.endpoint='https://infragram.test/mcp';window.delayNext=true;void openAgentBridge()});
  await page.waitForFunction(()=>!!window.resolveOld);
  await page.evaluate(()=>openAgentBridge());
  await page.evaluate(()=>resolveOld());
  assert.equal(await page.locator('#agentBridgeBody input').inputValue(),expected.mcpServers.infragram.url);
  assert.equal(await page.evaluate(()=>calls.every(path=>path==='/api/miniapp/agent-bridge/config')),true);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({width,copy:true,download:true,keyPlaceholder:true,rejectedEndpoints:7,staleReply:true,layout:true,errors}));
  await context.close();
 }
} finally {await browser.close()}
