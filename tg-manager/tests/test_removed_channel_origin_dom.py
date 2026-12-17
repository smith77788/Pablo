"""Mobile production-lazy verification; test API intercepted in Chromium."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_removed_channel_dialog_does_not_outlive_its_session():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "deploy/scripts/check_removed_channel_origin_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=80, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
