from pathlib import Path
import os
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app/screens/diagnostics.js"


_HARNESS = r"""
const assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const requests=[];
let html='';
const ctx=vm.createContext({
 TK:'synthetic-session', document:{activeElement:null,getElementById:()=>({contains:()=>false})},
 txt:(id,v)=>{html=v;}, api:path=>new Promise(resolve=>requests.push({path,resolve})),
 UI:{stats:()=>''}, num:x=>x, esc:x=>String(x), ago:x=>x,
 opRu:x=>x, listOf:(x,k)=>x[k]||[], errHtml:x=>x, errRu:e=>e.message, retryCall:()=>'', OP_RU:{run_fixture:'Тестовая операция'},
});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
const health={summary:{healthy:3,at_risk:0,quarantine:0,total:3}};
const ready=[health,{status:'closed'},{active_operations:[]},{status:'ok'}];
const settle=(offset, vals)=>vals.forEach((v,i)=>requests[offset+i].resolve(v));
(async()=>{
 switch(process.argv[2]) {
 case 'stale': {
   const previous=ctx.loadDiagnostics();
   const current=ctx.loadDiagnostics();
   assert.equal(requests.length,8,'manual refresh should not be dropped');
   settle(4,ready); await current;
   settle(0,[health,{status:'open'},{active_operations:[]},{status:'degraded'}]); await previous;
   assert.match(html,/Проверки пройдены/);
   assert.doesNotMatch(html,/База данных недоступна/);
   break;
 }
 case 'partial': {
   const initial=ctx.loadDiagnostics();
   settle(0,[...ready.slice(0,3),{}]); await initial;
   const retry=ctx._dgLoad(true);
   requests[4].resolve({status:'ok'}); await retry;
   assert.equal(requests.length,5);
   assert.match(html,/Только|только недоступные проверки/);
   assert.match(html,/из предыдущей проверки/);
   break;
 }
 case 'private': {
   const initial=ctx.loadDiagnostics();
   settle(0,[...ready.slice(0,2),{
     active_operations:[{id:9,type:'run_fixture',status:'fixture-diagnostic-private',params:{note:'fixture-diagnostic-private'}}],
     recent_events:[{action:'fixture-diagnostic-private',result:'failed',target:'fixture-diagnostic-private'}],
     queue_depth:{'fixture-diagnostic-private':4},account_status:{'fixture-diagnostic-private':3},
   },ready[3]]);
   await initial;
   assert.match(html,/Тестовая операция #9/);
   assert.match(html,/Весь журнал действий/);
   if(html.includes('fixture-diagnostic-private')) throw Error('unexpected private detail in overview');
   break;
 }
 case 'malformed': {
   const initial=ctx.loadDiagnostics();
   settle(0,[...ready.slice(0,2),{active_operations:[null]},{status:'degraded'}]);
   await initial;
   assert.match(html,/База данных недоступна/);
   assert.match(html,/Не ответили: 1 \(Активность\)/);
   assert.doesNotMatch(html,/В последнем ответе нет активных операций/);
   break;
 }
 }
})().catch(e=>{console.error(e.name+': '+e.message);process.exitCode=1;});
"""


@pytest.mark.parametrize("scenario", ["stale", "partial", "private", "malformed"])
def test_diagnostics_keeps_current_snapshot_and_hides_raw_details(scenario):
    if not shutil.which("node"):
        pytest.skip("нужен Node")
    source = os.getenv("DIAG_TEST_SOURCE") or str(SCREEN)
    check = subprocess.run(["node", "-e", _HARNESS, source, scenario],
                           capture_output=True, text=True, timeout=12)
    assert check.returncode == 0, check.stderr
