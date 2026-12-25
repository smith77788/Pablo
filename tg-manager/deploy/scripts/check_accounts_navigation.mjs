// Регресс: один список аккаунтов, причины пульса в строках, навигация сохраняется.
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
const rows = [
  {id:1,first_name:'Проверочный аккаунт',phone:'+79990000001',is_active:true,
   verdict:{level:'ok',label:'Работает',reason:'Доверие ниже порога инвайта <img src=x>',ready_in_sec:0}},
  {id:2,first_name:'На паузе',phone:'+79990000002',is_active:true,
   verdict:{level:'pause',label:'Пауза',reason:'Отдых после лимита',ready_in_sec:600}},
];
let pending = [], calls = [], careful = true, rejectAccounts = false;
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname.startsWith('/api/')) {
    calls.push(url.pathname);
    if(url.pathname==='/api/miniapp/auth') {
      res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify({token:'stub',user_id:1}));
    }
    if(url.pathname.endsWith('/telegram-compose')) {
      res.writeHead(503,{'Content-Type':'application/json'});return res.end(JSON.stringify({error:'Внешняя передача запрещена'}));
    }
    if (url.pathname === '/api/miniapp/accounts') {
      if(rejectAccounts) {res.writeHead(503,{'Content-Type':'application/json'});res.end(JSON.stringify({error:'Проверочная ошибка'}));return;}
      if (!Number(url.searchParams.get('offset'))) { pending.push(res); return; }
      res.writeHead(200, {'Content-Type':'application/json'});
      return res.end(JSON.stringify({accounts:[{...rows[0],id:3,first_name:'Третий аккаунт'}],
        stats:{total:3},page:{offset:Number(url.searchParams.get('offset')),limit:100,has_more:false,filtered_total:3}}));
    }
    if (url.pathname === '/api/miniapp/fleet/safety') {
      res.writeHead(200, {'Content-Type':'application/json'});
      if(req.method==='POST') {
        let body=''; req.on('data',chunk=>body+=chunk);
        req.on('end',()=>{careful=JSON.parse(body).careful;res.end(JSON.stringify({careful}));});
        return;
      }
      return res.end(JSON.stringify({careful}));
    }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify(url.pathname === '/api/miniapp/account/1'
      ? { ...empty, account: { id: 1, first_name: 'Проверочный аккаунт', is_active: true } } : empty));
  }
  let rel = url.pathname.replace(/^\/miniapp\/?/, '');
  if (!rel) rel = 'index.html';
  const file = path.resolve(dir, rel);
  if (!file.startsWith(dir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.writeHead(404); return res.end();
  }
  res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'application/javascript'
    : file.endsWith('.css') ? 'text/css' : 'text/html', 'Cache-Control': 'no-store' });
  res.end(fs.readFileSync(file));
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  const scenarios = ['empty', 'rows', 'error', 'late-tab', 'late-detail', 'wide', 'vault-ai', 'inbox-ai'];
  const voiceOnly = process.argv.includes('--voice-privacy');
  const runs = voiceOnly || process.argv.includes('--compose-only')
    ? scenarios.filter(x=>x.endsWith('-ai')).flatMap(scenario=>[320,390].flatMap(width=>
      (voiceOnly?[false,true]:[null]).map(local=>({scenario,width,local}))))
    : scenarios.map(scenario=>({scenario,width:scenario==='wide'?1280:390}));
  for (const {scenario,width,local} of runs) {
    calls=[]; careful=true; rejectAccounts=false;
    const context = await browser.newContext({ viewport: { width, height: 844 }, isMobile: scenario!=='wide' });
    const page = await context.newPage();
    page.setDefaultTimeout(9000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => new URL(route.request().url()).hostname === '127.0.0.1'
      ? route.continue() : route.abort());
    await page.addInitScript(local => {
      if(window.top!==window.self)return;
      if (local !== null && local !== undefined) {
        window.voiceStarts=0;window.voiceAvailable=[];
        class Legacy { start(){window.voiceStarts++;throw Error('unverified microphone')} }
        class Local {
          static async available(options){window.voiceAvailable.push(options);if(window.holdLocalVoice)return new Promise(resolve=>window.releaseLocalVoice=resolve);return 'available';}
          get processLocally(){return this.local===true;} set processLocally(v){this.local=v;}
          start(){if(!this.processLocally)throw Error('external microphone');window.voiceStarts++;window.voiceRecognition=this;this.onstart?.();}
          abort(){} stop(){}
        }
        Object.defineProperty(window,'SpeechRecognition',{value:local?Local:Legacy,configurable:true});
      }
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
    },local??null);
    await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
    await page.waitForFunction(() => window.__appBooted===true && window.loadSummary?.request>0&&!window.loadSummary.pending).catch(error => {
      console.error(JSON.stringify({ errors })); throw error;
    });
    if(scenario.endsWith('-ai')) {
      const contextName=scenario==='vault-ai'?'vault':'inbox';
      await page.evaluate(async c=>{
        if(c==='vault'){VAULT_READ_ONLY=false;VAULT_CAN_REPLY=true;await openVaultChat(123);}
        else {_ibRows=[{peer_user_id:123,name:'Тестовый диалог',channels:[{source:'relay'}]}];await openInboxThread(0);}
      },contextName);
      const panel=page.locator('#'+contextName+'TgAi');
      const draft=page.locator(contextName==='vault'?'#vchatInput':'#ibReplyText');
      await draft.fill('Исходный черновик');
      if(voiceOnly) {
        const dictation=page.locator('#'+contextName+'Dictation');
        if(local){
          // A real navigation out and back while availability is pending must
          // retire the old request; no microphone after returning to the editor.
          await page.evaluate(()=>{window.holdLocalVoice=true;});
          await dictation.locator('[data-dictation-start]').click();
          await page.waitForFunction(()=>typeof window.releaseLocalVoice==='function');
          await dictation.getByRole('button',{name:'Озвучить черновик'}).click();
          await page.locator('#s-mimvox').getByRole('button',{name:'Вернуться назад'}).click();
          await page.evaluate(()=>{window.holdLocalVoice=false;window.releaseLocalVoice('available');});
          await page.waitForFunction(()=>!document.querySelector('.screen.show [data-dictation-start]')?.disabled);
          assert.equal(await page.evaluate(()=>window.voiceStarts),0);
          assert.equal(await draft.inputValue(),'Исходный черновик');
          await dictation.locator('[data-dictation-start]').click();
          await page.waitForFunction(()=>window.voiceStarts===1);
          assert.deepEqual(await page.evaluate(()=>window.voiceAvailable),[{langs:['ru-RU'],processLocally:true},{langs:['ru-RU'],processLocally:true}]);
          assert.equal(await page.evaluate(()=>window.voiceRecognition.processLocally),true);
          await page.evaluate(()=>{const r=[{transcript:'локально'}];r.isFinal=true;voiceRecognition.onresult({resultIndex:0,results:[r]});});
          assert.equal(await draft.inputValue(),'Исходный черновик локально');
        }else{
          assert.equal(await dictation.locator('[data-dictation-start]').count(),0);
          await page.evaluate(c=>liveDictationStart(c),contextName);
          assert.equal(await page.evaluate(()=>window.voiceStarts),0);
          assert.equal(await draft.inputValue(),'Исходный черновик');
        }
        const expected=await draft.inputValue();
        await dictation.getByRole('button',{name:'Озвучить черновик'}).click();
        await page.locator('#mimvoxConnection').getByText('Внешняя передача запрещена',{exact:false}).waitFor();
        assert.equal(await page.locator('#s-mimvox textarea,#s-mimvox audio').count(),0);
        assert.equal(await draft.inputValue(),expected);
        assert.equal(calls.some(x=>x.includes('/mimvox')||x.endsWith('/reply')||x.endsWith('/send')),false);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
        await page.locator('#s-mimvox').getByRole('button',{name:'Вернуться назад'}).click();
        assert.equal(await draft.inputValue(),expected);
        assert.deepEqual(errors,[]);
        console.log(JSON.stringify({scenario,width,local,starts:await page.evaluate(()=>window.voiceStarts),draftPreserved:true,noVoiceEgress:true,errors}));
        await context.close();continue;
      }
      await panel.getByRole('button',{name:'Telegram ИИ'}).click();
      await panel.getByRole('status').getByText('Внешняя передача запрещена',{exact:false}).waitFor();
      assert.equal(await draft.inputValue(),'Исходный черновик','Отказ не меняет черновик');
      assert.equal(await panel.locator('textarea').count(),0,'Нет фиктивного предпросмотра');
      assert.equal(calls.some(x=>x.endsWith('/telegram-compose')||x.endsWith('/reply')||x.endsWith('/send')),false,'Нет запроса ИИ или отправки');
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({scenario,width,privacyBlocked:true,draftPreserved:true,noComposeOrSend:true,errors}));
      await context.close();continue;
    }
    if(scenario==='wide') await page.evaluate(()=>goTab('accounts'));
    else await page.locator('#t-accounts').click();
    await page.waitForFunction(() => document.getElementById('fsCareful')?.checked);
    assert.equal(await page.locator('#fpList,#fpStats').count(),0,'Второго списка и сводки пульса нет');
    // Ответ намеренно задержан до ухода пользователя в другой раздел/карточку.
    if (scenario === 'late-tab') await page.locator('#t-more').click();
    if (scenario === 'late-detail') await page.evaluate(() => openAccount(1));
    const before = await page.evaluate(() => ({ shown: [...document.querySelectorAll('.screen.show')].map(x => x.id),
      stack: [...STACK], tab: getComputedStyle(document.getElementById('tabbar')).display }));
    assert.equal(pending.length,1,'Один запрос штатного списка');
    const response=pending.shift();
    rejectAccounts=scenario==='error';
    response.writeHead(scenario==='error'?503:200,{'Content-Type':'application/json'});
    response.end(JSON.stringify(scenario==='error'?{error:'Проверочная ошибка'}:
      {accounts:scenario==='empty'?[]:rows,stats:{total:scenario==='empty'?0:3},
       page:{offset:0,limit:100,has_more:scenario!=='empty',filtered_total:scenario==='empty'?0:3}}));
    if(scenario==='error') await page.locator('#accListStatus').getByRole('button',{name:'Повторить'}).waitFor();
    else await page.waitForTimeout(500);
    const after = await page.evaluate(() => ({ shown: [...document.querySelectorAll('.screen.show')].map(x => x.id),
      stack: [...STACK], tab: getComputedStyle(document.getElementById('tabbar')).display }));
    console.log(JSON.stringify({ scenario, before, after, errors }));
    if (process.env.ACCOUNTS_NAV_SCREENSHOTS) {
      fs.mkdirSync(process.env.ACCOUNTS_NAV_SCREENSHOTS, { recursive: true });
      await page.screenshot({ path: path.join(process.env.ACCOUNTS_NAV_SCREENSHOTS, scenario + '.png') });
    }
    assert.deepEqual(after,before,`${scenario}: ответ списка изменил навигацию`);
    assert.equal(calls.includes('/api/miniapp/fleet/pulse'),false,'Дублирующий запрос пульса удалён');
    assert.equal(await page.locator('#fpList,#fpStats').count(),0);
    if(scenario==='empty') assert.match(await page.locator('#accList').innerText(),/Добавьте первый аккаунт/);
    else if(scenario==='error') {
      assert.match(await page.locator('#accListStatus').innerText(),/Список недоступен/);
      assert.equal(await page.locator('#accList .acc-row').count(),0);
      assert.equal(await page.locator('#accListStatus').getByRole('button',{name:'Повторить'}).isVisible(),true);
    }
    else {
      assert.match(await page.locator('#accList').innerText(),/Доверие ниже порога инвайта/);
      assert.match(await page.locator('#accList').innerText(),/Отдых после лимита/);
      assert.equal(await page.locator('#accList img').count(),0,'Причина — текст, не HTML');
      const selector=scenario==='wide'?'#accList tbody tr':'#accList .acc-row';
      assert.equal(await page.locator(selector).count(),2,'Каждый аккаунт показан один раз');
    }
    if(scenario==='rows') {
      await page.locator('#fsCareful').uncheck();
      await page.waitForFunction(()=>!document.getElementById('fsCareful').disabled);
      assert.equal(careful,false,'Настройка темпа сохранена через прежний API');
      await page.evaluate(()=>loadMoreAccounts());
      assert.equal(await page.locator('#accList .acc-row').count(),3,'Постраничная подгрузка работает');
      await page.evaluate(()=>{toggleAccSelMode(); accSelAll();});
      assert.equal(await page.locator('#accList .acc-row.sel').count(),3,'Выделение работает');
    }
    assert.equal(errors.length,0,JSON.stringify({scenario,errors}));
    if (scenario === 'late-detail') {
      await page.evaluate(() => back());
      await page.waitForFunction(() => document.querySelector('.screen.show')?.id === 's-accounts');
      assert.equal(await page.locator('#tabbar').isVisible(), true);
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1);
    assert.equal(overflow, false, `${scenario}: горизонтальное переполнение`);
    await context.close();
  }
  // Публичный SDK проверяется без заглушки Telegram и без внешних запросов.
  const sdkPage = await browser.newPage();
  await sdkPage.route('**/*', route => route.abort());
  await sdkPage.setContent('<html><body></body></html>');
  await sdkPage.addScriptTag({content:fs.readFileSync(path.join(dir,'telegram-web-app.js'),'utf8')});
  assert.equal(await sdkPage.evaluate(()=>typeof Telegram.WebApp.Serverless.call),'function');
  assert.equal(await sdkPage.evaluate(async()=>{
    try {await Telegram.WebApp.Serverless.call('example',{});return 'unexpected';}
    catch(e){return e.message;}
  }),'WebAppServerlessInitDataUnavailable','Без initData SDK не вызывает backend');
  await sdkPage.close();
} finally {
  await browser.close();
  server.close();
  fs.rmSync(dir, { recursive: true, force: true });
}
