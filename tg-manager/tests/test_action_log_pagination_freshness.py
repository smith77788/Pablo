from pathlib import Path
import os
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app/screens/action_log.js"

_HARNESS = r"""
const assert=require('node:assert/strict'), vm=require('node:vm'), fs=require('node:fs');
const writes={}, requests=[], timers=new Map();
let count=0;
const ctx=vm.createContext({
  TK:'synthetic', URLSearchParams,
  document:{getElementById:id=>({children:[{dataset:{v:''},classList:{toggle(){}},setAttribute(){}}],
    classList:{contains(){return true;}}})},
  txt:(id,html)=>{writes[id]=html;},
  api:url=>new Promise((resolve,reject)=>requests.push({url,resolve,reject})),
  listOf:(d,k)=>d[k]||[], esc:String,num:x=>x,opRu:x=>x,ago:()=>'',nfDayLabel:()=>'',
  empty:(a,b)=>b,errHtml:(a,b)=>a+' '+b,errRu:e=>e.message,retryCall:(f,m)=>f+'('+m+')',
  UI:{more:({total,shown,fn})=>total>shown?fn:'конец'},
  setTimeout:f=>{timers.set(++count,f);return count;},clearTimeout:id=>timers.delete(id),
});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
const e=(id,target)=>({entry_id:id,target,op_id:11,created_at:'2026-11-01T05:45:00Z',status:'ok'});
const pg=(rows, offset,total)=>({entries:rows,page:{offset,limit:50,shown:rows.length,has_more:offset+rows.length<total,total}});
const flush=()=>new Promise(resolve=>setImmediate(resolve));
async function begin(){
 const pending=ctx.loadActionLog();
 requests[0].resolve(pg([e(1,'прошлая строка')],0,2));
 await pending;
}
(async()=>{
 switch(process.argv[2]){
 case 'debounce': {
   await begin();
   ctx.alSearch('новый фильтр');
   ctx.alMore();
   assert.equal(requests.length,1);
   assert.equal(writes.alList,'');
   const cb=timers.values().next().value;
   cb();
   const url=new URL(requests[1].url,'https://mock.invalid');
   assert.equal(url.searchParams.get('q'),'новый фильтр');
   assert.equal(url.searchParams.get('offset'),'0');
   requests[1].resolve(pg([e(2,'подтверждённая строка')],0,1));await flush();
   assert.match(writes.alList,/подтверждённая строка/);
   assert.doesNotMatch(writes.alList,/прошлая строка/);
   break;
 }
 case 'session': {
   await begin();
   ctx.alSearch('запрос предыдущей сессии');
   ctx.TK='other-synthetic-session';
   const cb=timers.values().next().value;
   cb();
   const url=new URL(requests[1].url,'https://mock.invalid');
   assert.equal(url.searchParams.get('q'),'');
   assert.equal(url.searchParams.get('offset'),'0');
   requests[1].resolve(pg([e(2,'новая строка')],0,1));await flush();
   assert.doesNotMatch(writes.alList,/прошлая строка/);
   break;
 }
 case 'duplicates': {
   await begin();
   const later=ctx.loadActionLog(true);
   requests[1].resolve(pg([e('1','старый дубль'),e(2,'вторая строка'),e(2,'новый дубль')],1,4));await later;
   assert.match(writes.alList,/вторая строка/);
   assert.doesNotMatch(writes.alList,/дубль/);
   assert.match(writes.alMore,/Журнал изменился/);
   assert.match(writes.alMore,/Обновить список/);
   assert.doesNotMatch(writes.alMore,/alMore/);
   break;
 }
 case 'malformed': {
   const pending=ctx.loadActionLog();
   requests[0].resolve({});await pending;
   assert.match(writes.alMore,/Не удалось подтвердить данные журнала/);
   assert.doesNotMatch(writes.alList,/За неделю нет совпадений/);
   break;
 }
 case 'retry': {
   await begin();
   const pending=ctx.loadActionLog(true);
   requests[1].reject(new Error('fixture-backend-details'));await pending;
   assert.match(writes.alMore,/Уже загруженные строки сохранены/);
   assert.match(writes.alList,/прошлая строка/);
   assert.doesNotMatch(writes.alMore,/fixture-backend-details/);
   const retry=ctx.loadActionLog(true);
   assert.match(requests[2].url,/offset=1/);
   requests[2].resolve(pg([e(2,'вторая строка')],1,2));await retry;
   assert.match(writes.alList,/вторая строка/);
   break;
 }
 }
})().catch(e=>{console.error(e.name+': '+e.message);process.exitCode=1;});
"""


@pytest.mark.parametrize("scenario", ["debounce", "session", "duplicates", "malformed", "retry"])
def test_action_log_loads_only_current_verified_page(scenario):
    if not shutil.which("node"):
        pytest.skip("нужен Node")
    source = os.getenv("ACTION_LOG_TEST_SOURCE") or str(SCREEN)
    result = subprocess.run(["node", "-e", _HARNESS, source, scenario],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
