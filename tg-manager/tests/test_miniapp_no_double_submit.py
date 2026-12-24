"""Offline contract for the actual Mini App api() in-flight request wrapper."""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from tests.miniapp_source import source_of


NODE = shutil.which("node")
requires_node = pytest.mark.skipif(NODE is None, reason="нужен node")

# Only the transport is simulated. Extract the real wrapper and the real
# proof/scope construction: no application network or DOM calls take place.
_BOOT = r"""
const assert = require('node:assert/strict');
const _API_INFLIGHT = new Map();
const requests = [];
let _editorScope, _accChannelsView;
let TK = 'synthetic-fixed-token';
const tg = {initData:'synthetic-proof-A'};
const _mirrorId = () => '';
function _apiRaw(path, options) {
  return new Promise((resolve, reject) => {
    requests.push({path, options, resolve, reject});
  });
}
const base = '/api/miniapp/synthetic-resource/1';
function send(scope, body = '{"fixture":"A"}', path = base, method = 'POST') {
  return api(path, {method,body,...(scope ? {editorScope:scope} : {})});
}
"""


def _function(name: str) -> str:
    """Функция целиком по балансу скобок.

    Начало тела ищем ПОСЛЕ закрывающей скобки сигнатуры, а не первым `{` подряд:
    у `api(path, opts={})` первый `{` — это значение по умолчанию, и наивный
    поиск возвращал пустое `{}`. Проверка при этом оставалась зелёной на всём,
    что искала через `not in`."""
    src = source_of(name)
    m = re.search(r"^(?:async )?function " + re.escape(name) + r"\s*\(", src, re.M)
    assert m, f"функция {name} не найдена"
    k, par = m.end() - 1, 0
    while True:
        if src[k] == "(":
            par += 1
        elif src[k] == ")":
            par -= 1
            if par == 0:
                break
        k += 1
    i = src.index("{", k)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():j + 1]
    raise AssertionError(f"не закрылось тело {name}")


def _execute(check: str) -> None:
    functions = "\n".join(_function(name) for name in ("_editorProof", "_editorAuth", "api"))
    # Node can otherwise exit cleanly when code is stuck on an unresolved
    # promise with nothing queued. Require an explicit successful completion.
    script = _BOOT + "\n" + functions + "\n(async () => {\n" + check + r"""
    })().then(
      () => process.stdout.write('contract complete'),
      error => { console.error(error); process.exitCode=1; },
    );
    """
    result = subprocess.run([NODE, "-"], input=script, text=True, capture_output=True, timeout=12)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "contract complete", "ожидания теста не завершились"


@requires_node
@pytest.mark.parametrize("scoped", [False, True])
def test_api_dedups_in_flight_mutations(scoped):
    _execute(f"const scope = {'_editorAuth()' if scoped else 'null'};" + r"""
      const a = send(scope), b = send(scope);
      assert.equal(requests.length, 1);
      const answer = {result:'only one transport call'};
      requests[0].resolve(answer);
      assert.equal(await a, answer);
      assert.equal(await b, answer);
      const next = send(scope);
      assert.equal(requests.length, 2, 'successful requests must leave the pending map');
      requests[1].resolve('new response');
      assert.equal(await next, 'new response');
    """)


@requires_node
def test_same_request_isolated_between_synthetic_proofs():
    _execute(r"""
      const first = _editorAuth();
      const a = send(first), again = send(first);
      tg.initData = 'synthetic-proof-B';
      const second = _editorAuth();
      assert.equal(first.token,second.token, 'hold the token fixed and change only proof');
      const b = send(second);
      assert.equal(requests.length,2, 'identical requests in different proofs cannot share transport');
      requests[0].resolve({result:'A'});
      assert.deepEqual(await a,{result:'A'});
      assert.deepEqual(await again,{result:'A'});
      const stillSecond = send(second);
      assert.equal(requests.length,2, 'first scope cleanup must not clear a second pending request');
      requests[1].resolve({result:'B'});
      assert.deepEqual(await b,{result:'B'});
      assert.deepEqual(await stillSecond,{result:'B'});
    """)


@requires_node
def test_key_includes_method_path_and_body():
    _execute(r"""
      const scope = _editorAuth();
      const attempts = [send(scope), send(scope,'{"fixture":"B"}'),
        send(scope,'{"fixture":"A"}',base+'/other'),
        send(scope,'{"fixture":"A"}',base,'DELETE')];
      assert.equal(requests.length,4);
      requests.forEach((request,index)=>request.resolve(index));
      assert.deepEqual(await Promise.all(attempts),[0,1,2,3]);
    """)


@requires_node
def test_reads_and_uploads_are_not_deduped():
    _execute(r"""
      const scope = _editorAuth();
      const form = new FormData();
      form.append('fixture', 'no real upload');
      const get = () => api(base, {editorScope:scope});
      const upload = () => api(base, {method:'POST',editorScope:scope,body:form});
      const attempts = [get(),get(),upload(),upload()];
      assert.equal(requests.length,4);
      assert.equal(requests[2].options.body,form);
      assert.equal(requests[3].options.body,form);
      requests.forEach((request,index)=>request.resolve(index));
      assert.deepEqual(await Promise.all(attempts),[0,1,2,3]);
    """)


@requires_node
@pytest.mark.parametrize("scoped", [False, True])
def test_entry_is_removed_when_request_finishes(scoped):
    _execute(f"const scope = {'_editorAuth()' if scoped else 'null'};" + r"""
      const a = send(scope), b = send(scope);
      assert.equal(requests.length,1);
      const failure = new Error('synthetic transport failure');
      const failed = Promise.allSettled([a,b]);
      requests[0].reject(failure);
      for (const result of await failed) {
        assert.equal(result.status,'rejected');
        assert.equal(result.reason,failure);
      }
      const later = send(scope);
      assert.equal(requests.length,2, 'failed requests must leave the pending map');
      requests[1].resolve('recovered');
      assert.equal(await later,'recovered');
    """)


def test_real_request_still_happens_through_api_raw():
    """The transport/401/paywall behavior remains outside the dedup wrapper."""
    raw = _function("_apiRaw")
    assert "fetchT(" in raw
    assert "r.status === 401" in raw
    assert "showPaywall(" in raw
