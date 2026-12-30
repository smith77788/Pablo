"""Use the production screen in Node with synthetic deferred API responses."""
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.miniapp_source import shared_helpers_js

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_vault_dialog_list_keeps_only_the_latest_visible_query():
    js = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const search = {value: ''};
let list = {};
let pending = [];
let rendered = [];
const scope = {token:'token',proof:'fixture-proof'};
let c = {_editorAuth:()=>scope,_editorScope:scope,_deviceProof:scope.proof,_editorProof:()=>scope.proof,
         _vaultExportReceipt:null,VAULT_VIEWER_ID:1,VAULT_READ_ONLY:false,_vaultOwnerRevision:0,
         document:{getElementById: id => id === 'vaultSearch' ? search : list},
         VAULT_OWNER_ID: 1, VAULT_FOLDER:'all', tg:{initData:'fixture'}, TK:'token',
         api: path => new Promise((res, rej) => pending.push({path, res, rej})),
         vaultPath: path => path,
         renderVaultChats: parsed => rendered.push(parsed),
         _VAULT_COUNTS: {},
        };
vm.createContext(c);
vm.runInContext(process.argv[2], c);
vm.runInContext(fs.readFileSync('mini_app/screens/vault_state.js', 'utf8'), c);
vm.runInContext(fs.readFileSync('mini_app/screens/vault_dialogs.js', 'utf8'), c);
const reload = () => c.reloadVaultDialogs();
const response = n => ({chats: [n], counts:{all:n}});
(async () => {
  const first = reload();
  c.VAULT_FOLDER = 'waiting';
  const second = reload();
  assert.match(pending[0].path, /folder=all$/);
  assert.match(pending[1].path, /folder=waiting$/);
  pending[1].res(response(2));
  await second;
  pending[0].res(response(1));
  assert.equal(await first, undefined);
  assert.deepEqual(rendered, [[2]]);
  assert.equal(c._VAULT_COUNTS.all, 2);

  const noSearch = reload();
  search.value = 'new query';
  pending[2].rej(Error('stale failure'));
  assert.equal(await noSearch, undefined);
  assert.deepEqual(rendered, [[2]]);

  const query = reload();
  assert.match(pending[3].path, /q=new%20query$/);
  const sameQueryNewRequest = reload();
  pending[4].res(response(4));
  assert.equal((await sameQueryNewRequest).counts.all, 4);
  pending[3].res(response(3));
  await query;
  assert.deepEqual(rendered, [[2], [4]]);

  const oldElement = reload();
  list = {};
  pending[5].res(response(5));
  await oldElement;
  assert.deepEqual(rendered, [[2], [4]]);

  const oldOwner = reload();
  c.VAULT_OWNER_ID = 2;
  pending[6].rej(Error('previous owner failure'));
  assert.equal(await oldOwner, undefined);
  const current = reload();
  pending[7].rej(Error('latest query failed'));
  await assert.rejects(current, /latest query failed/);
  assert.deepEqual(rendered, [[2], [4]]);
})().catch(e => {console.error(e); process.exitCode = 1;});
"""
    result = subprocess.run(["node", "-e", js, "", shared_helpers_js()], cwd=ROOT, text=True,
                            capture_output=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_vault_note_is_bound_to_the_loaded_dialog_info():
    js = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
let info = {innerHTML:''};
const note = {value:'synthetic note'};
let shown = true;
const calls = [], notices = [];
let callback;
const scope = {token:'token', proof:'fixture-proof'};
const c = {
  document:{getElementById: id => ({
    vaultInfoBody:info, vaultNote:note,
    'mo-vault-info':{classList:{contains:()=>shown}},
    's-vaultchat':{classList:{contains:()=>true}},
  })[id]},
  VAULT_CHAT: 20, VAULT_OWNER_ID: 1, VAULT_VIEWER_ID:1, VAULT_READ_ONLY:false, VAULT_INFO:null,
  _vaultExportReceipt:{scope,owner:1,viewer:1,revision:0},
  tg:{initData:'fixture'}, TK:'token', _editorScope:scope, _deviceProof:scope.proof,
  _editorAuth:()=>scope, _editorProof:()=>scope.proof, _vaultOwnerRevision:0, STACK_REV:0,
  api: (path, opt) => {
    calls.push({path,opt});
    if (!opt?.method) {
      assert.equal(opt.editorScope,scope); assert.equal(opt.editorActive(),true);
      return Promise.resolve({peer_name:'Fixture',chat_id:20});
    }
    return new Promise(res => { callback = res; });
  },
  vaultPath: path => path, showModal:()=>{}, esc: v=>String(v), num: p=>p||0,
  toast: s=>notices.push(s), errHtml:(msg)=>msg, errRu:(err)=>String(err),
};
vm.createContext(c);
vm.runInContext(process.argv[2], c);
vm.runInContext(fs.readFileSync('mini_app/screens/vault_state.js', 'utf8'), c);
vm.runInContext(fs.readFileSync('mini_app/screens/vault_dialogs.js', 'utf8'), c);
vm.runInContext("_vaultChatView={owner:1,chat:'20',scope:_editorScope,receipt:_vaultExportReceipt}",c);
(async () => {
  await c.openVaultDialogInfo(20);
  assert.equal(calls.length, 1);
  const stale = c.saveVaultNote(19);
  assert.equal(calls.length, 1, 'tap from a past dialog must not use current textarea');
  await stale;
  c.VAULT_READ_ONLY = true;
  await c.saveVaultNote(20);
  assert.equal(calls.length, 1, 'read-only mode cannot save locally');
  c.VAULT_READ_ONLY = false;
  const valid = c.saveVaultNote(20);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].path, '/api/miniapp/vault/chat/20/state?owner_id=1');
  assert.equal(JSON.parse(calls[1].opt.body).note, 'synthetic note');
  assert.equal(calls[1].opt.noAuthReplay,true); assert.equal(calls[1].opt.noReplay,true);
  shown = false;
  callback({});
  await valid;
  assert.deepEqual(notices, [], 'closed dialog must not show previous toast');
})().catch(e => {console.error(e); process.exitCode = 1;});
"""
    result = subprocess.run(["node", "-e", js, "", shared_helpers_js()], cwd=ROOT, text=True,
                            capture_output=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
