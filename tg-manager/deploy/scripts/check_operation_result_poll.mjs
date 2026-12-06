// Execute the real poll function from the production-lazy build with a fake clock.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import vm from 'node:vm';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {after,before,test} from 'node:test';

const root=fileURLToPath(new URL('../../',import.meta.url));
const exact=(status,lifecycle=status)=>({operation_id:'987',id:987,status,lifecycle});
let temp, source;
before(()=>{
  if(process.env.INFRAGRAM_OP_POLL_BASELINE) {
    source=fs.readFileSync(process.env.INFRAGRAM_OP_POLL_BASELINE,'utf8');
    return;
  }
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'operation-result-poll-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  for(const f of fs.readdirSync(temp,{recursive:true})) {
    if(!/\.(?:js|html)$/.test(f)) continue;
    const src=fs.readFileSync(path.join(temp,f),'utf8');
    if(src.includes('async function pollOpResult(')){source=src;break;}
  }
});
after(()=>{if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function run(observations, opId=987) {
  const start=source.indexOf('async function pollOpResult(');
  assert.notEqual(start,-1,'built pollOpResult function not found');
  const from=source.slice(start);
  let script;
  // The production minifier strips indentation, including on inner braces.
  for(const close of from.matchAll(/\n\}/g)){
    try {script=new vm.Script('('+from.slice(0,close.index+2)+')');break;} catch(_){}
  }
  assert.ok(script,'could not parse built pollOpResult');
  const calls=[], notices=[], sleeps=[];
  let callbacks=0;
  const poll=script.runInNewContext({
    setTimeout:(callback,ms)=>{sleeps.push(ms);callback();},
    toast:notice=>notices.push(notice),
    api:async (url,opts)=>{
      const i=calls.push({url,method:opts?.method||'GET',cache:opts?.cache});
      const current=observations[i-1];
      if(current instanceof Error || current===undefined) throw new Error('synthetic read outage');
      return current;
    },
  });
  await poll(opId,'Проверка',()=>callbacks++);
  assert.equal(calls.length,sleeps.length);
  assert.ok(calls.length<=24);
  assert.ok(sleeps.every(ms=>ms===2500));
  assert.ok(calls.every(c=>c.url==='/api/miniapp/operation/987' && c.method==='GET' && (process.env.INFRAGRAM_OP_POLL_BASELINE || c.cache==='no-store')));
  return {calls,notices,callbacks};
}
test('24 failed or malformed reads give unknown status; no extra attempts or business callback',async()=>{
  const invalid=[null,[],{}, {status:'done',lifecycle:'done'}, {...exact('done'),operation_id:'988'},
    {...exact('done'),id:988},exact('running','done'),exact('constructor','prototype')];
  for(const observed of [[],Array.from({length:24},(_,i)=>invalid[i%invalid.length])]){
    const r=await run(observed);
    assert.equal(r.calls.length,24);
    assert.equal(r.callbacks,0);
    assert.equal(r.notices.length,1);
    assert.match(r.notices[0],/не удалось проверить статус/);
    assert.doesNotMatch(r.notices[0],/ещё выполняется|✅|Готово/);
  }
});
test('an unavailable final read marks even a known running state as last known',async()=>{
  const r=await run([exact('running')]);
  assert.equal(r.calls.length,24);
  assert.match(r.notices[0],/статус не обновился. Последний известный: выполнялась/);
  assert.equal(r.callbacks,0);
});
test('a fresh last read names the actual waiting state instead of claiming running',async()=>{
  for(const [status,lifecycle,copy] of [
    ['pending','waiting','в очереди'],['scheduled','waiting','отложена'],
    ['waiting_approval','needs_review','ждёт подтверждения'],['paused','paused','на паузе'],
    ['running','pausing','приостановка запрошена'],['cancelled','stopping','остановка запрошена'],
  ]){
    const r=await run([...new Array(23),exact(status,lifecycle)]);
    assert.equal(r.calls.length,24);
    assert.ok(r.notices[0].includes('на последней проверке '+copy));
    assert.equal(r.callbacks,0);
  }
});
test('trusted terminal outcome closes once; a cancellation request is not stopped',async()=>{
  for(const [terminal,copy,callbacks] of [
    [exact('done'),'выполнено',1],[exact('partial'),'выполнено не полностью',1],
    [exact('failed'),'не выполнено',0],[exact('cancelled','stopped'),'остановлена',0],
  ]){
    const r=await run([exact('cancelled','stopping'),terminal,exact('done')]);
    assert.equal(r.calls.length,2);
    assert.equal(r.callbacks,callbacks);
    assert.equal(r.notices.length,1);
    assert.ok(r.notices[0].includes(copy));
  }
});
test('invalid operation identifiers cannot emit a request',async()=>{
  for(const id of ['1/stop','01','0','2147483648',[],true,2.5]){
    const r=await run([],id);
    assert.deepEqual(r,{calls:[],notices:[],callbacks:0});
  }
});
