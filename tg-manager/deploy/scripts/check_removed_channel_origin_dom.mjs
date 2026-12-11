// Production-lazy build; synthetic API only, no requests leave this browser.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {before,after,test} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

let out,browser;
const source=process.env.REMOVED_SOURCE_DIR || 'mini_app';
before(async()=>{
  out=fs.mkdtempSync(path.join(os.tmpdir(),'removed-channel-origin-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',source,out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(out)fs.rmSync(out,{recursive:true,force:true});});
const ID='9007199254740993';
function gate(){
  let started,release;
  const seen=new Promise(resolve=>{started=resolve;});
  const stopped=new Promise(resolve=>{release=resolve;});
  return {seen,started,stopped,release};
}
for(const width of [320,390])test(width+'px removed list quarantines stale account data and restore actions',async t=>{
  const p=await browser.newPage({viewport:{width,height:760},serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(8000);
  let readHold=null,writeHold=null,writeStatus=200;
  const posts=[],auth=[];
  await p.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),pathname=u.pathname;
    if(u.hostname!=='removed.test')return route.abort();
    if(pathname.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(pathname==='/api/miniapp/auth'){
      auth.push(req.method());return route.fulfill({json:{token:'fixture-a',user_id:1}});
    }
    if(pathname==='/api/miniapp/channels/removed'){
      const token=req.headers().authorization, label=token.endsWith('fixture-b')?'Карточка B':'Карточка A';
      if(readHold){const hold=readHold;readHold=null;hold.started();await hold.stopped;}
      return route.fulfill({json:{channels:[{channel_id_text:ID,title:label,can_restore:true}], total:1}});
    }
    if(pathname.endsWith('/restore')){
      posts.push([pathname,req.headers().authorization]);
      const status=writeStatus;
      if(writeHold){const hold=writeHold;writeHold=null;hold.started();await hold.stopped;}
      return route.fulfill({status,json:status===200?{ok:true}:{error:'Нет права вернуть канал'}});
    }
    if(pathname.startsWith('/api/'))return route.fulfill({json:{ok:true,channels:[],items:[],total:0}});
    const f=path.resolve(out,pathname.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(out+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return route.fulfill({status:404});
    return route.fulfill({path:f});
  });
  await p.addInitScript(()=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:'dark',
      themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    localStorage.setItem('infragram_session_token','fixture-a');
  });
  await p.goto('https://removed.test/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.__appBooted===true);
  const modal=p.locator('#mo-removed-channels'), list=modal.locator('#rmChList');
  const open=()=>p.evaluate(id=>openRemovedChannels(id),ID);
  const restore=()=>list.getByRole('button',{name:/Вернуть/});
  const change=(token,signal)=>p.evaluate(({token,signal})=>{
    TK=token;
    if(signal)window.dispatchEvent(new Event('focus'));
  },{token,signal});
  const heldRead=readHold=gate();
  await p.evaluate(id=>{window.readRemoved=openRemovedChannels(id);},ID);
  await heldRead.seen;
  await modal.getByRole('button',{name:'Закрыть'}).click();
  heldRead.release();
  await p.evaluate(()=>window.readRemoved);
  assert.doesNotMatch(await list.innerHTML(),/Карточка A/,'late closed response must not repopulate hidden markup');

  await open();
  await list.getByText('Карточка A',{exact:true}).waitFor();
  const old=await restore().elementHandle();
  await change('fixture-b',true);
  assert.equal(await modal.isVisible(),false);
  assert.doesNotMatch(await list.innerHTML(),/Карточка A/);
  await old.evaluate(el=>el.click());
  assert.deepEqual(posts,[]);

  await open();
  await list.getByText('Карточка B',{exact:true}).waitFor();
  const stalePost=writeHold=gate(), beforeAuth=auth.length;
  writeStatus=401;
  await restore().click();
  await stalePost.seen;
  await change('fixture-c',true);
  const staleResponse=p.waitForResponse(r=>r.url().endsWith('/restore')&&r.status()===401);
  stalePost.release();
  await staleResponse;
  await p.waitForTimeout(50);
  assert.equal(auth.length,beforeAuth,'stale 401 never refreshes or replays');
  assert.equal(posts.length,1);
  assert.equal(await modal.isVisible(),false);

  await open();
  writeStatus=403;
  const denied=p.waitForResponse(r=>r.url().endsWith('/restore')&&r.status()===403);
  await restore().click();
  await denied;
  await p.getByText(/Нет права вернуть канал/).waitFor();
  assert.equal(await modal.isVisible(),true);
  await p.waitForFunction(()=>!document.querySelector('#rmChList [data-restore-channel]').disabled);

  writeStatus=200;
  const accepted=writeHold=gate();
  await p.evaluate(()=>{
    const button=document.querySelector('#rmChList [data-restore-channel]');
    window.acceptedRestore=restoreRemovedChannel(button.dataset.restoreChannel,button);
  });
  await accepted.seen;
  await modal.getByRole('button',{name:'Закрыть'}).click();
  await open();
  await restore().click(); // same-owner newer view must not start a duplicate
  assert.equal(posts.length,3);
  await modal.getByRole('button',{name:'Закрыть'}).click();
  accepted.release();
  await p.evaluate(()=>window.acceptedRestore);
  assert.equal(await modal.isVisible(),false,'late accepted response cannot reopen a closed modal');

  await open();
  const currentResponse=p.waitForResponse(r=>r.url().endsWith('/restore')&&r.status()===200);
  await restore().click();
  await currentResponse;
  assert.deepEqual(posts,[
    ['/api/miniapp/channel/'+ID+'/restore','Bearer fixture-b'],
    ['/api/miniapp/channel/'+ID+'/restore','Bearer fixture-c'],
    ['/api/miniapp/channel/'+ID+'/restore','Bearer fixture-c'],
    ['/api/miniapp/channel/'+ID+'/restore','Bearer fixture-c'],
  ]);
  await list.getByText('Карточка A',{exact:true}).waitFor();
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
});
