import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const baseline = process.argv.includes('--baseline');
const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-cs-panel-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, color] of [[320,'dark'], [390,'light']]) {
    const page = await browser.newPage({viewport:{width,height:640},serviceWorkers:'block'});
    page.setDefaultTimeout(8000);
    const errors = [], posts = [];
    let ownerProof='stub', next401=false, renewalReads=0, auths=0;
    let nextLatePost=null;
    page.on('pageerror', error => errors.push(error.message));
    let staleBegin, staleRelease, postBegin, postRelease;
    const staleStarted = new Promise(resolve=>{ staleBegin=resolve; });
    const staleGate = new Promise(resolve=>{ staleRelease=resolve; });
    const postStarted = new Promise(resolve=>{ postBegin=resolve; });
    const postGate = new Promise(resolve=>{ postRelease=resolve; });
    let reopenBegin, reopenRelease, channelReads = 0;
    const reopenStarted = new Promise(resolve=>{ reopenBegin=resolve; });
    const reopenGate = new Promise(resolve=>{ reopenRelease=resolve; });
    const labels = Object.fromEntries(Array.from({length:12},(_,i)=>['fixture_right_'+i,'Разрешение '+i]));
    const getData = id => ({
      settings: {title:id === '21' ? 'Старый канал' : 'Новая группа', is_group:id === '22',
        username:id === '21' ? 'first_channel' : 'fresh_group',
        noforwards:false, join_request:false, reactions:'some', ttl:172800,
        linked_chat_id:0, members:104, admins:1, banned:0, requests_pending:0,
        permissions:Object.fromEntries(Object.keys(labels).map(k=>[k,true]))},
      perm_labels:labels,groups:[],
    });
    const data = {'21':getData('21'),'22':getData('22')};
    await page.route('**/*', async route => {
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if (url.hostname !== 'channelsettings.test') return route.abort();
      if (p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (p === '/api/miniapp/auth') {
        auths++;
        ownerProof=req.postDataJSON().initData;
        return route.fulfill({json:{token:renewalReads?'renewed-stub':'stub',user_id:1}});
      }
      if (p === '/api/miniapp/channel/21') {
        return route.fulfill({json:{channel:{channel_id:21,channel_id_text:'21',title:'Своя карточка',role:'owner'}}});
      }
      const m=p.match(/^\/api\/miniapp\/channel\/(21|22|23)\/settings$/);
      if (m) {
        const id=m[1];
        if (req.method()==='POST') {
          const body=req.postDataJSON();
          posts.push([id,body]);
          if(nextLatePost && body.key==='ttl'){
            const late=nextLatePost;
            nextLatePost=null;
            late.mark();
            await late.gate;
            return route.fulfill({status:401,json:{error:'closed fixture'}});
          }
          if (baseline) return route.fulfill({json:{settings:data[id].settings}});
          if (body.key === 'noforwards') {
            postBegin();
            await postGate;
          }
          if (body.key === 'join_request') {
            reopenBegin();
            await reopenGate;
          }
          if (body.key==='slowmode') return route.fulfill({status:400,json:{error:'Недостаточно прав'}});
          data[id].settings = {...data[id].settings,[body.key]:body.value};
          return route.fulfill({json:{settings:data[id].settings}});
        }
        if (id==='21') channelReads++;
        if(id==='22' && next401){
          next401=false;
          renewalReads++;
          return route.fulfill({status:401,json:{error:'expired fixture'}});
        }
        if (id==='21' && staleBegin) {
          staleBegin();
          staleBegin=null;
          await staleGate;
        }
        if (id==='23') return route.fulfill({status:404,json:{error:'Нет ресурса'}});
        return route.fulfill({json:data[id]});
      }
      if (p.startsWith('/api/')) return route.fulfill({json:{ok:true,items:[],total:0}});
      const asset=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if (!asset.startsWith(output+path.sep)||!fs.existsSync(asset)) return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:asset,contentType:types[path.extname(asset)]});
    });
    await page.addInitScript(colorScheme=>{
      if (window.top!==window.self) return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme,
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        showConfirm:(msg,callback)=>{ window.fixtureCsConfirm=callback; },
        openTelegramLink:url=>{window.fixtureCsOpened=url;},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },color);
    await page.goto('http://channelsettings.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(()=>window.__appBooted===true);
    const modal=page.locator('#csMbg');
    await page.evaluate(()=>{ window.oldCs=openChSettings(21); });
    await staleStarted;
    await page.evaluate(()=>openChSettings(22));
    await modal.getByText('Новая группа',{exact:true}).waitFor();
    const controls = await modal.locator('input:visible, select:visible').count();
    staleRelease();
    await page.evaluate(()=>window.oldCs);
    const staleTitle = await modal.getByText('Старый канал',{exact:true}).isVisible();
    console.log(JSON.stringify({width,color,controls,staleTitle}));
    if (!baseline) {
      assert.equal(staleTitle,false);
      assert.ok(controls<=5);
      const unknownTtl = modal.getByRole('combobox',{name:'Автоудаление сообщений'});
      assert.equal(await unknownTtl.locator('option:checked').textContent(),'Текущее: 172800 сек.');
      assert.equal(await unknownTtl.locator('option:checked').evaluate(option => option.disabled),true);
      assert.equal(await modal.getByRole('button',{name:'t.me/fresh_group ↗'}).isVisible(),true);
      const save = modal.getByRole('button',{name:'Сохранить адрес'});
      await modal.getByRole('textbox',{name:'Публичный адрес'}).fill('https://example.com/invalid');
      await save.click();
      await modal.getByText('Адрес начинается с латинской буквы',{exact:false}).waitFor();
      assert.equal(posts.length,0);
      await modal.getByRole('textbox',{name:'Публичный адрес'}).fill('');
      await save.click();
      await page.waitForFunction(()=>!!window.fixtureCsConfirm);
      await page.evaluate(()=>openChSettings(21));
      await page.evaluate(()=>{ window.fixtureCsConfirm(true);window.fixtureCsConfirm=null; });
      await modal.getByText('Старый канал',{exact:true}).waitFor();
      assert.equal(posts.length,0);
      // While one mutation is pending, controls are disabled. The draft survives a successful save.
      await modal.getByRole('textbox',{name:'Публичный адрес'}).fill('https://t.me/changed_name');
      await modal.getByRole('checkbox',{name:'Запретить копирование',exact:false}).check();
      await postStarted;
      assert.equal(await save.isDisabled(),true);
      postRelease();
      await modal.getByText('Изменение применено',{exact:true}).waitFor();
      assert.equal(await modal.getByRole('textbox',{name:'Публичный адрес'}).inputValue(),'https://t.me/changed_name');
      await save.click();
      await modal.getByText('Изменение применено',{exact:true}).waitFor();
      assert.deepEqual(posts.map(([id,body])=>[id,body.key,body.value]),
        [['21','noforwards',true],['21','username','changed_name']]);
      await modal.getByRole('checkbox',{name:'Вступление по заявке',exact:false}).check();
      await reopenStarted;
      const readCount = channelReads;
      await page.evaluate(()=>{window.csReopened=openChSettings(21);});
      await modal.getByText('Загружаем настройки…',{exact:true}).waitFor();
      assert.equal(channelReads,readCount);
      reopenRelease();
      await page.evaluate(()=>window.csReopened);
      assert.equal(channelReads,readCount+1);
      assert.equal(await modal.getByRole('checkbox',{name:'Вступление по заявке',exact:false}).isChecked(),true);
      await page.evaluate(()=>openChSettings(22));
      await modal.getByRole('button',{name:'Группа',exact:true}).click();
      await modal.getByRole('combobox',{name:'Медленный режим',exact:false}).selectOption('30');
      await modal.getByText('Недостаточно прав',{exact:false}).waitFor();
      assert.equal(await modal.getByRole('combobox',{name:'Медленный режим',exact:false}).inputValue(),'0');
      await modal.getByRole('button',{name:'Разрешения',exact:true}).click();
      assert.equal(await modal.getByRole('checkbox',{name:'Разрешение 0',exact:true}).isVisible(),true);
      assert.equal(await modal.getByRole('textbox',{name:'Публичный адрес'}).count(),0);
      await page.evaluate(()=>openChSettings(23));
      await modal.getByRole('button',{name:'Повторить',exact:true}).waitFor();
      await modal.getByRole('button',{name:'Закрыть',exact:true}).click();
      if(!process.env.CS_SCOPE_ONLY) {
        next401=true;
        await page.evaluate(()=>openChSettings(22));
        await modal.getByText('Новая группа',{exact:true}).waitFor();
        assert.equal(ownerProof,'stub');
        assert.equal(await page.evaluate(()=>TK),'renewed-stub');
        await modal.getByRole('button',{name:'t.me/fresh_group ↗'}).click();
        assert.equal(await page.evaluate(()=>window.fixtureCsOpened),'https://t.me/fresh_group');
        await modal.getByRole('button',{name:'Закрыть',exact:true}).click();
        assert.equal(await modal.locator('#csUsername').count(),0);
        await page.evaluate(()=>openChSettings(22));
        await modal.getByText('Новая группа',{exact:true}).waitFor();
        let mark, release;
        const met=new Promise(resolve=>{mark=resolve;});
        nextLatePost={mark,gate:new Promise(resolve=>{release=resolve;})};
        const prevPosts=posts.length, prevAuths=auths;
        await modal.getByRole('combobox',{name:'Автоудаление сообщений'}).selectOption('86400');
        await met;
        const waiting=page.evaluate(()=>_csWrites.get('22').done);
        await modal.getByRole('button',{name:'Закрыть',exact:true}).click();
        release();
        await waiting;
        assert.equal(posts.length,prevPosts+1);
        assert.equal(auths,prevAuths);
        assert.equal(await modal.locator('#csUsername').count(),0);
      }
      await page.evaluate(()=>openChannel(21));
      const settingsEntry=page.locator('#chd-body').getByRole('button',{name:/Настройки/});
      await settingsEntry.click();
      await modal.getByText('Старый канал',{exact:true}).waitFor();
      await modal.getByRole('textbox',{name:'Публичный адрес'}).fill('');
      await modal.getByRole('button',{name:'Сохранить адрес'}).click();
      await page.waitForFunction(()=>!!window.fixtureCsConfirm);
      const writesBefore=posts.length;
      const readsBefore=channelReads;
      await page.evaluate(()=>{tg.initData='different-fixture';window.dispatchEvent(new Event('focus'));});
      assert.equal(await modal.isVisible(),false);
      assert.equal(await modal.locator('#csUsername').count(),0);
      await page.evaluate(()=>{window.fixtureCsConfirm(true);window.fixtureCsConfirm=null;});
      assert.equal(posts.length,writesBefore);
      await settingsEntry.click();
      assert.equal(await modal.isVisible(),false);
      assert.equal(channelReads,readsBefore);
      await page.evaluate(()=>openChannel(21));
      await settingsEntry.click();
      await modal.getByText('Старый канал',{exact:true}).waitFor();
      assert.equal(channelReads,readsBefore+1);
      await page.evaluate(()=>goTab('home'));
      assert.equal(await modal.isVisible(),false);
      assert.equal(await modal.locator('#csUsername').count(),0);
      assert.equal(channelReads,readsBefore+1);
      assert.equal(posts.length,writesBefore);
      assert.deepEqual(errors,[]);
    }
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
