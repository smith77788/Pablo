"""Проверяет изоляцию уже открытой карточки аккаунта на собранном Mini App."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_account_settled_card_scope_on_mobile():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    app = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "--test-name-pattern=account settled card",
         "deploy/scripts/check_resource_card_renewal_dom.mjs"],
        cwd=app,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=80,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
