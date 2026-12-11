import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'infr-bot-note-'));
let browser;
try{
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    const p=await browser.newPage({viewport:{width,height:840},serviceWorkers:'block'});
    const writes=[], errors=[];
    let response, renewOnce=false, nextAuth=null, lateRead=null;
    const renewed=[];
    p.on('pageerror',e=>errors.push(e.message));
    await p.route('**/*',async r=>{
      const req=r.request(),u=new URL(req.url());
      if(u.hostname!=='notes.test')return r.abort();
      if(u.pathname.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
      if(u.pathname.startsWith('/api/')){
        const m=u.pathname.match(/^\/api\/miniapp\/bot\/(101|202)\/note$/);
        if(m){
          if(req.method()==='GET'){
            if(renewOnce){renewOnce=false;return r.fulfill({status:401,json:{}});}
            if(nextAuth){renewed.push(req.headers().authorization);nextAuth=null;}
            if(lateRead){const release=lateRead;lateRead=null;await release();}
            return r.fulfill({json:{note:'Saved '+m[1]}});
          }
          assert.equal(req.method(),'PUT');
          writes.push([m[1],req.postDataJSON()]);
          const result=await new Promise(resolve=>{response=resolve;});
          return r.fulfill(result);
        }
        if(u.pathname==='/api/miniapp/auth')return r.fulfill({json:{token:nextAuth||'fixture',user_id:1}});
        const b=u.pathname.match(/^\/api\/miniapp\/bot\/(101|202)$/);
        if(b)return r.fulfill({json:{bot:{bot_id:Number(b[1]),first_name:'Бот '+b[1],is_active:true,is_owned:true},
          active_subscribers:0,total_subscribers:0,active_funnels:0,auto_replies:0}});
        return r.fulfill({json:{ok:true}});
      }
      const file=path.resolve(out,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return r.fulfill({status:404});
      return r.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await p.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{}, wa={initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},
        platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      window.noteFixtureWA=wa;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    });
    p.setDefaultTimeout(5500);
    await p.goto('http://notes.test/miniapp/');
    const view=p.locator('#s-botnote'), input=view.locator('#noteText'), save=view.locator('#botNoteSave');
    const open=async id=>{
      await p.evaluate(id=>{BOTS=[{bot_id:id,first_name:'Бот '+id,is_owned:true,is_active:true}];return openBot(id)},id);
      const detail=p.locator('#s-botdetail');
      await detail.locator('summary').filter({hasText:/^Инструменты/}).click();
      await detail.getByText('Заметка',{exact:true}).click();
      await p.waitForFunction(i=>document.querySelector('#noteText').value==='Saved '+i,id);
    };
    const ready=async n=>{
      for(let i=0;i<150&&writes.length<n;i++)await p.waitForTimeout(10);
      assert.equal(writes.length,n);
      assert.equal(typeof response,'function');
    };
    let completed=0;
    const finish=async (code=200, good=true)=>{
      response({status:code,json:code===200?{ok:good}:{error:'Тестовый отказ'}});
      await p.waitForFunction(count=>window.completedNoteSaves===count,++completed);
    };
    await open(101);
    await p.evaluate(()=>{
      window.completedNoteSaves=0;
      const actual=saveBotNote;
      saveBotNote=async(...args)=>{
        try{return await actual(...args);}
        finally{window.completedNoteSaves++;}
      };
    });
    await input.fill('first synthetic draft');
    await save.click(); await ready(1);
    await p.evaluate(()=>back());
    await open(202);
    await input.fill('second synthetic draft');
    await finish();
    assert.equal(await view.isVisible(),true);
    assert.equal(await input.inputValue(),'second synthetic draft');
    assert.deepEqual(writes,[['101',{note:'first synthetic draft'}]]);

    await save.click(); await ready(2);
    await p.waitForTimeout(1250);
    assert.equal(await save.isDisabled(),true,'slow write cannot be unlocked by the generic button timer');
    await finish(409);
    await view.getByText(/Тестовый отказ/).waitFor();
    assert.equal(await input.inputValue(),'second synthetic draft');
    assert.equal(await save.isEnabled(),true);
    await save.click(); await ready(3); await finish(200,false);
    await view.getByText(/Не удалось подтвердить сохранение/).waitFor();
    assert.equal(await input.inputValue(),'second synthetic draft');
    assert.equal(await view.isVisible(),true);
    await save.click(); await ready(4); await finish();
    assert.equal(await view.isVisible(),false);
    // A successful same-proof 401 renewal must not retire the active editor.
    renewOnce=true;nextAuth='renewed-fixture';
    await open(202);
    assert.deepEqual(renewed,['Bearer renewed-fixture']);
    await input.fill('old owner private draft');
    await p.evaluate(()=>{window.noteFixtureWA.initData='next-synthetic-proof';window.dispatchEvent(new Event('focus'));});
    assert.equal(await input.inputValue(),'','idle private draft cleared without another click');
    await view.getByText(/Сеанс изменился/).waitFor();
    assert.equal(await save.isDisabled(),true);
    assert.equal(await input.getAttribute('placeholder'),'');
    await p.evaluate(()=>saveBotNote());
    assert.equal(writes.length,4);

    // A delayed response admitted in the old view cannot reveal its note.
    await p.evaluate(()=>back());
    let releaseRead, enteredRead;
    const entered=new Promise(resolve=>{enteredRead=resolve;});
    lateRead=()=>{enteredRead();return new Promise(resolve=>{releaseRead=resolve;});};
    await p.evaluate(()=>{void openBotNote(101);});
    await entered;
    await p.evaluate(()=>{window.noteFixtureWA.initData='third-synthetic-proof';window.dispatchEvent(new Event('pageshow'));});
    await view.getByText(/Сеанс изменился/).waitFor();
    releaseRead();
    await p.waitForTimeout(240);
    assert.equal(await input.inputValue(),'');
    assert.equal(await save.isDisabled(),true);
    assert.equal(writes.length,4);
    await p.evaluate(()=>back());
    assert.equal(await input.inputValue(),'');
    assert.deepEqual(errors,[]);
    console.log(width,'exact note destination and current draft preserved');
    await p.close();
  }
}finally{
  await browser?.close();fs.rmSync(out,{recursive:true,force:true});
}
