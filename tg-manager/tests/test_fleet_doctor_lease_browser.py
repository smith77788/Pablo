"""Exercise the production-lazy Fleet Doctor on a real mobile viewport."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_fleet_doctor_lease_labels_in_a_real_browser():
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node.js")
    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [node, "deploy/scripts/check_fleet_doctor_lease_dom.mjs"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=90,
        env={**os.environ, "PYTHON": sys.executable},
    )
    if result.returncode and ("Executable doesn't exist" in result.stderr
                              or "ERR_MODULE_NOT_FOUND" in result.stderr):
        pytest.skip("requires Chromium and Playwright")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS 320:" in result.stdout and "PASS 390:" in result.stdout
