"""Exercise the production-lazy account survival card on mobile."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_survival_ignores_stale_responses_in_a_real_browser():
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node.js")
    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [node, "deploy/scripts/check_account_survival_scope_dom.mjs"],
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
    assert "320px: delayed survival reads stay in the latest owner view" in result.stdout and "390px: delayed survival reads stay in the latest owner view" in result.stdout
