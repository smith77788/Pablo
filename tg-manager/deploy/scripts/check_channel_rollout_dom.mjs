// Production bundle; local fixtures only, no real Telegram requests/mutations.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'channel-rollout-'));
const items = Array.from({length:51},(_,i)=>({
  kind:'channel', id:String(-9007199254740999n - BigInt(i)),
  title:i===0 ? '<x-preview>'+ 'СинтетическийКанал'.repeat(10) : 'Тестовый канал '+(i+1),
}));
let browseFail = false, planFail = false;
const planId='deadbeef-0000-4000-8000-000000000000';
const botId='9007199254740999';
const alternateBot='9007199254741000';
let previews, saves, expireSave, probeCalls, probeMode, botListCalls, finishProbe;

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname === '/health/ready' || url.pathname.startsWith('/api/')) {
    let status = 200, data = {ok:true, items:[], rows:[], tasks:[], stats:{}, workspaces:[]};
    if (url.pathname === '/api/miniapp/fleet/registry') {
      assert.equal(req.method,'GET');
      assert.ok(['all','channel','bot'].includes(url.searchParams.get('kind')));
      const offset = Number(url.searchParams.get('offset'));
      const q = url.searchParams.get('q');
      const matched=items.filter(item=>item.title.includes(q) || item.id.includes(q));
      data = {items:matched.slice(offset,offset+50), offset, total:matched.length, has_more:offset+50<matched.length};
      if (url.searchParams.get('kind')==='bot') {
        botListCalls++;
        data={items:[{kind:'bot',id:botId,title:'Бот для стенда'}],offset:0,has_more:true};
      } else if (browseFail) {status=503; data={error:'Синтетический сбой реестра'};}
    } else if (url.pathname === '/api/miniapp/channels/description_plan') {
      assert.equal(req.method,'POST');
      let raw='';
      for await (const part of req) raw+=part;
      const input=JSON.parse(raw);
      previews.push(input);
      data={
        mode:'preview', desired:input.value, applied:false, telegram_verified:false,
        totals:{requested:3,candidate:2,manual_check:1,unavailable:0},
        canary_id:input.channel_ids[0], plan_id:planId,
        items:input.channel_ids.map((id,i)=>({
          id, title:items.find(x=>x.id===id)?.title,
          snapshot_about:i===0 ? '<x-previous> Текст старого описания' : null,
          snapshot_comparison:i===0 ? 'different' : 'unknown',
          status:i<2 ? 'candidate' : 'manual_check',
          reason:i<2 ? 'recorded_owner_on_active_account' : 'recorded_owner_unconfirmed',
          telegram_rights:'unverified',
        })),
      };
      if (planFail) {status=500; data={error:'Синтетический сбой плана'};}
    } else if (url.pathname === `/api/miniapp/channels/description_plan/${planId}/probe`) {
      assert.equal(req.method,'POST');
      let raw='';
      for await (const part of req) raw+=part;
      const input=JSON.parse(raw);
      probeCalls.push(input);
      const verified={status:'verified',reason:'right_confirmed',comparison:'different',
        checked_at:'2026-12-04T04:00:00+00:00',retry_after:null,telegram_changed:false};
      if (probeMode==='late') await new Promise(resolve=>{finishProbe=resolve;});
      if (probeMode==='malformed') data={...verified, comparison:null, telegram_changed:true};
      else if (probeMode==='budget' || probeMode==='local-budget') data={status:'rate_limited',
        reason:probeMode==='local-budget'?'local_cooldown':'telegram_cooldown',retry_after:1,
        checked_at:null,comparison:null,telegram_changed:false};
      else if (probeMode==='429') {status=429; data={error:'Слишком часто'};}
      else data=verified;
    } else if (url.pathname.startsWith('/api/miniapp/channels/description_plan/')) {
      assert.equal(url.pathname, `/api/miniapp/channels/description_plan/${planId}/save`);
      assert.equal(req.method,'POST');
      let raw='';
      for await (const part of req) raw+=part;
      const {stage}=JSON.parse(raw);
      saves.push(stage);
      if (expireSave) {
        status=409;
        data={error:'План устарел'};
      } else {
        data={stage,saved:1,replayed:false,telegram_changed:false};
      }
    }
    res.writeHead(status, {'Content-Type':'application/json'});
    return res.end(JSON.stringify(data));
  }
  const file = path.resolve(dir, url.pathname.replace(/^\/miniapp\//, '') || 'index.html');
  if (!file.startsWith(dir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.writeHead(404); return res.end();
  }
  res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'application/javascript'
    : file.endsWith('.css') ? 'text/css' : 'text/html' });
  res.end(fs.readFileSync(file));
});

