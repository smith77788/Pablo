"""Production-lazy mobile checks for unavailable private cover generation."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_community_cover_privacy_dom():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "--test", "deploy/scripts/check_community_cover_privacy_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
