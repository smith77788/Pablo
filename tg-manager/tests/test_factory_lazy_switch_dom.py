"""The signed Factory tab keeps the old screen when its lazy module fails."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_factory_tab_survives_failed_and_stale_module_load():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    app = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        ["node", "deploy/scripts/check_factory_lazy_switch_dom.mjs"],
        cwd=app, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=50, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390):
        for mode in ("stay", "rival", "reentry"):
            assert f"OK {width} {mode}" in run.stdout
