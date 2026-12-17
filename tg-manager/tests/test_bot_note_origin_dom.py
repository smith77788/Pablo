"""Настройки проверяются в браузере с настоящей lazy-сборкой и локальным HTTP-моком."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_bot_note_origin_on_phone():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_bot_note_origin_dom.mjs"],
        cwd=root,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=80,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
