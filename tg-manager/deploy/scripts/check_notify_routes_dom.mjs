// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-nr-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    const baseline=!!process.env.NR_BASELINE;
    const chats=[{chat_id:-102,title:'Первый доступный канал'}, {chat_id:-103,title:'Второй канал'}];
    const old={id:6,name:'Синтетический маршрут',chat_id:-101,chat_title:'Недоступный канал',events:['start'],bot_ids:null,enabled:true};
    let current={...old}, posts=[], holdRead=false, holdWrite=false, readRelease, writeRelease;
    let active=false, alertUnavailable=false;
    const alertWrites=[];
    const list=()=>({routes:[current],chats,bots:[{bot_id:8,title:'Бот '+('ОченьДлинноеИмя'.repeat(15))}],events:{start:'Запуск бота',join:'Вступление'}});
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='notify.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if(url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname==='/api/miniapp/crm/inbound_notifications') {
          if (alertUnavailable) return route.fulfill({status:503,json:{ok:false}});
          if (req.method()==='POST') {
            alertWrites.push(req.postDataJSON());
            active=req.postDataJSON().enabled;
          }
          return route.fulfill({json:{ok:true,enabled:active,effective:active,delivery_mode:'batched',quiet_enabled:true}});
        }
        if (url.pathname==='/api/miniapp/notify_routes') {
          if(req.method()==='GET') {
            const snapshot=list();
            if(holdRead){holdRead=false;await new Promise(r=>readRelease=r);}
            return route.fulfill({json:snapshot});
          }
          const content=req.postDataJSON(); posts.push(content);
          if(holdWrite){ holdWrite=false; const ok=await new Promise(r=>writeRelease=r);
            if(!ok) return route.fulfill({status:503,json:{error:'Проверка прав временно недоступна'}});
          }
          if (!chats.some(c=>c.chat_id===content.chat_id)) return route.fulfill({status:400,json:{error:'Канал недоступен'}});
          current={...current,...content,chat_title:chats.find(c=>c.chat_id===content.chat_id).title};
          return route.fulfill({json:{ok:true,id:6}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=url.pathname.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file)) return route.fulfill({status:404});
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
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://notify.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    const open=()=>page.evaluate(()=>{openNotifyRoutes();});
    const modal=page.locator('#nrMbg'), row=modal.locator('[onclick="nrouteOpen(6)"]');
    const close=modal.getByRole('button',{name:'Закрыть'});
    const wait=async fn=>{for(let i=0;i<140&&!fn();i++)await page.waitForTimeout(25);assert.ok(fn());};
    await open(); await row.waitFor();
    if (!baseline) {
      await modal.getByRole('button',{name:'Входящие CRM в личке бота'}).click();
      await modal.getByRole('status').getByText('Выключены',{exact:true}).waitFor();
      assert.deepEqual(alertWrites,[]);
      await modal.getByRole('button',{name:'Включить уведомления'}).click();
      await modal.getByRole('status').getByText('Включены',{exact:true}).waitFor();
      await modal.getByRole('button',{name:'Выключить уведомления'}).click();
      await modal.getByRole('status').getByText('Выключены',{exact:true}).waitFor();
      assert.deepEqual(alertWrites,[{enabled:true},{enabled:false}]);
      alertUnavailable=true;
      await modal.getByRole('button',{name:'Назад к каналам'}).click();
      await modal.getByRole('button',{name:'Входящие CRM в личке бота'}).click();
      await modal.getByRole('status').getByText(/не удалось подтвердить/).waitFor();
      assert.equal(await modal.getByRole('button',{name:'Включить уведомления'}).count(),0);
      alertUnavailable=false;
      await modal.getByRole('button',{name:'Назад к каналам'}).click();
      await row.waitFor();
    }
    const shots=process.env.NR_SHOTS;
    const shot=label=>shots&&page.screenshot({path:path.join(shots,(baseline?'before-':'after-')+label+width+'.png')});
    await shot('list-');
    const rowRole=await row.evaluate(el=>el.tagName);
    if(baseline) await row.click(); else { await row.focus(); await page.keyboard.press('Enter'); }
    const select=modal.locator('select'), name=modal.locator('input[maxlength="60"]');
    const save=modal.getByRole('button',{name:'Сохранить',exact:true});
    const initial=await select.inputValue();
    const saveY=Math.round((await save.boundingBox()).y);
    await shot('edit-');
    await save.click();
    if(baseline) {
      await wait(()=>posts.length);
      assert.equal(posts[0].chat_id,-101);
      assert.equal(initial,'-102');
      console.log(width,theme,{rowRole,initial,badPosts:posts.length,saveY});
      await page.close();continue;
    }
    assert.equal(initial,'');
    assert.equal(posts.length,0);
    assert.match(await modal.locator('#nrErr').innerText(), /Выберите/);
    await select.selectOption('-103');
    await name.fill('Мой сохранённый черновик');
    holdWrite=true;
    await save.click(); await wait(()=>writeRelease);
    assert.ok(await name.isDisabled()); assert.ok(await save.isDisabled());
    await save.evaluate(b=>b.click());
    assert.equal(posts.length,1);
    writeRelease(false);
    await modal.locator('#nrErr').getByText(/временно недоступна/).waitFor();
    assert.equal(await name.inputValue(),'Мой сохранённый черновик');
    assert.equal(await select.inputValue(),'-103');
    holdWrite=true;writeRelease=null;
    await save.click();await wait(()=>writeRelease);
    await close.click();await open();
    writeRelease(true);
    await row.waitFor();
    assert.equal(posts.length,2);
    assert.equal(posts[1].chat_id,-103);
    assert.match(await row.innerText(),/Мой сохранённый черновик/);
    assert.ok((await row.boundingBox()).height>=44);
    const toggle=modal.getByRole('button',{name:'Поставить на паузу'});
    const target=await toggle.boundingBox();
    const container=await modal.locator('.lst').boundingBox();
    assert.ok(target.height>=44 && target.width>=44 && target.x+target.width<=container.x+container.width);
    await toggle.click();
    await modal.getByRole('button',{name:'Включить'}).waitFor();
    assert.equal(posts.length,3);
    assert.equal(posts[2].enabled,false);
    assert.ok(await row.isVisible()); // pause is not edit
    holdRead=true;
    await open(); await wait(()=>readRelease);
    await close.click();
    current={...current,name:'Самый новый маршрут'};
    await open(); await row.getByText('Самый новый маршрут').waitFor();
    const done=page.waitForResponse(r=>r.url().endsWith('/notify_routes'));
    readRelease(); await done;
    await page.waitForTimeout(80);
    assert.match(await row.innerText(),/Самый новый маршрут/);
    await row.click();
    await modal.getByLabel(/Все боты/).uncheck();
    assert.ok(await modal.getByLabel(/Все боты/).evaluate(el=>el===document.activeElement));
    await save.click();
    assert.equal(posts.length,3);
    await modal.getByRole('checkbox',{name:/^Бот /}).check();
    assert.equal(await modal.locator('.modal').evaluate(el=>el.scrollWidth>el.clientWidth),false);
    assert.deepEqual(errors,[]);
    console.log(width,theme,{rowRole,initial,badPosts:0,saveY,reopen:'latest',saveAttempts:2,keyboard:true});
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
