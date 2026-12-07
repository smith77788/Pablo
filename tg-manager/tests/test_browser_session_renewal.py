"""Вход через браузер продлевается через связанное устройство, а не пустым initData.

Стенд берёт из `index.html` НЕ одну `_reAuth`, а всю связку обновления
(`_editorProof`, `_editorAuth`, `_reAuth`): продление перестало быть одной
функцией — оно сверяет «доказательство» (initData в Telegram, токен
устройства в браузере) и переносит отложенные правки только на тот же
доступ. Стенд, который брал одну функцию, падал на `ReferenceError:
_editorAuth is not defined` — то есть измеритель перестал видеть заведомо
живой код, а не код сломался.
"""
import re
import subprocess
from pathlib import Path

_NAMES = ("_editorProof", "_editorAuth", "_reAuth")


def _renewal_source() -> str:
    source = (Path(__file__).resolve().parents[1] / "mini_app/index.html").read_text()
    out = []
    for name in _NAMES:
        m = re.search(r"function " + name + r"\(\) \{[\s\S]*?\n\}", source)
        assert m, f"функция {name} не найдена — связка продления переехала"
        out.append(m.group())
    return "\n".join(out)


def test_browser_session_renews_through_pairing():
    script = '''
const vm=require('vm'),assert=require('assert');
const ctx={tg:{initData:''}, TK:'expired', _reAuthInFlight:null, _editorScope:undefined,
  DEVICE_TOKEN_KEY:'dev', localStorage:{getItem:()=> 'paired-device'},
  _mirrorId:()=>null,
  calls:0, opened:0,
  // Настоящая дверь зовёт callback: токен попадает в TK только через renew,
  // и только если доказательство то же. Заглушка обязана это повторять,
  // иначе стенд проверяет не продление, а сам себя.
  acquireSessionToken:async(renew, ok)=>{ctx.calls++;
    assert.equal(ok('paired-device'), true, 'продление не признало связанное устройство');
    assert.equal(ok('someone-else'), false, 'продление приняло чужое доказательство');
    renew('fresh','paired-device'); return 'fresh';},
  openSSE:()=>ctx.opened++, fetchT:()=>{throw Error('unexpected Telegram auth')}};
vm.createContext(ctx);
vm.runInContext(process.argv[1],ctx);
(async()=>{await Promise.all([ctx._reAuth(),ctx._reAuth()]);
assert.equal(ctx.TK,'fresh');assert.equal(ctx.calls,1);assert.equal(ctx.opened,1);
assert.equal(ctx._reAuthInFlight,null);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(
        ["node", "-e", script, _renewal_source()],
        capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
