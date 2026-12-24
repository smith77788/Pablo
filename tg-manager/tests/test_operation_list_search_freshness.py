"""The actual lazy Mini App must invalidate visible operations on search input."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _check(pattern):
    if not os.getenv("CI") and (not shutil.which("node") or not os.getenv("CHROME_BIN")):
        pytest.skip("Chromium is not configured for the local environment")
    run = subprocess.run(
        ["node", "--test", "--test-reporter=tap", f"--test-name-pattern={pattern}",
         "deploy/scripts/check_operations_list_phase_dom.mjs"],
        cwd=ROOT, text=True, capture_output=True, check=False, timeout=50,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "# pass 2" in run.stdout, run.stdout


def test_operation_search_ignores_stale_rows_and_preserves_retry():
    _check("search invalidates")

def test_project_export_keeps_its_origin_until_link_is_opened():
    _check("project export requests bounded")
