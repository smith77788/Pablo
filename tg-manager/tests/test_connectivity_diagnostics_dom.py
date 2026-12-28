"""Production-lazy Chromium coverage for the diagnostic receipt."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(
    not os.environ.get("PLAYWRIGHT_JS") or not shutil.which("node"),
    reason="requires local Playwright and Chromium",
)
def test_diagnostics_only_claims_confirmed_connectivity():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_connectivity_diagnostics_dom.mjs"],
        cwd=root, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK connectivity diagnostics 320" in result.stdout
    assert "OK connectivity diagnostics 390" in result.stdout
