"""Synthetic receipts on the built Mini App: no real photo uploads."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_sales_photo_receipt_preserves_current_form():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_sales_photo_status_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable, "PHOTO_WIDTH": ""},
        capture_output=True, text=True, timeout=100, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        assert f"verified photo receipt and retired form at {width}px" in result.stdout
