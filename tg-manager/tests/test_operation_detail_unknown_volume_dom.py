"""Truthful live counts on the production Mini App build."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_operation_detail_keeps_count_units_and_unknown_volume_in_chromium():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("requires local Chromium")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "--test-name-pattern=never derives a total|catalogue scan",
         "deploy/scripts/check_operation_wall_time_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pass 6" in result.stdout, result.stdout + result.stderr
