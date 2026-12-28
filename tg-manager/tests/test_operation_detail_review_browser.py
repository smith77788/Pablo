"""Production-lazy operation recommendations and stop confirmation controls."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_operation_detail_review_is_truthful_and_keyboard_safe():
    if not (shutil.which("node") and os.environ.get("CHROME_BIN") and os.environ.get("PLAYWRIGHT_JS")):
        if os.environ.get("CI"):
            pytest.fail("Chromium, Node and Playwright are required for operation review")
        pytest.skip("Set CHROME_BIN and PLAYWRIGHT_JS for the local browser test")
    env = {**os.environ, "PYTHON": sys.executable}
    env.pop("CASES", None)
    run = subprocess.run(
        ["node", "deploy/scripts/check_op_detail_review_dom.mjs"], cwd=Path(__file__).resolve().parents[1],
        env=env, capture_output=True, text=True, timeout=120, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert set(run.stdout.splitlines()) >= {
        f"OK {width} {case}" for width in (320, 390)
        for case in ("rules", "none", "keyboard", "back", "backdrop", "confirm")
    }
