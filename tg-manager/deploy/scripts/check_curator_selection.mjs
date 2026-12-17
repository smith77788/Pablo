import assert from 'node:assert/strict';
import fs from 'node:fs';
import {runInNewContext} from 'node:vm';
import {test} from 'node:test';

const source=fs.readFileSync('mini_app/screens/community_builder.js','utf8');
const helper=source.slice(source.indexOf('function _cbKnowledgeCanSelect('),source.lastIndexOf('\n}', source.indexOf('function cbAgentsFilter(')));
const knowledge=id=>({id,agent_key:'knowledge_curator',kind:'kb_candidate',status:'proposed',can_apply:true});
const result=(id,status,ok)=>({ok,action:{id,status,community_id:27,agent_key:'knowledge_curator',kind:'kb_candidate'}});
function fixture(ids=[11,12,13], rows=[knowledge(11),knowledge(12),{...knowledge(13),kind:'intro'}]) {
  const nodes=ids.map(id=>({dataset:{cbKnowledgeId:String(id)},checked:false}));
  const apply={}, count={}, calls=[], notices=[], replay=[];
  let scope={}, currentPane=true, confirm=async()=>true, send=async(id)=>result(id,'applied',true), reads=0;
  const pane={isConnected:true,closest:()=>currentPane,querySelectorAll:sel=>sel.endsWith(':checked')?nodes.filter(n=>n.checked):nodes,
    querySelector:sel=>sel.includes('count')?count:apply};
  const ctx={CB:{com:{id:27},tab:'agents',agentsView:1,agents:{actions:rows}},STACK_REV:1,
    document:{getElementById:()=>pane},_editorAuth:()=>scope,askConfirm:(...args)=>confirm(...args),
    api:async (url,opts)=>{calls.push([url,JSON.parse(opts.body)]);replay.push(opts.noAuthReplay);return await send(Number(url.split("/").at(-1)));},
    toast:x=>notices.push(x),cbPaneAgents:async()=>{reads++;}};
  const proofAtRender=scope;
  pane.cbKnowledgeView=()=>scope===proofAtRender&&currentPane&&ctx.CB.agentsView===1;
  runInNewContext(helper,ctx);
  return {ctx,nodes,apply,count,calls,notices,replay,reads:()=>reads,retire:()=>{scope={};},
    changeView:()=>{ctx.STACK_REV++;}, confirm:fn=>{confirm=fn;}, response:fn=>{send=fn;}};
}

test('selection applies only explicit curator material in its originating community',async()=>{
  const f=fixture();
  f.nodes[1].checked=true; f.nodes[2].checked=true;
  await f.ctx.cbKnowledgeSelect(2);
  assert.deepEqual(f.calls,[['/api/miniapp/cb/community/27/agent_action/12',{decision:'apply_knowledge'}]]);
  assert.deepEqual(f.replay,[true]);
  assert.equal(f.reads(),1);
  assert.match(f.notices[0],/Добавлено: 1/);
});

test('select visible has a hard limit, and a second click does not duplicate consent',async()=>{
  const ids=Array.from({length:23},(_,i)=>i+1);
  const f=fixture(ids,ids.map(knowledge));
  f.ctx.cbKnowledgeSelect(1);
  assert.equal(f.nodes.filter(n=>n.checked).length,20);
  assert.equal(f.count.textContent,'Выбрано: 20');
  let confirm, count=0;
  f.confirm(()=>{count++;return new Promise(r=>{confirm=r;});});
  const pending=f.ctx.cbKnowledgeSelect(2);
  await f.ctx.cbKnowledgeSelect(2);
  assert.equal(count,1);
  confirm(false); await pending;
  assert.deepEqual(f.calls,[]);
});

for(const why of ['proof','navigation'])test('stale '+why+' confirmation cannot write',async()=>{
  const f=fixture();f.nodes[0].checked=true;
  let approve;
  f.confirm(()=>new Promise(r=>{approve=r;}));
  const pending=f.ctx.cbKnowledgeSelect(2);
  if(why==='proof')f.retire();else f.changeView();
  approve(true);await pending;
  assert.deepEqual(f.calls,[]);
  assert.deepEqual(f.notices,[]);
});

test('unknown outcome stops the remaining rows without automatic replay',async()=>{
  const f=fixture();f.nodes[0].checked=f.nodes[1].checked=true;
  f.response(async()=>{throw Error('connection was lost');});
  await f.ctx.cbKnowledgeSelect(2);
  assert.deepEqual(f.calls,[['/api/miniapp/cb/community/27/agent_action/11',{decision:'apply_knowledge'}]]);
  assert.match(f.notices[0],/результат последнего запроса не подтверждён/);
  assert.equal(f.reads(),1);
});

test('a replacement proof cannot confirm a selection rendered by the old proof',async()=>{
  const f=fixture();
  f.nodes[0].checked=true;
  f.retire();
  let asked=0;
  f.confirm(async()=>{asked++;return true;});
  await f.ctx.cbKnowledgeSelect(2);
  assert.equal(asked,0);
  assert.deepEqual(f.calls,[]);
});

for(const [label, receipt] of [
  ['empty',{}], ['untyped',result(11,'applied','true')],
  ['contradictory',result(11,'applied',false)],
  ['another row',result(12,'applied',true)],
  ['another community',{ok:true,action:{...result(11,'applied',true).action,community_id:28}}],
])test(label+' receipt fences remaining writes and cannot misstate success',async()=>{
  const f=fixture();f.nodes[0].checked=f.nodes[1].checked=true;
  f.response(async()=>receipt);
  await f.ctx.cbKnowledgeSelect(2);
  assert.equal(f.calls.length,1);
  assert.match(f.notices[0],/Добавлено: 0 · отказ: 0 · результат последнего запроса не подтверждён/);
  assert.equal(f.reads(),1);
});

test('typed definitive failure and success keep their own rows',async()=>{
  const f=fixture();f.nodes[0].checked=f.nodes[1].checked=true;
  f.response(async(id)=>id===11?result(id,'failed',false):result(id,'applied',true));
  await f.ctx.cbKnowledgeSelect(2);
  assert.equal(f.calls.length,2);
  assert.match(f.notices[0],/^Добавлено: 1 · отказ: 1$/);
});
