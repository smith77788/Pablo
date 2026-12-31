"""Входы владельца видны в списке аккаунтов без ложных тревог по флоту."""
import subprocess
from pathlib import Path
from tests.miniapp_source import app_html

ROOT = Path(__file__).resolve().parents[1]


def test_owner_login_summary_handles_count_failure_paging_and_races():
    script = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const box={dataset:{},isConnected:true},status={textContent:''},pending=[];
const scope={proof:"fixture"};
const fleet=[{id:1,foreign_sessions:0}];
const document = Object.assign(new EventTarget(), {getElementById:id=>id==='accOwnerSessions'?box:status});
const ctx={document,window:new EventTarget(),CUR_ACCS:fleet,TK:'fixture',_deviceProof:'fixture',_editorAuth:()=>scope,
  api:path=>{assert.equal(path,'/api/miniapp/owner/sessions');return new Promise((resolve,reject)=>pending.push({resolve,reject}))}};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
const run=()=>vm.runInContext('loadAccOwnerSessions()',ctx);
(async()=>{
let p=run();pending.shift().resolve({tracked:true,sessions:[{current:true},{current:false},{revoked:true}],limit:50});await p;
assert(status.textContent.includes('Других незавершённых входов: 1.'));
assert.equal(fleet[0].foreign_sessions,0,'owner login never marks a fleet account');
p=run();pending.shift().reject(new Error('503'));await p;
assert(status.textContent.includes('Не удалось проверить'));
assert(!status.textContent.includes(': 0'));
p=run();pending.shift().resolve({tracked:false,sessions:[{},{}],limit:2});await p;
assert(status.textContent.includes('не менее 2'));
assert(status.textContent.includes('Текущий вход не распознан'));
assert(!status.textContent.includes('Других'));
p=run();pending.shift().resolve({});await p;
assert(status.textContent.includes('Не удалось проверить'));
const old=run(),oldRequest=pending.shift(),fresh=run();
pending.shift().resolve({tracked:true,sessions:[{},{}]});await fresh;
oldRequest.resolve({tracked:true,sessions:[]});await old;
assert(status.textContent.includes(': 2.'));
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(
        ['node', '-e', script, str(ROOT / 'mini_app/screens/accounts_list.js')],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_owner_login_badge_retires_unsettled_and_painted_results_on_editor_change():
    script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict');
const box={dataset:{},isConnected:true,hidden:true},status={textContent:''};
const pending=[], acknowledgements=[];
let proof='A';
const ids={accOwnerSessions:box,accOwnerSessionsStatus:status};
const context={TK:'fixture-a',_deviceProof:'A',_editorProof:()=>proof,window:new EventTarget(),
  document:Object.assign(new EventTarget(),{getElementById:id=>ids[id]}),
  quietAck:(...args)=>acknowledgements.push(args),quietHidden:()=>false,
  api:(path,options)=>{assert.equal(path,'/api/miniapp/owner/sessions');
    return new Promise((resolve,reject)=>pending.push({options,resolve,reject}));}};
vm.createContext(context);
const index=fs.readFileSync(process.argv[1],'utf8');
const scope=index.slice(index.indexOf('function _editorAuth()'),index.indexOf('function _reAuth()'));
vm.runInContext('let _editorScope,_accChannelsView;'+scope,context);
vm.runInContext(fs.readFileSync(process.argv[2],'utf8'),context);
const run=code=>vm.runInContext(code,context);
const data=n=>({tracked:true,sessions:[{current:true},...Array.from({length:n},()=>({}))]});
(async()=>{
  let prior=run('loadAccOwnerSessions()'), request=pending.shift();
  proof='B'; context.window.dispatchEvent(new Event('focus'));
  await run('loadAccOwnerSessions()');
  assert.equal(pending.length,0,'new proof must not read with the previous owner token');
  context._deviceProof='B'; context.TK='fixture-b';
  request.resolve(data(2)); await prior;
  assert.equal(box.hidden,true,'late old success cannot enter the new owner scope');
  assert(!String(box.dataset.count||''));
  let fresh=run('loadAccOwnerSessions()'); request=pending.shift();
  assert.equal(request.options?.editorScope,run('_editorAuth()'));
  assert.equal(request.options.editorActive(),true);
  request.resolve(data(1)); await fresh;
  assert.equal(box.hidden,false);
  assert.match(status.textContent,/: 1\./);
  proof='C'; context.window.dispatchEvent(new Event('pageshow'));
  assert.equal(box.hidden,true,'already painted old count is retired immediately');
  assert(!String(box.dataset.count||''));
  run('accOwnerSessionsHide()');
  assert.deepEqual(acknowledgements,[],'retired count cannot be acknowledged');
  context._deviceProof='C'; context.TK='fixture-c';
  prior=run('loadAccOwnerSessions()'); request=pending.shift();
  proof='D'; context.window.dispatchEvent(new Event('storage'));
  context._deviceProof='D'; context.TK='fixture-d';
  request.reject(new Error('Fixture old API failure')); await prior;
  assert.equal(box.hidden,true,'late old failure cannot repaint the badge');
  fresh=run('loadAccOwnerSessions()'); pending.shift().reject(new Error('Fixture current failure')); await fresh;
  assert.equal(box.hidden,false);
  assert.match(status.textContent,/Не удалось проверить/);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(
        ['node', '-e', script, str(ROOT / 'mini_app/index.html'),
         str(ROOT / 'mini_app/screens/accounts_list.js')],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_accounts_entry_and_existing_owner_screen_have_honest_failure():
    html = app_html()
    accounts = html[html.index('id="s-accounts"'):html.index('id="accTools"')]
    assert 'id="accOwnerSessions"' in accounts
    assert 'onclick="openDevices()"' in accounts
    assert 'Устройства Telegram-аккаунтов' in accounts
    assert "owner/sessions').catch(() => ({unavailable: true}))" in html
    owner_screen = html[html.index('function ownSessHtml('):html.index('function ownGuardHtml(')]
    assert 's.unavailable' in owner_screen and 'Не удалось проверить входы' in owner_screen
    source = (ROOT / 'mini_app/screens/accounts_list.js').read_text()
    assert 'async function loadAccounts() {\n  loadAccOwnerSessions();' in source
    assert 'async function reloadAccounts() {\n  loadAccOwnerSessions();' in source


def test_successful_revocation_refreshes_accounts_summary_but_failure_does_not(tmp_path):
    # Страница в прежнем виде (index.html + модули главного скрипта): срез
    # «от функции до заголовка раздела» читает тот же текст, что до разбора.
    page = tmp_path / 'index.html'
    page.write_text(app_html(), encoding='utf-8')
    script = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync(process.argv[1],'utf8');
const start=html.indexOf('async function ownSessRevoke(id) {');
const end=html.indexOf('// ── Секретное слово',start);
let refreshed=0,opened=0,confirmed=true,fail=false,requests=0;
const context={askConfirm:async()=>confirmed,tg:{HapticFeedback:{notificationOccurred:()=>{}}},toast:()=>{},errRu:()=>'',
  loadAccOwnerSessions:()=>refreshed++,openDevices:()=>opened++,
  api:async()=>{requests++;if(fail)throw new Error('503');return {revoked:1}}};
const deviceStart=html.indexOf('async function revokeDevice(id) {');
// Конец функции — следующий заголовок раздела, а не «Сводка»: сводка
// уехала в screens/dashboard.js и в странице может стоять раньше.
const deviceEnd=html.indexOf('\n// ── ',deviceStart);
vm.createContext(context);vm.runInContext(html.slice(start,end)+html.slice(deviceStart,deviceEnd),context);
(async()=>{
await vm.runInContext('ownSessRevoke(7)',context);
await vm.runInContext('ownSessRevokeOthers()',context);
await vm.runInContext('revokeDevice(8)',context);
assert.equal(refreshed,3,'all success paths refresh hidden Accounts banner');
assert.equal(opened,3);
fail=true;
await vm.runInContext('ownSessRevoke(7)',context);
await vm.runInContext('ownSessRevokeOthers()',context);
await vm.runInContext('revokeDevice(8)',context);
assert.equal(refreshed,3,'failed revocation cannot refresh as success');
assert.equal(opened,3);
confirmed=false;
await vm.runInContext('ownSessRevoke(7)',context);
assert.equal(requests,6,'cancel does not submit or refresh');
assert.equal(refreshed,3);
})().catch(error=>{console.error(error);process.exitCode=1});
'''
    result = subprocess.run(
        ['node', '-e', script, str(page)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
