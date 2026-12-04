// Сквозная проверка входов новых интеграций в настоящей lazy-сборке.
// Запуск: node deploy/scripts/check_accounts_navigation.mjs
// Проверяется настоящая minified+lazy сборка; Telegram и API полностью локальные.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'accounts-navigation-'));
execFileSync(process.env.PYTHON || 'python3', ['-c', 'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])', process.env.ACCOUNTS_SOURCE_DIR || path.join(root, 'mini_app'), dir], { cwd: root });
assert.match(fs.readFileSync(path.join(dir, 'index.html'), 'utf8'), /__lazyLoadAll/);
const empty = { ok: true, accounts: [], bots: [], channels: [], items: [], rows: [],
  stats: {}, total: 0, count: 0, suggestions: [], steps: [], recent_activity: [], sessions: [] };

const bot={bot_id:1,id:1,first_name:'Тестовый бот',username:'integration_demo_bot',is_active:true};
const fixtures={
 '/api/miniapp/bot/1':{bot,active_subscribers:0,total_subscribers:0,autoreplies:[],funnels:[],recent_broadcasts:[],recent_users:[]},
 '/api/miniapp/bot/1/serverless':{bot,scope:'Совместимые автоответы',can_export:true,revision:'test',blockers:[],limitations:['Без переключения вебхука'],supported:{rules:1,start:1,menus:0}},
 '/api/miniapp/integrations':{keys:[],endpoints:[],api_base:'https://example.test/api',max_keys:5},
 '/api/miniapp/agent-bridge/config':{endpoint:'https://example.test/mcp',protocol_version:'2025-06-18',mcp_config:{mcpServers:{infragram:{type:'http',url:'https://example.test/mcp',headers:{Authorization:'Bearer ${INFRAGRAM_API_KEY}'}}}}},
 '/api/miniapp/resource_feed':{items:[{key:'one',source:'demo_source',text:'Сохранённый материал',published_at:'2026-12-03T00:00:00Z',reason:'Источник вашей редакции',url:'https://t.me/demo_source/1'}],page:{total:1,has_more:false},sources:['demo_source'],topics:[]},
 '/api/miniapp/ton-wallet/portfolio':{address:'0:'+'1'.repeat(64),network:'mainnet',balance_nano:'1000000000',ownership_verified:false,items:[],has_more:false}
};
const calls=[];
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://local');
 if(url.pathname.startsWith('/api/')){
  calls.push({path:url.pathname,method:req.method});
  res.writeHead(200,{'Content-Type':'application/json'});
  res.end(JSON.stringify(fixtures[url.pathname]||empty));return;
 }
 let rel=url.pathname.replace(/^\/miniapp\/?/,'')||'index.html';
 const file=path.resolve(dir,rel);
 if(!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()){res.writeHead(404);res.end();return;}
 res.writeHead(200,{'Content-Type':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html','Cache-Control':'no-store'});
 res.end(fs.readFileSync(file));
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const browser=await(await chromiumOf()).launch(LAUNCH);
try{
 for(const scenario of ['serverless','feed','wallet','bridge','voice']){
  calls.length=0;
  const context=await browser.newContext({viewport:{width:390,height:844},isMobile:true});
  const page=await context.newPage();const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',r=>new URL(r.request().url()).hostname==='127.0.0.1'?r.continue():r.abort());
    await page.addInitScript(() => {
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = { initData: 'stub', initDataUnsafe: { user: { id: 1, first_name: 'Тест' } },
        colorScheme: 'dark', themeParams: {}, platform: 'android', version: '8.0',
        isVersionAtLeast: () => true, ready: noop, expand: noop, onEvent: noop, offEvent: noop,
        setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        HapticFeedback: { impactOccurred: noop, notificationOccurred: noop, selectionChanged: noop },
        BackButton: { show: noop, hide: noop, onClick: noop, offClick: noop } };
      const telegram = {};
      Object.defineProperty(telegram, 'WebApp', { get: () => wa, set: noop, configurable: true });
      Object.defineProperty(window, 'Telegram', { get: () => telegram, set: noop, configurable: true });
      try { localStorage.setItem('infragram_session_token', 'stub'); } catch (_) {}
    });

  await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
  await page.waitForFunction(()=>window.loadHome?.lastData);
  let expected;
  if(scenario==='serverless'){
   await page.evaluate(()=>openBot(1));
   await page.locator('[onclick="openBotServerless(1)"]').click();
   await page.getByRole('button',{name:'Скачать проект ZIP'}).waitFor();expected='s-bot-serverless';
  }else if(scenario==='feed'){
   await page.evaluate(()=>openContentMesh());
   await page.getByRole('button',{name:'Лента ресурсов',exact:true}).click();
   await page.getByText('Сохранённый материал',{exact:true}).waitFor();expected='s-resourcefeed';
  }else if(scenario==='wallet'){
   await page.evaluate(()=>openGifts());
   await page.getByRole('button',{name:'TON: кошелёк и NFT'}).click();
   await page.locator('#tonAddress').fill('0:'+'1'.repeat(64));
   await page.getByRole('button',{name:'Показать портфель'}).click();
   await page.getByText('Портфель обновлён. Владение адресом не подтверждено',{exact:true}).waitFor();
   expected='s-tonwallet';
  }else if(scenario==='bridge'){
   await page.evaluate(()=>openIntegrations());
   await page.getByRole('button',{name:'Настроить подключение ИИ-агента'}).click();
   await page.getByRole('button',{name:'Скачать шаблон MCP JSON'}).waitFor();expected='s-agentbridge';
  }else{
   await page.evaluate(async()=>{VAULT_READ_ONLY=false;VAULT_CAN_REPLY=true;await openVaultChat(123)});
   await page.locator('#vaultDictation').waitFor();
   assert.match(await page.locator('#vaultDictation').innerText(),/Диктовка браузера|Диктовка недоступна/);
   assert.equal(await page.locator('#vchatInput').isEditable(),true);expected='s-vaultchat';
  }
  assert.equal(await page.locator('.screen.show').getAttribute('id'),expected);
  const rect=await page.locator('#'+expected).boundingBox();assert(rect&&rect.y<200&&rect.width<=391,JSON.stringify({scenario,rect}));
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false,scenario);
  assert.deepEqual(errors,[],scenario);
  assert.equal(calls.some(c=>c.path.endsWith('/reply')||c.path.endsWith('/send')||c.path.endsWith('/toggle')),false,'Необратимых действий нет');
  await page.evaluate(()=>back());
  assert.equal(await page.locator('.screen.show').count(),1,'Назад сохраняет один видимый экран');
  console.log(JSON.stringify({scenario,lazy:true,parentEntry:true,navigation:true,errors}));
  await context.close();
 }
}finally{await browser.close();server.close();fs.rmSync(dir,{recursive:true,force:true});}
