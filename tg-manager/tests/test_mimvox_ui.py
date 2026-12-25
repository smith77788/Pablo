"""Озвучка: реальный браузер с локальным API, без моделей и отправок."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_mimvox_browser_workflow():
    root = Path(__file__).resolve().parents[1]
    if not shutil.which('node'):
        pytest.skip('Для браузерной проверки нужен Node.js')
    probe = subprocess.run(
        ['node', '-e', "import('./deploy/scripts/_chrome.mjs').then(async m=>{const c=await m.chromiumOf();console.log(m.CHROME||c.executablePath())})"],
        cwd=root, capture_output=True, text=True, timeout=20, check=False,
    )
    if probe.returncode or not Path(probe.stdout.strip()).is_file():
        pytest.skip('Для браузерной проверки нужны Playwright и Chromium')
    result = subprocess.run(['node', 'tests/mimvox_browser.mjs'], cwd=root,
                            env={**os.environ,"PYTHON":sys.executable}, capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
