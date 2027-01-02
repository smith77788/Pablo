"""Verify actual Vault settings forms on a synthetic production-lazy build."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_vault_settings_scope_on_mobile():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "--test", "deploy/scripts/check_vault_settings_scope_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
