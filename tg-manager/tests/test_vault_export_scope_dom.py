"""Real full/lazy UI: don't deliver private exports after the initiating view retired."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("full", ["0", "1"])
def test_real_vault_export_context_isolation(full):
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "deploy/scripts/check_vault_export_scope_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": os.sys.executable, "VAULT_EXPORT_FULL": full},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
