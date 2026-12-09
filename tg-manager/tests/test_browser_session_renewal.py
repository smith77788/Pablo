"""Browser login must renew through its paired device, not empty initData."""
import re
import subprocess
from pathlib import Path


def test_browser_session_renews_through_pairing():
    source = (Path(__file__).resolve().parents[1] / 'mini_app/index.html').read_text()
    function = re.search(r'function _reAuth\(\) \{[\s\S]*?\n\}', source).group()
    script = '''
const vm=require('vm'),assert=require('assert');
const proof='paired-test-device', scope={proof,token:'expired'};
const ctx={tg:{initData:''},TK:'expired',_reAuthInFlight:null,
  _editorScope:scope,_deviceProof:proof,_editorProof:()=>proof,_editorAuth:()=>scope,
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
    result = subprocess.run(['node', '-e', script, function], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
