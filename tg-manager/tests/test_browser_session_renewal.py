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
const proof='paired-test-device', scope={proof,token:'expired'};
// `_editorProof` и `_editorAuth` берутся ИЗ index.html (их внедряет
// _renewal_source), поэтому заглушки этих имён в контексте затираются живым
// кодом. Настоящий `_editorProof` читает токен устройства из localStorage по
// ключу DEVICE_TOKEN_KEY — без этих трёх заглушек он возвращает null,
// `_editorAuth` заводит НОВЫЙ доступ вместо `scope`, и стенд краснеет на
// живом коде (14.12.2026, слияние: стенд канона и связка продления этой
// ветки встретились впервые).
const ctx={tg:{initData:''},TK:'expired',_reAuthInFlight:null,
  DEVICE_TOKEN_KEY:'dev',localStorage:{getItem:()=>proof},_mirrorId:()=>null,
  _editorScope:scope,_deviceProof:proof,
  calls:0,opened:0,telegramAuthCalls:0,
  acquireSessionToken:async(accept,allows)=>{
    ctx.calls++;
    assert.equal(allows(proof),true);
    assert.equal(allows('different-test-device'),false);
    accept('fresh',proof);
  },
  openSSE:()=>ctx.opened++,
  fetchT:()=>{ctx.telegramAuthCalls++;throw Error('unexpected Telegram auth')}};
vm.createContext(ctx);
vm.runInContext(process.argv[1],ctx);
(async()=>{const first=ctx._reAuth(), second=ctx._reAuth();
assert.equal(first,second);await Promise.all([first,second]);
assert.equal(ctx.TK,'fresh');assert.equal(scope.token,'fresh');
assert.equal(ctx.calls,1);assert.equal(ctx.opened,1);assert.equal(ctx.telegramAuthCalls,0);
assert.equal(ctx._reAuthInFlight,null);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(
        ["node", "-e", script, _renewal_source()],
        capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
