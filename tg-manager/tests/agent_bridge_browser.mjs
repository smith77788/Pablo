// Реальный DOM; единственный API-вызов — загрузка конфигурации без ключа.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
const browser = await (await chromiumOf()).launch({...LAUNCH,args:['--no-sandbox']});
try {
  const page = await browser.newPage({viewport:{width:360,height:740},acceptDownloads:true});
  const errors=[];
  page.on('pageerror', error=>errors.push(error.message));
  await page.route('**/*', route=>route.fulfill({body:'<!doctype html><html><body><div class="screen" id="s-integrations"></div></body></html>',contentType:'text/html'}));
  await page.goto('https://infragram.test');
  await page.evaluate(()=>{
    window.calls=[];
    window.push=id=>{document.getElementById(id).style.display='block'};
    window.esc=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    window.txt=(id,html)=>{document.getElementById(id).innerHTML=html};
    window.errRu=(error,fallback)=>fallback; window.errHtml=(text,fn)=>`<p>${text}</p><button onclick="${fn}">Повторить</button>`;
    window.api=async path=>{
      calls.push(path);if(window.failed)throw Error('failed');
      return {endpoint:window.missing?null:'https://infragram.test/mcp',protocol_version:'2025-06-18',
        mcp_config:{mcpServers:{infragram:{type:'http',url:'https://infragram.test/mcp',headers:{Authorization:'Bearer ${INFRAGRAM_API_KEY}'}}}}};
    };
    window.openIntegrations=()=>{window.integrationsOpened=true};window.back=()=>{};
  });
  await page.addScriptTag({content:fs.readFileSync('mini_app/screens/agent_bridge.js','utf8')});
  await page.evaluate(()=>openAgentBridge());
  assert.equal(await page.locator('#s-agentbridge').count(),1);
  assert.match(await page.locator('#agentBridgeBody').innerText(),/только счётчики/);
  const downloadPromise=page.waitForEvent('download');
  await page.getByRole('button',{name:'Скачать шаблон MCP JSON'}).click();
  const download=await downloadPromise;
  const config=JSON.parse(fs.readFileSync(await download.path(),'utf8'));
  assert.equal(config.mcpServers.infragram.headers.Authorization,'Bearer ${INFRAGRAM_API_KEY}');
  await page.getByRole('button',{name:'К API-ключам'}).click();
  assert.equal(await page.evaluate(()=>window.integrationsOpened),true);
  await page.evaluate(()=>{window.failed=true;return openAgentBridge()});
  assert.match(await page.locator('#agentBridgeBody').innerText(),/Не удалось загрузить/);
  await page.evaluate(()=>{window.failed=false;window.missing=true;return openAgentBridge()});
  assert.match(await page.locator('#agentBridgeBody').innerText(),/Внешний адрес ещё не настроен/);
  assert.equal(await page.getByRole('button',{name:'Скачать шаблон MCP JSON'}).count(),0);
  assert.deepEqual(await page.evaluate(()=>window.calls),Array(3).fill('/api/miniapp/agent-bridge/config'));
  assert.deepEqual(errors,[]);
  console.log('ИИ-агенты: экран, скачивание шаблона, API-ключи, ошибка и отсутствие адреса — проверено');
} finally {await browser.close()}
