import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import vm from 'node:vm';

const root = process.argv[2];
const calls = [], claims = new Set();
let failSend = false;
const context = vm.createContext({Date, console});
const sdk = new vm.SyntheticModule(['api','db'], function () {
  this.setExport('api', { async sendMessage(payload) {
    calls.push(payload);
    if (failSend) throw new Error('Ошибка доставки');
  }});
  this.setExport('db', {async run(query, args) {
    assert.match(query, /INSERT OR IGNORE/);
    const key = args[':key'];
    if(claims.has(key)) return {rowsAffected:0};
    claims.add(key);return {rowsAffected:1};
  }});
}, {context});
const modules = new Map();
async function moduleAt(file) {
  if(modules.has(file)) return modules.get(file);
  const mod = new vm.SourceTextModule(await fs.readFile(file,'utf8'), {context,identifier:file});
  modules.set(file,mod);
  await mod.link((specifier, parent) => specifier==='sdk'?sdk:moduleAt(path.resolve(path.dirname(parent.identifier),specifier)));
  return mod;
}
const handler = await moduleAt(path.join(root,'tgcloud/handlers/message.js'));
await handler.evaluate();
const run = handler.namespace.default;
const reply = await moduleAt(path.join(root,'tgcloud/lib/reply.js'));
const match = reply.namespace.matchRule;
assert.equal(match({trigger_type:'any'},'   '),true);
assert.equal(match({trigger_type:'any'},''),false);
assert.equal(match({trigger_type:'keyword',keyword:'нет, привет',match_mode:'contains'},' Ну привет! '),true);
assert.equal(match({trigger_type:'keyword',keyword:'да, привет',match_mode:'starts'},' Привет мир '),true);
assert.equal(match({trigger_type:'keyword',keyword:'привет',match_mode:'exact'},'Привет мир'),false);
const message = {chat:{id:55,type:'private'},from:{first_name:'<Иван & "друг">'},text:'/start'};
await Promise.all([run(message,{update:{update_id:1}}),run(message,{update:{update_id:1}})]);
assert.equal(calls.length,1);
assert.match(calls[0].text,/&lt;Иван &amp; &quot;друг&quot;&gt;/);
assert.ok(calls[0].text.includes('${globalThis.pwned=true}'));
assert.equal(vm.runInContext('globalThis.pwned',context),undefined);
assert.equal(calls[0].reply_markup.inline_keyboard[0][0].url,'https://example.org');
await run({...message,text:' YES '},{update:{update_id:2}});
assert.equal(calls[1].text,'OK');
await run({...message,text:'unknown'},{update:{update_id:3}});
assert.equal(calls[2].text,'Запасной');
await run({...message,chat:{id:55,type:'group'}},{update:{update_id:4}});
await run({...message,text:undefined},{update:{update_id:5}});
assert.equal(calls.length,3);
await assert.rejects(run(message,{}),/update_id/);
failSend=true;
await assert.rejects(run(message,{update:{update_id:6}}),/Ошибка доставки/);
await run(message,{update:{update_id:6}});
assert.equal(calls.length,4);
console.log('Serverless SDK runtime: passed');
