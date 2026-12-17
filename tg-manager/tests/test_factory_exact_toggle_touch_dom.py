"""Touch and keyboard use the same setting in the production-lazy Mini App."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_exact_username_toggle_is_a_touch_row_in_both_factories():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_factory_exact_toggle_touch_dom.mjs"],
        cwd=root,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=80,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
