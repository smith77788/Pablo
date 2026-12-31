// Actual Mobile Mini App entry, all data synthetic; no writes or Telegram access.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'accounts-preview-'));
let browser;
before(async()=>{
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    process.env.ACC_PREVIEW_SOURCE || 'mini_app',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();fs.rmSync(out,{recursive:true,force:true});});

const id='-1009999000000999';
const row=(name,num=27)=>({channel_id:num,title:name,type:'channel',member_count:1});
const response=(name,total,num)=>({channels:[row(name,num)],total});
for (const width of [320,390]) for (const ending of ['late-200','late-401','changed-proof','back-while-pending'])
test(width+'px Accounts channel preview '+ending,async t=>{
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  p.setDefaultTimeout(5500);
  const pending=[],writes=[],details=[],errors=[];
  let auth=0, hold=false;
  p.on('pageerror',e=>errors.push(e.message));
  await p.addInitScript(()=>{
    if(window.top!==window.self)return;
    const noop=()=>{};
    const app={initData:'fixture-preview-a',initDataUnsafe:{user:{id:18,first_name:'Fixture'}},
      colorScheme:'light',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,
      onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
      HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    window.__lzNoIdle=true;
    window.fixturePreviewApp=app;
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:app}),set:noop});
    localStorage.setItem('infragram_session_token','fixture-preview-session');
  });
  await p.route('**/*',r=>{
    const req=r.request(),u=new URL(req.url()),name=u.pathname;
    if(u.hostname!=='acc-preview.test')return r.abort();
    if(name.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(name==='/api/miniapp/auth'){auth++;return r.fulfill({json:{token:'fixture-preview-session',user_id:18}});}
    // App bootstrap's two benign utility POSTs stay in the synthetic harness.
    if(req.method()==='POST'&&['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(name))
      return r.fulfill({json:{ok:true}});
    if(name.startsWith('/api/')&&req.method()!=='GET'){writes.push(name);return r.abort();}
    if(name==='/api/miniapp/accounts')return r.fulfill({json:{accounts:[],page:{offset:0,limit:100,filtered_total:0,has_more:false}}});
    if(name==='/api/miniapp/channels'&&u.searchParams.get('limit')==='20'){
      if(!hold)return r.fulfill({json:response('Первое превью',1)});
      return new Promise(resolve=>pending.push(async(status,body)=>{
        try{await r.fulfill({status,json:body});}finally{resolve();}
      }));
    }
    if(name.startsWith('/api/miniapp/channel/')){
      details.push(name);
      return r.fulfill({json:{channel:{...row('Проверенный канал',Number(id)),channel_id_text:id},
        admins:[],bots:[],accounts:[],members:[],posts:[]}});
    }
    if(name.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],total:0}});
    const file=path.resolve(out,name.replace(/^\/miniapp\//,'')||'index.html');
    if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return r.fulfill({status:404});
    return r.fulfill({path:file});
  });
  t.after(async()=>{for(const cb of pending.splice(0))await cb(400,{}).catch(()=>{});await p.close();});
  await p.goto('http://acc-preview.test/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  await p.locator('#t-accounts').click();
  const box=p.locator('#chPreview');
  await box.getByText('Первое превью',{exact:true}).waitFor();
  const latestAuth=auth;
  await p.evaluate(()=>{CUR_CHANNELS=[{channel_id:137,title:'Отфильтрованный каталог'}];});
  const cache=()=>p.evaluate(()=>JSON.stringify(CUR_CHANNELS));
  const expected=await cache();
  hold=true;
  const start=async()=>{
    await p.evaluate(()=>{void loadAccounts();});
    for(let i=0;i<100&&!pending.length;i++)await new Promise(resolve=>setTimeout(resolve,15));
    const cb=pending.shift();
    assert.ok(cb,'preview request not held');return cb;
  };
  const old=await start(), newer=await start();
  assert.equal(await p.locator('#m-ch-cnt').textContent(),'','pending preview must clear the old count');
  const newerRow={...row('Свежий канал',Number(id)),channel_id_text:id};
  if(ending==='back-while-pending'){
    await p.evaluate(id=>{void openChannel(id);},id);
    await p.locator('#chd-name').getByText('Проверенный канал',{exact:true}).waitFor();
  }
  await newer(200,{channels:[newerRow],total:8});
  if(ending==='back-while-pending'){
    await p.waitForFunction(()=>document.getElementById('chPreview').textContent.includes('Свежий канал'));
    await p.evaluate(()=>back());
  }
  await box.getByText('Свежий канал',{exact:true}).waitFor();
  if(ending==='changed-proof'){
    await p.evaluate(()=>{fixturePreviewApp.initData='fixture-preview-b';dispatchEvent(new Event('focus'));});
    assert.doesNotMatch(await box.innerText(),/Свежий канал/);
  }
  await old(ending==='late-401'?401:200,response('Старый канал',3,19));
  await p.waitForTimeout(130);
  assert.doesNotMatch(await box.innerText(),/Старый канал/);
  assert.equal(await cache(),expected,'preview must not append to the authoritative catalogue');
  assert.equal(auth,latestAuth);
  if(ending!=='changed-proof'){
    assert.equal(await p.locator('#m-ch-cnt').textContent(),'8 каналов');
    await box.getByText('Свежий канал',{exact:true}).tap();
    await p.locator('#chd-name').getByText('Проверенный канал',{exact:true}).waitFor();
    const route='/api/miniapp/channel/'+id;
    assert.deepEqual(details,ending==='back-while-pending'?[route,route]:[route]);
  }else{
    assert.equal(await p.locator('#m-ch-cnt').textContent(),'','retired proof must clear the count');
    assert.deepEqual(details,[]);
  }
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
});
