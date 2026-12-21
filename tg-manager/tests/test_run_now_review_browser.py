"""Real production-lazy Mini App with isolated, synthetic queue replies."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_manual_schedule_review_keeps_captured_card_and_receipt():
    if not (shutil.which("node") and os.getenv("CHROME_BIN") and os.getenv("PLAYWRIGHT_JS")):
        if os.environ.get("CI"):
            pytest.fail("Production-lazy browser check needs Node, Chromium and Playwright")
        pytest.skip("local Chromium and Playwright required")
    env = {**os.environ, "PYTHON": sys.executable}
    env.pop("CASES", None)
    app = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_run_now_review_dom.mjs"], cwd=app, env=env,
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    modes = ("normal", "cancel", "old-card", "reopen", "changed", "unknown", "denied", "duplicate", "late")
    lines = [line for line in result.stdout.splitlines() if line.startswith("OK ")]
    assert set(lines) == {f"OK {width} {mode}" for width in (320, 390) for mode in modes}
    assert len(lines) == len(set(lines))
