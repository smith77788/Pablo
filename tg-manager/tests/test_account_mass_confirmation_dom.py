"""A native confirmation applies only to the same account selection."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_account_mass_confirmation_is_fenced_to_its_visible_selection():
    run = subprocess.run(
        ["node", "deploy/scripts/check_account_mass_confirmation_dom.mjs"], cwd=ROOT,
        env={**os.environ, "PYTHON": sys.executable}, capture_output=True, text=True, timeout=80,
    )
    assert run.returncode == 0, run.stdout + run.stderr
