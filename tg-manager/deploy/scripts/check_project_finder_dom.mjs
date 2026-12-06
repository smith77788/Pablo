// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-project-finder-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[2], sys.argv[1])', output, process.env.PROJECT_FINDER_SOURCE || "mini_app"]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [320,390,1280].flatMap(w=>['light','dark'].map(t=>[w,t]))) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    let reads = 0, details = [], writes = [], mode = 'ok';
    let releaseSlow;
    const delayed = new Promise(resolve=>{releaseSlow=resolve;});
    const projects = Array.from({length:120},(_,i)=>({
      id:i+1, name:i===119?'Северный проект '+ 'Д'.repeat(65):i===116?'Северный проект':'Сеть '+(i+1),
      status:i===119?'paused':'active', node_count:i, edge_count:2, description:i===119?'Ёлочный каталог':i===116?'Другая сеть':'',
    }));
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(req.method()!=='GET') writes.push(p);
        if(p==='/api/miniapp/networks') {
          reads++;
          if(mode==='error') return route.fulfill({status:503,json:{error:'Связь недоступна'}});
          if(mode==='slow') await delayed;
          return route.fulfill({json:{networks:projects,resource_menu:true}});
        }
        if(p.endsWith('/networks/120') || p.endsWith('/networks/117')) {
          const id = Number(p.split('/').pop());
          details.push(id);
          if(mode==='wrong') return route.fulfill({json:{id:117,name:'Чужая схема',nodes:[],edges:[]}});
          return route.fulfill({json:{id,name:'Точная схема '+id,nodes:[{id:31,type:'channel',label:'Собственный канал'}],edges:[],topology_history:[]}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{ window.fixtureTelegramBack=fn; }}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);


    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>{openNetworkBuilder();window.askConfirm=async()=>true;});
    const root = page.locator('#netBuilderList');
    const shots = process.env.PROJECT_FINDER_SHOTS;
    if (process.env.PROJECT_FINDER_BASE === '1') {
      await root.getByText('Сеть 1',{exact:true}).waitFor();
      assert.equal(await root.locator('.li').count(),120);
      const offset = await root.getByText('Северный проект ' + 'Д'.repeat(65),{exact:true}).evaluate(el=>Math.round(el.getBoundingClientRect().top - document.getElementById("netKpi").getBoundingClientRect().top));
      console.log({width,theme,rows:120,targetOffset:offset});
      if(shots) await page.screenshot({path:path.join(shots,'before-'+width+'-'+theme+'.png')});
      await page.close();
      continue;
    }
    const input = root.getByRole('searchbox',{name:'Поиск по моим сеткам'});
    await input.waitFor();
    assert.equal(await root.locator('.li').count(),12);
    if(shots) await page.screenshot({path:path.join(shots,'after-'+width+'-'+theme+'.png')});
    await root.getByRole('button',{name:'Далее по списку'}).press('Enter');
    assert.match(await root.getByRole('status').textContent(),/13–24 из 120/);
    assert.equal(await root.getByRole('status').evaluate(e=>e===document.activeElement),true);
    await root.getByRole('button',{name:'Назад по списку'}).press('Enter');
    await input.fill('елочный');
    assert.match(await root.getByRole('status').textContent(),/Найдено 1 из 120/);
    const found = root.getByRole('button',{name:/Северный проект .*#120/});
    await found.waitFor();
    const offset = await found.evaluate(el=>Math.round(el.getBoundingClientRect().top - document.getElementById("netKpi").getBoundingClientRect().top));
    console.log({width,theme,rows:12,targetOffset:offset});
    assert.equal(reads,1);
    await input.fill('#120');
    await found.press('Enter');
    const title = page.locator('#netTopologyTitle');
    await page.waitForFunction(()=>document.activeElement===document.getElementById('netTopologyTitle'));
    assert.equal(await title.textContent(),'Точная схема 120');
    assert.deepEqual(details,[120]);
    await input.fill('Совпадений точно нет');
    assert.match(await root.getByRole('status').textContent(),/Совпадений нет/);
    await input.fill('#120');
    const menu = root.getByRole('button',{name:/Действия: Северный проект/});
    await menu.press('Enter');
    await page.locator('#resourceActions[open]').filter({hasText:'Северный проект'}).waitFor();
    assert.deepEqual(details,[120]);
    await page.keyboard.press('Escape');
    mode='wrong';
    await found.press('Enter');
    await page.getByText('Не удалось открыть схему',{exact:true}).waitFor();
    assert.equal(await page.locator('#netTopologyCanvas text').count(),0);
    assert.equal(await page.locator('#netProjectOps').isVisible(),false);
    mode='error';
    await page.evaluate(()=>loadNetworkBuilder());
    assert.equal(await input.count(),0);
    const retry = root.getByText('Повторить',{exact:false}).first();
    await retry.waitFor();
    mode='ok';
    await retry.click();
    await input.waitFor();
    assert.equal(await input.inputValue(),'#120');
    mode='slow';
    const pending = page.evaluate(()=>loadNetworkBuilder());
    await root.getByRole('status',{name:'Загружаем сетки'}).waitFor();
    mode='ok';
    await page.evaluate(()=>{TK='stub-owner-b';return loadNetworkBuilder();});
    await input.waitFor();
    assert.equal(await input.inputValue(),'');
    await input.fill('#117');
    releaseSlow();
    await pending;
    assert.equal(await input.inputValue(),'#117');
    assert.match(await root.getByRole('status').textContent(),/Найдено 1 из 120/);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    assert.deepEqual(writes.filter(p=>!['/api/miniapp/init','/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(p)),[]);
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
