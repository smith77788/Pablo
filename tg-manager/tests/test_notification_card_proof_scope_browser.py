"""Exercise exact notification action on the built Mini App after a proof change."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_notification_card_stays_with_verified_editor_scope():
    run = subprocess.run(
        ["node", "deploy/scripts/check_notification_owner_scope.mjs"], cwd=ROOT,
        text=True, capture_output=True, check=False, timeout=50,
    )
    assert run.returncode == 0, run.stdout + run.stderr
