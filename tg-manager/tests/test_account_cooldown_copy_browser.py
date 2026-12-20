"""Account card does not attribute a bare cooldown deadline to Telegram."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_verified_owner_card_keeps_pause_and_freeze_distinct():
    if not (shutil.which("node") and os.getenv("CHROME_BIN") and os.getenv("PLAYWRIGHT_JS")):
        if os.environ.get("CI"):
            pytest.fail("Production-lazy browser check needs Node, Chromium and Playwright")
        pytest.skip("local Chromium and Playwright required")
    result = subprocess.run(
        ["node", "deploy/scripts/check_account_cooldown_copy_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1], env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(line for line in result.stdout.splitlines() if line.startswith("OK ")) == [
        "OK 320 pause/frozen/expired",
        "OK 390 pause/frozen/expired",
    ]
