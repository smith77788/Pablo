// Настоящее HTTP-приложение, его CSP, полный DOM и настоящий поставляемый SDK.
// Только внешние SSE bridges подменяются; кошельков/подписей/транзакций нет.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
const origin=process.argv[2];
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const bridges=new Set(['https://bridge.tonapi.io','https://connect.tonhubapi.com','https://walletbot.me','https://tonconnectbridge.mytonwallet.org']);
const seen=[],unexpected=[],errors=[];
const chromium=await chromiumOf();
const browser=await chromium.launch({...LAUNCH,args:['--no-sandbox']});
try{
  const page=await browser.newPage({viewport:{width:390,height:844}});
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{
    window.cspViolations=[];
    document.addEventListener('securitypolicyviolation',e=>cspViolations.push({directive:e.effectiveDirective,url:e.blockedURI}));
  });
  await page.route('**/*',async route=>{
    const url=new URL(route.request().url());seen.push(url.href);
    if(bridges.has(url.origin)){
      assert.match(url.pathname,/\/events$/);
      assert.equal(route.request().method(),'GET');
      return route.fulfill({status:200,headers:{'Content-Type':'text/event-stream','Access-Control-Allow-Origin':'*'},body:': mock bridge heartbeat\n\n'});
    }
    if(url.origin!==origin){unexpected.push(url.href);return route.abort()}
    if(url.pathname==='/miniapp'){
      const response=await route.fetch();
      assert.match(response.headers()['content-security-policy'],/https:\/\/bridge\.tonapi\.io/);
      // Boot/login API не относится к соединению TON. Полный DOM/CSS и
      // настоящие security headers сохраняются; навигатор вставлен ниже.
      const html=(await response.text()).replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi,'');
      return route.fulfill({response,body:html});
    }
    if(url.pathname.endsWith('/tonconnect-ui-6.2.0.min.js')){
      const response=await route.fetch();
      const instrumentation=`;{const RealUI=TON_CONNECT_UI.TonConnectUI;TON_CONNECT_UI.TonConnectUI=class extends RealUI{constructor(options){super(options);window.realTonUI=this}};const RealProvider=TON_CONNECT_UI.TonConnect;TON_CONNECT_UI.TonConnect=class extends RealProvider{constructor(options){super(options);window.realTonProvider=this}sendTransaction(){throw Error('Транзакция запрещена в тесте')}signData(){throw Error('Подпись запрещена в тесте')}};}`;
      return route.fulfill({response,body:(await response.text())+instrumentation});
    }
    return route.continue();
  });
  await page.goto(origin+'/miniapp?full=1');
  await page.evaluate(()=>{
    window.STACK=[];window.STACK_REV=0;window.CUR='gifts';window.tg={};window.closeAllModals=()=>{};
    window.showTabbar=()=>{};window._syncBackButton=()=>{};
    window.api=()=>{throw Error('Неожиданный API-запрос до соединения кошелька')};
    document.querySelectorAll('.mbg,.screen.show').forEach(el=>el.classList.remove('show'));
    document.getElementById('app').style.display='flex';
    document.getElementById('content').style.display='block';
  });
  const index=fs.readFileSync('mini_app/index.html','utf8');
  const start=index.indexOf('function push(sid)'),end=index.indexOf('// ── Модули из нескольких экранов',start);
  await page.addScriptTag({content:index.slice(start,end)});
  await page.addScriptTag({url:origin+'/miniapp/screens/ton_wallet.js'});
  await page.evaluate(()=>openTonWallet());
  assert.equal(seen.some(url=>url.includes('tonconnect-ui-6.2.0')),false);
  assert.equal(seen.some(url=>bridges.has(new URL(url).origin)),false);
  await page.locator('#tonConnect').click({force:true});
  await page.waitForFunction(()=>window.realTonUI?.modal.state.status==='opened');
  const wallets=await page.evaluate(async()=> (await realTonProvider.getWallets()).map(w=>w.appName).sort());
  assert.deepEqual(wallets,['mytonwallet','telegram-wallet','tonhub','tonkeeper']);
  await page.waitForFunction(()=>!!document.querySelector('tc-root'));
  // Только создание запроса ton_addr, без перехода в кошелёк: настоящий
  // провайдер открывает SSE четырёх pinned кандидатов общего QR.
  await page.evaluate(async()=>{
    const wallets=await realTonProvider.getWallets();
    const link=realTonProvider.connect(wallets.filter(w=>w.bridgeUrl).map(w=>({bridgeUrl:w.bridgeUrl,universalLink:w.universalLink})));
    if(!link)throw Error('SDK не создал ссылку подключения');
  });
  await page.waitForTimeout(1500);
  const external=seen.filter(url=>new URL(url).origin!==origin);
  assert.ok(external.length>0,'Настоящий SDK должен открыть mock SSE: '+JSON.stringify(await page.evaluate(()=>cspViolations)));
  assert.ok(external.every(url=>bridges.has(new URL(url).origin)));
  assert.deepEqual([...new Set(external.map(url=>new URL(url).origin))].sort(),[...bridges].sort());
  assert.ok(seen.some(url=>url.endsWith('/miniapp/vendor/ton-wallets/wallets-v2.json')));
  const icons=await page.locator('tc-root img').evaluateAll(nodes=>nodes.map(n=>n.src));
  assert.ok(icons.some(url=>url.includes('/miniapp/vendor/ton-wallets/')),JSON.stringify(icons));
  assert.ok(icons.every(url=>url.startsWith(origin)||url.startsWith('data:')),JSON.stringify(icons));
  assert.deepEqual(await page.evaluate(()=>cspViolations),[]);
  assert.deepEqual(unexpected,[]);
  assert.deepEqual(errors,[]);
  await page.evaluate(()=>realTonUI.closeModal());
  console.log('OK: настоящий SDK под CSP приложения, локальный registry/иконки, четыре mock SSE, без config.ton.org/analytics/подписей/транзакций');
}finally{await browser.close()}
