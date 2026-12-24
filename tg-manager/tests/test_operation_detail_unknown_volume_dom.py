"""Truthful live counts on the production Mini App build."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_operation_detail_keeps_count_units_and_unknown_volume_in_chromium():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "--test-name-pattern=never derives a total|catalogue scan",
         "deploy/scripts/check_operation_wall_time_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pass 6" in result.stdout, result.stdout + result.stderr


def test_operation_live_refresh_preserves_matching_shortcut_focus():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "--test-name-pattern=matching journal focus",
         "deploy/scripts/check_operation_wall_time_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pass 2" in result.stdout, result.stdout + result.stderr
