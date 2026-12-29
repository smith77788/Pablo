"""Read-only warning receipts on the actual lazy mobile Mini App."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.browser_env import browser_missing_reason


def test_guard_warning_receipt_mobile():
    reason = browser_missing_reason()
    if reason:
        if os.environ.get("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    result = subprocess.run(
        ["node", "--test", "--test-reporter=tap", "deploy/scripts/check_guard_warning_receipt_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=180, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "# pass 6" in result.stdout and "# skipped 0" in result.stdout
