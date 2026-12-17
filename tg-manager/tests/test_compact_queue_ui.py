"""Production-lazy browser proof for the compact queue and notification disclosures."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_queue_and_notifications_fit_mobile_without_losing_details():
    run = subprocess.run(
        ["node", "deploy/scripts/check_compact_queue_dom.mjs"], cwd=ROOT,
        text=True, capture_output=True, check=False, timeout=50,
    )
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_operations_badge_opens_only_the_status_it_counted():
    run = subprocess.run(
        ["node", "deploy/scripts/check_compact_queue_dom.mjs", "--badge-scope"],
        cwd=ROOT, text=True, capture_output=True, check=False, timeout=50,
    )
    assert run.returncode == 0, run.stdout + run.stderr
