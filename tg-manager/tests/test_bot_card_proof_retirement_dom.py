"""A bot card must not survive a different authorization proof."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.skipif(not shutil.which("node") or not os.environ.get("CHROME_BIN"), reason="requires Chromium and Node")
def test_bot_card_retires_private_projection_on_mobile():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_bot_card_proof_retirement_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=85, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(f"OK bot card proof {width}" in result.stdout for width in (320, 390))
