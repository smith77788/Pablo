"""Private draft controls show an honest refusal without reading or writing a draft."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_private_ui_never_reads_draft_or_calls_api():
    src = (Path(__file__).resolve().parents[1] / 'mini_app/screens/vault_dialogs.js').read_text()
    harness = r'''
const assert = require('assert');
let VAULT_READ_ONLY = false, denied = 0;
const hosts = {vaultTgAi:{innerHTML:''}, inboxTgAi:{innerHTML:''}};
const document = {getElementById(id){assert.ok(id==='vaultTgAi');return hosts[id]}};
const _ibEl = id => {assert.equal(id,'inboxTgAi');return hosts[id]};
const toast = () => denied++;
const api = () => {throw Error('No private network request')};
for(const name of ['vault','inbox']) {
  assert.match(telegramAiControls(name),/Telegram ИИ/);
  telegramAiOpen(name);
  assert.match(hosts[name+'TgAi'].innerHTML,/Внешняя передача запрещена/);
  assert.match(hosts[name+'TgAi'].innerHTML,/role="status"/);
  assert.ok(!hosts[name+'TgAi'].innerHTML.includes('textarea'));
}
VAULT_READ_ONLY=true; hosts.vaultTgAi.innerHTML='original';telegramAiOpen('vault');
assert.equal(hosts.vaultTgAi.innerHTML,'original');assert.equal(denied,1);
telegramAiOpen('unknown');
assert.equal(typeof telegramAiRun,'undefined');
assert.equal(typeof telegramAiApply,'undefined');
'''
    result = subprocess.run(['node', '-e', src + harness], check=False, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_compose_refusal_on_production_lazy_mobile():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "deploy/scripts/check_accounts_navigation.mjs", "--compose-only"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
