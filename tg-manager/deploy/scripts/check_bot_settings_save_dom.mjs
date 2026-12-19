// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-settings-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));

    const posts=[], pending=[];
    let postStatus=200, freshStatus=200, receipt=null, reads=0, held=false;
    let releaseRead, readWaiting=false;
    let value='Старая подсказка';
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='bot-settings.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'fixture-owned'}});
        if (url.pathname==='/api/miniapp/account/31/bots') return route.fulfill({
          json:{account_id:31,total:1,bots:[{bot_id:77,bot_id_text:'77',first_name:'Бот аккаунта',is_active:true}]}
        });
        if (url.pathname==='/api/miniapp/bot/77') return route.fulfill({json:{bot:{bot_id:77,username:'own_test',is_active:true,is_owned:true}}});
        if (/^\/api\/miniapp\/bot\/\d+\/settings$/.test(url.pathname)) {
          if (route.request().method()==='POST') {
            const data=route.request().postDataJSON();
            posts.push(data);
            if (held) await new Promise(resolve=>pending.push(resolve));
            if (postStatus!==200) return route.fulfill({status:postStatus,json:{error:'Связь прервана'}});
            if (Object.hasOwn(data.settings,'inline_query_placeholder')) value=data.settings.inline_query_placeholder;
            if (receipt==='bad-json') return route.fulfill({contentType:'application/json',body:'{broken'});
            if (receipt==='empty') return route.fulfill({status:204});
            return route.fulfill({json:receipt??{ok:true,applied:data.settings}});
          }
          reads++;
          if (readWaiting) await new Promise(resolve=>releaseRead=resolve);
          if (freshStatus!==200) return route.fulfill({status:freshStatus,json:{error:'Нет связи'}});
          return route.fulfill({json:{
            invite_link:'https://t.me/botinvite/own_test',
            bot:{first_name:'Тестовый бот '+url.pathname.split('/')[4],username:'own_test'},
            fields:[{key:'inline_query_placeholder',label:'Подсказка',type:'string'},
              {key:'can_join_groups',label:'Вступление в группы',type:'boolean'}],
            settings:{inline_query_placeholder:value,can_join_groups:null},
          }});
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
        showConfirm:(text,done)=>{(window.settingConfirms ||= []).push({text,done});},
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
    }, theme);


    await page.goto('http://bot-settings.test/miniapp/');
    await page.waitForFunction(()=>TK==='fixture-owned');
    await page.evaluate(()=>openAccountBots(31));
    await page.locator('#accbotList').getByRole('button',{name:'Бот аккаунта',exact:true}).click();
    await page.getByRole('button',{name:/Настройки Telegram/}).click();
    const dialog=page.locator('#mo-bot-settings');
    const save=dialog.getByRole('button',{name:'Применить изменения'});
    const text=dialog.getByRole('textbox',{name:'Подсказка'});
    const status=dialog.getByRole('status');
    await text.waitFor();
    assert.equal(await text.inputValue(),'Старая подсказка');
    assert.ok(await dialog.locator(".modal").evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    const shots=process.env.SET_SCREENSHOTS;
    if (shots) await page.screenshot({animations:'disabled',path:path.join(shots,(process.env.SET_BASELINE?'before':'after')+'-'+width+'-'+theme+'.png')});
    const ready=()=>page.waitForFunction(()=>window.settingConfirms?.length);
    const reply=accept=>page.evaluate(ok=>window.settingConfirms.shift().done(ok),accept);
    const awaitPosts=n=>new Promise((resolve,reject)=>{
      const start=Date.now(), timer=setInterval(()=>{
        if(posts.length>=n){clearInterval(timer);resolve();}
        else if(Date.now()-start>5000){clearInterval(timer);reject(new Error('POST missing'));}
      },20);
    });
    const draft='Новый черновик '+ 'длинная строка '.repeat(25);
    await text.fill(draft);

    if (process.env.SET_BASELINE) {
      held=true;
      await page.evaluate(()=>{window.bothSaves=[saveBotSettings(),saveBotSettings()];});
      await page.waitForFunction(()=>window.settingConfirms?.length===2);
      assert.ok(await page.evaluate(()=>window.settingConfirms[0].text.length>256));
      await reply(true); await reply(false); await awaitPosts(1);
      assert.deepEqual(posts[0],{settings:{inline_query_placeholder:draft}});
      assert.equal(await text.isEnabled(),true);
      await text.fill('Эту правку старая версия теряет');
      await dialog.locator('.modal-x').click();
      held=false; for (const resolve of pending.splice(0)) resolve();
      await page.evaluate(()=>Promise.all(window.bothSaves));
      assert.equal(await dialog.isVisible(),true);
      assert.equal(await text.inputValue(),draft);
      console.log(`REPRO ${width} ${theme}: 2 confirmations, editable during save and closed dialog reopens`);
      await page.close();
      continue;
    }

    await save.focus();
    await page.keyboard.press('Enter');
    await ready();
    await page.evaluate(()=>{window.reenteredSave=saveBotSettings();});
    assert.equal(await page.evaluate(()=>window.settingConfirms.length),1);
    assert.ok(await page.evaluate(()=>window.settingConfirms[0].text.length<=256));
    assert.equal(await text.isDisabled(),true);
    await reply(false);
    await page.waitForFunction(()=>document.activeElement?.id==='botSettingsSave');
    assert.equal(posts.length,0);
    assert.equal(await text.inputValue(),draft);

    held=true; postStatus=503;
    await save.click(); await ready(); await reply(true); await awaitPosts(1);
    assert.deepEqual(posts[0],{settings:{inline_query_placeholder:draft}});
    assert.equal(await text.isDisabled(),true);
    assert.equal(await save.isDisabled(),true);
    assert.match(await status.innerText(),/Сохраняем/);
    const oldReads=reads;
    await dialog.getByRole('button',{name:'Обновить'}).click();
    assert.equal(reads,oldReads);
    held=false; pending.shift()();
    await status.getByText('Связь прервана',{exact:true}).waitFor();
    assert.equal(await text.inputValue(),draft);
    assert.equal(await text.isEnabled(),true);
    assert.equal(await save.isEnabled(),true);
    await dialog.getByRole('button',{name:'Обновить'}).click();
    await ready();
    assert.match(await page.evaluate(()=>window.settingConfirms[0].text),/сбросить несохранённые/);
    await reply(false);
    assert.equal(await text.inputValue(),draft);
    assert.equal(reads,oldReads);

    postStatus=200; freshStatus=503;
    await save.click(); await ready(); await reply(true); await awaitPosts(2);
    await status.getByText(/Настройки применены, но перечитать/).waitFor();
    assert.equal(await save.isDisabled(),true);
    assert.deepEqual(posts[1],posts[0]);

    freshStatus=200;
    await dialog.getByRole('button',{name:'Обновить'}).click();
    await text.waitFor();
    assert.equal(await text.inputValue(),draft);
    assert.equal(await save.isDisabled(),true);
    await text.fill('Проверка закрытия');
    held=true;
    await save.click(); await ready(); await reply(true); await awaitPosts(3);
    const beforeClose=reads;
    await dialog.locator('.modal-x').click();
    held=false; pending.shift()();
    await page.waitForFunction(()=>!BOT_SETTINGS.saving.size);
    assert.equal(await dialog.isVisible(),false);
    assert.equal(reads,beforeClose,'closed modal should not fetch again');
    const clickEntry=()=>page.getByRole('button',{name:/Настройки Telegram/}).click();
    if(!process.env.BOT_SETTINGS_SCOPE_ONLY) {
      readWaiting=true;
      const reading=reads;
      await clickEntry();
      await page.waitForFunction(()=>document.getElementById('botSettingsIdentity').textContent.includes('Загрузка'));
      await new Promise((resolve,reject)=>{
        const start=Date.now(), timer=setInterval(()=>{
          if(releaseRead){clearInterval(timer);resolve();}
          else if(Date.now()-start>5000){clearInterval(timer);reject(new Error('GET missing'));}
        },20);
      });
      await dialog.locator('.modal-x').click();
      readWaiting=false;
      releaseRead();
      assert.equal(await dialog.locator('#botSettingsIdentity').textContent(),'');
      await page.waitForFunction(()=>!document.getElementById('botSettingsIdentity').textContent);
      assert.equal(reads,reading+1);
      assert.equal(await dialog.locator('#botSettingsFields input').count(),0);
      assert.equal(await dialog.locator('#botSettingsInvite').getAttribute('href'),null);

    }
    const oldEntry=await page.getByRole('button',{name:/Настройки Telegram/}).elementHandle();
    await clickEntry(); await text.waitFor();
    assert.equal(await dialog.locator('#botSettingsInvite').getAttribute('href'),'https://t.me/botinvite/own_test');
    await text.fill('Черновик прежнего сеанса');
    await save.click(); await ready();
    const oldCalls=posts.length;
    await page.evaluate(()=>{tg.initData='changed-fixture';window.dispatchEvent(new Event('focus'));});
    assert.equal(await dialog.isVisible(),false);
    assert.equal(await dialog.locator('#botSettingsFields input').count(),0);
    assert.equal(await dialog.locator('#botSettingsInvite').getAttribute('href'),null);
    await reply(true);
    await page.waitForFunction(()=>!BOT_SETTINGS.saving.size);
    assert.equal(posts.length,oldCalls);
    const pastReads=reads;
    assert.equal(await page.getByRole('button',{name:/Настройки Telegram/}).count(),0,'old card must be retired');
    await oldEntry.evaluate(button=>button.click());
    assert.equal(await dialog.isVisible(),false,'stale card may not reopen settings');
    assert.equal(reads,pastReads);
    await page.evaluate(()=>openBot(77));
    await clickEntry(); await text.waitFor();
    assert.equal(reads,pastReads+1,'freshly opened own card still works');
    for (const bad of [{ok:true}, {ok:false,applied:{inline_query_placeholder:'Нужна сверка'}},
      {ok:true,applied:{inline_query_placeholder:'Иное значение'}}, 'bad-json', 'empty']) {
      receipt=bad;
      await text.fill('Нужна сверка');
      const priorReads=reads, beforeWrites=posts.length;
      await save.click(); await ready(); await reply(true); await awaitPosts(beforeWrites+1);
      await status.getByText('Telegram не подтвердил настройки. Обновите их перед повтором.',{exact:true}).waitFor({timeout:1600});
      assert.equal(await text.inputValue(),'Нужна сверка');
      assert.equal(await page.evaluate(()=>document.activeElement.id),'botSettingsRefresh');
      assert.equal(await save.isDisabled(),true);
      await text.fill('Сохранённый черновик');
      assert.equal(await save.isDisabled(),true);
      await page.evaluate(()=>saveBotSettings());
      assert.equal(posts.length,beforeWrites+1);
      assert.equal(reads,priorReads,'неподтверждённый ответ не выдаётся за успешный перечитанный снимок');
      const beforeRefresh=await page.evaluate(()=>BOT_SETTINGS.sequence);
      await dialog.getByRole('button',{name:'Обновить'}).click(); await ready(); await reply(true);
      // The old input already contains this value. Wait for the new form and its read.
      await page.waitForFunction(sequence=>BOT_SETTINGS.sequence>sequence &&
        document.querySelector('#botSetting_0')?.value==='Нужна сверка' &&
        !BOT_SETTINGS.unconfirmed, beforeRefresh);
      assert.equal(reads,priorReads+1);
      await text.fill('Валидная правка');
    }
    receipt=null;
    const start=posts.length, readsBeforeSave=reads;
    await save.click(); await ready();
    // Disabled Save and the draft text are both visible before the receipt.
    held=true;
    await reply(true); await awaitPosts(start+1);
    assert.equal(await text.inputValue(),'Валидная правка');
    assert.equal(await save.isDisabled(),true);
    assert.equal(reads,readsBeforeSave,'no refresh before the save response');
    held=false; pending.shift()();
    // Sample the completed save and its one reconciliation read, not the draft.
    await page.waitForFunction(()=>!BOT_SETTINGS.saving.size);
    assert.equal(reads,readsBeforeSave+1,'an exact save receipt refreshes the owned dialog once');
    assert.equal(await text.inputValue(),'Валидная правка');
    assert.equal(await save.isDisabled(),true);
    const readsBeforeNav=reads, writesBeforeNav=posts.length;
    await page.evaluate(()=>goTab('home'));
    assert.equal(await dialog.isVisible(),false);
    assert.equal(await dialog.locator('#botSettingsFields input').count(),0);
    assert.equal(await dialog.locator('#botSettingsInvite').getAttribute('href'),null);
    assert.equal(reads,readsBeforeNav);
    assert.equal(posts.length,writesBeforeNav);
    assert.deepEqual(errors,[]);
    console.log(`OK ${width} ${theme}: keyboard cancellation, one POST, frozen input, draft recovery, no forced reopening or stale session settings`);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
