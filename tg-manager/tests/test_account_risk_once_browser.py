"""Exact Account Card risk request count and lifetime on the lazy Mini App."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_current_owned_account_is_the_only_mounted_risk_read():
    run = subprocess.run(
        ["node", "deploy/scripts/check_account_risk_once_dom.mjs"], cwd=ROOT,
        capture_output=True, check=False, text=True, timeout=50,
    )
    assert run.returncode == 0, run.stdout + run.stderr
