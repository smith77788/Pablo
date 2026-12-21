"""Exercise the read-only Accounts channel preview on a production-lazy build."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_accounts_channel_preview_scope_in_a_real_browser():
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node.js")
    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [node, "deploy/scripts/check_accounts_channel_preview_scope_dom.mjs"],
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
    for width in (320, 390):
        for case in ("late-200", "late-401", "changed-proof", "back-while-pending"):
            assert f"{width}px Accounts channel preview {case}" in result.stdout
