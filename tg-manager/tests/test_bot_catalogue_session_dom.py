"""Run the production-lazy bot catalogue against synthetic requests only."""
from pathlib import Path
import os
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_bot_catalogue_bounds_authorized_reads_in_chromium():
    node = shutil.which("node")
    if not node:
        pytest.skip("Для браузерной проверки нужен Node.js")
    if not os.getenv("PLAYWRIGHT_JS") or not os.getenv("CHROME_BIN"):
        pytest.skip("Нужны PLAYWRIGHT_JS и CHROME_BIN")
    result = subprocess.run(
        [node, "--test", "--test-concurrency=1", "deploy/scripts/check_bot_catalogue_session_dom.mjs"],
        cwd=ROOT, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=100, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
