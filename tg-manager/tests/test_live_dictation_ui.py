"""Диктовка браузера дополняет только текущий черновик и никогда не отправляет его."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'mini_app/screens/live_dictation.js'


def test_dictation_state_machine_without_microphone():
    harness = r'''
const assert = require('assert'), fs = require('fs'), vm = require('vm');
const events = {}, timers = new Map(); let timerId = 0, observer;
const window = {isSecureContext:true, addEventListener(n,f){events[n]=f}};
const navigator = {onLine:true};
class MutationObserver { constructor(fn){this.fn=fn; observer=this} observe(){} disconnect(){this.closed=true} }
class Event {constructor(type){this.type=type}}
function editor(value='начало') { return {value,isConnected:true,maxLength:4000,disabled:false,readOnly:false,
 getClientRects(){return this.visible===false?[]:[{}]}, addEventListener(_,fn){this.listener=fn},
 removeEventListener(){this.listener=null},dispatchEvent(){if(this.listener)this.listener()}} }
function host(){const nodes={};return {nodes,querySelector(k){return nodes[k] || (nodes[k]={textContent:'',disabled:false})},querySelectorAll(){return []}}}
const nodes = {vchatInput:editor(),vaultDictation:host(),ibReplyText:editor(),inboxDictation:host()};
const document={body:{},hidden:false,getElementById:id=>nodes[id],addEventListener(n,f){events[n]=f}};
let VAULT_CHAT=7, VAULT_READ_ONLY=false, _ibPeer={peer_user_id:8};
const _ibEl=id=>nodes[id];
const instances=[];
class Recognition {
 static async available(options){assert.deepEqual(JSON.parse(JSON.stringify(options)),{langs:['ru-RU'],processLocally:true});return 'available'}
 get processLocally(){return this.local===true} set processLocally(value){this.local=value}
 constructor(){instances.push(this)} start(){assert.equal(this.processLocally,true);this.started=true} stop(){this.stopped=true} abort(){this.aborted=true}
 result(text,final=true,index=0){const r=[{transcript:text}];r.isFinal=final;const results=[];results[index]=r;this.onresult({resultIndex:index,results})}
}
window.SpeechRecognition=Recognition;
const box={window,document,navigator,MutationObserver,Event,VAULT_CHAT,VAULT_READ_ONLY,_ibPeer,_ibEl,Set,
 setTimeout(fn){timers.set(++timerId,fn);return timerId},clearTimeout(id){timers.delete(id)}};
vm.createContext(box); vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),box);
const start=async name=>{await window.liveDictationStart(name||'vault');return instances.at(-1)};
(async()=>{
assert.equal(instances.length,0);assert.deepEqual(Object.keys(events),[]);window.liveDictationCancel();assert.deepEqual(Object.keys(events),[]); assert.ok(window.liveDictationControls('vault').includes('только на устройстве'));
let r=await start();r.onstart();r.result('промежуточно',false);
assert.equal(nodes.vchatInput.value,'начало');assert.ok(nodes.vaultDictation.querySelector('[data-dictation-interim]').textContent.includes('промежуточно'));
r.result('готово');assert.equal(nodes.vchatInput.value,'начало готово');
r.result('готово');assert.equal(nodes.vchatInput.value,'начало готово'); // Повтор события не дублирует фразу.
window.liveDictationStop();assert.ok(r.stopped);r.result('ещё',true,1);r.onend();
assert.equal(nodes.vchatInput.value,'начало готово ещё');assert.equal(timers.size,0);
r=await start();const stale=r.onresult;window.liveDictationCancel();assert.ok(r.aborted);
const newer=await start('inbox');stale({resultIndex:0,results:[]});assert.ok(!newer.aborted);
newer.result('ответ');assert.equal(nodes.ibReplyText.value,'начало ответ');window.liveDictationCancel();
r=await start();box.VAULT_CHAT=9;observer.fn();assert.ok(r.aborted);box.VAULT_CHAT=7;
r=await start();nodes.vchatInput.value='ручная правка';nodes.vchatInput.dispatchEvent();assert.ok(r.aborted);
r=await start();const old=r.onresult;nodes.vchatInput=editor('новый редактор');old({resultIndex:0,results:[]});assert.ok(r.aborted);assert.equal(nodes.vchatInput.value,'новый редактор');
r=await start();nodes.vchatInput.visible=false;observer.fn();assert.ok(r.aborted);nodes.vchatInput.visible=true;
r=await start();r.onerror({error:'not-allowed'});assert.ok(r.aborted);assert.match(nodes.vaultDictation.querySelector('[data-dictation-status]').textContent,/разрешения/);
navigator.onLine=false;r=await start();assert.ok(r.started);window.liveDictationCancel();navigator.onLine=true;
r=await start();events.blur();assert.ok(!r.aborted);r.onstart();events.blur();assert.ok(r.aborted);
for(const event of ['pagehide']){r=await start();events[event]();assert.ok(r.aborted)}
r=await start();document.hidden=true;events.visibilitychange();assert.ok(r.aborted);document.hidden=false;
r=await start();window.liveDictationStop();[...timers.values()][0]();assert.ok(r.aborted);assert.equal(timers.size,0);
r=await start();nodes.vchatInput.maxLength=3;r.result('слишком длинно');assert.ok(r.aborted);assert.equal(nodes.vchatInput.value,'новый редактор');
for(const policyName of ['permissionsPolicy','featurePolicy']){
 document[policyName]={allowsFeature:()=>false};const before=instances.length;await start();
 assert.equal(instances.length,before);assert.ok(!window.liveDictationControls('vault').includes('data-dictation-start'));
 delete document[policyName];
}
document.permissionsPolicy={allowsFeature(){throw new Error('Unknown policy API')}};
assert.ok(window.liveDictationControls('vault').includes('data-dictation-start'));delete document.permissionsPolicy;
const good=Recognition.available;
for(const outcome of ['downloadable','downloading','unavailable',null]) {
 Recognition.available=async()=>outcome; const before=instances.length;await start();assert.equal(instances.length,before);
}
Recognition.available=async()=>{throw Error('policy deny')};let before=instances.length;await start();assert.equal(instances.length,before);
let release;Recognition.available=()=>new Promise(r=>release=r);
let pending=window.liveDictationStart('vault');window.liveDictationCancel();release('available');await pending;assert.equal(instances.length,before);
pending=window.liveDictationStart('vault');events.blur();release('available');await pending;assert.equal(instances.length,before);
pending=window.liveDictationStart('vault');window.liveDictationStop();release('available');await pending;assert.equal(instances.length,before);
pending=window.liveDictationStart('vault');box.VAULT_CHAT=19;window.liveDictationCancel();box.VAULT_CHAT=7;release('available');await pending;assert.equal(instances.length,before);
pending=window.liveDictationStart('vault');nodes.vchatInput.value='изменённый';release('available');await pending;assert.equal(instances.length,before);
Recognition.available=good;
class Ignored extends Recognition {get processLocally(){return false}set processLocally(value){}}
window.SpeechRecognition=Ignored;await start();assert.ok(!instances.at(-1).started);
window.SpeechRecognition=Recognition;
delete window.SpeechRecognition;assert.ok(!window.liveDictationControls('vault').includes('data-dictation-start'));
assert.ok(window.liveDictationControls('vault').includes('недоступна'));assert.equal(timers.size,0);
// Отправка отсутствует в окружении: любой вызов Telegram/API/send завершил бы тест ошибкой.
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(['node', '-e', harness, str(SOURCE)], capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr


def test_dictation_integrated_with_existing_editors():
    inbox = (ROOT / 'mini_app/screens/crm_inbox.js').read_text()
    vault = (ROOT / 'mini_app/screens/vault_dialogs.js').read_text()
    assert "liveDictationControls('inbox')" in inbox
    assert "liveDictationControls('vault')" in vault
    assert "liveDictationCancel();" in inbox
    assert "_ibEl(id)" in SOURCE.read_text()
