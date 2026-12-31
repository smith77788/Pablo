// Настоящий DOM и навигатор; SDK/TONAPI подменены, финансовые действия запрещены.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
const chromium = await chromiumOf();
const browser = await chromium.launch({...LAUNCH,args:['--no-sandbox']});
const errors = [], sdkLoads = [];
try {
  const page = await browser.newPage({viewport:{width:320,height:740}});
  page.on('pageerror', e => errors.push(e.message));
  const sdk = `window.TON_CONNECT_UI={TonConnect:class{constructor(options){window.tonProviderOptions=options}},TonConnectUI:class {
    constructor(options){window.tonOptions=options;window.sdkInstance=this;window.sdkConstructed=(window.sdkConstructed||0)+1}
    onStatusChange(fn){this.status=fn;return ()=>{}}
    async openModal(){window.modals=(window.modals||0)+1}
    async disconnect(){window.disconnected=true;this.wallet=null;this.status(null)}
    sendTransaction(){throw new Error('Запрещённая транзакция')}
    signData(){throw new Error('Запрещённая подпись')}
  }};`;
  await page.route('**/*', async route => {
    const url = route.request().url();
    if (url === 'https://wallet.test/') return route.fulfill({body:'<!doctype html><html><head></head><body></body></html>',contentType:'text/html'});
    if (url.endsWith('/miniapp/vendor/tonconnect-ui-6.2.0.min.js')) {
      sdkLoads.push(url); return route.fulfill({body:sdk,contentType:'text/javascript'});
    }
    throw new Error('Неожиданный внешний запрос: '+url);
  });
  await page.goto('https://wallet.test/');
  // Скрипт может загрузиться раньше DOM экрана.
  await page.addScriptTag({content:fs.readFileSync('mini_app/screens/ton_wallet.js','utf8')});
  assert.equal(await page.locator('#s-tonwallet').count(),0);
  assert.equal(await page.evaluate(()=>Object.hasOwn(tonWalletStore,'state')),false);
  const source = fs.readFileSync('mini_app/index.html','utf8');
  const styles = [...source.matchAll(/<style[^>]*>[\s\S]*?<\/style>/gi)].map(m=>m[0]).join('');
  const kit = '<style>'+fs.readFileSync('mini_app/ui_kit.css','utf8')+'</style>';
  await page.setContent('<!doctype html><html><head>'+styles+kit+'</head><body><div id="app"><div id="content"><div id="s-gifts" class="screen show"></div></div></div></body></html>');
  await page.evaluate(() => {
    window.STACK=[];window.STACK_REV=0;window.CUR='gifts';window.tg={};window.closeAllModals=()=>{};
    window.showTabbar=()=>{};window._syncBackButton=()=>{};
    window.calls=[];window.opened=[];
    window.open=(...args)=>opened.push(args);
    window.askConfirm=async()=>new Promise(resolve=>{window.answerConfirmation=resolve});
    window.api=async path=>{
      calls.push(path);
      const p=new URL(path,location.origin).searchParams;
      const data={address:p.get('address'),network:p.get('network'),balance_nano:'123456789012345678901',
        offset:Number(p.get('offset')),limit:20,has_more:p.get('offset')==='0',updated_at:'2026-12-03T00:00:00Z',
        items:[{address:'0:'+'ab'.repeat(32),name:'<img src=x onerror=alert(1)>',collection:'<script>x</script>'}]};
      if(window.massive){
        data.items=Array.from({length:20},(_,i)=>({address:'0:'+(data.offset+i).toString(16).padStart(64,'0'),name:'ОченьдлинноеимяNFT'.repeat(12),collection:'Оченьдлиннаяколлекция'.repeat(10)}));
        data.has_more=data.offset<80;
      }
      if(window.defer){window.defer=false;return new Promise(resolve=>{window.resolveOld=()=>resolve(data)})}
      return data;
    };
  });
  const start = source.indexOf('function push(sid)');
  const end = source.indexOf('// ── Модули из нескольких экранов',start);
  assert.ok(start>0 && end>start);
  // Общие двери разбора (`num`…`ago`, включая `dt` и `exactNum`) объявлены
  // в index.html отдельным блоком: экран зовёт их по имени, и без них
  // «кошелёк обновлён» не появился бы вовсе. Берём настоящий код, не заглушки.
  const hStart = source.indexOf('function num(v)');
  const hEnd = source.indexOf('function empty(ico', hStart);
  assert.ok(hStart > 0 && hEnd > hStart, 'блок общих дверей не найден');
  await page.addScriptTag({content: source.slice(hStart, hEnd)});
  await page.addScriptTag({content:source.slice(start,end)});
  await page.evaluate(()=>{openTonWallet();openTonWallet()});
  assert.ok(await page.evaluate(()=>tonWalletStore().api));
  assert.deepEqual(await page.evaluate(()=>STACK),['s-tonwallet']);
  assert.equal(await page.locator('#s-tonwallet.show').count(),1);
  assert.equal(sdkLoads.length,0);
  assert.equal(await page.evaluate(()=>calls.length),0);
  await page.fill('#tonAddress','0:'+'ab'.repeat(32));
  await page.click('#s-tonwallet button[type=submit]');
  await page.waitForFunction(()=>document.getElementById('tonStatus').textContent.includes('обновлён'));
  assert.equal(sdkLoads.length,0);
  assert.match(await page.locator('#tonPortfolio').innerText(),/123456789012,345678901 TON/);
  assert.equal(await page.locator('#tonPortfolio img, #tonPortfolio script').count(),0);
  assert.match(await page.locator('#tonPortfolio').innerText(),/<img src=x onerror=alert\(1\)>/);
  await page.evaluate(()=>tonWalletMore());
  assert.ok((await page.evaluate(()=>calls.at(-1))).includes('offset=20'));
  assert.equal(await page.locator('#tonPortfolio').getByText('Показать ещё NFT').count(),0);
  // Устаревший ответ не перетирает уже выбранную сеть.
  await page.evaluate(()=>{window.defer=true;tonWalletRefresh()});
  await page.selectOption('#tonNetwork','testnet');
  await page.evaluate(()=>tonWalletWatch());
  await page.evaluate(()=>resolveOld());
  assert.match(await page.locator('#tonPortfolio').innerText(),/Тестовая сеть/);
  await page.click('#tonConnect');
  await page.waitForFunction(()=>window.modals===1);
  assert.equal(sdkLoads.length,1);
  assert.deepEqual(await page.evaluate(()=>tonProviderOptions),{manifestUrl:'https://wallet.test/tonconnect-manifest.json',walletsListSource:'https://wallet.test/miniapp/vendor/ton-wallets/wallets-v2.json',analytics:{mode:'off'}});
  assert.equal(await page.evaluate(()=>tonOptions.language),'ru');
  assert.ok(await page.evaluate(()=>tonOptions.connector instanceof TON_CONNECT_UI.TonConnect));
  await page.evaluate(()=>sdkInstance.status({account:{address:'0:'+'cd'.repeat(32),chain:'-3'}}));
  await page.waitForFunction(()=>document.getElementById('tonStatus').textContent.includes('обновлён'));
  assert.equal(await page.inputValue('#tonAddress'),'0:'+'cd'.repeat(32));
  assert.match(await page.locator('#tonConnection').innerText(),/без подтверждения личности/);
  // Полная CSS приложения, его реальные #app/#content и 100 длинных NFT.
  await page.evaluate(async()=>{window.massive=true;await tonWalletWatch();for(let i=0;i<4;i++)await tonWalletMore()});
  assert.match(await page.locator('#tonPortfolio').innerText(),/показано 100/);
  for(const width of [320,390,768]){
    await page.setViewportSize({width,height:740});
    const sizes=await page.locator('#s-tonwallet').evaluate(el=>({client:el.clientHeight,scroll:el.scrollHeight,overflow:getComputedStyle(el).overflowY,width:el.clientWidth,scrollWidth:el.scrollWidth,body:document.documentElement.scrollWidth}));
    assert.ok(sizes.scroll>sizes.client && ['auto','scroll'].includes(sizes.overflow),JSON.stringify(sizes));
    assert.ok(sizes.scrollWidth<=sizes.width && sizes.body<=width,JSON.stringify(sizes));
    await page.locator('#tonStaking').scrollIntoViewIfNeeded();
    assert.ok(await page.locator('#s-tonwallet').evaluate(el=>el.scrollTop>0));
    const box=await page.locator('#tonStaking').boundingBox();
    assert.ok(box.y>=0 && box.y+box.height<=740,JSON.stringify(box));
  }
  await page.setViewportSize({width:320,height:740});
  await page.evaluate(()=>{window.massive=false});
  await page.evaluate(()=>tonWalletStaking());
  assert.equal(await page.evaluate(()=>opened.length),0);
  await page.selectOption('#tonNetwork','mainnet');
  await page.evaluate(()=>{window.stakingResult=tonWalletStaking()});
  assert.equal(await page.evaluate(()=>opened.length),0);
  await page.evaluate(async()=>{answerConfirmation(false);await stakingResult});
  assert.equal(await page.evaluate(()=>opened.length),0);
  await page.evaluate(()=>{window.stakingResult=tonWalletStaking()});
  assert.equal(await page.evaluate(()=>opened.length),0);
  await page.evaluate(async()=>{answerConfirmation(true);await stakingResult});
  assert.deepEqual(await page.evaluate(()=>opened[0]),['https://app.tonstakers.com/','_blank','noopener,noreferrer']);
  await page.evaluate(()=>{tg.openLink=(...args)=>{window.telegramOpened=args};window.stakingResult=tonWalletStaking()});
  assert.equal(await page.evaluate(()=>window.telegramOpened),undefined);
  await page.evaluate(async()=>{answerConfirmation(true);await stakingResult});
  assert.deepEqual(await page.evaluate(()=>telegramOpened),['https://app.tonstakers.com/',{try_instant_view:false}]);
  assert.equal(await page.evaluate(()=>opened.length),1);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=320));
  await page.click('#tonDisconnect');
  assert.ok(await page.evaluate(()=>disconnected));
  assert.equal(await page.evaluate(()=>sessionStorage.getItem('infragram_ton_watch')),null);
  assert.equal(await page.locator('#tonPortfolio').innerText(),'');
  await page.evaluate(()=>back());
  assert.equal(await page.locator('#s-gifts.show').count(),1);
  assert.deepEqual(errors,[]);
  console.log('OK: настоящий push/back, 320px, SDK по нажатию, события подключения, NFT escaping, пагинация, гонка сетей, внешний стейкинг с подтверждением, без подписей/транзакций');
} finally {await browser.close()}
