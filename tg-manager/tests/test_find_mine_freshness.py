from pathlib import Path
import os
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app/screens/find_mine.js"

_HARNESS = r"""
const assert=require('node:assert/strict'), vm=require('node:vm'), fs=require('node:fs');
const box={style:{},innerHTML:''}, requests=[], opens=[], timers=new Map();
let nb=0;
const context=vm.createContext({
 document:{getElementById:()=>box}, TK:'synthetic-session-1',
 num:x=>x, esc:x=>String(x), errRu:e=>e.message, toast:()=>{},
 setTimeout:f=>{timers.set(++nb,f);return nb;},clearTimeout:id=>timers.delete(id),
 api:path=>new Promise((resolve,reject)=>requests.push({path,resolve,reject})),
 openBot:id=>opens.push(id),
});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
const tick=()=>{
 const next=timers.entries().next().value;
 assert.ok(next,'expected a clock callback');
 timers.delete(next[0]);next[1]();
};
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const found=(query,title)=>({query,total:1,groups:[{key:'bots',label:'Боты',items:[{id:7,title}],total:1,has_more:false}]});
(async()=>{
 switch(process.argv[2]){
 case 'debounce': {
   context.findMine('старый'); tick(); context.findMine('новый');
   requests[0].resolve(found('старый','old-result')); await flush();
   assert.doesNotMatch(box.innerHTML,/old-result/);
   context._fmOpen('bots',0);
   assert.deepEqual(opens,[]);
   tick();requests[1].resolve(found('новый','new-result'));await flush();
   assert.match(box.innerHTML,/new-result/);
   context._fmOpen('bots',0);assert.deepEqual(opens,[7]);
   break;
 }
 case 'clear': {
   context.findMine('первый');tick();context.findMine('');
   requests[0].resolve(found('первый','old-result'));await flush();
   assert.equal(box.style.display,'none');
   assert.equal(box.innerHTML,'');
   break;
 }
 case 'owner': {
   context.findMine('первый');tick();
   context.TK='synthetic-session-2';
   requests[0].resolve(found('первый','first-owner-result'));await flush();
   assert.doesNotMatch(box.innerHTML,/first-owner-result/);
   context.findMine('второй');tick();
   requests[1].resolve(found('второй','second-owner-result'));await flush();
   assert.match(box.innerHTML,/second-owner-result/);
   context.TK='synthetic-session-3';
   tick();
   assert.doesNotMatch(box.innerHTML,/second-owner-result/);
   context._fmOpen('bots',0);assert.deepEqual(opens,[]);
   break;
 }
 case 'honest': {
   const malformed=context._fmRun('первый');
   requests[0].resolve({});await malformed;
   assert.match(box.innerHTML,/Не удалось подтвердить результат/);
   const mismatch=context._fmRun('первый');
   requests[1].resolve(found('второй','wrong-query'));await mismatch;
   assert.doesNotMatch(box.innerHTML,/wrong-query/);
   const empty=context._fmRun('первый');
   requests[2].resolve({query:'первый',total:0,groups:[]});await empty;
   assert.match(box.innerHTML,/В ответе нет совпадений/);
   const failed=context._fmRun('первый');
   requests[3].reject(new Error('fixture-internal-details'));await failed;
   assert.match(box.innerHTML,/Поиск по своим ресурсам недоступен/);
   if(box.innerHTML.includes('fixture-internal-details')) throw Error('raw server detail exposed');
   break;
 }
 }
})().catch(e=>{console.error(e.name+': '+e.message);process.exitCode=1;});
"""


@pytest.mark.parametrize("scenario", ["debounce", "clear", "owner", "honest"])
def test_owned_search_does_not_show_old_results_or_false_empty_state(scenario):
    if not shutil.which("node"):
        pytest.skip("нужен Node")
    source = os.getenv("FM_TEST_SOURCE") or str(SCREEN)
    r = subprocess.run(["node", "-e", _HARNESS, source, scenario],
                       capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
