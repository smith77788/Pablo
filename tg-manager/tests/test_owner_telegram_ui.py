"""Личный Telegram: честное подключение, точные int64 и явные действия."""
import subprocess
from pathlib import Path
from tests.miniapp_source import miniapp_source, shared_helpers_js

ROOT = Path(__file__).resolve().parents[1]


def test_primary_telegram_ui_status_actions_and_request_races():
    script = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const elements=new Map();const el=id=>{if(!elements.has(id))elements.set(id,{innerHTML:'',textContent:''});return elements.get(id)};
let pending=[],posts=[],notices=[],confirmed=true,profileIds=[],toggleCount=0;
const ctx={document:{getElementById:el},openAccProfile:id=>profileIds.push(id),apToggle:()=>toggleCount++,esc:x=>String(x??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),
 errRu:(e,f)=>e.message||f,toast:x=>notices.push(x),askConfirm:async()=>confirmed,
 api:(url,opts)=>{if(opts){posts.push({url,body:JSON.parse(opts.body)});return Promise.resolve({ok:true})}return new Promise((resolve,reject)=>pending.push({url,resolve,reject}))}};
vm.createContext(ctx);
// Общие двери (`dt`, `exactNum`) объявлены в index.html: экран зовёт их по
// имени, и без них проба падает там, где в браузере всё работает.
vm.runInContext(process.argv[2],ctx);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);const run=s=>vm.runInContext(s,ctx);
const hash='9223372036854775806';
const sample={connected:true,verified:true,account:{id:17,first_name:'<img src=x>',phone:'+123',telegram_id:'42'},
 sessions:[{hash:'0',current:true,device:'Infragram'},{hash,reserve:false,trusted:false,device:'<svg onload=alert(1)>',created:1700000000,active:1700000100}],can_close:true,twofa_on:false,monitoring:{mode:'notify_only',interval_seconds:60,last_checked_at:null}};
async function load(data){const p=run('loadOwnerTelegramGuard()');pending.shift().resolve(data);await p;}
(async()=>{
await load({connected:false,verified:false,message:'Подключите свой Telegram ID 42'});
let html=el('ownerTelegramGuard').innerHTML;
assert(html.includes('Личный Telegram не подключён'));assert(html.includes('openAccImportModal()'));
await run('openOwnerTelegramPassword()');assert.equal(profileIds.length,0);
assert(!html.includes('Завершить сеанс'));assert(!html.includes('защита включена'));
let p=run('loadOwnerTelegramGuard()');pending.shift().reject(Error('503'));await p;
assert(el('ownerTelegramGuard').innerHTML.includes('Не удалось проверить защиту Telegram'));
assert(!el('ownerTelegramGuard').innerHTML.includes('Устройств нет'));
await load(sample);html=el('ownerTelegramGuard').innerHTML;
assert(html.includes('Облачный пароль Telegram выключен'));assert(html.includes('Время последней проверки ещё не подтверждено'));
await run('openOwnerTelegramPassword()');assert.deepEqual(profileIds,[17]);assert.equal(el('apOp').value,'2fa');assert.equal(toggleCount,1);
assert(!html.includes('<img'));assert(!html.includes('<svg'));assert.equal(posts.length,0);
await run('ownerTelegramClose(0)');assert.equal(posts.length,0,'current session stays safe');
p=run('ownerTelegramClose(1)');await new Promise(setImmediate);
assert.deepEqual(posts[0],{url:'/api/miniapp/owner/telegram/session/close',body:{hash}});
pending.shift().resolve(sample);await p;
p=run('ownerTelegramTrust(1)');await new Promise(setImmediate);
assert.deepEqual(posts[1].body,{hash,trust:true});pending.shift().resolve(sample);await p;
await load({...sample,can_close:false});assert(el('ownerTelegramGuard').innerHTML.includes('24 часов'));
await run('ownerTelegramClose(1)');assert.equal(posts.length,2,'fresh session cannot revoke');
await load({...sample,sessions:[sample.sessions[0],{...sample.sessions[1],reserve:true}]});
await run('ownerTelegramClose(1)');await run('ownerTelegramTrust(1)');assert.equal(posts.length,2,'reserve stays protected');
await load({...sample,sessions:[sample.sessions[0],{...sample.sessions[1],trusted:true}]});
await run('ownerTelegramClose(1)');assert.equal(posts.length,2,'untrust before revoking own device');
p=run('ownerTelegramTrust(1)');await new Promise(setImmediate);assert.deepEqual(posts[2].body,{hash,trust:false});pending.shift().resolve(sample);await p;
confirmed=false;await run('ownerTelegramClose(1)');assert.equal(posts.length,3,'cancel never writes');
const old=run('loadOwnerTelegramGuard()'),request=pending.shift(),fresh=run('loadOwnerTelegramGuard()');
pending.shift().resolve({connected:false,verified:false});await fresh;request.resolve(sample);await old;
assert(el('ownerTelegramGuard').innerHTML.includes('не подключён'));
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(['node', '-e', script, str(ROOT/'mini_app/screens/owner_telegram.js'), shared_helpers_js()], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_primary_telegram_is_loaded_independently_of_panel_sessions():
    html = miniapp_source()
    start = html.index('async function openDevices() {')
    body = html[start:html.index('async function revokeDevice(', start)]
    assert 'id="ownerTelegramGuard"' in body
    assert body.index('loadOwnerTelegramGuard();') < body.index('await Promise.all(')
    assert "txt('devPanelBody', html)" in body
    assert "txt('devPanelBody', errHtml" in body
    assert 'screens/owner_telegram.js' in html
    for field in ('apNewPass', 'apCurPass', 'apResetCurPass'):
        assert f'type="password" id="{field}"' in html
