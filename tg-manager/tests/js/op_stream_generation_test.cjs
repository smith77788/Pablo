'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.resolve(__dirname, '../../mini_app/index.html'), 'utf8');
const source = html.slice(html.indexOf('let _sseRetry = 0;'), html.indexOf('// Итог завершённой операции прямо в мини-аппе.'));

const pending = [], streams = [], applied = [], timers = new Map(), cancelled = new Map();
let handle = 0, reauth = 0;
const hLive = {style: {}}, sseVal = {};
class FakeSource {
  constructor(url) { this.url = url; this.events = new Map(); this.closed = 0; streams.push(this); }
  addEventListener(kind, fn) { this.events.set(kind, fn); }
  emit(kind, data) { this.events.get(kind)({data: JSON.stringify(data)}); }
  close() { this.closed++; }
}
const ctx = vm.createContext({
  TK:'fixture', _hadOpProgress:false, SSE: null, EventSource: FakeSource, encodeURIComponent,
  document: {getElementById: id => id === 'hLive' ? hLive : sseVal},
  setTimeout: (fn, ms) => { timers.set(++handle, {fn,ms}); return handle; },
  clearTimeout: id => { if (timers.has(id)) cancelled.set(id, timers.get(id)); timers.delete(id); },
  urlTicket: () => new Promise((resolve,reject) => pending.push({resolve,reject})),
  _reAuth: async () => { reauth++; throw new Error("fixture renewal failed"); },
  renderCards: data => applied.push(['stats',data]),
  renderAct: rows => applied.push(['activity',rows]),
  renderOpProgress: rows => applied.push(['progress',rows]),
  liveOpRows: rows => applied.push(['rows',rows]),
  queueOpComplete: data => applied.push(['complete',data]),
});
vm.runInContext(source, ctx);
const open = ctx.openSSE;

async function finishTicket(value) {
  const opening = open();
  pending.at(-1).resolve(value);
  await opening;
  return streams.at(-1);
}

(async ()=>{
  const old = await finishTicket('first');
  old.onopen();
  const current = await finishTicket('second');
  current.onopen();
  assert.equal(old.closed, 1);
  old.onerror();
  old.emit('auth_expired', {});
  old.emit('op_progress',{items:[{id:1}]});
  old.emit('op_complete',{id:1});
  old.emit('stats',{count:99});
  old.emit('activity',{items:[{id:1}]});
  old.onopen();
  assert.equal(current.closed, 0, 'obsolete callback must not close the current stream');
  assert.equal(reauth, 0);
  assert.equal(timers.size, 0);
  assert.equal(applied.length, 0);
  assert.equal(sseVal.textContent, '🟢 Подключено');
  current.emit('op_progress',{items:[{id:2,total:1,done:0,pct:0}]});
  current.emit('op_complete',{id:2});
  assert.equal(applied.length, 3);
  current.onerror();
  current.onerror();
  assert.equal(current.closed, 1);
  assert.equal(timers.size, 1);
  const previousHandle = [...timers.keys()][0];
  assert.equal(timers.get(previousHandle).ms, 6000);
  const active = await finishTicket('third');
  active.onopen();
  cancelled.get(previousHandle).fn(); // callback already queued before clearTimeout
  assert.equal(active.closed, 0);
  assert.equal(pending.length, 3);

  const obsoleteTicket = open(), latestTicket = open();
  pending.at(-1).resolve('latest');
  await latestTicket;
  pending.at(-2).reject(new Error('obsolete request failed'));
  await obsoleteTicket;
  assert.equal(timers.size, 0);
  const live = streams.at(-1);
  live.emit('auth_expired',{});
  assert.equal(live.closed,1);
  assert.equal(reauth,1);
  assert.equal(timers.size,1);
  assert.equal([...timers.values()][0].ms, 15000);

  const beforeRepeatedFailure = await finishTicket('retry-in-production');
  beforeRepeatedFailure.onopen();
  beforeRepeatedFailure.onerror();
  const repeating = await finishTicket('subsequent-transport-failure');
  repeating.onerror();
  assert.equal(reauth, 2, 'second consecutive transport failure asks for one renewal');
  assert.equal(timers.size, 1, 'rejected renewal leaves exactly one fallback');
  assert.equal([...timers.values()][0].ms, 12000);
  console.log('stream generation protects progress, final notices, auth and reconnect');
})().catch(err=>{ console.error(err); process.exitCode=1; });
