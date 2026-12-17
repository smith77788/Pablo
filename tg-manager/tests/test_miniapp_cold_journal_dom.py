"""Exercise the production-lazy home and operation report in mobile Chromium."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize("scenario", ["lazy_boot_markup", "operation_timing"])
def test_cold_home_and_explicit_journal_load(scenario):
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("local Chromium required")
    result = subprocess.run(
        ["node", "--test", f"deploy/scripts/check_{scenario}_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
