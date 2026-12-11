"""Run the browser contract for editor-scope mutation isolation in CI."""
from pathlib import Path
import os
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_identical_scoped_saves_in_production_lazy_mini_app():
    if not shutil.which("node") or not os.environ.get("PLAYWRIGHT_JS") or not os.environ.get("CHROME_BIN"):
        pytest.skip("Browser toolchain not provided; CI checks it separately")
    result = subprocess.run(
        [
            "node", "--test", "--test-reporter=spec", "--test-name-pattern=identical scoped saves",
            "deploy/scripts/check_account_chat_origin_dom.mjs",
        ],
        cwd=ROOT,
        timeout=90,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        assert f"✔ {width}px identical scoped saves" in result.stdout, result.stdout
