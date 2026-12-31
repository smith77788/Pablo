// Real full/lazy Mini App; all authentication and settings responses are synthetic.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'vault-settings-scope-'));
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import os,sys; build_dir(sys.argv[1],sys.argv[2],lazy=os.environ.get("VAULT_SETTINGS_FULL")!="1")',process.env.VAULT_SETTINGS_SOURCE_DIR||'mini_app',temp]);
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});
const prefs=(deleted=false,edited=true)=>({connected:true,can_reply:true,viewer_id:1,owner_id:1,read_only:false,notify_deleted:deleted,notify_edited:edited});
const del=p=>p.locator('#vsetDel'), edit=p=>p.locator('#vsetEdit');
const dialog=p=>p.locator('#mo-vault-settings');
async function fixture(t,width,paired){
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,colorScheme:width===320?'dark':'light',serviceWorkers:'block'});
  t.after(()=>p.close());p.setDefaultTimeout(5000);
  const writes=[],reads=[];let holdRead=false,holdWrite=false,currentPrefs=prefs(),auths=0;
  const next=async list=>{for(let i=0;i<350&&!list.length;i++)await new Promise(r=>setTimeout(r,10));assert.ok(list.length,'Expected intercepted request');return list.shift();};
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(['/api/miniapp/auth','/api/miniapp/pair/exchange'].includes(route))return r.fulfill({json:{token:++auths===1?'fixture-original':'fixture-renewed'}});
    if(route==='/api/miniapp/vault/status'){
      if(!holdRead)return r.fulfill({json:u.searchParams.get('owner_id')==='2'?{...prefs(),owner_id:2,read_only:true}:currentPrefs});
      return new Promise(resolve=>reads.push({reply:async(json,status=200)=>{await r.fulfill({json,status});resolve();}}));
    }
    if(route==='/api/miniapp/vault/settings'&&req.method()==='POST'){
      const entry={auth:req.headers().authorization,owner:u.searchParams.get('owner_id'),body:req.postDataJSON()};
      writes.push(entry);
      if(!holdWrite)return r.fulfill({json:entry.body});
      return new Promise(resolve=>{entry.reply=async(json,status=200)=>{await r.fulfill({json,status});resolve();};});
    }
    if(route.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],chats:[],counts:{},rows:[],stats:{},bots:[]}});
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(({width,paired})=>{
    if(window.top!==window.self)return;window.__lzNoIdle=true;
    const noop=()=>{};if(paired)localStorage.setItem('ig_device_token','fixture-device');
    const wa={initData:paired?'':'fixture-proof',initDataUnsafe:paired?{}:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop,selectionChanged:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },{width,paired});
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  await p.evaluate(()=>openVault());
  await p.waitForFunction(()=>VAULT_OWNER_ID===1&&VAULT_VIEWER_ID===1);
  return {p,writes,reads,next,holdRead:()=>{holdRead=true;},holdWrite:()=>{holdWrite=true;},setPrefs:value=>{currentPrefs=value;}};
}
async function open(p){await p.locator('#vaultSettingsBtn').click();await dialog(p).waitFor();}
async function ready(p){await p.waitForFunction(()=>!document.getElementById('vsetDel').disabled&&document.getElementById('vsetDel').dataset.loaded==='1');}
for(const width of [320,390]){
  test(`${width}px Telegram proof can load own notification settings`,async t=>{
    const {p,writes}=await fixture(t,width,false);await open(p);await ready(p);
    assert.equal(await del(p).isChecked(),false);assert.equal(await edit(p).isChecked(),true);assert.deepEqual(writes,[]);
  });
  test(`${width}px retired credential cannot submit stale checkboxes`,async t=>{
    const {p,writes}=await fixture(t,width,true);await open(p);await ready(p);
    await p.evaluate(()=>{localStorage.setItem('ig_device_token','fixture-new-device');TK='fixture-new-bearer';_deviceProof=_editorProof();});
    await del(p).check();await p.waitForTimeout(100);
    assert.equal(writes.length,0,'old form sent a write under a new credential');
    assert.equal(await del(p).isDisabled(),true);
  });
  test(`${width}px newer opening owns the read result`,async t=>{
    const {p,reads,next,writes,holdRead}=await fixture(t,width,true);holdRead();
    await open(p);const old=await next(reads);
    await p.evaluate(()=>{closeModal('mo-vault-settings');window.secondRead=openVaultSettings();});
    const fresh=await next(reads);await fresh.reply(prefs(true,false));await p.evaluate(()=>window.secondRead);await ready(p);
    await old.reply(prefs(false,true));await p.waitForTimeout(100);
    assert.equal(await del(p).isChecked(),true);assert.equal(await edit(p).isChecked(),false);assert.deepEqual(writes,[]);
  });
  test(`${width}px mismatched write acknowledgement requires a new read`,async t=>{
    const {p,writes,holdWrite}=await fixture(t,width,true);await open(p);await ready(p);holdWrite();
    await del(p).check();for(let i=0;i<100&&!writes[0]?.reply;i++)await p.waitForTimeout(10);assert.ok(writes[0]?.reply);
    const locked=await edit(p).isDisabled();await writes[0].reply({notify_deleted:false,notify_edited:true});await p.waitForTimeout(120);
    assert.equal(writes.length,1);assert.equal(locked,true);assert.equal(await del(p).isDisabled(),true);
    assert.ok(await p.locator('#vsetErr').getByRole('button').isVisible());
    assert.ok(!(await p.locator('#toast').textContent()).includes('Сохранено'));
  });
  test(`${width}px matching acknowledgement preserves legitimate save`,async t=>{
    const {p,writes}=await fixture(t,width,true);await open(p);await ready(p);await del(p).check();
    await p.waitForFunction(()=>document.getElementById('toast').textContent.includes('Сохранено'));
    assert.equal(writes.length,1);assert.deepEqual(writes[0],{auth:'Bearer fixture-original',owner:'1',body:{notify_deleted:true,notify_edited:true}});
    assert.equal(await edit(p).isDisabled(),false);
  });
}

