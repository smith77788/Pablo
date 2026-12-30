"""Итог массовой проверки по группам проходит в настоящем браузере (R8).

Chromium на 320 и 390 px: выбрать аккаунты → «Проверить аккаунты» → плашка над
списком опрашивает /operation/{id}/check_groups, пока проверка не кончится →
группы со счётом → «Выбрать» ставит режим выбора ровно с аккаунтами группы.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_check_summary_groups_in_a_real_browser():
    if not (shutil.which("node") and os.getenv("CHROME_BIN") and os.getenv("PLAYWRIGHT_JS")):
        if os.environ.get("CI"):
            pytest.fail("Production-lazy browser check needs Node, Chromium and Playwright")
        pytest.skip("local Chromium and Playwright required")
    result = subprocess.run(
        ["node", "deploy/scripts/check_acc_check_groups_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1], env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(line for line in result.stdout.splitlines() if line.endswith("PASS")) == [
        "320px: check summary groups PASS",
        "390px: check summary groups PASS",
    ]
