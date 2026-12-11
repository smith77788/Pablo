"""The account sessions read stays bound to its live Mini App view."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_account_sessions_read_on_production_lazy_build():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        ["node", "--test", "deploy/scripts/check_account_sessions_read_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
