"""Load the real notification feed script with synthetic deferred responses."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_notification_count_and_read_state_follow_the_current_render():
    js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const scope = {token:"verified-fixture",proof:"fixture-proof"};
const noop = () => {};
const c = {
  URLSearchParams,
  labels: [],
  renderQueue: [],
  waiting: [],
  window:{addEventListener:noop},
  document:{querySelectorAll:()=>[],addEventListener:noop},
  _editorAuth:()=>scope,
  _deviceProof:scope.proof,
  txt:()=>{},
  errHtml:s=>s,
  errRu:String,
  toast:()=>{},
  api:(url,opt)=>{
    assert.equal(opt?.editorScope,scope,'real handler must bind every request to the fixture proof');
    return new Promise((res,rej)=>c.waiting.push({url,opt,res,rej}));
  },
  _apiRaw:(url,opt)=>c.api(url,opt),
};
vm.createContext(c);
vm.runInContext(fs.readFileSync('mini_app/screens/notifications_feed.js','utf8'), c);
vm.runInContext(`setNotifBadge = n => labels.push(n);
  _nfRender = n => new Promise(res => renderQueue.push({n, res}));`, c);
const tick = () => new Promise(res => setImmediate(res));
const state = () => JSON.parse(vm.runInContext('JSON.stringify(NF_ROWS)', c));
(async () => {
  const older = c.loadNotificationsFeed();
  c.waiting[0].res({items:[],unread:9});
  await tick();
  const fresh = c.loadNotificationsFeed();
  c.waiting[1].res({items:[{id:42,unread:true}],unread:3});
  await tick();
  c.renderQueue[1].res();
  await fresh;
  c.renderQueue[0].res();
  await older;
  assert.deepEqual(c.labels,[3], 'late lazy render must not overwrite the current badge');

  const read = c.nfRead('42');
  assert.deepEqual(JSON.parse(c.waiting[2].opt.body), {ids:['42']});
  const differentFilter = c.loadNotificationsFeed();
  c.waiting[3].res({items:[{id:42,unread:true}],unread:3});
  await tick();
  c.renderQueue[2].res();
  await differentFilter;
  c.waiting[2].res({unread:2});
  await read;
  assert.equal(state()[0].unread, false, 'read must update the current row, not an old object');
  c.renderQueue[3].res();
  assert.equal(c.labels.at(-1), 2);

  vm.runInContext("NF_UNREAD_ONLY = true; NF_ROWS = [{id:'21',unread:true}];", c);
  const hideRead = c.nfRead('21');
  c.waiting[4].res({unread:1});
  await hideRead;
  assert.deepEqual(state(), [], 'rows read successfully must leave the unread-only list');
  c.renderQueue[4].res();

  const pendingLoad = c.loadNotificationsFeed();
  c.waiting[5].res({items:[{id:33,unread:true}],unread:7});
  await tick();
  const confirmedRead = c.nfRead('33');
  c.waiting[6].res({unread:6});
  await confirmedRead;
  assert.match(c.waiting[7].url, /notifications\?/);
  c.waiting[7].res({items:[],unread:6});
  await tick();
  c.renderQueue[6].res();
  c.renderQueue[5].res();
  await pendingLoad;
  assert.equal(c.labels.at(-1), 6, 'older fetch must not undo a confirmed read');
  assert.deepEqual(state(), []);

  c.txt = (id, value) => { if (id === 'nfList') c.lastList = value; };
  c.api = () => { throw Error('synthetic fetch failure'); };
  await c.loadNotificationsFeed();
  assert.match(c.lastList, /synthetic fetch failure/);
  assert.equal(vm.runInContext('NF_LOADING', c), false, 'loading must recover after a synchronous error');
})().catch(e => {console.error(e); process.exitCode = 1;});
"""
    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(["node", "-e", js], cwd=root, text=True,
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
