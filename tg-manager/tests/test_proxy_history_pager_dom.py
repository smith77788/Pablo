"""Proxy history pager regression on the production lazy build."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_proxy_history_pager_on_production_lazy_build():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_proxy_history_pager_dom.mjs"],
        cwd=root,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
