"""Owner-facing unresolved delivery receipt, with no automatic retry."""
import os
from pathlib import Path
import subprocess
import sys

import pytest
from tests.browser_env import browser_missing_reason


def test_digest_receipts_are_visible_even_when_topics_are_off():
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_notify_digest_receipts_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK 320" in result.stdout and "OK 390" in result.stdout
