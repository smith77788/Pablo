"""The account card exposes its existing operation toggle next to status."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_account_operation_toggle_is_visible_and_scoped():
    result = subprocess.run(
        ["node", "deploy/scripts/check_account_operation_toggle_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable}, capture_output=True, text=True, timeout=40,
    )
    assert result.returncode == 0, result.stdout + result.stderr
