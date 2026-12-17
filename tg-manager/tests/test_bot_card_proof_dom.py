"""Ensure settled cards never retain the previous bot scope's data."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_settled_bot_card_proof_on_mobile():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("requires Node.js and Chromium")
    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        ["node", "--test", "--test-name-pattern=settled bot card",
         "deploy/scripts/check_resource_card_renewal_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for width in (320, 390):
        assert f"{width} settled bot card" in proc.stdout
