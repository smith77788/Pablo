"""A queue increment without journal evidence is not a confirmed outcome."""
import shutil
import subprocess

import pytest

from tests.miniapp_source import js_function


@pytest.mark.skipif(not shutil.which("node"), reason="нет node")
def test_mixed_queue_and_journal_counts_are_not_displayed_as_a_ratio():
    names = ("_opLogNum", "_opDetProgressStates", "_opDetLiveHtml")
    script = "\n".join(js_function(name) for name in names) + r"""
const assert=require('node:assert/strict');
const esc=String, escJs=String, num=String;
const _opNowLine=()=>'', _opSnapshotTiming=()=>({cancellation:null,wall:null,settledAttempt:null}),
  _opLastEventHtml=()=>'', _opClock=()=>'', _opDuration=()=>'';
const op={id:987,total_items:31,done_items:10,targets:{total:31,seen:1,states:[
 {key:'done',label:'Выполнены',n:1,filter:'ok'},
 {key:'unlogged',label:'Обработаны без записи по цели',n:9},
 {key:'waiting',label:'Ожидают',n:21},
]}};
const partial=_opDetLiveHtml(op);
assert.match(partial,/По журналу завершено/);
assert.match(partial,/data-op-read-count>1<\/span>/);
assert.match(partial,/Счётчик очереди выше на 9/);
assert.match(partial,/Это не означает ни успеха, ни ошибки/);
assert.match(partial,/Нет подтверждения в журнале 9/);
assert.doesNotMatch(partial,/из 31|prog-fill|Обработаны без записи по цели/);
assert.match(partial,/opDetShowTargets\('ok'\)/);
const full=_opDetLiveHtml({...op,done_items:1,targets:{...op.targets,states:[op.targets.states[0]]}});
assert.match(full,/из 31/);
assert.match(full,/prog-fill/);
assert.doesNotMatch(full,/data-op-evidence-gap/);
const unavailable=_opDetLiveHtml({...op,targets:null,journal_unavailable:true});
assert.match(unavailable,/Журнал временно недоступен/);
assert.match(unavailable,/data-op-bar="987"/);
assert.doesNotMatch(unavailable,/data-op-evidence-gap/);
"""
    subprocess.run(["node", "-"], input=script, text=True, check=True)
