"""Реальные клавиатурные пути классических экранов в ленивой сборке Mini App."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_classic_screen_shell_supports_keyboard_and_telegram_back():
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        ["node", "--test", "--test-reporter=tap", "deploy/scripts/check_classic_screen_shell_dom.mjs"],
        cwd=root,
        env={**os.environ, "PYTHON": sys.executable},
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390):
        assert f"{width}px: screens retain loading, refresh, error, retry and Back" in run.stdout
    assert "# pass 2" in run.stdout


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_dashboard_header_and_detail_launcher_are_keyboard_accessible():
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        ["node", "deploy/scripts/check_dashboard_tabs_dom.mjs"],
        cwd=root,
        env={**os.environ, "PYTHON": sys.executable},
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"AFTER {width} " in run.stdout
