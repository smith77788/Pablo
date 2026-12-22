"""Production-lazy personal page builder, no Telegram calls."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.skipif(not os.environ.get("CHROME_BIN") or not shutil.which("node"), reason="requires Chromium and Node")
def test_module_layout_designer_in_mobile_miniapp():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_module_layout_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=110, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        assert f"OK {width} save" in result.stdout
        assert f"OK {width} conflict" in result.stdout
        assert f"OK {width} retired" in result.stdout
        assert f"OK {width} refused" in result.stdout
        assert f"OK {width} wrong-receipt" in result.stdout
        assert f"OK {width} audience" in result.stdout
        for scenario in ("focus-save", "focus-moved", "focus-refused", "focus-reset",
                         "audience-focus-keep", "audience-focus-moved",
                         "audience-focus-block", "audience-focus-reorder", "audience-focus-hidden",
                         "audience-recover-back", "audience-recover-proof",
                         "body-read-timeout", "body-write-timeout", "body-write-repeat",
                         "wrong-reset", "audience-wrong-reset", "audience-reset"):
            assert f"OK {width} {scenario}" in result.stdout


@pytest.mark.skipif(
    not os.environ.get("CHROME_BIN") or not shutil.which("node"), reason="requires Chromium and Node",
)
def test_bot_preferences_on_mobile_keep_fixed_actions_and_retire_old_card():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_bot_module_layout_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=85, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(f"OK bot KPIs {width}" in result.stdout for width in (320, 390))
