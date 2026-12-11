"""History page replacement, retry and exact offset through production lazy UI."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_registration_history_keeps_only_current_pages():
    run = subprocess.run(
        ["node", "deploy/scripts/check_reg_history_dom.mjs"], cwd=ROOT,
        env={**os.environ, "PYTHON": sys.executable}, capture_output=True,
        text=True, timeout=80,
    )
    assert run.returncode == 0, run.stdout + run.stderr
