// Isolated UI fixture: no real sessions, PINs or writes leave localhost interception.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'bot-profile-preview-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    process.env.BOT_CATALOGUE_SOURCE_DIR || path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});

async function fixture(t,width,challenge) {
  const page=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>page.close());
  const reads=[],writes=[],attempts=[],renewal=[],verification=[];
  let authCount=0;
  const tap=async(id)=>page.locator(id).click();
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname;
    if(u.hostname!=='fixture.invalid')return route.abort();
    if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(p==='/api/miniapp/auth'){
      if (++authCount===1) return route.fulfill({json:{token:'fixture-token'}});
      await new Promise(resolve=>renewal.push(async()=>{try{
        await route.fulfill({json:{token:'fixture-renewed'}});
      }finally{resolve();}}));
      return;
    }
    if(p==='/api/miniapp/bots')return route.fulfill({json:{bots:[{bot_id:45,bot_id_text:'45',first_name:'Fixture bot',is_active:true}],total:1}});
    if(p==='/api/miniapp/bots/profile_preview'){
      const body=req.postDataJSON();
      await new Promise(resolve=>reads.push({body,reply:async()=>{try{
        await route.fulfill({json:{after:{name:body.name},total:1,targets:[]}});
      }finally{resolve();}}}));
      return;
    }
    if(p==='/api/miniapp/bots/bulk_profile'){
      const sample={body:req.postDataJSON(),auth:req.headers().authorization};
      attempts.push(sample);
      if(attempts.length===1 && challenge==='reauth')return route.fulfill({status:401,json:{error:'Expired'}});
      if(attempts.length===1 && challenge==='pin')return route.fulfill({status:403,json:{need_pin:true}});
      writes.push(sample);
      return route.fulfill({json:{count:1}});
    }
    if(p==='/api/miniapp/owner/guard/verify'){
      verification.push(req.headers().authorization);
      return route.fulfill({json:{ok:true}});
    }
    if(p.startsWith('/api/'))return route.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    const item=path.resolve(temp,p.replace(/^\/miniapp\//,'')||'index.html');
    if(!item.startsWith(temp+path.sep)||!fs.existsSync(item)||!fs.statSync(item).isFile())return route.fulfill({status:404});
    return route.fulfill({path:item});
  });
  await page.addInitScript(()=>{
    const noop=()=>{};
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    const wa={initData:'fixture-signed',initDataUnsafe:{user:{id:1}},colorScheme:'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
      HapticFeedback:{impactOccurred:noop,selectionChanged:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await page.goto('https://fixture.invalid/miniapp/');
  await page.locator('#botList').getByText('Fixture bot',{exact:true}).waitFor({state:'attached'});
  await page.evaluate(()=>{
    goTab('bots');
    window.fixtureConfirms=[];
    window.fixtureSubmits=[];
    const submit=window.submitBotProfileEdit;
    window.submitBotProfileEdit=()=>{const result=submit();window.fixtureSubmits.push(result);return result;};
    window.askConfirm=msg=>new Promise(resolve=>window.fixtureConfirms.push({msg,resolve}));
    BOT_SEL.add(45);
    openBotProfileEdit();
  });
  const input=async(name)=>{
    await page.locator('#bpName').fill(name);
    await tap('#bpBtn');
    for(let i=0;i<300&&!reads.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(reads.length,1);
    assert.equal(reads[0].body.name,name);
    return reads.shift();
  };
  const reopen=()=>page.evaluate(()=>{closeModal('mo-bot-profile');openBotProfileEdit();});
  const confirm=(name,yes)=>page.evaluate(({name,yes})=>{
    const p=window.fixtureConfirms.find(x=>x.msg.includes(name));
    if(!p)return false;
    p.resolve(yes);
    return true;
  },{name,yes});
  const seen=(name)=>page.waitForFunction(label=>window.fixtureConfirms.some(x=>x.msg.includes(label)),name,{timeout:3500});
  const finishAuth=async()=>{
    for(let i=0;i<300&&!renewal.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(renewal.length,1);
    return renewal.shift();
  };
  return {page,writes,input,reopen,seen,confirm,attempts,finishAuth,verification};
}

for(const width of [320,390]){
  test(`${width}px: reopen before preview, only the new form can confirm`,async t=>{
    const {page,writes,input,reopen,seen,confirm}=await fixture(t,width);
    const old=await input('Original preview');
    await reopen();
    await old.reply();
    const current=await input('Current preview');
    await current.reply();
    await seen('Current preview');
    assert.equal(await page.evaluate(()=>window.fixtureConfirms.length),1);
    assert.ok(await confirm('Current preview',true));
    await page.locator('#mo-bot-profile').waitFor({state:'hidden'});
    assert.deepEqual(writes,[{body:{bot_ids:[45],name:'Current preview'},auth:'Bearer fixture-token'}]);
  });
  test(`${width}px: reopen during confirmation, old decision is abandoned`,async t=>{
    const {page,writes,input,reopen,seen,confirm}=await fixture(t,width);
    await (await input('Original preview')).reply();
    await seen('Original preview');
    await reopen();
    const current=await input('Current preview');
    await current.reply();
    await seen('Current preview');
    assert.ok(await confirm('Original preview',true));
    assert.ok(await confirm('Current preview',false));
    await page.evaluate(()=>Promise.all(window.fixtureSubmits));
    assert.ok(await page.locator('#bpBtn').isEnabled());
    assert.deepEqual(writes,[]);
    assert.ok(await page.locator('#mo-bot-profile').isVisible());
  });
}


test('320px: same-session renewal cannot replay a closed form',async t=>{
  const {page,writes,input,reopen,seen,confirm,attempts,finishAuth}=await fixture(t,320,'reauth');
  await (await input('Old confirmed form')).reply();
  await seen('Old confirmed form');
  assert.ok(await confirm('Old confirmed form',true));
  const renew=await finishAuth();
  await reopen();
  await renew();
  await page.evaluate(()=>Promise.all(window.fixtureSubmits));
  assert.equal(attempts.length,1);
  assert.deepEqual(writes,[]);
  await (await input('Current renewed form')).reply();
  await seen('Current renewed form');
  assert.ok(await confirm('Current renewed form',true));
  await page.evaluate(()=>Promise.all(window.fixtureSubmits));
  assert.deepEqual(writes,[{body:{bot_ids:[45],name:'Current renewed form'},auth:'Bearer fixture-renewed'}]);
});

test('390px: live editor continues after same-session renewal',async t=>{
  const {page,writes,input,seen,confirm,attempts,finishAuth}=await fixture(t,390,'reauth');
  await (await input('Kept form')).reply();
  await seen('Kept form');
  assert.ok(await confirm('Kept form',true));
  await (await finishAuth())();
  await page.evaluate(()=>Promise.all(window.fixtureSubmits));
  assert.equal(attempts.length,2);
  assert.deepEqual(writes,[{body:{bot_ids:[45],name:'Kept form'},auth:'Bearer fixture-renewed'}]);
});

test('390px: PIN response cannot verify or replay for a closed form',async t=>{
  const {page,writes,input,reopen,seen,confirm,attempts,verification}=await fixture(t,390,'pin');
  await (await input('Form with PIN')).reply();
  await seen('Form with PIN');
  assert.ok(await confirm('Form with PIN',true));
  const pin=page.locator('#_apf');
  await pin.waitFor();
  await reopen();
  await pin.fill('123456');
  await page.locator('#_apo').click();
  await page.evaluate(()=>Promise.all(window.fixtureSubmits));
  assert.equal(attempts.length,1);
  assert.deepEqual(verification,[]);
  assert.deepEqual(writes,[]);
});
