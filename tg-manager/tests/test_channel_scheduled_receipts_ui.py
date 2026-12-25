"""Offline production-lazy mobile receipts and extracted native regression."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize("name,needs_browser", [
    ("check_channel_scheduled_receipts.mjs", False),
    ("check_channel_scheduled_receipts_dom.mjs", True),
])
def test_channel_scheduled_receipt(name, needs_browser):
    if not shutil.which("node") or (needs_browser and not os.getenv("CHROME_BIN")):
        pytest.skip("нужен Node и локальный Chromium для браузерной проверки")
    result = subprocess.run(
        ["node", "deploy/scripts/" + name],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
