"""Проверяет изоляцию уже открытой карточки аккаунта на собранном Mini App."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_account_settled_card_scope_on_mobile():
    if not (shutil.which("node") and os.getenv("CHROME_BIN") and os.getenv("PLAYWRIGHT_JS")):
        if os.getenv("CI"):
            pytest.fail("Для проверки карточки нужны Node, Chromium и Playwright")
        pytest.skip("нужны локальные Chromium и Playwright")
    app = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "--test-reporter=spec", "--test-name-pattern=account settled card",
         "deploy/scripts/check_resource_card_renewal_dom.mjs"],
        cwd=app,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=80,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        for mode in ("return", "owned-menu", "unrelated-menu", "unaccepted-proof", "inline-proof"):
            assert f"✔ {width} account settled card {mode} (" in result.stdout
    assert "ℹ tests 10" in result.stdout
