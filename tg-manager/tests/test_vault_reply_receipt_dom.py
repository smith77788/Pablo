"""Actual full/lazy mobile UI with synthetic provider receipts; no external sends."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("full", ["0", "1"])
def test_vault_reply_receipts_are_scoped_and_never_replayed(full):
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "deploy/scripts/check_vault_reply_receipt_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": os.sys.executable, "VAULT_REPLY_FULL": full},
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
