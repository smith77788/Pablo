"""Check catalogue project choices on the built Mini App."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_account_project_choices_stay_attached_to_the_origin():
    if not (shutil.which("node") and os.getenv("CHROME_BIN") and os.getenv("PLAYWRIGHT_JS")):
        if os.getenv("CI"):
            pytest.fail("Для проверки списка проектов нужны Node, Chromium и Playwright")
        pytest.skip("нужны локальные Chromium и Playwright")
    root = Path(__file__).resolve().parents[1]
    modes = ("pending-list", "open-chooser", "proof", "current", "renewal",
             "retire-open", "unrelated", "cover-return", "late-receipt", "write-401",
             "legacy-channel", "legacy-bot")
    result = subprocess.run(
        ["node", "--test", "--test-reporter=spec", "--test-name-pattern=" + "|".join(modes),
         "deploy/scripts/check_account_project_picker_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=210, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        for mode in modes:
            assert f"✔ {width} account project picker {mode} (" in result.stdout
    assert f"ℹ tests {2 * len(modes)}" in result.stdout
