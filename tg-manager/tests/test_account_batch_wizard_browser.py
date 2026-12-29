"""Мастер «Файлами пачкой» проходит целиком в настоящем браузере (R12).

tests/test_account_batch_wizard.py исполняет экран в node с поддельным DOM.
Здесь — Chromium: настоящий выбор файлов, FormData, разбор ZIP по оглавлению и
вёрстка окна на 320 и 390 px. Сценарий: шесть файлов (пара .session+.json,
.session без .json, ZIP с двумя tdata, чужой формат, .json без пары) → разбор
до загрузки → метка и прокси всей пачке → «Добавить и проверить» → одна метка
и одна проверка на все аккаунты → итог, где проблемные первыми и с переходом.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_batch_wizard_runs_end_to_end_in_a_real_browser():
    if not (shutil.which("node") and os.getenv("CHROME_BIN") and os.getenv("PLAYWRIGHT_JS")):
        if os.environ.get("CI"):
            pytest.fail("Production-lazy browser check needs Node, Chromium and Playwright")
        pytest.skip("local Chromium and Playwright required")
    result = subprocess.run(
        ["node", "deploy/scripts/check_account_batch_wizard_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1], env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(line for line in result.stdout.splitlines() if line.endswith("PASS")) == [
        "320px: batch account wizard PASS",
        "390px: batch account wizard PASS",
    ]
