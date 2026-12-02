"""Executable UI guard: pending results cannot overwrite changed drafts/chats."""
import subprocess
from pathlib import Path


def test_preview_singleflight_stale_and_explicit_apply():
    src = (Path(__file__).resolve().parents[1] / 'mini_app/screens/vault_dialogs.js').read_text()
    harness = r'''
const assert = require('assert');
let VAULT_CHAT = 9, VAULT_READ_ONLY = false, count = 0, resolve;
const nodes = {};
for (const id of ['vchatInput','vaultTgAiStatus','vaultTgAiResult','vaultTgAiApply','vaultTgAiLang','vaultTgAiTone']) nodes[id] = {value:'',style:{},dispatchEvent(){}};
nodes.vchatInput.value='draft'; nodes.vaultTgAiLang.value='ru';
const document = {getElementById(id){return nodes[id] || null}};
const vaultPath = x=>x, errRu = e=>e.message, toast=()=>{};
const api = ()=>{count++;return new Promise(r=>{resolve=r})};
(async()=>{
 let pending = telegramAiRun('vault','proofread');
 await telegramAiRun('vault','proofread'); assert.equal(count,1);
 nodes.vchatInput.value='changed'; resolve({text:'bad'}); await pending;
 assert.equal(nodes.vchatInput.value,'changed'); assert.equal(nodes.vaultTgAiResult.style.display,'none');
 pending=telegramAiRun('vault','proofread'); VAULT_CHAT=10; resolve({text:'other chat'});await pending;
 assert.equal(nodes.vaultTgAiResult.style.display,'none');
 VAULT_CHAT=9; pending=telegramAiRun('vault','proofread'); resolve({text:'</textarea><script>x</script>'}); await pending;
 assert.equal(nodes.vchatInput.value,'changed');
 assert.equal(nodes.vaultTgAiResult.value,'</textarea><script>x</script>');
 nodes.vchatInput.value='newer'; telegramAiApply('vault'); assert.equal(nodes.vchatInput.value,'newer');
 pending=telegramAiRun('vault','proofread');resolve({text:'ready'});await pending;
 telegramAiApply('vault'); assert.equal(nodes.vchatInput.value,'ready');
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(['node','-e', src + harness],check=False,capture_output=True,text=True,timeout=20)
    assert result.returncode == 0, result.stderr
