'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const screens = path.resolve(__dirname, '../../mini_app/screens');
const notices = [];
const timer = [];
const pending = [];
const operationSource = { innerHTML: '' };
const env = vm.createContext({
  document: { readyState: 'loading', addEventListener() {}, getElementById(id) {
    return id === 'badgeSrc-more' ? operationSource : null;
  } },
  esc: String,
  plural: (_num, name) => name,
  api: url => new Promise((resolve, reject) => pending.push({ url, resolve, reject })),
  renderOpLiveBar: op => notices.push(['current', op]),
  markOpLiveBarStale: () => notices.push(['stale']),
  opLiveBarTick: () => timer.push('scheduled'),
});
vm.runInContext(fs.readFileSync(path.join(screens, 'tab_badges.js'), 'utf8'), env);
const refresh = env.refreshTabBadges;

(async () => {
  const first = refresh(true);
  const simultaneous = refresh(true);
  assert.equal(pending.length, 1, 'a timer and online event must share one request');
  assert.equal(pending[0].url, '/api/miniapp/badges');
  pending[0].resolve({ op: { id: 9 }, operations: 1 });
  await Promise.all([first, simultaneous]);
  assert.deepEqual(notices, [['current', { id: 9 }]]);

  const failure = refresh(true);
  pending[1].reject(Error('offline'));
  await failure;
  assert.deepEqual(notices.at(-1), ['stale'], 'offline state must not keep claiming current progress');
  assert.equal(timer.length, 2, 'failed update must keep the fast timer alive');

  const unknown = refresh(true);
  pending[2].resolve({ op: null, op_unavailable: true, operations: 0, operations_unavailable: true });
  await unknown;
  assert.deepEqual(notices.at(-1), ['stale'], 'unavailable DB is not a completed operation');
  assert.match(operationSource.innerHTML, /Статус очереди недоступен/);
  assert.doesNotMatch(operationSource.innerHTML, /В работе 0/);

  const withoutOp = refresh(true);
  pending[3].resolve({ operations: 0 });
  await withoutOp;
  assert.deepEqual(notices.at(-1), ['stale'], 'missing op field cannot clear a running bar');

  const recovered = refresh(true);
  pending[4].resolve({ op: { id: 9, done: 8 } });
  await recovered;
  assert.deepEqual(notices.at(-1), ['current', { id: 9, done: 8 }]);

  const finished = refresh(true);
  pending[5].resolve({ op: null, operations: 0 });
  await finished;
  assert.deepEqual(notices.at(-1), ['current', null], 'explicit no-op result clears the bar');
  assert.equal(operationSource.innerHTML, '', 'confirmed zero clears the stale queue notice');
  assert.equal(timer.length, 6);

  await refresh(false);
  assert.equal(pending.length, 6, 'successful updates still respect normal throttling');
  console.log('badge refresh: single-flight, fast retry, stale marker, recovery and clear passed');
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
