const assert = require('node:assert/strict');
const {test} = require('node:test');
const {readFileSync, readdirSync} = require('node:fs');
const {resolve, dirname} = require('node:path');
const vm = require('node:vm');
const A = require('../mini_app/screens/contact_agent.js');
const ids = {threadId:'t', runId:'r'};
const events = [
 {type:'RUN_STARTED', ...ids}, {type:'STEP_STARTED', stepName:'Поиск'},
 {type:'STATE_SNAPSHOT', snapshot:{contacts:[{id:'c', name:'<script>'}]}},
 {type:'TEXT_MESSAGE_START', messageId:'m', role:'assistant'},
 {type:'TEXT_MESSAGE_CONTENT', messageId:'m', delta:'Привет 👋'},
 {type:'TEXT_MESSAGE_END', messageId:'m'}, {type:'RUN_FINISHED', ...ids}
];
const wire = list => list.map(e => 'data: '+JSON.stringify(e)+'\n\n').join('');
function response(text, size=1) {
 const data = new TextEncoder().encode(text);
 let pos=0;
 return new Response(new ReadableStream({pull(c) {
   if(pos===data.length) {c.close(); return;}
   c.enqueue(data.slice(pos,pos+size)); pos=Math.min(data.length,pos+size);
 }}), {headers:{'Content-Type':'text/event-stream'}});
}
test('split UTF8, comments and multiline SSE preserve the whole honest result', async()=>{
 const text = ': heartbeat\n\nevent: ignored\nid: ignored\n' + wire(events);
 assert.deepEqual(await A.consume(response(text), ids), {answer:'Привет 👋', contacts:[{id:'c',name:'<script>'}]});
 const frames=[]; const p=A.parser(e=>frames.push(e));
 p.push('data: {"type":\n', false); p.push('data: "CUSTOM"}\n\n', true);
 assert.deepEqual(frames,[{type:'CUSTOM'}]);
});
test('terminal required, foreign run, error and cancelled never yield success', async()=>{
 for(const list of [events.slice(0,-1), [{...events[0],runId:'other'},...events.slice(1)],
   [...events.slice(0,-1),{type:'RUN_ERROR',message:'secret'}],
   [...events.slice(0,-1),{...events.at(-1),outcome:{type:'cancelled'}}]])
   await assert.rejects(A.consume(response(wire(list)), ids));
 await assert.rejects(A.consume(response(wire(events).trim()),ids));
});
test('new requests have fresh run ids and schema compatible containers',()=>{
 const a=A.newInput('Сколько'),b=A.newInput('Сколько');
 assert.notEqual(a.runId,b.runId); assert.deepEqual(a.tools,[]); assert.deepEqual(a.state,{});
});
test('typed failures are understandable without exposing server details',async()=>{
 for(const [code,expected] of [['AUTH_EXPIRED',/Сессия истекла/],['TIMEOUT',/слишком много времени/],['SEARCH_FAILED',/Поиск не выполнен/]])
  await assert.rejects(A.consume(response(wire([{type:'RUN_ERROR',code,message:'secret-server-value'}])),ids),error=>{
   assert.match(error.message,expected);assert(!error.message.includes('secret-server-value'));return true;
  });
});
function ui() {
 const nodes={}; const make = () => ({value:'Запрос',textContent:'',hidden:false,disabled:false,children:[],
   style:{},setAttribute(){},focus(){this.focused=true;},appendChild(x){this.children.push(x);}});
 for(const id of ['aiInput','aiSend','aiStop','aiChat','aiSearchStatus','aiRetry']) nodes[id]=make();
 let resolveFetch, calls=0, renewals=0; const records=[];
 const context={console,AbortController,DOMException,ContactAgent:A,TK:'test',AI_CHAT_HISTORY:[],
   setTimeout,clearTimeout,errRu:e=>e.message,appendAiMsg(){},openContactDetail(){},
   document:{getElementById:id=>nodes[id],createElement:make,querySelectorAll:()=>[]},
   fetch:(_url, opts)=>{calls++; records.push(opts); return new Promise((yes,no)=>{
     resolveFetch=yes; opts.signal.addEventListener('abort',()=>no(new DOMException('Прервано','AbortError')));
   });}};
 context._reAuth=async()=>{renewals++;context.TK='renewed-token';};
 const indexPath=process.env.CONTACT_AGENT_INDEX || resolve(__dirname,'../mini_app/index.html');
 const page=readFileSync(indexPath,'utf8');
 // Главный скрипт разобран на модули screens/app_*.js: функции экрана живут
 // там, а состояние (`let AI_…`) осталось в странице — берём и то и другое.
 const appDir=resolve(dirname(indexPath),'screens');
 const html=page+'\n'+readdirSync(appDir).filter(f=>/^app_.*\.js$/.test(f)).sort()
   .map(f=>readFileSync(resolve(appDir,f),'utf8')).join('\n');
 const state=['AI_ACTIVE_RUN','AI_LAST_QUERY'].map(n=>{
   const m=html.match(new RegExp('^let '+n+' = [^;\\n]*;$','m'));
   assert.ok(m,'не нашлось состояние '+n); return m[0];}).join('\n');
 const from=html.indexOf('function appendAiContacts(contacts) {');
 assert.ok(from>=0,'не нашлась appendAiContacts');
 const code=state+'\n'+html.slice(from,html.indexOf('// Экран был страницей чисел',from));
 vm.createContext(context); vm.runInContext(code,context);
 return {context,nodes,calls:()=>calls,resolve:r=>resolveFetch(r),records,renewals:()=>renewals};
}
test('UI single flight, Stop and explicit Retry work without duplicate results',async()=>{
 const u=ui(); const p=u.context.sendAiQuery();
 assert.equal(u.nodes.aiSend.disabled,true);
 u.nodes.aiInput.value='Второй'; await u.context.sendAiQuery(); assert.equal(u.calls(),1);
 u.context.stopAiQuery(); await p;
 assert.equal(u.nodes.aiRetry.hidden,false); assert.equal(u.nodes.aiSend.disabled,false);
 assert.match(u.nodes.aiSearchStatus.textContent,/Результат не получен/);
 u.context.retryAiQuery(); assert.equal(u.calls(),2);
 u.resolve(response(wire([{...events[0],threadId:'wrong'},...events.slice(1)])));
 await new Promise(resolve=>setImmediate(resolve));
});
test('contact names and IDs use textContent and closures, never HTML',()=>{
 const u=ui(); let opened;
 u.context.openContactDetail=id=>{opened=id;};
 const id='\" onclick=alert(1)'; u.context.appendAiContacts([{id,name:'<img onerror=alert(1)>'}]);
 const button=u.nodes.aiChat.children[0].children[0];
 assert.equal(button.textContent,'<img onerror=alert(1)>'); button.onclick(); assert.equal(opened,id);
 assert.equal(button.innerHTML,undefined);
});
test('401 before the stream renews once with a fresh run id and token',async()=>{
 const u=ui(), pending=u.context.sendAiQuery();
 u.resolve(new Response('',{status:401}));await new Promise(resolve=>setImmediate(resolve));
 assert.equal(u.calls(),2);assert.equal(u.renewals(),1);
 assert.notEqual(JSON.parse(u.records[0].body).runId,JSON.parse(u.records[1].body).runId);
 assert.equal(u.records[1].headers.Authorization,'Bearer renewed-token');
 u.resolve(new Response('',{status:401}));await pending;
 assert.equal(u.calls(),2);assert.equal(u.nodes.aiRetry.hidden,false);
});
test('revoked session reauth failure never replays the search',async()=>{
 const u=ui();u.context._reAuth=async()=>{throw Error('Вход завершён');};
 const pending=u.context.sendAiQuery();u.resolve(new Response('',{status:401}));await pending;
 assert.equal(u.calls(),1);assert.match(u.nodes.aiSearchStatus.textContent,/Вход завершён/);
});
test('reauth resolving without a fresh token never replays the search',async()=>{
 const u=ui();u.context._reAuth=async()=>{};
 const pending=u.context.sendAiQuery();u.resolve(new Response('',{status:401}));await pending;
 assert.equal(u.calls(),1);assert.match(u.nodes.aiSearchStatus.textContent,/Сессия истекла/);
});
