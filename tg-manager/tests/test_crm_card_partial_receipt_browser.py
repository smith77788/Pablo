"""Shipped lazy CRM card distinguishes partial reads from empty results."""
import os
from pathlib import Path
import subprocess
import sys

import pytest
from tests.browser_env import browser_missing_reason


def test_partial_receipt_and_latest_retry_on_mobile_card():
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    result = subprocess.run(
        ["node", "deploy/scripts/check_crm_card_partial_receipt.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "320 GREEN" in result.stdout and "390 GREEN" in result.stdout