for(const width of [320,390]){
  for(const failure of [401,409,500]) test(`${width}px settings HTTP ${failure} never replays, explicit refresh recovers`,async t=>{
    const {p,writes,holdWrite}=await fixture(t,width,true);await open(p);await ready(p);holdWrite();
    await del(p).check();for(let i=0;i<100&&!writes[0]?.reply;i++)await p.waitForTimeout(10);assert.ok(writes[0]?.reply);
    await writes[0].reply({error:'Тестовый отказ',code:'settings_write_unknown'},failure);
    await p.locator('#vsetErr').getByRole('button').waitFor();
    assert.equal(writes.length,1);assert.equal(await del(p).isDisabled(),true);
    await p.locator('#vsetErr').getByRole('button').click();await ready(p);
    assert.equal(await del(p).isChecked(),false);assert.equal(await edit(p).isChecked(),true);assert.equal(writes.length,1);
  });
  test(`${width}px stale write acknowledgement cannot colour a reopened settings view`,async t=>{
    const {p,writes,holdWrite}=await fixture(t,width,true);await open(p);await ready(p);holdWrite();
    await del(p).check();for(let i=0;i<100&&!writes[0]?.reply;i++)await p.waitForTimeout(10);assert.ok(writes[0]?.reply);
    await p.evaluate(()=>{closeModal('mo-vault-settings');window.secondRead=openVaultSettings();});
    await p.evaluate(()=>window.secondRead);assert.equal(await del(p).isDisabled(),true);
    await writes[0].reply({notify_deleted:true,notify_edited:true});await p.waitForTimeout(120);
    assert.equal(await edit(p).isDisabled(),true);assert.equal(writes.length,1);
    await p.locator('#vsetErr').getByRole('button').click();await ready(p);
    assert.equal(await del(p).isChecked(),false);
    assert.ok(!(await p.locator('#toast').textContent()).includes('Сохранено'));
  });
  test(`${width}px losing proof during initial read requires explicit refresh`,async t=>{
    const {p,reads,next,writes,holdRead}=await fixture(t,width,true);holdRead();await open(p);const old=await next(reads);
    await p.evaluate(()=>{localStorage.setItem('ig_device_token','fixture-new-device');TK='fixture-new-bearer';_deviceProof=_editorProof();});
    await old.reply(prefs(true,false));
    await p.locator('#vsetErr').getByRole('button').waitFor();
    assert.equal(await del(p).isDisabled(),true);assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]) test(`${width}px reopening cannot overtake a pending settings write`,async t=>{
  const {p,writes,holdWrite,setPrefs}=await fixture(t,width,true);await open(p);await ready(p);holdWrite();
  await del(p).check();for(let i=0;i<100&&!writes[0]?.reply;i++)await p.waitForTimeout(10);assert.ok(writes[0]?.reply);
  await p.evaluate(()=>{closeModal('mo-vault-settings');window.secondRead=openVaultSettings();});
  await p.evaluate(()=>window.secondRead);
  const locked=await del(p).isDisabled();
  await p.evaluate(()=>{document.getElementById('vsetEdit').checked=false;saveVaultSettings();});
  await p.waitForTimeout(100);const count=writes.length;
  setPrefs(prefs(true,true));await writes[0].reply({notify_deleted:true,notify_edited:true});
  // If the old implementation admitted the second conflicting write, release it only
  // to finish the synthetic request; the asserted count must still be one.
  if(writes[1]?.reply) await writes[1].reply({notify_deleted:false,notify_edited:false});
  assert.equal(locked,true);assert.equal(count,1);
  await p.locator('#vsetErr').getByRole('button').click();await ready(p);
  assert.equal(await del(p).isChecked(),true);assert.equal(await edit(p).isChecked(),true);
  assert.equal(writes.length,1);
});

for(const width of [320,390]){
  test(`${width}px own status read can renew same proof without retiring form`,async t=>{
    const {p,reads,next,writes,holdRead}=await fixture(t,width,false);holdRead();await open(p);
    await (await next(reads)).reply({error:'Expired'},401);
    await (await next(reads)).reply(prefs());await ready(p);
    await del(p).check();await p.waitForFunction(()=>document.getElementById('toast').textContent.includes('Сохранено'));
    assert.equal(writes.length,1);assert.equal(writes[0].auth,'Bearer fixture-renewed');
  });
  test(`${width}px changing selected archive retires form before admin read`,async t=>{
    const {p,writes}=await fixture(t,width,true);await open(p);await ready(p);
    await p.evaluate(()=>changeVaultOwner({value:'2'}));
    assert.equal(await dialog(p).isVisible(),false);assert.equal(await p.evaluate(()=>VAULT_READ_ONLY),true);
    await p.evaluate(()=>saveVaultSettings());assert.deepEqual(writes,[]);
  });
}
