import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {performance} from 'node:perf_hooks';

const context = vm.createContext({});
vm.runInContext(fs.readFileSync('mini_app/network_inventory.js', 'utf8').replace('export function', 'function'), context);
const parse = source => context.networkInventoryParse(source);
const compare = (a, b) => context.networkInventoryCompare(parse(a).rows, parse(b).rows);

const a = '\uFEFFtype\tkey\tname\tproject\r\nchannel\tA9\tCafe\u0301\tРовно\r\nbot\tb9\tЧай\tЛьвов\r\n';
const b = 'channel\ta9\tCafé\tРовно\ngroup\tb9\tЧай\tЛьвов\naccount\tc9\tМенеджер\tКиев';
assert.equal(parse(a).issues.length, 0);
assert.equal(parse(a).rows.get('a9').name, 'Café');
assert.equal(compare(a,b).counts.same, 1);
assert.equal(compare(a,b).counts.conflict, 1);
assert.equal(compare(a,b).counts.desired, 1);
assert.equal(compare(b,a).counts.existing, 1);

const exact = 'channel\t9007199254740992\tA\tP\nchannel\t9007199254740993\tA\tP';
assert.equal(parse(exact).rows.size, 2);
assert.equal(compare(exact, exact.replaceAll('\tP','\tQ')).counts.changed, 2);
const dup = parse('group\tops\tx\tA\nchannel\tOPS\ty\tA\nsecret\tkey\tz\tA\n');
assert.equal(dup.issues.length, 2);
assert.equal(dup.issues[0].line, 2);
assert.match(dup.issues[0].error, /1/);
assert.equal(parse('channel\ta\t\u202eX\tP').issues.length, 1);
assert.equal(parse('channel\ta\tX\t').issues.length, 1);
assert.ok(parse('x'.repeat(512*1024+1)).error);

const make = (lo, hi, moved = false) => Array.from({length:hi-lo}, (_,k) => {
  const i = k+lo;
  return ['channel','key-'+i,'Мой ресурс '+i, moved && i%5 === 0 ? 'Новый проект' : 'Проект'].join('\t');
}).join('\n');
const current = make(0,5000), desired = make(200,5200,true);
assert.ok(parse(make(0,5001)).error);
const over = context.networkInventoryProject({name:'Проект',id:7,nodes:
  Array.from({length:5001}, (_,i)=>({type:'channel',object_id_text:String(i+1),label:'Канал',resource_available:true}))});
assert.equal(over.count,5001);
assert.ok(over.error, 'A project beyond the cap must not offer partial import');
const runs = [];
for (let i=0; i<12; i++) {
  const start = performance.now(), result = compare(current, desired);
  runs.push(performance.now()-start);
  assert.equal(result.rows.length, 5200);
  assert.deepEqual({...result.counts}, {same:3840, changed:960, conflict:0, desired:200, existing:200});
}
runs.sort((x,y)=>x-y);
console.log('5000 + 5000 строк, 5200 ключей:', {p50_ms:+runs[5].toFixed(1), p95_ms:+runs[11].toFixed(1)});
