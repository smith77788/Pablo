// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-network-form-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[2], sys.argv[1])', output, process.env.NET_FORM_SOURCE || "mini_app"]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    let posts = [], details = [], deploys = 0, mode = 'ok';
    let releaseSlow;
    const delayed = new Promise(resolve=>{releaseSlow=resolve;});
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p.endsWith('/deploy')||p.endsWith('/deploy_plan')) deploys++;
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(p==='/api/miniapp/networks' && req.method()==='POST') {
          posts.push(req.postDataJSON());
          if(mode==='refuse') return route.fulfill({status:422,json:{error:'Имя уже занято'}});
          if(mode==='unknown') return route.abort();
          if(mode==='slow') await delayed;
          return route.fulfill({json:{ok:true,id:77,nodes:4,edges:3}});
        }
        if(p==='/api/miniapp/networks') return route.fulfill({json:{networks:[
          {id:22,name:'Соседняя схема'},{id:77,name:'Сеть с тем же именем'}
        ]}});
        if(p.endsWith('/networks/77')) {
          details.push(77);
          return route.fulfill({json:{id:77,name:'Точная схема',nodes:[
            {id:31,type:'channel',label:'Первый канал'}
          ],edges:[],topology_history:[]}});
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
    const base = process.env.NET_FORM_BASE === '1';
    const templates = page.locator('#s-network-builder summary').getByText('Шаблоны сеток', {exact:true});
    if (await templates.count()) await templates.click();
    const shortcut = page.getByText('Цепочка',{exact:true}).first();
    await shortcut.click();
    const modal = page.locator('#mo-net-create');
    const name = page.locator('#nbCreateName');
    const note = page.locator('#nbCreateDesc');
    const send = page.locator('#nbCreateBtn');
    const shots = process.env.NET_FORM_SHOTS;
    if (base) {
      await page.waitForFunction(()=>!document.querySelector('#netBuilderList .spin'));
      assert.deepEqual(posts,[{name:'chain',template:'chain'}]);
      assert.equal(await modal.isVisible(),false);
      assert.equal(details.length,0);
      if(shots)await page.screenshot({path:path.join(shots,'base-'+width+'.png')});
    } else {
      await modal.waitFor();
      assert.equal(posts.length,0,'выбор не записывает схему сразу');
      assert.equal(await page.locator('#nbCreateTemplate').inputValue(),'chain');
      assert.equal(await name.evaluate(e=>e===document.activeElement),true);
      const close = modal.getByRole('button',{name:'Закрыть',exact:true});
      await close.focus();
      await close.press('Shift+Tab');
      assert.equal(await send.evaluate(e=>e===document.activeElement),true);
      await send.press('Tab');
      assert.equal(await close.evaluate(e=>e===document.activeElement),true);
      await close.press('Escape');
      await modal.waitFor({state:'hidden'});
      assert.equal(await shortcut.evaluate(e=>e.closest("button")===document.activeElement),true);
      await page.getByRole('button',{name:/Цепочка/}).first().press('Enter');
      await modal.waitFor();
      await name.press('Enter');
      await modal.getByText('Введите название схемы.').waitFor();
      assert.equal(await name.getAttribute('aria-invalid'),'true');
      await modal.getByText('Telegram пока не изменится.',{exact:false}).waitFor();
      await name.fill('Сеть с тем же именем');
      await note.fill('Проверка русских подписей и сохранения описания. '.repeat(8));
      if(shots)await page.screenshot({path:path.join(shots,'candidate-'+width+'.png')});
      assert.ok(await modal.locator('.modal').evaluate(e=>e.scrollWidth<=e.clientWidth+1));

      mode='refuse';
      await send.click();
      await modal.getByText('Имя уже занято').waitFor();
      assert.match(await note.inputValue(),/^Проверка/);
      assert.equal(posts.length,1);
      assert.equal(details.length,0);
      mode='ok';
      await name.press('Enter');
      await modal.waitFor({state:'hidden'});
      await page.getByText('Первый канал',{exact:true}).waitFor();
      assert.deepEqual(details,[77]);
      assert.equal(posts[1].template,'chain');
      assert.match(posts[1].description,/сохранения/);
      assert.equal(await page.evaluate(()=>document.activeElement.textContent.trim()),'План');

      mode='unknown';
      const create=page.getByRole('button',{name:'+ Новая сеть',exact:true});
      await create.click();
      await modal.waitFor();
      assert.equal(await page.locator('#nbCreateTemplate').inputValue(),'');
      await name.fill('Проверка неизвестного исхода');
      await send.click();
      await modal.getByText('Сервер не подтвердил результат.',{exact:false}).waitFor();
      await modal.getByRole('button',{name:'Проверить список сеток'}).click();
      await modal.waitFor({state:'hidden'});
      assert.equal(posts.length,3);
      assert.deepEqual(details,[77]);

      mode='slow';
      await create.click();
      await modal.waitFor();
      await name.fill('Закрытая форма');
      await send.click();
      await modal.getByText('Сохраняю схему…').waitFor();
      await send.evaluate(e=>e.click());
      await modal.getByRole('button',{name:'Закрыть',exact:true}).press('Escape');
      await modal.waitFor({state:'hidden'});
      const response = page.waitForResponse(r=>r.url().endsWith('/api/miniapp/networks')&&r.request().method()==='POST');
      releaseSlow();
      await response;
      await page.waitForFunction(()=>!document.querySelector('#netBuilderList .spin'));
      assert.equal(posts.length,4);
      assert.deepEqual(details,[77], 'закрытая форма не перебивает другой экран');
    }
    assert.deepEqual(errors,[]);
    assert.equal(deploys,0);
    console.log(width,theme,{baseline:base,posts:posts.length,selected:details.length,telegramActions:deploys});
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
