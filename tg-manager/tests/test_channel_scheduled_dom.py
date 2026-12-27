"""Offline production-lazy mobile scheduled-post receipt and scope checks."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import pytest

def test_channel_scheduled_receipts_on_production_lazy_build():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "--test", "deploy/scripts/check_channel_scheduled_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
