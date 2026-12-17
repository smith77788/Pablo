"""Проверяет изоляцию списка каналов аккаунта на собранном Mini App."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize("pattern", ["account channel list", "account risk accepts"])
def test_account_channel_list_on_mobile(pattern):
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    app = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", f"--test-name-pattern={pattern}",
         "deploy/scripts/check_resource_card_renewal_dom.mjs"],
        cwd=app,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=80,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
