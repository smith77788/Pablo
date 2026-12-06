"""Исполняемый JS: изоляция экранов, честный ack и ключ повтора импорта."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const elements=new Map(),storage=new Map();
function el(id) {
  if(!elements.has(id))elements.set(id,{id,_html:'',nodes:[],classList:{shown:false,contains(){return this.shown}},
    set innerHTML(value){this._html=value;this.nodes=[...value.matchAll(/data-sync-action="([^"]+)"/g)].map(match=>({dataset:{syncAction:match[1]}}))},
    get innerHTML(){return this._html},querySelectorAll(){return this.nodes},querySelector(){return {removeAttribute(){}}}});
  return elements.get(id);
}
const context={console,Map,Set,Date,Number,Error,crypto:require('crypto').webcrypto,
  sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  document:{getElementById:el},errRu:e=>e.message,toast(){},
  push(id){elements.forEach(node=>{node.classList.shown=node.id===id})},api:async()=>({}),openOpDetail(){}};
vm.createContext(context);
for(const file of ['ui_kit','instagram','instagram_sync'])vm.runInContext(fs.readFileSync('mini_app/screens/'+file+'.js','utf8'),context);
context.igCreateScreen=id=>{el(id);return el(id+'-body')};
const body=()=>el('s-instagram-sync-body'), action=key=>body().nodes.find(node=>node.dataset.syncAction===key).onclick();
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return{resolve,reject,promise}};
const result=(id,extra={})=>({account_id:id,op_id:null,status:null,active:false,counts:{imported:0,existing:0,skipped:0,errors:0},...extra});
(async()=>{
  assert.equal(context.igSyncState.value,undefined);
  context.igGetState().accounts=[{id:1,kind:'professional',status:'active',username:'brand'}];
  let gets=0,posts=[];
  context.api=async(path,options)=>{if(options)posts.push(JSON.parse(options.body));else gets++;return result(1)};
  await context.openInstagramSync(1);
  assert.equal(gets,1);assert.equal(posts.length,0);assert(body().innerHTML.includes('Импорт ещё не запускался'));
  const pending=deferred();context.api=(path,options)=>{posts.push(JSON.parse(options.body));return pending.promise};
  const oldButton=body().nodes.find(node=>node.dataset.syncAction==='start');
  const start=oldButton.onclick();oldButton.onclick();
  assert.equal(posts.length,1);
  pending.resolve(result(1,{op_id:41,status:'pending',active:true,accepted:true}));await start;
  assert(body().innerHTML.includes('В очереди'));assert(!body().innerHTML.includes('Проход завершён'));
  assert(!body().nodes.some(node=>node.dataset.syncAction==='start'));
  assert.equal(context.igPending('sync',1),null);
  context.api=async()=>result(1,{op_id:41,status:'partial',has_more:true});await action('refresh');
  assert(body().innerHTML.includes('Продолжить импорт'));
  context.api=async(path,options)=>{posts.push(JSON.parse(options.body));throw Error('Нет соединения')};
  await action('start');await action('start');
  assert.equal(posts[1].request_id,posts[2].request_id);assert(body().innerHTML.includes('Нет соединения'));
  const one=deferred(),two=deferred();context.api=path=>path.endsWith('=1')?one.promise:two.promise;
  const oldOpen=context.openInstagramSync(1),newOpen=context.openInstagramSync(2);
  two.resolve(result(2,{op_id:42,status:'done',notice:'<img src=x>',counts:{imported:7}}));await newOpen;
  const latest=body().innerHTML;assert(latest.includes('добавлено 7'));assert(latest.includes('&lt;img'));assert(!latest.includes('<img'));
  one.resolve(result(1,{op_id:41,status:'done',counts:{imported:999}}));await oldOpen;
  assert.equal(body().innerHTML,latest);
  const hidden=deferred();context.api=()=>hidden.promise;const hiddenOpen=context.openInstagramSync(2);
  context.push('other');const before=body().innerHTML;
  hidden.resolve(result(2,{op_id:50,status:'done'}));await hiddenOpen;assert.equal(body().innerHTML,before);
  context.api=async()=>result(2);await context.openInstagramSync(1);assert(body().innerHTML.includes('неполный статус'));
  context.igGetState().accounts.push({id:3,kind:'personal',status:'active'});
  let personalCalls=0;context.api=async()=>{personalCalls++;return result(3)};await context.openInstagramSync(3);
  assert.equal(personalCalls,0);assert(body().innerHTML.includes('Для личного аккаунта'));
  console.log('VM: lazy, read-only open, ack, single-flight, idempotent retry, stale/hidden responses, wrong account, XSS, personal account');
})().catch(error=>{console.error(error);process.exit(1)});
"""


def test_instagram_history_screen_vm(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("нет node")
    probe = tmp_path / "instagram_sync_probe.js"
    probe.write_text(PROBE, encoding="utf-8")
    result = subprocess.run(
        [node, str(probe)], check=False, cwd=ROOT, text=True, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