let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root, 'mini_app'), dir], { cwd: root });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
  previews=[]; saves=[]; expireSave=false; browseFail=true; planFail=false;
  probeCalls=[]; probeMode='verified'; botListCalls=0;
  const page = await browser.newPage({ viewport: { width, height: 844 }, isMobile:width<500, timezoneId:'Europe/Kyiv' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== '127.0.0.1') return route.abort();
    if (url.pathname.endsWith('/telegram-web-app.js')) {
      return route.fulfill({ contentType: 'application/javascript', body: '' });
    }
    return route.continue();
  });
  await page.addInitScript(currentTheme => {
    if (window.top !== window.self) return;
    window.__lzNoIdle = true;
    const noop = () => {};
    const wa = { initData: 'stub', initDataUnsafe: { user: { id: 1, first_name: 'Тест' } },
      colorScheme: currentTheme, themeParams: {}, platform: 'android', version: '8.0',
      isVersionAtLeast: () => true, ready: noop, expand: noop, onEvent: noop, offEvent: noop,
      setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
      HapticFeedback: { impactOccurred: noop }, BackButton: { show: noop, hide: noop, onClick: noop } };
    Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
    localStorage.setItem('infragram_session_token', 'stub');
  }, theme);
  await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
  await page.locator('#s-home').getByRole('button',{name:'Рабочий центр',exact:true}).click();
  const center=page.locator('#s-work-center');
  await center.locator('#workCenterFleet > summary').click();
  await center.locator("#workCenterParkTools > summary").click();
  const entry=center.getByRole('button',{name:/План.*описан/i});
  await entry.click();
  const panel=page.getByRole('dialog',{name:'План изменений описаний каналов'});
  await panel.getByText('Не удалось загрузить ваш реестр.',{exact:true}).waitFor();
  browseFail=false;
  await panel.getByRole('button',{name:'Повторить загрузку реестра'}).click();
  const list=panel.locator('[data-plan=list]');
  const first=list.getByRole('checkbox',{name:new RegExp(items[0].id)});
  await first.check();
  assert.equal(await first.evaluate(el=>{
    const rect=el.closest('label').getBoundingClientRect();
    const dialog=el.closest('dialog').getBoundingClientRect();
    return rect.left>=dialog.left && rect.right<=dialog.right && rect.height>=44;
  }),true);
  await list.getByRole('checkbox',{name:/Тестовый канал 2 ·/}).check();
  await panel.getByRole('button',{name:'Следующие каналы'}).click();
  await list.getByRole('checkbox',{name:/Тестовый канал 51/}).check();
  await panel.getByText('Выбрано 3 из 50',{exact:true}).waitFor();
  const search=panel.getByRole('searchbox');
  await search.fill('не существующее имя');
  await panel.getByText('Каналы по этому запросу не найдены.',{exact:true}).waitFor();
  const desired=panel.getByRole('textbox',{name:'Новое описание'});
  const show=panel.getByRole('button',{name:'Показать план'});
  await desired.fill('а'.repeat(256));
  assert.equal(await show.isDisabled(),true);
  const text='<x-desired> Новая строка\nПродолжение 😀';
  await desired.fill(text);
  planFail=true;
  await show.click();
  await panel.getByText(/Не удалось построить план/).waitFor();
  planFail=false;
  await show.click();
  const result=panel.getByRole('region',{name:'Результат предпросмотра'});
  await result.getByRole('heading',{name:'План: 3 каналов',exact:true}).waitFor();
  assert.match(await result.textContent(),/Проба не запускалась/);
  assert.match(await result.textContent(),/Права в Telegram не проверены/);
  assert.match(await result.textContent(),/<x-previous> Текст старого описания/);
  assert.equal(await result.locator('x-preview, x-previous, x-desired').count(),0);
  assert.equal(await panel.getByRole('button',{name:/применить|запустить/i}).count(),0);
  const expected={channel_ids:[items[0].id,items[1].id,items[50].id],value:text};
  assert.deepEqual(previews,[expected,expected]);
  assert.equal(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
  assert.equal(await result.getByRole('heading',{name:'План: 3 каналов',exact:true}).evaluate(el=>document.activeElement===el),true);
  const local = panel.getByRole('region',{name:'Сохранение цели в Infragram'});
  const confirm=local.getByRole('checkbox',{name:'Подтверждаю сохранение только в Infragram'});
  const save=local.getByRole('button',{name:'Сохранить цель в Infragram (не менять Telegram)'});
  assert.equal(await save.isDisabled(),true);
  assert.equal(await local.getByText(/Далее оставшаяся группа/).count(),0);
  assert.deepEqual(saves,[]);
  expireSave=true;
  await confirm.check();
  await save.click();
  await local.getByRole('status').getByText(/План истёк/).waitFor();
  await save.waitFor({state:'hidden'});
  assert.deepEqual(saves,['canary']);
  expireSave=false;
  await show.click();
  await save.waitFor();
  assert.deepEqual(previews,[expected,expected,expected]);
  await confirm.check();
  await save.click();
  await local.getByRole('status').getByText(/Пробный канал: сохранено 1. Telegram не изменён/).waitFor();
  await local.getByText(/Далее оставшаяся группа: 1/).waitFor();
  assert.equal(await save.isDisabled(),true);
  assert.deepEqual(saves,['canary','canary']);
  const probe=panel.getByRole('region',{name:'Проверка пробного канала',exact:true});
  const check=probe.getByRole('button',{name:'Проверить в Telegram (только чтение)'});
  const bot=probe.getByRole('textbox',{name:/ID бота/});
  const evidence=probe.locator('[data-probe=status]');
  assert.equal(await check.isDisabled(),true);
  assert.equal(botListCalls,0);
  assert.deepEqual(probeCalls,[]);
  await probe.getByRole('button',{name:'Загрузить список ботов'}).click();
  const picker=probe.getByRole('combobox',{name:'Проверяющий бот из реестра'});
  await picker.selectOption(botId);
  assert.equal(await bot.inputValue(),botId);
  assert.deepEqual(probeCalls,[]);
  await check.click();
  await evidence.getByText(/Права на редактирование подтверждены.*описание отличается.*Telegram не изменён/).waitFor();
  await bot.fill(alternateBot);
  assert.equal(await evidence.textContent(),'');
  probeMode='late';
  const late=page.waitForResponse(r=>r.url().endsWith('/probe'));
  await check.click();
  await page.waitForFunction(()=>document.querySelector('[data-probe=status]').textContent.includes('Проверяем'));
  await bot.fill(botId);
  // Wait for the synthetic server to receive the original ID before releasing it.
  for (let i=0; !finishProbe && i<50; i++) await new Promise(resolve=>setTimeout(resolve,20));
  assert.ok(finishProbe);
  finishProbe(); finishProbe=null;
  await late;
  await check.waitFor(); // button is still present; clicking below also waits until enabled
  assert.equal(await evidence.textContent(),'');
  probeMode='malformed';
  await check.click();
  await evidence.getByText(/Не удалось подтвердить результат/).waitFor();
  probeMode='429';
  await check.click();
  await evidence.getByText(/Слишком частые запросы.*вручную позже/).waitFor();
  probeMode='budget';
  await check.click();
  await evidence.getByText(/Telegram ограничил частоту проверок.*вручную через 1 сек/).waitFor();
  assert.equal(await check.isDisabled(),true);
  await page.waitForFunction(()=>!document.querySelector('[data-probe=submit]').disabled);
  probeMode='local-budget';
  await check.click();
  await evidence.getByText(/Infragram ограничил частоту проверок.*вручную через 1 сек/).waitFor();
  assert.equal(await check.isDisabled(),true);
  await page.waitForFunction(()=>!document.querySelector('[data-probe=submit]').disabled);
  assert.deepEqual(probeCalls,[{bot_id:botId},{bot_id:alternateBot},{bot_id:botId},{bot_id:botId},{bot_id:botId},{bot_id:botId}]);
  await confirm.check();
  await save.click();
  await local.getByRole('status').getByText(/Оставшаяся группа: сохранено 1. Telegram не изменён/).waitFor();
  assert.deepEqual(saves,['canary','canary','remaining']);
  await desired.fill('Заменённый черновик');
  assert.equal(await result.locator('article').count(),0);
  await search.fill('');
  await first.waitFor();
  await list.evaluate(el=>[...el.querySelectorAll('input:not(:checked)')].forEach(input=>input.click()));
  await panel.getByText('Выбрано 50 из 50',{exact:true}).waitFor();
  assert.equal(await list.locator('input:disabled:not(:checked)').count(),1);
  if (width===1280) await page.evaluate(()=>back());
  else await page.keyboard.press('Escape');
  await panel.waitFor({state:'detached'});
  assert.equal(await entry.evaluate(el=>document.activeElement===el),true);
  assert.equal(await center.evaluate(el=>el.classList.contains('show')),true);
  assert.deepEqual(errors,[]);
  console.log(`OK ${width} ${theme}: real Work Center entry, read-only channel picker, 503/500 retries, exact IDs, accessible preview and confirmed local-only stages`);
  await page.close();
  }
} finally {
  await browser?.close();
  if (server.listening) await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  fs.rmSync(dir, { recursive: true, force: true });
}
