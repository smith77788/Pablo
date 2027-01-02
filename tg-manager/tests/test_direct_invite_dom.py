"""Экран «Прямые приглашения» в Chromium: 320, 390, 430 px, гонки, сбои, тайм-аут."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_direct_invite_screen_on_phones():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "deploy/scripts/check_direct_invite_dom.mjs"],
        cwd=root,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=150,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
