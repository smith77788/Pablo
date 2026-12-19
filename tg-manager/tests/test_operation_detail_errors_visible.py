"""Сбой API на экране операции не маскируется под отсутствие данных."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from tests.miniapp_source import js_function


def _detail_source() -> str:
    return js_function("openOpDetail")


def test_operation_request_error_is_not_reported_as_not_found():
    node = shutil.which("node")
    if not node:
        pytest.skip("нужен Node.js")
    source = "\n".join(js_function(name) for name in (
        "openOpDetail", "_opDetailCurrent", "_opDetailScopeCurrent", "_opDetailAcceptedScope",
    ))
    fixture = r"""
const assert = require('node:assert/strict');
const elements = {}, STACK = [];
const scope = {token:'fixture', proof:'fixture'};
const _deviceProof = scope.proof, _editorAuth = () => scope;
let OPDET_RUN = 0, OPDET_STOP, OPDET_REPORT, OPLOG_T, response = 'fail';
const txt = (id, value) => elements[id] = value;
const push = screen => STACK[0] = screen;
const empty = (_, msg) => msg, errRu = e => e.message;
const retryCall = (name,id) => `${name}(${id})`;
const errHtml = (msg,retry) => `${msg} · ${retry}`;
const api = async (path,options) => {
  assert.equal(path,'/api/miniapp/operation/42');
  assert.equal(options.editorScope,scope);
  assert.equal(options.editorActive(),true);
  if (response === 'fail') throw new Error('Сервис временно недоступен');
  return null;
};
(async () => {
  await openOpDetail(42);
  assert.equal(elements.opdetBody,'Сервис временно недоступен · openOpDetail(42)');
  response = 'absent';
  await openOpDetail(42);
  assert.equal(elements.opdetBody,'Операция не найдена');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run([node, "-"], input=source + "\n" + fixture, text=True, check=True)


def test_journal_error_is_visible_and_retryable():
    source = _detail_source()
    assert ".catch(()=>({logs:[]}))" not in source
    assert "Не удалось загрузить журнал операции" in source
    assert "Повторить загрузку журнала" in source
