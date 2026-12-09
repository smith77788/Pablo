"""Exercise the real Mini App module with fixture-only HTTP and DOM."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_route_check_never_claims_success_without_current_confirmed_delivery():
    js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const pending = [], notices = [];
let shown = true;
let err = {textContent:''}, btn = {disabled:false};
const c = {
  document:{getElementById: id => id === 'nrErr' ? err : id === 'nrTestButton' ? btn
            : id === 'nrMbg' ? {classList:{contains:()=>shown}} : null},
  api:(path,opts)=>new Promise((res,rej)=>pending.push({path,opts,res,rej})),
  errRu:(x,d)=>x?.message||d, toast: x=>notices.push(x),
};
vm.createContext(c);
vm.runInContext(fs.readFileSync('mini_app/screens/notify_routes.js','utf8'),c);
function route(id) { vm.runInContext('_nrEdit = {id:' + id + '}; _nrSeq++;', c); }
(async () => {
  route(20);
  const notConfirmed = c.nrouteTest(20,btn);
  pending[0].res({ok:false});
  await notConfirmed;
  assert.deepEqual(notices, []);
  assert.match(err.textContent, /Не удалось подтвердить доставку/);

  const oldButton = btn;
  const timeout = c.nrouteTest(20,oldButton);
  route(20);
  err = {textContent:''};
  btn = {disabled:true};
  await c.nrouteTest(20,btn);
  assert.equal(pending.length,2, 'reopening must not duplicate an in-flight check');
  pending[1].rej(Error('Сервер не отвечает'));
  await timeout;
  assert.equal(err.textContent,'');
  assert.equal(btn.disabled,false, 'a reopened current route must not remain disabled');

  const knownError = c.nrouteTest(20,btn);
  pending[2].rej(Object.assign(Error('Канал не принял сообщение'), {status:400}));
  await knownError;
  assert.equal(err.textContent,'Канал не принял сообщение');

  const unknownError = c.nrouteTest(20,btn);
  pending[3].rej(Error('Сервер не отвечает'));
  await unknownError;
  assert.match(err.textContent,/Не удалось подтвердить доставку/);
  assert.match(err.textContent,/Проверьте канал перед повтором/);

  const differentEditor = c.nrouteTest(20,btn);
  route(21);
  pending[4].res({ok:true});
  await differentEditor;
  assert.deepEqual(notices, []);
  await c.nrouteTest(20,btn);
  assert.equal(pending.length,5,'stale control cannot check a previous route');

  const valid = c.nrouteTest(21,btn);
  pending[5].res({ok:true});
  await valid;
  assert.equal(notices.length,1);
  assert.match(notices[0],/отправлено/);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    result = subprocess.run(["node", "-e", js], cwd=ROOT, capture_output=True,
                            text=True, timeout=10)
    assert result.returncode == 0, result.stderr
