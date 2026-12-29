"""Итоги операции по кодам и «пустить остаток» на вкладке «Цели» (R4).

Сервер с R3 отдаёт сводку по кодам итога и принимает повтор только выбранных
кодов, а экран их не показывал. Проверка в Chromium (320 и 390 px): строка на
каждый код со счётом, кнопки только у повторяемых кодов, у «без итога» —
«Пустить остаток», запрос уходит с одним этим кодом; на суженном журнале, у
типа без точечного повтора и у идущей операции кнопок нет.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_outcome_rows_retry_only_the_chosen_code():
    if not (shutil.which("node") and os.getenv("CHROME_BIN") and os.getenv("PLAYWRIGHT_JS")):
        if os.environ.get("CI"):
            pytest.fail("Production-lazy browser check needs Node, Chromium and Playwright")
        pytest.skip("local Chromium and Playwright required")
    result = subprocess.run(
        ["node", "deploy/scripts/check_op_log_outcomes_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1], env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(line for line in result.stdout.splitlines() if line.endswith("PASS")) == [
        "320px: operation outcomes PASS",
        "390px: operation outcomes PASS",
    ]
