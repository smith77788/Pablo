import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output=fs.mkdtempSync(path.join(os.tmpdir(),'infragram-botnote-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',output]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const width of (process.env.NOTE_WIDTH?[Number(process.env.NOTE_WIDTH)]:[320,390])) {
    const page=await browser.newPage({viewport:{width,height:750},serviceWorkers:'block'});
    page.setDefaultTimeout(5000);
    const issues=[], writes=[], stops=[], readHolds=[], reads=[];
    const stored={'73':'Alpha note','74':'Beta note'};
    let mode='', writeMode='ok', auth=0, stale=[];
    page.on('pageerror',e=>issues.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url()),p=u.pathname;
      if(u.hostname!=='notes.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({body:'',contentType:'application/javascript'});
      if(p==='/api/miniapp/auth'){auth++;return route.fulfill({json:{token:'note-fixture',user_id:1}});}
      const hit=p.match(/^\/api\/miniapp\/bot\/(73|74)(\/note)?$/);
      if(hit){
        const name=hit[1]==='73'?'Alpha':'Beta';
        if(!hit[2])return route.fulfill({json:{bot:{bot_id:Number(hit[1]),username:name.toLowerCase()+'_fixture_bot',first_name:name,is_owned:true,is_active:true}}});
        if(req.method()==='PUT'){
          const body=req.postDataJSON(); writes.push([hit[1],body]);
          if(writeMode==='hold'||writeMode==='reauth')await new Promise(res=>stops.push(res));
          if(writeMode==='reauth')return route.fulfill({status:401,json:{error:'Unauthorized'}});
          if(writeMode==='bad')return route.fulfill({json:{}});
          stored[hit[1]]=body.note;
          return route.fulfill({json:{ok:true}});
        }
        reads.push(hit[1]);
        if(mode==='hold')await new Promise(res=>{stale.push(hit[1]);readHolds.push(res);});
        if(mode==='bad')return route.fulfill({json:{}});
        if(mode==='missing')return route.fulfill({status:404,json:{error:'Не найдено'}});
        return route.fulfill({json:{note:stored[hit[1]]}});
      }
      if(p.startsWith('/api/'))return route.fulfill({json:{ok:true,items:[],total:0}});
      const f=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!f.startsWith(output+path.sep)||!fs.existsSync(f))return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:f,contentType:types[path.extname(f)]});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const webapp={initData:'synthetic-proof-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:webapp}),set:noop});
    });
    await page.goto('http://notes.test/miniapp/');
    await page.waitForFunction(()=>window.__appBooted&&TK==='note-fixture');
    const card=page.locator('#s-botdetail'),screen=page.locator('#s-botnote'), field=screen.locator('#noteText');
    const save=screen.locator('button[onclick="saveBotNote()"]');
    const note=async id=>{
      await page.evaluate(id=>openBot(id),id);
      await card.locator('summary').filter({hasText:'Инструменты'}).click();
      await card.getByRole('button',{name:/Заметка/}).click();
      await screen.waitFor();
    };
    const open=async(id,name)=>{
      await note(id);
      await page.waitForFunction(s=>document.querySelector('#noteText').value===s,name+' note');
    };
    const until=async fn=>{for(let i=0;i<150&&!fn();i++)await new Promise(r=>setTimeout(r,20));assert.ok(fn());};
    if(process.env.NOTE_BASELINE){
      writeMode='hold'; await open(73,'Alpha'); await field.fill('Alpha draft'); await save.click(); await until(()=>stops.length);
      await page.evaluate(()=>back()); await open(74,'Beta');
      stops.shift()(); await screen.waitFor({state:'hidden'});
      assert.equal(await screen.isVisible(),true,'old save closed current bot note');
    }
    mode='bad'; await note(73);
    await page.waitForFunction(()=>document.querySelector('#noteText').placeholder!=='Загрузка заметки…');
    assert.equal(await field.evaluate(e=>e.readOnly),true); assert.equal(await save.isDisabled(),true);
    await page.evaluate(()=>saveBotNote()); assert.deepEqual(writes,[]);
    mode=''; await screen.getByRole('button',{name:'Повторить'}).click();
    await page.waitForFunction(()=>document.querySelector('#noteText').value==='Alpha note');
    assert.equal(await save.isDisabled(),false);

    writeMode='bad';
    await field.fill('Unconfirmed draft');
    await save.click();
    await screen.getByText(/Не удалось подтвердить сохранение/).waitFor();
    assert.equal(await field.inputValue(),'Unconfirmed draft');
    assert.equal(writes.length,1);
    await page.evaluate(()=>back());
    writeMode='hold'; await open(73,'Alpha'); await field.fill('Alpha draft');
    await page.evaluate(()=>{window.firstNote=saveBotNote(); window.dupNote=saveBotNote();});
    await until(()=>stops.length===1);
    assert.equal(await save.isDisabled(),true);
    await page.evaluate(()=>back()); await open(74,'Beta'); await field.fill('Beta draft');
    stops.shift()(); await page.evaluate(()=>Promise.all([window.firstNote,window.dupNote]));
    assert.equal(await screen.isVisible(),true);
    assert.equal(await field.inputValue(),'Beta draft');
    assert.deepEqual(writes,[['73',{note:'Unconfirmed draft'}],['73',{note:'Alpha draft'}]]);

    const beforeAuth=auth;
    writeMode='reauth'; await page.evaluate(()=>{window.scopedNote=saveBotNote();});
    await until(()=>stops.length===1);
    await page.evaluate(()=>{tg.initData="synthetic-proof-b"; dispatchEvent(new Event("storage"));});
    stops.shift()(); await page.evaluate(()=>window.scopedNote);
    assert.equal(auth,beforeAuth);
    assert.equal(await field.inputValue(),''); assert.equal(await save.isDisabled(),true);
    await page.evaluate(async()=>{back();await _reAuth();});
    mode='hold'; await note(73); await until(()=>readHolds.length===1);
    await page.evaluate(()=>back()); mode=''; await open(74,'Beta');
    readHolds.shift()(); await new Promise(r=>setTimeout(r,80));
    assert.equal(await field.inputValue(),'Beta note'); assert.deepEqual(stale,['73']);
    writeMode='ok'; await field.fill(''); await save.click(); await card.waitFor();
    assert.deepEqual(writes.at(-1),['74',{note:''}]);

    // The card action menu passes a decimal string instead of a JS number.
    await page.evaluate(()=>openBot(73));
    await card.getByRole('button',{name:'Действия ресурса'}).click();
    await page.locator('#resourceActionsMore summary').click();
    await page.locator('#resourceActions').getByRole('button',{name:'Заметка',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('#noteText').value==='Alpha draft');
    writeMode='hold'; await field.fill('Committed when reopened'); await save.click();
    await until(()=>stops.length===1);
    await page.evaluate(()=>back());
    const previousReads=reads.length;
    await note(73);
    assert.equal(await save.isDisabled(),true);
    assert.equal(await field.inputValue(),'');
    assert.equal(reads.length,previousReads);
    stops.shift()();
    await page.waitForFunction(()=>document.querySelector('#noteText').value==='Committed when reopened');
    assert.equal(reads.length,previousReads+1);
    await page.evaluate(()=>goTab('bots'));
    assert.equal(await field.inputValue(),'');
    assert.equal(await save.isDisabled(),true);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    assert.deepEqual(issues,[]);
    console.log('bot note origin '+width+' passed');
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
