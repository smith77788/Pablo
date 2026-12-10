"""Synthetic account proxy editor: a failed read never implies a routing change."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="browser check requires Node.js")
def test_account_proxy_editor_requires_visible_explicit_current_choice():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_account_proxy_guard_dom.mjs"],
        cwd=root, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
