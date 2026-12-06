"""A fleet waiting state must not appear as a terminal operation error."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_operations_list_distinguishes_fleet_wait_and_terminal_errors():
    root = Path(__file__).resolve().parent
    if not shutil.which("node") or not all(
        Path(os.getenv(key, "")).is_file() for key in ("PLAYWRIGHT_JS", "CHROME_BIN")
    ):
        pytest.skip("requires Node.js, PLAYWRIGHT_JS and CHROME_BIN")
    result = subprocess.run(
        ["node", str(root / "js/op_fleet_wait_browser.mjs")],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Verified waiting" in result.stdout
